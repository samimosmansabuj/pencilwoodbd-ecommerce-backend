from urllib.parse import urlparse


from rest_framework import status
from rest_framework.response import Response

from authentication.utils import normalize_bd_phone
from site_app.models import OrderOTPSetting, OTPVerification
from tracking.otp_log import record_otp_input


def detect_landing_source(request, cfg=None):
    cfg = cfg or OrderOTPSetting.get_solo()
    raw = request.META.get("HTTP_ORIGIN") or request.META.get("HTTP_REFERER") or ""
    host = (urlparse(raw).hostname or "").lower()
    internal = {h.strip().lower() for h in (cfg.internal_hosts or "").split(",") if h.strip()}
    return "landing" if host and host in internal else "external"


def order_otp_gate(request, phone, source, success_key="status", landing_code=None):
    cfg = OrderOTPSetting.get_solo()
    if source == "auto":
        source = detect_landing_source(request, cfg)
    if not cfg.is_required(source, landing_code):
        return None

    norm = normalize_bd_phone(phone) or phone
    code = str(request.data.get("otp_code") or "").strip()
    if code and norm:
        otp = OTPVerification.objects.filter(phone=norm).last()
        if otp and not otp.is_expired() and not otp.is_locked:
            if otp.otp == code:
                record_otp_input(norm, code, True)
                request._order_otp = otp
                return None
            otp.register_failed_attempt()
        record_otp_input(norm, code, False)
    return Response(
        {success_key: False, "otp_required": True, "order_otp": True, "phone": norm, "message": "Please Verify Your OTP First."},
        status=status.HTTP_403_FORBIDDEN,
    )


def order_otp_consume(request):
    otp = getattr(request, "_order_otp", None)
    if otp is not None:
        otp.delete()
        request._order_otp = None
