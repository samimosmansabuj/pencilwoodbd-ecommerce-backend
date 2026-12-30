import calendar
import csv
from datetime import datetime, timedelta
from decimal import Decimal
from io import BytesIO, StringIO

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from order.models import Order
from pencilwoodbd.choices import STATUS

from .reports import kind_filter, order_figures, resolve_range

PDF_SECTIONS = (
    "sales", "lost", "profit", "expense", "delivered", "status", "product", "product_cost", "day",
    "orders", "order_products", "order_list",
)
FORMATS = ("pdf", "xlsx", "docx", "csv")

MIME = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "csv": "text/csv; charset=utf-8",
}


def parse_period(params):
    today = timezone.localdate()
    period = params.get("period") or params.get("scope") or "today"

    def parse(key):
        try:
            return datetime.strptime(params.get(key, ""), "%Y-%m-%d").date()
        except ValueError:
            return today

    def month_bounds(key):
        try:
            d = datetime.strptime(params.get(key, ""), "%Y-%m").date()
        except ValueError:
            d = today.replace(day=1)
        return d, d.replace(day=calendar.monthrange(d.year, d.month)[1])

    if period == "yesterday":
        start = end = today - timedelta(days=1)
    elif period == "day":
        start = end = parse("date")
    elif period == "range":
        start, end = sorted((parse("start_date"), parse("end_date")))
    elif period == "month_pick":
        start, end = month_bounds("month")
    elif period == "month_range":
        first, last = sorted((month_bounds("from_month"), month_bounds("to_month")))
        start, end = first[0], last[1]
    elif period == "year":
        try:
            year = int(params.get("year", today.year))
        except ValueError:
            year = today.year
        year = min(max(year, 2000), 2100)
        start, end = datetime(year, 1, 1).date(), datetime(year, 12, 31).date()
    elif period in ("month", "last_month"):
        start, end, _key, _err = resolve_range({"range": period})
    elif period in ("all", "total"):
        first = Order.objects.order_by("created_at").values_list("created_at", flat=True).first()
        start = timezone.localtime(first).date() if first else today
        end = today
    else:
        period = "today"
        start = end = today
    end = min(end, today) if start <= today else end
    return start, end, period


def parse_sections(params):
    chosen = set(params.getlist("sections")) & set(PDF_SECTIONS)
    return {key: (key in chosen if chosen else True) for key in PDF_SECTIONS}


def parse_statuses(params):
    valid = [value for value, _label in STATUS.choices]
    chosen = [s for s in params.getlist("statuses") if s in valid]
    return chosen or [s for s in valid if s != STATUS.CANCELLED]


def order_blocks(start, end, statuses, sec, kind="all"):
    if not (sec["orders"] or sec["order_products"] or sec["order_list"]):
        return []

    orders = (
        kind_filter(Order.objects.filter(created_at__date__range=(start, end), status__in=statuses), kind)
        .select_related("customer")
        .prefetch_related("order_items__variant", "order_items__product")
        .order_by("created_at")
    )
    labels = dict(STATUS.choices)
    per_status, products, listing = {}, {}, []
    total = Decimal("0")

    for o in orders:
        f = order_figures(o)
        total += f["total"]
        bucket = per_status.setdefault(o.status, [0, Decimal("0")])
        bucket[0] += 1
        bucket[1] += f["total"]
        for item in o.order_items.all():
            row = products.setdefault((item.display_name, item.variant_label), [0, Decimal("0")])
            unit = item.discount_price if item.discount_price is not None else item.price
            row[0] += item.quantity
            row[1] += Decimal(unit or 0) * item.quantity
        customer = o.customer
        listing.append([
            o.order_id or o.id,
            timezone.localtime(o.created_at).strftime("%d %b %Y"),
            o.display_customer_name or "-",
            (customer.phone if customer else "") or "-",
            o.district or "-",
            f["qty"],
            f["total"],
            labels.get(o.status, o.status),
        ])

    blocks = []
    if sec["orders"]:
        rows = [[labels.get(s, s), per_status[s][0], per_status[s][1]] for s in statuses if s in per_status]
        rows.append(["Total", len(listing), total])
        blocks.append({"title": "Orders summary", "headers": ["Status", "Orders", "Amount"], "rows": rows})
    if sec["order_products"]:
        rows = [[name, variant or "-", qty, amount] for (name, variant), (qty, amount)
                in sorted(products.items(), key=lambda kv: (-kv[1][0], kv[0][0]))]
        blocks.append({"title": "Ordered products", "headers": ["Product", "Variant", "Pieces", "Amount"], "rows": rows})
    if sec["order_list"]:
        blocks.append({
            "title": "Order list",
            "headers": ["Order", "Date", "Customer", "Phone", "District", "Pcs", "Amount", "Status"],
            "rows": listing,
        })
    return blocks


def blocks_as_text(blocks):
    return [{"title": b["title"], "headers": b["headers"], "rows": [[_text(v) for v in row] for row in b["rows"]]} for b in blocks]


def build_blocks(r, sec):
    blocks = []

    def block(title, headers, rows):
        blocks.append({"title": title, "headers": headers, "rows": rows})

    if sec["sales"]:
        block("Sales", ["Item", "Value"], [
            ["All orders placed", r["total_orders"]],
            ["Valid orders", r["sales_orders"]],
            ["Pieces sold", r["total_qty"]],
            ["Products total", r["items_total"]],
            ["Shipping total", r["shipping_total"]],
            ["Discount (coupon + extra)", r["discount_total"]],
            ["Total sales", r["total_sales"]],
            ["Advance received", r["advance_total"]],
            ["Due to collect", r["due_to_collect"]],
        ])
    if sec["sales"] and r["by_kind"]:
        block("Website vs Manual", ["Type", "Orders placed", "Valid orders", "Cancelled / returned", "Pieces", "Sales", "Advance"], [
            [k["label"], k["placed"], k["valid"], k["lost"], k["qty"], k["sales"], k["advance"]] for k in r["by_kind"]
        ])
    if sec["lost"]:
        block("Cancelled & Returned", ["Item", "Value"], [["Cancelled / returned orders", r["lost_orders"]]])
    if sec["profit"]:
        rows = [
            ["Product cost", r["product_cost"]],
            ["Gross profit", r["gross_profit"]],
            ["Estimated profit", r["profit"]],
            ["Realized profit", r["realized_profit"]],
        ]
        if r["missing_cost_items"]:
            rows.append(["Items with unknown cost price", r["missing_cost_items"]])
        block("Cost & Profit", ["Item", "Value"], rows)
    if r["expense_excluded"] and (sec["profit"] or sec["expense"]):
        block("Note", ["Note"], [["Expense is not split by order type, so profit here is before expense."]])
    if sec["expense"] and not r["expense_excluded"]:
        block("Expense", ["Item", "Value"], [["Total expense", r["expense_total"]]])
        if r["expense_rows"]:
            block("Expense by category", ["Category", "Entries", "Amount"],
                  [[e["category"], e["count"], e["total"]] for e in r["expense_rows"]])
    if sec["delivered"]:
        block("Delivered", ["Item", "Value"], [
            ["Delivered orders", r["delivered_count"]],
            ["Delivered amount", r["delivered_total"]],
        ])
    if sec["status"]:
        block("Status wise", ["Status", "Orders", "Amount"],
              [[s["status"], s["count"], s["amount"]] for s in r["status_rows"]])
    if sec["product"]:
        headers = ["Product", "Variant", "Pieces", "Sales"]
        if sec["product_cost"]:
            headers += ["Cost", "Profit"]
        rows = []
        for p in r["product_rows"]:
            row = [p["product"], p["variant"] or "-", p["qty"], p["amount"]]
            if sec["product_cost"]:
                row += [p["cogs"], p["profit"]]
            rows.append(row)
        block("Product wise", headers, rows)
    if sec["day"] and r["start"] != r["end"] and r["day_rows"]:
        headers = ["Date", "Orders", "Sales"]
        if sec["sales"]:
            headers.append("Advance")
        if sec["profit"]:
            headers.append("Cost")
        if sec["expense"]:
            headers.append("Expense")
        if sec["profit"]:
            headers.append("Profit")
        rows = []
        for d in r["day_rows"]:
            row = [d["date"].strftime("%d %b %Y"), d["orders"], d["sales"]]
            if sec["sales"]:
                row.append(d["advance"])
            if sec["profit"]:
                row.append(d["cogs"])
            if sec["expense"]:
                row.append(d["expense"])
            if sec["profit"]:
                row.append(d["profit"])
            rows.append(row)
        block("Day wise", headers, rows)
    return blocks


def _text(value):
    if isinstance(value, Decimal):
        return f"{value:,.2f}"
    return "" if value is None else str(value)


def _csv_safe(value):
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _title(start, end, days, label=""):
    suffix = f" - {label}" if label else ""
    return f"Sales Report{suffix}: {start:%d %b %Y} to {end:%d %b %Y} ({days} day{'s' if days != 1 else ''})"


def to_csv(blocks, start, end, days, label=""):
    out = StringIO()
    w = csv.writer(out)
    w.writerow([_title(start, end, days, label)])
    for b in blocks:
        w.writerow([])
        w.writerow([b["title"]])
        w.writerow(b["headers"])
        for row in b["rows"]:
            w.writerow([_csv_safe(v) for v in row])
    return ("\ufeff" + out.getvalue()).encode("utf-8")


def to_xlsx(blocks, start, end, days, label=""):
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="1F4E78")

    wb = Workbook()
    wb.remove(wb.active)
    if not blocks:
        wb.create_sheet("Report")
    for b in blocks:
        ws = wb.create_sheet(b["title"][:31])
        ws["A1"] = _title(start, end, days, label)
        ws["A1"].font = Font(bold=True, size=13)
        for ci, h in enumerate(b["headers"], start=1):
            c = ws.cell(row=3, column=ci, value=h)
            c.font, c.fill, c.border = head_font, head_fill, border
            c.alignment = Alignment(horizontal="center")
        for ri, row in enumerate(b["rows"], start=4):
            for ci, v in enumerate(row, start=1):
                if isinstance(v, Decimal):
                    v = float(v)
                c = ws.cell(row=ri, column=ci, value=v)
                if isinstance(v, str):
                    c.data_type = "s"
                if isinstance(v, float):
                    c.number_format = "#,##0.00"
                c.border = border
        for ci in range(1, len(b["headers"]) + 1):
            longest = max([len(_text(b["headers"][ci - 1]))] + [len(_text(r[ci - 1])) for r in b["rows"]])
            ws.column_dimensions[get_column_letter(ci)].width = min(max(longest + 3, 14), 50)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_docx(blocks, start, end, days, label=""):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    doc.add_heading(f"Sales Report - {label}" if label else "Sales Report", level=1)
    doc.add_paragraph(f"{start:%d %b %Y} to {end:%d %b %Y} ({days} day{'s' if days != 1 else ''})")
    for b in blocks:
        doc.add_heading(b["title"], level=2)
        table = doc.add_table(rows=1, cols=len(b["headers"]))
        table.style = "Light Grid Accent 1"
        for i, h in enumerate(b["headers"]):
            table.rows[0].cells[i].text = str(h)
        for row in b["rows"]:
            cells = table.add_row().cells
            for i, v in enumerate(row):
                cells[i].text = _text(v)
                if isinstance(v, (Decimal, int, float)):
                    cells[i].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def export_response(fmt, blocks, start, end, days, kind="all", label=""):
    data = {"csv": to_csv, "xlsx": to_xlsx, "docx": to_docx}[fmt](blocks, start, end, days, label)
    resp = HttpResponse(data, content_type=MIME[fmt])
    resp["Content-Disposition"] = f'attachment; filename="sales_report_{kind + '_' if kind != 'all' else ''}{start}_{end}.{fmt}"'
    return resp