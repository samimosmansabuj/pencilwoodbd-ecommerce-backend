from decimal import Decimal, InvalidOperation

from django.db.models import Q

from pencilwoodbd.choices import SALES_CHANNEL

RETAIL = SALES_CHANNEL.RETAIL.value
WHOLESALE = SALES_CHANNEL.WHOLESALE.value

MIXED_CHANNEL_MESSAGE = "Retail-only and wholesale-only products cannot be in the same order."


def normalize_channel(value):
    return WHOLESALE if str(value or "").strip().lower() == WHOLESALE else RETAIL


def request_channel(request):
    value = request.GET.get("channel")
    if not value:
        data = getattr(request, "data", None)
        value = data.get("channel") if hasattr(data, "get") else None
    return normalize_channel(value)


def channel_q(channel, prefix=""):
    if channel == WHOLESALE:
        return Q(**{f"{prefix}is_wholesale": True, f"{prefix}wholesale_price__isnull": False})
    return Q(**{f"{prefix}is_retail": True})


def unavailable_message(product, channel):
    label = SALES_CHANNEL(channel).label.lower()
    return f"{product.name} is not available for {label} orders."


def offered_as_gift(product):
    return product.is_retail or product.is_gift_only


def minimum_message(product):
    return f"Minimum order for {product.name} is {product.wholesale_min_quantity} pieces."


def quantity_error(lines):
    totals = {}
    for product, quantity in lines:
        if quantity < 1:
            return f"Enter a valid quantity for {product.name}."
        totals[product] = totals.get(product, 0) + quantity
    for product, total in totals.items():
        if product.wholesale_unit_price(total) is None:
            return minimum_message(product)
    return None


def channel_for_products(products, current=RETAIL):
    retail_only = any(p.is_retail and not p.is_wholesale for p in products)
    wholesale_only = any(p.is_wholesale and not p.is_retail for p in products)
    if retail_only and wholesale_only:
        raise ValueError(MIXED_CHANNEL_MESSAGE)
    if wholesale_only:
        return WHOLESALE
    if retail_only:
        return RETAIL
    return current


def _whole_number(value):
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None


def _money(value):
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or amount < 0 or amount >= Decimal("100000000"):
        return None
    return amount.quantize(Decimal("0.01"))


def parse_wholesale_form(data):
    moq_text = str(data.get("wholesale_min_quantity") or "").strip()
    rows = [
        row for row in zip(data.getlist("slab_from"), data.getlist("slab_to"), data.getlist("slab_price"))
        if str(row[1]).strip() or str(row[2]).strip()
    ]
    allow_below = data.get("wholesale_allow_below") == "on"
    extra_text = str(data.get("wholesale_extra_charge") or "").strip()

    if not moq_text and not rows:
        return {"wholesale_min_quantity": None, "wholesale_slabs": [], "wholesale_extra_charge": Decimal("0")}, None

    moq = _whole_number(moq_text)
    if not moq:
        return None, "Enter a minimum order quantity of 1 or more."
    if not rows:
        return None, "Add at least one price row."

    extra = Decimal("0")
    if allow_below and extra_text:
        extra = _money(extra_text)
        if extra is None:
            return None, "Enter a valid extra charge."

    slabs = []
    for index, (raw_from, raw_to, raw_price) in enumerate(rows):
        start = moq if index == 0 else _whole_number(raw_from)
        is_last = index == len(rows) - 1
        end_text = str(raw_to or "").strip()
        end = _whole_number(end_text)
        price = _money(raw_price)
        if price is None or price <= 0:
            return None, "Enter a price in every row."
        if start is None or (end is None and (end_text or not is_last)):
            return None, "Fill in the quantity range in every row."
        if end is not None and end < start:
            return None, "\'To\' cannot be smaller than \'From\'."
        if slabs:
            previous = slabs[-1]
            if start <= previous["to"]:
                return None, "These quantity ranges overlap."
            if start != previous["to"] + 1:
                return None, "There is a gap between quantity ranges."
            if price > Decimal(previous["price"]):
                return None, "Price should not go up when quantity goes up."
        slabs.append({"from": start, "to": end, "price": str(price)})

    return {"wholesale_min_quantity": moq, "wholesale_slabs": slabs, "wholesale_extra_charge": extra}, None