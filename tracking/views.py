from collections import OrderedDict
from datetime import datetime, time, timedelta
from urllib.parse import urlencode

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from django.views import View

from authentication.models import Customer
from product.models import Product, ProductVariant
from .models import ActivityEvent, VisitorProfile, EVENT_TYPE, OTPAction, OTP_PURPOSE
from .otp_log import OTP_OUTCOMES, OTP_OUTCOME_META
from .where import attach_where

FILTER_KEYS = ("q", "product", "variant", "event_type", "start_date", "end_date")
PAGE_SIZES = (10, 20, 30)


def _parse_date(value):
    try:
        return datetime.strptime((value or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def read_per_page(request):
    value = _to_int(request.GET.get("per_page"))
    return value if value in PAGE_SIZES else PAGE_SIZES[-1]


def read_filters(request):
    f = {k: (request.GET.get(k) or "").strip() for k in FILTER_KEYS}
    if f["event_type"] and f["event_type"] not in EVENT_TYPE.values:
        f["event_type"] = ""
    if f["start_date"] and not _parse_date(f["start_date"]):
        f["start_date"] = ""
    if f["end_date"] and not _parse_date(f["end_date"]):
        f["end_date"] = ""

    product_id = _to_int(f["product"])
    variant_id = _to_int(f["variant"])
    f["product"] = str(product_id) if product_id else ""
    f["variant"] = ""
    if product_id and variant_id and ProductVariant.objects.filter(pk=variant_id, product_id=product_id).exists():
        f["variant"] = str(variant_id)
    return f


def variant_label(variant):
    attrs = variant.attributes or {}
    label = ", ".join(f"{k}: {v}" for k, v in sorted(attrs.items()))
    return label or variant.sku or f"Variant #{variant.pk}"


def filter_options(f):
    products = Product.objects.order_by("name").only("id", "name", "slug")
    variants = []
    if f.get("product"):
        variants = [
            {"id": v.id, "label": variant_label(v)}
            for v in ProductVariant.objects.filter(product_id=f["product"]).order_by("id")
        ]
    return {"products": products, "variants": variants}


def event_filters_active(f):
    return any(f.get(k) for k in ("product", "variant", "event_type", "start_date", "end_date"))


def _product_q(text, prefix="product__"):
    return (
        Q(**{f"{prefix}name__icontains": text})
        | Q(**{f"{prefix}slug__icontains": text})
        | Q(**{f"{prefix}sku__icontains": text})
    )


def _variant_q(text):
    return (
        Q(variant_label__icontains=text)
        | Q(variant__sku__icontains=text)
        | Q(variant__barcode__icontains=text)
    )


def _event_text_q(text):
    q = (
        _product_q(text)
        | _variant_q(text)
        | Q(page_url__icontains=text)
        | Q(page_title__icontains=text)
        | Q(meta__query__icontains=text)
        | Q(ip_address__icontains=text)
        | Q(customer__name__icontains=text)
        | Q(customer__phone__icontains=text)
        | Q(customer__email__icontains=text)
        | Q(visitor__visitor_id__icontains=text)
    )
    return q


def apply_event_filters(events, f, include_text=True):
    if f.get("event_type"):
        events = events.filter(event_type=f["event_type"])

    if f.get("product"):
        events = events.filter(product_id=f["product"])

    if f.get("variant"):
        events = events.filter(variant_id=f["variant"])

    start = _parse_date(f.get("start_date"))
    end = _parse_date(f.get("end_date"))
    tz = timezone.get_current_timezone()
    if start:
        events = events.filter(created_at__gte=timezone.make_aware(datetime.combine(start, time.min), tz))
    if end:
        events = events.filter(created_at__lte=timezone.make_aware(datetime.combine(end, time.max), tz))

    if include_text and f.get("q"):
        events = events.filter(_event_text_q(f["q"]))

    return events


def visitor_text_q(text):
    matching_visitor_ids = ActivityEvent.objects.filter(
        _product_q(text) | _variant_q(text) | Q(meta__query__icontains=text)
        | Q(page_url__icontains=text) | Q(page_title__icontains=text)
    ).values("visitor_id")

    return (
        Q(customer__name__icontains=text)
        | Q(customer__phone__icontains=text)
        | Q(customer__second_phone__icontains=text)
        | Q(customer__whatsapp__icontains=text)
        | Q(customer__email__icontains=text)
        | Q(customer__user__email__icontains=text)
        | Q(customer__user__username__icontains=text)
        | Q(visitor_id__icontains=text)
        | Q(first_ip__icontains=text)
        | Q(last_ip__icontains=text)
        | Q(utm_source__icontains=text)
        | Q(utm_campaign__icontains=text)
        | Q(landing_url__icontains=text)
        | Q(referrer__icontains=text)
        | Q(user_agent__icontains=text)
        | Q(id__in=matching_visitor_ids)
    )

def _querystring(filters, extra=None):
    data = {k: v for k, v in filters.items() if v}
    if extra:
        data.update({k: v for k, v in extra.items() if v})
    return urlencode(data)


class CustomerActivityView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request, pk):
        customer = get_object_or_404(Customer, pk=pk)
        filters = read_filters(request)
        per_page = read_per_page(request)

        base_events = ActivityEvent.objects.filter(customer=customer)
        events = (
            apply_event_filters(base_events, filters)
            .select_related("product", "variant", "customer")
            .order_by("-created_at")
        )

        paginator = Paginator(events, per_page)
        page_obj = paginator.get_page(request.GET.get("page", 1))

        context = {
            "customer": customer,
            "events": page_obj,
            "paginator": paginator,
            "total_events": base_events.count(),
            "sessions": VisitorProfile.objects.filter(customer=customer).order_by("-last_seen"),
            "event_types": EVENT_TYPE.choices,
            "filters": filters,
            **filter_options(filters),
            "qs": _querystring(filters, {"per_page": per_page}),
            "per_page": per_page,
            "page_sizes": PAGE_SIZES,
            "page_url": request.path,
            "target_id": "activity-tab-content",
            "empty_text": "No activity found for this customer.",
        }

        if request.htmx:
            return render(request, "db_tracking/partial/partial_activity_list.html", context)
        return render(request, "db_tracking/customer_activity.html", context)


class VisitorListView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        filters = read_filters(request)
        guest_only = request.GET.get("guest_only") == "1"
        source = (request.GET.get("source") or "").strip()
        per_page = read_per_page(request)

        visitors = VisitorProfile.objects.select_related("customer").order_by("-last_seen")

        if guest_only:
            visitors = visitors.filter(customer__isnull=True)
        if source:
            visitors = visitors.filter(utm_source__icontains=source)

        events_filtered = event_filters_active(filters)
        if events_filtered:
            matching = apply_event_filters(ActivityEvent.objects.all(), filters, include_text=False)
            visitors = visitors.filter(id__in=matching.values("visitor_id"))

        if filters["q"]:
            visitors = visitors.filter(visitor_text_q(filters["q"]))

        paginator = Paginator(visitors, per_page)
        page_obj = paginator.get_page(request.GET.get("page", 1))

        attach_where(page_obj.object_list, code_attr=None, url_attr="landing_url", source_attr=None)

        if events_filtered:
            self._attach_matches(page_obj.object_list, filters)

        extra = {"guest_only": "1" if guest_only else "", "source": source, "per_page": per_page}
        context = {
            "visitors": page_obj,
            "paginator": paginator,
            "filters": filters,
            **filter_options(filters),
            "guest_only": guest_only,
            "source": source,
            "events_filtered": events_filtered,
            "event_types": EVENT_TYPE.choices,
            "qs": _querystring(filters, extra),
            "base_qs": _querystring(filters, {**extra, "per_page": ""}),
            "per_page": per_page,
            "page_sizes": PAGE_SIZES,
            "page_url": request.path,
            "target_id": "visitor-tab-content",
        }

        if request.htmx:
            return render(request, "db_tracking/partial/partial_visitor_list.html", context)
        return render(request, "db_tracking/visitor_list.html", context)

    @staticmethod
    def _attach_matches(visitors, filters):
        visitors = list(visitors)
        ids = [v.id for v in visitors]
        events = (
            apply_event_filters(ActivityEvent.objects.filter(visitor_id__in=ids), filters, include_text=False)
            .select_related("product")
            .order_by("-created_at")
        )

        grouped = {v.id: OrderedDict() for v in visitors}
        for ev in events:
            key = (ev.product_id, ev.variant_label or "")
            bucket = grouped[ev.visitor_id].setdefault(key, {
                "product_name": ev.product.name if ev.product else "—",
                "product_slug": ev.product.slug if ev.product else "",
                "variant_label": ev.variant_label or "",
                "count": 0,
                "last": ev.created_at,
                "types": set(),
            })
            bucket["count"] += 1
            bucket["types"].add(ev.get_event_type_display())

        for v in visitors:
            items = list(grouped[v.id].values())
            for it in items:
                it["types"] = ", ".join(sorted(it["types"]))
            v.matches = items[:5]
            v.matches_more = max(len(items) - 5, 0)
            v.matched_total = sum(i["count"] for i in items)


class VisitorActivityView(LoginRequiredMixin, View):

    login_url = "admin_login"

    def get(self, request, pk):
        visitor = get_object_or_404(VisitorProfile.objects.select_related("customer"), pk=pk)
        filters = read_filters(request)
        per_page = read_per_page(request)

        base_events = ActivityEvent.objects.filter(visitor=visitor)
        events = (
            apply_event_filters(base_events, filters)
            .select_related("product", "variant", "customer")
            .order_by("-created_at")
        )

        paginator = Paginator(events, per_page)
        page_obj = paginator.get_page(request.GET.get("page", 1))

        context = {
            "visitor": visitor,
            "events": page_obj,
            "paginator": paginator,
            "total_events": base_events.count(),
            "event_types": EVENT_TYPE.choices,
            "filters": filters,
            **filter_options(filters),
            "qs": _querystring(filters, {"per_page": per_page}),
            "per_page": per_page,
            "page_sizes": PAGE_SIZES,
            "page_url": request.path,
            "target_id": "visitor-activity-tab-content",
            "empty_text": "No activity found for this visitor.",
        }

        if request.htmx:
            return render(request, "db_tracking/partial/partial_visitor_activity_list.html", context)
        return render(request, "db_tracking/visitor_activity.html", context)


OTP_FILTER_KEYS = ("q", "outcome", "purpose", "order_state", "start_date", "end_date")


def _otp_outcome_q(name):
    expired_before = timezone.now() - timedelta(minutes=OTPAction.OTP_VALID_MINUTES)
    open_q = Q(send_ok=True, is_verified=False)
    return {
        "verified": Q(is_verified=True),
        "wrong": open_q & Q(entered_count__gt=0),
        "not_entered": open_q & Q(entered_count=0, created_at__lte=expired_before),
        "waiting": open_q & Q(entered_count=0, created_at__gt=expired_before),
        "send_failed": Q(send_ok=False),
    }.get(name)


class OTPActionListView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        f = {k: (request.GET.get(k) or "").strip() for k in OTP_FILTER_KEYS}
        if f["outcome"] not in OTP_OUTCOME_META:
            f["outcome"] = ""
        if f["purpose"] not in OTP_PURPOSE.values:
            f["purpose"] = ""
        if f["order_state"] not in ("ordered", "no_order"):
            f["order_state"] = ""
        for key in ("start_date", "end_date"):
            if f[key] and not _parse_date(f[key]):
                f[key] = ""

        per_page = read_per_page(request)
        base = OTPAction.objects.all()
        if f["q"]:
            base = base.filter(
                Q(phone__icontains=f["q"]) | Q(name__icontains=f["q"]) | Q(address__icontains=f["q"])
                | Q(district__icontains=f["q"]) | Q(ip_address__icontains=f["q"])
                | Q(customer__name__icontains=f["q"])
            )
        if f["purpose"]:
            base = base.filter(purpose=f["purpose"])
        if f["start_date"]:
            base = base.filter(created_at__date__gte=_parse_date(f["start_date"]))
        if f["end_date"]:
            base = base.filter(created_at__date__lte=_parse_date(f["end_date"]))

        counts = base.aggregate(
            total=Count("id"),
            verified=Count("id", filter=_otp_outcome_q("verified")),
            wrong=Count("id", filter=_otp_outcome_q("wrong")),
            not_entered=Count("id", filter=_otp_outcome_q("not_entered")),
            waiting=Count("id", filter=_otp_outcome_q("waiting")),
            send_failed=Count("id", filter=_otp_outcome_q("send_failed")),
            ordered=Count("id", filter=Q(is_verified=True, order__isnull=False)),
            no_order=Count("id", filter=Q(is_verified=True, order__isnull=True)),
        )

        actions = base
        if f["outcome"]:
            actions = actions.filter(_otp_outcome_q(f["outcome"]))
        if f["order_state"] == "ordered":
            actions = actions.filter(is_verified=True, order__isnull=False)
        elif f["order_state"] == "no_order":
            actions = actions.filter(is_verified=True, order__isnull=True)

        actions = actions.select_related("visitor", "customer", "order", "order_attempt").order_by("-created_at")
        paginator = Paginator(actions, per_page)
        page_obj = paginator.get_page(request.GET.get("page", 1))

        rows = self._build_rows(page_obj.object_list)
        qs = urlencode({**{k: v for k, v in f.items() if v}, "per_page": per_page})

        context = {
            "actions": page_obj,
            "rows": rows,
            "paginator": paginator,
            "filters": f,
            "counts": counts,
            "outcomes": OTP_OUTCOMES,
            "cards": [(key, label, counts[key]) for key, label, _ in OTP_OUTCOMES],
            "purposes": OTP_PURPOSE.choices,
            "qs": qs,
            "per_page": per_page,
            "page_sizes": PAGE_SIZES,
            "page_url": request.path,
            "target_id": "otp-tab-content",
            "active_tab": "otp",
        }
        if request.htmx:
            return render(request, "db_tracking/partial/partial_otp_action_list.html", context)
        return render(request, "db_tracking/otp_action_list.html", context)

    @staticmethod
    def _build_rows(actions):
        from order.models import OrderAttempt

        actions = attach_where(actions)
        phones = {a.phone for a in actions if not a.order_attempt_id}
        later_attempts = {}
        if phones:
            for attempt in OrderAttempt.objects.filter(phone__in=phones).order_by("created_at"):
                later_attempts.setdefault(attempt.phone, []).append(attempt)

        rows = []
        for a in actions:
            attempt = a.order_attempt
            if not attempt:
                attempt = next(
                    (x for x in later_attempts.get(a.phone, []) if x.created_at >= a.created_at - timedelta(hours=1)),
                    None,
                )
            label, badge = OTP_OUTCOME_META[a.outcome]
            rows.append({
                "action": a,
                "outcome": a.outcome,
                "outcome_label": label,
                "outcome_badge": badge,
                "attempt": attempt,
                "name": a.name or (attempt.name if attempt else "") or "",
                "address": a.address or (attempt.address if attempt else "") or "",
                "district": a.district or (attempt.district if attempt else "") or "",
                "display_products": OrderAttempt(products=a.products).get_display_products() if a.products else [],
            })
        return rows