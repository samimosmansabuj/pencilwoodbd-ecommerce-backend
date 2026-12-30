from http import HTTPStatus
import json
import json as pyjson
import hashlib
import logging
import time
import uuid
from decimal import Decimal
from datetime import timedelta
from urllib.parse import urlparse

from django.utils.http import url_has_allowed_host_and_scheme
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse, HttpResponse, QueryDict, Http404, HttpResponseForbidden
from django.views import View
from django.views.generic import DeleteView
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from datetime import datetime
from django.utils import timezone
from django.utils.text import slugify
from django.urls import reverse_lazy, reverse

from pencilwoodbd.extra_module import parse_decimal
from authentication.utils import normalize_bd_phone
from pencilwoodbd.choices import (
    USER_TYPE, STATUS, DELIVERY_TYPE, ORDER_REQUEST_STATUS, PAYMENT_TYPE,
    PAYMENT_STATUS, ORDER_REQUEST_WORK_STATUS, ORDER_SOURCE,
)

# Models
from tracking.otp_log import attach_latest_otp, otp_actions_for_phone
from tracking.where import attach_where
from .export_views import OrderExportCSVView
from .models import Order, OrderRequest, OrderItem, OrderRequestItem, Shipment, TelegramBotConfig, OrderAttempt, OrderActivityLog, OrderAutoAssignSetting
from product.models import Product, ProductVariant, Category
from authentication.courier_restricted import clear_restricted_count, restricted_new_count, restricted_watermark
from authentication.models import CourierCheckSettings, CourierRestrictedAttempt, CustomUser, Customer, OrderTrackRecord
from site_app.models import DeliveryOption

# Utilities
from .utils import PathaoParcelAPI, SteadFastParcelAPI, confirmed_today_filter, apply_default_assignee

from dashbaord.views import DashboardView

from site_app.bd_districts import BD_DISTRICTS
from pencilwoodbd.choices import SALES_CHANNEL
from product.channels import channel_for_products


def resolve_customer(phone, name, company, second_phone, email):
    customer, created = Customer.objects.get_or_create(
        phone=phone,
        defaults={
            "company": company or None,
            "name": name,
            "second_phone": second_phone or None,
            "email": email or None,
        },
    )
    if not created:
        changed = False
        for field, value in (("company", company), ("second_phone", second_phone), ("email", email)):
            if value and not getattr(customer, field):
                setattr(customer, field, value)
                changed = True
        if changed:
            customer.save()
    return customer


def customer_snapshot(company, second_phone, email):
    return {
        "customer_company": company or "",
        "customer_second_phone": second_phone or "",
        "customer_email": email or "",
    }
from campaigns.order_display import attach_campaign_summary
from campaigns.models import Campaign
from campaigns.order_display import campaign_item_rows, delivery_rule_view, delivery_view

def build_variants_by_product(products):
    data = {}
    for product in products:
        variants = product.variants.filter(is_active=True)
        if variants.exists():
            data[str(product.id)] = [
                {
                    "id": v.id,
                    "attributes": v.attributes,
                    "price": str(v.price),
                    "discount_price": str(v.discount_price),
                    "inventory_quantity": v.inventory_quantity,
                    "sku": v.sku,
                }
                for v in variants
            ]
    return data


def get_assignable_users():
    return CustomUser.objects.filter(
        user_type__in=[
            USER_TYPE.STAFF,
            USER_TYPE.ADMIN,
            USER_TYPE.SUPER_ADMIN,
        ]
    ).order_by("username")


DUPLICATE_SUBMIT_WINDOW_SECONDS = 120


def _items_signature(items):
    sig = set()
    for it in items:
        sig.add((int(it["product_id"]), int(it["variant_id"]) if it.get("variant_id") else None, int(it.get("quantity", 1))))
    return sig


logger = logging.getLogger("order.duplicate")


def _clean_submit_token(raw):
    """Return the form's one-time token as a UUID, or None if missing / malformed."""
    try:
        return uuid.UUID(str(raw or "").strip())
    except (ValueError, AttributeError, TypeError):
        return None


def _log_blocked_duplicate(request, reason, existing, token=None, label="order request"):
    logger.warning(
        "Duplicate %s blocked (%s): user=%s existing=#%s token=%s ip=%s ua=%s",
        label,
        reason,
        getattr(request.user, "pk", None),
        getattr(existing, "pk", None),
        token,
        request.META.get("HTTP_X_FORWARDED_FOR") or request.META.get("REMOTE_ADDR"),
        (request.META.get("HTTP_USER_AGENT") or "")[:120],
    )


def _client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    return (xff.split(",")[0].strip() if xff else request.META.get("REMOTE_ADDR")) or "-"


def _short_device(ua):
    ua = ua or ""
    if "Edg/" in ua: browser = "Edge"
    elif "OPR/" in ua or "Opera" in ua: browser = "Opera"
    elif "Firefox/" in ua: browser = "Firefox"
    elif "Chrome/" in ua: browser = "Chrome"
    elif "Safari/" in ua: browser = "Safari"
    else: browser = "Unknown browser"
    if "Windows" in ua: os_name = "Windows"
    elif "Android" in ua: os_name = "Android"
    elif "iPhone" in ua or "iPad" in ua: os_name = "iOS"
    elif "Mac OS" in ua: os_name = "Mac"
    elif "Linux" in ua: os_name = "Linux"
    else: os_name = "Unknown OS"
    return f"{browser} on {os_name}"


def _fmt_seconds(sec):
    if sec is None:
        return "unknown"
    if sec < 90:
        return f"{sec}s"
    if sec < 5400:
        return f"{sec // 60}m"
    return f"{sec // 3600}h {(sec % 3600) // 60}m"


def build_request_audit(request, token=None):
    ua = request.META.get("HTTP_USER_AGENT", "") or ""
    open_secs = None
    try:
        open_secs = max(0, int(time.time()) - int(request.POST.get("form_opened_at")))
    except (TypeError, ValueError):
        pass
    sid = request.session.session_key or ""
    return {
        "ip": _client_ip(request),
        "device": _short_device(ua),
        "user_agent": ua[:200],
        "referer": (request.META.get("HTTP_REFERER") or "")[:200],
        "origin": (request.META.get("HTTP_ORIGIN") or "")[:100],
        "session": hashlib.sha1(sid.encode()).hexdigest()[:8] if sid else "",
        "token": str(token) if token else "",
        "form_open_seconds": open_secs,
        "submitted_at": timezone.now().isoformat(),
    }


def audit_summary(audit):
    from urllib.parse import urlparse
    ref_path = urlparse(audit.get("referer") or "").path or "-"
    token = (audit.get("token") or "")[:8] or "-"
    return (
        f"Saved from form #{token} (new page load) | form was open {_fmt_seconds(audit.get('form_open_seconds'))} | "
        f"opened from {ref_path} | {audit.get('device')} | IP {audit.get('ip')}"
    )


def find_recent_duplicate_request(user, customer, shipping_address, items):
    since = timezone.now() - timedelta(seconds=DUPLICATE_SUBMIT_WINDOW_SECONDS)
    try:
        wanted = _items_signature(items)
    except (KeyError, TypeError, ValueError):
        return None
    qs = OrderRequest.objects.filter(
        created_by=user, customer=customer, shipping_address=shipping_address, created_at__gte=since,
    ).order_by("-created_at")
    for obj in qs:
        saved = {(i.product_id, i.variant_id, i.quantity) for i in obj.request_items.all()}
        if saved == wanted:
            return obj
    return None


def find_recent_duplicate_order(user, customer, shipping_address, items):
    since = timezone.now() - timedelta(seconds=DUPLICATE_SUBMIT_WINDOW_SECONDS)
    try:
        wanted = _items_signature(items)
    except (KeyError, TypeError, ValueError):
        return None
    qs = Order.objects.filter(
        created_by=user, customer=customer, shipping_address=shipping_address, created_at__gte=since,
    ).order_by("-created_at")
    for obj in qs:
        saved = {(i.product_id, i.variant_id, i.quantity) for i in obj.order_items.all()}
        if saved == wanted:
            return obj
    return None


class AddOrderView(LoginRequiredMixin, View):
    login_url = "admin_login"
    template_name = "db_order/add_order.html"

    def get(self, request):
        products = Product.objects.prefetch_related("variants").order_by("name")
        assignable_users = get_assignable_users()
        context = {
            "products": products,
            "categories": Category.objects.order_by("name"),
            "status_choices": STATUS.choices,
            "variants_by_product_json": pyjson.dumps(build_variants_by_product(products)),
            "assignable_users": assignable_users,
            "source_choices": ORDER_SOURCE.choices,
            "existing_items_json": "[]",
            "is_update": False,
            "bd_districts": BD_DISTRICTS,
            "delivery_types": DELIVERY_TYPE.choices,
            "payment_types": PAYMENT_TYPE.choices,
            "submit_token": str(uuid.uuid4()),
        }
        quotation_id = request.GET.get("quotation")
        sample_id = request.GET.get("sample")
        if quotation_id or sample_id:
            from quotation.models import Quotation, SampleRecord
            from quotation.services import build_order_prefill
            try:
                if sample_id:
                    prefill, prefill_items = build_order_prefill(sample=get_object_or_404(SampleRecord, pk=sample_id))
                else:
                    prefill, prefill_items = build_order_prefill(quotation=get_object_or_404(Quotation, pk=quotation_id))
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect(request.META.get("HTTP_REFERER") or "order_list")
            context["prefill"] = prefill
            context["prefill_json"] = pyjson.dumps(prefill)
            context["existing_items_json"] = pyjson.dumps(prefill_items)
        return render(request, self.template_name, context)

    def post(self, request):
        is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        submit_token = _clean_submit_token(request.POST.get("submit_token"))
        try:
            with transaction.atomic():
                data = request.POST

                company = data.get("company", "").strip()
                name = data.get("name", "").strip()
                email = data.get("email", "").strip()
                phone = data.get("phone", "").strip()
                second_phone = data.get("second_phone", "").strip()

                valid_sources = [c[0] for c in ORDER_SOURCE.choices]
                source = data.get("source", ORDER_SOURCE.OTHERS).strip()
                if source not in valid_sources:
                    source = ORDER_SOURCE.OTHERS

                if not name:
                    if is_ajax:
                        return JsonResponse({"status": False, "message": "Customer name is required."}, status=400)
                    messages.error(request, "Customer name is required.")
                    return redirect("add_order")

                if not phone:
                    if is_ajax:
                        return JsonResponse({"status": False, "message": "Phone number is required."}, status=400)
                    messages.error(request, "Phone number is required.")
                    return redirect("add_order")

                normalized_phone = normalize_bd_phone(phone)
                if not normalized_phone:
                    msg = "Invalid phone number. Must be 11 digits starting with 01 (or 8801 + 9 digits)."
                    if is_ajax:
                        return JsonResponse({"status": False, "message": msg}, status=400)
                    messages.error(request, msg)
                    return redirect("add_order")
                phone = normalized_phone

                customer = resolve_customer(phone, name, company, second_phone, email)

                shipping_address = data.get("shipping_address", "").strip()
                district = data.get("district", "").strip()
                valid_districts = list(BD_DISTRICTS)
                if district not in valid_districts:
                    district = None
                note = data.get("note", "").strip()
                special_instructions = data.get("special_instructions", "").strip()

                work_assign_id = data.get("work_assign") or None
                assigned_user = None

                if work_assign_id:
                    assigned_user = get_assignable_users().filter(
                        id=work_assign_id
                    ).first()

                payment_type = data.get("payment_type", PAYMENT_TYPE.COD)
                delivery_type = data.get("delivery_type", DELIVERY_TYPE.HOME_DELIVERY)
                status = data.get("status", STATUS.NEW)
                is_urgent = data.get("is_urgent") == "on"

                order_created_date = data.get("order_created_date") or None
                delivery_date = data.get("delivery_date") or None

                shipping_total = parse_decimal(data.get("shipping_total"))
                advance_amount = parse_decimal(data.get("advance_amount"))
                extra_discount = parse_decimal(data.get("extra_discount"))

                design_file = request.FILES.get("design_file")

                try:
                    items = json.loads(data.get("items", "[]"))
                except json.JSONDecodeError:
                    if is_ajax:
                        return JsonResponse({"status": False, "message": "Invalid product data."}, status=400)
                    messages.error(request, "Invalid product data.")
                    return redirect("add_order")

                if not items:
                    if is_ajax:
                        return JsonResponse({"status": False, "message": "Please add at least one product."}, status=400)
                    messages.error(request, "Please add at least one product.")
                    return redirect("add_order")

                if submit_token:
                    already = Order.objects.filter(submit_token=submit_token).first()
                    if already:
                        _log_blocked_duplicate(request, "same token", already, submit_token, label="order")
                        dup_msg = f"This order was already created ({already.order_id}). Duplicate submit ignored."
                        if is_ajax:
                            return JsonResponse({"status": False, "message": dup_msg, "redirect_url": reverse("order_list")}, status=409)
                        messages.warning(request, dup_msg)
                        return redirect("order_list")

                duplicate = find_recent_duplicate_order(request.user, customer, shipping_address, items)
                if duplicate:
                    _log_blocked_duplicate(request, "same content", duplicate, submit_token, label="order")
                    dup_msg = f"This order was already created just now ({duplicate.order_id}). Duplicate submit ignored."
                    if is_ajax:
                        return JsonResponse({"status": False, "message": dup_msg, "redirect_url": reverse("order_list")}, status=409)
                    messages.warning(request, dup_msg)
                    return redirect("order_list")

                order = Order.objects.create(
                    submit_token=submit_token,
                    customer=customer,
                    customer_name=name[:100],
                    whatsapp=data.get("whatsapp", "").strip()[:20],
                    **customer_snapshot(company, second_phone, email),
                    shipping_address=shipping_address,
                    district=district,
                    note=note,
                    staff_note=data.get("staff_note", "").strip(),
                    special_instructions=special_instructions or None,
                    work_assign=assigned_user.username if assigned_user else None,
                    payment_type=payment_type,
                    delivery_type=delivery_type,
                    shipping_total=shipping_total,
                    advance_amount=advance_amount,
                    extra_discount=extra_discount,
                    payment_status=PAYMENT_STATUS.Unpaid,
                    status=status,
                    is_urgent=is_urgent,
                    order_created_date=order_created_date,
                    delivery_date=delivery_date,
                    design_file=design_file,
                    source=source,
                    created_by=request.user,
                    updated_by=request.user,
                )

                grand_total = shipping_total
                order.channel = channel_for_products(
                    Product.objects.filter(id__in=[item["product_id"] for item in items]))

                for item in items:
                    product = get_object_or_404(Product, id=item["product_id"])
                    variant = None
                    if item.get("variant_id"):
                        variant = get_object_or_404(ProductVariant, id=item["variant_id"], product=product)

                    quantity = max(int(item.get("quantity", 1)), 1)

                    if variant:
                        if variant.inventory_quantity < quantity:
                            raise Exception(f"Insufficient stock for {product.name} ({variant}).")
                        default_price = variant.price
                        default_discount_price = variant.discount_price
                    else:
                        if product.inventory_quantity < quantity:
                            raise Exception(f"Insufficient stock for {product.name}.")
                        default_price = product.price
                        default_discount_price = product.discount_price

                    manually_edited = bool(item.get("price_manually_edited"))
                    is_new_gift = bool(item.get("is_gift"))
                    if is_new_gift:
                        manually_edited = False
                        price = Decimal("0")
                        discount_price = Decimal("0")
                        final_price = Decimal("0")
                    elif manually_edited and item.get("unit_price") is not None:
                        manual_unit_price = parse_decimal(item.get("unit_price"))
                        price = manual_unit_price
                        discount_price = manual_unit_price
                        final_price = manual_unit_price
                    else:
                        price = default_price
                        discount_price = default_discount_price
                        final_price = discount_price if discount_price else price

                    line_total = final_price * quantity

                    OrderItem.objects.create(
                        order=order,
                        product=product,
                        variant=variant,
                        quantity=quantity,
                        price=price,
                        discount_price=discount_price,
                        price_manually_edited=manually_edited,
                        customization_note=(
                            None if is_new_gift
                            else (str(item.get("customization_note") or "").strip()[:1000] or None)
                        ),
                        snapshot=(
                            {"is_gift": True, "gift_type": "FREE", "gift_value": 0, "source": "manual"}
                            if is_new_gift else {}
                        ),
                    )

                    grand_total += line_total

                grand_total -= extra_discount
                if grand_total < 0:
                    grand_total = Decimal("0")

                order.total_cost = grand_total
                order.save(update_fields=["total_cost", "channel"])

                OrderActivityLog.log(
                    action="Order created",
                    order=order,
                    user=request.user,
                )

                if data.get("quotation_id") or data.get("sample_id"):
                    from quotation.services import mark_converted
                    mark_converted(data.get("quotation_id") or None, data.get("sample_id") or None, order, request.user)

                if is_ajax:
                    return JsonResponse({
                        "status": True,
                        "message": f"Order {order.order_id} created successfully.",
                        "redirect_url": reverse("order_list"),
                    }, status=201)
                else:
                    messages.success(request, f"Order {order.order_id} created successfully. Redirecting…")
                    return redirect("order_list")
        except IntegrityError as e:
            already = Order.objects.filter(submit_token=submit_token).first() if submit_token else None
            if already:
                _log_blocked_duplicate(request, "db unique", already, submit_token, label="order")
                dup_msg = f"This order was already created ({already.order_id}). Duplicate submit ignored."
                if is_ajax:
                    return JsonResponse({"status": False, "message": dup_msg, "redirect_url": reverse("order_list")}, status=409)
                messages.warning(request, dup_msg)
                return redirect("order_list")
            if is_ajax:
                return JsonResponse({"status": False, "message": str(e)}, status=400)
            messages.error(request, str(e))
            return redirect("add_order")
        except Exception as e:
            if is_ajax:
                return JsonResponse({"status": False, "message": str(e)}, status=400)
            messages.error(request, str(e))
            return redirect("add_order")


def mark_parcel_requested(order, user=None):
    before_booking = [
        STATUS.NEW, STATUS.FOLLOW_UP, STATUS.CONFIRMED,
        STATUS.HOLD, STATUS.TOKEN_PRINT, STATUS.READY_TO_SHIP,
    ]
    if order.status not in before_booking:
        return
    order.status = STATUS.PARCEL_REQUESTED
    fields = ["status"]
    if user is not None and getattr(user, "is_authenticated", False):
        order.updated_by = user
        fields.append("updated_by")
    order.save(update_fields=fields)
    OrderActivityLog.log(
        action=f"Status changed to {order.get_status_display()} (courier parcel requested)",
        order=order,
        user=user if getattr(user, "is_authenticated", False) else None,
    )


class OrderView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def status_wise_order_count(self):
        qs = (
            Order.objects
            .values("status")
            .annotate(total=Count("id"))
        )

        order_count = {
            status: 0
            for status, _ in STATUS.choices
        }

        for row in qs:
            order_count[row["status"]] = row["total"]

        order_count["all"] = sum(
            v for k, v in order_count.items()
        )

        order_count["urgent"] = Order.objects.filter(is_urgent=True).exclude(
            status__in=[STATUS.DELIVERED, STATUS.CANCELLED, STATUS.RETURNED, STATUS.REFUNDED]
        ).count()
        return order_count

    def apply_common_filters(self, orders, request):
        search = request.GET.get("q", "").strip()
        product_slug = request.GET.get("product")
        start_date = request.GET.get("start_date")
        end_date = request.GET.get("end_date")
        updated_by_id = request.GET.get("updated_by")

        if product_slug:
            orders = orders.filter(
                Q(order_items__product__slug=product_slug)
                | Q(order_items__variant__product__slug=product_slug)
            ).distinct()

        channel = request.GET.get("channel")
        if channel in SALES_CHANNEL.values:
            orders = orders.filter(channel=channel)

        campaign_id = (request.GET.get("campaign") or "").strip()
        if campaign_id.isdigit():
            orders = orders.filter(order_items__campaign_id=int(campaign_id)).distinct()

        if start_date and end_date:
            orders = orders.filter(created_at__date__gte=start_date, created_at__date__lte=end_date)
        elif start_date:
            orders = orders.filter(created_at__date=start_date)
        elif end_date:
            orders = orders.filter(created_at__date__lte=end_date)

        if updated_by_id:
            orders = orders.filter(updated_by_id=updated_by_id)

        assigned_id = request.GET.get("assigned")
        if assigned_id and assigned_id.isdigit():
            assignee = CustomUser.objects.filter(id=assigned_id).first()
            orders = orders.filter(work_assign=assignee.username) if assignee else orders.none()

        if search:
            orders = orders.filter(
                Q(order_id__icontains=search)
                | Q(customer__name__icontains=search)
                | Q(customer_name__icontains=search)
                | Q(customer__company__icontains=search)
                | Q(customer_company__icontains=search)
                | Q(customer__phone__icontains=search)
                | Q(shipping_address__icontains=search)
                | Q(status__iexact=search)
                | Q(payment_status__iexact=search)
                | Q(delivery_type__iexact=search)
            ).distinct()
        return orders

    PREFERRED_TAB_ORDER = [
        "new", "follow_up", "confirmed", "hold", "ready_to_ship", "parcel_requested",
        "shipped", "delivered", "cancelled", "token_print",
        "return_processing", "returned", "refunded",
    ]

    def build_status_tabs(self, request):
        base = self.apply_common_filters(Order.objects.all(), request).order_by()
        counts = {
            row["status"]: row["total"]
            for row in base.values("status").annotate(total=Count("id", distinct=True))
        }
        labels = {value: label for value, label in STATUS.choices}
        ordered = [s for s in self.PREFERRED_TAB_ORDER if s in labels]
        ordered += [s for s in labels if s not in ordered]

        tabs = [{"value": "all", "label": "All", "count": sum(counts.values())}]
        for value in ordered:
            tabs.append({"value": value, "label": str(labels[value]), "count": counts.get(value, 0)})

        urgent_count = (
            base.filter(is_urgent=True)
            .exclude(status__in=[STATUS.DELIVERED, STATUS.CANCELLED, STATUS.RETURNED, STATUS.REFUNDED])
            .values("id").distinct().count()
        )
        return tabs, urgent_count

    def get_order_queryset(self, request):
        order_status = request.GET.get("status")

        orders = (
            Order.objects
            .select_related("customer", "created_by", "updated_by")
            .prefetch_related(
                "order_items",
                "order_items__product",
                "order_items__variant",
            )
            .order_by("-created_at")
        )

        valid_status = {status for status, _ in STATUS.choices}

        if order_status in valid_status:
            orders = orders.filter(status=order_status)

        orders = self.apply_common_filters(orders, request)

        if request.GET.get("urgent") == "1":
            orders = orders.filter(is_urgent=True).exclude(
                status__in=[STATUS.DELIVERED, STATUS.CANCELLED, STATUS.RETURNED, STATUS.REFUNDED]
            )

        if request.GET.get("created_today") == "1":
            orders = orders.filter(created_at__date=timezone.localdate())

        if request.GET.get("hide_cancelled") == "1":
            orders = orders.exclude(status=STATUS.CANCELLED)

        if request.GET.get("unconfirmed") == "1":
            orders = orders.filter(status__in=[STATUS.NEW, STATUS.FOLLOW_UP])

        if request.GET.get("confirmed_today") == "1":
            orders = orders.filter(confirmed_today_filter())

        # Dashboard "Pending Orders": orders not booked with a courier yet
        if request.GET.get("pending") == "1":
            from dashbaord.reports import pending_orders
            orders = orders.filter(id__in=pending_orders().values("id"))

        try:
            per_page = int(request.GET.get("per_page", 10))
        except (TypeError, ValueError):
            per_page = 10

        page_number = request.GET.get("page", 1)

        paginator = Paginator(orders, per_page)
        orders = paginator.get_page(page_number)

        products = Product.objects.order_by("name")

        return (
            orders,
            paginator,
            per_page,
            page_number,
            products,
        )

    def get(self, request):
        (
            orders,
            paginator,
            per_page,
            page_number,
            products,
        ) = self.get_order_queryset(request)

        attach_campaign_summary(orders)

        default_assign_cfg = OrderAutoAssignSetting.objects.select_related("default_assignee").first()
        status_values = [value for value, _ in STATUS.choices]
        saved_statuses = [s for s in (default_assign_cfg.statuses if default_assign_cfg else []) if s in status_values]
        default_assign_from_status = min(saved_statuses, key=status_values.index) if saved_statuses else STATUS.NEW
        status_tabs, urgent_tab_count = self.build_status_tabs(request)

        context = {
            "orders": orders,
            "paginator": paginator,
            "per_page": per_page,
            "page_number": page_number,
            "order_count": self.status_wise_order_count(),
            "status_tabs": status_tabs,
            "urgent_tab_count": urgent_tab_count,
            "current_status": request.GET.get("status", "all"),
            "confirmed_today": request.GET.get("confirmed_today") == "1",
            "created_today": request.GET.get("created_today") == "1",
            "hide_cancelled": request.GET.get("hide_cancelled") == "1",
            "pending_booking": request.GET.get("pending") == "1",
            "current_search": request.GET.get("q", ""),
            "current_product_slug": request.GET.get("product", ""),
            "current_campaign": request.GET.get("campaign", ""),
            "current_channel": request.GET.get("channel", ""),
            "channel_choices": SALES_CHANNEL.choices,
            "campaign_options": Campaign.objects.order_by("-id").values("id", "title"),
            "start_date": request.GET.get("start_date", ""),
            "end_date": request.GET.get("end_date", ""),
            "current_updated_by": request.GET.get("updated_by", ""),
            "current_assigned": request.GET.get("assigned", ""),
            "products": products,
            "status_choices": STATUS.choices,
            "delivery_types": DELIVERY_TYPE.choices,
            "payment_types": PAYMENT_TYPE.choices,
            "staff_list": get_assignable_users(),
            "default_assign_cfg": default_assign_cfg,
            "default_assign_from_status": default_assign_from_status,
            "can_manage_default_assignee": request.user.user_type in [USER_TYPE.ADMIN, USER_TYPE.SUPER_ADMIN],
            "export_extra_columns": OrderExportCSVView.extra_column_options(),
        }

        if request.htmx:
            return render(request, "db_order/partial/partial_order_list.html", context)

        return render(request, "db_order/order_list.html", context)    


def _get_order_block_status(order):
    from authentication.models import OrderTrackRecord, BlockedIdentity

    track_record = OrderTrackRecord.objects.filter(order=order).order_by("-created_at").first()
    phone = order.customer.phone if order.customer else None

    query = Q()
    if track_record and track_record.ip_address:
        query |= Q(ip_address=track_record.ip_address)
    if track_record and track_record.device_hash:
        query |= Q(device_hash=track_record.device_hash)
    if phone:
        query |= Q(phone=phone)

    if not query:
        return None

    return BlockedIdentity.objects.filter(query, is_active=True).first()


class OrderStaffNoteView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, id):
        if not (request.user.is_superuser or get_assignable_users().filter(pk=request.user.pk).exists()):
            return HttpResponseForbidden()
        note = request.POST.get("staff_note", "").strip()
        if not Order.objects.filter(id=id).update(staff_note=note):
            raise Http404
        return HttpResponse("Saved")


class OrderDetailView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get_order(self, id):
        return get_object_or_404(
            Order.objects.select_related("customer").prefetch_related(
                "order_items", "order_items__product", "order_items__variant"
            ),
            id=id,
        )

    def get(self, request, id):
        order = self.get_order(id)

        products = Product.objects.prefetch_related("variants").order_by("name")
        assignable_users = get_assignable_users()

        existing_items_data = []
        for item in order.order_items.all():
            existing_items_data.append({
                "id": item.id,
                "product_id": item.product_id,
                "variant_id": item.variant_id,
                "product_name": item.product_name,
                "variant_label": ", ".join(
                    f"{k}: {v}" for k, v in (item.variant.attributes.items() if item.variant else {}.items())
                ) or None,
                "quantity": item.quantity,
                "unit_price": str(
                    item.discount_price if (item.snapshot or {}).get("is_gift")
                    else (item.discount_price or item.price or 0)
                ),
                "is_gift": bool((item.snapshot or {}).get("is_gift")),
                "price_manually_edited": item.price_manually_edited,
                "customization_note": item.customization_note or "",
                "customization_price": str(item.customization_unit_price),
            })

        orders = Order.objects.all().order_by("-created_at")
        dashboard_view = DashboardView()


        context = {
            "order": order,
            "campaign_items": campaign_item_rows(order),
            "campaign_delivery": delivery_view(order),
            "delivery_rule": delivery_rule_view(order),
            "is_update": True,
            "bd_districts": BD_DISTRICTS,
            "products": products,
            "categories": Category.objects.order_by("name"),
            "payment_types": PAYMENT_TYPE.choices,
            "delivery_types": DELIVERY_TYPE.choices,
            "status_choices": STATUS.choices,
            "variants_by_product_json": pyjson.dumps(build_variants_by_product(products)),
            "assignable_users": assignable_users,
            "existing_items_json": pyjson.dumps(existing_items_data),
            "source_choices": ORDER_SOURCE.choices,
            "staff_list": CustomUser.objects.filter(
                user_type__in=[USER_TYPE.STAFF, USER_TYPE.ADMIN, USER_TYPE.SUPER_ADMIN]
            ),
            "status_amounts": dashboard_view.get_status_amounts(orders),
            "today_order_count": dashboard_view.get_today_order_count(orders),
            "new_orders_count": dashboard_view.new_orders_count(orders),
            "total_orders": orders.count(),
            "new_order_request_count": dashboard_view.new_order_request_count(),
            "track_record": OrderTrackRecord.objects.filter(order=order).order_by("-created_at").first(),
            "identity_blocked": _get_order_block_status(order),
        }

        if request.htmx:
            return render(request, "db_order/partial/partial_order_detail.html", context)
        return render(request, "db_order/order_detail.html", context)


class OrderUpdateView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        order = get_object_or_404(Order, pk=pk)

        try:
            with transaction.atomic():
                data = request.POST

                new_name = data.get("name", "").strip()[:100] or order.display_customer_name
                new_company = data.get("company", order.display_company).strip()
                new_second_phone = data.get("second_phone", order.display_second_phone).strip()
                new_email = data.get("email", order.display_email).strip()
                new_phone = normalize_bd_phone((data.get("phone") or "").strip())
                if new_phone and (not order.customer or order.customer.phone != new_phone):
                    order.customer = resolve_customer(new_phone, new_name, new_company, new_second_phone, new_email)
                order.customer_name = new_name
                order.customer_company = new_company
                order.customer_second_phone = new_second_phone
                order.customer_email = new_email

                valid_sources = [c[0] for c in ORDER_SOURCE.choices]
                new_source = data.get("source", order.source)
                if new_source in valid_sources:
                    order.source = new_source

                work_assign_id = data.get("work_assign") or None
                assigned_user = None

                if work_assign_id:
                    assigned_user = get_assignable_users().filter(
                        id=work_assign_id
                    ).first()

                order.shipping_address = data.get("shipping_address", order.shipping_address).strip()
                new_district = data.get("district", "").strip()
                valid_districts = list(BD_DISTRICTS)
                if new_district in valid_districts:
                    order.district = new_district
                order.note = data.get("note", order.note)
                order.whatsapp = data.get("whatsapp", order.whatsapp).strip()[:20]
                order.special_instructions = data.get("special_instructions") or None
                order.work_assign = assigned_user.username if assigned_user else None
                order.payment_type = data.get("payment_type", order.payment_type)
                order.delivery_type = data.get("delivery_type", order.delivery_type)
                order.status = data.get("status", order.status)
                order.is_urgent = data.get("is_urgent") == "on"
                order.order_created_date = data.get("order_created_date") or None
                order.delivery_date = data.get("delivery_date") or None
                order.shipping_total = parse_decimal(data.get("shipping_total"))
                order.advance_amount = parse_decimal(data.get("advance_amount"))
                order.extra_discount = parse_decimal(data.get("extra_discount"))

                delete_design_file = data.get("delete_design_file")
                if delete_design_file:
                    if order.design_file:
                        order.design_file.delete(save=False)
                    order.design_file = None

                new_design_file = request.FILES.get("design_file")
                if new_design_file:
                    order.design_file = new_design_file

                try:
                    items = json.loads(data.get("items", "[]"))
                except json.JSONDecodeError:
                    messages.error(request, "Invalid product data.")
                    return redirect("order_detail", id=pk)

                if not items:
                    messages.error(request, "Please add at least one product.")
                    return redirect("order_detail", id=pk)

                old_items_by_id = {oi.id: oi for oi in order.order_items.all()}

                order.order_items.all().delete()

                order.channel = channel_for_products(
                    Product.objects.filter(id__in=[item["product_id"] for item in items]), current=order.channel)

                grand_total = order.shipping_total

                for item in items:
                    product = get_object_or_404(Product, id=item["product_id"])
                    variant = None
                    if item.get("variant_id"):
                        variant = get_object_or_404(ProductVariant, id=item["variant_id"], product=product)

                    quantity = max(int(item.get("quantity", 1)), 1)
                    default_price = variant.price if variant else product.price
                    default_discount_price = variant.discount_price if variant else product.discount_price

                    old_item = None
                    raw_item_id = item.get("item_id")
                    if raw_item_id:
                        try:
                            old_item = old_items_by_id.get(int(raw_item_id))
                        except (TypeError, ValueError):
                            old_item = None
                    if old_item and (
                        old_item.product_id != product.id
                        or old_item.variant_id != (variant.id if variant else None)
                    ):
                        old_item = None

                    old_snapshot = (old_item.snapshot if old_item else None) or {}
                    old_campaign_fields = {
                        f: getattr(old_item, f) for f in (
                            "campaign_id", "campaign_name", "regular_price", "product_sale_price", "base_price_used",
                            "campaign_discount_type", "campaign_discount_value", "campaign_savings_amount",
                            "campaign_savings_percent",
                        )
                    } if old_item else {}
                    is_new_gift = old_item is None and bool(item.get("is_gift"))
                    if is_new_gift:
                        old_snapshot = {"is_gift": True, "gift_type": "FREE", "gift_value": 0, "source": "manual"}
                    is_gift_line = bool(old_snapshot.get("is_gift"))

                    manually_edited = bool(item.get("price_manually_edited"))
                    if is_new_gift:
                        manually_edited = False
                        price = Decimal("0")
                        discount_price = Decimal("0")
                        final_price = Decimal("0")
                    elif manually_edited and item.get("unit_price") is not None:
                        manual_unit_price = parse_decimal(item.get("unit_price"))
                        price = manual_unit_price
                        discount_price = manual_unit_price
                        final_price = manual_unit_price
                    elif old_item is not None:
                        price = old_item.price if old_item.price is not None else Decimal("0")
                        if is_gift_line:
                            discount_price = old_item.discount_price if old_item.discount_price is not None else Decimal("0")
                        else:
                            discount_price = old_item.discount_price or price
                        final_price = discount_price
                        manually_edited = old_item.price_manually_edited
                    else:
                        price = default_price
                        discount_price = default_discount_price or default_price
                        final_price = discount_price

                    line_total = final_price * quantity

                    OrderItem.objects.create(
                        order=order,
                        product=product,
                        variant=variant,
                        quantity=quantity,
                        price=price,
                        discount_price=discount_price,
                        price_manually_edited=manually_edited,
                        customization_note=(
                            (str(item.get("customization_note") or "").strip()[:1000] or None)
                            if "customization_note" in item
                            else (old_item.customization_note if old_item else None)
                        ),
                        snapshot=old_snapshot,
                        **old_campaign_fields,
                    )

                    grand_total += line_total

                order.has_campaign = order.order_items.filter(campaign_id__isnull=False).exists()

                grand_total -= (order.coupon_discount or Decimal("0"))
                grand_total -= order.extra_discount
                if grand_total < 0:
                    grand_total = Decimal("0")

                order.total_cost = grand_total
                order.updated_by = request.user
                order.save()

                OrderActivityLog.log(
                    action="Order details updated",
                    order=order,
                    user=request.user,
                )

                messages.success(request, f"Order {order.order_id} updated successfully.")
                return redirect("order_detail", id=pk)

        except Exception as e:
            messages.error(request, str(e))
            return redirect("order_detail", id=pk)


class OrderInvoiceView(View):
    def get_order(self, id):
        return get_object_or_404(Order, id=id)

    def get(self, request, id):
        print("id: ", id)
        order = self.get_order(id)
        if order:
            return render(request, "db_order/invoice.html", {"order": order})
        return redirect(request.META.get("HTTP_REFERER"))

class OrderBillView(View):
    def get_order(self, id):
        return get_object_or_404(Order, id=id)

    def get(self, request, id):
        order = self.get_order(id)
        if order:
            return render(request, "db_order/bill_a4.html", {"order": order})
        return redirect(request.META.get("HTTP_REFERER"))
    
class OrderStatusUpdateView(LoginRequiredMixin, View):
    login_url = "admin_login"

    # def post(self, request, pk):
    #     order = get_object_or_404(Order, pk=pk)
    #     new_status = request.POST.get("status")

    #     valid_statuses = [c[0] for c in STATUS.choices]
    #     if new_status not in valid_statuses:
    #         messages.error(request, "Invalid status selected.")
    #     else:
    #         order.status = new_status
    #         order.save(update_fields=["status"])
    #         messages.success(
    #             request,
    #             f"Order #{order.order_id} status updated to {order.get_status_display()}."
    #         )

    #     if request.htmx:
    #         order_view = OrderView()
    #         (
    #             orders,
    #             paginator,
    #             per_page,
    #             page_number,
    #             products,
    #         ) = order_view.get_order_queryset(request)

    #         context = {
    #             "orders": orders,
    #             "paginator": paginator,
    #             "per_page": per_page,
    #             "page_number": page_number,
    #             "order_count": order_view.status_wise_order_count(),
    #             "current_status": request.GET.get("status", "all"),
    #             "current_search": request.GET.get("q", ""),
    #             "current_product_slug": request.GET.get("product", ""),
    #             "start_date": request.GET.get("start_date", ""),
    #             "end_date": request.GET.get("end_date", ""),
    #             "products": products,
    #             "status_choices": STATUS.choices,
    #         }
    #         return render(request, "db_order/partial/partial_order_list.html", context)

    #     return redirect("order_list")

    def post(self, request, pk) -> JsonResponse:
        try:
            order = get_object_or_404(Order, pk=pk)
            new_status = request.POST.get("status")

            valid_statuses = [c[0] for c in STATUS.choices]
            if new_status not in valid_statuses:
                return JsonResponse({"success": False, "message": "Invalid status selected"})
            else:
                previous_status = order.status
                order.status = new_status
                update_fields = ["status", "updated_by"]
                order.updated_by = request.user
                if new_status == STATUS.CONFIRMED and previous_status != STATUS.CONFIRMED:
                    order.order_created_date = timezone.localdate()
                    update_fields.append("order_created_date")
                if new_status == STATUS.DELIVERED and not order.delivered_at:
                    order.delivered_at = timezone.now()
                    update_fields.append("delivered_at")
                order.save(update_fields=update_fields)

                OrderActivityLog.log(
                    action=f"Status changed to {order.get_status_display()}",
                    order=order,
                    user=request.user,
                )
            return JsonResponse({"success": True, "message": f"Order #{order.order_id} status updated to {order.get_status_display()}."})
        except Exception as e:
            return JsonResponse({"success": False, "message": f"{e}"})

# Order Request section


def create_order_from_request(order_request, user=None):
    if order_request.status not in [ORDER_REQUEST_STATUS.PENDING, ORDER_REQUEST_STATUS.APPROVED]:
        raise Exception("Only pending or approved requests can be converted.")

    if order_request.converted_order:
        raise Exception("This request has already been converted.")

    with transaction.atomic():
        order = Order.objects.create(
            channel=channel_for_products([item.product for item in order_request.request_items.all() if item.product]),
            customer=order_request.customer,
            customer_name=order_request.display_customer_name[:100],
            customer_company=order_request.display_company,
            customer_second_phone=order_request.display_second_phone,
            customer_email=order_request.display_email,
            shipping_address=order_request.shipping_address,
            district=order_request.district,
            note=order_request.note,
            special_instructions=order_request.special_instructions,
            work_assign=order_request.work_assign.username if order_request.work_assign else None,
            payment_type=order_request.payment_type,
            delivery_type=order_request.delivery_type,
            shipping_total=order_request.shipping_total,
            advance_amount=order_request.advance_amount,
            total_cost=order_request.total_cost,
            payment_status=PAYMENT_STATUS.Unpaid,
            status=STATUS.NEW,
            is_urgent=order_request.is_urgent,
            order_created_date=order_request.order_created_date,
            delivery_date=order_request.delivery_date,  # ADD
            design_file=order_request.design_file,
            source=order_request.source,
            created_by=user,
            updated_by=user,
        )

        for item in order_request.request_items.all():
            OrderItem.objects.create(
                order=order,
                product=item.product,
                variant=item.variant,
                product_name=item.product_name,
                sku=item.sku,
                quantity=item.quantity,
                price=item.price,
                discount_price=item.discount_price,
                snapshot=item.snapshot,
            )

        order_request.status = ORDER_REQUEST_STATUS.CONVERTED
        order_request.work_status = ORDER_REQUEST_WORK_STATUS.DONE
        order_request.converted_order = order
        order_request.converted_at = timezone.now()
        order_request.updated_by = user
        order_request.save(update_fields=["status", "work_status", "converted_order", "converted_at", "updated_by"])

        OrderActivityLog.log(
            action=f"Converted to Order #{order.order_id}",
            order_request=order_request,
            user=user,
        )
        OrderActivityLog.log(
            action=f"Order created from Order Request #{order_request.id}",
            order=order,
            user=user,
        )

    return order


class AddOrderRequestView(LoginRequiredMixin, View):
    login_url = "admin_login"
    template_name = "db_order_request/add_order_request.html"

    def get(self, request, pk=None):
        order_request = None
        existing_items_data = []

        if pk:
            order_request = get_object_or_404(
                OrderRequest.objects.select_related("customer", "work_assign").prefetch_related(
                    "request_items", "request_items__product", "request_items__variant"
                ),
                pk=pk,
            )
            for item in order_request.request_items.all():
                existing_items_data.append({
                    "id": item.id,
                    "product_id": item.product_id,
                    "variant_id": item.variant_id,
                    "product_name": item.product_name,
                    "variant_label": ", ".join(
                        f"{k}: {v}" for k, v in (item.variant.attributes.items() if item.variant else {}.items())
                    ) or None,
                    "quantity": item.quantity,
                    "unit_price": str(item.discount_price or item.price or 0),
                })

        products = Product.objects.prefetch_related("variants", "category").order_by("name")
        assignable_users = get_assignable_users()
        context = {
            "order_request": order_request,
            "is_update": bool(order_request),
            "bd_districts": BD_DISTRICTS,
            "products": products,
            "categories": Category.objects.all().order_by("name"),
            "payment_types": PAYMENT_TYPE.choices,
            "delivery_types": DELIVERY_TYPE.choices,
            "status_choices": ORDER_REQUEST_STATUS.choices,
            "variants_by_product_json": pyjson.dumps(build_variants_by_product(products)),
            "assignable_users": assignable_users,
            "existing_items_json": pyjson.dumps(existing_items_data),
            "source_choices": ORDER_SOURCE.choices,
            # new token on every load of the add form (not used when editing)
            "submit_token": "" if order_request else str(uuid.uuid4()),
            "form_opened_at": int(time.time()),
        }
        if getattr(request, "htmx", False):
            return render(request, "db_order_request/partial/add_order_request_content.html", context)
        return render(request, self.template_name, context)

    def post(self, request, pk=None):
        submit_token = None if pk else _clean_submit_token(request.POST.get("submit_token"))
        try:
            with transaction.atomic():
                data = request.POST

                if pk:
                    order_request = get_object_or_404(OrderRequest, pk=pk)
                    customer = order_request.customer
                else:
                    order_request = None
                    customer = None

                company = data.get("company", "").strip()
                name = data.get("name", "").strip()
                email = data.get("email", "").strip()
                phone = data.get("phone", "").strip()
                second_phone = data.get("second_phone", "").strip()

                valid_sources = [c[0] for c in ORDER_SOURCE.choices]
                source = data.get("source", ORDER_SOURCE.OTHERS).strip()
                if source not in valid_sources:
                    source = ORDER_SOURCE.OTHERS

                if not name:
                    messages.error(request, "Customer name is required.")
                    return redirect("add_order_request") if not pk else redirect("edit_order_request", pk=pk)
                if not phone:
                    messages.error(request, "Phone number is required.")
                    return redirect("add_order_request") if not pk else redirect("edit_order_request", pk=pk)

                normalized_phone = normalize_bd_phone(phone)
                if not normalized_phone:
                    messages.error(request, "Invalid phone number. Must be 11 digits starting with 01 (or 8801 + 9 digits).")
                    return redirect("add_order_request") if not pk else redirect("edit_order_request", pk=pk)
                phone = normalized_phone

                if not customer or customer.phone != phone:
                    customer = resolve_customer(phone, name, company, second_phone, email)

                shipping_address = data.get("shipping_address", "").strip()
                district = data.get("district", "").strip()
                valid_districts = list(BD_DISTRICTS)
                if district not in valid_districts:
                    district = None
                note = data.get("note", "").strip()
                special_instructions = data.get("special_instructions", "").strip()

                work_assign_id = data.get("work_assign") or None
                assigned_user = None
                if work_assign_id:
                    assigned_user = CustomUser.objects.filter(id=work_assign_id).first()

                is_urgent = data.get("is_urgent") == "on"

                order_created_date = data.get("order_created_date") or None
                delivery_date = data.get("delivery_date") or None

                shipping_total = parse_decimal(data.get("shipping_total"))
                advance_amount = parse_decimal(data.get("advance_amount"))

                design_file = request.FILES.get("design_file")

                try:
                    items = json.loads(data.get("items", "[]"))
                except json.JSONDecodeError:
                    messages.error(request, "Invalid product data.")
                    return redirect("add_order_request") if not pk else redirect("edit_order_request", pk=pk)

                if not items:
                    messages.error(request, "Please add at least one product.")
                    return redirect("add_order_request") if not pk else redirect("edit_order_request", pk=pk)

                if order_request:
                    order_request.customer = customer
                    order_request.customer_name = name[:100]
                    order_request.customer_company = company
                    order_request.customer_second_phone = second_phone
                    order_request.customer_email = email
                    order_request.shipping_address = shipping_address
                    order_request.district = district
                    order_request.note = note
                    order_request.special_instructions = special_instructions or None
                    order_request.work_assign = assigned_user
                    order_request.shipping_total = shipping_total
                    order_request.advance_amount = advance_amount
                    order_request.is_urgent = is_urgent
                    order_request.order_created_date = order_created_date
                    order_request.delivery_date = delivery_date
                    order_request.source = source
                    order_request.updated_by = request.user

                    delete_design_file = data.get("delete_design_file")
                    if delete_design_file:
                        if order_request.design_file:
                            order_request.design_file.delete(save=False)
                        order_request.design_file = None
                    if design_file:
                        order_request.design_file = design_file

                    order_request.request_items.all().delete()
                else:
                    # Same form load already saved? (double click, retry, back button, slow server)
                    if submit_token:
                        already = OrderRequest.objects.filter(submit_token=submit_token).first()
                        if already:
                            _log_blocked_duplicate(request, "same token", already, submit_token)
                            messages.warning(request, f"This request was already created (#{already.pk}). Duplicate submit ignored.")
                            return redirect("order_request_detail", id=already.pk)

                    duplicate = find_recent_duplicate_request(request.user, customer, shipping_address, items)
                    if duplicate:
                        _log_blocked_duplicate(request, "same content", duplicate, submit_token)
                        messages.warning(request, f"This request was already created just now (#{duplicate.pk}). Duplicate submit ignored.")
                        return redirect("order_request_detail", id=duplicate.pk)

                    order_request = OrderRequest.objects.create(
                        submit_token=submit_token,
                        customer=customer,
                        customer_name=name[:100],
                        **customer_snapshot(company, second_phone, email),
                        shipping_address=shipping_address,
                        district=district,
                        note=note,
                        special_instructions=special_instructions or None,
                        work_assign=assigned_user,
                        shipping_total=shipping_total,
                        advance_amount=advance_amount,
                        status=ORDER_REQUEST_STATUS.PENDING,
                        is_urgent=is_urgent,
                        order_created_date=order_created_date,
                        design_file=design_file,
                        delivery_date=delivery_date,
                        source=source,
                        created_by=request.user,
                        updated_by=request.user,
                    )
                    order_request.metadata = {
                        **(order_request.metadata or {}),
                        "created_audit": build_request_audit(request, submit_token),
                    }

                grand_total = shipping_total

                for item in items:
                    product = Product.objects.get(id=item["product_id"])
                    variant = None
                    if item.get("variant_id"):
                        variant = ProductVariant.objects.get(id=item["variant_id"], product=product)

                    quantity = int(item.get("quantity", 1))

                    price = variant.price if variant else product.price
                    discount_price = variant.discount_price if variant else product.discount_price
                    final_price = discount_price if discount_price else price
                    total = final_price * quantity

                    OrderRequestItem.objects.create(
                        order_request=order_request,
                        product=product,
                        variant=variant,
                        quantity=quantity,
                        price=price,
                        discount_price=discount_price,
                    )

                    grand_total += total

                order_request.total_cost = grand_total
                order_request.save()

                OrderActivityLog.log(
                    action="Order Request updated" if pk else "Order Request created",
                    order_request=order_request,
                    user=request.user,
                )
                if not pk:
                    created_audit = (order_request.metadata or {}).get("created_audit")
                    if created_audit:
                        OrderActivityLog.log(
                            action=audit_summary(created_audit),
                            order_request=order_request,
                            user=request.user,
                        )

                if pk:
                    messages.success(request, f"Order Request #{order_request.id} updated successfully.")
                else:
                    messages.success(request, f"Order Request #{order_request.id} created successfully.")
                return redirect("order_request_detail", id=order_request.pk)

        except IntegrityError as e:
            already = OrderRequest.objects.filter(submit_token=submit_token).first() if submit_token else None
            if already:
                _log_blocked_duplicate(request, "db unique", already, submit_token)
                messages.warning(request, f"This request was already created (#{already.pk}). Duplicate submit ignored.")
                return redirect("order_request_detail", id=already.pk)
            messages.error(request, str(e))
            return redirect("add_order_request") if not pk else redirect("edit_order_request", pk=pk)

        except Exception as e:
            messages.error(request, str(e))
            return redirect("add_order_request") if not pk else redirect("edit_order_request", pk=pk)


class OrderRequestListView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def status_wise_request_count(self):
        qs = (
            OrderRequest.objects.values("status")
            .annotate(total=Count("id"))
        )

        request_count = {
            status: 0
            for status, _ in ORDER_REQUEST_STATUS.choices
        }

        for row in qs:
            request_count[row["status"]] = row["total"]

        request_count["all"] = sum(request_count.values())

        return request_count

    def work_status_tabs(self, request):
        counts = dict(
            self.filtered_requests(request, skip_work_status=True)
            .order_by()
            .values_list("work_status")
            .annotate(total=Count("id", distinct=True))
        )
        tabs = [
            {"value": value, "label": label, "count": counts.get(value, 0)}
            for value, label in ORDER_REQUEST_WORK_STATUS.choices
        ]
        return [{"value": "", "label": "All", "count": sum(counts.values())}] + tabs

    def filtered_requests(self, request, skip_work_status=False):

        status = request.GET.get("status")
        search = request.GET.get("q", "").strip()

        requests = (
            OrderRequest.objects
            .select_related(
                "customer",
                "converted_order",
                "updated_by",
            )
            .prefetch_related(
                "request_items",
            )
            .order_by("-created_at")
        )

        if status and status in [
            x[0] for x in ORDER_REQUEST_STATUS.choices
        ]:
            requests = requests.filter(status=status)

        updated_by_id = request.GET.get("updated_by")
        if updated_by_id:
            requests = requests.filter(updated_by_id=updated_by_id)

        assigned_id = request.GET.get("assigned")
        if assigned_id and assigned_id.isdigit():
            requests = requests.filter(work_assign_id=assigned_id)

        work_status = request.GET.get("work_status")
        if not skip_work_status and work_status in [
            x[0] for x in ORDER_REQUEST_WORK_STATUS.choices
        ]:
            requests = requests.filter(work_status=work_status)

        product_id = request.GET.get("product")
        if product_id and product_id.isdigit():
            requests = requests.filter(request_items__product_id=product_id).distinct()

        source = request.GET.get("source")
        if source in [x[0] for x in ORDER_SOURCE.choices]:
            requests = requests.filter(source=source)

        if search:
            requests = requests.filter(
                Q(customer__name__icontains=search)
                | Q(customer_name__icontains=search)
                | Q(customer__company__icontains=search)
                | Q(customer_company__icontains=search)
                | Q(customer__phone__icontains=search)
                | Q(shipping_address__icontains=search)
                | Q(status__icontains=search)
                | Q(id__icontains=search)
            ).distinct()

        start_date = request.GET.get("start_date")
        end_date = request.GET.get("end_date")

        if start_date and end_date:
            requests = requests.filter(
                created_at__date__gte=start_date,
                created_at__date__lte=end_date,
            )

        elif start_date:
            requests = requests.filter(
                created_at__date=start_date
            )

        elif end_date:
            requests = requests.filter(
                created_at__date__lte=end_date
            )

        return requests

    def get_request_queryset(self, request):
        requests = self.filtered_requests(request)

        page_number = request.GET.get("page", 1)
        per_page = int(request.GET.get("per_page", 10))

        paginator = Paginator(requests, per_page)
        requests = paginator.get_page(page_number)

        return (
            requests,
            paginator,
            per_page,
            page_number,
        )

    def product_summary(self, request, requests):
        product_id = request.GET.get("product")
        if not (product_id and product_id.isdigit()):
            return None

        request_items = OrderRequestItem.objects.filter(
            order_request__in=requests.order_by().values("id"),
            product_id=product_id,
        )
        order_items = OrderItem.objects.filter(product_id=product_id)

        start_date = request.GET.get("start_date")
        end_date = request.GET.get("end_date")
        if start_date and end_date:
            order_items = order_items.filter(
                order__created_at__date__gte=start_date,
                order__created_at__date__lte=end_date,
            )
        elif start_date:
            order_items = order_items.filter(order__created_at__date=start_date)
        elif end_date:
            order_items = order_items.filter(order__created_at__date__lte=end_date)

        return {
            "request_count": request_items.values("order_request_id").distinct().count(),
            "request_qty": request_items.aggregate(total=Sum("quantity"))["total"] or 0,
            "order_count": order_items.values("order_id").distinct().count(),
            "order_qty": order_items.aggregate(total=Sum("quantity"))["total"] or 0,
        }

    def build_context(self, request):
        (
            requests,
            paginator,
            per_page,
            page_number,
        ) = self.get_request_queryset(request)

        return {
            "requests": requests,
            "paginator": paginator,
            "per_page": per_page,
            "page_number": page_number,
            "request_count": self.status_wise_request_count(),
            "work_status_tabs": self.work_status_tabs(request),
            "current_status": request.GET.get("status", "all"),
            "current_search": request.GET.get("q", ""),
            "start_date": request.GET.get("start_date", ""),
            "end_date": request.GET.get("end_date", ""),
            "current_work_status": request.GET.get("work_status", ""),
            "current_updated_by": request.GET.get("updated_by", ""),
            "current_assigned": request.GET.get("assigned", ""),
            "current_product": request.GET.get("product", ""),
            "current_source": request.GET.get("source", ""),
            "product_summary": self.product_summary(request, self.filtered_requests(request)),
            "product_list": Product.objects.order_by("name").only("id", "name"),
            "staff_list": get_assignable_users(),
            "status_choices": ORDER_REQUEST_STATUS.choices,
            "work_status_choices": ORDER_REQUEST_WORK_STATUS.choices,
            "source_choices": ORDER_SOURCE.choices,
        }

    def get(self, request):
        context = self.build_context(request)

        if request.htmx:
            return render(
                request,
                "db_order_request/partial/partial_order_request_list.html",
                context,
            )

        return render(
            request,
            "db_order_request/order_request_list.html",
            context,
        )


class OrderRequestDetailView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get_request(self, id):
        return get_object_or_404(
            OrderRequest.objects.select_related(
                "customer",
                "converted_order",
                "work_assign",
            ).prefetch_related(
                "request_items",
                "request_items__product",
                "request_items__variant",
            ),
            id=id,
        )

    def get(self, request, id):
        order_request = self.get_request(id)

        context = {
            "order_request": order_request,
            "work_status_choices": ORDER_REQUEST_WORK_STATUS.choices,
            "source_choices": ORDER_SOURCE.choices,
            "staff_list": CustomUser.objects.filter(
                user_type__in=[
                    USER_TYPE.STAFF, 
                    USER_TYPE.ADMIN, 
                    USER_TYPE.SUPER_ADMIN
                    ]),
            "delivery_types": DELIVERY_TYPE.choices,
            "payment_types": PAYMENT_TYPE.choices,
        }

        if request.htmx:
            return render(
                request,
                "db_order_request/partial/partial_order_request_detail.html",
                context,
            )

        return render(
            request,
            "db_order_request/order_request_detail.html",
            context,
        )


class ApproveOrderRequestView(LoginRequiredMixin, View):
    
    login_url = "admin_login"

    def post(self, request, pk):
        order_request = get_object_or_404(OrderRequest, pk=pk)

        if order_request.status != ORDER_REQUEST_STATUS.PENDING:
            messages.error(request, "Only pending requests can be approved.")
            return redirect("order_request_detail", id=pk)

        order_request.status = ORDER_REQUEST_STATUS.APPROVED
        order_request.updated_by = request.user
        order_request.save(update_fields=["status", "updated_by"])
        OrderActivityLog.log(action="Order Request approved", order_request=order_request, user=request.user)
        messages.success(request, "Order Request approved. Set delivery date and charges to confirm the order.")
        return redirect("order_request_detail", id=pk)


class ConfirmOrderRequestView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        order_request = get_object_or_404(OrderRequest, pk=pk)

        if order_request.status != ORDER_REQUEST_STATUS.APPROVED:
            messages.error(request, "Only approved requests can be confirmed into an order.")
            return redirect("order_request_detail", id=pk)

        delivery_date = request.POST.get("delivery_date") or None
        shipping_total = parse_decimal(request.POST.get("shipping_total"))
        advance_amount = parse_decimal(request.POST.get("advance_amount"))
        delivery_type = request.POST.get("delivery_type", DELIVERY_TYPE.HOME_DELIVERY)
        payment_type = request.POST.get("payment_type", PAYMENT_TYPE.COD)

        if not delivery_date:
            messages.error(request, "Delivery date is required to confirm the order.")
            return redirect("order_request_detail", id=pk)

        order_request.delivery_date = delivery_date
        order_request.shipping_total = shipping_total
        order_request.advance_amount = advance_amount
        order_request.delivery_type = delivery_type
        order_request.payment_type = payment_type
        order_request.total_cost = (order_request.total_cost or Decimal("0")) + shipping_total
        order_request.save(update_fields=["delivery_date", "shipping_total", "advance_amount", "delivery_type", "payment_type", "total_cost"])

        try:
            order = create_order_from_request(order_request, user=request.user)
            messages.success(request, f"Order #{order.order_id} created successfully.")
        except Exception as e:
            messages.error(request, str(e))

        return redirect("order_request_detail", id=pk)


class RejectOrderRequestView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        order_request = get_object_or_404(OrderRequest, pk=pk)

        if order_request.status not in [ORDER_REQUEST_STATUS.PENDING, ORDER_REQUEST_STATUS.APPROVED]:
            messages.error(request, "Only pending requests can be rejected.")
            return redirect("order_request_detail", id=pk)

        order_request.status = ORDER_REQUEST_STATUS.CANCELLED
        order_request.updated_by = request.user
        order_request.save(update_fields=["status", "updated_by"])

        OrderActivityLog.log(action="Order Request rejected", order_request=order_request, user=request.user)

        messages.success(request, "Order Request cancelled successfully.")
        return redirect("order_request_detail", id=pk)


def render_request_list_after_update(request, pk):
    if getattr(request, "htmx", False):
        current_url = request.headers.get("HX-Current-URL", "")
        request.GET = QueryDict(urlparse(current_url).query)
        context = OrderRequestListView().build_context(request)
        return render(request, "db_order_request/partial/partial_order_request_list.html", context)

    return redirect("order_request_detail", id=pk)


class UpdateOrderRequestWorkStatusView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        order_request = get_object_or_404(OrderRequest, pk=pk)
        work_status = request.POST.get("work_status")

        valid = [x[0] for x in ORDER_REQUEST_WORK_STATUS.choices]
        if work_status not in valid:
            messages.error(request, "Invalid work status.")
        else:
            order_request.work_status = work_status
            order_request.updated_by = request.user
            order_request.save()

            OrderActivityLog.log(
                action=f"Work status changed to {dict(ORDER_REQUEST_WORK_STATUS.choices).get(work_status, work_status)}",
                order_request=order_request,
                user=request.user,
            )

            messages.success(request, "Work status updated.")

        return render_request_list_after_update(request, pk)


class UpdateOrderRequestAssignView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        order_request = get_object_or_404(OrderRequest, pk=pk)
        user_id = request.POST.get("work_assign")
        assigned_user = None

        if user_id:
            assigned_user = get_assignable_users().filter(id=user_id).first()
            if assigned_user is None:
                messages.error(request, "Invalid user.")
                return render_request_list_after_update(request, pk)

        order_request.work_assign = assigned_user
        order_request.updated_by = request.user
        order_request.save()

        name = (assigned_user.get_full_name() or assigned_user.username) if assigned_user else "Not Assigned"
        OrderActivityLog.log(
            action=f"Assigned user changed to {name}",
            order_request=order_request,
            user=request.user,
        )
        messages.success(request, "Assigned user updated.")

        return render_request_list_after_update(request, pk)


class UpdateOrderRequestSourceView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        order_request = get_object_or_404(OrderRequest, pk=pk)
        source = request.POST.get("source")

        if source not in [x[0] for x in ORDER_SOURCE.choices]:
            messages.error(request, "Invalid source.")
        else:
            order_request.source = source
            order_request.updated_by = request.user
            order_request.save()

            OrderActivityLog.log(
                action=f"Source changed to {source}",
                order_request=order_request,
                user=request.user,
            )
            messages.success(request, "Source updated.")

        return render_request_list_after_update(request, pk)


class OrderRequestDeleteView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        order_request = OrderRequest.objects.filter(pk=pk).first()
        if order_request is None:
            messages.error(request, "Order request does not exist.")
        else:
            try:
                order_request.delete()
                messages.success(request, f"Order request #{pk} deleted.")
            except Exception as exc:
                messages.error(request, f"Could not delete request: {exc}")
        nxt = request.POST.get("next", "")
        if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
            return redirect(nxt)
        return redirect("order_request_list")


class OrderRequestStatusUpdateView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        order_request = get_object_or_404(OrderRequest, pk=pk)
        new_status = request.POST.get("status")

        valid_statuses = [c[0] for c in ORDER_REQUEST_STATUS.choices]

        if new_status not in valid_statuses:
            messages.error(request, "Invalid status selected.")

        elif order_request.status == ORDER_REQUEST_STATUS.CONVERTED:
            messages.error(request, "Converted requests cannot change status.")

        elif new_status == ORDER_REQUEST_STATUS.CONVERTED:
            messages.error(request, "Use the Approve + Confirm flow (with delivery date/charges) to convert a request into an order.")

        else:
            order_request.status = new_status
            order_request.updated_by = request.user
            order_request.save(update_fields=["status", "updated_by"])

            OrderActivityLog.log(
                action=f"Status changed to {order_request.get_status_display()}",
                order_request=order_request,
                user=request.user,
            )

            messages.success(
                request,
                f"Order Request #{order_request.id} status updated to {order_request.get_status_display()}."
            )

        if request.htmx:
            request_view = OrderRequestListView()
            (
                requests_qs,
                paginator,
                per_page,
                page_number,
            ) = request_view.get_request_queryset(request)

            context = {
                "requests": requests_qs,
                "paginator": paginator,
                "per_page": per_page,
                "page_number": page_number,
                "request_count": request_view.status_wise_request_count(),
                "current_status": request.GET.get("status", "all"),
                "current_search": request.GET.get("q", ""),
                "start_date": request.GET.get("start_date", ""),
                "end_date": request.GET.get("end_date", ""),
                "status_choices": ORDER_REQUEST_STATUS.choices,
            }
            return render(request, "db_order_request/partial/partial_order_request_list.html", context)

        return redirect("order_request_list")


class TelegramBotSettingsView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        configs = TelegramBotConfig.objects.all().order_by("-created_at")

        for config in configs:
            config.notify_sources_json = pyjson.dumps(config.notify_sources or [])

        context = {
            "configs": configs,
            "order_source_choices": ORDER_SOURCE.choices,
        }
        return render(request, "db_settings/telegram_bot_settings.html", context)

    def post(self, request):
        try:
            data = request.POST
            config_id = data.get("config_id")

            name = data.get("name", "").strip() or "Default Bot"
            bot_token = data.get("bot_token", "").strip()
            group_chat_id = data.get("group_chat_id", "").strip()
            is_active = data.get("is_active") == "on"
            notify_sources = data.getlist("notify_sources")

            if not bot_token or not group_chat_id:
                return JsonResponse({"status": False, "message": "Bot token and Group Chat ID are required."}, status=HTTPStatus.BAD_REQUEST)

            if config_id:
                config = get_object_or_404(TelegramBotConfig, id=config_id)
            else:
                config = TelegramBotConfig()

            if is_active:
                TelegramBotConfig.objects.exclude(id=config.id).update(is_active=False)

            config.name = name
            config.bot_token = bot_token
            config.group_chat_id = group_chat_id
            config.is_active = is_active
            config.notify_sources = notify_sources
            config.save()

            return JsonResponse({"status": True, "message": "Telegram bot settings saved successfully."}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def delete_telegram_bot_config(request, id):
    if request.method == "DELETE":
        try:
            config = get_object_or_404(TelegramBotConfig, id=id)
            config.delete()
            return JsonResponse({"status": True, "message": "Config deleted successfully"}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def toggle_telegram_bot_active(request, id):
    if request.method != "POST":
        return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)
    try:
        config = get_object_or_404(TelegramBotConfig, id=id)
        want_active = request.POST.get("is_active") == "true"
        if want_active:
            TelegramBotConfig.objects.exclude(id=config.id).update(is_active=False)
        config.is_active = want_active
        config.save(update_fields=["is_active"])
        return JsonResponse({"status": True, "message": "Status updated", "is_active": config.is_active}, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    
# ------------------Order section FBV-------------


@login_required(login_url="admin_login")
def update_order(request, order_id):
    if request.method != "POST" or request.POST.get("_method") != "PATCH":
        return JsonResponse(
            {"success": False, "message": "Invalid request"}, status=400
        )

    if request.user.user_type not in [
        USER_TYPE.ADMIN,
        USER_TYPE.STAFF,
        USER_TYPE.SUPER_ADMIN,
    ]:
        return JsonResponse(
            {"success": False, "message": "Permission denied"}, status=403
        )

    order = get_object_or_404(Order, id=order_id)
    data = request.POST

    def generate_unique_username(name):
        base = slugify(name) or "user"
        username = base
        counter = 1
        while CustomUser.objects.filter(username=username).exists():
            username = f"{base}-{counter}"
            counter += 1
        return username

    try:
        with transaction.atomic():
            # Update customer profile
            profile = order.customer
            profile.name = data.get("full_name", profile.name)
            profile.phone = data.get("phone", profile.phone)
            profile.whatsapp = data.get("whatsapp", profile.phone)
            email = data.get("email")
            if email:
                if profile.user:
                    profile.user.email = email
                    profile.user.save()
                else:
                    user = CustomUser.objects.create(
                        email=email,
                        username=generate_unique_username(profile.name),
                        user_type=USER_TYPE.CUSTOMER,
                    )
                    profile.user = user
            profile.save()

            # Update order
            if data.get("delivery_date"):
                order.delivery_date = data.get("delivery_date")
            order.shipping_address = data.get(
                "shipping_address", order.shipping_address
            )
            order.payment_status = data.get("payment_status", order.payment_status)
            order.status = data.get("order_status", order.status)
            order.save()

            return JsonResponse(
                {"success": True, "message": "Order updated successfully"}, status=200
            )

    except Exception as e:
        return JsonResponse({"success": False, "message": str(e)}, status=500)


class OrderDeleteView(LoginRequiredMixin, DeleteView):
    model = Order
    success_url = reverse_lazy("order_list")
    login_url = "admin_login"

    def post(self, request, *args: str, **kwargs) -> HttpResponse:
        order = Order.objects.filter(pk=kwargs.get("pk")).first()
        if order is None:
            messages.error(request, "Order does not exist.")
        else:
            try:
                order.delete()
                messages.success(request, "Order deleted successfully!")
            except Exception as exc:
                messages.error(request, f"Could not delete order: {exc}")
        return redirect(request.META.get("HTTP_REFERER") or reverse_lazy("order_list"))
        # return redirect(self.success_url)


class OrderDeliveryOptionSubmitView(LoginRequiredMixin, View):
    model = Order
    login_url = "admin_login"

    def get_order(self, id):
        try:
            return get_object_or_404(Order, id=id)
        except Exception as e:
            raise Exception(str(e))
    
    @staticmethod
    def steadfast_error_message(resp):
        if not isinstance(resp, dict):
            return "SteadFast returned an unexpected response."
        if resp.get("message"):
            return str(resp["message"])
        errors = resp.get("errors")
        if isinstance(errors, dict) and errors:
            parts = []
            for field, msgs in errors.items():
                if isinstance(msgs, (list, tuple)):
                    msgs = ", ".join(str(m) for m in msgs)
                parts.append(f"{field}: {msgs}")
            return "SteadFast error - " + " | ".join(parts)
        return f"SteadFast rejected the parcel (status {resp.get('status')}): {resp}"

    def readable_error(self, e):
        import requests
        if isinstance(e, requests.exceptions.HTTPError) and e.response is not None:
            code = e.response.status_code
            try:
                detail = self.steadfast_error_message(e.response.json())
            except Exception:
                detail = (e.response.text or "").strip()[:300]
            hint = {
                401: "API Key / Secret Key vul ba change hoyeche.",
                403: "Access blocked - API key permission ba server IP whitelist check korun.",
                429: "Onek beshi request - kichukkhon pore try korun.",
            }.get(code, "")
            return f"Courier API error ({code}): {detail} {hint}".strip()
        if isinstance(e, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
            return "Courier server e connect kora jacche na. Internet / courier server check korun."
        return str(e)

    def get_order_data(self, order):
        email = (order.display_email or (order.customer.user.email if order.customer.user else None)) or None
        whatsapp = order.display_whatsapp or None
        items = order.order_items.all()
        def _line(i):
            name = i.product_name or (i.product.name if i.product else "Item")
            attrs = (i.variant.attributes if i.variant and i.variant.attributes else {}) or {}
            variant = ", ".join(str(v) for v in attrs.values() if v)
            if variant:
                name = f"{name} ({variant})"
            return f"{name} x{i.quantity}" + (" (FREE GIFT)" if i.is_gift else "")
        item_description = ", ".join(_line(i) for i in items)
        note_parts = [order.note or ""] + [
            f"{i.product_name or 'Item'}: {i.customization_note}" for i in items if i.customization_note
        ]
        note = " | ".join(p.strip() for p in note_parts if p and p.strip())
        data = {
            "invoice": order.order_id,
            "recipient_name": order.display_customer_name,
            "recipient_phone": order.customer.phone,
            "recipient_address": order.shipping_address,
            "cod_amount": float(order.get_due_amount),  # total (delivery charge soho) - advance
            "item_description": item_description[:255],
            "note": note[:500],
            "total_lot": order.order_items.count(),
            "delivery_type": 1 if order.delivery_type == DELIVERY_TYPE.PICKUP else 0,
        }
        if whatsapp:
            data["alternative_phone"] = whatsapp
        if email:
            data["recipient_email"] = email
        return data
    
    def steadfast_response(self, logistics_partner, order):
        order_data = self.get_order_data(order)
        steadfast = SteadFastParcelAPI(logistics_partner.id)
        return steadfast.create_order(order_data)
        # return {
        #     "status": 200,
        #     "message": "Consignment has been created successfully.",
        #     "consignment": {
        #         "consignment_id": 1424107,
        #         "invoice": "Aa12-das4",
        #         "tracking_code": "15BAEB8A",
        #         "recipient_name": "John Smith",
        #         "recipient_phone": "01234567890",
        #         "recipient_address": "Fla# A1,House# 17/1, Road# 3/A, Dhanmondi,Dhaka-1209",
        #         "cod_amount": 1060,
        #         "status": "in_review",
        #         "note": "Deliver within 3PM",
        #         "created_at": "2021-03-21T07:05:31.000000Z",
        #         "updated_at": "2021-03-21T07:05:31.000000Z",
        #     },
        # }
    
    def pathao_response(self, logistics_partner, order):
        order_items = order.order_items.select_related(
            "product"
        ).all()
        item_description = ", ".join(
            f"{item.product.name} - {item.variant_label if item.variant else 'No Variant'} (Qty: {item.quantity})"
            + (" (FREE GIFT)" if item.is_gift else "")
            for item in order_items
        )
                
        def normalize_bd_phone(phone):
            phone = str(phone).strip().replace(" ", "").replace("-", "")
            if phone.startswith("+880"):
                phone = "0" + phone[4:]
            elif phone.startswith("880"):
                phone = "0" + phone[3:]
            return phone
        
        order_data = {
            "store_id": logistics_partner.store_id,
            "merchant_order_id": order.order_id,
            "recipient_name": order.display_customer_name,
            "recipient_phone": normalize_bd_phone(order.customer.phone),
            "recipient_address": order.shipping_address,
            "delivery_type": 48,
            "item_type": 2,
            "special_instruction": order.note,
            "item_quantity": order.order_items.count(),
            "item_weight": "0.5",
            "item_description": item_description,
            "amount_to_collect": int(order.get_due_amount)  # total (delivery charge soho) - advance
        }
        pathao = PathaoParcelAPI(logistics_partner.id)
        return pathao.create_order(order_data)
    
    def get_logistics_partners(self, data):
        logistics_partner_id = data.get("logistics_partner")
        return DeliveryOption.objects.get(id=logistics_partner_id)
    
    def return_response(self, success, message, data=None, status=None) -> JsonResponse:
        response = {
            "success": success,
            "message": message,
        }
        if data:
            courier_name = data.courier.name if data.courier else None
            courier_type = data.courier.type if data.courier.type else None
            courier = f"{courier_name} ({courier_type})" if courier_name and courier_type else courier_name or courier_type or None
            response["data"] = {
                "id": data.id,
                "courier": courier,
                "tracking_number": data.tracking_number,
                "status": data.status,
                "updated_at": data.updated_at,
                "created_at": data.updated_at
            }
        return JsonResponse(
            response,
            status=status,
        )
    
    def post(self, request, *args: str, **kwargs):
        try:
            with transaction.atomic():
                data = json.loads(request.body)
                logistics_partner = self.get_logistics_partners(data)
                order = self.get_order(kwargs.get("pk"))
                
                tracking_id = data.get("tracking_id", None)
                if tracking_id:
                    order_shipped_data = order.shipments.create(
                        courier=logistics_partner,
                        tracking_number=tracking_id,
                        status="pending"
                    )
                    mark_parcel_requested(order, request.user)
                    return self.return_response(True, "Tracking ID added successfully.", data=order_shipped_data, status=HTTPStatus.OK)

                if logistics_partner.name == "Pathao":
                    pathao_response = self.pathao_response(logistics_partner, order)
                    if pathao_response.get("code") == 200 and pathao_response.get("type") == "success":
                        response_data = pathao_response.get("data", {})
                        order_shipped_data = order.shipments.create(
                            courier=logistics_partner,
                            tracking_number=response_data.get("consignment_id"),
                            status=response_data.get("order_status", "pending")
                        )
                        mark_parcel_requested(order, request.user)
                        return self.return_response(True, pathao_response.get("message"), data=order_shipped_data, status=HTTPStatus.OK)
                    else:
                        return self.return_response(False, pathao_response.get("message"), status=HTTPStatus.BAD_REQUEST)
                elif logistics_partner.name == "SteadFast":
                    steadfast_response = self.steadfast_response(logistics_partner, order)
                    if steadfast_response.get("status") == 200:
                        order_shipped_data = order.shipments.create(
                            courier=logistics_partner,
                            tracking_number=steadfast_response["consignment"]["consignment_id"],
                            status=steadfast_response["consignment"]["status"],
                        )
                        mark_parcel_requested(order, request.user)
                        return self.return_response(True, steadfast_response.get("message"), data=order_shipped_data, status=HTTPStatus.OK)
                    else:
                        return self.return_response(False, self.steadfast_error_message(steadfast_response), status=HTTPStatus.BAD_REQUEST)
        except Exception as e:
            return self.return_response(False, self.readable_error(e), status=HTTPStatus.BAD_REQUEST)

    def get(self, request, pk):
        consignment_id = request.GET.get("consignment_id")
        if not consignment_id:
            return JsonResponse({
                "success": False,
                "message": "Consignment ID is required."
            }, status=400)

        shipment = (
            Shipment.objects
            .filter(
                tracking_number=consignment_id,
                order_id=pk
            )
            .select_related("courier")
            .order_by("-created_at")
            .first()
        )
        
        if not shipment:
            return JsonResponse({
                "success": False,
                "message": "Shipment not found for this order."
            }, status=404)

        courier = shipment.courier
        merchant_order_id = shipment.order.order_id
        try:
            if courier.name == "SteadFast":
                steadfast = SteadFastParcelAPI(courier.id)
                response = steadfast.delivery_status_checking(shipment.tracking_number)

                is_success = (response.get("status") == 200 and bool(response.get("delivery_status")))

                tracking_info = {
                    "tracking_number": shipment.tracking_number,
                    "status": response.get("delivery_status"),
                    "status_slug": (
                        str(response.get("delivery_status", "")).lower()
                    ),
                    "payment_status": None,
                    "updated_at": None,
                    "merchant_order_id": merchant_order_id
                }
            elif courier.name == "Pathao":
                pathao = PathaoParcelAPI(courier.id)
                response = pathao.get_tracking_info(shipment.tracking_number)
                data = response.get("data") or {}

                is_success = (response.get("type") == "success" and response.get("code") == 200 and bool(data))

                tracking_info = {
                    "tracking_number": data.get("consignment_id") or shipment.tracking_number,
                    "status": data.get("order_status").lower() if data.get("order_status") else None,
                    "status_slug": data.get("order_status_slug").lower() if data.get("order_status_slug") else None,
                    "payment_status": data.get("payment_status"),
                    "updated_at": data.get("updated_at"),
                    "merchant_order_id": merchant_order_id
                }
            else:
                return JsonResponse({
                    "success": False,
                    "courier": courier.name,
                    "message": "Unsupported courier.",
                    "tracking_info": None,
                    "raw_response": None,
                }, status=400)
            self.scan_order_status_update(shipment.order, tracking_info.get("status_slug"))
            return JsonResponse({
                "success": is_success,
                "courier": courier.name,
                "message": (
                    "Tracking information retrieved successfully."
                    if is_success
                    else "Unable to retrieve tracking information."
                ),
                "tracking_info": tracking_info if is_success else None,
                "raw_response": response,
            })
        except Exception as e:
            return JsonResponse({
                "success": False,
                "courier": courier.name,
                "message": "An error occurred while retrieving tracking information.",
                "tracking_info": None,
                "raw_response": None,
            }, status=500)
    
    
    
    def scan_order_status_update(self, order, new_status):
        # print("Order: ", order.order_id, "Current Status: ", order.status, "New Status: ", new_status)
        
        if new_status in [STATUS.DELIVERED]:
            if order.status != STATUS.DELIVERED:
                order.status = new_status
        elif new_status in ["paid_return", "return"]:
            if order.status not in [STATUS.RETURN_PROCESSING, STATUS.RETURNED]:
                order.status = STATUS.RETURN_PROCESSING
        elif new_status in ["pending", "in_transit", "received_at_last_mile_hub", "on_hold", "out_for_delivery"]:
            if order.status != STATUS.SHIPPED:
                order.status = STATUS.SHIPPED
        
        # order.status = new_status
        order.save(update_fields=["status"])
        OrderActivityLog.log(
            action=f"Order status updated to {new_status}",
            order=order,
            user=None,
        )

#------------------ Pixel Setup --------------


class OrderTokenPrintView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request, pk):
        order = get_object_or_404(Order, pk=pk)
        order.status = STATUS.TOKEN_PRINT
        order.save(update_fields=["status"])

        shipment = order.shipments.select_related("courier").order_by("-created_at").first()
        due_amount = (order.total_cost or 0) - (order.advance_amount or 0)

        tokens = [{"order": order, "shipment": shipment, "due_amount": due_amount}]

        return render(request, "db_order/token.html", {"tokens": tokens})

class OrderBulkInvoicePrintView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        ids_param = request.GET.get("ids", "")
        order_ids = [int(i) for i in ids_param.split(",") if i.strip().isdigit()]

        if not order_ids:
            messages.error(request, "No orders selected for invoice print.")
            return redirect("order_list")
        
        orders = Order.objects.filter(
        id__in=order_ids
        ).prefetch_related(
            'order_items'
        )

        context = {
            'orders': orders,
            # 'brand_name': 'Your Brand',
            # 'brand_website': 'yourwebsite.com',
            # 'brand_phone': '',
            # 'brand_email': 'email@example.com',
            'invoice_note': 'Thank you for your order.',
        }
        return render(
            request,
            'db_order/bulk_invoice.html',
            context
        )

class OrderBulkTokenPrintView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        ids_param = request.GET.get("ids", "")
        order_ids = [int(i) for i in ids_param.split(",") if i.strip().isdigit()]

        if not order_ids:
            messages.error(request, "No orders selected for token print.")
            return redirect("order_list")

        orders = Order.objects.filter(id__in=order_ids).select_related("customer").prefetch_related(
            "order_items", "shipments", "shipments__courier"
        )

        orders_by_id = {o.id: o for o in orders}
        ordered_orders = [orders_by_id[i] for i in order_ids if i in orders_by_id]

        Order.objects.filter(id__in=order_ids).update(status=STATUS.TOKEN_PRINT)

        tokens = []
        for order in ordered_orders:
            shipment = order.shipments.order_by("-created_at").first()
            due_amount = (order.total_cost or 0) - (order.advance_amount or 0)
            tokens.append({"order": order, "shipment": shipment, "due_amount": due_amount})

        return render(request, "db_order/token.html", {"tokens": tokens})


class OrderPathaoParcelSubmitView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        try:
            with transaction.atomic():
                data = json.loads(request.body)
                logistics_partner = DeliveryOption.objects.get(id=data.get("logistics_partner"))
                order = get_object_or_404(Order, pk=pk)
                order_data = {
                    "recipient_name": order.display_customer_name,
                    "recipient_phone": order.customer.phone,
                    "recipient_address": order.shipping_address,
                    "amount_to_collect": float(order.total_cost),
                    "item_description": f"Order {order.order_id}",
                }
                pathao = PathaoParcelAPI(logistics_partner.id)
                pathao_response = pathao.create_order(order_data)
                shipment = order.shipments.create(
                    courier=logistics_partner,
                    tracking_number=pathao_response.get("consignment_id"),
                    status=pathao_response.get("order_status", "pending"),
                )
                return JsonResponse({"success": True, "message": "Pathao parcel created.", "tracking_number": shipment.tracking_number})
        except Exception as e:
            return JsonResponse({"success": False, "message": str(e)}, status=400)
    
    
    def get(self, request, pk):
        consignment_id = request.GET.get("consignment_id")

        if not consignment_id:
            return JsonResponse({
                "success": False,
                "message": "Consignment ID is required."
            }, status=400)

        shipment = (
            Shipment.objects
            .filter(
                tracking_number=consignment_id,
                order_id=pk
            )
            .select_related("courier")
            .order_by("-created_at")
            .first()
        )

        if not shipment:
            return JsonResponse({
                "success": False,
                "message": "Shipment not found for this order."
            }, status=404)

        try:
            pathao = PathaoParcelAPI(shipment.courier.id)

            tracking_info = pathao.get_tracking_info(
                shipment.tracking_number
            )

            return JsonResponse({
                "success": True,
                "tracking_info": tracking_info
            })

        except Exception:
            return JsonResponse({
                "success": False,
                "message": "Unable to retrieve tracking information."
            }, status=502)


class OrderBulkActionView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request):
        try:
            data = json.loads(request.body)

            order_ids = data.get("order_ids", [])
            action = data.get("action")

            if not order_ids:
                return JsonResponse({
                    "success": False,
                    "message": "Please select at least one order."
                }, status=400)

            orders = Order.objects.filter(id__in=order_ids)

            if not orders.exists():
                return JsonResponse({
                    "success": False,
                    "message": "No valid orders selected."
                }, status=400)


            if action == "status":

                new_status = data.get("status")

                valid_statuses = [
                    value for value, label in STATUS.choices
                ]

                if new_status not in valid_statuses:
                    return JsonResponse({
                        "success": False,
                        "message": "Invalid status selected."
                    }, status=400)

                previous_statuses = dict(orders.values_list("id", "status"))
                orders.update(status=new_status, updated_by=request.user)

                for changed_order in Order.objects.filter(id__in=order_ids):
                    if previous_statuses.get(changed_order.id) != new_status:
                        apply_default_assignee(changed_order)

                OrderActivityLog.objects.bulk_create([
                    OrderActivityLog(
                        order=order,
                        user=request.user,
                        action=f"Status changed to {dict(STATUS.choices).get(new_status, new_status)} (bulk action)",
                    )
                    for order in orders
                ])

                return JsonResponse({
                    "success": True,
                    "message": f"{orders.count()} order(s) status updated successfully."
                })


            elif action == "work_assign":

                staff_id = data.get("staff_id")

                if not staff_id:
                    return JsonResponse({
                        "success": False,
                        "message": "Please select a staff member."
                    }, status=400)

                assigned_user = get_assignable_users().filter(
                    id=staff_id
                ).first()

                if not assigned_user:
                    return JsonResponse({
                        "success": False,
                        "message": "Selected user is not available for assignment."
                    }, status=400)

                
                orders.update(
                    work_assign=assigned_user.username,
                    updated_by=request.user,
                )

                OrderActivityLog.objects.bulk_create([
                    OrderActivityLog(
                        order=order,
                        user=request.user,
                        action=f"Assigned to {assigned_user.get_full_name() or assigned_user.username} (bulk action)",
                    )
                    for order in orders
                ])

                return JsonResponse({
                    "success": True,
                    "message": (
                        f"{orders.count()} order(s) assigned to "
                        f"{assigned_user.get_full_name() or assigned_user.username}."
                    )
                })


            elif action == "delete":

                deleted_count = orders.count()
                orders.delete()

                return JsonResponse({
                    "success": True,
                    "message": f"{deleted_count} order(s) deleted successfully."
                })

            else:

                return JsonResponse({
                    "success": False,
                    "message": "Invalid bulk action."
                }, status=400)


        except json.JSONDecodeError:

            return JsonResponse({
                "success": False,
                "message": "Invalid request data."
            }, status=400)


        except Exception as e:

            return JsonResponse({
                "success": False,
                "message": str(e)
            }, status=400)


class OrderUrgentToggleView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        order = get_object_or_404(Order, pk=pk)
        order.is_urgent = not order.is_urgent
        order.updated_by = request.user
        order.save(update_fields=['is_urgent', 'updated_by'])

        status_text = "marked as urgent" if order.is_urgent else "removed from urgent list"

        OrderActivityLog.log(action=f"Order {status_text}", order=order, user=request.user,)

        message = f"Order #{order.order_id} {status_text}."
        source = request.POST.get("source", "order_list")

        if request.htmx:
            if source == "dashboard":
                context = DashboardView().build_context(request)

                response = render(request, "db_home/main_wrapper.html", context)
            else:
                order_view = OrderView()
                (orders, paginator, per_page, page_number, products) = order_view.get_order_queryset(request)
                context = {
                    "orders": orders,
                    "paginator": paginator,
                    "per_page": per_page,
                    "page_number": page_number,
                    "order_count": order_view.status_wise_order_count(),
                    "current_status": request.GET.get("status", "all"),
                    "current_search": request.GET.get("q", ""),
                    "current_product_slug": request.GET.get("product", ""),
                    "start_date": request.GET.get("start_date", ""),
                    "end_date": request.GET.get("end_date", ""),
                    "products": products,
                    "status_choices": STATUS.choices,
                    "export_extra_columns": OrderExportCSVView.extra_column_options(),
                }
                response = render(request, "db_order/partial/partial_order_list.html", context)

            response["HX-Trigger"] = json.dumps({
                "showToast": {"message": message, "type": "success"}
            })
            return response

        messages.success(request, message)
        return redirect('order_list')


class OrderAttemptListView(LoginRequiredMixin, View):

    def get_attempt_queryset(self, request):
        search = request.GET.get("q", "").strip()
        attempts = OrderAttempt.objects.all().select_related("courier_restriction").order_by("-updated_at")

        if request.GET.get("restricted") == "1":
            attempts = attempts.filter(courier_restriction__isnull=False)

        status_filter = request.GET.get("status", "")
        if status_filter in dict(OrderAttempt.STATUS_CHOICES):
            attempts = attempts.filter(status=status_filter)

        if search:
            attempts = attempts.filter(
                Q(name__icontains=search)
                | Q(phone__icontains=search)
                | Q(address__icontains=search)
                | Q(district__icontains=search)
                | Q(id__icontains=search)
            ).distinct()

        start_date = request.GET.get("start_date")
        end_date = request.GET.get("end_date")
        if start_date and end_date:
            attempts = attempts.filter(created_at__date__gte=start_date, created_at__date__lte=end_date)
        elif start_date:
            attempts = attempts.filter(created_at__date=start_date)
        elif end_date:
            attempts = attempts.filter(created_at__date__lte=end_date)

        page_number = request.GET.get("page", 1)
        per_page = int(request.GET.get("per_page", 10))
        paginator = Paginator(attempts, per_page)
        attempts = paginator.get_page(page_number)
        attach_latest_otp(attempts.object_list)
        attach_where(attempts.object_list)

        return attempts, paginator, per_page, page_number

    def get(self, request):
        attempts, paginator, per_page, page_number = self.get_attempt_queryset(request)

        context = {
            "attempts": attempts,
            "paginator": paginator,
            "per_page": per_page,
            "page_number": page_number,
            "current_search": request.GET.get("q", ""),
            "start_date": request.GET.get("start_date", ""),
            "end_date": request.GET.get("end_date", ""),
            "status_filter": request.GET.get("status", ""),
            "status_choices": OrderAttempt.STATUS_CHOICES,
        }

        courier_cfg = CourierCheckSettings.get_solo()
        restricted_filter = "1" if request.GET.get("restricted") == "1" else ""
        context.update({
            "restricted_filter": restricted_filter,
            "restricted_total": CourierRestrictedAttempt.objects.count(),
            "restricted_new": restricted_new_count(courier_cfg),
            "restricted_mark": restricted_watermark(courier_cfg) or timezone.make_aware(datetime(1970, 1, 1)),
            "restricted_clear_mode": courier_cfg.restricted_clear_mode,
        })
        if restricted_filter and courier_cfg.restricted_clear_mode == "on_open":
            clear_restricted_count()

        if request.htmx:
            return render(request, "db_order_attempt/partial/partial_order_attempt_list.html", context)
        return render(request, "db_order_attempt/order_attempt_list.html", context)


class OrderAttemptDetailView(LoginRequiredMixin, View):

    def get(self, request, id):
        attempt = get_object_or_404(OrderAttempt, id=id)
        context = {"attempt": attempt, "display_products": attempt.get_display_products(),
                   "otp_actions": otp_actions_for_phone(attempt.phone),
                   "status_choices": OrderAttempt.STATUS_CHOICES,
                   "history": list(reversed(attempt.status_history or []))}

        if request.htmx:
            return render(request, "db_order_attempt/partial/partial_order_attempt_detail.html", context)
        return render(request, "db_order_attempt/order_attempt_detail.html", context)


class OrderAttemptStatusUpdateView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        attempt = get_object_or_404(OrderAttempt, pk=pk)
        status = request.POST.get("status", "").strip()
        note = request.POST.get("note")
        note = note.strip() if note is not None else None
        if status and status not in dict(OrderAttempt.STATUS_CHOICES):
            messages.error(request, "Invalid status.")
        elif (not status or status == attempt.status) and not note:
            messages.info(request, "Nothing to update.")
        else:
            attempt.set_status(status=status or None, note=note, user=request.user)
            messages.success(request, f"Attempt #{attempt.id} updated.")
        return redirect(request.META.get("HTTP_REFERER") or "order_attempt_list")


class OrderAttemptDeleteView(LoginRequiredMixin, DeleteView):
    model = OrderAttempt
    success_url = reverse_lazy("order_attempt_list")
    login_url = "admin_login"

    def post(self, request, *args, **kwargs):
        try:
            attempt = get_object_or_404(OrderAttempt, pk=kwargs.get("pk"))
            attempt.delete()
            messages.success(request, "Order attempt deleted successfully!")
        except Exception:
            messages.error(request, "Order attempt does not exist.")
        return redirect(request.META["HTTP_REFERER"])

class OrderDefaultAssigneeView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request):
        if request.user.user_type not in [USER_TYPE.ADMIN, USER_TYPE.SUPER_ADMIN]:
            return JsonResponse({"success": False, "message": "Only admin can change the default assignee."}, status=403)
        try:
            assignee_id = request.POST.get("assignee_id") or None
            valid_statuses = [value for value, _ in STATUS.choices]
            from_status = request.POST.get("from_status")
            statuses = valid_statuses[valid_statuses.index(from_status):] if from_status in valid_statuses else []

            user = None
            if assignee_id:
                user = get_assignable_users().filter(id=assignee_id, is_active=True).first()
                if not user:
                    return JsonResponse({"success": False, "message": "Selected user is not available for assignment."}, status=400)
                if not statuses:
                    return JsonResponse({"success": False, "message": "Select the status to start auto-assigning from."}, status=400)

            cfg = OrderAutoAssignSetting.objects.first() or OrderAutoAssignSetting()
            cfg.default_assignee = user
            cfg.statuses = statuses
            cfg.updated_by = request.user
            cfg.save()

            if user:
                message = f"Default assignee set to {user.username}."
            else:
                message = "Default assignee removed. Orders will not be auto-assigned."
            return JsonResponse({"success": True, "message": message})
        except Exception as e:
            return JsonResponse({"success": False, "message": str(e)}, status=400)