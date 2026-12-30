from datetime import timedelta
from django.utils import timezone
from django.shortcuts import get_object_or_404
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny
from rest_framework import status
from django.db import transaction
from django.db.models import F
from decimal import Decimal
from product.serializers import ProductSerializer
from .models import HomeSlider, NewsFeed, LandingPageProduct, SiteDeliveryChargeConfig
from site_app.delivery_charge import get_delivery_rule
from product.models import Product, Category, ProductVariant, AddToCart, resolve_is_customized, clean_customization_note, customization_extra
from pencilwoodbd.choices import (
    CATEGORY_PRODUCT_STATUS,
    STATUS,
    PRODUCT_GIFT_TYPE,
    PAYMENT_TYPE,
    PAYMENT_STATUS,
    ORDER_SOURCE,
)
from order.models import Order, OrderItem, OrderAttempt, OrderActivityLog
from authentication.models import Customer
from site_app.models import OTPVerification
from site_app.order_otp import order_otp_gate, order_otp_consume
from order.utils import OrderConfirmatinoEmailSend, safe_order_bill
from authentication.utils import normalize_bd_phone, get_client_identity, check_is_blocked, record_order_track, get_or_verify_otp_override, get_blocked_order_policy
from authentication.courier_check import courier_gate
from authentication.courier_restricted import record_restricted_attempt
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from marketing.models import Coupon, CouponUsage
from pencilwoodbd.extra_module import safe_error_message
from site_app.bd_districts import normalize_district
from campaigns.checkout import resolve_lines, coupon_split
from campaigns.context import auto_campaign_map
from campaigns.pricing import resolve_line_price
from campaigns.checkout import COUPON_CAMPAIGN_MESSAGE, campaign_snapshot, order_item_campaign_fields
from campaigns.popup import get_eligible_popup, popup_target_url
from product.channels import RETAIL, WHOLESALE, channel_q, offered_as_gift, request_channel, unavailable_message

# =========================
# HOME PAGE
# =========================
class HomePageAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        sliders = HomeSlider.objects.filter(is_active=True).exclude(product__is_retail=False)
        news = NewsFeed.objects.filter(is_active=True)

        products = Product.objects.filter(status=CATEGORY_PRODUCT_STATUS.ACTIVE, is_gift_only=False, is_retail=True)[:10]

        categories = Category.objects.filter(
            status=CATEGORY_PRODUCT_STATUS.ACTIVE, parent__isnull=True
        )

        return Response(
            {
                "status": True,
                "data": {
                    "sliders": [
                        {"image": s.image.url if s.image else None} for s in sliders
                    ],
                    "news": [{"text": n.news} for n in news],
                    "products": [
                        {"id": p.id, "name": p.name, "price": p.price} for p in products
                    ],
                    "categories": [{"id": c.id, "name": c.name} for c in categories],
                },
            }
        )


# =========================
# LANDING PAGE (READ ONLY)
# =========================
class LandingPageProductViews(APIView):
    permission_classes = [AllowAny]

    def get(self, request, code, *args, **kwargs):
        try:
            landing_page = LandingPageProduct.objects.get(code=code)
            if landing_page:
                main = [landing_page.main_product] if landing_page.main_product else []
                many = list(landing_page.product.all())
                product = [p for p in main + many if p.is_retail]
                rows = [dict(r) for r in ProductSerializer(product, many=True, context={"request": request}).data]
                found = auto_campaign_map([p.id for p in product], "LANDING")
                by_id = {p.id: p for p in product}
                for row in rows:
                    cp = found.get(row.get("id"))
                    product_obj = by_id[row["id"]]
                    variant_objs = {v.id: v for v in product_obj.variants.all()}
                    for v_row in row.get("variants") or []:
                        v_obj = variant_objs.get(v_row.get("id"))
                        if v_obj is None:
                            continue
                        v_row["customization_price"] = float(customization_extra(product_obj, True, v_obj))
                        if cp is not None:
                            v_row["campaign_pricing"] = resolve_line_price(cp.campaign, cp, product_obj, v_obj).as_public()
                    if cp is None:
                        continue
                    line = resolve_line_price(cp.campaign, cp, by_id[row["id"]]).as_public()
                    row["discount_price"] = line["campaign_price"]
                    if line["strike_price"]:
                        row["price"] = line["strike_price"]
                    row["campaign_pricing"] = {"campaign_slug": cp.campaign.slug, **line}
                return Response(
                    {
                        "status": True,
                        "data": {
                            "code": landing_page.code,
                            "title": landing_page.title,
                            "description": landing_page.description,
                            "product": rows,
                            "delivery": {
                                "global": SiteDeliveryChargeConfig.get_solo().area_and_charge or {},
                                "count_mode": get_delivery_rule()[0],
                                "order_wise_amount_source": get_delivery_rule()[1],
                            },
                        },
                    },
                    status=status.HTTP_200_OK,
                )
            else:
                return Response(
                    {"status": False, "message": "Landing page product not setup."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )
        except LandingPageProduct.DoesNotExist:
            return Response(
                {
                    "status": False,
                    "message": "Product ID doesn't match, Please use valid product id.",
                }
            )
        except Exception as e:
            return Response(
                {"status": False, "message": safe_error_message(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# =========================
# LANDING ORDER (SAFE FINAL VERSION)
# =========================


@method_decorator(csrf_exempt, name='dispatch')
class LandingPageOrderAPI(APIView):
    permission_classes = [AllowAny]
    
    def get_customer_data(self, data):
        name = data.get("name")
        phone = normalize_bd_phone(data.get("phone"))
        whatsapp = data.get("whatsapp_number", "")
        if not name or not phone:
            raise ValueError("Name and phone are required")
        customer, created = Customer.objects.get_or_create(
            phone=phone,
            defaults={"name": name, "whatsapp": whatsapp}
        )
        return customer

    INVALID_DISTRICT_VALUES = ["", "জেলা নির্বাচন করুন", "district select", "select district", "n/a", "none"]

    def get_address(self, data):
        address = data.get("address")
        district = data.get("district")
        if not address:
            raise ValueError("Address is required")
        if not district or district.strip().lower() in self.INVALID_DISTRICT_VALUES:
            raise ValueError("Please select a valid district")
        # Address and district are stored in separate columns (Order.shipping_address,
        # Order.district) — don't concatenate them into one string here.
        return str(address).strip()
    
    def get_product_object(self, id):
        try:
            variant = ProductVariant.objects.select_related("product").get(id=id)
            return variant
        except ProductVariant.DoesNotExist:
            raise ValueError("Variant not found")
    
    # ================= Corrected check_order_amount =================
    def check_order_amount(self, variant, product, data):
        unit_price = Decimal(str(data.get("unit_price")))
        subtotal = Decimal(str(data.get("subtotal")))
        district = data.get("district")
        delivery = Decimal(str(data.get("delivery")))
        total = Decimal(str(data.get("total")))

        # unit_price_expected = 0
        if variant:
            unit_price_expected = variant.discount_price or variant.price
        else:
            unit_price_expected = product.discount_price or product.price

        if unit_price != unit_price_expected:
            raise ValueError("Unit price doesn't match with product price")

        district_lower = district.lower().strip()
        if district_lower == "dhaka" and delivery != Decimal("60"):
            raise ValueError("Delivery charge for Dhaka should be 60")
        elif district_lower == "chattogram" and delivery != Decimal("120"):
            raise ValueError("Delivery charge for outside Chattogram should be 120")
        elif district_lower not in ["dhaka", "chattogram"] and delivery != Decimal("150"):
            raise ValueError("Delivery charge for outside Dhaka and Chattogram should be 150")

        quantity = int(data.get("quantity", 1))
        subtotal_expected = unit_price_expected * quantity
        if subtotal != subtotal_expected:
            raise ValueError("Subtotal doesn't match with product price")
        total_expected = subtotal_expected + delivery
        if total != total_expected:
            raise ValueError("Total doesn't match with subtotal + delivery")
        # total_cost = subtotal_expected

        return total_expected, quantity, subtotal_expected, float(delivery)
    
    def post(self, request, *args, **kwargs):
        try:
            data = request.data
            phone = normalize_bd_phone(data.get("phone", ""))
            ip, user_agent, device_hash = get_client_identity(request)
            blocked = check_is_blocked(ip, device_hash, phone=phone)

            otp_override_verified = False
            if blocked:
                blocked_mode, blocked_msg = get_blocked_order_policy(data.get("landing_page_code"))
                if blocked_mode == "deny":
                    return Response(
                        {"status": False, "blocked": True, "otp_required": False, "message": blocked_msg},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                elif blocked_mode == "allow":
                    otp_override_verified = True
                else:
                    otp_code = data.get("otp_code")
                    if otp_code:
                        otp_override_verified = get_or_verify_otp_override(phone, otp_code)

                    if not otp_override_verified:
                        return Response(
                            {"status": False, "otp_required": True, "phone": phone, "message": "Please Verify Your OTP First."},
                            status=status.HTTP_403_FORBIDDEN,
                        )

            gate = courier_gate(phone, "landing", otp_code=data.get("otp_code"))
            if gate.response:
                if gate.restricted:
                    record_restricted_attempt(request, phone, gate, "landing")
                return Response({"status": False, **gate.response}, status=gate.status_code)
            otp_override_verified = otp_override_verified or gate.otp_verified
            _otp_resp = order_otp_gate(request, phone, "auto", "status", landing_code=data.get("landing_page_code"))
            if _otp_resp is not None:
                return _otp_resp

            with transaction.atomic():
                print("data: ", data)
                # Payment validation ----
                payment_type = data.get("payment_type", "COD")
                payment_status = data.get("payment_status", "Unpaid")

                if payment_type not in [pt.value for pt in PAYMENT_TYPE]:
                    raise ValueError("Invalid payment type")
                if payment_status not in [ps.value for ps in PAYMENT_STATUS]:
                    raise ValueError("Invalid payment status")

                # Product Section---
                items = data.get("items")

                variant_id = data.get("variant_id")
                product_id = data.get("product_id")

                if variant_id:
                    variant = self.get_product_object(variant_id)
                    product = variant.product
                elif product_id:
                    product = get_object_or_404(Product, id=product_id)
                    variant = product.variants.filter(is_active=True).first() if product.has_variants else None
                    if product.has_variants and not variant:
                        raise ValueError("No active variant available for this product")

                if not product.is_retail:
                    raise ValueError(unavailable_message(product, RETAIL))

                # Customer Section---
                customer = self.get_customer_data(data)
                address = self.get_address(data)
                district = normalize_district(data.get("district"))

                total_cost, quantity, subtotal, delivery = self.check_order_amount(variant, product, data)

                coupon_code = data.get("coupon_code")
                landing_page_code = data.get("landing_page_code")
                discount_amount = Decimal("0")
                applied_coupon = None

                if coupon_code:
                    applied_coupon = Coupon.objects.select_for_update().filter(
                        code__iexact=str(coupon_code).strip()
                    ).first()
                    if not applied_coupon:
                        return Response(
                            {"status": False, "message": "Invalid coupon code."},
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                    landing_page = None
                    if landing_page_code:
                        landing_page = LandingPageProduct.objects.filter(code=landing_page_code).first()

                    discount_amount, coupon_error, _tier = applied_coupon.evaluate(
                        phone=customer.phone,
                        subtotal=subtotal,
                        landing_page=landing_page,
                        product_ids=[product.id],
                    )
                    if coupon_error:
                        return Response(
                            {"status": False, "message": coupon_error},
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                final_total = total_cost - discount_amount

                recent_duplicate = Order.objects.filter(
                    customer=customer,
                    total_cost=final_total,
                    created_at__gte=timezone.now() - timedelta(seconds=30),
                ).first()

                if recent_duplicate:
                    order_otp_consume(request)
                    return Response(
                        {"status": True, "message": "Order received successfully"},
                        status=status.HTTP_201_CREATED
                    )
                
                order = Order.objects.create(
                    customer=customer,
                    customer_name=str(data.get("name") or "").strip()[:100],
                    whatsapp=str(data.get("whatsapp_number") or data.get("whatsapp") or "").strip()[:20],
                    customer_company=customer.company or "",
                    customer_second_phone=customer.second_phone or "",
                    customer_email=customer.email or "",
                    shipping_address=address,
                    district=district,
                    note=data.get("note", ""),
                    shipping_total=delivery,
                    total_cost=final_total,
                    coupon=applied_coupon,
                    coupon_discount=discount_amount,
                    payment_type=payment_type,
                    payment_status=payment_status,
                    status=STATUS.NEW,
                    source=ORDER_SOURCE.LANDING_PAGE,
                    utm_source=data.get("utm_source"),
                    utm_medium=data.get("utm_medium"),
                    utm_campaign=data.get("utm_campaign"),
                    click_id=data.get("click_id"),
                    referrer=data.get("referrer"),
                    landing_url=data.get("landing_url"),
                    placed_while_blocked=otp_override_verified,
                )

                if applied_coupon:
                    CouponUsage.objects.create(
                        coupon=applied_coupon,
                        phone=customer.phone,
                        order=order,
                        discount_applied=discount_amount,
                    )

                # Create OrderItem
                unit_price = variant.discount_price or variant.price if variant else product.discount_price or product.price
                OrderItem.objects.create(
                    order=order,
                    variant=variant,
                    product=product,
                    quantity=quantity,
                    product_name=product.name,
                    sku=variant.sku if variant else product.sku,
                    price=unit_price,
                    discount_price=unit_price,
                    discount_total_price=unit_price * quantity,
                )

                # Inventory Deduction -----
                if variant:
                    variant.inventory_quantity -= quantity
                    variant.save()
                    product.inventory_quantity = sum(v.inventory_quantity for v in product.variants.filter(is_active=True))
                else:
                    if product.inventory_quantity < quantity:
                        raise ValueError(f"Not enough inventory for product {product.sku}")
                    product.inventory_quantity -= quantity
                product.save()

                record_order_track(order, request)
                order_otp_consume(request)

                return Response(
                    {"status": True, "message": "Order received successfully", "order_id": order.order_id, "bill": safe_order_bill(order, request)},
                    status=status.HTTP_201_CREATED
                )
        except Exception as e:
            return Response({"status": False, "message": safe_error_message(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        
class OrderCreateAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, *args, **kwargs):
        return Response(
            {"success": False, "message": "Get method not allowed!"},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    def amount_check(self, data: dict) -> dict:
        if Decimal(str(self.productTotal)) == Decimal(str(data.get("productTotal"))):
            return data
        raise Exception("Total product amount not same.")

    def create_order_item(self, order: object, products, amount):
        order_items = []
        line_meta = getattr(self, "line_meta", {})
        for index, product in enumerate(products):
            raw_id = product.get("id")
            try:
                product_id = int(raw_id)
            except (TypeError, ValueError):
                raise Exception(f"Invalid product id in order item: {raw_id!r}")

            prod = Product.objects.get(pk=product_id)
            if index in line_meta:
                order_items.append(self.create_variant_order_item(order, prod, line_meta[index]))
                continue
            quantity = int(product.get("quantity", 1))
            unit_price = Decimal(str(product.get("price", 0)))
            is_gift = product.get("product_type") == "FREE"

            campaign_line = None if is_gift else self.campaign_lines.get(prod.id)
            snapshot = {
                "product_type": product.get("product_type"),
                "reference_product": product.get("reference_product"),
                "is_gift": is_gift,
            }
            if campaign_line:
                snapshot.update(campaign_snapshot(campaign_line))
            order_item = OrderItem.objects.create(
                order=order,
                product=prod,
                quantity=quantity,
                price=Decimal("0") if is_gift else prod.price,
                discount_price=unit_price,
                snapshot=snapshot,
                **(order_item_campaign_fields(campaign_line) if campaign_line else {}),
            )
            order_items.append(order_item)

            if prod.has_variants:
                variant = prod.variants.filter(is_active=True).first()
                if variant:
                    if variant.inventory_quantity < quantity:
                        raise Exception(f"Not enough inventory for {prod.name}")
                    variant.inventory_quantity -= quantity
                    variant.save()
                    prod.inventory_quantity = sum(
                        v.inventory_quantity for v in prod.variants.filter(is_active=True)
                    )
                    prod.save(update_fields=["inventory_quantity"])
            else:
                if prod.inventory_quantity < quantity:
                    raise Exception(f"Not enough inventory for {prod.name}")
                prod.inventory_quantity -= quantity
                prod.save(update_fields=["inventory_quantity"])

        return order_items

    def create_variant_order_item(self, order, prod, meta):
        result = meta["result"]
        variant = meta["variant"]
        quantity = result.quantity
        if variant is not None:
            locked = ProductVariant.objects.select_for_update().get(id=variant.id)
            if locked.available_stock < quantity:
                raise Exception(f"Not enough inventory for {prod.name}")
            locked.inventory_quantity -= quantity
            locked.save()
            prod.inventory_quantity = sum(v.inventory_quantity for v in prod.variants.filter(is_active=True))
            prod.save(update_fields=["inventory_quantity"])
        elif prod.inventory_type == "in_stock":
            if prod.inventory_quantity < quantity:
                raise Exception(f"Not enough inventory for {prod.name}")
            prod.inventory_quantity -= quantity
            prod.save(update_fields=["inventory_quantity"])

        source = variant if variant is not None else prod
        snapshot = {
            "is_gift": False,
            "customized": meta["is_customized"],
            "customization_price": float(result.extra),
            "customization_data": meta["customization_data"],
        }
        if result.applies:
            snapshot.update(campaign_snapshot(result))
        return OrderItem.objects.create(
            order=order,
            product=prod,
            variant=variant,
            product_name=prod.name,
            quantity=quantity,
            price=source.price + result.extra,
            discount_price=result.final_unit_price,
            customization_note=meta["customization_note"] or None,
            snapshot=snapshot,
            **(order_item_campaign_fields(result) if result.applies else {}),
        )

    def verify_variant_line(self, index, product, prod, landing_campaigns):
        variant = None
        if product.has_variants:
            variant = ProductVariant.objects.filter(
                id=prod.get("variant_id") or 0, product=product, is_active=True
            ).first()
            if variant is None:
                raise Exception("Please choose an available variant.")
        quantity = int(prod.get("quantity", 1))
        if quantity < 1:
            raise Exception("Invalid quantity.")

        is_customized = resolve_is_customized(product, prod.get("is_customized"))
        note = clean_customization_note(product, prod.get("customization_note"), is_customized)
        if is_customized and not note.strip():
            raise Exception("Please write the customization details.")
        raw_data = prod.get("customization_data") if is_customized else None
        customization_data = {}
        if isinstance(raw_data, dict):
            for key, value in list(raw_data.items())[:25]:
                key, value = str(key).strip()[:80], str(value if value is not None else "").strip()[:400]
                if key and value:
                    customization_data[key] = value

        line = {"product": product, "variant": variant, "quantity": quantity,
                "is_customized": is_customized, "line_id": index}
        found = landing_campaigns.get(product.id)
        if found is not None:
            line["campaign_slug"] = found.campaign.slug
            line["surface"] = "LANDING"
        result = resolve_lines([line])[0]
        if result.is_campaign_line and not result.valid:
            raise Exception("Campaign offer is no longer available. Please reload the page.")
        if Decimal(str(prod.get("price"))) != result.final_unit_price:
            raise Exception("Product price and given price are not same.")
        stock = variant.available_stock if variant is not None else product.available_stock
        if stock < quantity:
            raise Exception("Product not available in our Inventory.")

        if result.applies:
            self.campaign_lines[product.id] = result
        self.line_meta[index] = {
            "variant": variant, "result": result, "is_customized": is_customized,
            "customization_note": note, "customization_data": customization_data,
        }
        self.productTotal += result.line_total

    def check_free_product(self, reference_product: int, product: object):
        reference = Product.objects.get(pk=reference_product)
        if not reference:
            return False
        for gift_product_object in reference.gift_product.filter(
            gift_type=PRODUCT_GIFT_TYPE.FREE
        ):
            if product == gift_product_object.gift_product:
                return True
        return False

    def get_product_and_verify(self, product_data: dict) -> object:
        products = []
        self.productTotal = 0
        self.campaign_lines = {}
        self.line_meta = {}
        landing_campaigns = auto_campaign_map(
            [p.get("id") for p in product_data if str(p.get("id") or "").isdigit() and p.get("product_type") != "FREE"],
            "LANDING",
        )
        for index, prod in enumerate(product_data):
            raw_id = prod.get("id", None)
            if raw_id is None or str(raw_id).strip().lower() in ("undefined", "null", ""):
                raise Exception(f"Invalid product id received: {raw_id!r} for item '{prod.get('name', 'unknown')}'")

            try:
                product_id = int(raw_id)
            except (TypeError, ValueError):
                raise Exception(f"Product id must be numeric, got: {raw_id!r}")

            product = get_object_or_404(Product, pk=product_id)
            if not product:
                raise Exception("No Product Found.")
            if not (offered_as_gift(product) if prod.get("product_type") == "FREE" else product.is_retail):
                raise Exception(unavailable_message(product, RETAIL))

            product_type = prod.get("product_type")
            reference_product = prod.get("reference_product", None)

            if product_type != "FREE" and (prod.get("variant_id") or "is_customized" in prod):
                self.verify_variant_line(index, product, prod, landing_campaigns)
                products.append(product)
            elif product_type == "FREE" and reference_product:
                if self.check_free_product(reference_product, product) is False:
                    raise Exception("Free Product not available.")
                products.append(product)
                # NOTE: FREE items don't add to productTotal — price is 0
            elif product.id in landing_campaigns:
                result = resolve_lines([{
                    "product": product, "variant": None, "quantity": int(prod.get("quantity", 1)),
                    "campaign_slug": landing_campaigns[product.id].campaign.slug, "surface": "LANDING",
                }])[0]
                if not result.applies:
                    raise Exception("Campaign offer is no longer available. Please reload the page.")
                if Decimal(str(prod.get("price"))) != result.final_unit_price:
                    raise Exception("Campaign price has changed. Please reload the page.")
                if product.inventory_quantity < prod.get("quantity"):
                    raise Exception("Product not available in our Inventory.")
                self.campaign_lines[product.id] = result
                self.productTotal += result.final_unit_price * Decimal(str(prod.get("quantity", 1)))
                products.append(product)
            elif product.discount_price != float(prod.get("price")):
                raise Exception("Product price and given price are not same.")
            elif product.inventory_quantity < prod.get("quantity"):
                raise Exception("Product not available in our Inventory.")
            else:
                self.productTotal += Decimal(str(product.discount_price)) * Decimal(str(prod.get("quantity", 1)))
                products.append(product)
        return products

    def get_make_address(self, data):
        address = data.get("address")
        return str(address).strip() if address else address

    def get_customer(self, data):
        phone = normalize_bd_phone(data.get("phone"))
        if not phone:
            raise Exception("A valid Bangladeshi mobile number is required.")
        whatsapp = str(data.get("whatsapp") or "").strip()[:20] or None
        customer, created = Customer.objects.get_or_create(
            phone=phone, defaults={"name": data.get("name"), "whatsapp": whatsapp}
        )
        if whatsapp and not customer.whatsapp:
            customer.whatsapp = whatsapp
            customer.save(update_fields=["whatsapp", "updated_at"])
        return customer

    def post(self, request, *args, **kwargs):
        try:
            data = request.data
            self.handle_missing_field(data)

            customer_data_preview = data.get("customer", {})
            phone_preview = normalize_bd_phone(customer_data_preview.get("phone", ""))

            ip, user_agent, device_hash = get_client_identity(request)
            blocked = check_is_blocked(ip, device_hash, phone=phone_preview)

            otp_override_verified = False
            if blocked:
                blocked_mode, blocked_msg = get_blocked_order_policy(data.get("landing_page_code"))
                if blocked_mode == "deny":
                    return Response(
                        {"success": False, "blocked": True, "otp_required": False, "message": blocked_msg},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                elif blocked_mode == "allow":
                    otp_override_verified = True
                else:
                    otp_code = data.get("otp_code")
                    if otp_code:
                        otp_override_verified = get_or_verify_otp_override(phone_preview, otp_code)

                    if not otp_override_verified:
                        return Response(
                            {"success": False, "otp_required": True, "phone": phone_preview, "message": "Please Verify Your OTP First."},
                            status=status.HTTP_403_FORBIDDEN,
                        )

            gate = courier_gate(phone_preview, "landing", otp_code=data.get("otp_code"))
            if gate.response:
                if gate.restricted:
                    record_restricted_attempt(request, phone_preview, gate, "landing")
                return Response({"success": False, **gate.response}, status=gate.status_code)
            otp_override_verified = otp_override_verified or gate.otp_verified
            _otp_resp = order_otp_gate(request, phone_preview, "auto", "success", landing_code=data.get("landing_page_code"))
            if _otp_resp is not None:
                return _otp_resp

            with transaction.atomic():

                otp_verified = None
                otp_required = bool(data.get("otp_required", False))

                if otp_required:
                    customer_data = data.get("customer", {})
                    phone = customer_data.get("phone", "").strip()
                    if not phone.startswith("88"):
                        phone = "88" + phone

                    otp_verified = OTPVerification.objects.filter(
                        phone=phone, is_verified=True
                    ).last()

                    if not otp_verified:
                        raise Exception("OTP not verified")
                    if otp_verified.is_expired():
                        raise Exception("OTP expired")

                customer = self.get_customer(data.get("customer", {}))
                address = self.get_make_address(data.get("customer", {}))
                products = self.get_product_and_verify(data.get("products", {}))
                amount = self.amount_check(data.get("amount", {}))

                coupon_code = data.get("coupon_code")
                landing_page_code = data.get("landing_page_code")
                discount_amount = Decimal("0")
                applied_coupon = None

                if coupon_code and any(not r.coupon_allowed for r in self.campaign_lines.values()):
                    return Response(
                        {"success": False, "message": COUPON_CAMPAIGN_MESSAGE},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if coupon_code:
                    applied_coupon = Coupon.objects.select_for_update().filter(
                        code__iexact=str(coupon_code).strip()
                    ).first()
                    if not applied_coupon:
                        return Response(
                            {"success": False, "message": "Invalid coupon code."},
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                    landing_page = None
                    if landing_page_code:
                        landing_page = LandingPageProduct.objects.filter(code=landing_page_code).first()

                    main_product_ids = []
                    for p in data.get("products", []):
                        if p.get("product_type") == "FREE":
                            continue
                        try:
                            main_product_ids.append(int(p.get("id")))
                        except (TypeError, ValueError):
                            continue

                    discount_amount, coupon_error, _tier = applied_coupon.evaluate(
                        phone=customer.phone,
                        subtotal=self.productTotal,
                        landing_page=landing_page,
                        product_ids=main_product_ids,
                    )
                    if coupon_error:
                        return Response(
                            {"success": False, "message": coupon_error},
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                metadata_payload = {
                    "source": "landing_page",
                    "district": data.get("customer", {}).get("district"),
                    "raw_products": data.get("products", []),
                    "raw_amount": data.get("amount", {}),
                    "note": data.get("note", ""),
                }

                recent_duplicate = Order.objects.filter(
                    customer=customer,
                    total_cost=amount.get("totalAmount"),
                    created_at__gte=timezone.now() - timedelta(seconds=30),
                ).first()

                if recent_duplicate:
                    order_otp_consume(request)
                    return Response(
                        {"success": True, "message": "Order Created", "order_id": recent_duplicate.order_id},
                        status=status.HTTP_201_CREATED,
                    )
                
                delivery_charge = Decimal(str(amount.get("deliveryCharge", 0)))
                final_total = self.productTotal + delivery_charge - discount_amount

                order = Order.objects.create(
                    customer=customer,
                    customer_name=str((data.get("customer") or {}).get("name") or "").strip()[:100],
                    whatsapp=str((data.get("customer") or {}).get("whatsapp") or "").strip()[:20],
                    customer_company=customer.company or "",
                    customer_second_phone=customer.second_phone or "",
                    customer_email=customer.email or "",
                    shipping_address=address,
                    district=normalize_district(data.get("customer", {}).get("district")),
                    note=data.get("note", ""),
                    shipping_total=delivery_charge,
                    total_cost=final_total,
                    coupon=applied_coupon,
                    coupon_discount=discount_amount,
                    metadata=metadata_payload,
                    has_campaign=bool(self.campaign_lines),
                    source=ORDER_SOURCE.LANDING_PAGE,
                    utm_source=data.get("utm_source"),
                    utm_medium=data.get("utm_medium"),
                    utm_campaign=data.get("utm_campaign"),
                    click_id=data.get("click_id"),
                    referrer=data.get("referrer"),
                    landing_url=data.get("landing_url"),
                    placed_while_blocked=otp_override_verified,
                )

                if applied_coupon:
                    CouponUsage.objects.create(
                        coupon=applied_coupon,
                        phone=customer.phone,
                        order=order,
                        discount_applied=discount_amount,
                    )

                order_item = self.create_order_item(
                    order, data.get("products", {}), amount
                )

                if otp_required and otp_verified:
                    otp_verified.delete()

                order_product_ids = set()
                for p in data.get("products", []):
                    try:
                        order_product_ids.add(int(p.get("id")))
                    except (TypeError, ValueError):
                        continue

                for attempt in OrderAttempt.objects.filter(phone=customer.phone).exclude(status="converted"):
                    if attempt.is_subset_of(order_product_ids):
                        attempt.delete()

                OrderActivityLog.log(
                    action="Order placed by customer (self-checkout)",
                    order=order,
                    user=None,
                )

                record_order_track(order, request)
                order_otp_consume(request)

                return Response(
                    {"success": True, "message": "Order Created", "order_id": order.order_id, "bill": safe_order_bill(order, request)},
                    status=status.HTTP_201_CREATED,
                )
        except Exception as e:
            print("error: ", e)
            return Response(
                {"success": False, "message": safe_error_message(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        
    def verify_input_amount(self, data):
        if data:
            input_delivery_charge = data["deliveryCharge"]
            data["deliveryCharge"] = (
                "FREE" if input_delivery_charge == 0 else input_delivery_charge
            )
            required_fields = ["productTotal", "deliveryCharge", "totalAmount"]
            missing_fields = [field for field in required_fields if not data.get(field)]
            data["deliveryCharge"] = input_delivery_charge
            return missing_fields
        else:
            raise Exception("Customer amount must be set.")

    INVALID_DISTRICT_VALUES = ["", "জেলা নির্বাচন করুন", "district select", "select district", "n/a", "none"]

    def verify_input_customer(self, data):
        if data:
            required_fields = ["name", "phone", "address", "district"]
            missing_fields = [field for field in required_fields if not data.get(field)]
            district = (data.get("district") or "").strip().lower()
            if "district" not in missing_fields and district in self.INVALID_DISTRICT_VALUES:
                missing_fields.append("district")
            return missing_fields
        else:
            raise Exception("Customer data must be set.")

    def handle_missing_field(self, data):
        customer_missing_fields = self.verify_input_customer(data.get("customer", {}))
        if customer_missing_fields:
            raise Exception(
                f"The following fields must be filled: {', '.join(customer_missing_fields)}"
            )

        amount_missing_fields = self.verify_input_amount(data.get("amount", {}))
        if amount_missing_fields:
            raise Exception(
                f"The following fields must be set: {', '.join(amount_missing_fields)}"
            )


# =========================
# ORDER ATTEMPT (pre-purchase phone capture, no GTM hit)
# =========================
class OrderAttemptAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        try:
            data = request.data
            customer_data = data.get("customer", {}) or {}

            phone = normalize_bd_phone(customer_data.get("phone", ""))
            if not phone:
                return Response(
                    {"success": False, "message": "A valid Bangladeshi mobile number is required."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            raw_products = data.get("products", []) or []
            products_snapshot = []
            for p in raw_products:
                try:
                    pid = int(p.get("id"))
                except (TypeError, ValueError):
                    continue
                line = {"id": pid, "quantity": int(p.get("quantity", 1))}
                try:
                    variant_id = int(p.get("variant_id")) if p.get("variant_id") else None
                except (TypeError, ValueError):
                    variant_id = None
                if variant_id:
                    line["variant_id"] = variant_id
                products_snapshot.append(line)

            if not products_snapshot:
                return Response(
                    {"success": False, "message": "No products to save in attempt."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            incoming_ids = {p["id"] for p in products_snapshot}
            landing_page_code = (data.get("landing_page_code") or "")[:100] or None
            page_url = (data.get("page_url") or request.META.get("HTTP_REFERER") or request.META.get("HTTP_ORIGIN") or "")[:500]

            with transaction.atomic():
                existing_attempts = OrderAttempt.objects.filter(phone=phone).exclude(status="converted").order_by("-updated_at")

                attempt = None
                for a in existing_attempts:
                    if a.is_subset_of(incoming_ids):
                        attempt = a
                        break

                if attempt:
                    attempt.name = customer_data.get("name") or attempt.name
                    attempt.address = customer_data.get("address") or attempt.address
                    attempt.district = customer_data.get("district") or attempt.district
                    attempt.products = products_snapshot
                    attempt.utm_source = data.get("utm_source") or attempt.utm_source
                    attempt.utm_medium = data.get("utm_medium") or attempt.utm_medium
                    attempt.utm_campaign = data.get("utm_campaign") or attempt.utm_campaign
                    attempt.landing_page_code = landing_page_code or attempt.landing_page_code
                    attempt.page_url = page_url or attempt.page_url
                    attempt.save()
                else:
                    attempt = OrderAttempt.objects.create(
                        phone=phone,
                        name=customer_data.get("name"),
                        address=customer_data.get("address"),
                        district=customer_data.get("district"),
                        products=products_snapshot,
                        source=data.get("source", "checkout"),
                        landing_page_code=landing_page_code,
                        page_url=page_url,
                        utm_source=data.get("utm_source"),
                        utm_medium=data.get("utm_medium"),
                        utm_campaign=data.get("utm_campaign"),
                    )

            return Response({"success": True, "attempt_id": attempt.id}, status=status.HTTP_200_OK)

        except Exception as e:
            print("order attempt error: ", e)
            return Response({"success": False, "message": safe_error_message(e)}, status=status.HTTP_400_BAD_REQUEST)


class ApplyCouponAPIView(APIView):
    permission_classes = [AllowAny]

    def _cart_snapshot(self, request, landing_page_code):
        items = request.data.get("items")
        if items:
            subtotal = Decimal("0")
            product_ids = []
            prepared = []
            channel = request_channel(request)
            for row in items:
                product = Product.objects.filter(id=row.get("product_id")).first()
                if not product or not product.sells_in(channel):
                    continue
                variant = None
                if row.get("variant_id"):
                    variant = ProductVariant.objects.filter(id=row["variant_id"], product=product).first()
                try:
                    quantity = max(int(row.get("quantity", 1)), 1)
                except (TypeError, ValueError):
                    quantity = 1
                prepared.append({"product": product, "variant": variant, "quantity": quantity,
                                 "is_customized": resolve_is_customized(product, row.get("is_customized")) if "is_customized" in row else False,
                                 "campaign_slug": (str(row.get("campaign") or "").strip() or None),
                                 "surface": row.get("surface")})
            eligible, excluded = coupon_split(resolve_lines(prepared, channel=channel))
            self._campaign_excluded = bool(excluded)
            for r in eligible:
                subtotal += Decimal(str(r.final_unit_price)) * r.quantity
                if r.product.id not in product_ids:
                    product_ids.append(r.product.id)
            return subtotal, product_ids

        product_ids = request.data.get("product_ids") or []
        if product_ids:
            subtotal = Decimal("0")
            for product in Product.objects.in_channel(request_channel(request)).filter(id__in=product_ids):
                subtotal += Decimal(str(product.discount_price or product.price))
            return subtotal, [p for p in product_ids]

        if not landing_page_code and request.user.is_authenticated:
            customer = getattr(request.user, "customer_profile", None)
            if customer:
                channel = request_channel(request)
                cart_items = list(AddToCart.objects.select_related("product", "variant", "campaign").filter(
                    channel_q(channel, "product__"), customer=customer, channel=channel))
                subtotal = Decimal("0")
                product_ids = []
                resolved = resolve_lines([
                    {"product": ci.product, "variant": ci.variant, "quantity": ci.quantity,
                     "campaign_slug": ci.campaign.slug if ci.campaign_id else None,
                     "line_id": ci.id, "is_customized": ci.is_customized}
                    for ci in cart_items
                ], channel=channel)
                eligible, excluded = coupon_split(resolved)
                self._campaign_excluded = bool(excluded)
                by_id = {ci.id: ci for ci in cart_items}
                for r in eligible:
                    subtotal += r.line_total if r.applies or channel == WHOLESALE else by_id[r.line_id].total_price
                    if r.product.id not in product_ids:
                        product_ids.append(r.product.id)
                return subtotal, product_ids

        return Decimal("0"), []

    def post(self, request):
        try:
            code = (request.data.get("code") or "").strip()
            phone = normalize_bd_phone(request.data.get("phone") or "")
            landing_page_code = request.data.get("landing_page_code")

            if not code:
                return Response({"status": False, "message": "Coupon code is required."}, status=400)
            if not phone:
                return Response({"status": False, "message": "Enter a valid phone number first."}, status=400)

            self._campaign_excluded = False
            subtotal, product_ids = self._cart_snapshot(request, landing_page_code)
            if subtotal <= 0 and self._campaign_excluded:
                return Response({"status": False, "code": "coupon_not_applicable_to_campaign",
                                 "message": COUPON_CAMPAIGN_MESSAGE}, status=400)
            if subtotal <= 0:
                return Response({"status": False, "message": "Cart is empty."}, status=400)

            coupon = Coupon.objects.filter(code__iexact=code).first()
            if not coupon:
                return Response({"status": False, "message": "Invalid coupon code."}, status=404)

            landing_page = None
            if landing_page_code:
                landing_page = LandingPageProduct.objects.filter(code=landing_page_code).first()

            discount, error, tier = coupon.evaluate(
                phone=phone,
                subtotal=subtotal,
                landing_page=landing_page,
                product_ids=product_ids,
            )
            if error:
                return Response({"status": False, "message": error}, status=400)

            return Response({
                "status": True,
                "message": "Coupon applied successfully.",
                "data": {
                    "code": coupon.code,
                    "subtotal": float(subtotal),
                    "discount_amount": float(discount),
                    "new_total": float(subtotal - discount),
                }
            })
        except Exception as e:
            return Response({"status": False, "message": safe_error_message(e)}, status=500)


class PopupAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        now = timezone.now()
        popup = None if request_channel(request) == WHOLESALE else get_eligible_popup(now)
        if popup is None:
            return Response({"status": True, "server_now": now.isoformat(), "data": None})

        def absolute(f):
            return request.build_absolute_uri(f.url) if f else None

        return Response({
            "status": True,
            "server_now": now.isoformat(),
            "data": {
                "id": popup.id,
                "title": popup.title,
                "image_desktop": absolute(popup.image_desktop),
                "image_mobile": absolute(popup.image_mobile) or absolute(popup.image_desktop),
                "button_text": popup.button_text,
                "link_type": popup.link_type,
                "target_url": popup_target_url(popup, now),
                "frequency": popup.frequency,
                "pages": popup.pages,
                "priority": popup.priority,
                "updated_at": popup.updated_at.isoformat(),
            },
        })