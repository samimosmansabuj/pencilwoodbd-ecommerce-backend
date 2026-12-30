import calendar
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from order.models import Order, OrderItem, OrderRequest
from pencilwoodbd.choices import ORDER_SOURCE, STATUS

# Orders in these statuses are still "pending" (waiting to be booked with a courier)
PENDING_STATUSES = [
    STATUS.NEW,
    STATUS.FOLLOW_UP,
    STATUS.CONFIRMED,
    STATUS.HOLD,
    STATUS.TOKEN_PRINT,
    STATUS.READY_TO_SHIP,
]

# Orders that never count as sales
UNCONFIRMED_STATUSES = [STATUS.NEW, STATUS.FOLLOW_UP]
WEBSITE_SOURCES = [ORDER_SOURCE.WEBSITE, ORDER_SOURCE.LANDING_PAGE]

ORDER_KINDS = (
    ("all", "All Orders"),
    ("website", "Website (Website + Landing Page)"),
    ("manual", "Manual (Dashboard Orders + Order Requests)"),
)
KIND_LABELS = dict(ORDER_KINDS)

NOT_SALES_STATUSES = [STATUS.CANCELLED, STATUS.RETURNED, STATUS.REFUNDED, STATUS.RETURN_PROCESSING]

# Orders that are no longer "open" (never shown as urgent)
URGENT_DONE_STATUSES = [STATUS.DELIVERED, STATUS.CANCELLED, STATUS.RETURNED, STATUS.REFUNDED]


def pending_orders():
    return Order.objects.filter(status__in=PENDING_STATUSES, shipments__isnull=True).distinct()


def product_wise_quantity(order_qs):
    items = (
        OrderItem.objects.filter(order__in=order_qs)
        .select_related("variant")
    )
    rows = {}
    for item in items:
        name = item.display_name
        variant = item.variant_label
        key = (item.product_id, name, variant)
        row = rows.setdefault(key, {"product": name, "variant": variant, "qty": 0, "orders": set()})
        row["qty"] += item.quantity
        row["orders"].add(item.order_id)
    result = []
    for row in rows.values():
        row["orders"] = len(row["orders"])
        result.append(row)
    result.sort(key=lambda r: (-r["qty"], r["product"]))
    return result


def today_orders():
    today = timezone.localdate()
    return Order.objects.filter(created_at__date=today).exclude(status=STATUS.CANCELLED)


TODAY_KINDS = ("received", "orders", "cancel", "confirm")
TODAY_KIND_LABELS = {
    "received": "All Received",
    "orders": "Today Orders",
    "cancel": "Today Cancel",
    "confirm": "Today Confirm",
}


def today_orders_by_kind(kind):
    from order.utils import confirmed_today_filter

    today = timezone.localdate()
    if kind == "received":
        return Order.objects.filter(created_at__date=today)
    if kind == "cancel":
        return Order.objects.filter(created_at__date=today, status=STATUS.CANCELLED)
    if kind == "confirm":
        return Order.objects.filter(confirmed_today_filter())
    return today_orders()


def grand_total_sum(order_qs):
    orders = order_qs.order_by().prefetch_related("order_items__product", "order_items__variant")
    return _q(sum((order_figures(o)["total"] for o in orders), ZERO))


def price_breakdown(order_qs):
    orders = (
        order_qs.order_by("created_at", "id")
        .prefetch_related("order_items__product", "order_items__variant")
    )
    lines = []
    pieces = 0
    order_count = 0
    cost_total = ZERO
    regular_total = ZERO
    selling_total = ZERO
    shipping_total = ZERO
    extra_discount_total = ZERO
    grand_total = ZERO
    advance_total = ZERO
    missing_cost_lines = 0
    for order in orders:
        order_count += 1
        fig = order_figures(order)
        shipping_total += fig["shipping"]
        extra_discount_total += fig["discount"]
        grand_total += fig["total"]
        advance_total += fig["advance"]
        for item in order.order_items.all():
            qty = item.quantity or 0
            regular = _d(item.price)
            selling = _d(item.discount_price) if item.discount_price is not None else regular
            cost = _unit_cost(item)
            if cost is None:
                missing_cost_lines += 1
            pieces += qty
            regular_total += regular * qty
            selling_total += selling * qty
            cost_total += _d(cost) * qty
            lines.append({
                "order_id": order.order_id,
                "product": item.display_name,
                "variant": item.variant_label,
                "qty": qty,
                "cost": cost,
                "regular": regular,
                "selling": selling,
                "line_total": selling * qty,
                "is_gift": item.is_gift,
            })
    return {
        "lines": lines,
        "orders": order_count,
        "pieces": pieces,
        "cost_total": _q(cost_total),
        "regular_total": _q(regular_total),
        "selling_total": _q(selling_total),
        "discount_total": _q(regular_total - selling_total),
        "shipping_total": _q(shipping_total),
        "extra_discount_total": _q(extra_discount_total),
        "order_total": _q(grand_total),
        "advance_total": _q(advance_total),
        "margin": _q(grand_total - shipping_total - cost_total),
        "missing_cost_lines": missing_cost_lines,
    }


ZERO = Decimal("0")
TWO = Decimal("0.01")


def _d(value):
    return Decimal(value) if value is not None else ZERO


def _q(value):
    return _d(value).quantize(TWO)


# Per order figures
def _unit_cost(item):
    if item.variant_id and item.variant and item.variant.cost_price is not None:
        return item.variant.cost_price
    if item.product_id and item.product and item.product.cost_price is not None:
        return item.product.cost_price
    return None


def order_figures(order):
    items_total = ZERO
    cogs = ZERO
    qty = 0
    missing = 0
    for item in order.order_items.all():
        unit = _d(item.discount_price if item.discount_price is not None else item.price)
        items_total += unit * item.quantity
        qty += item.quantity
        cost = _unit_cost(item)
        if cost is None:
            missing += 1
        else:
            cogs += _d(cost) * item.quantity

    shipping = _d(order.shipping_total)
    discount = _d(order.coupon_discount) + _d(order.extra_discount)
    rebuilt = items_total + shipping - discount
    if rebuilt < 0:
        rebuilt = ZERO
    total_cost_missing = order.total_cost is None
    total = rebuilt if total_cost_missing else _d(order.total_cost)

    advance = _d(order.advance_amount)
    due = total - advance
    if due < 0:
        due = ZERO
    return {
        "items_total": items_total,
        "shipping": shipping,
        "discount": discount,
        "total": total,
        "advance": advance,
        "due": due,
        "cogs": cogs,
        "qty": qty,
        "missing_cost_items": missing,
        "total_cost_missing": total_cost_missing,
    }


def parse_kind(params):
    kind = params.get("kind")
    return kind if kind in KIND_LABELS else "all"


def request_order_ids():
    return set(OrderRequest.objects.exclude(converted_order=None).values_list("converted_order_id", flat=True))


def is_website_order(order, request_ids):
    return order.id not in request_ids and order.source in WEBSITE_SOURCES


def kind_filter(qs, kind):
    website = Q(source__in=WEBSITE_SOURCES, order_request__isnull=True)
    if kind == "website":
        return qs.filter(website)
    if kind == "manual":
        return qs.exclude(website)
    return qs


def _orders_qs():
    return Order.objects.prefetch_related(
        "order_items__variant", "order_items__product"
    )


def _expense_label(category, labels):
    if not category:
        return "Uncategorized"
    return labels.get(category, category)


# Report
def build_report(start, end, kind="all"):
    """Report for start..end (inclusive dates, Asia/Dhaka calendar days).

    Definitions
    -----------
    Valid order        : placed in the period and not cancelled / returned /
                         refunded / return-processing.
    Sales              : sum of order.total_cost of valid orders (shipping included,
                         coupon + extra discount already deducted).
    Product cost       : sum(cost_price * qty) of valid orders' items.
    Estimated profit   : Sales - Product cost - Expense.
    Delivered          : orders delivered in the period (by delivered_at date).
    Realized profit    : Delivered amount - their product cost - Expense.
    Advance            : advance_amount of valid orders.
    Due (to collect)   : total - advance of valid orders that are not delivered yet.
    """
    from site_app.models import MaintenanceCost

    placed = list(
        kind_filter(_orders_qs().filter(created_at__date__gte=start, created_at__date__lte=end), kind)
    )
    valid = [o for o in placed if o.status not in NOT_SALES_STATUSES]
    lost = [o for o in placed if o.status in NOT_SALES_STATUSES]

    delivered = list(
        kind_filter(
            _orders_qs().filter(
                status=STATUS.DELIVERED,
                delivered_at__date__gte=start,
                delivered_at__date__lte=end,
            ),
            kind,
        )
    )
    delivered_no_date = kind_filter(
        Order.objects.filter(
            status=STATUS.DELIVERED, delivered_at__isnull=True,
            created_at__date__gte=start, created_at__date__lte=end,
        ),
        kind,
    ).count()

    status_labels = dict(STATUS.choices)
    sums = {k: ZERO for k in ("items_total", "shipping", "discount", "total", "advance", "due", "cogs")}
    qty_total = 0
    missing_cost_items = 0
    total_cost_missing_orders = 0
    due_to_collect = ZERO

    day = {}

    def day_row(d):
        return day.setdefault(d, {
            "date": d, "orders": 0, "sales": ZERO, "advance": ZERO,
            "cogs": ZERO, "expense": ZERO,
        })

    product_rows = {}
    status_rows = {}
    request_ids = request_order_ids()
    kind_rows = {
        key: {"label": label, "placed": 0, "valid": 0, "lost": 0, "qty": 0, "sales": ZERO, "advance": ZERO}
        for key, label in (("website", "Website"), ("manual", "Manual"))
    }

    for o in placed:
        f = order_figures(o)
        kr = kind_rows["website" if is_website_order(o, request_ids) else "manual"]
        kr["placed"] += 1
        if o.status in NOT_SALES_STATUSES:
            kr["lost"] += 1
        else:
            kr["valid"] += 1
            kr["qty"] += f["qty"]
            kr["sales"] += f["total"]
            kr["advance"] += f["advance"]
        st = status_rows.setdefault(o.status, {
            "status": status_labels.get(o.status, o.status).replace("_", " ").title(),
            "count": 0, "amount": ZERO,
        })
        st["count"] += 1
        st["amount"] += f["total"]

    for o in valid:
        f = order_figures(o)
        for k in sums:
            sums[k] += f[k]
        qty_total += f["qty"]
        missing_cost_items += f["missing_cost_items"]
        if f["total_cost_missing"]:
            total_cost_missing_orders += 1
        if o.status != STATUS.DELIVERED:
            due_to_collect += f["due"]

        d = day_row(timezone.localtime(o.created_at).date())
        d["orders"] += 1
        d["sales"] += f["total"]
        d["advance"] += f["advance"]
        d["cogs"] += f["cogs"]

        for item in o.order_items.all():
            key = item.display_name
            variant = item.variant_label
            row = product_rows.setdefault((key, variant), {
                "product": key, "variant": variant, "qty": 0,
                "amount": ZERO, "cogs": ZERO, "missing_cost": False,
            })
            unit = _d(item.discount_price if item.discount_price is not None else item.price)
            row["qty"] += item.quantity
            row["amount"] += unit * item.quantity
            cost = _unit_cost(item)
            if cost is None:
                row["missing_cost"] = True
            else:
                row["cogs"] += _d(cost) * item.quantity

    lost_total = ZERO
    lost_advance = ZERO
    for o in lost:
        f = order_figures(o)
        lost_total += f["total"]
        lost_advance += f["advance"]

    delivered_total = ZERO
    delivered_cogs = ZERO
    for o in delivered:
        f = order_figures(o)
        delivered_total += f["total"]
        delivered_cogs += f["cogs"]

    # ---- Expense (Maintenance Cost) ----
    cost_qs = MaintenanceCost.objects.filter(date__gte=start, date__lte=end).order_by("date", "id")
    if kind != "all":
        cost_qs = cost_qs.none()
    labels = dict(MaintenanceCost.Category.choices)
    cat = {}
    expense_items = []
    expense_total = ZERO
    for c in cost_qs:
        amount = _d(c.amount)
        expense_total += amount
        label = _expense_label(c.category, labels)
        row = cat.setdefault(label, {"category": label, "total": ZERO, "count": 0})
        row["total"] += amount
        row["count"] += 1
        day_row(c.date)["expense"] += amount
        expense_items.append({
            "date": c.date, "name": c.name, "category": label,
            "vendor": c.vendor_name or "", "amount": amount,
        })
    expense_rows = sorted(cat.values(), key=lambda r: -r["total"])

    day_rows = []
    for d in sorted(day):
        r = day[d]
        r["profit"] = r["sales"] - r["cogs"] - r["expense"]
        day_rows.append(r)

    product_list = sorted(product_rows.values(), key=lambda r: (-r["qty"], r["product"]))
    for r in product_list:
        r["profit"] = r["amount"] - r["cogs"]

    gross_profit = sums["total"] - sums["cogs"]
    by_kind = []
    if kind == "all":
        by_kind = list(kind_rows.values())
        by_kind.append({
            "label": "Total",
            **{k: sum(r[k] for r in kind_rows.values()) for k in ("placed", "valid", "lost", "qty", "sales", "advance")},
        })
    return {
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "by_kind": by_kind,
        "expense_excluded": kind != "all",
        "start": start,
        "end": end,
        "days": (end - start).days + 1,
        "total_orders": len(placed),
        "sales_orders": len(valid),
        "lost_orders": len(lost),
        "lost_total": lost_total,
        "lost_advance": lost_advance,
        "total_qty": qty_total,
        # money
        "items_total": sums["items_total"],
        "shipping_total": sums["shipping"],
        "discount_total": sums["discount"],
        "total_sales": sums["total"],
        "advance_total": sums["advance"],
        "due_to_collect": due_to_collect,
        "product_cost": sums["cogs"],
        "gross_profit": gross_profit,
        "expense_total": expense_total,
        "profit": gross_profit - expense_total,
        "delivered_count": len(delivered),
        "delivered_total": delivered_total,
        "delivered_cost": delivered_cogs,
        "realized_profit": delivered_total - delivered_cogs - expense_total,
        # tables
        "expense_rows": expense_rows,
        "expense_items": expense_items,
        "status_rows": sorted(status_rows.values(), key=lambda r: -r["count"]),
        "product_rows": product_list,
        "day_rows": day_rows,
        # data quality
        "missing_cost_items": missing_cost_items,
        "products_missing_cost": sum(1 for r in product_list if r["missing_cost"]),
        "total_cost_missing_orders": total_cost_missing_orders,
        "delivered_no_date": delivered_no_date,
    }


# Range presets
def _first_of_month(d, back=0):
    """First day of the month `back` months before d's month."""
    y, m = d.year, d.month - back
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def resolve_range(params):
    """?range=week|month|last_month|2m|4m|custom -> (start, end, key, error).

    week        : last 7 days including today
    month       : 1st of this month .. today
    last_month  : the whole previous calendar month
    2m / 4m     : 1st of the month (1 / 3 months back) .. today
                  i.e. this month + previous month(s)
    custom      : start_date..end_date (swapped if reversed)
    """
    today = timezone.localdate()
    key = params.get("range") or "week"
    error = None

    if key == "custom":
        try:
            start = datetime.strptime(params.get("start_date", ""), "%Y-%m-%d").date()
            end = datetime.strptime(params.get("end_date", ""), "%Y-%m-%d").date()
            if start > end:
                start, end = end, start
            return start, end, key, None
        except ValueError:
            error = "Please select a valid start and end date."
            key = "week"

    if key == "month":
        return _first_of_month(today), today, key, error
    if key == "last_month":
        start = _first_of_month(today, 1)
        end = date(start.year, start.month, calendar.monthrange(start.year, start.month)[1])
        return start, end, key, error
    if key == "2m":
        return _first_of_month(today, 1), today, key, error
    if key == "4m":
        return _first_of_month(today, 3), today, key, error
    return today - timedelta(days=6), today, "week", error


# ---------------------------------------------------------------------------
# Dashboard home: Today Report / Total Report / Courier Report
# ---------------------------------------------------------------------------

# (key, label, unit, tone) - the order of the cards in every courier box
COURIER_CARDS = [
    ("requested", "Parcel Requested (In Review)", "Taka", ""),
    ("shipped", "Shipped (Pending)", "Taka", ""),
    ("delivered", "Delivered", "Taka", ""),
    ("return", "Return", "Taka", "danger"),
    ("return_processing", "Return Processing", "Pcs", "danger"),
    ("returned", "Returned", "Pcs", "danger"),
    ("refunded", "Refunded", "Taka", ""),
    ("token", "Token Print", "Taka", "success"),
]

# Words in the courier's own parcel status that mean the parcel is coming back
_COURIER_RETURN_WORDS = ("return", "cancel")


def _box():
    return {"amount": ZERO, "orders": 0, "pcs": 0}


def _add(box, fig):
    box["amount"] += fig["total"]
    box["orders"] += 1
    box["pcs"] += fig["qty"]


def _tally_today(boxes, fig, st, is_today, is_sale, is_open_urgent, confirmed_today):
    if is_today:
        _add(boxes["received"], fig)
        if st != STATUS.CANCELLED:
            _add(boxes["orders"], fig)
        if st == STATUS.NEW:
            _add(boxes["new"], fig)
        if st in UNCONFIRMED_STATUSES:
            _add(boxes["pending"], fig)
        if is_sale:
            _add(boxes["sales"], fig)
            _add(boxes["products"], fig)
        if st == STATUS.CANCELLED:
            _add(boxes["cancel"], fig)
        if st == STATUS.FOLLOW_UP:
            _add(boxes["followup"], fig)
        if is_open_urgent:
            _add(boxes["urgent"], fig)
    if confirmed_today:
        _add(boxes["confirmed"], fig)


def _courier_bucket(order_status, shipment_status):
    """Which Courier Report card an order belongs to (None = not shown there)."""
    ship = (shipment_status or "").lower()
    if order_status in (STATUS.PARCEL_REQUESTED, STATUS.SHIPPED):
        if any(w in ship for w in _COURIER_RETURN_WORDS):
            return "return"
        return "requested" if order_status == STATUS.PARCEL_REQUESTED else "shipped"
    return {
        STATUS.DELIVERED: "delivered",
        STATUS.RETURN_PROCESSING: "return_processing",
        STATUS.RETURNED: "returned",
        STATUS.REFUNDED: "refunded",
        STATUS.TOKEN_PRINT: "token",
    }.get(order_status)


def _courier_title(option):
    return f"{option.name} ({option.type})" if option.type else option.name


def dashboard_snapshot():
    """Every number of the dashboard home in ONE pass over the orders.

    today  : orders placed today (Asia/Dhaka calendar day)
    total  : all orders
    couriers : one block per active courier, using the courier of the order's LATEST shipment

    Money = each order's Grand Total (delivery once per order, discount already deducted),
    exactly like the sales report.  "Sales" leaves out cancelled / returned / refunded /
    return-processing orders (same rule as the Sales Report PDF).
    """
    from order.models import Shipment
    from order.utils import confirmed_today_filter
    from site_app.models import DeliveryOption

    today = timezone.localdate()
    confirmed_today_ids = set(
        Order.objects.filter(confirmed_today_filter()).values_list("id", flat=True)
    )

    latest_shipment = {}
    for order_id, courier_id, status in Shipment.objects.order_by("created_at", "id").values_list(
        "order_id", "courier_id", "status"
    ):
        latest_shipment[order_id] = (courier_id, status or "")

    options = list(DeliveryOption.objects.filter(is_active=True).order_by("id"))

    request_ids = request_order_ids()

    t_keys = ("new", "orders", "received", "sales", "confirmed", "cancel", "followup", "urgent", "pending", "products")
    a_keys = ("sales", "confirmed", "cancel", "followup", "urgent", "pending", "pending_products")
    today_r = {k: _box() for k in t_keys}
    today_groups = {g: {k: _box() for k in t_keys} for g in ("website", "manual")}
    total_r = {k: _box() for k in a_keys}
    courier_r = {o.id: {c[0]: _box() for c in COURIER_CARDS} for o in options}

    for o in _orders_qs().iterator(chunk_size=500):
        fig = order_figures(o)
        st = o.status
        is_today = timezone.localtime(o.created_at).date() == today
        is_sale = st not in NOT_SALES_STATUSES
        is_open_urgent = o.is_urgent and st not in URGENT_DONE_STATUSES

        # ---- Total
        if is_sale:
            _add(total_r["sales"], fig)
        if st == STATUS.CONFIRMED:
            _add(total_r["confirmed"], fig)
        if st == STATUS.CANCELLED:
            _add(total_r["cancel"], fig)
        if st == STATUS.FOLLOW_UP:
            _add(total_r["followup"], fig)
        if st in UNCONFIRMED_STATUSES:
            _add(total_r["pending"], fig)
        if is_open_urgent:
            _add(total_r["urgent"], fig)
        if st in PENDING_STATUSES and o.id not in latest_shipment:
            _add(total_r["pending_products"], fig)

        # ---- Today
        confirmed_today = o.id in confirmed_today_ids
        group = today_groups["website" if is_website_order(o, request_ids) else "manual"]
        for boxes in (today_r, group):
            _tally_today(boxes, fig, st, is_today, is_sale, is_open_urgent, confirmed_today)

        # ---- Courier
        ship = latest_shipment.get(o.id)
        if ship and ship[0] in courier_r:
            bucket = _courier_bucket(st, ship[1])
            if bucket:
                _add(courier_r[ship[0]][bucket], fig)

    couriers = []
    for o in options:
        couriers.append({
            "id": o.id,
            "title": _courier_title(o),
            "cards": [
                {"key": k, "label": label, "unit": unit, "tone": tone, "box": courier_r[o.id][k]}
                for k, label, unit, tone in COURIER_CARDS
            ],
        })

    return {"today": today_r, "today_groups": today_groups, "total": total_r, "couriers": couriers}