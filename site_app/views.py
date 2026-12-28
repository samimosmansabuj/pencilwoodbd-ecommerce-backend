from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from django.shortcuts import redirect, render, get_object_or_404
from django.http import JsonResponse
from django.views import View
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.files.base import ContentFile
from django.db import transaction
from product.models import ProductVideo, Category
from site_app.models import ShowcaseMedia, HomeSection, About_WhyChooseUs

import io
import json as pyjson
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Sum, F, Value, DecimalField
from django.db.models.functions import Coalesce, TruncDate
from django.conf import settings

from pencilwoodbd.extra_module import resize_to_fixed, parse_int, parse_delivery_charge_payload
from pencilwoodbd.choices import USER_TYPE, STATUS, DELIVERY_COUNT_MODE, DELIVERY_ORDER_WISE_SOURCE

from .bd_districts import BD_DISTRICTS, SYSTEM_DEFAULT_DELIVERY_CHARGE
from .models import (
    BusinessPad, HomeSlider, SiteDeliveryChargeConfig, FooterTagLink, SocialLink, NavMenuLink,
    NewsFeed, Todo, Reminder, MaintenanceCost, DailyProfit, InvoiceColorConfig,
    AboutUs, ContactInformation, RefundPolicy, TermsAndCondition, PrivacyPolicy,
)
from authentication.models import CustomUser
from order.models import Order, OrderRequest
from order.views import OrderDetailView, OrderRequestDetailView

class ShowcaseMediaView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        items = ShowcaseMedia.objects.select_related("product_video", "product_video__product").order_by("sort_order", "-id")
        product_videos = ProductVideo.objects.select_related("product").order_by("-id")[:200]

        context = {
            "items": items,
            "product_videos": product_videos,
        }

        if request.htmx:
            return render(request, "db_showcase/partial/partial_showcase_list.html", context)

        return render(request, "db_showcase/showcase_list.html", context)

    def post(self, request):
        try:
            with transaction.atomic():
                data = request.POST
                item_id = data.get("item_id")

                title = data.get("title", "").strip()
                subtitle = data.get("subtitle", "").strip()
                media_type = data.get("media_type", "").strip()
                sort_order = data.get("sort_order") or 0

                if not title:
                    return JsonResponse({"status": False, "message": "Title is required"}, status=HTTPStatus.BAD_REQUEST)

                valid_types = [c[0] for c in ShowcaseMedia.MediaType.choices]
                if media_type not in valid_types:
                    return JsonResponse({"status": False, "message": "Invalid media type"}, status=HTTPStatus.BAD_REQUEST)

                image = request.FILES.get("image")
                video_file = request.FILES.get("video_file")
                video_url = data.get("video_url", "").strip()
                poster_image = request.FILES.get("poster_image")
                product_video_id = data.get("product_video_id") or None

                if media_type == ShowcaseMedia.MediaType.IMAGE and not image and not item_id:
                    return JsonResponse({"status": False, "message": "Image is required for Image type"}, status=HTTPStatus.BAD_REQUEST)
                if media_type == ShowcaseMedia.MediaType.UPLOADED_VIDEO and not video_file and not item_id:
                    return JsonResponse({"status": False, "message": "Video file is required for Uploaded Video type"}, status=HTTPStatus.BAD_REQUEST)
                if media_type == ShowcaseMedia.MediaType.EXTERNAL_LINK and not video_url and not item_id:
                    return JsonResponse({"status": False, "message": "Video link is required for External Link type"}, status=HTTPStatus.BAD_REQUEST)
                if media_type == ShowcaseMedia.MediaType.PRODUCT_VIDEO and not product_video_id and not item_id:
                    return JsonResponse({"status": False, "message": "Please select a product video"}, status=HTTPStatus.BAD_REQUEST)

                if item_id:
                    item = get_object_or_404(ShowcaseMedia, id=item_id)
                else:
                    item = ShowcaseMedia()

                item.title = title
                item.subtitle = subtitle or None
                item.media_type = media_type
                item.sort_order = int(sort_order) if str(sort_order).isdigit() else 0

                if image:
                    item.image = image
                if video_file:
                    item.video_file = video_file
                if video_url:
                    item.video_url = video_url
                if poster_image:
                    item.poster_image = poster_image
                if product_video_id:
                    item.product_video_id = int(product_video_id)

                item.save()

                msg = "Item updated successfully" if item_id else "Item added successfully"
                return JsonResponse({"status": True, "message": msg}, status=HTTPStatus.OK if item_id else HTTPStatus.CREATED)

        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def get_showcase_item(request, id):
    try:
        item = get_object_or_404(ShowcaseMedia, id=id)
        return JsonResponse({
            "status": True,
            "item": {
                "id": item.id,
                "title": item.title,
                "subtitle": item.subtitle or "",
                "media_type": item.media_type,
                "image": item.image.url if item.image else None,
                "video_file": item.video_file.url if item.video_file else None,
                "video_url": item.video_url or "",
                "poster_image": item.poster_image.url if item.poster_image else None,
                "product_video_id": item.product_video_id,
                "sort_order": item.sort_order,
                "is_active": item.is_active,
            },
        }, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def delete_showcase_item(request, id):
    if request.method == "DELETE":
        try:
            item = get_object_or_404(ShowcaseMedia, id=id)
            item.delete()
            return JsonResponse({"status": True, "message": "Item deleted successfully"}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def toggle_showcase_active(request, id):
    if request.method != "POST":
        return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)
    try:
        item = get_object_or_404(ShowcaseMedia, id=id)
        item.is_active = request.POST.get("is_active") == "true"
        item.save(update_fields=["is_active"])
        return JsonResponse({"status": True, "message": "Status updated", "is_active": item.is_active}, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    


# HOME SECTION (Section-level ON/OFF switch for homepage blocks)
class HomeSectionManagementView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        items = HomeSection.objects.select_related("category", "category__parent").all()
        categories = Category.objects.all().order_by("sort_order", "name")
        categories_json = [
            {"id": c.id, "name": c.name, "parent_id": c.parent_id}
            for c in categories
        ]
        context = {"items": items, "categories": categories, "categories_json": categories_json}

        if request.htmx:
            return render(request, "db_home_sections/partial/partial_home_section_list.html", context)

        return render(request, "db_home_sections/home_section_list.html", context)

    def post(self, request):
        try:
            data = request.POST
            item_id = data.get("item_id")

            section_key = data.get("section_key", "").strip()
            admin_label = data.get("admin_label", "").strip()
            section_type = data.get("section_type", "custom").strip()
            content_type = data.get("content_type", "banner").strip()
            design_style = data.get("design_style", "").strip()
            category_id = data.get("category", "").strip()
            item_limit = data.get("item_limit", "").strip()
            heading = data.get("heading", "").strip()
            subheading = data.get("subheading", "").strip()
            body_html = data.get("body_html", "").strip()
            button_text = data.get("button_text", "").strip()
            button_url = data.get("button_url", "").strip()
            size = data.get("size", "normal").strip()
            min_height_px = data.get("min_height_px", "").strip()
            sort_order = data.get("sort_order") or 0
            is_active = data.get("is_active") == "on"
            image = request.FILES.get("image")

            if not admin_label:
                return JsonResponse({"status": False, "message": "Admin label is required"}, status=HTTPStatus.BAD_REQUEST)

            content_type = content_type if content_type in ("banner", "product") else "banner"

            if content_type == "product":
                if design_style not in ("product_grid", "product_slider", "category_tiles", "tabbed_products", "bestseller_strip", "banner_product_combo"):
                    return JsonResponse({"status": False, "message": "Please select a design style"}, status=HTTPStatus.BAD_REQUEST)
                if not category_id:
                    return JsonResponse({"status": False, "message": "Please select a category or sub-category"}, status=HTTPStatus.BAD_REQUEST)

            if item_id:
                item = get_object_or_404(HomeSection, id=item_id)
            else:
                if not section_key:
                    return JsonResponse({"status": False, "message": "Section key is required"}, status=HTTPStatus.BAD_REQUEST)
                if HomeSection.objects.filter(section_key=section_key).exists():
                    return JsonResponse({"status": False, "message": "This section key already exists"}, status=HTTPStatus.BAD_REQUEST)
                item = HomeSection()
                item.section_key = section_key

            item.admin_label = admin_label
            item.section_type = section_type if section_type in ("builtin", "custom") else "custom"
            item.content_type = content_type

            if content_type == "product":
                item.design_style = design_style
                item.category_id = int(category_id) if category_id.isdigit() else None
                item.item_limit = int(item_limit) if item_limit.isdigit() and int(item_limit) > 0 else 10
                item.badge_text = data.get("badge_text", "").strip() or None
                item.heading = heading or None
                item.subheading = subheading or None
                if design_style == "banner_product_combo":
                    item.body_html = body_html or None
                    item.button_text = button_text or None
                    item.button_url = button_url or None
                    if image:
                        item.image = image
                else:
                    item.body_html = None
                    item.button_text = None
                    item.button_url = None
            else:
                item.design_style = None
                item.category = None
                item.item_limit = 10
                item.badge_text = None
                item.heading = heading or None
                item.subheading = subheading or None
                item.body_html = body_html or None
                item.button_text = button_text or None
                item.button_url = button_url or None
                if image:
                    item.image = image

            item.size = size if size in ("compact", "normal", "spacious") else "normal"
            item.min_height_px = int(min_height_px) if min_height_px.isdigit() else None
            item.sort_order = int(sort_order) if str(sort_order).isdigit() else 0
            item.is_active = is_active

            # ---- Text Styling (Heading + Subheading toolbars) ----
            def _hex(value):
                value = (value or "").strip()
                return value if value.startswith("#") and len(value) in (4, 7, 9) else ""

            for prefix in ("heading", "subheading"):
                size = data.get(f"{prefix}_font_size", "").strip()
                opacity = data.get(f"{prefix}_bg_opacity", "").strip()
                weight = data.get(f"{prefix}_weight", "").strip()
                italic = data.get(f"{prefix}_italic", "").strip()
                align = data.get(f"{prefix}_align", "").strip()
                setattr(item, f"{prefix}_font_family", data.get(f"{prefix}_font_family", "").strip()[:100])
                setattr(item, f"{prefix}_font_size", int(size) if size.isdigit() else None)
                setattr(item, f"{prefix}_weight", weight if weight in ("bold", "normal") else "")
                setattr(item, f"{prefix}_italic", italic if italic in ("italic", "normal") else "")
                setattr(item, f"{prefix}_align", align if align in ("left", "center", "right") else "")
                setattr(item, f"{prefix}_color", _hex(data.get(f"{prefix}_color")))
                setattr(item, f"{prefix}_bg_color", _hex(data.get(f"{prefix}_bg_color")))
                setattr(item, f"{prefix}_bg_opacity", max(0, min(100, int(opacity))) if opacity.isdigit() else 100)
            item.save()

            msg = "Section updated successfully" if item_id else "Section added successfully"
            return JsonResponse({"status": True, "message": msg}, status=HTTPStatus.OK if item_id else HTTPStatus.CREATED)

        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def get_home_section(request, id):
    try:
        item = get_object_or_404(HomeSection, id=id)
        return JsonResponse({
            "status": True,
            "item": {
                "id": item.id,
                "section_key": item.section_key,
                "admin_label": item.admin_label,
                "section_type": item.section_type,
                "content_type": item.content_type,
                "design_style": item.design_style or "",
                "category_id": item.category_id or "",
                "item_limit": item.item_limit,
                "badge_text": item.badge_text or "",
                "text_style": pyjson.loads(item.text_style_json),
                "heading": item.heading or "",
                "subheading": item.subheading or "",
                "body_html": item.body_html or "",
                "image": item.image.url if item.image else None,
                "button_text": item.button_text or "",
                "button_url": item.button_url or "",
                "size": item.size,
                "min_height_px": item.min_height_px or "",
                "sort_order": item.sort_order,
                "is_active": item.is_active,
            },
        }, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def delete_home_section(request, id):
    if request.method == "DELETE":
        try:
            item = get_object_or_404(HomeSection, id=id)
            if item.section_type == "builtin":
                return JsonResponse({"status": False, "message": "Built-in sections cannot be deleted, only turned off."}, status=HTTPStatus.BAD_REQUEST)
            item.delete()
            return JsonResponse({"status": True, "message": "Section deleted successfully"}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def toggle_home_section_active(request, id):
    if request.method != "POST":
        return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)
    try:
        item = get_object_or_404(HomeSection, id=id)
        item.is_active = request.POST.get("is_active") == "true"
        item.save(update_fields=["is_active"])
        return JsonResponse({"status": True, "message": "Status updated", "is_active": item.is_active}, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


# WHY CHOOSE US CARDS (content inside the "Why Choose Pencilwood" section)
class WhyChooseUsManagementView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        items = About_WhyChooseUs.objects.all()
        context = {"items": items}

        if request.htmx:
            return render(request, "db_home_sections/partial/partial_why_choose_list.html", context)

        return render(request, "db_home_sections/why_choose_list.html", context)

    def post(self, request):
        try:
            data = request.POST
            item_id = data.get("item_id")

            title = data.get("title", "").strip()
            description = data.get("description", "").strip()
            icon = data.get("icon", "").strip()
            sort_order = data.get("sort_order") or 0
            is_active = data.get("is_active") == "on"

            if not title:
                return JsonResponse({"status": False, "message": "Title is required"}, status=HTTPStatus.BAD_REQUEST)

            if item_id:
                item = get_object_or_404(About_WhyChooseUs, id=item_id)
            else:
                item = About_WhyChooseUs()

            item.title = title
            item.description = description or None
            item.icon = icon or None
            item.sort_order = int(sort_order) if str(sort_order).isdigit() else 0
            item.is_active = is_active
            item.save()

            msg = "Card updated successfully" if item_id else "Card added successfully"
            return JsonResponse({"status": True, "message": msg}, status=HTTPStatus.OK if item_id else HTTPStatus.CREATED)

        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def get_why_choose_item(request, id):
    try:
        item = get_object_or_404(About_WhyChooseUs, id=id)
        return JsonResponse({
            "status": True,
            "item": {
                "id": item.id,
                "title": item.title,
                "description": item.description or "",
                "icon": item.icon or "",
                "sort_order": item.sort_order,
                "is_active": item.is_active,
            },
        }, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def delete_why_choose_item(request, id):
    if request.method == "DELETE":
        try:
            item = get_object_or_404(About_WhyChooseUs, id=id)
            item.delete()
            return JsonResponse({"status": True, "message": "Card deleted successfully"}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def toggle_why_choose_active(request, id):
    if request.method != "POST":
        return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)
    try:
        item = get_object_or_404(About_WhyChooseUs, id=id)
        item.is_active = request.POST.get("is_active") == "true"
        item.save(update_fields=["is_active"])
        return JsonResponse({"status": True, "message": "Status updated", "is_active": item.is_active}, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)

# Dashboard (staff/admin) site-settings views

HERO_SLIDER_LIMIT = getattr(settings, "HERO_SLIDER_MAX_ACTIVE", 5)


class SliderView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        # Manual sliders + product-linked sliders, all in ONE list
        sliders = HomeSlider.objects.select_related("product").order_by("-id")
        active_count = sliders.filter(is_active=True).count()

        context = {
            "sliders": sliders,
            "active_count": active_count,
            "max_active": HERO_SLIDER_LIMIT,
            "limit_reached": active_count >= HERO_SLIDER_LIMIT,
        }

        if request.htmx:
            return render(request, "db_slider/partial/partial_slider_list.html", context)

        return render(request, "db_slider/slider_list.html", context)

    def post(self, request):
        try:
            with transaction.atomic():
                data = request.POST
                slider_id = data.get("slider_id")

                title = data.get("title", "").strip()
                url = data.get("url", "").strip()
                button_name = data.get("button_name", "").strip()
                image = request.FILES.get("image")

                if not title:
                    return JsonResponse({"status": False, "message": "Slider name is required"}, status=HTTPStatus.BAD_REQUEST)

                if slider_id:
                    slider = get_object_or_404(HomeSlider, id=slider_id, product__isnull=True)
                    slider.title = title
                    slider.url = url or None
                    slider.button_name = button_name or None
                    if image:  # only one image per slider — new upload auto-replaces old
                        slider.image = resize_to_fixed(image, settings.HERO_SLIDER_SIZE)
                    slider.save()
                    return JsonResponse({"status": True, "message": "Slider updated successfully"}, status=HTTPStatus.OK)

                if not image:
                    return JsonResponse({"status": False, "message": "Slider image is required"}, status=HTTPStatus.BAD_REQUEST)

                HomeSlider.objects.create(
                    title=title,
                    url=url or None,
                    button_name=button_name or None,
                    image=resize_to_fixed(image, settings.HERO_SLIDER_SIZE),
                    is_active=False,  # admin must explicitly activate
                )
                return JsonResponse({"status": True, "message": "Slider added successfully"}, status=HTTPStatus.CREATED)

        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def get_slider(request, id):
    try:
        slider = get_object_or_404(HomeSlider, id=id)
        return JsonResponse({
            "status": True,
            "slider": {
                "id": slider.id,
                "title": slider.title,
                "url": slider.url,
                "button_name": slider.button_name,
                "image": slider.image.url if slider.image else None,
                "is_product": slider.product_id is not None,
            },
        }, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def delete_slider(request, id):
    if request.method == "DELETE":
        try:
            slider = get_object_or_404(HomeSlider, id=id, product__isnull=True)  # can't delete product-linked ones from here
            slider.delete()
            return JsonResponse({"status": True, "message": "Slider deleted successfully"}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def toggle_slider_active(request, id):
    if request.method != "POST":
        return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)

    try:
        slider = get_object_or_404(HomeSlider, id=id)
        want_active = request.POST.get("is_active") == "true"

        if want_active and not slider.is_active:
            active_count = HomeSlider.objects.filter(is_active=True).count()
            if active_count >= HERO_SLIDER_LIMIT:
                return JsonResponse({
                    "status": False,
                    "message": f"You can only have {HERO_SLIDER_LIMIT} active sliders at a time. Turn one off first."
                }, status=HTTPStatus.BAD_REQUEST)

        slider.is_active = want_active
        slider.save(update_fields=["is_active"])

        new_active_count = HomeSlider.objects.filter(is_active=True).count()

        return JsonResponse({
            "status": True,
            "message": "Slider status updated",
            "is_active": slider.is_active,
            "active_count": new_active_count,
            "limit_reached": new_active_count >= HERO_SLIDER_LIMIT,
        }, status=HTTPStatus.OK)

    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    
# ------------------Product--------


def delivery_rule_context(config):
    return {
        "delivery_count_mode": config.count_mode,
        "delivery_order_wise_source": config.order_wise_amount_source,
    }


class DeliveryChargeSettingsView(LoginRequiredMixin, View):
    login_url = "admin_login"
 
    def _can_manage(self, request):
        return request.user.user_type in [USER_TYPE.ADMIN, USER_TYPE.SUPER_ADMIN]
 
    def get(self, request):
        config = SiteDeliveryChargeConfig.get_solo()
 
        context = {
            "bd_districts": BD_DISTRICTS,
            "existing_delivery_charge_json": pyjson.dumps(config.area_and_charge or {}),
            "system_default_charge": SYSTEM_DEFAULT_DELIVERY_CHARGE,
            **delivery_rule_context(config),
        }
 
        return render(request, "db_settings/delivery_charge_settings.html", context)
 
    def post(self, request):
        if not self._can_manage(request):
            messages.error(request, "You don't have permission to change global delivery charges.")
            return redirect("delivery_charge_settings")
 
        area_and_charge, has_charge, _delivery_charge_cost = parse_delivery_charge_payload(request)

        config = SiteDeliveryChargeConfig.get_solo()
        count_mode = request.POST.get("count_mode")
        source = request.POST.get("order_wise_amount_source")
        if count_mode is not None and count_mode not in DELIVERY_COUNT_MODE.values:
            messages.error(request, "Please choose how delivery charge should be counted.")
            return redirect("delivery_charge_settings")
        if source is not None and source not in DELIVERY_ORDER_WISE_SOURCE.values:
            messages.error(request, "Please choose which charge the order should use.")
            return redirect("delivery_charge_settings")
        if count_mode is not None:
            config.count_mode = count_mode
        if source is not None:
            config.order_wise_amount_source = source

        config.area_and_charge = area_and_charge or {}
        config.save()
 
        messages.success(request, "Global delivery charge settings updated successfully.")
        return redirect("delivery_charge_settings")

# ------------------Attribute--------


class FooterLinkManagementView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        links = FooterTagLink.objects.all()
        context = {"links": links}

        if request.htmx:
            return render(request, "db_settings/partial/partial_footer_link_list.html", context)

        return render(request, "db_settings/footer_links.html", context)

    def post(self, request):
        try:
            data = request.POST
            link_id = data.get("link_id")

            name = data.get("name", "").strip()
            url = data.get("url", "").strip()
            sort_order = parse_int(data.get("sort_order"), 0)
            is_active = data.get("is_active") == "on"

            if not name:
                return JsonResponse({"status": False, "message": "Name is required"}, status=HTTPStatus.BAD_REQUEST)

            if link_id:
                link = get_object_or_404(FooterTagLink, id=link_id)
                link.name = name
                link.url = url or None
                link.sort_order = sort_order
                link.is_active = is_active
                link.save()
                return JsonResponse({"status": True, "message": "Footer link updated successfully"}, status=HTTPStatus.OK)

            FooterTagLink.objects.create(
                name=name, url=url or None, sort_order=sort_order, is_active=is_active,
            )
            return JsonResponse({"status": True, "message": "Footer link added successfully"}, status=HTTPStatus.CREATED)

        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def delete_footer_link(request, id):
    if request.method == "DELETE":
        try:
            link = get_object_or_404(FooterTagLink, id=id)
            link.delete()
            return JsonResponse({"status": True, "message": "Footer link deleted successfully"}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def toggle_footer_link_active(request, id):
    if request.method != "POST":
        return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)
    try:
        link = get_object_or_404(FooterTagLink, id=id)
        link.is_active = request.POST.get("is_active") == "true"
        link.save(update_fields=["is_active"])
        return JsonResponse({"status": True, "message": "Footer link status updated", "is_active": link.is_active}, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


# ------------------Site Content: Social Links--------


class SocialLinkManagementView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        links = SocialLink.objects.all()
        context = {"links": links}

        if request.htmx:
            return render(request, "db_settings/partial/partial_social_link_list.html", context)

        return render(request, "db_settings/social_links.html", context)

    def post(self, request):
        try:
            data = request.POST
            link_id = data.get("link_id")

            name = data.get("name", "").strip()
            icon = data.get("icon", "").strip()
            url = data.get("url", "").strip()
            sort_order = parse_int(data.get("sort_order"), 0)
            is_active = data.get("is_active") == "on"

            if not name:
                return JsonResponse({"status": False, "message": "Name is required"}, status=HTTPStatus.BAD_REQUEST)

            if link_id:
                link = get_object_or_404(SocialLink, id=link_id)
                link.name = name
                link.icon = icon or None
                link.url = url or None
                link.sort_order = sort_order
                link.is_active = is_active
                link.save()
                return JsonResponse({"status": True, "message": "Social link updated successfully"}, status=HTTPStatus.OK)

            SocialLink.objects.create(
                name=name, icon=icon or None, url=url or None,
                sort_order=sort_order, is_active=is_active,
            )
            return JsonResponse({"status": True, "message": "Social link added successfully"}, status=HTTPStatus.CREATED)

        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def delete_social_link(request, id):
    if request.method == "DELETE":
        try:
            link = get_object_or_404(SocialLink, id=id)
            link.delete()
            return JsonResponse({"status": True, "message": "Social link deleted successfully"}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def toggle_social_link_active(request, id):
    if request.method != "POST":
        return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)
    try:
        link = get_object_or_404(SocialLink, id=id)
        link.is_active = request.POST.get("is_active") == "true"
        link.save(update_fields=["is_active"])
        return JsonResponse({"status": True, "message": "Social link status updated", "is_active": link.is_active}, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


# ------------------Site Content: Navbar / Subnav Menu Links--------


class NavMenuManagementView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        links = NavMenuLink.objects.all()
        context = {"links": links}

        if request.htmx:
            return render(request, "db_settings/partial/partial_nav_menu_list.html", context)

        return render(request, "db_settings/nav_menu.html", context)

    def post(self, request):
        try:
            data = request.POST
            link_id = data.get("link_id")

            name = data.get("name", "").strip()
            url = data.get("url", "").strip()
            sort_order = parse_int(data.get("sort_order"), 0)
            open_new_tab = data.get("open_new_tab") == "on"
            is_active = data.get("is_active") == "on"

            if not name:
                return JsonResponse({"status": False, "message": "Name is required"}, status=HTTPStatus.BAD_REQUEST)

            if link_id:
                link = get_object_or_404(NavMenuLink, id=link_id)
                link.name = name
                link.url = url or "#"
                link.sort_order = sort_order
                link.open_new_tab = open_new_tab
                link.is_active = is_active
                link.save()
                return JsonResponse({"status": True, "message": "Menu link updated successfully"}, status=HTTPStatus.OK)

            NavMenuLink.objects.create(
                name=name, url=url or "#", sort_order=sort_order,
                open_new_tab=open_new_tab, is_active=is_active,
            )
            return JsonResponse({"status": True, "message": "Menu link added successfully"}, status=HTTPStatus.CREATED)

        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def delete_nav_menu_link(request, id):
    if request.method == "DELETE":
        try:
            link = get_object_or_404(NavMenuLink, id=id)
            link.delete()
            return JsonResponse({"status": True, "message": "Menu link deleted successfully"}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def toggle_nav_menu_link_active(request, id):
    if request.method != "POST":
        return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)
    try:
        link = get_object_or_404(NavMenuLink, id=id)
        link.is_active = request.POST.get("is_active") == "true"
        link.save(update_fields=["is_active"])
        return JsonResponse({"status": True, "message": "Menu link status updated", "is_active": link.is_active}, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


# ------------------Site Content: News Feed (Top Bar Ticker)--------


class NewsFeedManagementView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def get(self, request):
        items = NewsFeed.objects.all()
        context = {"items": items}

        if request.htmx:
            return render(request, "db_settings/partial/partial_news_feed_list.html", context)

        return render(request, "db_settings/news_feed.html", context)

    def post(self, request):
        try:
            data = request.POST
            item_id = data.get("item_id")

            news = data.get("news", "").strip()
            url = data.get("url", "").strip()
            sort_order = parse_int(data.get("sort_order"), 0)
            is_active = data.get("is_active") == "on"

            if not news:
                return JsonResponse({"status": False, "message": "News text is required"}, status=HTTPStatus.BAD_REQUEST)

            if item_id:
                item = get_object_or_404(NewsFeed, id=item_id)
                item.news = news
                item.url = url or None
                item.sort_order = sort_order
                item.is_active = is_active
                item.save()
                return JsonResponse({"status": True, "message": "News feed item updated successfully"}, status=HTTPStatus.OK)

            NewsFeed.objects.create(
                news=news, url=url or None, sort_order=sort_order, is_active=is_active,
            )
            return JsonResponse({"status": True, "message": "News feed item added successfully"}, status=HTTPStatus.CREATED)

        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def delete_news_feed(request, id):
    if request.method == "DELETE":
        try:
            item = get_object_or_404(NewsFeed, id=id)
            item.delete()
            return JsonResponse({"status": True, "message": "News feed item deleted successfully"}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)


@login_required(login_url="admin_login")
def toggle_news_feed_active(request, id):
    if request.method != "POST":
        return JsonResponse({"status": False, "message": "Invalid request"}, status=HTTPStatus.BAD_REQUEST)
    try:
        item = get_object_or_404(NewsFeed, id=id)
        item.is_active = request.POST.get("is_active") == "true"
        item.save(update_fields=["is_active"])
        return JsonResponse({"status": True, "message": "News feed status updated", "is_active": item.is_active}, status=HTTPStatus.OK)
    except Exception as e:
        return JsonResponse({"status": False, "message": str(e)}, status=HTTPStatus.BAD_REQUEST)



STAFF_TYPES = ['staff', 'admin', 'super_admin']


# ----------------- TODO -----------------


class TodoListView(LoginRequiredMixin, View):
    login_url = "admin_login"
    template_name = "db_todo/todo_list.html"

    def get(self, request):
        todos = Todo.objects.select_related('assigned_to', 'created_by').all()
        priority = request.GET.get('priority')
        if priority:
            todos = todos.filter(priority=priority)
        status = request.GET.get('status')
        if status == 'complete':
            todos = todos.filter(is_complete=True)
        elif status == 'pending':
            todos = todos.filter(is_complete=False)
        search = request.GET.get('search')
        if search:
            todos = todos.filter(title__icontains=search)
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')
        if start_date:
            todos = todos.filter(due_date__gte=start_date)
        if end_date:
            todos = todos.filter(due_date__lte=end_date)

        context = {
            "todos": todos,
            "staff_list": CustomUser.objects.filter(user_type__in=STAFF_TYPES),
            "priority_choices": Todo.Priority.choices,
        }
        if request.htmx:
            return render(request, "db_todo/partial/partial_todo_list.html", context)
        return render(request, self.template_name, context)


class TodoCreateUpdateView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk=None):
        todo = get_object_or_404(Todo, pk=pk) if pk else Todo()
        todo.title = request.POST.get('title')
        todo.description = request.POST.get('description')
        todo.priority = request.POST.get('priority', Todo.Priority.MEDIUM)
        todo.due_date = request.POST.get('due_date') or None
        todo.due_time = (request.POST.get('due_time') or None) if todo.due_date else None
        todo.assigned_to_id = request.POST.get('assigned_to') or None
        if not pk:
            todo.created_by = request.user
        todo.save()
        messages.success(request, "Todo saved successfully.")
        return self._list_response(request)

    def _list_response(self, request):
        if request.htmx:
            todos = Todo.objects.select_related('assigned_to', 'created_by').all()
            return render(request, "db_todo/partial/partial_todo_list.html", {
                "todos": todos,
                "staff_list": CustomUser.objects.filter(user_type__in=STAFF_TYPES),
                "priority_choices": Todo.Priority.choices,
            })
        return redirect('todo_list')


class TodoToggleCompleteView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        todo = get_object_or_404(Todo, pk=pk)
        todo.is_complete = not todo.is_complete
        todo.save(update_fields=['is_complete'])
        return TodoCreateUpdateView()._list_response(request)


class TodoDeleteView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        get_object_or_404(Todo, pk=pk).delete()
        messages.success(request, "Todo deleted.")
        return TodoCreateUpdateView()._list_response(request)


# ----------------- REMINDER -----------------


class ReminderListView(LoginRequiredMixin, View):
    login_url = "admin_login"
    template_name = "db_reminder/reminder_list.html"

    def get(self, request):
        reminders = Reminder.objects.select_related('order', 'order_request', 'assigned_to').all()
        status = request.GET.get('status')
        if status == 'complete':
            reminders = reminders.filter(is_complete=True)
        elif status == 'pending':
            reminders = reminders.filter(is_complete=False)
        assigned_to = request.GET.get('assigned_to')
        if assigned_to:
            reminders = reminders.filter(assigned_to_id=assigned_to)

        context = {
            "reminders": reminders,
            "staff_list": CustomUser.objects.filter(user_type__in=STAFF_TYPES),
        }
        if request.htmx:
            return render(request, "db_reminder/partial/partial_reminder_list.html", context)
        return render(request, self.template_name, context)


class ReminderCreateView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request):
        reminder = Reminder()
        order_id = request.POST.get('order_id')
        order_request_id = request.POST.get('order_request_id')
        if order_id:
            reminder.order = get_object_or_404(Order, pk=order_id)
        if order_request_id:
            reminder.order_request = get_object_or_404(OrderRequest, pk=order_request_id)
        reminder.note = request.POST.get('note')
        reminder.remind_date = request.POST.get('remind_date')
        reminder.remind_time = request.POST.get('remind_time')
        reminder.assigned_to_id = request.POST.get('assigned_to') or None
        reminder.created_by = request.user
        reminder.save()
        messages.success(request, "Reminder added.")

        if order_id:
            return OrderDetailView().get(request, id=order_id)
        if order_request_id:
            return OrderRequestDetailView().get(request, id=order_request_id)
        return redirect('reminder_list')


class ReminderToggleCompleteView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        reminder = get_object_or_404(Reminder, pk=pk)
        reminder.is_complete = not reminder.is_complete
        reminder.save(update_fields=['is_complete'])
        return self._list_response(request)

    def _list_response(self, request):
        if request.htmx:
            reminders = Reminder.objects.select_related('order', 'order_request', 'assigned_to').all()
            return render(request, "db_reminder/partial/partial_reminder_list.html", {
                "reminders": reminders,
                "staff_list": CustomUser.objects.filter(user_type__in=STAFF_TYPES),
            })
        return redirect('reminder_list')


class ReminderDeleteView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        get_object_or_404(Reminder, pk=pk).delete()
        messages.success(request, "Reminder deleted.")
        return ReminderToggleCompleteView()._list_response(request)


# ----------------- FINANCE -----------------


class MaintenanceCostListView(LoginRequiredMixin, View):
    login_url = "admin_login"
    template_name = "db_finance/maintenance_cost_list.html"

    def get(self, request):
        costs = MaintenanceCost.objects.select_related('created_by').all()
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')
        if start_date:
            costs = costs.filter(date__gte=start_date)
        if end_date:
            costs = costs.filter(date__lte=end_date)
        search = request.GET.get('search')
        if search:
            costs = costs.filter(name__icontains=search)

        context = {
            "costs": costs,
            "category_choices": MaintenanceCost.Category.choices,
            "payment_method_choices": MaintenanceCost.PaymentMethod.choices,
        }
        if request.htmx:
            return render(request, "db_finance/partial/partial_maintenance_cost_list.html", context)
        return render(request, self.template_name, context)


class MaintenanceCostCreateUpdateView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk=None):
        cost = get_object_or_404(MaintenanceCost, pk=pk) if pk else MaintenanceCost()
        cost.name = request.POST.get('name')
        cost.amount = request.POST.get('amount')
        cost.date = request.POST.get('date')
        cost.category = request.POST.get('category') or MaintenanceCost.Category.OTHERS
        cost.vendor_name = request.POST.get('vendor_name') or None
        cost.payment_method = request.POST.get('payment_method') or None
        cost.reference_number = request.POST.get('reference_number') or None
        cost.note = request.POST.get('note')
        if not pk:
            cost.created_by = request.user
        cost.save()  # signal auto-links to that day's DailyProfit
        messages.success(request, "Maintenance cost saved.")
        return self._list_response(request)

    def _list_response(self, request):
        if request.htmx:
            costs = MaintenanceCost.objects.select_related('created_by').all()
            return render(request, "db_finance/partial/partial_maintenance_cost_list.html", {
                "costs": costs,
                "category_choices": MaintenanceCost.Category.choices,
                "payment_method_choices": MaintenanceCost.PaymentMethod.choices,
            })
        return redirect('maintenance_cost_list')


class MaintenanceCostDeleteView(LoginRequiredMixin, View):
    login_url = "admin_login"

    def post(self, request, pk):
        get_object_or_404(MaintenanceCost, pk=pk).delete()
        messages.success(request, "Maintenance cost deleted.")
        return MaintenanceCostCreateUpdateView()._list_response(request)


class DailyProfitListView(LoginRequiredMixin, View):
    login_url = "admin_login"
    template_name = "db_finance/daily_profit_list.html"

    def get(self, request):
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')

        # ---- Booked Revenue: by order creation date ----
        booked_qs = Order.objects.all()
        if start_date:
            booked_qs = booked_qs.filter(created_at__date__gte=start_date)
        if end_date:
            booked_qs = booked_qs.filter(created_at__date__lte=end_date)

        booked_rows = (
            booked_qs
            .annotate(order_date=TruncDate('created_at'))
            .values('order_date')
            .annotate(
                booked_revenue=Coalesce(
                    Sum(F('order_items__discount_price') * F('order_items__quantity') + F('shipping_total')),
                    Value(0), output_field=DecimalField(max_digits=12, decimal_places=2)
                )
            )
        )
        booked_map = {row['order_date']: row['booked_revenue'] for row in booked_rows}

        # ---- Realized Revenue: by delivered_at date (actual cash) ----
        realized_qs = Order.objects.filter(status=STATUS.DELIVERED, delivered_at__isnull=False)
        if start_date:
            realized_qs = realized_qs.filter(delivered_at__date__gte=start_date)
        if end_date:
            realized_qs = realized_qs.filter(delivered_at__date__lte=end_date)

        realized_rows = (
            realized_qs
            .annotate(delivered_date=TruncDate('delivered_at'))
            .values('delivered_date')
            .annotate(
                realized_revenue=Coalesce(
                    Sum(F('order_items__discount_price') * F('order_items__quantity') + F('shipping_total')),
                    Value(0), output_field=DecimalField(max_digits=12, decimal_places=2)
                )
            )
        )
        realized_map = {row['delivered_date']: row['realized_revenue'] for row in realized_rows}

        # ---- Expense: from Maintenance Cost via DailyProfit ----
        daily_profit_qs = DailyProfit.objects.prefetch_related('costs').all()
        if start_date:
            daily_profit_qs = daily_profit_qs.filter(date__gte=start_date)
        if end_date:
            daily_profit_qs = daily_profit_qs.filter(date__lte=end_date)

        cost_map = {}
        cost_count_map = {}
        for dp in daily_profit_qs:
            cost_map[dp.date] = dp.total_cost()
            cost_count_map[dp.date] = dp.costs.count()

        # ---- Merge into one row per date ----
        all_dates = sorted(
            set(booked_map.keys()) | set(realized_map.keys()) | set(cost_map.keys()),
            reverse=True
        )

        rows = []
        for d in all_dates:
            booked = booked_map.get(d) or 0
            realized = realized_map.get(d) or 0
            expense = cost_map.get(d) or 0
            rows.append({
                "date": d,
                "booked_revenue": booked,
                "realized_revenue": realized,
                "expense": expense,
                "expense_items": cost_count_map.get(d, 0),
                "profit": realized - expense,
            })

        per_page = parse_int(request.GET.get("per_page"), 30)
        paginator = Paginator(rows, per_page)
        page_obj = paginator.get_page(request.GET.get('page', 1))

        context = {
            "rows": page_obj,
            "paginator": paginator,
            "per_page": per_page,
            "start_date": start_date or "",
            "end_date": end_date or "",
        }

        return render(request, self.template_name, context)
# ----------------- INVOICE COLOR CONFIG -----------------


class InvoiceColorSettingsView(LoginRequiredMixin, View):
    login_url = "admin_login"
    template_name = "db_settings/invoice_color_settings.html"

    def get(self, request):
        return render(request, self.template_name, {"config": InvoiceColorConfig.get_config()})

    def post(self, request):
        config = InvoiceColorConfig.get_config()
        config.header_bg = request.POST.get('header_bg')
        config.footer_bg = request.POST.get('footer_bg')
        config.header_text_color = request.POST.get('header_text_color')
        config.footer_text_color = request.POST.get('footer_text_color')
        config.highlight_color = request.POST.get('highlight_color')
        config.table_header_text_color = request.POST.get('table_header_text_color')
        config.save()
        messages.success(request, "Invoice color settings updated.")
        return redirect('invoice_color_settings')

class SitePagesView(LoginRequiredMixin, View):
    login_url = "admin_login"
    template_name = "db_settings/site_pages.html"
    TABS = ("about", "contact", "refund", "terms", "privacy")
    POLICY_MODELS = {"refund": RefundPolicy, "terms": TermsAndCondition, "privacy": PrivacyPolicy}

    def get(self, request):
        tab = request.GET.get("tab", "about")
        return render(request, self.template_name, {
            "tab": tab if tab in self.TABS else "about",
            "about": AboutUs.objects.first(),
            "contact": ContactInformation.objects.first(),
            "refund": RefundPolicy.objects.first(),
            "terms": TermsAndCondition.objects.first(),
            "privacy": PrivacyPolicy.objects.first(),
        })

    def post(self, request):
        page = request.POST.get("page")
        if page not in self.TABS:
            messages.error(request, "Unknown page.")
            return redirect("site_pages")

        if page == "about":
            title = (request.POST.get("title") or "").strip()
            if not title:
                messages.error(request, "About us title is required.")
                return redirect(f"{request.path}?tab=about")
            about = AboutUs.objects.first() or AboutUs()
            about.title = title
            about.description = request.POST.get("description", "")
            if request.FILES.get("bg_image"):
                about.bg_image = request.FILES["bg_image"]
            elif request.POST.get("remove_bg_image") and about.pk:
                about.bg_image = None
            about.save()

        elif page == "contact":
            phone = (request.POST.get("phone") or "").strip()
            email = (request.POST.get("email") or "").strip()
            if not phone or not email:
                messages.error(request, "Phone and email are required.")
                return redirect(f"{request.path}?tab=contact")
            contact = ContactInformation.objects.first() or ContactInformation()
            contact.phone = phone[:14]
            contact.email = email
            contact.secondary_phone = (request.POST.get("secondary_phone") or "").strip()[:14] or None
            contact.whatspp_number = (request.POST.get("whatsapp") or "").strip()[:14] or None
            contact.location = (request.POST.get("location") or "").strip() or None
            contact.save()

        else:
            model = self.POLICY_MODELS[page]
            policy = model.objects.first() or model()
            policy.short_description = request.POST.get("short_description", "").strip()
            policy.descriptin = request.POST.get("description", "")
            policy.save()

        messages.success(request, "Saved.")
        return redirect(f"{request.path}?tab={page}")






_FALLBACK_FONTS = [
    # Bangla-capable (these also include Latin)
    ("Hind Siliguri", True), ("Noto Sans Bengali", True), ("Noto Serif Bengali", True),
    ("Baloo Da 2", True), ("Anek Bangla", True), ("Tiro Bangla", True),
    ("Atma", True), ("Galada", True), ("Mina", True),
    # English only
    ("Sora", False), ("Poppins", False), ("Playfair Display", False), ("Montserrat", False),
    ("Oswald", False), ("Nunito", False), ("Roboto", False), ("Open Sans", False),
    ("Lato", False), ("Inter", False), ("Raleway", False), ("Merriweather", False),
    ("Lora", False), ("Pacifico", False), ("Bebas Neue", False), ("Dancing Script", False),
    ("Cinzel", False), ("Rubik", False), ("Work Sans", False),
]


@login_required
def google_fonts_list(request):
    from django.core.cache import cache
    import requests

    cache_key = "google_fonts_list_v1"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse({"status": True, "source": cached["source"], "fonts": cached["fonts"]})

    fonts, source = [], "fallback"
    api_key = getattr(settings, "GOOGLE_FONTS_API_KEY", "")
    if api_key:
        try:
            res = requests.get(
                "https://www.googleapis.com/webfonts/v1/webfonts",
                params={"key": api_key, "sort": "popularity"},
                timeout=10,
            )
            res.raise_for_status()
            for item in res.json().get("items", []):
                subsets = item.get("subsets", [])
                bn, en = "bengali" in subsets, "latin" in subsets
                if bn or en:
                    fonts.append({"family": item["family"], "bn": bn, "en": en, "category": item.get("category", "")})
            source = "google"
        except Exception:
            fonts = []

    if not fonts:
        fonts = [{"family": name, "bn": bn, "en": True, "category": ""} for name, bn in _FALLBACK_FONTS]
        source = "fallback"

    cache.set(cache_key, {"source": source, "fonts": fonts}, 60 * 60 * 12)
    return JsonResponse({"status": True, "source": source, "fonts": fonts})

# ----------------- ORDER OTP SETTINGS (modal JSON endpoint) -----------------
class OrderOTPSettingsView(LoginRequiredMixin, View):
    login_url = "admin_login"

    @staticmethod
    def _payload(cfg):
        from .models import LandingPageProduct
        return {
            "success": True,
            "otp_all": cfg.otp_all, "otp_ecom": cfg.otp_ecom,
            "otp_landing": cfg.otp_landing, "otp_external": cfg.otp_external,
            "otp_landing_pages": list(cfg.otp_landing_pages.values_list("id", flat=True)),
            "otp_external_pages": list(cfg.otp_external_pages.values_list("id", flat=True)),
            "landing_options": [
                {"id": p["id"], "code": p["code"] or "", "title": p["title"] or ""}
                for p in LandingPageProduct.objects.order_by("-id").values("id", "code", "title")
            ],
            "internal_hosts": cfg.internal_hosts,
        }

    def _allowed(self, request):
        return request.user.user_type in [USER_TYPE.ADMIN, USER_TYPE.SUPER_ADMIN]

    def get(self, request):
        from .models import OrderOTPSetting
        if not self._allowed(request):
            return JsonResponse({"success": False, "message": "Only admin can view this."}, status=403)
        return JsonResponse(self._payload(OrderOTPSetting.get_solo()))

    def post(self, request):
        from .models import OrderOTPSetting
        if not self._allowed(request):
            return JsonResponse({"success": False, "message": "Only admin can change Order OTP."}, status=403)
        cfg = OrderOTPSetting.get_solo()
        truthy = lambda k: request.POST.get(k) in ("1", "true", "on")
        for key in ("otp_all", "otp_ecom", "otp_landing", "otp_external"):
            if key in request.POST:
                setattr(cfg, key, truthy(key))
        if "internal_hosts" in request.POST:
            cfg.internal_hosts = request.POST.get("internal_hosts", "").strip()
        cfg.save()
        from .models import LandingPageProduct
        for key in ("otp_landing_pages", "otp_external_pages"):
            if key in request.POST:
                ids = [int(x) for x in request.POST.get(key, "").split(",") if x.strip().isdigit()]
                getattr(cfg, key).set(LandingPageProduct.objects.filter(id__in=ids))
        data = self._payload(cfg)
        data["message"] = "Order OTP settings saved."
        return JsonResponse(data)


# ----------------- BUSINESS PAD (Quotation / Invoice letterhead) -----------------

class BusinessPadSettingsView(LoginRequiredMixin, View):
    login_url = "admin_login"
    MAX_IMAGE_BYTES = 20 * 1024 * 1024
    MAX_MARGIN_MM = 200
    OFFICE_EXTENSIONS = (".doc", ".docx", ".odt", ".rtf", ".ppt", ".pptx", ".odp", ".xls", ".xlsx", ".ods")

    def get(self, request):
        context = {"pads": [BusinessPad.get_for(value) for value, _label in BusinessPad._meta.get_field("doc_type").choices]}

        if request.htmx:
            return render(request, "db_settings/partial/partial_business_pad_settings.html", context)

        return render(request, "db_settings/business_pad_settings.html", context)

    @staticmethod
    def _margin(raw, fallback):
        try:
            value = Decimal(str(raw).strip())
        except (InvalidOperation, ValueError):
            return fallback
        return min(max(value, Decimal("0")), Decimal(BusinessPadSettingsView.MAX_MARGIN_MM)).quantize(Decimal("0.1"))

    @staticmethod
    def _pdf_to_image(pdf_bytes):
        pdf = pdfium.PdfDocument(pdf_bytes)
        image = pdf[0].render(scale=200 / 72).to_pil().convert("RGB")
        return image, len(pdf)

    @staticmethod
    def _find_libreoffice():
        found = shutil.which("soffice") or shutil.which("libreoffice")
        if found:
            return found
        for folder in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            candidate = Path(folder or "") / "LibreOffice" / "program" / "soffice.exe"
            if folder and candidate.exists():
                return str(candidate)
        return None

    def _office_to_pdf_bytes(self, upload):
        soffice = self._find_libreoffice()
        if not soffice:
            raise FileNotFoundError("LibreOffice not found")
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / f"pad{Path(upload.name).suffix.lower()}"
            source.write_bytes(upload.read())
            subprocess.run(
                [soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(source)],
                check=True, capture_output=True, timeout=90,
            )
            return (Path(tmp) / "pad.pdf").read_bytes()

    @staticmethod
    def _flatten(image):
        image = ImageOps.exif_transpose(image)
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
            background = Image.new("RGB", image.size, "white")
            background.paste(image, mask=image.getchannel("A"))
            return background
        return image.convert("RGB")

    def _prepare_pad_file(self, request, upload):
        if upload.size > self.MAX_IMAGE_BYTES:
            messages.error(request, "Pad file is too large (max 20 MB).")
            return None

        head = upload.read(5)
        upload.seek(0)
        extension = Path(upload.name).suffix.lower()
        as_jpeg = False

        try:
            if head == b"%PDF-" or extension in self.OFFICE_EXTENSIONS:
                pdf_bytes = upload.read() if head == b"%PDF-" else self._office_to_pdf_bytes(upload)
                image, pages = self._pdf_to_image(pdf_bytes)
                if pages > 1:
                    messages.info(request, "Only the first page is used as the pad.")
            else:
                source = Image.open(upload)
                as_jpeg = (source.format or "").upper() == "JPEG"
                source.load()
                image = self._flatten(source)
        except FileNotFoundError:
            messages.error(
                request,
                "Word/Office files need LibreOffice installed on the server. "
                "Please save the pad as PDF or an image, or install LibreOffice.",
            )
            return None
        except Exception:
            messages.error(request, "Could not read this file. Please upload a PDF, Word file or an image (JPG, PNG, WEBP, etc.).")
            return None

        if abs(image.height / image.width - 297 / 210) > 0.03:
            messages.warning(request, "This pad is not A4 proportion, so it will be stretched to fit the page.")

        buffer = io.BytesIO()
        if as_jpeg:
            image.save(buffer, "JPEG", quality=92)
            return ContentFile(buffer.getvalue(), name=f"pad-{uuid.uuid4().hex[:12]}.jpg")
        image.save(buffer, "PNG", optimize=True)
        return ContentFile(buffer.getvalue(), name=f"pad-{uuid.uuid4().hex[:12]}.png")

    def post(self, request):
        pad = get_object_or_404(BusinessPad, doc_type=request.POST.get("doc_type"))
        label = pad.get_doc_type_display()

        if request.POST.get("action") == "remove_image":
            if pad.image:
                pad.image.delete(save=False)
            pad.image = None
            pad.save()
            messages.success(request, f"{label} pad removed.")
            return redirect("business_pad_settings")

        upload = request.FILES.get("image")
        if upload:
            upload = self._prepare_pad_file(request, upload)
            if upload is None:
                return redirect("business_pad_settings")

        pad.is_enabled = request.POST.get("is_enabled") == "on"
        pad.hide_default_header = request.POST.get("hide_default_header") == "on"
        pad.margin_top = self._margin(request.POST.get("margin_top"), pad.margin_top)
        pad.margin_right = self._margin(request.POST.get("margin_right"), pad.margin_right)
        pad.margin_bottom = self._margin(request.POST.get("margin_bottom"), pad.margin_bottom)
        pad.margin_left = self._margin(request.POST.get("margin_left"), pad.margin_left)
        if pad.margin_top + pad.margin_bottom > 250 or pad.margin_left + pad.margin_right > 150:
            messages.error(request, "Margins are too large - there would be no room left for the content.")
            return redirect("business_pad_settings")

        if upload:
            if pad.image:
                pad.image.delete(save=False)
            pad.image = upload
        pad.save()

        if request.POST.get("apply_all") == "on":
            if not pad.image or not pad.image.storage.exists(pad.image.name):
                messages.error(request, f"Upload a {label} pad file first.")
                return redirect("business_pad_settings")
            data = pad.image.read()
            pad.image.close()
            ext = pad.image.name.rsplit(".", 1)[-1].lower()
            for other in BusinessPad.objects.exclude(pk=pad.pk):
                if other.image:
                    other.image.delete(save=False)
                other.image.save(f"{other.doc_type}-pad-{uuid.uuid4().hex[:12]}.{ext}", ContentFile(data), save=False)
                other.is_enabled = pad.is_enabled
                other.hide_default_header = pad.hide_default_header
                other.margin_top = pad.margin_top
                other.margin_right = pad.margin_right
                other.margin_bottom = pad.margin_bottom
                other.margin_left = pad.margin_left
                other.save()
            messages.success(request, f"{label} pad saved and the same pad image is now used for Quotation and Invoice.")
        else:
            messages.success(request, f"{label} pad settings saved.")
        return redirect("business_pad_settings")
