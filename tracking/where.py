import re
from urllib.parse import urlparse

BADGES = {
    "E-com": "bg-light-primary text-warning",
    "Landing": "bg-light-success text-success",
    "External": "bg-light-warning text-primary",
}


def _internal_hosts():
    from site_app.models import OrderOTPSetting

    raw = OrderOTPSetting.get_solo().internal_hosts or ""
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def _landing_titles(codes):
    from site_app.models import LandingPageProduct

    if not codes:
        return {}
    rows = LandingPageProduct.objects.filter(code__in=codes).values_list("code", "title")
    return {code: title or code for code, title in rows}


def attach_where(objs, code_attr="landing_page_code", url_attr="page_url", source_attr="source"):
    objs = list(objs)
    hosts = _internal_hosts()
    codes = {str(getattr(o, code_attr, "") or "").strip() for o in objs} if code_attr else set()
    titles = _landing_titles({c for c in codes if c})

    for o in objs:
        code = str(getattr(o, code_attr, "") or "").strip() if code_attr else ""
        source = str(getattr(o, source_attr, "") or "").strip().lower() if source_attr else ""
        url = getattr(o, url_attr, "") or ""
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        slug = re.search(r"/lan/([^/?#]+)", parsed.path or "")
        external = bool(host) and host not in hosts and parsed.netloc.lower() not in hosts

        if code:
            kind, name = ("External" if external else "Landing"), titles.get(code, code)
        elif slug:
            kind, name = ("External" if external else "Landing"), slug.group(1).replace("-", " ").title()
        elif source in ("landing", "landing_page"):
            kind, name = "Landing", "Unknown page"
        elif external:
            kind, name = "External", host
        else:
            kind, name = "E-com", ""

        short = ""
        if host:
            short = host + (parsed.path or "").rstrip("/")
        if kind == "E-com":
            label = "E-com"
        elif kind == "Landing":
            label = "E-com/Landing/" + name
        else:
            label = "Landing/" + name
        o.where = {"kind": kind, "label": label, "badge": BADGES[kind], "url": short[:60], "full_url": url}
    return objs