from rest_framework import serializers

from authentication.models import Customer, CustomUser, OrderTrackRecord
from campaigns.models import Campaign
from marketing.models import Coupon, CouponUsage
from order.models import (
    Order,
    OrderActivityLog,
    OrderItem,
    OrderRequest,
    OrderRequestItem,
    Payment,
    PaymentMethod,
    Review,
    Shipment,
)
from product.models import Product, ProductVariant
from quotation.models import Quotation, SampleRecord
from site_app.models import DeliveryOption, Reminder
from tracking.models import OTPAction


# ---------------------------------------------------------------------------
# Forward / nested lookup serializers (select_related)
# ---------------------------------------------------------------------------
class ExternalStaffSerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomUser
        fields = [
            "id",
            "username",
            "email",
            "phone",
            "first_name",
            "last_name",
            "user_type",
        ]
        read_only_fields = fields


class ExternalCustomerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Customer
        fields = [
            "id",
            "company",
            "name",
            "phone",
            "second_phone",
            "whatsapp",
            "email",
            "source",
            "has_password",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ExternalCouponSerializer(serializers.ModelSerializer):
    class Meta:
        model = Coupon
        fields = [
            "id",
            "code",
            "discount_type",
            "discount_value",
            "max_discount_amount",
            "min_order_amount",
            "is_active",
            "start_date",
            "end_date",
            "max_uses_per_phone",
            "total_usage_limit",
            "customer_condition",
            "min_previous_orders",
            "order_history_scope",
            "count_orders_before_coupon_creation",
            "allow_on_landing",
            "allow_on_website",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ExternalCampaignSerializer(serializers.ModelSerializer):
    class Meta:
        model = Campaign
        fields = [
            "id",
            "title",
            "slug",
            "short_description",
            "start_at",
            "end_at",
            "is_active",
            "discount_base",
            "strike_price_display",
            "badge_mode",
            "badge_label",
            "allow_overlap",
            "allow_coupon",
            "include_product_gifts",
            "include_offers",
            "delivery_mode",
            "delivery_amount_source",
            "delivery_config",
            "delivery_basis",
            "mixed_cart_delivery",
        ]
        read_only_fields = fields


class ExternalProductSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "slug",
            "sku",
            "product_type",
            "has_variants",
            "price",
            "discount_price",
            "inventory_quantity",
            "inventory_type",
            "weight",
            "dimensions",
            "is_bestseller",
            "is_gift_only",
            "is_retail",
            "is_wholesale",
            "status",
            "has_customization",
            "customization_mode",
            "customization_price",
        ]
        read_only_fields = fields


class ExternalProductVariantSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductVariant
        fields = [
            "id",
            "sku",
            "barcode",
            "price",
            "discount_price",
            "compare_at_price",
            "customization_price",
            "title",
            "attributes",
            "inventory_quantity",
            "inventory_type",
            "weight",
            "dimensions",
            "is_active",
            "is_default",
        ]
        read_only_fields = fields


class ExternalDeliveryOptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliveryOption
        fields = [
            "id",
            "name",
            "type",
            "logo",
            "description",
            "is_active",
        ]
        read_only_fields = fields


class ExternalPaymentMethodSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentMethod
        fields = [
            "id",
            "payment_option",
            "account_number",
            "account_name",
            "amount",
            "transaction_id",
            "date_and_time",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


# ---------------------------------------------------------------------------
# Reverse OneToOne serializers (select_related)
# ---------------------------------------------------------------------------
class ExternalReviewSerializer(serializers.ModelSerializer):
    product = ExternalProductSerializer(read_only=True)
    customer = serializers.IntegerField(source="customer_id", read_only=True)

    class Meta:
        model = Review
        fields = [
            "id",
            "product",
            "customer",
            "rating",
            "title",
            "comment",
            "status",
            "created_at",
        ]
        read_only_fields = fields


class ExternalOrderRequestItemSerializer(serializers.ModelSerializer):
    product = ExternalProductSerializer(read_only=True)
    variant = ExternalProductVariantSerializer(read_only=True)
    current_total = serializers.ReadOnlyField()

    class Meta:
        model = OrderRequestItem
        fields = [
            "id",
            "product",
            "variant",
            "product_name",
            "sku",
            "quantity",
            "price",
            "discount_price",
            "discount_total_price",
            "snapshot",
            "current_total",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ExternalOrderRequestSerializer(serializers.ModelSerializer):
    customer = ExternalCustomerSerializer(read_only=True)
    work_assign = ExternalStaffSerializer(read_only=True)
    created_by = ExternalStaffSerializer(read_only=True)
    updated_by = ExternalStaffSerializer(read_only=True)
    request_items = ExternalOrderRequestItemSerializer(many=True, read_only=True)

    display_customer_name = serializers.ReadOnlyField()
    display_company = serializers.ReadOnlyField()
    display_second_phone = serializers.ReadOnlyField()
    display_email = serializers.ReadOnlyField()
    get_total_quantity = serializers.ReadOnlyField()

    class Meta:
        model = OrderRequest
        fields = [
            "id",
            "customer",
            "customer_name",
            "customer_company",
            "customer_second_phone",
            "customer_email",
            "shipping_address",
            "district",
            "note",
            "design_file",
            "is_urgent",
            "sample_given",
            "work_assign",
            "special_instructions",
            "order_created_date",
            "delivery_date",
            "advance_amount",
            "source",
            "payment_type",
            "delivery_type",
            "shipping_total",
            "total_cost",
            "status",
            "work_status",
            "converted_at",
            "metadata",
            "created_by",
            "updated_by",
            "display_customer_name",
            "display_company",
            "display_second_phone",
            "display_email",
            "get_total_quantity",
            "request_items",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


# ---------------------------------------------------------------------------
# Reverse ForeignKey serializers (prefetch_related)
# ---------------------------------------------------------------------------
class ExternalOrderItemSerializer(serializers.ModelSerializer):
    product = ExternalProductSerializer(read_only=True)
    variant = ExternalProductVariantSerializer(read_only=True)
    campaign = ExternalCampaignSerializer(read_only=True)

    current_total = serializers.ReadOnlyField()
    discount_total_price = serializers.ReadOnlyField()
    get_size_attribute = serializers.ReadOnlyField()
    get_color_attribute = serializers.ReadOnlyField()
    display_name = serializers.ReadOnlyField()
    is_gift = serializers.ReadOnlyField()
    is_customized = serializers.ReadOnlyField()
    customization_unit_price = serializers.ReadOnlyField()
    customization_total_price = serializers.ReadOnlyField()
    base_unit_price = serializers.ReadOnlyField()
    variant_label = serializers.ReadOnlyField()

    class Meta:
        model = OrderItem
        fields = [
            "id",
            "product",
            "variant",
            "product_name",
            "sku",
            "quantity",
            "price",
            "discount_price",
            "price_manually_edited",
            "customization_note",
            "campaign",
            "campaign_name",
            "regular_price",
            "product_sale_price",
            "base_price_used",
            "campaign_discount_type",
            "campaign_discount_value",
            "campaign_savings_amount",
            "campaign_savings_percent",
            "snapshot",
            "current_total",
            "discount_total_price",
            "get_size_attribute",
            "get_color_attribute",
            "display_name",
            "is_gift",
            "is_customized",
            "customization_unit_price",
            "customization_total_price",
            "base_unit_price",
            "variant_label",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ExternalShipmentSerializer(serializers.ModelSerializer):
    courier = ExternalDeliveryOptionSerializer(read_only=True)

    class Meta:
        model = Shipment
        fields = [
            "id",
            "courier",
            "tracking_number",
            "status",
            "label_url",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ExternalPaymentSerializer(serializers.ModelSerializer):
    payment_method = ExternalPaymentMethodSerializer(read_only=True)

    class Meta:
        model = Payment
        fields = [
            "id",
            "payment_method",
            "provider",
            "amount",
            "status",
            "transaction_id",
            "raw_response",
            "attempts",
            "created_at",
        ]
        read_only_fields = fields


class ExternalOrderActivityLogSerializer(serializers.ModelSerializer):
    user = ExternalStaffSerializer(read_only=True)

    class Meta:
        model = OrderActivityLog
        fields = [
            "id",
            "user",
            "action",
            "created_at",
        ]
        read_only_fields = fields


class ExternalOrderTrackRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderTrackRecord
        fields = [
            "id",
            "ip_address",
            "device_hash",
            "user_agent",
            "status_at_capture",
            "is_identity_blocked",
            "created_at",
        ]
        read_only_fields = fields


class ExternalCouponUsageSerializer(serializers.ModelSerializer):
    coupon = ExternalCouponSerializer(read_only=True)

    class Meta:
        model = CouponUsage
        fields = [
            "id",
            "coupon",
            "phone",
            "discount_applied",
            "created_at",
        ]
        read_only_fields = fields


class ExternalQuotationSerializer(serializers.ModelSerializer):
    created_by = ExternalStaffSerializer(read_only=True)
    updated_by = ExternalStaffSerializer(read_only=True)

    class Meta:
        model = Quotation
        fields = [
            "id",
            "number",
            "customer_name",
            "contact_name",
            "contact_designation",
            "phone",
            "address",
            "status",
            "next_follow_up",
            "created_by",
            "updated_by",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ExternalSampleRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = SampleRecord
        fields = [
            "id",
            "status",
            "next_follow_up",
            "created_at",
        ]
        read_only_fields = fields


class ExternalReminderSerializer(serializers.ModelSerializer):
    assigned_to = ExternalStaffSerializer(read_only=True)
    created_by = ExternalStaffSerializer(read_only=True)

    class Meta:
        model = Reminder
        fields = [
            "id",
            "note",
            "remind_date",
            "remind_time",
            "assigned_to",
            "created_by",
            "is_complete",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ExternalOTPActionSerializer(serializers.ModelSerializer):
    outcome = serializers.ReadOnlyField()
    is_expired = serializers.ReadOnlyField()

    class Meta:
        model = OTPAction
        fields = [
            "id",
            "phone",
            "purpose",
            "otp_setting_on",
            "send_ok",
            "send_error",
            "entered_count",
            "wrong_count",
            "is_verified",
            "first_entered_at",
            "verified_at",
            "outcome",
            "is_expired",
            "name",
            "address",
            "district",
            "products",
            "source",
            "landing_page_code",
            "utm_source",
            "utm_medium",
            "utm_campaign",
            "ip_address",
            "user_agent",
            "device_hash",
            "page_url",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


# ---------------------------------------------------------------------------
# Main Order serializer
# ---------------------------------------------------------------------------

def get_order_external_queryset():
    """Return an Order queryset preloaded for OrderSerializer with zero N+1 queries."""
    return Order.objects.select_related(
        # Forward ForeignKeys on Order
        "customer",
        "coupon",
        "created_by",
        "updated_by",
        # Reverse OneToOneFields on Order
        "order",  # Review (related_name="order")
        "order__product",
        "order_request",
        "order_request__customer",
        "order_request__work_assign",
        "order_request__created_by",
        "order_request__updated_by",
    ).prefetch_related(
        # Reverse ForeignKeys in order app
        "order_items__product",
        "order_items__variant",
        "order_items__campaign",
        "shipments__courier",
        "order_payment__payment_method",
        "activity_logs__user",
        "order_request__request_items__product",
        "order_request__request_items__variant",
        # Reverse ForeignKeys from other apps
        "track_records",
        "coupon_usage__coupon",
        "quotations__created_by",
        "quotations__updated_by",
        "samples",
        "reminders__assigned_to",
        "reminders__created_by",
        "otp_actions",
    )


class OrderSerializer(serializers.ModelSerializer):
    # select_related (forward ForeignKey)
    customer = ExternalCustomerSerializer(read_only=True)
    coupon = ExternalCouponSerializer(read_only=True)
    created_by = ExternalStaffSerializer(read_only=True)
    updated_by = ExternalStaffSerializer(read_only=True)

    # select_related (reverse OneToOneField)
    review = ExternalReviewSerializer(source="order", read_only=True)
    order_request = ExternalOrderRequestSerializer(read_only=True)

    # prefetch_related (reverse ForeignKey)
    order_items = ExternalOrderItemSerializer(many=True, read_only=True)
    shipments = ExternalShipmentSerializer(many=True, read_only=True)
    order_payment = ExternalPaymentSerializer(many=True, read_only=True)
    activity_logs = ExternalOrderActivityLogSerializer(many=True, read_only=True)
    track_records = ExternalOrderTrackRecordSerializer(many=True, read_only=True)
    coupon_usage = ExternalCouponUsageSerializer(many=True, read_only=True)
    quotations = ExternalQuotationSerializer(many=True, read_only=True)
    samples = ExternalSampleRecordSerializer(many=True, read_only=True)
    reminders = ExternalReminderSerializer(many=True, read_only=True)
    otp_actions = ExternalOTPActionSerializer(many=True, read_only=True)

    # Model @property fields
    get_items_total = serializers.ReadOnlyField()
    get_total_quantity = serializers.ReadOnlyField()
    get_discount_total = serializers.ReadOnlyField()
    get_current_total = serializers.ReadOnlyField()
    get_discount_percentage = serializers.ReadOnlyField()
    get_total_discount = serializers.ReadOnlyField()
    get_due_amount = serializers.ReadOnlyField()
    display_customer_name = serializers.ReadOnlyField()
    display_whatsapp = serializers.ReadOnlyField()
    display_company = serializers.ReadOnlyField()
    display_second_phone = serializers.ReadOnlyField()
    display_email = serializers.ReadOnlyField()
    has_customization = serializers.ReadOnlyField()

    class Meta:
        model = Order
        fields = [
            "id",
            "order_id",
            "submit_token",
            "channel",
            # Customer & contact snapshot
            "customer",
            "customer_name",
            "whatsapp",
            "customer_company",
            "customer_second_phone",
            "customer_email",
            "display_customer_name",
            "display_whatsapp",
            "display_company",
            "display_second_phone",
            "display_email",
            # Totals & discounts
            "shipping_total",
            "tax_total",
            "total_cost",
            "advance_amount",
            "extra_discount",
            "coupon",
            "coupon_discount",
            "promotions_applied",
            "get_items_total",
            "get_total_quantity",
            "get_discount_total",
            "get_current_total",
            "get_discount_percentage",
            "get_total_discount",
            "get_due_amount",
            # Payment & status
            "payment_type",
            "payment_status",
            "status",
            "placed_while_blocked",
            "is_urgent",
            "has_customization",
            # Shipping & fulfillment
            "shipping_address",
            "district",
            "delivery_type",
            "delivery_date",
            "delivered_at",
            "delivery_breakdown",
            "work_assign",
            "special_instructions",
            "design_file",
            # Attribution & metadata
            "source",
            "has_campaign",
            "utm_source",
            "utm_medium",
            "utm_campaign",
            "click_id",
            "referrer",
            "landing_url",
            "note",
            "staff_note",
            "metadata",
            # Audit & timestamps
            "order_created_date",
            "created_by",
            "updated_by",
            "created_at",
            "updated_at",
            # Reverse OneToOne relations
            "review",
            "order_request",
            # Reverse ForeignKey relations
            "order_items",
            "shipments",
            "order_payment",
            "activity_logs",
            "track_records",
            "coupon_usage",
            "quotations",
            "samples",
            "reminders",
            "otp_actions",
        ]
        read_only_fields = fields

