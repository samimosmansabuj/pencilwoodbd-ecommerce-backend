from decimal import Decimal

from django import template

register = template.Library()


@register.filter
def taka(value):
    try:
        return f"৳{Decimal(value):,.2f}"
    except Exception:
        return ""


@register.filter
def qty(value):
    try:
        return f"{int(value):,}"
    except Exception:
        return ""


@register.filter
def percent(value):
    try:
        return f"{Decimal(value).normalize():f}%"
    except Exception:
        return ""


@register.filter
def absval(value):
    try:
        return abs(value)
    except Exception:
        return value
