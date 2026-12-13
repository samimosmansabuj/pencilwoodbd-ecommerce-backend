import html as _html
import requests
import logging
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)


class TelegramBotService:

    @classmethod
    def send_order_notification(cls, order, config):
        if not config:
            logger.info("Telegram notification skipped: no config provided.")
            return None

        api_url = f"https://api.telegram.org/bot{config.bot_token}"

        items_lines = []
        for item in order.order_items.all():
            item_total = item.discount_total_price or 0
            variante = f" ({_html.escape(str(item.variant))})" if item.variant else ""
            if item.is_gift:
                items_lines.append(f"🎁 {_html.escape(item.product_name or '')}{variante} × {item.quantity} — FREE GIFT")
            else:
                items_lines.append(
                    f"• {_html.escape(item.product_name or '')}{variante} × {item.quantity} — ৳{item_total:,.0f}"
                )
            if item.customization_unit_price:
                items_lines.append(
                    f"   ✏️ Customized: Base ৳{item.base_unit_price:,.0f} + Custom ৳{item.customization_unit_price:,.0f}"
                    + (" each" if item.quantity > 1 else "")
                )
            if item.customization_note:
                items_lines.append(f"   📝 {_html.escape(item.customization_note)}")
        items_text = "\n".join(items_lines) if items_lines else "N/A"

<<<<<<< Updated upstream
        customer_name = _html.escape(order.display_customer_name or "N/A")
=======
        customer_name = order.display_name or "N/A"
>>>>>>> Stashed changes
        customer_phone = getattr(order.customer, "phone", None) or "N/A"

        phone_display = (
            f"<a href='tel:{customer_phone}'>{customer_phone}</a>"
            if customer_phone != "N/A" else "N/A"
        )

        total_cost = order.total_cost or 0
        local_created_at = timezone.localtime(order.created_at)

        def clip(value, limit=500):
            value = str(value or "").strip()
            return _html.escape(value if len(value) <= limit else value[:limit] + "…")

        address = (order.shipping_address or "").strip()
        district = (order.district or "").strip()
        if district and district.lower() not in address.lower():
            address = f"{address}, {district}" if address else district
        address = clip(address, 300) or "N/A"

        whatsapp = (order.display_whatsapp or "").strip()
        source = order.get_source_display() if order.source else ""

        lines = [
            f"🛒 <b>NEW ORDER <code>#{order.order_id}</code></b>",
            f"📅 {local_created_at.strftime('%d %b %Y, %I:%M %p')}",
            f"📌 Status: 🟡 <b>{order.get_status_display()}</b>",
        ]
        if source:
            lines.append(f"🌐 Source: <b>{_html.escape(str(source))}</b>")
        lines += [
            "",
            f"👤 <b>Customer:</b> {customer_name}",
            f"📞 <b>Phone:</b> {phone_display}",
        ]
        if whatsapp:
            wa_digits = "".join(ch for ch in whatsapp if ch.isdigit())
            if wa_digits.startswith("01") and len(wa_digits) == 11:
                wa_digits = "88" + wa_digits
            lines.append(f"💬 <b>WhatsApp:</b> <a href='https://wa.me/{wa_digits}'>{_html.escape(whatsapp)}</a>")
        lines.append(f"📍 <b>Delivery:</b> {address}")
        if (order.note or "").strip():
            lines.append(f"🗒️ <b>Note:</b> {clip(order.note)}")
        if (order.special_instructions or "").strip():
            lines.append(f"⚠️ <b>Instructions:</b> {clip(order.special_instructions)}")
        items_index = len(lines) + 2
        lines += ["", "🛍️ <b>Items:</b>", items_text, ""]

        shipping_total = order.shipping_total or 0
        coupon_discount = order.coupon_discount or 0
        lines.append(f"🚚 <b>Delivery charge:</b> ৳{shipping_total:,.0f}")
        if coupon_discount:
            coupon_code = _html.escape(order.coupon.code) if order.coupon else ""
            lines.append(f"🎟️ <b>Discount:</b> −৳{coupon_discount:,.0f}" + (f" ({coupon_code})" if coupon_code else ""))
        lines += [
            f"💰 <b>Total:</b> ৳{total_cost:,.0f}",
            f"💳 <b>Payment:</b> {order.get_payment_type_display()}",
            "",
            "━━━━━━━━━━━━━━━━━━━━",
            "⚡ <b>ACTION REQUIRED</b>",
        ]
        message = "\n".join(lines)
        if len(message) > 4000:
            item_lines = items_text.split("\n")
            while len(message) > 4000 and len(item_lines) > 1:
                item_lines.pop()
                lines[items_index] = "\n".join(item_lines) + "\n…"
                message = "\n".join(lines)

        view_query = customer_phone.lstrip("+")
        if view_query.startswith("880"):
            view_query = "0" + view_query[3:]

        payload = {
            "chat_id": config.group_chat_id,
            "parse_mode": "HTML",
            "text": message,
            "reply_markup": {
                "inline_keyboard": [
                    [
                        {
                            "text": "🙋 Assign Myself",
                            "callback_data": f"assign_staff:{order.id}"
                        },
                        {
                            "text": "👁 View Order",
                            "url": f"{settings.BACKEND_SITE_URL}/order-list/?q={view_query}"
                        }
                    ]
                ]
            }
        }

        try:
            response = requests.post(f"{api_url}/sendMessage", json=payload, timeout=10)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"Telegram notification failed for order {order.order_id}: {e}")
            return None