from rest_framework import views, status, permissions, viewsets
from rest_framework.response import Response
from .serializers import ProductSerializer, CategorySerializer
from site_app.models import LandingPageProduct, OTPVerification, HomeSlider, FooterTagLink, SocialLink, NavMenuLink, NewsFeed, SiteContent, ShowcaseMedia, HomeSection, About_WhyChooseUs
from site_app.models import AboutUs, ContactInformation, RefundPolicy, TermsAndCondition, PrivacyPolicy
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from authentication.models import Customer
from order.models import Order, OrderItem, Review
from product.models import Product, Category, ProductVariant, ProductImage, AddToCart
from django.db import transaction
from django.shortcuts import get_object_or_404
from decimal import Decimal
from pencilwoodbd.choices import STATUS, PAYMENT_TYPE, PAYMENT_STATUS, CATEGORY_PRODUCT_STATUS, DELIVERY_TYPE, PRODUCT_GIFT_TYPE, REVIEW_STATUS
from rest_framework.pagination import PageNumberPagination
from django.db.models import Q, Avg, Count
from django.db.models import Prefetch
from django.db.models import Prefetch, Case, When
from authentication.utils import normalize_bd_phone

import json
import random
import re
import requests
from rest_framework.views import APIView
from django.conf import settings
from rest_framework.permissions import AllowAny
from rest_framework.permissions import IsAuthenticated
from .models import Wishlist, ProductFeature, ProductFAQ, ReviewSettings, clean_customization_note, resolve_is_customized, customization_extra

from django.http import JsonResponse
from pencilwoodbd.extra_module import safe_error_message
from pencilwoodbd.throttles import OTPSendRateThrottle, OTPVerifyRateThrottle
from tracking.otp_log import log_otp_sent, record_otp_input
from .channels import RETAIL, WHOLESALE, channel_q, minimum_message, normalize_channel, request_channel, unavailable_message


class CategoryAPIViews(views.APIView):
    permission_classes = [permissions.AllowAny]
    def get(self, request, *args, **kwargs):
        try:
            category_id = request.query_params.get('category')
            if category_id:
                try:
                    category = Category.objects.get(id=category_id)
                    sub_category = category.children.all()
                    return Response(
                        {
                            "status": True,
                            "data": CategorySerializer(sub_category, many=True).data
                        }, status=status.HTTP_200_OK
                    )
                except Category.DoesNotExist:
                    return Response(
                        {
                            "status": False,
                            "message": "Category not found"
                        }, status=status.HTTP_404_NOT_FOUND
                    )
            categories = Category.objects.filter(parent__isnull=True)
            return Response(
                {
                    "status": True,
                    "data": CategorySerializer(categories, many=True, context={"request": request}).data
                }, status=status.HTTP_200_OK
            )
        except Exception as e:
            return Response(
                {
                    "status": False,
                    "message": safe_error_message(e)
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


def home_slider_api(request):
    sliders = (
        HomeSlider.objects
        .filter(is_active=True)
        .exclude(product__is_retail=False)
        .select_related("product")
        .order_by("-id")[:5]
    )

    data = []
    for s in sliders:
        if s.product:
            resolved_url = f"/product-details.html?slug={s.product.slug}"
            price = s.product.effective_price
            name = s.title or s.product.name
        else:
            resolved_url = s.url or "#"
            price = None
            name = s.title

        data.append({
            "id": s.id,
            "title": name,
            "image": s.image.url if s.image else None,
            "url": resolved_url,
            "button_name": s.button_name or "Shop Now",
            "price": str(price) if price is not None else None,
            "is_product": s.product_id is not None,
        })

    return JsonResponse({"status": True, "data": data})

def showcase_media_api(request):
    """'See It in Real Life' section — mixed image/video/link cards."""
    items = (
        ShowcaseMedia.objects
        .filter(is_active=True)
        .exclude(product_video__product__is_retail=False)
        .select_related('product_video', 'product_video__product')
        .order_by('sort_order', '-id')
    )

    data = []
    for item in items:
        entry = {
            "id": item.id,
            "title": item.title,
            "subtitle": item.subtitle or "",
            "media_type": item.media_type,
        }

        if item.media_type == ShowcaseMedia.MediaType.IMAGE:
            entry["image"] = item.image.url if item.image else None
            entry["video"] = None
            entry["video_platform"] = None

        elif item.media_type == ShowcaseMedia.MediaType.UPLOADED_VIDEO:
            entry["image"] = item.poster_image.url if item.poster_image else None
            entry["video"] = item.video_file.url if item.video_file else None
            entry["video_platform"] = "file"

        elif item.media_type == ShowcaseMedia.MediaType.EXTERNAL_LINK:
            entry["image"] = item.poster_image.url if item.poster_image else None
            entry["video"] = item.video_url
            entry["video_platform"] = item.resolved_video_type

        elif item.media_type == ShowcaseMedia.MediaType.PRODUCT_VIDEO and item.product_video:
            entry["image"] = item.poster_image.url if item.poster_image else None
            entry["video"] = item.product_video.video.url if item.product_video.video else None
            entry["video_platform"] = "file"
        else:
            entry["image"] = None
            entry["video"] = None
            entry["video_platform"] = None

        data.append(entry)

    return JsonResponse({"status": True, "data": data})


def site_content_api(request):
    nav_links = NavMenuLink.objects.filter(is_active=True).order_by("sort_order", "id")
    footer_links = FooterTagLink.objects.filter(is_active=True).order_by("sort_order", "id")
    social_links = SocialLink.objects.filter(is_active=True).order_by("sort_order", "id")
    news_items = NewsFeed.objects.filter(is_active=True).order_by("sort_order", "id")

    sections = {s.section_key: s.is_active for s in HomeSection.objects.all()}

    custom_sections = (
        HomeSection.objects
        .filter(section_type="custom", is_active=True)
        .select_related("category")
        .order_by("sort_order", "id")
    )

    why_choose_cards = About_WhyChooseUs.objects.filter(is_active=True).order_by("sort_order", "id")

    def _serialize_custom_section(c, request):
        base = {
            "id": c.id,
            "section_key": c.section_key,
            "content_type": c.content_type,
            "size": c.size,
            "min_height_px": c.min_height_px,
            "sort_order": c.sort_order,
            # Text Styling.
            "heading_style": c.style_for("heading"),
            "subheading_style": c.style_for("subheading"),
        }

        if c.content_type == "product":
            base.update({
                "design_style": c.design_style,
                "heading": c.heading or "",
                "subheading": c.subheading or "",
                "category": None,
                "items": [],
            })
            if not c.category:
                return base

            base["category"] = {
                "id": c.category.id,
                "name": c.category.name,
                "slug": c.category.slug,
            }

            if c.design_style == "category_tiles":
                # Show this category's own sub-categories as clickable tiles.
                sub_categories = c.category.children.filter(
                    status=CATEGORY_PRODUCT_STATUS.ACTIVE
                ).order_by("sort_order", "name")[:c.item_limit]
                base["items"] = [
                    {
                        "id": sc.id,
                        "name": sc.name,
                        "slug": sc.slug,
                        "icon": sc.icon,
                        "banner": request.build_absolute_uri(sc.banner_image.url) if sc.banner_image else None,
                    }
                    for sc in sub_categories
                ]

            elif c.design_style == "tabbed_products":
                # Each sub-category of the selected category becomes a tab, with its own products.
                sub_categories = c.category.children.filter(
                    status=CATEGORY_PRODUCT_STATUS.ACTIVE
                ).order_by("sort_order", "name")
                if sub_categories:
                    base["tabs"] = [
                        {
                            "id": sc.id,
                            "name": sc.name,
                            "slug": sc.slug,
                            "items": _products_for_category(sc, c.item_limit, request),
                        }
                        for sc in sub_categories
                    ]
                else:
                    # No sub-categories under this category -> single tab using the category itself.
                    base["tabs"] = [{
                        "id": c.category.id,
                        "name": c.category.name,
                        "slug": c.category.slug,
                        "items": _products_for_category(c.category, c.item_limit, request),
                    }]
                base["items"] = []

            elif c.design_style == "bestseller_strip":
                base["badge_text"] = c.badge_text or "Best Seller"
                base["items"] = _products_for_category(c.category, c.item_limit, request)

            elif c.design_style == "banner_product_combo":
                base["image"] = request.build_absolute_uri(c.image.url) if c.image else None
                base["body_html"] = c.body_html or ""
                base["button_text"] = c.button_text or ""
                base["button_url"] = c.button_url or ""
                base["items"] = _products_for_category(c.category, c.item_limit, request)

            else:
                base["items"] = _products_for_category(c.category, c.item_limit, request)
        else:
            base.update({
                "heading": c.heading or "",
                "subheading": c.subheading or "",
                "body_html": c.body_html or "",
                "image": c.image.url if c.image else None,
                "button_text": c.button_text or "",
                "button_url": c.button_url or "",
            })

        return base

    site = SiteContent.objects.first()
    contact_info = ContactInformation.objects.first()
    brand = None
    if site:
        brand = {
            "name": site.brand_name or site.title or "",
            "short_name": site.brand_short_name or "",
            "logo": request.build_absolute_uri(site.logo.url) if site.logo else None,
            "secondary_logo": request.build_absolute_uri(site.secondary_logo.url) if site.secondary_logo else None,
            "website": site.brand_website or "",
            "email": site.brand_email or (contact_info.email if contact_info else ""),
            "phone": site.brand_phone or (contact_info.phone if contact_info else ""),
        }

    return JsonResponse({
        "status": True,
        "data": {
            "brand": brand,
            "nav_menu": [
                {"id": n.id, "name": n.name, "url": n.url or "#", "open_new_tab": n.open_new_tab}
                for n in nav_links
            ],
            "footer_links": [
                {"id": f.id, "name": f.name, "url": f.url or "#"}
                for f in footer_links
            ],
            "social_links": [
                {"id": s.id, "name": s.name, "icon": s.icon, "url": s.url or "#"}
                for s in social_links
            ],
            "news_feed": [
                {"id": nf.id, "text": nf.news, "url": nf.url or None}
                for nf in news_items
            ],
            "sections": sections,
            "custom_sections": [_serialize_custom_section(c, request) for c in custom_sections],
            "why_choose_us": [
                {"id": w.id, "title": w.title, "description": w.description or "", "icon": w.icon or ""}
                for w in why_choose_cards
            ],
        },
    })

# otp/views.py
import os
class SendOTPAPIView(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [OTPSendRateThrottle]
    
    def get_phone_number(self, request):
        return normalize_bd_phone(request.data.get("phone", ""))
    
    def send_message(self, phone, otp):
        url = "https://console.smsq.global/api/v3/SendSMS"
        site = SiteContent.objects.first()
        brand_name = (site.brand_name if site and site.brand_name else "PencilWoodBD")
        payload = {
            "senderId": os.getenv("sender_id"),
            "is_Unicode": True,
            "is_Flash": False,
            "message": f"Number Verification OTP {otp} for {brand_name}. Do not share this OTP with anyone.",
            "mobileNumbers": phone,
            "apiKey": os.getenv("api_key"),
            "clientId": os.getenv("client_id")
        }
        response = requests.post(url, json=payload)
        response.raise_for_status()
        return response.json()
    
    def post(self, request):
        phone = self.get_phone_number(request)
        otp = str(random.randint(100000, 999999))
        try:
            with transaction.atomic():
                # ===== REAL SMS SEND (temporarily disabled for local testing) =====
                response = self.send_message(phone, otp)
                if (
                    response.get("ErrorCode") == 0 and
                    response.get("Data") and
                    response["Data"][0].get("MessageErrorCode") == 0 and
                    response["Data"][0].get("MessageErrorDescription") == "Success"
                ):
                    OTPVerification.objects.create(phone=phone, otp=otp)
                    log_otp_sent(request, phone, True, response)
                    return Response({"success": True, "message": "OTP Sent"})
                else:
                    log_otp_sent(request, phone, False, response, "OTP Sending Failed")
                    return Response({"success": False, "message": "OTP Sending Failed", "response": response})

                # ===== CONSOLE-ONLY MODE (local testing) =====
                # OTPVerification.objects.create(phone=phone, otp=otp)
                # print(f"\n{'='*40}\n[TEST MODE] OTP for {phone}: {otp}\n{'='*40}\n")
                # log_otp_sent(request, phone, True, {"console_mode": True})
                # return Response({"success": True, "message": "OTP Sent (check console)"})
        except Exception as e:
            log_otp_sent(request, phone, False, None, str(e))
            return Response({"success": False, "message": safe_error_message(e)})
        
class VerifyOTPAPIView(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [OTPVerifyRateThrottle]
    
    def get_phone_number(self, request):
        return normalize_bd_phone(request.data.get("phone", ""))
    
    def post(self, request):
        phone = self.get_phone_number(request)
        otp = request.data.get("otp")
        try:
            otp_obj = OTPVerification.objects.filter(phone=phone).last()
            if not otp_obj:
                return Response({"verified": False, "message": "No OTP found"})
            if otp_obj.is_expired():
                record_otp_input(phone, otp, False)
                return Response({"verified": False, "message": "OTP expired"})
            if otp_obj.is_locked:
                return Response(
                    {"verified": False, "message": "Too many attempts. Please request a new OTP."},
                    status=429,
                )
            if otp_obj.otp != otp:
                record_otp_input(phone, otp, False)
                otp_obj.register_failed_attempt()
                if otp_obj.is_locked:
                    return Response(
                        {"verified": False, "message": "Too many attempts. Please request a new OTP."},
                        status=429,
                    )
                return Response({"verified": False, "message": "Invalid OTP"})
            otp_obj.is_verified = True
            otp_obj.save(update_fields=["is_verified"])
            record_otp_input(phone, otp, True)
            return Response({"verified": True})
        except Exception as e:
            return Response({"verified": False, "message": safe_error_message(e)})



class ProductPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 500


def _category_and_descendant_ids(category):
    ids = [category.id]
    for child in category.children.all():
        ids.extend(_category_and_descendant_ids(child))
    return ids

def _products_for_category(category, limit, request):
    category_ids = _category_and_descendant_ids(category)
    products = (
        Product.objects.filter(
            category_id__in=category_ids,
            status=CATEGORY_PRODUCT_STATUS.ACTIVE,
            is_gift_only=False,
            is_retail=True,
        )
        .select_related("category")
        .order_by("-id")[:limit]
    )
    result = []
    for p in products:
        price, discount_price = p.price, p.discount_price
        if p.has_variants:
            v = p.display_variant
            if v:
                price, discount_price = v.price, v.discount_price
        result.append({
            "id": p.id,
            "slug": p.slug,
            "name": p.name,
            "price": price,
            "discount_price": discount_price,
            "image": p.primary_image,
            "has_variants": p.has_variants,
            "category": {"id": p.category.id, "name": p.category.name} if p.category else None,
        })
    return result

def _listing_price_fields(p):
    price, discount_price = p.price, p.discount_price
    if p.has_variants:
        v = p.display_variant
        if v:
            price, discount_price = v.price, v.discount_price
    return {"price": price, "discount_price": discount_price}

def _theme_on():
    from .models import ProductColorThemeSetting
    return ProductColorThemeSetting.is_enabled()

def _listing_cards(items, campaign_rows, channel=RETAIL):
    on = _theme_on()
    cards = [_listing_card(p, campaign_rows, on) for p in items]
    if channel == WHOLESALE:
        for card, p in zip(cards, items):
            card.update(price=p.wholesale_price, discount_price=0, wholesale=_wholesale_payload(p))
    return cards

def _wholesale_payload(p):
    return {
        "min_quantity": p.wholesale_min_quantity,
        "extra_charge": p.wholesale_extra_charge,
        "lowest_price": p.wholesale_lowest_price,
        "slabs": p.wholesale_slabs,
    }

def _listing_campaign_rows(products, channel):
    return {} if channel == WHOLESALE else _campaign_rows(products)

def _prune_categories(nodes, category_ids):
    kept = []
    for node in nodes:
        node["children"] = _prune_categories(node["children"], category_ids)
        if node["children"] or node["id"] in category_ids:
            kept.append(node)
    return kept

def _campaign_rows(products):
    from campaigns.context import listing_campaign_fields
    return listing_campaign_fields(products, "ECOM")

def product_theme_payload(p, enabled=None):
    from .models import ProductColorThemeSetting, clean_hex_color
    if enabled is None:
        enabled = ProductColorThemeSetting.is_enabled()
    if not enabled:
        return None
    theme = {
        "primary": clean_hex_color(getattr(p, "theme_primary", "")),
        "secondary": clean_hex_color(getattr(p, "theme_secondary", "")),
        "background": clean_hex_color(getattr(p, "theme_background", "")),
        "highlight": clean_hex_color(getattr(p, "theme_highlight", "")),
    }
    return theme if any(theme.values()) else None


def variant_theme_payload(v, enabled=None):
    from .models import ProductColorThemeSetting, clean_hex_color
    if enabled is None:
        enabled = ProductColorThemeSetting.is_enabled()
    if not enabled:
        return None
    mode = v.theme_mode if v.theme_mode in ("inherit", "normal", "custom") else "inherit"
    if mode != "custom":
        return {"mode": mode}
    theme = {
        "primary": clean_hex_color(v.theme_primary),
        "secondary": clean_hex_color(v.theme_secondary),
        "background": clean_hex_color(v.theme_background),
        "highlight": clean_hex_color(v.theme_highlight),
    }
    return {"mode": "custom", **theme} if any(theme.values()) else {"mode": "inherit"}


def _listing_card(p, campaign_rows, theme_enabled=None):
    return {
        "id": p.id,
        "slug": p.slug,
        "name": p.name,
        **_listing_price_fields(p),
        "image": p.primary_image,
        "has_variants": p.has_variants,
        "category": {
            "id": p.category.id if p.category else None,
            "name": p.category.name if p.category else ""
        },
        "last_update_at": p.updated_at.strftime("%Y-%m-%d %H:%M:%S"),
        **({"campaign_listing": campaign_rows[p.id]} if p.id in campaign_rows else {}),
        "theme": product_theme_payload(p, theme_enabled),
    }

def _serialize_category_node(category, request):
    return {
        "id": category.id,
        "name": category.name,
        "slug": category.slug,
        "icon": category.icon,
        "banner": request.build_absolute_uri(category.banner_image.url) if category.banner_image else None,
        "parent_id": category.parent_id,
        "children": [
            _serialize_category_node(child, request)
            for child in category.children.filter(status=CATEGORY_PRODUCT_STATUS.ACTIVE).order_by("sort_order", "name")
        ],
    }


class CategoryListAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        parent = request.query_params.get("parent")
        channel = request_channel(request)

        def payload(qs):
            nodes = [_serialize_category_node(c, request) for c in qs]
            if channel == WHOLESALE:
                nodes = _prune_categories(nodes, set(
                    Product.objects.filter(status=CATEGORY_PRODUCT_STATUS.ACTIVE, is_gift_only=False)
                    .in_channel(channel).values_list("category_id", flat=True)
                ))
            return nodes

        if parent:
            qs = Category.objects.filter(status=CATEGORY_PRODUCT_STATUS.ACTIVE, parent_id=parent).order_by("sort_order", "name")
            return Response({
                "status": True,
                "data": payload(qs),
            })

        qs = Category.objects.filter(status=CATEGORY_PRODUCT_STATUS.ACTIVE, parent__isnull=True).order_by("sort_order", "name")
        return Response({
            "status": True,
            "data": payload(qs),
        })

class ProductListAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        channel = request_channel(request)
        price_field = "wholesale_price" if channel == WHOLESALE else "price"
        qs = Product.objects.in_channel(channel).filter(
            status=CATEGORY_PRODUCT_STATUS.ACTIVE,
            is_gift_only=False,
        ).select_related("category").prefetch_related("images", "variants").order_by("-id")

        # FILTERS
        category = request.query_params.get("category")
        search = request.query_params.get("search")
        min_price = request.query_params.get("min_price")
        max_price = request.query_params.get("max_price")

        if category:
            try:
                cat_obj = Category.objects.get(id=category)
                qs = qs.filter(category_id__in=_category_and_descendant_ids(cat_obj))
            except Category.DoesNotExist:
                qs = qs.filter(category_id=category)

        if search:
            qs = qs.filter(
                Q(name__icontains=search) |
                Q(short_description__icontains=search) |
                Q(category__name__icontains=search) |
                Q(slug__icontains=search)
            )

        if min_price:
            qs = qs.filter(**{f"{price_field}__gte": min_price})

        if max_price:
            qs = qs.filter(**{f"{price_field}__lte": max_price})

        # SORTING
        sort = request.query_params.get("sort")

        if sort == "price_low":
            qs = qs.order_by(price_field)
        elif sort == "price_high":
            qs = qs.order_by(f"-{price_field}")
        elif sort == "newest":
            qs = qs.order_by("-created_at")
        elif sort == "last_update":
            qs = qs.order_by("-updated_at")
        else:
            qs = qs.order_by("-id")

        # PAGINATION
        paginator = ProductPagination()
        page = paginator.paginate_queryset(qs, request)

        campaign_rows = _listing_campaign_rows(page, channel)

        return paginator.get_paginated_response({
            "status": True,
            "data": _listing_cards(page, campaign_rows, channel)
        })


class RelatedProductsAPIView(APIView):
    permission_classes = [AllowAny]

    MAX_LIMIT = 12
    STOP_WORDS = {"with", "for", "and", "the", "from", "set", "pcs", "pack"}

    def get(self, request, slug):
        channel = request_channel(request)
        current = get_object_or_404(
            Product.objects.in_channel(channel).select_related("category").prefetch_related("tags"),
            slug=slug,
            status=CATEGORY_PRODUCT_STATUS.ACTIVE,
            is_gift_only=False,
        )

        try:
            limit = int(request.query_params.get("limit", 6))
        except (TypeError, ValueError):
            limit = 6
        limit = max(1, min(limit, self.MAX_LIMIT))

        base = (
            Product.objects.in_channel(channel)
            .filter(status=CATEGORY_PRODUCT_STATUS.ACTIVE, is_gift_only=False)
            .exclude(id=current.id)
            .select_related("category")
            .prefetch_related("images", "variants")
        )

        picked, seen = [], {current.id}

        def take(candidates):
            for p in candidates:
                if len(picked) >= limit:
                    return
                if p.id not in seen:
                    seen.add(p.id)
                    picked.append(p)

        if current.category_id:
            ids = _category_and_descendant_ids(current.category)
            take(base.filter(category_id__in=ids).order_by("-id")[:limit * 2])

        tag_ids = list(current.tags.values_list("id", flat=True))
        if len(picked) < limit and tag_ids:
            tagged = (
                base.filter(tags__id__in=tag_ids)
                .annotate(shared=Count("tags", filter=Q(tags__id__in=tag_ids), distinct=True))
                .order_by("-shared", "-id")[:limit * 2]
            )
            take(tagged)

        if len(picked) < limit:
            words = {
                w for w in re.findall(r"[\w]+", current.name.lower())
                if len(w) >= 4 and w not in self.STOP_WORDS
            }
            if words:
                cond = Q()
                for w in words:
                    cond |= Q(name__icontains=w)
                candidates = list(base.filter(cond).order_by("-id")[:50])
                candidates.sort(key=lambda p: -sum(w in p.name.lower() for w in words))
                take(candidates)

        if len(picked) < limit:
            take(base.order_by("-id")[:limit * 2])

        campaign_rows = _listing_campaign_rows(picked, channel)
        return Response({
            "status": True,
            "data": _listing_cards(picked, campaign_rows, channel),
        })


class ProductSearchSuggestAPIView(APIView):
    permission_classes = [AllowAny]

    MAX_LIMIT = 10

    def get(self, request):
        q = (request.query_params.get("q") or "").strip()[:60]
        if not q:
            return Response({"status": True, "data": []})

        try:
            limit = int(request.query_params.get("limit", self.MAX_LIMIT))
        except (TypeError, ValueError):
            limit = self.MAX_LIMIT
        limit = max(1, min(limit, self.MAX_LIMIT))

        qs = (
            Product.objects.in_channel(request_channel(request))
            .filter(
                status=CATEGORY_PRODUCT_STATUS.ACTIVE,
                is_gift_only=False,
            )
            .filter(Q(name__icontains=q) | Q(slug__icontains=q))
            .annotate(
                _rank=Case(
                    When(name__istartswith=q, then=0),
                    When(name__icontains=" " + q, then=1),
                    default=2,
                )
            )
            .order_by("_rank", "name")[:limit]
        )

        return Response({
            "status": True,
            "data": [
                {
                    "id": p.id,
                    "slug": p.slug,
                    "name": p.name,
                    "image": p.primary_image,
                }
                for p in qs
            ],
        })


class ProductDetailAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, slug):
        try:
            channel = request_channel(request)
            p = Product.objects.in_channel(channel).prefetch_related(
                "images",
                "variants",
                "variants__images",
                "features",
            ).filter(slug=slug, status=CATEGORY_PRODUCT_STATUS.ACTIVE, is_gift_only=False).first()

            if not p:
                return Response({"status": False}, status=404)

            theme_on = _theme_on()
            active_variants = sorted(
                (v for v in p.variants.all() if v.is_active),
                key=lambda v: (not v.is_default, v.id),
            )

            if p.has_variants:
                stock = sum(v.inventory_quantity for v in active_variants)
            else:
                stock = p.available_stock

            all_images = [i for i in p.images.all() if i.image]
            product_images = [i for i in all_images if i.variant_id is None] or all_images

            approved_reviews = Review.objects.filter(
                product=p, status=REVIEW_STATUS.APPROVED
            ).select_related("customer").order_by("-created_at")

            review_count = approved_reviews.count()
            avg_rating = approved_reviews.aggregate(avg=Avg("rating"))["avg"]

            settings_row = ReviewSettings.get_solo()

            if review_count > 0:
                rating = round(float(avg_rating), 1)
                final_review_count = review_count
            else:
                rating = float(settings_row.default_rating)
                final_review_count = settings_row.default_review_count

            faqs = ProductFAQ.objects.filter(
                Q(product=p) | Q(product__isnull=True), is_active=True
            ).order_by("sort_order", "id")

            # delivery charge for an order that contains ONLY this product (global counting rule, see
            # site_app.delivery_charge). The customer's district is optional: without it only the rule is sent.
            from site_app.delivery_charge import delivery_info_rule, single_product_charge
            delivery_info = delivery_info_rule()
            delivery_district = (request.query_params.get("district") or "").strip()
            delivery_info["district"] = delivery_district or None
            delivery_info["charge"] = (
                float(single_product_charge(p, delivery_district)) if delivery_district else None
            )

            payload = {
                "status": True,
                "data": {
                    "id": p.id,
                    "slug": p.slug,
                    "name": p.name,
                    "price": p.price,
                    "discount_price": p.discount_price,
                    "stock": stock,
                    "delivery_info": delivery_info,
                    "short_description": p.short_description,
                    "description": p.details,
                    "images": [i.image.url for i in product_images],
                    "has_customization": p.has_customization,
                    "customization_mode": p.customization_mode,
                    "customization_price": p.customization_price,
                    "theme": product_theme_payload(p, theme_on),
                    "customization_placeholder": p.customization_placeholder or "",
                    "customization_fields": p.customization_fields or [],
                    "default_variant_id": (p.display_variant.id if p.has_variants and p.display_variant else None),
                    "variants": [
                        {
                            "id": v.id,
                            "is_default": v.is_default,
                            "attributes": v.attributes,
                            "price": v.price,
                            "discount_price": v.discount_price,
                            "customization_price": v.customization_price,
                            "title": v.title or "",
                            "theme": variant_theme_payload(v, theme_on),
                            "short_description": v.short_description or "",
                            "description": v.description or "",
                            "customization_fields": v.customization_fields or [],
                            "stock": v.inventory_quantity,

                            "images": [
                                i.image.url for i in p.variant_gallery(v, active_variants)
                            ],
                            "image": next(
                                (i.image.url for i in p.variant_gallery(v, active_variants)),
                                None,
                            ),
                        }
                        for v in active_variants
                    ],
                    "features": [
                        {
                            "icon": f.icon,
                            "title": f.title,
                            "description": f.description,
                        }
                        for f in p.features.all()
                    ],
                    "faqs": [
                        {"question": f.question, "answer": f.answer}
                        for f in faqs
                    ],
                    "reviews": [
                        {
                            "name": r.customer.name if r.customer else "Anonymous",
                            "rating": r.rating,
                            "comment": r.comment,
                            "verified": r.order_id is not None,
                            "date": r.created_at.strftime("%d %b %Y"),
                        }
                        for r in approved_reviews[:20]
                    ],
                    "rating": rating,
                    "review_count": final_review_count,
                    "sold_count": p.display_sold_count,
                    "is_bestseller": p.is_bestseller,
                }
            }

            if channel == WHOLESALE:
                data = payload["data"]
                data.update(price=p.wholesale_price, discount_price=0, wholesale=_wholesale_payload(p))
                for row in data["variants"]:
                    row.update(price=p.wholesale_price, discount_price=0)

            # Campaign context (optional). Without ?campaign=<slug> the response above is returned untouched.
            campaign_slug = request.query_params.get("campaign")
            if channel == WHOLESALE:
                pass
            elif campaign_slug:
                from campaigns.context import apply_campaign_to_product_payload
                apply_campaign_to_product_payload(request, p, payload["data"], campaign_slug, request.query_params.get("surface"))
            else:
                from campaigns.context import apply_auto_campaign_to_product_payload
                apply_auto_campaign_to_product_payload(request, p, payload["data"], "ECOM")

            return Response(payload)

        except Exception as e:
            return Response(
                {"status": False, "message": safe_error_message(e)},
                status=500
            )
   
#-------------Cart-------------

def _wholesale_line(product, cart_items, channel):
    if channel != WHOLESALE:
        return {}
    total = sum(ci.quantity for ci in cart_items if ci.product_id == product.id)
    return {
        "min_quantity": 1 if product.has_variants or product.wholesale_extra_charge else product.wholesale_min_quantity,
        "wholesale_note": minimum_message(product) if product.wholesale_unit_price(total) is None else "",
    }


def _price_guest_wholesale(data, products, raw_lines):
    try:
        lines = json.loads(raw_lines or "[]")
    except ValueError:
        lines = []
    totals = {}
    for line in lines if isinstance(lines, list) else []:
        try:
            key = int(line["product_id"])
            totals[key] = totals.get(key, 0) + int(line["quantity"])
        except (KeyError, TypeError, ValueError):
            continue
    by_id = {p.id: p for p in products}
    for row in data:
        product = by_id[row["id"]]
        total = totals.get(product.id) or product.wholesale_min_quantity
        unit = product.wholesale_unit_price(total)
        row.update(
            price=unit if unit is not None else product.wholesale_price, discount_price=0,
            min_quantity=1 if product.has_variants or product.wholesale_extra_charge else product.wholesale_min_quantity,
            wholesale_note=minimum_message(product) if unit is None else "",
        )
        for variant in row["variants"]:
            variant.update(price=row["price"], discount_price=0)


class AddToCartAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        try:
            with transaction.atomic():
                customer = getattr(request.user, "customer_profile", None) if request.user.is_authenticated else None

                product_id = request.data.get("product_id")
                variant_id = request.data.get("variant_id")
                quantity = int(request.data.get("quantity", 1))
                channel = request_channel(request)

                product = Product.objects.filter(
                    id=product_id, status=CATEGORY_PRODUCT_STATUS.ACTIVE
                ).first()
                if not product:
                    return Response({"status": False, "message": "Product not available"}, status=404)
                if product.is_gift_only:
                    return Response({"status": False, "message": "This item is a gift and cannot be bought on its own"}, status=400)
                if not product.sells_in(channel):
                    return Response({"status": False, "message": unavailable_message(product, channel)}, status=400)
                if channel == WHOLESALE:
                    if quantity < 1:
                        return Response({"status": False, "message": "Enter a valid quantity"}, status=400)
                    if not product.has_variants:
                        in_cart = sum(AddToCart.objects.filter(
                            customer=customer, product=product, channel=channel
                        ).values_list("quantity", flat=True)) if customer else 0
                        if product.wholesale_unit_price(quantity + in_cart) is None:
                            return Response({"status": False, "message": minimum_message(product)}, status=400)
                is_customized = resolve_is_customized(product, request.data.get("is_customized"))
                customization_note = clean_customization_note(product, request.data.get("customization_note"), is_customized)
                variant = None

                if product.has_variants:
                    if not variant_id:
                        return Response({"status": False, "message": "Variant required"}, status=400)
                    variant = ProductVariant.objects.get(id=variant_id, product=product, is_active=True)
                    if variant.inventory_quantity < quantity:
                        return Response({"status": False, "message": "Selected variant out of stock"}, status=400)
                else:
                    if not product.is_in_stock:
                        return Response({"status": False, "message": "Product out of stock"}, status=400)
                    if product.inventory_type == "in_stock" and product.inventory_quantity < quantity:
                        return Response({"status": False, "message": "Product out of stock"}, status=400)

                
                campaign = None
                campaign_slug = str(request.data.get("campaign") or "").strip() or None
                if campaign_slug and channel == RETAIL:
                    from campaigns.checkout import resolve_lines, reason_message
                    already = 0
                    if customer:
                        already = sum(AddToCart.objects.filter(
                            customer=customer, product=product, campaign__slug=campaign_slug
                        ).values_list("quantity", flat=True))
                    check = resolve_lines([{
                        "product": product, "variant": variant, "quantity": quantity + already,
                        "campaign_slug": campaign_slug, "is_customized": is_customized,
                        "surface": request.data.get("surface"),
                    }])[0]
                    if not check.valid:
                        return Response({
                            "status": False, "code": "campaign_unavailable", "reason": check.reason,
                            "message": reason_message(check.reason, check.remaining), "remaining": check.remaining,
                        }, status=400)
                    campaign = check.campaign

                if customer:
                    cart_item = AddToCart.objects.filter(
                        customer=customer, product=product, variant=variant,
                        is_customized=is_customized, campaign=campaign, channel=channel,
                    ).first()
                    if cart_item:
                        cart_item.quantity += quantity
                        if customization_note:
                            cart_item.customization_note = customization_note
                        cart_item.save()
                    else:
                        cart_item = AddToCart.objects.create(
                            customer=customer, product=product, variant=variant,
                            is_customized=is_customized, customization_note=customization_note,
                            quantity=quantity, campaign=campaign, channel=channel,
                        )
                    return Response({
                        "status": True, "message": "Added to cart", "cart_id": cart_item.id,
                        "other_cart_count": AddToCart.objects.filter(customer=customer).exclude(channel=channel).count(),
                    })
                else:
                    return Response({"status": True, "message": "Added to cart", "guest": True})

        except Exception as e:
            return Response({"status": False, "message": safe_error_message(e)}, status=400)


class CartListAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        # Only used for logged-in users now; guest cart is read from localStorage on frontend.
        if not request.user.is_authenticated:
            return Response({"status": True, "data": [], "cart_total": 0})

        customer = request.user.customer_profile
        channel = request_channel(request)
        cart_items = AddToCart.objects.filter(
            channel_q(channel, "product__"), customer=customer, channel=channel
        ).select_related("product", "variant", "campaign").prefetch_related("product__variants__images")

        # Campaign lines are re-priced by the server on every read and flagged when they no longer apply (SPEC 6).
        from campaigns.checkout import resolve_lines, line_pricing_payload
        cart_items = list(cart_items)
        resolved = {
            r.line_id: r for r in resolve_lines([
                {"product": ci.product, "variant": ci.variant, "quantity": ci.quantity, "line_id": ci.id,
                 "campaign_slug": ci.campaign.slug if ci.campaign_id else None, "is_customized": ci.is_customized}
                for ci in cart_items
            ], channel=channel)
        }

        data, total = [], Decimal("0")
        for item in cart_items:
            line_result = resolved[item.id]
            server_priced = line_result.applies or channel == WHOLESALE
            line_total = line_result.line_total if server_priced else item.total_price
            line_price = line_result.regular_unit_price if server_priced else item.price
            data.append({
                "id": item.id,
                "product_id": item.product.id,
                "variant_id": item.variant.id if item.variant else None,
                "product": item.product.name,
                "image": item.product.variant_image_url(item.variant),
                "variant": item.variant.attributes if item.variant else None,
                "quantity": item.quantity,
                "price": line_price,
                "total": line_total,
                "customization_note": item.customization_note or "",
                "is_customized": item.is_customized,
                "customization_price": item.customization_price,
                "customization_mode": item.product.customization_mode,
                **_wholesale_line(item.product, cart_items, channel),
                **line_pricing_payload(line_result),
            })
            total += line_total

        return Response({"status": True, "data": data, "cart_total": total})


class UpdateCartAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request, cart_id):
        if not request.user.is_authenticated:
            return Response({"status": False, "message": "Not applicable for guest cart"}, status=400)
        try:
            customer = request.user.customer_profile
            quantity = int(request.data.get("quantity"))
            cart_item = AddToCart.objects.select_related("campaign").get(id=cart_id, customer=customer)
            if cart_item.channel == WHOLESALE:
                product = cart_item.product
                others = sum(AddToCart.objects.filter(
                    customer=customer, product=product, channel=WHOLESALE
                ).exclude(id=cart_item.id).values_list("quantity", flat=True))
                if quantity < 1 or (not product.has_variants and product.wholesale_unit_price(quantity + others) is None):
                    return Response({"status": False, "message": minimum_message(product)}, status=400)
            if cart_item.campaign_id and quantity > cart_item.quantity:
                from campaigns.checkout import resolve_lines, reason_message, REASON_QUANTITY_EXCEEDS, REASON_STOCK_EXHAUSTED
                others = sum(AddToCart.objects.filter(
                    customer=customer, product=cart_item.product, campaign=cart_item.campaign
                ).exclude(id=cart_item.id).values_list("quantity", flat=True))
                check = resolve_lines([{
                    "product": cart_item.product, "variant": cart_item.variant, "quantity": quantity + others,
                    "campaign_slug": cart_item.campaign.slug, "is_customized": cart_item.is_customized,
                }])[0]
                if not check.valid and check.reason in (REASON_QUANTITY_EXCEEDS, REASON_STOCK_EXHAUSTED):
                    return Response({
                        "status": False, "code": "campaign_unavailable", "reason": check.reason,
                        "message": reason_message(check.reason, check.remaining), "remaining": check.remaining,
                    }, status=400)
            cart_item.quantity = quantity
            cart_item.save()
            return Response({"status": True, "message": "Cart updated"})
        except Exception as e:
            return Response({"status": False, "message": safe_error_message(e)}, status=400)


class RemoveCartAPIView(APIView):
    permission_classes = [AllowAny]

    def delete(self, request, cart_id):
        if not request.user.is_authenticated:
            return Response({"status": False, "message": "Not applicable for guest cart"}, status=400)
        try:
            customer = request.user.customer_profile
            cart_item = AddToCart.objects.get(id=cart_id, customer=customer)
            cart_item.delete()
            return Response({"status": True, "message": "Removed from cart"})
        except Exception as e:
            return Response({"status": False, "message": safe_error_message(e)}, status=400)

#----------Wishlist--------------

class AddToWishlistAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        if not request.user.is_authenticated:
            return Response({"status": True, "message": "Added to wishlist", "guest": True})
        try:
            customer = request.user.customer_profile
            product_id = request.data.get("product_id")
            variant_id = request.data.get("variant_id")
            product = get_object_or_404(Product, id=product_id)
            channel = request_channel(request)
            if not product.sells_in(channel):
                return Response({"status": False, "message": unavailable_message(product, channel)}, status=400)
            variant = ProductVariant.objects.filter(id=variant_id, product=product).first() if variant_id else None
            obj, created = Wishlist.objects.get_or_create(customer=customer, product=product, variant=variant)
            if not created:
                return Response({"status": False, "message": "Already in wishlist"}, status=400)
            return Response({"status": True, "message": "Added to wishlist"})
        except Exception as e:
            return Response({"status": False, "message": safe_error_message(e)}, status=500)


class WishlistAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        if not request.user.is_authenticated:
            return Response({"status": True, "data": []})
        try:
            customer = request.user.customer_profile
            channel = request_channel(request)
            items = Wishlist.objects.filter(channel_q(channel, "product__"), customer=customer).select_related("product", "variant").prefetch_related("product__variants__images")
            data = [{
                "id": item.id, "product_id": item.product.id, "variant_id": item.variant.id if item.variant else None,
                "slug": item.product.slug, "name": item.product.name,
                "price": item.variant.price if item.variant else item.product.price,
                "discount_price": item.variant.discount_price if item.variant else item.product.discount_price,
                "image": item.product.variant_image_url(item.variant),
                "attributes": item.variant.attributes if item.variant else None,
            } for item in items]
            if channel == WHOLESALE:
                for row, item in zip(data, items):
                    row.update(price=item.product.wholesale_price, discount_price=0)
            return Response({"status": True, "data": data})
        except Exception as e:
            return Response({"status": False, "message": safe_error_message(e)}, status=500)

class RemoveWishlistAPIView(APIView):
    permission_classes = [AllowAny]

    def delete(self, request, wishlist_id):
        if not request.user.is_authenticated:
            return Response({"status": True, "message": "Removed from wishlist"})
        try:
            customer = request.user.customer_profile
            item = get_object_or_404(Wishlist, id=wishlist_id, customer=customer)
            item.delete()
            return Response({"status": True, "message": "Removed from wishlist"})
        except Exception as e:
            return Response({"status": False, "message": safe_error_message(e)}, status=500)


#----------Guest Cart Refresh (real-time price/stock)--------------

class GuestCartRefreshAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        ids_param = request.query_params.get("ids", "")
        ids = [int(i) for i in ids_param.split(",") if i.strip().isdigit()]

        if not ids:
            return Response({"status": True, "data": []})

        channel = request_channel(request)
        products = Product.objects.in_channel(channel).filter(
            id__in=ids, status=CATEGORY_PRODUCT_STATUS.ACTIVE, is_gift_only=False
        ).prefetch_related("variants", "variants__images")

        data = []
        for p in products:
            active_variants = [v for v in p.variants.all() if v.is_active]
            stock = p.inventory_quantity
            if p.has_variants:
                stock = sum(v.inventory_quantity for v in active_variants)

            data.append({
                "id": p.id,
                "name": p.name,
                "image": p.primary_image,
                "price": p.price,
                "discount_price": p.discount_price,
                "stock": stock,
                "has_variants": p.has_variants,
                "has_customization": p.has_customization,
                "customization_mode": p.customization_mode,
                "customization_price": p.customization_price,
                "variants": [
                    {
                        "id": v.id,
                        "price": v.price,
                        "discount_price": v.discount_price,
                        "customization_price": v.customization_price,
                        "stock": v.inventory_quantity,
                        "image": next(
                            (i.image.url for i in p.variant_gallery(v, active_variants)),
                            None,
                        ),
                    }
                    for v in active_variants
                ] if p.has_variants else [],
            })

        if channel == WHOLESALE:
            _price_guest_wholesale(data, products, request.query_params.get("lines"))

        response = {"status": True, "data": data}

        # Optional: ?campaign_lines=[{"product_id":1,"campaign":"black-friday"}] -> the server's current campaign
        # state of those guest lines (SPEC 6: flags lines whose campaign is no longer valid).
        raw_lines = request.query_params.get("campaign_lines")
        if raw_lines and channel == RETAIL:
            import json as _json
            from campaigns.checkout import resolve_lines
            from campaigns.pricing import build_campaign_pricing
            try:
                wanted = [w for w in _json.loads(raw_lines) if isinstance(w, dict) and w.get("campaign")]
            except ValueError:
                wanted = []
            by_id = {p.id: p for p in products}
            lines = [{"product": by_id[int(w["product_id"])], "variant": None, "quantity": 1,
                      "campaign_slug": str(w["campaign"]).strip(), "line_id": i}
                     for i, w in enumerate(wanted) if str(w.get("product_id")).isdigit() and int(w["product_id"]) in by_id]
            campaign_lines = []
            for r in resolve_lines(lines):
                entry = {"product_id": r.product.id, "campaign": r.campaign_slug, "valid": r.valid,
                         "reason": r.reason, "remaining": r.remaining}
                if r.campaign is not None and r.campaign_product is not None:
                    entry["campaign_pricing"] = build_campaign_pricing(r.campaign, r.campaign_product, r.product)
                campaign_lines.append(entry)
            response["campaign_lines"] = campaign_lines
        return Response(response)


#----------Merge Guest Cart/Wishlist into Account--------------

class MergeGuestCartWishlistAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        customer = getattr(request.user, "customer_profile", None)
        if not customer:
            return Response({"status": False, "message": "No customer profile"}, status=400)

        cart_items = request.data.get("cart", [])
        wishlist_items = request.data.get("wishlist", [])

        merged_cart = 0
        merged_wishlist = 0
        skipped_cart = 0

        with transaction.atomic():
            for item in cart_items:
                product_id = item.get("product_id")
                variant_id = item.get("variant_id")
                quantity = int(item.get("quantity", 1))
                channel = normalize_channel(item.get("channel") or request_channel(request))

                try:
                    product = Product.objects.in_channel(channel).get(id=product_id, status=CATEGORY_PRODUCT_STATUS.ACTIVE, is_gift_only=False)
                except Product.DoesNotExist:
                    skipped_cart += 1
                    continue

                variant = None
                if product.has_variants:
                    if not variant_id:
                        skipped_cart += 1
                        continue
                    variant = ProductVariant.objects.filter(
                        id=variant_id, product=product, is_active=True
                    ).first()
                    if not variant:
                        skipped_cart += 1
                        continue

                available_stock = variant.inventory_quantity if variant else product.inventory_quantity
                if available_stock < 1:
                    skipped_cart += 1
                    continue

                is_customized = resolve_is_customized(product, item.get("is_customized"))
                customization_note = clean_customization_note(product, item.get("customization_note"), is_customized)
                # Keep the campaign reference as long as the campaign exists: the cart read flags it if it no longer
                # applies, so the price is never changed silently here.
                merge_campaign = None
                merge_slug = str(item.get("campaign") or "").strip() if channel == RETAIL else ""
                if merge_slug:
                    from campaigns.models import Campaign
                    merge_campaign = Campaign.objects.filter(slug=merge_slug).first()
                    if merge_campaign is None:
                        skipped_cart += 1
                        continue
                cart_item = AddToCart.objects.filter(
                    customer=customer, product=product, variant=variant,
                    is_customized=is_customized, campaign=merge_campaign, channel=channel,
                ).first()
                if cart_item:
                    new_qty = cart_item.quantity + quantity
                    cart_item.quantity = min(new_qty, available_stock)
                    if customization_note:
                        cart_item.customization_note = customization_note
                    cart_item.save()
                else:
                    AddToCart.objects.create(
                        customer=customer, product=product, variant=variant,
                        is_customized=is_customized, customization_note=customization_note,
                        quantity=min(quantity, available_stock), campaign=merge_campaign, channel=channel,
                    )

                merged_cart += 1

            for item in wishlist_items:
                product_id = item.get("product_id")
                variant_id = item.get("variant_id")

                channel = normalize_channel(item.get("channel") or request_channel(request))
                try:
                    product = Product.objects.in_channel(channel).get(id=product_id, status=CATEGORY_PRODUCT_STATUS.ACTIVE)
                except Product.DoesNotExist:
                    continue

                variant = None
                if variant_id:
                    variant = ProductVariant.objects.filter(
                        id=variant_id, product=product
                    ).first()

                _, created = Wishlist.objects.get_or_create(
                    customer=customer, product=product, variant=variant
                )
                if created:
                    merged_wishlist += 1

        return Response({
            "status": True,
            "message": "Merged successfully",
            "merged_cart": merged_cart,
            "merged_wishlist": merged_wishlist,
            "skipped_cart": skipped_cart,
        })

def site_pages_api(request):
    about = AboutUs.objects.first()
    contact = ContactInformation.objects.first()
    refund = RefundPolicy.objects.first()
    terms = TermsAndCondition.objects.first()
    privacy = PrivacyPolicy.objects.first()

    def policy(obj):
        if not obj:
            return None
        return {"short_description": obj.short_description or "", "description": obj.descriptin or ""}

    return JsonResponse({
        "status": True,
        "data": {
            "about": {
                "title": about.title or "",
                "description": about.description or "",
                "bg_image": request.build_absolute_uri(about.bg_image.url) if about.bg_image else None,
            } if about else None,
            "contact": {
                "phone": contact.phone or "",
                "secondary_phone": contact.secondary_phone or "",
                "whatsapp": contact.whatspp_number or "",
                "email": contact.email or "",
                "location": contact.location or "",
            } if contact else None,
            "refund": policy(refund),
            "terms": policy(terms),
            "privacy": policy(privacy),
        },
    })






# Third Party Product Add by Sync View------------
from django.utils.html import strip_tags
from django.utils import timezone
from rest_framework.authentication import SessionAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication
import json as _sync_json


def _get_sync_setting(env_key, default=""):
    return str(getattr(settings, env_key, None) or os.getenv(env_key, default) or "").strip()

def _absolute_media_url(request, url):
    if not url:
        return ""
    if str(url).startswith(("http://", "https://")):
        return str(url)
    return request.build_absolute_uri(url)

def _product_public_url(request, product):
    site = SiteContent.objects.first()
    base = (site.brand_website if site and site.brand_website else "").strip().rstrip("/")
    slug = product.slug or str(product.id)
    if base:
        return f"{base}/product-details.html?slug={slug}"
    return request.build_absolute_uri(f"/product-details.html?slug={slug}")

def _product_sync_snapshot(request, product):
    site = SiteContent.objects.first()
    brand_name = (site.brand_name if site and site.brand_name else "") or (site.title if site and site.title else "Store")
    regular_price = Decimal(str(product.price or 0))
    discount_price = Decimal(str(product.discount_price or 0))
    has_sale = discount_price > 0 and discount_price < regular_price
    effective_price = discount_price if has_sale else regular_price

    raw_desc = product.short_description or product.details or product.name
    clean_desc = re.sub(r"\s+", " ", strip_tags(raw_desc)).strip()[:500]

    stock_qty = (
        sum(v.inventory_quantity for v in product.variants.all() if v.is_active)
        if product.has_variants
        else (product.inventory_quantity or 0)
    )
    in_stock = bool(product.is_in_stock)

    return {
        "id": product.id,
        "retailer_id": (product.sku or "").strip() or f"PW-{product.id}",
        "name": product.name,
        "description": clean_desc,
        "price": effective_price,
        "regular_price": regular_price,
        "discount_price": discount_price if has_sale else None,
        "currency": "BDT",
        "in_stock": in_stock,
        "availability": "in stock" if in_stock else "out of stock",
        "stock_quantity": stock_qty,
        "category": product.category.name if product.category else "",
        "category_path": product.category.get_category_path if product.category else "",
        "image_url": _absolute_media_url(request, product.primary_image),
        "url": _product_public_url(request, product),
        "brand": brand_name,
    }


class _BaseCommerceSyncAdapter:
    key = ""
    label = ""
    required_env = ()

    def get_credentials(self):
        return {}

    def missing_env(self):
        creds = self.get_credentials()
        return [env for env in self.required_env if not creds.get(env)]

    def build_payload(self, snapshot):
        raise NotImplementedError

    def execute(self, action, snapshot, request):
        missing = self.missing_env()
        if missing:
            return (
                {
                    "status": False,
                    "code": "not_configured",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": action,
                    "message": (
                        f"{self.label} is not configured yet. "
                        f"Missing setting/env: {', '.join(missing)}."
                    ),
                    "data": {
                        "configured": False,
                        "required_env": missing,
                        "payload_preview": self.build_payload(snapshot),
                    },
                },
                status.HTTP_400_BAD_REQUEST,
            )

        handler = getattr(self, f"action_{action}", None)
        if not handler:
            return (
                {
                    "status": False,
                    "code": "invalid_action",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": action,
                    "message": f"Unsupported action '{action}' for {self.label}.",
                    "data": {},
                },
                status.HTTP_400_BAD_REQUEST,
            )

        try:
            return handler(snapshot, self.get_credentials())
        except requests.Timeout:
            return (
                {
                    "status": False,
                    "code": "network_error",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": action,
                    "message": f"{self.label} API request timed out. Please try again.",
                    "data": {},
                },
                status.HTTP_504_GATEWAY_TIMEOUT,
            )
        except requests.RequestException as exc:
            return (
                {
                    "status": False,
                    "code": "network_error",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": action,
                    "message": f"Could not reach {self.label} API: {safe_error_message(exc)}",
                    "data": {},
                },
                status.HTTP_502_BAD_GATEWAY,
            )

class _FacebookCommerceSyncAdapter(_BaseCommerceSyncAdapter):
    key = "facebook"
    label = "Facebook Shop (Catalog)"
    required_env = ("FACEBOOK_CATALOG_ID", "FACEBOOK_ACCESS_TOKEN")

    def get_credentials(self):
        return {
            "FACEBOOK_CATALOG_ID": _get_sync_setting("FACEBOOK_CATALOG_ID"),
            "FACEBOOK_ACCESS_TOKEN": _get_sync_setting("FACEBOOK_ACCESS_TOKEN"),
            "FACEBOOK_GRAPH_VERSION": _get_sync_setting("FACEBOOK_GRAPH_VERSION", "v19.0"),
        }

    def _base_url(self, creds):
        return f"https://graph.facebook.com/{creds['FACEBOOK_GRAPH_VERSION']}/{creds['FACEBOOK_CATALOG_ID']}"

    def build_payload(self, snapshot):
        price_minor = int((snapshot["regular_price"] * 100).quantize(Decimal("1")))
        payload = {
            "retailer_id": snapshot["retailer_id"],
            "name": snapshot["name"],
            "description": snapshot["description"],
            "availability": snapshot["availability"],
            "condition": "new",
            "price": price_minor,
            "currency": snapshot["currency"],
            "url": snapshot["url"],
            "image_url": snapshot["image_url"],
            "brand": snapshot["brand"],
        }
        if snapshot["discount_price"] is not None:
            sale_minor = int((snapshot["discount_price"] * 100).quantize(Decimal("1")))
            payload["sale_price"] = sale_minor
        if snapshot["category"]:
            payload["category"] = snapshot["category"]
        return payload

    def _extract_error(self, resp_data, fallback):
        if isinstance(resp_data, dict):
            err = resp_data.get("error")
            if isinstance(err, dict) and err.get("message"):
                return err["message"]
            if resp_data.get("message"):
                return str(resp_data["message"])
        return fallback

    def _items_batch(self, creds, method, retailer_id, data=None):
        req_entry = {"method": method, "retailer_id": retailer_id}
        if data is not None:
            req_entry["data"] = data
        resp = requests.post(
            f"{self._base_url(creds)}/items_batch",
            data={
                "access_token": creds["FACEBOOK_ACCESS_TOKEN"],
                "item_type": "PRODUCT_ITEM",
                "requests": _sync_json.dumps([req_entry]),
            },
            timeout=20,
        )
        try:
            body = resp.json()
        except ValueError:
            body = {"raw": resp.text}
        return resp, body

    def _find_item(self, creds, retailer_id):
        resp = requests.get(
            f"{self._base_url(creds)}/products",
            params={
                "access_token": creds["FACEBOOK_ACCESS_TOKEN"],
                "fields": "id,retailer_id,name,price,sale_price,currency,availability,category,image_url,url",
                "filter": _sync_json.dumps({"retailer_id": {"eq": retailer_id}}),
            },
            timeout=20,
        )
        try:
            body = resp.json()
        except ValueError:
            body = {"raw": resp.text}
        return resp, body

    def action_add(self, snapshot, creds):
        payload = self.build_payload(snapshot)
        resp, body = self._items_batch(creds, "CREATE", snapshot["retailer_id"], payload)
        validation = body.get("validation_status", []) if isinstance(body, dict) else []
        errors = [e for item in validation for e in (item.get("errors") or [])]

        if not resp.ok or (isinstance(body, dict) and body.get("error")) or errors:
            msg = errors[0].get("message") if errors else self._extract_error(body, "Failed to sync product to Facebook Catalog.")
            return (
                {
                    "status": False,
                    "code": "upstream_error",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": "add",
                    "message": msg,
                    "data": {"provider_response": body},
                },
                status.HTTP_502_BAD_GATEWAY,
            )

        return (
            {
                "status": True,
                "platform": self.key,
                "platform_label": self.label,
                "action": "add",
                "message": f"Product #{snapshot['id']} ({snapshot['retailer_id']}) synced to {self.label}.",
                "data": {
                    "external_id": snapshot["retailer_id"],
                    "provider_response": body,
                },
            },
            status.HTTP_200_OK,
        )

    def action_search(self, snapshot, creds):
        resp, body = self._find_item(creds, snapshot["retailer_id"])
        if not resp.ok or (isinstance(body, dict) and body.get("error")):
            return (
                {
                    "status": False,
                    "code": "upstream_error",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": "search",
                    "message": self._extract_error(body, "Failed to search product on Facebook Catalog."),
                    "data": {"provider_response": body},
                },
                status.HTTP_502_BAD_GATEWAY,
            )

        items = body.get("data", []) if isinstance(body, dict) else []
        if not items:
            return (
                {
                    "status": False,
                    "code": "not_found",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": "search",
                    "message": f"Product ({snapshot['retailer_id']}) was not found on {self.label}.",
                    "data": {},
                },
                status.HTTP_404_NOT_FOUND,
            )

        item = items[0]
        return (
            {
                "status": True,
                "platform": self.key,
                "platform_label": self.label,
                "action": "search",
                "message": f"Product found on {self.label}.",
                "data": {
                    "overview": {
                        "external_id": item.get("id") or item.get("retailer_id") or snapshot["retailer_id"],
                        "retailer_id": item.get("retailer_id") or snapshot["retailer_id"],
                        "status": item.get("availability") or "Synced",
                        "name": item.get("name") or snapshot["name"],
                        "price": item.get("sale_price") or item.get("price") or f"{snapshot['price']} {snapshot['currency']}",
                        "category": item.get("category") or snapshot["category"] or "—",
                        "image": item.get("image_url") or snapshot["image_url"],
                        "url": item.get("url") or snapshot["url"],
                        "updated_at": timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
                    },
                    "provider_response": item,
                },
            },
            status.HTTP_200_OK,
        )

    def action_delete(self, snapshot, creds):
        resp, body = self._items_batch(creds, "DELETE", snapshot["retailer_id"])
        validation = body.get("validation_status", []) if isinstance(body, dict) else []
        errors = [e for item in validation for e in (item.get("errors") or [])]

        if not resp.ok or (isinstance(body, dict) and body.get("error")) or errors:
            msg = errors[0].get("message") if errors else self._extract_error(body, "Failed to delete product from Facebook Catalog.")
            return (
                {
                    "status": False,
                    "code": "upstream_error",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": "delete",
                    "message": msg,
                    "data": {"provider_response": body},
                },
                status.HTTP_502_BAD_GATEWAY,
            )

        return (
            {
                "status": True,
                "platform": self.key,
                "platform_label": self.label,
                "action": "delete",
                "message": f"Product #{snapshot['id']} ({snapshot['retailer_id']}) deleted from {self.label}.",
                "data": {"provider_response": body},
            },
            status.HTTP_200_OK,
        )

class _PathaoCommerceSyncAdapter(_BaseCommerceSyncAdapter):
    key = "pathao"
    label = "Pathao Merchant Shop"
    required_env = ("PATHAO_COMMERCE_BASE_URL", "PATHAO_COMMERCE_API_TOKEN")

    def get_credentials(self):
        return {
            "PATHAO_COMMERCE_BASE_URL": _get_sync_setting("PATHAO_COMMERCE_BASE_URL").rstrip("/"),
            "PATHAO_COMMERCE_API_TOKEN": _get_sync_setting("PATHAO_COMMERCE_API_TOKEN"),
            "PATHAO_COMMERCE_STORE_ID": _get_sync_setting("PATHAO_COMMERCE_STORE_ID"),
        }

    def _headers(self, creds):
        return {
            "Authorization": f"Bearer {creds['PATHAO_COMMERCE_API_TOKEN']}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def build_payload(self, snapshot):
        store_id = _get_sync_setting("PATHAO_COMMERCE_STORE_ID")
        payload = {
            "external_id": snapshot["retailer_id"],
            "name": snapshot["name"],
            "description": snapshot["description"],
            "price": float(snapshot["regular_price"]),
            "discount_price": float(snapshot["discount_price"]) if snapshot["discount_price"] is not None else None,
            "currency": snapshot["currency"],
            "stock_quantity": snapshot["stock_quantity"],
            "in_stock": snapshot["in_stock"],
            "category": snapshot["category"],
            "image_url": snapshot["image_url"],
            "url": snapshot["url"],
        }
        if store_id:
            payload["store_id"] = store_id
        return payload

    def _parse_json(self, resp):
        try:
            return resp.json()
        except ValueError:
            return {"raw": resp.text}

    def _extract_error(self, body, fallback):
        if isinstance(body, dict):
            return str(body.get("message") or body.get("error") or fallback)
        return fallback

    def action_add(self, snapshot, creds):
        resp = requests.post(
            f"{creds['PATHAO_COMMERCE_BASE_URL']}/products",
            headers=self._headers(creds),
            json=self.build_payload(snapshot),
            timeout=20,
        )
        body = self._parse_json(resp)
        if not resp.ok:
            return (
                {
                    "status": False,
                    "code": "upstream_error",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": "add",
                    "message": self._extract_error(body, "Failed to sync product to Pathao Merchant Shop."),
                    "data": {"provider_response": body},
                },
                status.HTTP_502_BAD_GATEWAY,
            )

        data_obj = body.get("data", body) if isinstance(body, dict) else {}
        return (
            {
                "status": True,
                "platform": self.key,
                "platform_label": self.label,
                "action": "add",
                "message": f"Product #{snapshot['id']} ({snapshot['retailer_id']}) synced to {self.label}.",
                "data": {
                    "external_id": data_obj.get("id") if isinstance(data_obj, dict) else snapshot["retailer_id"],
                    "provider_response": body,
                },
            },
            status.HTTP_200_OK,
        )

    def action_search(self, snapshot, creds):
        resp = requests.get(
            f"{creds['PATHAO_COMMERCE_BASE_URL']}/products",
            headers=self._headers(creds),
            params={"external_id": snapshot["retailer_id"]},
            timeout=20,
        )
        body = self._parse_json(resp)
        if resp.status_code == 404:
            return (
                {
                    "status": False,
                    "code": "not_found",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": "search",
                    "message": f"Product ({snapshot['retailer_id']}) was not found on {self.label}.",
                    "data": {},
                },
                status.HTTP_404_NOT_FOUND,
            )
        if not resp.ok:
            return (
                {
                    "status": False,
                    "code": "upstream_error",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": "search",
                    "message": self._extract_error(body, "Failed to search product on Pathao Merchant Shop."),
                    "data": {"provider_response": body},
                },
                status.HTTP_502_BAD_GATEWAY,
            )

        raw_data = body.get("data", body) if isinstance(body, dict) else body
        item = raw_data[0] if isinstance(raw_data, list) and raw_data else (raw_data if isinstance(raw_data, dict) else None)
        if not item:
            return (
                {
                    "status": False,
                    "code": "not_found",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": "search",
                    "message": f"Product ({snapshot['retailer_id']}) was not found on {self.label}.",
                    "data": {},
                },
                status.HTTP_404_NOT_FOUND,
            )

        price_val = item.get("discount_price") or item.get("price") or snapshot["price"]
        return (
            {
                "status": True,
                "platform": self.key,
                "platform_label": self.label,
                "action": "search",
                "message": f"Product found on {self.label}.",
                "data": {
                    "overview": {
                        "external_id": item.get("id") or item.get("external_id") or snapshot["retailer_id"],
                        "retailer_id": item.get("external_id") or snapshot["retailer_id"],
                        "status": item.get("status") or ("in stock" if item.get("in_stock", True) else "out of stock"),
                        "name": item.get("name") or snapshot["name"],
                        "price": f"৳{price_val}",
                        "category": item.get("category") or snapshot["category"] or "—",
                        "image": item.get("image_url") or item.get("image") or snapshot["image_url"],
                        "url": item.get("url") or snapshot["url"],
                        "updated_at": item.get("updated_at") or timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
                    },
                    "provider_response": item,
                },
            },
            status.HTTP_200_OK,
        )

    def action_delete(self, snapshot, creds):
        resp = requests.delete(
            f"{creds['PATHAO_COMMERCE_BASE_URL']}/products/{snapshot['retailer_id']}",
            headers=self._headers(creds),
            timeout=20,
        )
        body = self._parse_json(resp)
        if not resp.ok:
            return (
                {
                    "status": False,
                    "code": "upstream_error",
                    "platform": self.key,
                    "platform_label": self.label,
                    "action": "delete",
                    "message": self._extract_error(body, "Failed to delete product from Pathao Merchant Shop."),
                    "data": {"provider_response": body},
                },
                status.HTTP_502_BAD_GATEWAY,
            )

        return (
            {
                "status": True,
                "platform": self.key,
                "platform_label": self.label,
                "action": "delete",
                "message": f"Product #{snapshot['id']} ({snapshot['retailer_id']}) deleted from {self.label}.",
                "data": {"provider_response": body},
            },
            status.HTTP_200_OK,
        )


THIRD_PARTY_SYNC_ADAPTERS = {
    "facebook": _FacebookCommerceSyncAdapter(),
    "pathao": _PathaoCommerceSyncAdapter(),
}


class ProductSyncForThirdParty(views.APIView):
    authentication_classes = [SessionAuthentication, JWTAuthentication]
    permission_classes = [permissions.IsAuthenticated]
    ALLOWED_ACTIONS = ("add", "search", "delete")

    def get(self, request, *args, **kwargs):
        return Response(
            {"status": False, "message": "Wrong Method", "data": {}},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )
    

    def post(self, request, *args, **kwargs):
        data = request.data
        platform = str(data.get("platform") or "").strip().lower()
        action = str(data.get("action") or "add").strip().lower()
        product_id = data.get("product_id")

        adapter = THIRD_PARTY_SYNC_ADAPTERS.get(platform)
        if not adapter:
            supported = ", ".join(a.label for a in THIRD_PARTY_SYNC_ADAPTERS.values())
            return Response(
                {
                    "status": False,
                    "code": "validation_error",
                    "message": f"Unsupported platform '{platform or 'empty'}'. Supported: {supported}.",
                    "data": {"supported_platforms": list(THIRD_PARTY_SYNC_ADAPTERS.keys())},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if action not in self.ALLOWED_ACTIONS:
            return Response(
                {
                    "status": False,
                    "code": "validation_error",
                    "platform": adapter.key,
                    "platform_label": adapter.label,
                    "action": action,
                    "message": f"Invalid action '{action}'. Allowed actions: {', '.join(self.ALLOWED_ACTIONS)}.",
                    "data": {},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not str(product_id or "").isdigit():
            return Response(
                {
                    "status": False,
                    "code": "validation_error",
                    "platform": adapter.key,
                    "platform_label": adapter.label,
                    "action": action,
                    "message": "A valid product_id is required.",
                    "data": {},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        product = (
            Product.objects.select_related("category")
            .prefetch_related("images", "variants")
            .filter(id=int(product_id))
            .first()
        )
        if not product:
            return Response(
                {
                    "status": False,
                    "code": "not_found",
                    "platform": adapter.key,
                    "platform_label": adapter.label,
                    "action": action,
                    "message": f"Product #{product_id} not found.",
                    "data": {},
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            snapshot = _product_sync_snapshot(request, product)
            payload, http_status = adapter.execute(action, snapshot, request)
            return Response(payload, status=http_status)
        except Exception as exc:
            return Response(
                {
                    "status": False,
                    "code": "server_error",
                    "platform": adapter.key,
                    "platform_label": adapter.label,
                    "action": action,
                    "message": safe_error_message(exc),
                    "data": {},
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )