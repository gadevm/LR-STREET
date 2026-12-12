import ipaddress
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import Funnel, RateLimit


def browser_id(request):
    if "browser_id" not in request.session:
        request.session["browser_id"] = secrets.token_hex(24)
    return request.session["browser_id"]


def record_event(session, step):
    if session:
        Funnel.objects.get_or_create(session=session, step=step, day=timezone.localdate())


def track(request, step):
    if request.method == "HEAD" or request.user.is_staff or settings.ADAPTERS == "local" or settings.YOOKASSA_TEST:
        return
    record_event(browser_id(request), step)


def source_ip(request):
    addr = request.META.get("REMOTE_ADDR", "")
    if getattr(settings, "TRUST_EDGE_CLIENT_IP", False):
        try:
            return str(ipaddress.ip_address(request.META.get("HTTP_X_LR_CLIENT_IP", "")))
        except ValueError:
            pass
    return addr


@transaction.atomic
def allow(key, maximum, seconds):
    now = timezone.now()
    # Persist counters across processes and restarts. Store only a keyed hash.
    digest = salted_hmac("request-limit", key, algorithm="sha256").hexdigest()
    counter, _ = RateLimit.objects.select_for_update().get_or_create(
        key=digest, defaults={"expires": now + timedelta(seconds=seconds)},
    )
    if counter.expires <= now:
        counter.count = 0
        counter.expires = now + timedelta(seconds=seconds)
    if counter.count >= maximum:
        return False
    counter.count += 1
    counter.save(update_fields=["count", "expires"])
    return True


def rate(request, action, maximum, seconds):
    return allow(f"{action}:{source_ip(request)}", maximum, seconds)
