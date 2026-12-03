import base64
import json
import mimetypes
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils import timezone

from authentication.models import Customer
from site_app.order_prefix import get_order_id_prefix

from pencilwoodbd.choices import QUOTATION_ASSET_KIND, QUOTATION_STATUS

from .models import Quotation, QuotationAsset, QuotationRevision, FollowUpNote, SampleRecord

TERM_LABELS = [
    "Delivery Timeline",
    "Delivery Location",
    "Payment Terms",
    "Quotation Validity",
    "VAT & Taxes",
    "Delivery Charge",
]

DEFAULT_CLOSING = "We appreciate your consideration and look forward to the opportunity to serve {customer}."
DEFAULT_GREETING = "Dear Procurement Team,"


def to_decimal(value, default="0"):
    try:
        return Decimal(str(value).replace(",", "").strip() or default)
    except (InvalidOperation, ValueError):
        return Decimal(default)


def to_int(value, default=0):
    try:
        return int(Decimal(str(value).replace(",", "").strip() or default))
    except (InvalidOperation, ValueError):
        return default


def default_terms(advance_percent=50, validity_days=30):
    texts = [
        "3–8 days from order confirmation and receipt of the advance payment.",
        "{customer}’s designated delivery location.",
        "{advance_percent} advance payment ({advance_amount}) upon order confirmation; remaining {balance_percent} ({balance_amount}) payable upon delivery.",
        "{validity_days} days from the quotation date.",
        "Quoted prices exclude VAT and any applicable taxes. If applicable, these will be charged separately.",
        "৳0.00 (Nil), as stated in this quotation.",
    ]
    return [{"label": l, "text": t} for l, t in zip(TERM_LABELS, texts)]


def default_greeting(customer_name):
    return f"Dear {customer_name} Team," if customer_name else DEFAULT_GREETING


def to_float(value, default=0.0):
    try:
        return float(str(value).strip() or default)
    except ValueError:
        return default


def default_intro(customer_name):
    return (
        "Thank you for the opportunity to submit our quotation. We are pleased to offer "
        f"the following customized products for {customer_name}:"
    )


def fmt_taka(value):
    return f"৳{Decimal(value):,.2f}"


def fmt_percent(value):
    return f"{Decimal(value).normalize():f}%"


def resolve_text(text, customer_name, revision):
    if not text:
        return ""
    ready = revision.total_ready
    values = {
        "{customer}": customer_name,
        "{advance_percent}": fmt_percent(revision.advance_percent),
        "{balance_percent}": fmt_percent(revision.balance_percent),
        "{advance_amount}": fmt_taka(revision.advance) if ready else "as per the selected quantity",
        "{balance_amount}": fmt_taka(revision.balance) if ready else "as per the selected quantity",
        "{validity_days}": str(revision.validity_days),
    }
    for key, val in values.items():
        text = text.replace(key, val)
    return text


def option_totals(revision):
    rows, _, ready = revision_rows(revision)
    slab_rows = [r for r in rows if r["slab"]]
    if ready or len(slab_rows) != 1:
        return None
    fixed_total = sum((r["lines"][0]["amount"] for r in rows if not r["slab"]), Decimal("0"))
    percent = revision.advance_percent / Decimal("100")
    options = []
    for line in slab_rows[0]["lines"]:
        total = fixed_total + line["amount"]
        advance = (total * percent).quantize(Decimal("0.01"))
        options.append({"qty": line["qty"], "total": total, "advance": advance, "balance": total - advance})
    return {"name": slab_rows[0]["item"]["name"], "options": options}


def fixed_subtotal(revision):
    rows, _, _ = revision_rows(revision)
    return sum((r["lines"][0]["amount"] for r in rows if not r["slab"]), Decimal("0"))


def snapshot(quotation, revision):
    return {
        "customer": quotation.customer_name,
        "phone": quotation.phone,
        "date": str(revision.date),
        "validity_days": revision.validity_days,
        "advance_percent": fmt_percent(revision.advance_percent),
        "greeting": revision.greeting,
        "intro": revision.intro,
        "closing": revision.closing,
        "terms": {t["label"]: t["text"] for t in revision.terms},
        "items": [dict(i) for i in revision.items],
        "signature": revision.signature_id,
        "seal": revision.seal_id,
        "signature_scale": revision.signature_scale,
        "seal_scale": revision.seal_scale,
        "position": (revision.signature_x, revision.signature_y, revision.seal_x, revision.seal_y),
        "total": revision.total,
        "total_ready": revision.total_ready,
    }


def item_price_text(item):
    if item["mode"] == "slabs":
        return ", ".join(f"{s['qty']:,} pcs @ ৳{Decimal(s['unit_price']):,.2f}" for s in item["slabs"])
    return f"{item['qty']:,} pcs @ ৳{Decimal(item['unit_price']):,.2f}"


def diff_snapshots(old, new):
    changes = []
    labels = [("customer", "Customer"), ("phone", "Phone"), ("date", "Date"), ("validity_days", "Validity days"),
              ("advance_percent", "Advance"), ("greeting", "Greeting"), ("intro", "Intro"), ("closing", "Closing line")]
    for key, label in labels:
        if old[key] != new[key]:
            if key in ("greeting", "intro", "closing"):
                changes.append(f"{label} changed")
            else:
                changes.append(f"{label}: {old[key] or '—'} → {new[key] or '—'}")
    old_items = {i["name"]: i for i in old["items"]}
    new_items = {i["name"]: i for i in new["items"]}
    for name in new_items.keys() - old_items.keys():
        changes.append(f"Item added: {name} ({item_price_text(new_items[name])})")
    for name in old_items.keys() - new_items.keys():
        changes.append(f"Item removed: {name}")
    for name in new_items.keys() & old_items.keys():
        a, b = old_items[name], new_items[name]
        if item_price_text(a) != item_price_text(b):
            changes.append(f"{name}: {item_price_text(a)} → {item_price_text(b)}")
        elif a.get("spec") != b.get("spec"):
            changes.append(f"{name}: specification changed")
    for label, text in new["terms"].items():
        if old["terms"].get(label) != text:
            changes.append(f"{label} changed")
    if old["signature"] != new["signature"]:
        changes.append("Signature changed")
    if old["seal"] != new["seal"]:
        changes.append("Seal changed")
    if (old["signature_scale"], old["seal_scale"]) != (new["signature_scale"], new["seal_scale"]):
        changes.append("Signature/seal size changed")
    if old["position"] != new["position"]:
        changes.append("Signature/seal position changed")
    if old["total_ready"] and new["total_ready"] and old["total"] != new["total"]:
        changes.append(f"Total: {fmt_taka(old['total'])} → {fmt_taka(new['total'])}")
    return changes


def log(action, user=None, quotation=None, sample=None):
    from .models import QuotationActivityLog
    return QuotationActivityLog.log(action, user=user, quotation=quotation, sample=sample)


def normalize_items(raw_items):
    items = []
    for raw in raw_items:
        name = str(raw.get("name", "")).strip()
        if not name:
            continue
        mode = "slabs" if raw.get("mode") == "slabs" else "fixed"
        item = {
            "name": name,
            "spec": str(raw.get("spec", "")).strip(),
            "mode": mode,
            "product_id": raw.get("product_id") or None,
            "variant_id": raw.get("variant_id") or None,
            "qty": 0,
            "unit_price": "0",
            "slabs": [],
        }
        if mode == "slabs":
            slabs = []
            for s in raw.get("slabs", []):
                qty = to_int(s.get("qty"))
                if qty > 0:
                    slabs.append({"qty": qty, "unit_price": str(to_decimal(s.get("unit_price")))})
            slabs.sort(key=lambda s: s["qty"])
            item["slabs"] = slabs
            if not slabs:
                continue
        else:
            item["qty"] = max(to_int(raw.get("qty"), 1), 1)
            item["unit_price"] = str(to_decimal(raw.get("unit_price")))
        items.append(item)
    return items


def compute_rows(items, selections):
    rows = []
    total = Decimal("0")
    ready = True
    for idx, item in enumerate(items):
        if item["mode"] == "slabs":
            chosen = selections.get(str(idx))
            lines = []
            for s_idx, s in enumerate(item["slabs"]):
                unit = Decimal(s["unit_price"])
                amount = unit * s["qty"]
                lines.append({"qty": s["qty"], "unit": unit, "amount": amount, "selected": chosen == s_idx})
            if chosen is None or not (0 <= chosen < len(lines)):
                ready = False
            else:
                total += lines[chosen]["amount"]
            rows.append({"index": idx, "item": item, "lines": lines, "slab": True, "selected": chosen})
        else:
            unit = Decimal(item["unit_price"])
            amount = unit * item["qty"]
            total += amount
            rows.append({"index": idx, "item": item, "slab": False,
                         "lines": [{"qty": item["qty"], "unit": unit, "amount": amount, "selected": False}]})
    return rows, total, ready


def revision_rows(revision):
    selections = {str(k): v for k, v in (revision.selections or {}).items()}
    return compute_rows(revision.items, selections)


def apply_totals(revision):
    _, total, ready = revision_rows(revision)
    revision.total = total
    revision.total_ready = ready


def accepted_items(revision):
    rows, _, ready = revision_rows(revision)
    result = []
    for row in rows:
        line = next((l for l in row["lines"] if l["selected"]), None) if row["slab"] else row["lines"][0]
        if line:
            result.append({"item": row["item"], "qty": line["qty"], "unit": line["unit"]})
    return result


def next_number(year):
    prefix = f"{get_order_id_prefix()}/QTN/{year}/"
    last = Quotation.objects.filter(number__startswith=prefix).order_by("-number").first()
    seq = int(last.number.rsplit("/", 1)[1]) + 1 if last else 1
    return f"{prefix}{seq:03d}"


def revision_from_post(post, revision):
    revision.date = post.get("date") or timezone.localdate()
    revision.greeting = post.get("greeting", "").strip()
    revision.intro = post.get("intro", "").strip()
    try:
        revision.items = normalize_items(json.loads(post.get("items", "[]")))
    except (json.JSONDecodeError, AttributeError):
        revision.items = []
    revision.advance_percent = min(max(to_decimal(post.get("advance_percent"), "50"), Decimal("0")), Decimal("100"))
    revision.validity_days = max(to_int(post.get("validity_days"), 30), 1)
    revision.terms = [
        {"label": label, "text": post.get(f"term_{i}", "").strip()}
        for i, label in enumerate(TERM_LABELS)
    ]
    revision.closing = post.get("closing", "").strip()
    revision.signature = QuotationAsset.objects.filter(pk=to_int(post.get("signature")), kind=QUOTATION_ASSET_KIND.SIGNATURE).first()
    revision.seal = QuotationAsset.objects.filter(pk=to_int(post.get("seal")), kind=QUOTATION_ASSET_KIND.SEAL).first()
    revision.signature_scale = min(max(to_int(post.get("signature_scale"), 100), 30), 300)
    revision.seal_scale = min(max(to_int(post.get("seal_scale"), 100), 30), 300)
    for field in ("signature_x", "signature_y", "seal_x", "seal_y"):
        setattr(revision, field, round(min(max(to_float(post.get(field)), -200.0), 200.0), 1))
    return revision


def keep_selections(old_revision, new_revision):
    kept = {}
    for key, s_idx in (old_revision.selections or {}).items():
        idx = int(key)
        if idx < len(old_revision.items) and idx < len(new_revision.items):
            old_item, new_item = old_revision.items[idx], new_revision.items[idx]
            if old_item["mode"] == "slabs" and new_item["mode"] == "slabs":
                qty = old_item["slabs"][s_idx]["qty"]
                match = next((i for i, s in enumerate(new_item["slabs"]) if s["qty"] == qty), None)
                if match is not None:
                    kept[key] = match
    return kept


@transaction.atomic
def create_quotation(post, user, order_request=None):
    year = timezone.localdate().year
    customer = order_request.customer if order_request else None
    if customer is None and post.get("phone", "").strip():
        from authentication.utils import normalize_bd_phone
        raw_phone = post["phone"].strip()
        customer = Customer.objects.filter(phone__in={raw_phone, normalize_bd_phone(raw_phone) or raw_phone}).first()
    customer_name = post.get("customer_name", "").strip()
    for _ in range(5):
        try:
            with transaction.atomic():
                quotation = Quotation.objects.create(
                    number=next_number(year),
                    order_request=order_request,
                    customer=customer,
                    customer_name=customer_name,
                    phone=post.get("phone", "").strip(),
                    created_by=user,
                )
            break
        except IntegrityError:
            continue
    revision = revision_from_post(post, QuotationRevision(quotation=quotation, version=1, created_by=user))
    apply_totals(revision)
    revision.save()
    total_text = fmt_taka(revision.total) if revision.total_ready else "slab quantity pending"
    log(f"Quotation {quotation.number} created (v1, {total_text})", user=user, quotation=quotation)
    return quotation


@transaction.atomic
def add_revision(quotation, post, user):
    last = quotation.latest
    old = snapshot(quotation, last)
    revision = revision_from_post(post, QuotationRevision(quotation=quotation, version=last.version + 1, created_by=user))
    revision.selections = keep_selections(last, revision)
    apply_totals(revision)
    revision.save()
    quotation.customer_name = post.get("customer_name", "").strip() or quotation.customer_name
    quotation.phone = post.get("phone", "").strip()
    quotation.status = QUOTATION_STATUS.SENT
    quotation.converted_order = None
    quotation.updated_by = user
    quotation.save()
    changes = diff_snapshots(old, snapshot(quotation, revision))
    log(f"Saved as new version v{revision.version}" + (": " + "; ".join(changes) if changes else ""), user=user, quotation=quotation)
    return revision


@transaction.atomic
def update_revision(quotation, post, user=None):
    revision = quotation.latest
    old = snapshot(quotation, revision)
    previous = QuotationRevision(items=revision.items, selections=revision.selections)
    revision_from_post(post, revision)
    revision.selections = keep_selections(previous, revision)
    apply_totals(revision)
    revision.save()
    quotation.customer_name = post.get("customer_name", "").strip() or quotation.customer_name
    quotation.phone = post.get("phone", "").strip()
    quotation.updated_by = user
    quotation.save()
    changes = diff_snapshots(old, snapshot(quotation, revision))
    log(f"Edited v{revision.version}" + (": " + "; ".join(changes) if changes else " (no changes)"), user=user, quotation=quotation)
    return revision


def build_history(quotation):
    history = []
    previous = None
    for rev in quotation.revisions.order_by("version"):
        entry = {"revision": rev, "diff": None}
        if previous and previous.total_ready and rev.total_ready:
            entry["diff"] = rev.total - previous.total
        history.append(entry)
        previous = rev
    return history


def add_note(parent, note, next_follow_up, user):
    note = note.strip()
    if not note and not next_follow_up:
        return None
    kwargs = {"quotation": parent} if isinstance(parent, Quotation) else {"sample": parent}
    text = "Follow-up note added" + (f" (next follow-up {next_follow_up:%d %b %Y})" if next_follow_up else "")
    log(text + (f": {note}" if note else ""), user=user, **kwargs)
    entry = FollowUpNote.objects.create(note=note, next_follow_up=next_follow_up or None, created_by=user, **kwargs)
    if next_follow_up:
        parent.next_follow_up = next_follow_up
        parent.save(update_fields=["next_follow_up"])
    return entry


def ensure_sample(order_request):
    record, _ = SampleRecord.objects.get_or_create(order_request=order_request)
    return record


def build_order_prefill(quotation=None, sample=None):
    order_request = None
    revision = None
    source = quotation
    if sample is not None:
        order_request = sample.order_request
        source = order_request.quotations.order_by("-created_at").first()
    elif quotation is not None:
        order_request = quotation.order_request
    if source is not None:
        revision = source.latest

    items = []
    if revision is not None:
        if not revision.total_ready:
            raise ValueError("Select the accepted quantity for every price-slab item before converting to an order.")
        for row in accepted_items(revision):
            item = row["item"]
            if not item.get("product_id"):
                continue
            items.append({
                "id": None,
                "product_id": item["product_id"],
                "variant_id": item.get("variant_id"),
                "product_name": item["name"],
                "variant_label": None,
                "quantity": row["qty"],
                "unit_price": str(row["unit"]),
                "price_manually_edited": True,
                "customization_note": item.get("spec", ""),
                "customization_price": 0,
            })
        if not items:
            raise ValueError("None of the quotation items are linked to a product. Link a product in the quotation or add items in the order form.")
    elif order_request is not None:
        for it in order_request.request_items.select_related("variant"):
            if not it.product_id:
                continue
            items.append({
                "id": None,
                "product_id": it.product_id,
                "variant_id": it.variant_id,
                "product_name": it.product_name or it.product.name,
                "variant_label": ", ".join(f"{k}: {v}" for k, v in (it.variant.attributes or {}).items()) if it.variant else None,
                "quantity": it.quantity,
                "unit_price": str(it.discount_price or it.price or 0),
                "price_manually_edited": True,
                "customization_note": "",
                "customization_price": 0,
            })

    customer = (order_request.customer if order_request else None) or (source.customer if source else None)
    prefill = {
        "company": (customer.company if customer else "") or "",
        "name": (customer.name if customer else (source.customer_name if source else "")) or "",
        "phone": (customer.phone if customer else (source.phone if source else "")) or "",
        "email": (customer.email if customer else "") or "",
        "second_phone": (customer.second_phone if customer else "") or "",
        "shipping_address": order_request.shipping_address if order_request else "",
        "district": (order_request.district if order_request else "") or "",
        "source": (order_request.source if order_request else "") or "",
        "advance_amount": str(revision.advance) if revision is not None else "0",
        "quotation_id": source.pk if source else "",
        "sample_id": sample.pk if sample else "",
    }
    return prefill, items


def mark_converted(quotation_id, sample_id, order, user=None):
    if sample_id:
        sample = SampleRecord.objects.filter(pk=sample_id).first()
        if sample:
            sample.status = QUOTATION_STATUS.CONVERTED
            sample.converted_order = order
            sample.save(update_fields=["status", "converted_order"])
            log(f"Converted to order {order.order_id}", user=user, sample=sample)
            Quotation.objects.filter(order_request=sample.order_request, status=QUOTATION_STATUS.SENT).update(
                status=QUOTATION_STATUS.CONVERTED, converted_order=order)
            quotation_id = None
    if quotation_id:
        Quotation.objects.filter(pk=quotation_id).update(status=QUOTATION_STATUS.CONVERTED, converted_order=order)
        quotation = Quotation.objects.select_related("order_request").filter(pk=quotation_id).first()
        if quotation:
            log(f"Converted to order {order.order_id}", user=user, quotation=quotation)
        if quotation and quotation.order_request_id:
            request_obj = quotation.order_request
            if request_obj.sample_given and hasattr(request_obj, "sample_record"):
                SampleRecord.objects.filter(pk=request_obj.sample_record.pk).update(
                    status=QUOTATION_STATUS.CONVERTED, converted_order=order)


def image_data_uri(field):
    if not field:
        return ""
    try:
        with field.open("rb") as handle:
            data = handle.read()
    except (OSError, ValueError):
        return ""
    mime = mimetypes.guess_type(field.name)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def prefill_from_order_request(order_request):
    customer = order_request.customer
    name = ""
    if customer:
        name = customer.company or customer.name
    items = []
    for it in order_request.request_items.select_related("variant"):
        spec = ", ".join(f"{k}: {v}" for k, v in (it.variant.attributes or {}).items()) if it.variant else ""
        items.append({
            "name": it.product_name or (it.product.name if it.product else ""),
            "spec": spec,
            "mode": "fixed",
            "qty": it.quantity,
            "unit_price": str(it.discount_price or it.price or 0),
            "slabs": [],
            "product_id": it.product_id,
            "variant_id": it.variant_id,
        })
    return {
        "customer_name": name,
        "phone": customer.phone if customer and customer.phone else "",
        "items": items,
    }
