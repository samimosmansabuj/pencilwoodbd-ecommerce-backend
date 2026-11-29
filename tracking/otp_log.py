import logging
import uuid

from django.utils import timezone

from authentication.utils import normalize_bd_phone, phone_lookup_variants, get_client_identity, check_is_blocked

from .models import ActivityEvent, EVENT_TYPE, OTPAction, OTP_PURPOSE, VisitorProfile

logger = logging.getLogger(__name__)

OTP_OUTCOMES = [
    ("verified", "Entered OTP", "bg-success"),
    ("wrong", "Wrong OTP", "bg-warning text-dark"),
    ("not_entered", "Left without OTP", "bg-danger"),
    ("waiting", "Waiting for OTP", "bg-info text-dark"),
    ("send_failed", "SMS not sent", "bg-secondary"),
]
OTP_OUTCOME_META = {key: (label, badge) for key, label, badge in OTP_OUTCOMES}


def otp_actions_for_phone(phone, limit=10):
    variants = phone_lookup_variants(phone) or [phone]
    actions = list(OTPAction.objects.filter(phone__in=variants).select_related("order").order_by("-created_at")[:limit])
    for a in actions:
        a.outcome_label, a.outcome_badge = OTP_OUTCOME_META[a.outcome]
    return actions


def attach_latest_otp(attempts):
    attempts = list(attempts)
    phones = set()
    for attempt in attempts:
        phones.update(phone_lookup_variants(attempt.phone) or [attempt.phone])
    latest = {}
    for action in OTPAction.objects.filter(phone__in=phones).order_by("created_at"):
        latest[action.phone] = action
    for attempt in attempts:
        action = next((latest[p] for p in (phone_lookup_variants(attempt.phone) or [attempt.phone]) if p in latest), None)
        attempt.otp = action
        if action:
            action.outcome_label, action.outcome_badge = OTP_OUTCOME_META[action.outcome]
    return attempts


def _detect_purpose(request, phone, ip, device_hash):
    from site_app.models import OrderOTPSetting

    explicit = str(request.data.get("purpose") or "").strip().lower()
    if explicit in OTP_PURPOSE.values:
        return explicit, OrderOTPSetting.get_solo()
    cfg = OrderOTPSetting.get_solo()
    if check_is_blocked(ip, device_hash, phone=phone):
        return OTP_PURPOSE.BLOCKED, cfg
    if cfg.otp_all or cfg.otp_ecom or cfg.otp_landing or cfg.otp_external or (
        cfg.otp_landing_pages.exists() or cfg.otp_external_pages.exists()
    ):
        return OTP_PURPOSE.ORDER, cfg
    return OTP_PURPOSE.OTHER, cfg


def _find_visitor(request, customer):
    raw = request.data.get("visitor_id") or request.META.get("HTTP_X_VISITOR_ID")
    if raw:
        try:
            visitor = VisitorProfile.objects.filter(visitor_id=uuid.UUID(str(raw))).first()
        except ValueError:
            visitor = None
        if visitor:
            return visitor
    if customer:
        return VisitorProfile.objects.filter(customer=customer).order_by("-last_seen").first()
    return None


def _products_snapshot(data):
    raw = data.get("products") or data.get("items") or []
    if not isinstance(raw, list):
        return []
    lines = []
    for p in raw:
        if not isinstance(p, dict):
            continue
        pid = p.get("id") or p.get("product_id")
        if not pid:
            continue
        line = {"id": pid, "quantity": p.get("quantity", 1)}
        if p.get("variant_id"):
            line["variant_id"] = p["variant_id"]
        lines.append(line)
    return lines


def _short(value, size):
    value = (str(value).strip() if value not in (None, "") else "")
    return value[:size] or None


def log_otp_sent(request, phone, ok, response=None, error=""):
    try:
        from authentication.account_merge import customers_by_phone
        from order.models import OrderAttempt

        phone = normalize_bd_phone(phone) or str(phone or "")
        ip, user_agent, device_hash = get_client_identity(request)
        purpose, cfg = _detect_purpose(request, phone, ip, device_hash)
        data = request.data
        customer = customers_by_phone(phone).first() if phone else None
        visitor = _find_visitor(request, customer)
        attempt = (
            OrderAttempt.objects.filter(phone__in=phone_lookup_variants(phone) or [phone])
            .order_by("-updated_at").first()
        )
        customer_data = data.get("customer") if isinstance(data.get("customer"), dict) else {}

        def pick(key, attempt_field=None):
            value = data.get(key) or customer_data.get(key)
            if value in (None, "") and attempt:
                value = getattr(attempt, attempt_field or key, None)
            return value

        page_url = data.get("page_url") or request.META.get("HTTP_REFERER") or request.META.get("HTTP_ORIGIN") or ""
        action = OTPAction.objects.create(
            phone=phone,
            purpose=purpose,
            otp_setting_on=bool(
                cfg.otp_all or cfg.otp_ecom or cfg.otp_landing or cfg.otp_external
            ),
            send_ok=bool(ok),
            send_error=str(error or "")[:500],
            sms_response=response if isinstance(response, (dict, list)) else None,
            visitor=visitor,
            customer=customer,
            order_attempt=attempt,
            name=_short(pick("name"), 255),
            address=_short(pick("address"), 255),
            district=_short(pick("district"), 255),
            products=_products_snapshot(data) or (list(attempt.products or []) if attempt else []),
            source=_short(pick("source"), 100),
            landing_page_code=_short(data.get("landing_page_code"), 100),
            utm_source=_short(pick("utm_source"), 100),
            utm_medium=_short(pick("utm_medium"), 100),
            utm_campaign=_short(pick("utm_campaign"), 255),
            ip_address=ip or None,
            user_agent=(user_agent or "")[:1000],
            device_hash=device_hash or "",
            page_url=page_url[:500],
        )
        if visitor:
            ActivityEvent.objects.create(
                visitor=visitor,
                customer=customer,
                event_type=EVENT_TYPE.OTP_SENT,
                page_url=page_url[:500],
                meta={"phone": phone, "purpose": purpose, "send_ok": bool(ok), "otp_action_id": action.pk},
                ip_address=ip or None,
            )
        return action
    except Exception:
        logger.exception("OTP send could not be logged")
        return None


def record_otp_input(phone, code, verified, purpose=None):
    try:
        if not code or not str(code).strip():
            return
        phone = normalize_bd_phone(phone) or str(phone or "")
        action = OTPAction.objects.filter(phone=phone, send_ok=True).order_by("-created_at").first()
        if not action or action.is_verified:
            return
        now = timezone.now()
        action.entered_count += 1
        action.first_entered_at = action.first_entered_at or now
        if purpose in OTP_PURPOSE.values:
            action.purpose = purpose
        if verified:
            action.is_verified = True
            action.verified_at = now
        else:
            action.wrong_count += 1
        action.save()
        if verified and action.visitor_id:
            ActivityEvent.objects.create(
                visitor_id=action.visitor_id,
                customer_id=action.customer_id,
                event_type=EVENT_TYPE.OTP_VERIFIED,
                meta={"phone": phone, "purpose": action.purpose, "otp_action_id": action.pk},
                ip_address=action.ip_address,
            )
    except Exception:
        logger.exception("OTP input could not be logged")
