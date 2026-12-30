from decimal import Decimal
from django.db import models
from authentication.models import Customer
from django.utils.text import slugify
from pencilwoodbd.extra_module import previous_image_delete_os, image_delete_os
from pencilwoodbd.choices import CATEGORY_PRODUCT_STATUS, PRODUCT_TYPE, PRODUCT_MEDIA_TYPE, PRODUCT_MEDIA_ROLE, PRODUCT_GIFT_TYPE, ATTRIBUTE_TYPE, INVENTORY_TYPE, CUSTOMIZATION_FIELD_TYPES, CUSTOMIZATION_MODE, SALES_CHANNEL
from product.channels import WHOLESALE, channel_q
import random, string, re

UNLIMITED_STOCK = 999999

def generate_unique_slug(model_object, field_value, old_slug=None):
    slug = slugify(field_value)
    if slug != old_slug:
        unique_slug = slug
        num = 1
        while model_object.objects.filter(slug=unique_slug).exists():
            if unique_slug == old_slug:
                return old_slug
            unique_slug = f'{slug}-{num}'
            num+=1
        return unique_slug
    else:
        return old_slug

def generate_product_sku():
    return ''.join(random.choices(string.digits, k=6))


CUSTOMIZATION_NOTE_MAX_LENGTH = 1000
CUSTOMIZATION_MAX_FIELDS = 15


def clean_customization_fields(raw):
    import json
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raw = []
    if not isinstance(raw, list):
        return []

    cleaned = []
    for item in raw[:CUSTOMIZATION_MAX_FIELDS]:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()[:80]
        if not label:
            continue
        ftype = item.get("type") if item.get("type") in CUSTOMIZATION_FIELD_TYPES.values else "text"
        options = []
        if ftype == "select":
            raw_opts = item.get("options") or []
            if isinstance(raw_opts, str):
                raw_opts = raw_opts.split(",")
            options = [str(o).strip()[:80] for o in raw_opts if str(o).strip()][:30]
            if not options:
                ftype = "text"
        cleaned.append({
            "label": label,
            "type": ftype,
            "required": bool(item.get("required")),
            "placeholder": str(item.get("placeholder") or "").strip()[:200],
            "options": options,
        })
    return cleaned


def clean_customization_note(product, raw_note, is_customized=True):
    if not product or not is_customized or not getattr(product, "has_customization", False):
        return ""
    return str(raw_note or "").strip()[:CUSTOMIZATION_NOTE_MAX_LENGTH]


# ---- Customization mode: off / optional / mandatory ---------------------
def resolve_is_customized(product, requested):
    mode = getattr(product, "customization_mode", CUSTOMIZATION_MODE.OFF)
    if mode == CUSTOMIZATION_MODE.MANDATORY:
        return True
    if mode == CUSTOMIZATION_MODE.OPTIONAL:
        if isinstance(requested, str):
            return requested.strip().lower() in ("1", "true", "yes", "on")
        return bool(requested)
    return False


def customization_extra(product, is_customized, variant=None):
    if not product or not is_customized:
        return Decimal("0")
    if variant is not None and getattr(variant, "customization_price", None) is not None:
        return Decimal(str(variant.customization_price))
    return Decimal(str(getattr(product, "customization_price", 0) or 0))


class Category(models.Model):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True, blank=True, null=True)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children')
    icon = models.CharField(max_length=10, blank=True, null=True)
    banner_image = models.ImageField(upload_to="category/banner/", blank=True, null=True)
    description = models.TextField(blank=True, null=True)
    seo_title = models.CharField(max_length=255, blank=True, null=True)
    seo_description = models.TextField(blank=True, null=True)
    status = models.CharField(max_length=50, choices=CATEGORY_PRODUCT_STATUS.choices, default=CATEGORY_PRODUCT_STATUS.ACTIVE)
    sort_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        old_slug = Category.objects.get(pk=self.pk) if self.pk else None
        self.slug = generate_unique_slug(Category, self.name, old_slug.slug if old_slug else None)
        return super().save(*args, **kwargs)
    
    @property
    def get_category_path(self):
        path = []
        category = self
        while category:
            path.append(category)
            category = category.parent
        path_string = None
        for p in path:
            if path_string is None:
                path_string = f"{p.name}"
            else:
                path_string += f" -> {p.name}"
        # return list(reversed(path))
        return path_string

    def __str__(self):
        return self.name

class Brand(models.Model):
    id = models.BigAutoField(primary_key=True)
    name = models.CharField(max_length=255)
    slug = slug = models.SlugField(max_length=255, unique=True, blank=True, null=True)
    logo = models.ImageField(upload_to="brand/logo/", blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        old_slug = Brand.objects.get(pk=self.pk) if self.pk else None
        self.slug = generate_unique_slug(Brand, self.name, old_slug.slug if old_slug else None)
        
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.name

class ProductSource(models.Model):
    name = models.CharField(max_length=255)
    phone = models.CharField(max_length=30, blank=True, null=True)
    address = models.TextField(blank=True, null=True)
    note = models.TextField(blank=True, null=True)
    status = models.CharField(max_length=50, choices=CATEGORY_PRODUCT_STATUS.choices, default=CATEGORY_PRODUCT_STATUS.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

class Attribute(models.Model):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True, blank=True, null=True)
    type = models.CharField(max_length=50, choices=ATTRIBUTE_TYPE.choices, default=ATTRIBUTE_TYPE.TEXT)
    is_variant = models.BooleanField(default=False)
    is_filterable = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        old_slug = Attribute.objects.get(pk=self.pk) if self.pk else None
        self.slug = generate_unique_slug(Attribute, self.name, old_slug.slug if old_slug else None)

        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

class AttributeValue(models.Model):
    attribute = models.ForeignKey(Attribute, on_delete=models.CASCADE, related_name='values')
    value = models.CharField(max_length=255)
    hex_code = models.CharField(max_length=20, blank=True, null=True)
    sort_order = models.IntegerField(default=0)

    class Meta:
        unique_together = (('attribute', 'value'),)

    def __str__(self):
        return f"{self.attribute.name}: {self.value}"


class Tag(models.Model):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        old_slug = Tag.objects.get(pk=self.pk) if self.pk else None
        self.slug = generate_unique_slug(Tag, self.name, old_slug.slug if old_slug else None)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def clean_hex_color(value):
    v = str(value or "").strip()
    if v and not v.startswith("#"):
        v = "#" + v
    return v.upper() if HEX_COLOR_RE.match(v) else ""


class ProductColorThemeSetting(models.Model):
    enabled = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @classmethod
    def is_enabled(cls):
        return cls.get_solo().enabled

    def __str__(self):
        return "Product color theme: " + ("ON" if self.enabled else "OFF")


class ProductQuerySet(models.QuerySet):
    def in_channel(self, channel):
        return self.filter(channel_q(channel))


class Product(models.Model):
    name = models.CharField(max_length=512)
    slug = models.SlugField(max_length=512, unique=True, blank=True, null=True)
    sku = models.CharField(max_length=128, blank=True, null=False)
    product_type = models.CharField(max_length=50, choices=PRODUCT_TYPE.choices, default=PRODUCT_TYPE.SIMPLE)

    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL)
    source = models.ForeignKey(ProductSource, null=True, blank=True, on_delete=models.SET_NULL, related_name="products")
    short_description = models.TextField(blank=True, null=True)
    details = models.TextField(blank=True, null=True)
    description_json = models.JSONField(default=list, blank=True)

    theme_primary = models.CharField(max_length=7, blank=True, default="")
    theme_secondary = models.CharField(max_length=7, blank=True, default="")
    theme_background = models.CharField(max_length=7, blank=True, default="")
    theme_highlight = models.CharField(max_length=7, blank=True, default="")

    has_variants = models.BooleanField(default=False)
    cost_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    discount_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    inventory_quantity = models.IntegerField(default=0)
    inventory_type = models.CharField(max_length=20, choices=INVENTORY_TYPE.choices, default=INVENTORY_TYPE.IN_STOCK)

    weight = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True)
    dimensions = models.JSONField(default=dict, blank=True, null=True)

    seo = models.JSONField(default=dict, blank=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name="products")
    is_bestseller = models.BooleanField(default=False)
    is_gift_only = models.BooleanField(default=False)
    is_retail = models.BooleanField(default=True)
    is_wholesale = models.BooleanField(default=False)
    wholesale_min_quantity = models.PositiveIntegerField(null=True, blank=True)
    wholesale_slabs = models.JSONField(default=list, blank=True)
    wholesale_extra_charge = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    wholesale_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, editable=False)
    retail_price_backup = models.JSONField(default=dict, blank=True, editable=False)
    status = models.CharField(max_length=50, choices=CATEGORY_PRODUCT_STATUS.choices, default=CATEGORY_PRODUCT_STATUS.DRAFT)
    metadata = models.JSONField(default=dict, blank=True)
    # ------------- Customization (Standard / Customized) -----------------
    has_customization = models.BooleanField(default=False)
    customization_mode = models.CharField(max_length=20, choices=CUSTOMIZATION_MODE.choices, default=CUSTOMIZATION_MODE.OFF)
    customization_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    customization_placeholder = models.TextField(blank=True, null=True)
    customization_fields = models.JSONField(default=list, blank=True)
    # ------------- Per product pixel -----------------
    enable_pixel_tracking = models.BooleanField(default=True, help_text="If unchecked, Facebook Pixel / GTM / GA4 events for THIS product will NOT fire on the e-commerce site, even if global tracking is ON.")
    facebook_pixel_id = models.CharField(max_length=100, blank=True, null=True)
    gtm_container_id = models.CharField(max_length=100, blank=True, null=True)
    ga4_measurement_id = models.CharField(max_length=100, blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    sold_count = models.PositiveIntegerField(default=0)  
    manual_sold_count = models.PositiveIntegerField(null=True, blank=True)  
    use_global_sold_count = models.BooleanField(default=True)  

    objects = ProductQuerySet.as_manager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(is_retail=True) | models.Q(is_wholesale=True),
                name="product_has_sales_channel",
            ),
        ]

    def sells_in(self, channel):
        if channel == WHOLESALE:
            return self.is_wholesale and self.wholesale_price is not None
        return self.is_retail

    @property
    def channel_label(self):
        if self.is_retail and self.is_wholesale:
            return "Both"
        return "Wholesale" if self.is_wholesale else "Retail"

    @property
    def wholesale_lowest_price(self):
        return Decimal(self.wholesale_slabs[-1]["price"]) if self.wholesale_slabs else None

    def wholesale_unit_price(self, quantity):
        if not self.wholesale_slabs or not self.wholesale_min_quantity or quantity < 1:
            return None
        if quantity < self.wholesale_min_quantity:
            if not self.wholesale_extra_charge:
                return None
            return Decimal(self.wholesale_slabs[0]["price"]) + self.wholesale_extra_charge
        matched = [s for s in self.wholesale_slabs if s["from"] <= quantity]
        return Decimal(matched[-1]["price"])

    def apply_channel_pricing(self):
        backup = self.retail_price_backup or {}
        if self.is_retail:
            if not backup:
                return
            self.price = Decimal(backup["price"])
            self.discount_price = Decimal(backup["discount_price"])
            for variant in self.variants.all():
                saved = backup.get("variants", {}).get(str(variant.id))
                if saved:
                    ProductVariant.objects.filter(pk=variant.pk).update(
                        price=Decimal(saved[0]), discount_price=Decimal(saved[1]))
            self.retail_price_backup = {}
        else:
            if self.wholesale_price is None:
                return
            variants = list(self.variants.all())
            if not backup and (self.price > 0 or any(v.price > 0 for v in variants)):
                self.retail_price_backup = {
                    "price": str(self.price),
                    "discount_price": str(self.discount_price),
                    "variants": {str(v.id): [str(v.price), str(v.discount_price)] for v in variants},
                }
            self.price = self.wholesale_price
            self.discount_price = Decimal("0")
            ProductVariant.objects.filter(product=self).update(price=self.wholesale_price, discount_price=0)
        self.save(update_fields=["price", "discount_price", "retail_price_backup", "updated_at"])

    @property
    def display_sold_count(self):
        if not self.use_global_sold_count and self.manual_sold_count is not None:
            return self.manual_sold_count

        settings_row = ReviewSettings.get_solo()
        if settings_row.default_sold_count and settings_row.default_sold_count > 0:
            return settings_row.default_sold_count

        return self.sold_count
    
    @property
    def active_variants(self):  # New property
        return self.variants.filter(is_active=True) 
    
    @property
    def category_path(self):
        if not self.category:
            return []
        return self.category.get_category_path
    
    @property
    def primary_image(self):
        primary_image = self.images.filter(role=PRODUCT_MEDIA_ROLE.PRIMARY, variant__isnull=True).first()
        if primary_image:
            return primary_image.image.url
        first_image = self.images.filter(variant__isnull=True).first() or self.images.first()
        if first_image and first_image.image:
            return first_image.image.url
        return None

    @property
    def product_level_images(self):
        return self.images.filter(variant__isnull=True)

    def variant_gallery(self, variant, variants=None):

        if variant is None:
            return []
        own = [i for i in variant.images.all() if i.image]
        if own:
            return own
        if variants is None:
            variants = [v for v in self.variants.all() if v.is_active]
        attrs = variant.attributes or {}
        imaged = []
        for other in variants:
            if other.id == variant.id:
                continue
            imgs = [i for i in other.images.all() if i.image]
            if imgs:
                imaged.append((other.attributes or {}, imgs))
        if len(imaged) < 2:
            return []
        keys = {k for a, _ in imaged for k in a}
        driving = [k for k in keys if len({str(a.get(k)) for a, _ in imaged}) > 1]
        if not driving:
            return []
        for other_attrs, imgs in imaged:
            if all(other_attrs.get(k) == attrs.get(k) for k in driving):
                return imgs
        return []

    def variant_image_url(self, variant):
        gallery = self.variant_gallery(variant) if variant else []
        if gallery:
            return gallery[0].image.url
        return self.primary_image
    
    @property
    def display_variant(self):
        variants = sorted((v for v in self.variants.all() if v.is_active), key=lambda v: (not v.is_default, v.id))
        if not variants:
            return None
        return next((v for v in variants if v.inventory_quantity > 0), variants[0])

    @property
    def effective_price(self):
        if self.has_variants:
            variant = self.display_variant
            if variant:
                return variant.discount_price or variant.price
            return 0
        return self.discount_price or self.price
    
    @property
    def is_in_stock(self):
        if self.inventory_type == INVENTORY_TYPE.UNLIMITED:
            return True
        if self.inventory_type == INVENTORY_TYPE.OUT_OF_STOCK:
            return False
        return self.inventory_quantity > 0

    @property
    def available_stock(self):
        if self.inventory_type == INVENTORY_TYPE.UNLIMITED:
            return UNLIMITED_STOCK
        if self.inventory_type == INVENTORY_TYPE.OUT_OF_STOCK:
            return 0
        return self.inventory_quantity


    def save(self, *args, **kwargs):
        is_new = self.pk is None

        if self.inventory_type == INVENTORY_TYPE.UNLIMITED:
            self.inventory_quantity = UNLIMITED_STOCK

        old_slug = Product.objects.get(pk=self.pk) if self.pk else None
        self.slug = generate_unique_slug(Product, self.name, old_slug.slug if old_slug else None)
        if not self.sku:
            self.sku = generate_product_sku()

        self.has_customization = self.customization_mode != CUSTOMIZATION_MODE.OFF
        self.wholesale_price = (
            Decimal(self.wholesale_slabs[0]["price"])
            if self.wholesale_slabs and self.wholesale_min_quantity else None
        )

        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

class ProductVariant(models.Model):  # New model
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='variants')  
    sku = models.CharField(max_length=128,blank=True, null=False)  
    barcode = models.CharField(max_length=128, blank=True, null=True)  
    price = models.DecimalField(max_digits=12, decimal_places=2, default=0)  
    discount_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)  
    compare_at_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)  
    cost_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)  
    customization_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    title = models.CharField(max_length=150, blank=True, default="")
    short_description = models.TextField(blank=True, default="")
    description = models.TextField(blank=True, default="")
    customization_fields = models.JSONField(default=list, blank=True)
    theme_mode = models.CharField(max_length=10, blank=True, default="inherit")
    theme_primary = models.CharField(max_length=7, blank=True, default="")
    theme_secondary = models.CharField(max_length=7, blank=True, default="")
    theme_background = models.CharField(max_length=7, blank=True, default="")
    theme_highlight = models.CharField(max_length=7, blank=True, default="")
    inventory_quantity = models.IntegerField(default=0)  
    inventory_type = models.CharField(max_length=20, default=INVENTORY_TYPE.IN_STOCK, choices=INVENTORY_TYPE.choices)
    weight = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True)  
    dimensions = models.JSONField(default=dict, blank=True)  
    attributes = models.JSONField(default=dict, blank=True)  # {"size":"M","color":"Red"}
    is_active = models.BooleanField(default=True)  
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)  
    updated_at = models.DateTimeField(auto_now=True) 

    class Meta:
        unique_together = (('product', 'sku'),)  

    def get_product_sku(self):
        base_sku = self.product.sku or generate_product_sku()
        sku = base_sku

        if self.attributes:
            for key in sorted(self.attributes.keys()):
                value = self.attributes[key]
                sku = f"{sku}-{value}"

        self.sku = sku

    @property
    def is_in_stock(self):
        if self.inventory_type == INVENTORY_TYPE.UNLIMITED:
            return True
        if self.inventory_type == INVENTORY_TYPE.OUT_OF_STOCK:
            return False
        return self.inventory_quantity > 0

    @property
    def available_stock(self):
        if self.inventory_type == INVENTORY_TYPE.UNLIMITED:
            return UNLIMITED_STOCK
        if self.inventory_type == INVENTORY_TYPE.OUT_OF_STOCK:
            return 0
        return self.inventory_quantity

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        if self.inventory_type == INVENTORY_TYPE.UNLIMITED:
            self.inventory_quantity = UNLIMITED_STOCK
        if not self.sku:
            self.get_product_sku()

        super().save(*args, **kwargs)

        if is_new and not self.product.has_variants:
            self.product.has_variants = True
            self.product.save(update_fields=["has_variants"])

        if self.is_default:
            ProductVariant.objects.filter(product=self.product).exclude(pk=self.pk).update(is_default=False)
        elif not ProductVariant.objects.filter(product=self.product, is_default=True).exists():
            ProductVariant.objects.filter(pk=self.pk).update(is_default=True)
            self.is_default = True  

    def __str__(self):  # new
        return f"{self.product.name} - {self.sku or self.pk}"

class ProductImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='images')
    variant = models.ForeignKey(ProductVariant, null=True, blank=True, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(upload_to="product/images/", blank=True, null=True)
    role = models.CharField(max_length=20, choices=PRODUCT_MEDIA_ROLE, default=PRODUCT_MEDIA_ROLE.GALLERY)
    metadata = models.JSONField(default=dict, blank=True) 
    position = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def delete(self, *args, **kwargs):
        image_delete_os(self.image)
        return super().delete(*args, **kwargs)

    def save(self, *args, **kwargs):
        old_instance = ProductImage.objects.get(pk=self.pk) if self.pk else None
        if old_instance:
            previous_image_delete_os(old_instance.image, self.image)
        
        return super().save(*args, **kwargs)

    class Meta:
        ordering = ['position']

    def __str__(self):
        return f"Image {self.pk} for {self.product.name}"

class ProductVideo(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='videos')
    variant = models.ForeignKey(ProductVariant, null=True, blank=True, on_delete=models.CASCADE, related_name='videos')  
    video = models.FileField(upload_to="product/videos/", blank=True, null=True)
    metadata = models.JSONField(default=dict, blank=True) 
    position = models.IntegerField(default=0)    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def delete(self, *args, **kwargs):
        image_delete_os(self.video)
        return super().delete(*args, **kwargs)

    def save(self, *args, **kwargs):
        old_instance = ProductVideo.objects.get(pk=self.pk) if self.pk else None
        if old_instance:
            previous_image_delete_os(old_instance.video, self.video)
        
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"Video {self.pk} for {self.product.name}"

class ProductGifting(models.Model):
    gift_type = models.CharField(max_length=30, choices=PRODUCT_GIFT_TYPE.choices, default=PRODUCT_GIFT_TYPE.FREE)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="gift_product")
    gift_product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="free_product")
    value = models.PositiveIntegerField(default=1)

    def __str__(self):
        return f"{self.value} {self.gift_product} {self.gift_type} for per {self.product}"

class ProductDeliveryCharge(models.Model):
    product = models.OneToOneField(Product, on_delete=models.CASCADE, related_name="delivery_charge")
    area_and_charge = models.JSONField(blank=True, null=True)
    delivery_charge_cost = models.DecimalField(max_digits=10, decimal_places=2, default=0, blank=True, null=True)

    def __str__(self):
        return f"Custom Delivery Charge Set For {self.product}"

# class ProductTag(models.Model):
#     product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='product_tags')
#     tag = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name='product_tags')

#     def __str__(self):
#         return f"Tag {self.tag.name} for {self.product.title}"

class AddToCart(models.Model):
    customer = models.ForeignKey(Customer, on_delete=models.SET_NULL, related_name='customer_cart', null=True, blank=True)
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, related_name='product_cart', null=True, blank=True)
    variant = models.ForeignKey(ProductVariant, null=True, blank=True, on_delete=models.SET_NULL, related_name='cart_items')      
    quantity = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    discount_price = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    total_price = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    customization_note = models.TextField(blank=True, default="")
    is_customized = models.BooleanField(default=False)
    customization_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    campaign = models.ForeignKey('campaigns.Campaign', null=True, blank=True, on_delete=models.CASCADE, related_name='cart_lines')
    channel = models.CharField(max_length=20, choices=SALES_CHANNEL.choices, default=SALES_CHANNEL.RETAIL)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    def save(self, *args, **kwargs):

        if not self.product:
            raise ValueError("Product is required")

        self.is_customized = resolve_is_customized(self.product, self.is_customized)
        self.customization_note = clean_customization_note(self.product, self.customization_note, self.is_customized)
        extra = customization_extra(self.product, self.is_customized, self.variant)
        self.customization_price = extra

        if self.product.has_variants:

            if not self.variant:
                raise ValueError("Variant must be selected")

            if self.variant.product_id != self.product.id:
                raise ValueError("Variant does not belong to this product")

            self.price = self.variant.price + extra
            self.discount_price = (self.variant.discount_price + extra) if self.variant.discount_price else self.variant.discount_price
            self.total_price = self.quantity * (
                (self.variant.discount_price or self.variant.price) + extra
            )

        else:

            self.variant = None
            self.price = self.product.price + extra
            self.discount_price = (self.product.discount_price + extra) if self.product.discount_price else self.product.discount_price
            self.total_price = self.quantity * (
                (self.product.discount_price or self.product.price) + extra
            )

        if self.channel == WHOLESALE:
            others = AddToCart.objects.filter(
                customer=self.customer, product=self.product, channel=WHOLESALE
            ).exclude(pk=self.pk)
            total_quantity = self.quantity + sum(others.values_list("quantity", flat=True))
            unit = self.product.wholesale_unit_price(total_quantity)
            if unit is None:
                unit = self.product.wholesale_price or 0
            self.campaign = None
            self.price = unit + extra
            self.discount_price = 0
            self.total_price = self.quantity * self.price

        if self.campaign_id:
            from campaigns.checkout import campaign_unit_price_for_cart_line
            campaign_price = campaign_unit_price_for_cart_line(self.campaign, self.product, self.variant)
            if campaign_price is not None:
                self.discount_price = campaign_price + extra
                self.total_price = self.quantity * (campaign_price + extra)

        super().save(*args, **kwargs)
        
    def __str__(self):
        return f'{self.customer} | Cart | {self.product}'
    
    # def save(self, *args, **kwargs):
    #     super().save(*args, **kwargs)
    #     category_products = AddToCart.objects.filter(
    #         customer=self.customer, product__category=self.product.category
    #     ).count()
    #     if category_products % 2 == 0:
    #         FreeAddToCart.objects.create(customer=self.customer, product=self.product)

# product/models.py
class Wishlist(models.Model):
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name="wishlist")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="wishlisted")
    variant = models.ForeignKey(ProductVariant, on_delete=models.CASCADE, null=True, blank=True, related_name="wishlisted")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("customer", "product", "variant")

    def __str__(self):
        return f"{self.customer} - {self.product} - {self.variant or 'no variant'}"


class ProductLandingPage(models.Model):
    title = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)

    code = models.CharField(max_length=30, unique=True, db_index=True)
    subdomain = models.CharField(max_length=100, unique=True, help_text="cradle.pencilwoodbd.com")
    description = models.TextField(blank=True, null=True)
    image = models.ImageField(upload_to="landing/", blank=True, null=True)
    main_product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="landing_main_product")
    products = models.ManyToManyField(Product, blank=True, related_name="landing_products")
    need_otp_verified = models.BooleanField(default=False)

    # Status
    is_active = models.BooleanField(default=True)
    need_otp_verified = models.BooleanField(default=False)

    # SEO
    meta_title = models.CharField(max_length=255, blank=True, null=True)
    meta_description = models.TextField(blank=True, null=True)
    meta_keywords = models.TextField(blank=True, null=True)
    og_image = models.ImageField(upload_to="landing/seo/", blank=True, null=True)

    # Tracking Codes
    facebook_pixel_id = models.CharField(max_length=100, blank=True, null=True)
    tiktok_pixel_id = models.CharField(max_length=100, blank=True, null=True)
    google_analytics_id = models.CharField(max_length=100, blank=True, null=True)
    gtm_id = models.CharField(max_length=100, blank=True, null=True)

    # Advanced Scripts
    head_script = models.TextField( blank=True, null=True)
    body_start_script = models.TextField( blank=True, null=True)
    footer_script = models.TextField(blank=True,null=True)

    # Conversion API
    facebook_access_token = models.TextField(blank=True, null=True)
    facebook_test_code = models.CharField(max_length=100, blank=True, null=True)

    # Shipping
    shipping_charge = models.JSONField(blank=True, null=True)

    # Theme
    theme_config = models.JSONField(blank=True, null=True)

    # Order Form Config
    order_form_config = models.JSONField(blank=True, null=True)

    # Upsell Config
    upsell_products = models.ManyToManyField(Product, blank=True, related_name="landing_upsells")

    # Marketing Data
    marketing_settings = models.JSONField(blank=True, null=True)

    # Analytics
    total_views = models.PositiveBigIntegerField(default=0)
    total_orders = models.PositiveBigIntegerField(default=0)
    total_revenue = models.DecimalField( max_digits=15, decimal_places=2, default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title


class ProductFeature(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="features")
    icon = models.CharField(max_length=10, blank=True, default="✔")
    title = models.CharField(max_length=100)
    description = models.CharField(max_length=255)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.title} ({self.product.name})"


class ProductFAQ(models.Model):
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, null=True, blank=True, related_name="faqs"
    )  # null = global FAQ, shows on every product
    question = models.CharField(max_length=255)
    answer = models.TextField()
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        scope = self.product.name if self.product else "Global"
        return f"[{scope}] {self.question}"


class ReviewSettings(models.Model):
    default_rating = models.DecimalField(max_digits=2, decimal_places=1, default=4.8)
    default_review_count = models.PositiveIntegerField(default=0)
    default_sold_count = models.PositiveIntegerField(default=0)  # NEW - global sold count

    class Meta:
        verbose_name = "Global Review Settings"
        verbose_name_plural = "Global Review Settings"

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        pass

    def __str__(self):
        return "Global Review Settings"