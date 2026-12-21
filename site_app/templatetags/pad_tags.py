from django import template

from site_app.models import BusinessPad

register = template.Library()


@register.simple_tag
def get_pad(doc_type):
    pad = BusinessPad.get_for(doc_type)
    if not pad.active:
        return None
    try:
        pad.image.url
        if not pad.image.storage.exists(pad.image.name):
            return None
    except (ValueError, OSError):
        return None
    return pad
