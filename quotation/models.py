from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from pencilwoodbd.choices import QUOTATION_ASSET_KIND, QUOTATION_DISPLAY_STATUS, QUOTATION_FONT_FAMILY, QUOTATION_STATUS

STATUS_LABELS = dict(QUOTATION_DISPLAY_STATUS.choices)


class QuotationSettings(models.Model):
    supplier_name = models.CharField(max_length=150, blank=True, default="")
    tagline = models.CharField(max_length=200, blank=True, default="")
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    email = models.CharField(max_length=150, blank=True)
    logo = models.ImageField(upload_to="quotation/", blank=True, null=True)
    primary_color = models.CharField(max_length=7, default="#17324d")
    secondary_color = models.CharField(max_length=7, default="#2d5a87")
    soft_color = models.CharField(max_length=7, default="#eef3f9")
    text_color = models.CharField(max_length=7, default="#1f2a37")
    muted_color = models.CharField(max_length=7, default="#5d6b7a")
    line_color = models.CharField(max_length=7, default="#cfdbe8")
    panel_color = models.CharField(max_length=7, default="#f7f9fc")
    thead_text_color = models.CharField(max_length=7, default="#ffffff")
    font_family = models.CharField(max_length=10, choices=QUOTATION_FONT_FAMILY.choices, default=QUOTATION_FONT_FAMILY.SERIF)
    font_size = models.PositiveSmallIntegerField(default=10)
    default_vat_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("5"))
    default_tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("5"))

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def site(self):
        from site_app.models import SiteContent
        return SiteContent.objects.first()

    @property
    def site_name(self):
        return getattr(self.site, "brand_name", None) or "PencilWoodBD"

    @property
    def site_tagline(self):
        return getattr(self.site, "site_slogan", None) or ""

    @property
    def site_phone(self):
        return getattr(self.site, "brand_phone", None) or ""

    @property
    def site_email(self):
        return getattr(self.site, "brand_email", None) or ""

    @property
    def display_name(self):
        return self.supplier_name or self.site_name

    @property
    def display_tagline(self):
        return self.tagline or self.site_tagline

    @property
    def display_phone(self):
        return self.phone or self.site_phone

    @property
    def display_email(self):
        return self.email or self.site_email

    @property
    def display_logo(self):
        return self.logo or getattr(self.site, "logo", None) or getattr(self.site, "secondary_logo", None)

    def __str__(self):
        return "Quotation settings"


class QuotationTerm(models.Model):
    label = models.CharField(max_length=100)
    text = models.TextField()
    show_advance = models.BooleanField(default=False)
    is_default = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.label


class BankAccount(models.Model):
    bank_name = models.CharField(max_length=150)
    account_name = models.CharField(max_length=150)
    account_number = models.CharField(max_length=60)
    branch = models.CharField(max_length=150, blank=True)
    routing_number = models.CharField(max_length=40, blank=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.bank_name} - {self.account_number}"


class QuotationAsset(models.Model):
    kind = models.CharField(max_length=10, choices=QUOTATION_ASSET_KIND.choices)
    name = models.CharField(max_length=100)
    image = models.ImageField(upload_to="quotation/")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["kind", "name"]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.name}"


class Quotation(models.Model):
    number = models.CharField(max_length=30, unique=True)
    order_request = models.ForeignKey("order.OrderRequest", on_delete=models.SET_NULL, null=True, blank=True, related_name="quotations")
    customer = models.ForeignKey("authentication.Customer", on_delete=models.SET_NULL, null=True, blank=True, related_name="quotations")
    customer_name = models.CharField(max_length=255)
    contact_name = models.CharField(max_length=150, blank=True)
    contact_designation = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=QUOTATION_STATUS.choices, default=QUOTATION_STATUS.SENT)
    converted_order = models.ForeignKey("order.Order", on_delete=models.SET_NULL, null=True, blank=True, related_name="quotations")
    next_follow_up = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey("authentication.CustomUser", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    updated_by = models.ForeignKey("authentication.CustomUser", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.number

    @property
    def latest(self):
        cached = getattr(self, "_latest", None)
        if cached is None:
            cached = self.revisions.order_by("-version").first()
            self._latest = cached
        return cached

    @property
    def revision_count(self):
        return self.revisions.count()

    @property
    def in_samples(self):
        return bool(self.order_request_id and self.order_request.sample_given)

    @property
    def display_status(self):
        if self.status == QUOTATION_STATUS.SENT and self.latest and self.latest.expiry_date < timezone.localdate():
            return QUOTATION_DISPLAY_STATUS.EXPIRED
        return self.status

    @property
    def display_status_label(self):
        return STATUS_LABELS[self.display_status]


class QuotationRevision(models.Model):
    quotation = models.ForeignKey(Quotation, on_delete=models.CASCADE, related_name="revisions")
    version = models.PositiveIntegerField(default=1)
    date = models.DateField(default=timezone.localdate)
    greeting = models.CharField(max_length=200, blank=True)
    intro = models.TextField(blank=True)
    items = models.JSONField(default=list)
    selections = models.JSONField(default=dict, blank=True)
    advance_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("50"))
    validity_days = models.PositiveIntegerField(default=30)
    terms = models.JSONField(default=list)
    closing = models.TextField(blank=True)
    note = models.TextField(blank=True)
    vat_enabled = models.BooleanField(default=False)
    vat_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("5"))
    tax_enabled = models.BooleanField(default=False)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("5"))
    bank_accounts = models.JSONField(default=list, blank=True)
    updated_on = models.DateField(null=True, blank=True)
    signature = models.ForeignKey(QuotationAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    seal = models.ForeignKey(QuotationAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    signature_scale = models.PositiveIntegerField(default=100)
    seal_scale = models.PositiveIntegerField(default=100)
    signature_x = models.FloatField(default=0)
    signature_y = models.FloatField(default=0)
    seal_x = models.FloatField(default=0)
    seal_y = models.FloatField(default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total_ready = models.BooleanField(default=True)
    created_by = models.ForeignKey("authentication.CustomUser", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["version"]
        unique_together = [("quotation", "version")]

    @property
    def expiry_date(self):
        return self.date + timedelta(days=self.validity_days)

    @property
    def show_advance(self):
        return any(t.get("show_advance", t.get("label") == "Payment Terms") for t in self.terms)

    @property
    def advance(self):
        return (self.total * self.advance_percent / Decimal("100")).quantize(Decimal("0.01"))

    @property
    def balance(self):
        return self.total - self.advance

    @property
    def balance_percent(self):
        return Decimal("100") - self.advance_percent


class SampleRecord(models.Model):
    order_request = models.OneToOneField("order.OrderRequest", on_delete=models.CASCADE, related_name="sample_record")
    status = models.CharField(max_length=20, choices=QUOTATION_STATUS.choices, default=QUOTATION_STATUS.SENT)
    converted_order = models.ForeignKey("order.Order", on_delete=models.SET_NULL, null=True, blank=True, related_name="samples")
    next_follow_up = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def display_status(self):
        return self.status

    @property
    def display_status_label(self):
        return STATUS_LABELS[self.status]


class FollowUpNote(models.Model):
    quotation = models.ForeignKey(Quotation, on_delete=models.CASCADE, null=True, blank=True, related_name="notes")
    sample = models.ForeignKey(SampleRecord, on_delete=models.CASCADE, null=True, blank=True, related_name="notes")
    note = models.TextField()
    next_follow_up = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey("authentication.CustomUser", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class QuotationActivityLog(models.Model):
    quotation = models.ForeignKey(Quotation, on_delete=models.CASCADE, null=True, blank=True, related_name="activity_logs")
    sample = models.ForeignKey(SampleRecord, on_delete=models.CASCADE, null=True, blank=True, related_name="activity_logs")
    user = models.ForeignKey("authentication.CustomUser", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    action = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @classmethod
    def log(cls, action, user=None, quotation=None, sample=None):
        return cls.objects.create(
            quotation=quotation,
            sample=sample,
            user=user if (user and getattr(user, "is_authenticated", True)) else None,
            action=action,
        )

