import json
import re
from datetime import date

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.template.loader import render_to_string
from django.utils import timezone
from django.views import View

from order.models import OrderRequest
from product.models import Product

from . import services
from pencilwoodbd.choices import QUOTATION_ASSET_KIND, QUOTATION_DISPLAY_STATUS, QUOTATION_FONT_FAMILY, QUOTATION_STATUS

from site_app.models import BusinessPad
from .models import BankAccount, FollowUpNote, Quotation, QuotationAsset, QuotationRevision, QuotationSettings, QuotationTerm, SampleRecord

LOGIN_URL = "admin_login"
FILTER_CHOICES = [("", "All")] + list(QUOTATION_DISPLAY_STATUS.choices)


def user_name(user):
    if not user:
        return ""
    full = user.get_full_name() if hasattr(user, "get_full_name") else ""
    return full or getattr(user, "username", "") or str(user)


def terms_json():
    return json.dumps([{"id": t.pk, "label": t.label, "text": t.text, "show_advance": t.show_advance, "is_default": t.is_default}
                       for t in QuotationTerm.objects.all()])


def banks_json():
    return json.dumps([{"id": b.pk, "bank_name": b.bank_name, "account_name": b.account_name, "account_number": b.account_number,
                        "branch": b.branch, "routing_number": b.routing_number} for b in BankAccount.objects.all()])


def parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def products_json():
    return json.dumps([{"id": p.id, "name": p.name} for p in Product.objects.order_by("name")])


def filter_records(records, request, with_expiry=True):
    status = request.GET.get("status", "")
    q = request.GET.get("q", "").strip().lower()
    due = request.GET.get("due") == "1"
    today = timezone.localdate()
    result = []
    for rec in records:
        if status and rec.display_status != status:
            continue
        if due and not (rec.status == QUOTATION_STATUS.SENT and rec.next_follow_up and rec.next_follow_up <= today):
            continue
        if q and q not in rec.search_text.lower():
            continue
        result.append(rec)
    return result


class QuotationFormView(LoginRequiredMixin, View):
    login_url = LOGIN_URL
    template_name = "db_quotation/quotation_form.html"

    def get_context(self, quotation=None, order_request=None):
        settings_obj = QuotationSettings.get()
        services.ensure_term_library()
        if quotation:
            rev = quotation.latest
            bank_ids = [
                b.pk for b in BankAccount.objects.all()
                if any(s.get("account_number") == b.account_number and s.get("bank_name") == b.bank_name for s in rev.bank_accounts)
            ]
            initial = {
                "customer_name": quotation.customer_name,
                "contact_name": quotation.contact_name,
                "contact_designation": quotation.contact_designation,
                "phone": quotation.phone,
                "address": quotation.address,
                "greeting": rev.greeting,
                "intro": rev.intro,
                "items": rev.items,
                "advance_percent": str(rev.advance_percent.normalize()),
                "validity_days": rev.validity_days,
                "terms": rev.terms,
                "closing": rev.closing,
                "note": rev.note,
                "vat_enabled": rev.vat_enabled,
                "vat_percent": str(rev.vat_percent.normalize()),
                "tax_enabled": rev.tax_enabled,
                "tax_percent": str(rev.tax_percent.normalize()),
                "bank_accounts": bank_ids,
                "signature": rev.signature_id,
                "seal": rev.seal_id,
                "signature_scale": rev.signature_scale,
                "seal_scale": rev.seal_scale,
                "signature_x": rev.signature_x,
                "signature_y": rev.signature_y,
                "seal_x": rev.seal_x,
                "seal_y": rev.seal_y,
                "selections": rev.selections,
            }
        else:
            base = services.prefill_from_order_request(order_request) if order_request else {
                "customer_name": "", "contact_name": "", "contact_designation": "", "phone": "", "address": "", "items": []}
            initial = {
                **base,
                "greeting": services.default_greeting(base["customer_name"], base.get("contact_name", "")),
                "intro": services.default_intro(base["customer_name"] or "your company"),
                "advance_percent": "50",
                "validity_days": 30,
                "terms": [{"label": t.label, "text": t.text, "show_advance": t.show_advance} for t in QuotationTerm.objects.filter(is_default=True)],
                "closing": services.DEFAULT_CLOSING,
                "note": "",
                "vat_enabled": False,
                "vat_percent": str(settings_obj.default_vat_percent.normalize()),
                "tax_enabled": False,
                "tax_percent": str(settings_obj.default_tax_percent.normalize()),
                "bank_accounts": [],
                "signature": getattr(QuotationAsset.objects.filter(kind=QUOTATION_ASSET_KIND.SIGNATURE).first(), "pk", None),
                "seal": getattr(QuotationAsset.objects.filter(kind=QUOTATION_ASSET_KIND.SEAL).first(), "pk", None),
                "signature_scale": 100,
                "seal_scale": 100,
                "signature_x": 0,
                "signature_y": 0,
                "seal_x": 0,
                "seal_y": 0,
            }
        return {
            "quotation": quotation,
            "order_request": order_request,
            "initial": initial,
            "initial_json": json.dumps(initial, default=str),
            "products_json": products_json(),
            "term_library_json": terms_json(),
            "bank_library_json": banks_json(),
            "signatures": QuotationAsset.objects.filter(kind=QUOTATION_ASSET_KIND.SIGNATURE),
            "seals": QuotationAsset.objects.filter(kind=QUOTATION_ASSET_KIND.SEAL),
        }

    def get(self, request, pk=None):
        if pk:
            quotation = get_object_or_404(Quotation, pk=pk)
            return render(request, self.template_name, self.get_context(quotation, quotation.order_request))
        order_request = None
        if request.GET.get("order_request"):
            order_request = get_object_or_404(OrderRequest, pk=request.GET["order_request"])
        return render(request, self.template_name, self.get_context(None, order_request))

    def post(self, request, pk=None):
        if pk:
            quotation = get_object_or_404(Quotation, pk=pk)
            items = services.normalize_items(json.loads(request.POST.get("items", "[]") or "[]"))
            if not request.POST.get("customer_name", "").strip() or not items:
                messages.error(request, "Customer name and at least one item are required.")
                return redirect("quotation_edit", pk=pk)
            if request.POST.get("mode") == "revision":
                revision = services.add_revision(quotation, request.POST, request.user)
                messages.success(request, f"Saved as new version v{revision.version}.")
            else:
                services.update_revision(quotation, request.POST, request.user)
                messages.success(request, "Quotation updated.")
            return redirect("quotation_print", pk=pk)

        order_request = None
        if request.POST.get("order_request"):
            order_request = get_object_or_404(OrderRequest, pk=request.POST["order_request"])
        items = services.normalize_items(json.loads(request.POST.get("items", "[]") or "[]"))
        if not request.POST.get("customer_name", "").strip() or not items:
            messages.error(request, "Customer name and at least one item are required.")
            target = redirect("quotation_new")
            if order_request:
                target["Location"] += f"?order_request={order_request.pk}"
            return target
        quotation = services.create_quotation(request.POST, request.user, order_request)
        messages.success(request, f"Quotation {quotation.number} created.")
        return redirect("quotation_print", pk=quotation.pk)


class QuotationListView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def get(self, request):
        queryset = Quotation.objects.select_related("order_request", "customer").prefetch_related("revisions")
        records = []
        for q in queryset:
            if q.in_samples:
                continue
            q.search_text = f"{q.number} {q.customer_name} {q.phone}"
            records.append(q)
        records = filter_records(records, request)
        return render(request, "db_quotation/quotation_list.html", {
            "records": records,
            "status_choices": FILTER_CHOICES,
            "f_status": request.GET.get("status", ""),
            "f_q": request.GET.get("q", ""),
            "f_due": request.GET.get("due") == "1",
            "today": timezone.localdate(),
        })


class QuotationDetailView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def get(self, request, pk):
        quotation = get_object_or_404(Quotation.objects.select_related("order_request", "converted_order"), pk=pk)
        rev = quotation.latest
        rows, _, _ = services.revision_rows(rev)
        return render(request, "db_quotation/quotation_detail.html", {
            "quotation": quotation,
            "rev": rev,
            "rows": rows,
            "options": services.option_totals(rev),
            "calc": services.revision_calc(rev),
            "logs": quotation.activity_logs.select_related("user"),
            "history": list(reversed(services.build_history(quotation))),
            "notes": quotation.notes.select_related("created_by"),
            "status_choices": QUOTATION_STATUS.choices,
            "today": timezone.localdate(),
        })


class QuotationActionView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def post(self, request, pk, action):
        quotation = get_object_or_404(Quotation, pk=pk)
        if action == "note":
            services.add_note(quotation, request.POST.get("note", ""), parse_date(request.POST.get("next_follow_up")), request.user)
            messages.success(request, "Follow-up saved.")
        elif action == "status":
            status = request.POST.get("status")
            if status in (QUOTATION_STATUS.SENT, QUOTATION_STATUS.LOST) and status != quotation.status:
                quotation.status = status
                quotation.updated_by = request.user
                quotation.save(update_fields=["status", "updated_by"])
                services.log(f"Status changed to {QUOTATION_STATUS(status).label}", user=request.user, quotation=quotation)
                messages.success(request, "Status updated.")
        elif action == "select":
            rev = quotation.latest
            selections = {}
            for key, value in request.POST.items():
                if key.startswith("slab_") and value.isdigit():
                    selections[key[5:]] = int(value)
            rev.selections = selections
            services.apply_totals(rev)
            rev.save(update_fields=["selections", "total", "total_ready"])
            picked = []
            for idx, s_idx in sorted(selections.items(), key=lambda kv: int(kv[0])):
                item = rev.items[int(idx)]
                picked.append(f"{item['name']} {item['slabs'][s_idx]['qty']:,} pcs")
            total_text = f", total {services.fmt_taka(rev.total)}" if rev.total_ready else ""
            services.log("Accepted quantity selected: " + (", ".join(picked) or "cleared") + total_text, user=request.user, quotation=quotation)
            messages.success(request, "Accepted quantity saved.")
        return redirect("quotation_detail", pk=pk)


def font_sources(pdf):
    if pdf:
        base = (settings.BASE_DIR / "static" / "quotation" / "fonts").as_uri()
    else:
        base = f"{settings.STATIC_URL}quotation/fonts"
    return [("QtnSerif", f"{base}/NotoSerifBengali"), ("QtnSans", f"{base}/NotoSansBengali")]


def render_document(request, quotation, revision, pdf=False, preview=False, settings_obj=None, auto_print=False, spacer_px=0):
    settings_obj = settings_obj or QuotationSettings.get()
    calc = services.revision_calc(revision)
    pad = BusinessPad.get_for("quotation")
    pad_uri = services.image_data_uri(pad.image) if pad.active else ""
    if not pad_uri:
        pad = None
    name = quotation.customer_name
    terms = [{"label": t["label"], "text": services.resolve_text(t["text"], name, revision)} for t in revision.terms]
    created_date = timezone.localtime(quotation.created_at).date() if quotation.created_at else timezone.localdate()
    updated_date = revision.updated_on or (revision.date if revision.version > 1 else None)
    extra_columns = int(calc["show_vat"]) + int(calc["show_tax"])
    return render_to_string("db_quotation/quotation_document.html", {
        "quotation": quotation,
        "rev": revision,
        "calc": calc,
        "rows": calc["rows"],
        "settings_obj": settings_obj,
        "pad": pad,
        "pad_uri": pad_uri,
        "pad_hide_brand": bool(pad and pad.hide_default_header),
        "logo_uri": services.image_data_uri(settings_obj.display_logo),
        "signature_uri": services.image_data_uri(revision.signature.image) if revision.signature else "",
        "seal_uri": services.image_data_uri(revision.seal.image) if revision.seal else "",
        "pdf": pdf,
        "preview": preview,
        "auto_print": auto_print,
        "spacer_px": spacer_px,
        "terms": terms,
        "intro_text": services.resolve_text(revision.intro, name, revision),
        "closing_text": services.resolve_text(revision.closing, name, revision),
        "note_text": services.resolve_text(revision.note, name, revision),
        "show_advance": revision.show_advance,
        "options": services.option_totals(revision),
        "banks": revision.bank_accounts or [],
        "created_date": created_date,
        "updated_date": updated_date,
        "created_by_name": user_name(quotation.created_by),
        "updated_by_name": user_name(quotation.updated_by),
        "extra_columns": extra_columns,
        "value_span": 1 + extra_columns,
        "sig_w": round(42 * revision.signature_scale / 100, 1),
        "sig_h": round(26 * revision.signature_scale / 100, 1),
        "seal_w": round(42 * revision.seal_scale / 100, 1),
        "seal_h": round(26 * revision.seal_scale / 100, 1),
        "fonts": font_sources(pdf),
        "footer_address": " ".join((settings_obj.address or "").split()),
    }, request=request)


def free_space_below_signature(document):
    page_box = document.pages[-1]._page_box
    for box in page_box.descendants():
        element = getattr(box, "element", None)
        if element is not None and element.get("id") == "sig-block":
            content_bottom = page_box.content_box_y() + page_box.height
            return content_bottom - (box.position_y + box.margin_height())
    return 0


class QuotationDocumentView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def get(self, request, pk, version=None, kind="print"):
        quotation = get_object_or_404(Quotation, pk=pk)
        revision = get_object_or_404(quotation.revisions, version=version) if version else quotation.latest
        if kind == "print":
            return HttpResponse(render_document(request, quotation, revision, auto_print=bool(request.GET.get("print"))))
        try:
            from weasyprint import HTML
        except (ImportError, OSError):
            return redirect(f"{reverse('quotation_rev_print', args=[pk, revision.version])}?print=1")
        base_url = str(settings.BASE_DIR)
        html = render_document(request, quotation, revision, pdf=True)
        rendered = HTML(string=html, base_url=base_url).render()
        free = free_space_below_signature(rendered)
        if free > 8:
            html = render_document(request, quotation, revision, pdf=True, spacer_px=free - 4)
            rendered = HTML(string=html, base_url=base_url).render()
        pdf = rendered.write_pdf()
        filename = f"{quotation.number.replace('/', '-')}-v{revision.version}.pdf"
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class QuotationPreviewView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def post(self, request):
        quotation = None
        if request.POST.get("quotation_id"):
            quotation = Quotation.objects.filter(pk=request.POST["quotation_id"]).first()
        if quotation is None:
            quotation = Quotation(number="Draft")
        services.apply_customer_fields(quotation, request.POST)
        if quotation.pk:
            quotation.updated_by = request.user
        else:
            quotation.created_by = request.user
        revision = services.revision_from_post(request.POST, QuotationRevision(version=1))
        if quotation.pk:
            revision.version = quotation.latest.version
            revision.selections = services.keep_selections(quotation.latest, revision)
        services.apply_totals(revision)
        return HttpResponse(render_document(request, quotation, revision, preview=True))


HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
COLOR_FIELDS = ("primary_color", "secondary_color", "soft_color", "text_color", "muted_color", "line_color", "panel_color", "thead_text_color")


def apply_settings_post(s, post):
    defaults = {"supplier_name": s.site_name, "tagline": s.site_tagline, "phone": s.site_phone, "email": s.site_email}
    for field in ("supplier_name", "tagline", "address", "phone", "email"):
        if field in post:
            value = post.get(field, "").strip()
            setattr(s, field, "" if value == defaults.get(field) else value)
    for field in COLOR_FIELDS:
        if HEX_COLOR.match(post.get(field, "")):
            setattr(s, field, post[field].lower())
    if post.get("font_family") in QUOTATION_FONT_FAMILY.values:
        s.font_family = post["font_family"]
    try:
        s.font_size = min(max(int(post.get("font_size", s.font_size)), 8), 13)
    except ValueError:
        pass
    for field in ("default_vat_percent", "default_tax_percent"):
        if field in post:
            setattr(s, field, services.clamp_percent(post.get(field), getattr(s, field)))
    return s


class QuotationSettingsPreviewView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def post(self, request):
        s = apply_settings_post(QuotationSettings.get(), request.POST)
        customer = "Sample Customer"
        revision = QuotationRevision(
            version=1,
            date=timezone.localdate(),
            greeting=services.default_greeting(customer),
            intro=services.default_intro(customer),
            items=services.normalize_items([
                {"name": "Wooden Mobile Stand", "spec": "Premium plywood, laser engraving and extra print.", "mode": "fixed", "qty": 1000, "unit_price": "30"},
                {"name": "Mobile Stand Packet", "spec": "Swedish board, matte lamination and four-color printing.", "mode": "fixed", "qty": 1000, "unit_price": "8"},
            ]),
            advance_percent=50,
            validity_days=7,
            terms=services.default_terms(),
            closing=services.DEFAULT_CLOSING,
            note="We are providing our customized pack and delivering with our own costing.",
            signature=QuotationAsset.objects.filter(kind=QUOTATION_ASSET_KIND.SIGNATURE).first(),
            seal=QuotationAsset.objects.filter(kind=QUOTATION_ASSET_KIND.SEAL).first(),
        )
        services.apply_totals(revision)
        quotation = Quotation(number="Sample", customer_name=customer, phone="", created_by=request.user)
        return HttpResponse(render_document(request, quotation, revision, preview=True, settings_obj=s))


class QuotationSettingsView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def get(self, request):
        s = QuotationSettings.get()
        services.ensure_term_library()
        return render(request, "db_quotation/quotation_settings.html", {
            "s": s,
            "terms": QuotationTerm.objects.all(),
            "banks": BankAccount.objects.all(),
            "font_choices": QUOTATION_FONT_FAMILY.choices,
            "d": {
                "supplier_name": s.display_name,
                "tagline": s.display_tagline,
                "phone": s.display_phone,
                "email": s.display_email,
            },
            "groups": [
                ("Signatures", QUOTATION_ASSET_KIND.SIGNATURE, QuotationAsset.objects.filter(kind=QUOTATION_ASSET_KIND.SIGNATURE)),
                ("Seals", QUOTATION_ASSET_KIND.SEAL, QuotationAsset.objects.filter(kind=QUOTATION_ASSET_KIND.SEAL)),
            ],
        })

    def post(self, request):
        action = request.POST.get("action")
        if action == "asset":
            kind = request.POST.get("kind")
            image = request.FILES.get("image")
            name = request.POST.get("name", "").strip()
            if kind in (QUOTATION_ASSET_KIND.SIGNATURE, QUOTATION_ASSET_KIND.SEAL) and image and name:
                QuotationAsset.objects.create(kind=kind, name=name, image=image)
                messages.success(request, "Image uploaded.")
            else:
                messages.error(request, "Name and image are required.")
        elif action == "delete_asset":
            QuotationAsset.objects.filter(pk=request.POST.get("asset_id")).delete()
            messages.success(request, "Image deleted.")
        elif action == "term_save":
            label = request.POST.get("label", "").strip()
            text = request.POST.get("text", "").strip()
            if label and text:
                term = QuotationTerm.objects.filter(pk=request.POST.get("term_id")).first() or QuotationTerm(
                    sort_order=(QuotationTerm.objects.order_by("-sort_order").values_list("sort_order", flat=True).first() or 0) + 1)
                term.label, term.text = label, text
                term.show_advance = request.POST.get("show_advance") == "on"
                term.is_default = request.POST.get("is_default") == "on"
                term.save()
                messages.success(request, "Condition saved.")
            else:
                messages.error(request, "Condition name and text are required.")
        elif action == "term_delete":
            QuotationTerm.objects.filter(pk=request.POST.get("term_id")).delete()
            messages.success(request, "Condition deleted.")
        elif action == "bank_save":
            fields = {k: request.POST.get(k, "").strip() for k in ("bank_name", "account_name", "account_number", "branch", "routing_number")}
            if fields["bank_name"] and fields["account_name"] and fields["account_number"]:
                bank = BankAccount.objects.filter(pk=request.POST.get("bank_id")).first() or BankAccount(
                    sort_order=(BankAccount.objects.order_by("-sort_order").values_list("sort_order", flat=True).first() or 0) + 1)
                for key, value in fields.items():
                    setattr(bank, key, value)
                bank.save()
                messages.success(request, "Bank account saved.")
            else:
                messages.error(request, "Bank name, account name and account number are required.")
        elif action == "bank_delete":
            BankAccount.objects.filter(pk=request.POST.get("bank_id")).delete()
            messages.success(request, "Bank account deleted.")
        else:
            s = QuotationSettings.get()
            apply_settings_post(s, request.POST)
            if request.FILES.get("logo"):
                s.logo = request.FILES["logo"]
            elif request.POST.get("clear_logo"):
                s.logo = None
            s.save()
            messages.success(request, "Quotation settings saved.")
        return redirect("quotation_settings")


class SampleListView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def get(self, request):
        queryset = SampleRecord.objects.select_related("order_request", "order_request__customer").prefetch_related("order_request__quotations__revisions")
        records = []
        for s in queryset:
            customer = s.order_request.customer
            s.customer_name = (customer.company or customer.name) if customer else f"Request #{s.order_request_id}"
            s.phone = customer.phone if customer and customer.phone else ""
            s.search_text = f"{s.customer_name} {s.phone} {s.order_request_id}"
            s.quotation_list = list(s.order_request.quotations.all())
            records.append(s)
        records = filter_records(records, request)
        return render(request, "db_sample/sample_list.html", {
            "records": records,
            "status_choices": [c for c in FILTER_CHOICES if c[0] != QUOTATION_DISPLAY_STATUS.EXPIRED],
            "f_status": request.GET.get("status", ""),
            "f_q": request.GET.get("q", ""),
            "f_due": request.GET.get("due") == "1",
            "today": timezone.localdate(),
        })


class SampleDetailView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def get(self, request, pk):
        sample = get_object_or_404(SampleRecord.objects.select_related("order_request", "order_request__customer", "converted_order"), pk=pk)
        quotations = list(sample.order_request.quotations.prefetch_related("revisions"))
        return render(request, "db_sample/sample_detail.html", {
            "sample": sample,
            "logs": sample.activity_logs.select_related("user"),
            "customer": sample.order_request.customer,
            "quotations": quotations,
            "histories": [(q, list(reversed(services.build_history(q)))) for q in quotations],
            "notes": sample.notes.select_related("created_by"),
            "status_choices": QUOTATION_STATUS.choices,
            "today": timezone.localdate(),
        })


class SampleActionView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def post(self, request, pk, action):
        sample = get_object_or_404(SampleRecord, pk=pk)
        if action == "note":
            services.add_note(sample, request.POST.get("note", ""), parse_date(request.POST.get("next_follow_up")), request.user)
            messages.success(request, "Follow-up saved.")
        elif action == "status":
            status = request.POST.get("status")
            if status in (QUOTATION_STATUS.SENT, QUOTATION_STATUS.LOST) and status != sample.status:
                sample.status = status
                sample.save(update_fields=["status"])
                services.log(f"Status changed to {QUOTATION_STATUS(status).label}", user=request.user, sample=sample)
                messages.success(request, "Status updated.")
        return redirect("sample_detail", pk=pk)


class ToggleSampleView(LoginRequiredMixin, View):
    login_url = LOGIN_URL

    def post(self, request, pk):
        order_request = get_object_or_404(OrderRequest, pk=pk)
        order_request.sample_given = not order_request.sample_given
        order_request.save(update_fields=["sample_given"])
        if order_request.sample_given:
            sample = services.ensure_sample(order_request)
            services.log("Marked as sample given", user=request.user, sample=sample)
            messages.success(request, "Marked as sample given. Tracked in the Samples section.")
            return redirect("sample_detail", pk=sample.pk)
        messages.success(request, "Sample mark removed.")
        return redirect("order_request_detail", id=pk)