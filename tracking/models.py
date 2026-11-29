import uuid
from django.db import models
from pencilwoodbd.choices import OTP_PURPOSE

class EVENT_TYPE(models.TextChoices):
    PAGE_VIEW = "page_view", "Page View"
    PRODUCT_VIEW = "product_view", "Product View"
    CATEGORY_VIEW = "category_view", "Category View"
    VARIANT_VIEW = "variant_view", "Variant View"
    SEARCH = "search", "Search"
    ADD_TO_CART = "add_to_cart", "Add To Cart"
    REMOVE_FROM_CART = "remove_from_cart", "Remove From Cart"
    WISHLIST_ADD = "wishlist_add", "Wishlist Add"
    WISHLIST_REMOVE = "wishlist_remove", "Wishlist Remove"
    CHECKOUT_START = "checkout_start", "Checkout Start"
    ORDER_PLACED = "order_placed", "Order Placed"
    LOGIN = "login", "Login"
    SIGNUP = "signup", "Signup"
    OTP_SENT = "otp_sent", "OTP Sent"
    OTP_VERIFIED = "otp_verified", "OTP Verified"
    CUSTOM = "custom", "Custom"


class VisitorProfile(models.Model):
    
    visitor_id = models.UUIDField(unique=True, db_index=True, default=uuid.uuid4, editable=False)
    customer = models.ForeignKey(
        "authentication.Customer", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="visitor_profiles"
    )

    first_ip = models.GenericIPAddressField(null=True, blank=True)
    last_ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(null=True, blank=True)

    utm_source = models.CharField(max_length=100, null=True, blank=True)
    utm_medium = models.CharField(max_length=100, null=True, blank=True)
    utm_campaign = models.CharField(max_length=100, null=True, blank=True)
    landing_url = models.CharField(max_length=500, null=True, blank=True)
    referrer = models.CharField(max_length=500, null=True, blank=True)

    total_page_views = models.PositiveIntegerField(default=0)
    total_visits = models.PositiveIntegerField(default=0)

    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-last_seen"]
        indexes = [
            models.Index(fields=["customer", "-last_seen"]),
        ]
        verbose_name = "Visitor Profile"
        verbose_name_plural = "Visitor Profiles"

    def __str__(self):
        return f"{self.customer or 'Guest'} | {str(self.visitor_id)[:8]}"


class ActivityEvent(models.Model):
    visitor = models.ForeignKey(VisitorProfile, on_delete=models.CASCADE, related_name="events")
    customer = models.ForeignKey(
        "authentication.Customer", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="activity_events"
    )

    event_type = models.CharField(
        max_length=30, choices=EVENT_TYPE.choices, default=EVENT_TYPE.PAGE_VIEW, db_index=True
    )

    page_url = models.CharField(max_length=500, blank=True, null=True)
    page_title = models.CharField(max_length=255, blank=True, null=True)
    referrer = models.CharField(max_length=500, blank=True, null=True)

    product = models.ForeignKey(
        "product.Product", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="activity_events"
    )

    variant = models.ForeignKey(
        "product.ProductVariant", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="activity_events"
    )
    variant_label = models.CharField(max_length=255, blank=True, null=True, db_index=True)

    meta = models.JSONField(blank=True, null=True, default=dict)

    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["customer", "-created_at"]),
            models.Index(fields=["visitor", "-created_at"]),
            models.Index(fields=["event_type", "-created_at"]),
            models.Index(fields=["product", "-created_at"]),
        ]
        verbose_name = "Activity Event"
        verbose_name_plural = "Activity Events"

    def __str__(self):
        return f"{self.event_type} | visitor#{self.visitor_id} | {self.created_at:%Y-%m-%d %H:%M}"

    @property
    def display_meta(self):
        if not isinstance(self.meta, dict):
            return None
        data = {k: v for k, v in self.meta.items() if k not in ("product_id", "variant_id") and v not in (None, "")}
        return data or None


class OTPAction(models.Model):
    OTP_VALID_MINUTES = 5

    phone = models.CharField(max_length=20, db_index=True)
    purpose = models.CharField(max_length=20, choices=OTP_PURPOSE.choices, default=OTP_PURPOSE.OTHER, db_index=True)
    otp_setting_on = models.BooleanField(default=False)

    send_ok = models.BooleanField(default=True)
    send_error = models.CharField(max_length=500, blank=True, default="")
    sms_response = models.JSONField(blank=True, null=True)

    entered_count = models.PositiveSmallIntegerField(default=0)
    wrong_count = models.PositiveSmallIntegerField(default=0)
    is_verified = models.BooleanField(default=False, db_index=True)
    first_entered_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    visitor = models.ForeignKey(
        VisitorProfile, null=True, blank=True, on_delete=models.SET_NULL, related_name="otp_actions"
    )
    customer = models.ForeignKey(
        "authentication.Customer", null=True, blank=True, on_delete=models.SET_NULL, related_name="otp_actions"
    )
    order_attempt = models.ForeignKey(
        "order.OrderAttempt", null=True, blank=True, on_delete=models.SET_NULL, related_name="otp_actions"
    )
    order = models.ForeignKey(
        "order.Order", null=True, blank=True, on_delete=models.SET_NULL, related_name="otp_actions"
    )

    name = models.CharField(max_length=255, blank=True, null=True)
    address = models.CharField(max_length=255, blank=True, null=True)
    district = models.CharField(max_length=255, blank=True, null=True)
    products = models.JSONField(default=list, blank=True)
    source = models.CharField(max_length=100, blank=True, null=True)
    landing_page_code = models.CharField(max_length=100, blank=True, null=True)
    utm_source = models.CharField(max_length=100, blank=True, null=True)
    utm_medium = models.CharField(max_length=100, blank=True, null=True)
    utm_campaign = models.CharField(max_length=255, blank=True, null=True)

    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=1000, blank=True, default="")
    device_hash = models.CharField(max_length=64, blank=True, default="")
    page_url = models.CharField(max_length=500, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["phone", "-created_at"])]
        verbose_name = "OTP Action"
        verbose_name_plural = "OTP Actions"

    def __str__(self):
        return f"OTP {self.phone} | {self.created_at:%Y-%m-%d %H:%M}"

    @property
    def is_expired(self):
        from django.utils import timezone
        from datetime import timedelta
        return timezone.now() > self.created_at + timedelta(minutes=self.OTP_VALID_MINUTES)

    @property
    def outcome(self):
        if not self.send_ok:
            return "send_failed"
        if self.is_verified:
            return "verified"
        if self.entered_count:
            return "wrong"
        if self.is_expired:
            return "not_entered"
        return "waiting"
