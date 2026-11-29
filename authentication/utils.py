import re
from django.db.models import Q
from pencilwoodbd.choices import STATUS

def normalize_bd_phone(phone: str) -> str:
    """
    Always returns 13-digit form: 8801XXXXXXXXX  (DB te '+' rakha hoy na)
    STRICT - only real BD mobile numbers, exactly these shapes:
      - 01XXXXXXXXX          (01 + 9 digits   = 11 digits)
      - 8801XXXXXXXXX        (8801 + 9 digits = 13 digits)
      - +8801XXXXXXXXX       (leading +, spaces, dashes, brackets allowed)
    Operator digit (3rd digit) must be 3-9. Extra / missing digits => invalid.
    Returns "" if the input is not a valid BD mobile number.
    """
    if not phone:
        return ""

    cleaned = re.sub(r"[\s\-().]", "", str(phone))
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]

    if not cleaned.isdigit():
        return ""

    if re.fullmatch(r"01[3-9]\d{8}", cleaned):
        return "88" + cleaned
    if re.fullmatch(r"8801[3-9]\d{8}", cleaned):
        return cleaned

    return ""

def phone_lookup_variants(phone: str):
    """Given a normalized 88-format phone, return both possible stored formats
    so lookups work even if some old rows weren't migrated."""
    normalized = normalize_bd_phone(phone)
    if not normalized:
        return []
    local = normalized[2:]  # strip leading "88"
    return [normalized, local]

# ============ IP / DEVICE ORDER TRACKING & BLOCKING ============

def get_client_ip(request):
    from django.conf import settings

    trust_xff = getattr(settings, "TRUST_X_FORWARDED_FOR", False)
    if trust_xff:
        x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
        if x_forwarded_for:
            return x_forwarded_for.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "0.0.0.0")

def get_client_identity(request):
    from .models import make_device_hash

    ip = get_client_ip(request)
    user_agent = request.META.get("HTTP_USER_AGENT", "")
    device_hash = make_device_hash(ip, user_agent)
    return ip, user_agent, device_hash


def check_is_blocked(ip, device_hash, phone=None):
    from .models import BlockedIdentity
    from django.db.models import Q

    query = Q(ip_address=ip) | Q(device_hash=device_hash)
    if phone:
        query |= Q(phone=phone)

    return BlockedIdentity.objects.filter(query, is_active=True).first()


def record_order_track(order, request):
    from .models import OrderTrackRecord

    ip, user_agent, device_hash = get_client_identity(request)
    try:
        OrderTrackRecord.objects.create(
            order=order,
            ip_address=ip,
            device_hash=device_hash,
            user_agent=user_agent[:1000] if user_agent else "",
            status_at_capture=order.status,
        )
    except Exception:
        pass


def _order_wise_cancel_count(orders, mode):
    from .models import TrackSettings

    if mode == TrackSettings.ModeChoices.CONSECUTIVE:
        consecutive_cancels = 0
        for o in orders:
            if o.status == STATUS.CANCELLED:
                consecutive_cancels += 1
            elif o.status == STATUS.DELIVERED:
                break
        return consecutive_cancels
    return orders.filter(status=STATUS.CANCELLED).count()


def _product_wise_cancel_count(orders, mode):
    from collections import defaultdict

    counts = defaultdict(int)

    if mode == "consecutive":
        for o in orders:
            product_ids = list(o.order_items.exclude(snapshot__is_gift=True).values_list("product_id", flat=True))
            if o.status == STATUS.CANCELLED:
                for pid in product_ids:
                    if pid:
                        counts[pid] += 1
            elif o.status == STATUS.DELIVERED:
                for pid in product_ids:
                    if pid:
                        counts[pid] = 0
    else:
        cancelled_orders = orders.filter(status=STATUS.CANCELLED)
        for o in cancelled_orders:
            product_ids = o.order_items.exclude(snapshot__is_gift=True).values_list("product_id", flat=True)
            for pid in product_ids:
                if pid:
                    counts[pid] += 1

    if not counts:
        return 0, None

    max_product_id = max(counts, key=counts.get)
    return counts[max_product_id], max_product_id


def evaluate_cancel_block(ip, device_hash, phone=None, staff_user=None):
    from .models import OrderTrackRecord, BlockedIdentity, TrackSettings
    from order.models import Order

    settings_obj = TrackSettings.get_solo()
    if not settings_obj.is_auto_block_enabled:
        return None

    identity_query = Q(ip_address=ip) | Q(device_hash=device_hash)
    if phone:
        identity_query |= Q(customer__phone=phone)

    records = OrderTrackRecord.objects.filter(
        Q(ip_address=ip) | Q(device_hash=device_hash)
    ).select_related("order").order_by("-created_at")

    order_ids = list(records.values_list("order_id", flat=True).distinct())

    orders_qs = Order.objects.filter(id__in=order_ids)
    if phone:
        orders_qs = Order.objects.filter(Q(id__in=order_ids) | Q(customer__phone=phone))

    orders = orders_qs.prefetch_related("order_items").order_by("-created_at").distinct()

    scope = getattr(settings_obj, "scope", TrackSettings.ScopeChoices.ORDER)

    matched_product_id = None
    if scope == TrackSettings.ScopeChoices.PRODUCT:
        cancel_count, matched_product_id = _product_wise_cancel_count(orders, settings_obj.mode)
    else:
        cancel_count = _order_wise_cancel_count(orders, settings_obj.mode)

    if cancel_count >= settings_obj.cancel_threshold:
        already_blocked_query = Q(ip_address=ip) | Q(device_hash=device_hash)
        if phone:
            already_blocked_query |= Q(phone=phone)

        already_blocked = BlockedIdentity.objects.filter(already_blocked_query, is_active=True).first()
        if already_blocked:
            return already_blocked

        if scope == TrackSettings.ScopeChoices.PRODUCT and matched_product_id:
            note = f"Auto-blocked: product #{matched_product_id} cancelled {cancel_count} times ({settings_obj.mode} mode, product-wise, threshold={settings_obj.cancel_threshold})"
        else:
            note = f"Auto-blocked: {cancel_count} cancels ({settings_obj.mode} mode, order-wise, threshold={settings_obj.cancel_threshold})"

        blocked = BlockedIdentity.objects.create(
            ip_address=ip,
            device_hash=device_hash,
            phone=phone,
            reason=BlockedIdentity.ReasonChoices.AUTO_CANCEL_LIMIT,
            note=note,
            blocked_by=staff_user,
            cancel_count_at_block_time=cancel_count,
        )
        OrderTrackRecord.objects.filter(Q(ip_address=ip) | Q(device_hash=device_hash)).update(is_identity_blocked=True)
        return blocked

    return None

def get_or_verify_otp_override(phone, otp_code=None):
    
    from site_app.models import OTPVerification

    if not phone or not otp_code:
        return False

    normalized_phone = normalize_bd_phone(phone) or phone

    from tracking.otp_log import record_otp_input

    otp_obj = OTPVerification.objects.filter(phone=normalized_phone, otp=otp_code).last()
    if not otp_obj or otp_obj.is_expired():
        record_otp_input(normalized_phone, otp_code, False)
        return False

    otp_obj.is_verified = True
    otp_obj.save(update_fields=["is_verified"])
    record_otp_input(normalized_phone, otp_code, True)
    return True


def get_blocked_order_policy(landing_code=None):
    from .models import TrackSettings
    from pencilwoodbd.choices import BlockedOrderModeChoices, DEFAULT_BLOCKED_MESSAGE

    track = TrackSettings.get_solo()
    message = (track.blocked_message or "").strip() or DEFAULT_BLOCKED_MESSAGE
    mode = track.ecom_blocked_mode

    if landing_code:
        from site_app.models import LandingPageProduct
        landing = LandingPageProduct.objects.filter(code=landing_code).only("blocked_mode").first()
        if landing:
            mode = landing.blocked_mode

    if mode not in BlockedOrderModeChoices.values:
        mode = BlockedOrderModeChoices.OTP
    return mode, message