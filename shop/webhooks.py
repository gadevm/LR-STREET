import json
import re
from hmac import compare_digest

from django.conf import settings
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from . import providers
from .commerce import ShopError, queue, reconcile, register_refund, valid_provider_id
from .models import Employee, Order, Payment, TelegramLink, TelegramUpdate
from .order_actions import transition, visible_orders
from .tracking import rate


def json_body(request):
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


@csrf_exempt
@require_POST
def yookassa(request):
    if settings.ADAPTERS != "provider":
        raise Http404
    if not rate(request, "yookassa-hook", 240, 60):
        return HttpResponse(status=429)
    payload = json_body(request)
    event = payload.get("event")
    identifier = (payload.get("object") or {}).get("id") if isinstance(payload.get("object"), dict) else None
    if event not in {"payment.succeeded", "payment.canceled", "refund.succeeded"} or not valid_provider_id(identifier):
        return HttpResponse(status=400)
    try:
        if event == "refund.succeeded":
            register_refund(identifier, providers.yookassa("GET", f"refunds/{identifier}"))
        else:
            data = providers.get_payment(identifier)
            if data.get("status") != event.split(".", 1)[1]:
                return HttpResponse(status=400)
            if not Payment.objects.filter(provider_id=identifier).exists():
                # A webhook can race the response that registers the payment ID.
                return HttpResponse(status=503)
            reconcile(identifier, data)
    except (providers.ProviderError, ShopError):
        return HttpResponse(status=503)
    return HttpResponse("OK")


@require_http_methods(["GET", "POST"])
def cdek_widget(request):
    if settings.ADAPTERS != "provider":
        raise Http404
    if not rate(request, "cdek-widget", 80, 60):
        return JsonResponse({"message": "Слишком много запросов"}, status=429)
    values = {**request.GET.dict(), **(json_body(request) if request.method == "POST" else {})}
    operation = values.get("action")
    if operation == "calculate":
        return JsonResponse({"tariff_codes": []}, headers={"X-Service-Version": "4.1.0"})
    if operation not in {"offices", "byCoordinate"}:
        return JsonResponse({"message": "Неизвестный запрос"}, status=400)
    params = {"country_code": "RU", "type": "PVZ", "is_handout": "true"}
    for key in ("city_code", "region_code"):
        raw = str(values.get(key, ""))
        if re.fullmatch(r"[0-9]{1,10}", raw):
            params[key] = raw
    for key in ("code", "postal_code"):
        raw = str(values.get(key, ""))
        if re.fullmatch(r"[A-Za-z0-9-]{1,50}", raw):
            params[key] = raw
    path = "/deliverypoints"
    if operation == "byCoordinate":
        path += "/byPolygons"
        try:
            coordinates = {}
            for axis, limit in (("latitude", 90), ("longitude", 180)):
                for corner in ("left_bottom", "right_top"):
                    key = f"{axis}_{corner}"
                    coordinate = float(values[key])
                    if not -limit <= coordinate <= limit:
                        raise ValueError
                    coordinates[key] = round(coordinate, 6)
            if (coordinates["latitude_right_top"] <= coordinates["latitude_left_bottom"]
                    or coordinates["longitude_right_top"] <= coordinates["longitude_left_bottom"]):
                raise ValueError
        except (KeyError, ValueError, TypeError):
            return JsonResponse([], safe=False, headers={"X-Service-Version": "4.1.0"})
        params.update(coordinates)
    try:
        data = providers.cdek_get(path, params)
    except providers.ProviderError:
        return JsonResponse({"message": "СДЭК временно недоступен"}, status=503)
    if isinstance(data, dict):
        data = data.get("delivery_points") or data.get("items") or []
    safe = [point for point in data if isinstance(point, dict) and point.get("type") == "PVZ"
            and (point.get("location") or {}).get("country_code") == "RU" and point.get("is_handout") is True
            ] if isinstance(data, list) else []
    return JsonResponse(safe, safe=False, headers={"X-Service-Version": "4.1.0"})


@require_http_methods(["GET"])
def pickup_list(request):
    if settings.ADAPTERS != "local":
        raise Http404
    city = request.GET.get("city", "").strip().casefold()
    return JsonResponse({"points": [point.__dict__ for point in providers.LOCAL_PICKUPS
                                    if city and city in point.city.casefold()]})


@require_http_methods(["GET"])
def pickup_verify(request):
    if not rate(request, "cdek-pickup", 50, 60):
        return JsonResponse({"message": "Слишком много запросов"}, status=429)
    try:
        pickup = providers.check_pickup(request.GET.get("code", ""), request.GET.get("city", "")[:100])
    except providers.ProviderError as exc:
        return JsonResponse({"message": str(exc)}, status=422)
    return JsonResponse(pickup.__dict__)


def start_telegram(update):
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    if chat.get("type") != "private" or chat.get("id") != sender.get("id"):
        return
    command = re.fullmatch(r"/start(?:@[A-Za-z0-9_]+)? ([A-Za-z0-9_-]{20,50})", msg.get("text", ""))
    if not command:
        return
    token = command[1]
    candidate = TelegramLink.objects.filter(token=token, used=False, expires__gt=timezone.now()).first()
    if not candidate:
        return
    order = Order.objects.select_for_update().get(pk=candidate.order_id)
    link = TelegramLink.objects.select_for_update().filter(pk=candidate.pk, used=False, expires__gt=timezone.now()).first()
    if not link:
        return
    link.used = True
    link.save(update_fields=["used"])
    order.telegram_chat = str(chat["id"])
    order.save(update_fields=["telegram_chat"])
    queue(f"tg-link:{link.pk}", "customer-tg", order.telegram_chat, {
        "text": f"{order} · Уведомления подключены. {order.get_state_display()}",
    }, order)


def staff_callback(callback):
    message = callback.get("message") or {}
    chat = str((message.get("chat") or {}).get("id", ""))
    if not chat or chat not in {settings.TELEGRAM_GROUP_CHAT_ID, settings.TELEGRAM_OWNER_CHAT_ID}:
        return "Этот чат не подключён к магазину."
    employee = Employee.objects.select_related("user").filter(
        telegram_id=str((callback.get("from") or {}).get("id", "")), user__is_staff=True, user__is_active=True,
    ).first()
    if not employee:
        return "Действие доступно сотруднику магазина."
    match = re.fullmatch(r"(accept|askcancel|confirmcancel):([0-9]{1,12})", callback.get("data", ""))
    if not match:
        return "Действие не распознано."
    action, order_id = match.groups()
    if not visible_orders(employee.user).filter(pk=order_id).exists():
        return "Заказ недоступен."
    try:
        if action == "accept":
            transition(int(order_id), "accept", user=employee.user)
            return "Заказ принят в сборку."
        admin_path = settings.PUBLIC_BASE_URL + reverse("admin:shop_order_change", args=[order_id])
        queue(f"tg-cancel-help:{callback['id']}", "telegram", chat, {
            "text": f"Укажите причину и подтвердите запрос в админке. {admin_path}#order-workflow",
        })
        return "Причина и подтверждение доступны в админке."
    except ShopError as exc:
        return str(exc)


@csrf_exempt
@require_POST
def telegram_hook(request):
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not settings.TELEGRAM_WEBHOOK_SECRET or not compare_digest(secret.encode(), settings.TELEGRAM_WEBHOOK_SECRET.encode()):
        raise Http404
    data = json_body(request)
    update_id = data.get("update_id")
    if not isinstance(update_id, int):
        return HttpResponse(status=400)
    answer = None
    callback = data.get("callback_query")
    with transaction.atomic():
        _, created = TelegramUpdate.objects.get_or_create(update_id=update_id)
        if created:
            if isinstance(callback, dict) and isinstance(callback.get("id"), str):
                answer = staff_callback(callback)
            else:
                start_telegram(data)
    if answer and settings.ADAPTERS == "provider":
        try:
            providers.telegram("answerCallbackQuery", {"callback_query_id": callback["id"], "text": answer[:180]})
        except providers.ProviderError:
            pass
    return HttpResponse("OK")
