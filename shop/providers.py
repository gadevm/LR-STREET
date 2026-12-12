import re
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse


class ProviderError(Exception):
    def __init__(self, message, *, retry_after=None, uncertain=False, status=None, unchanged=False):
        super().__init__(message)
        self.retry_after = retry_after
        self.uncertain = uncertain
        self.status = status
        self.unchanged = unchanged


def json_request(method, url, **kwargs):
    try:
        response = requests.request(method, url, timeout=(3, 10), allow_redirects=False, **kwargs)
    except requests.ConnectTimeout as exc:
        raise ProviderError("Внешний сервис недоступен") from exc
    except requests.RequestException as exc:
        raise ProviderError("Результат запроса неизвестен", uncertain=True) from exc
    try:
        data = response.json()
    except ValueError:
        data = None
    if not 200 <= response.status_code < 300 or data is None:
        retry = response.headers.get("Retry-After", "")
        unchanged = False
        if isinstance(data, dict):
            retry = (data.get("parameters") or {}).get("retry_after", retry)
            unchanged = str(data.get("description", "")).startswith("Bad Request: message is not modified")
        raise ProviderError(
            f"Внешний сервис вернул HTTP {response.status_code}",
            retry_after=int(retry) if str(retry).isdigit() else None,
            uncertain=response.status_code >= 500 or (response.ok and data is None),
            status=response.status_code, unchanged=unchanged,
        )
    return data


@dataclass(frozen=True)
class Pickup:
    code: str
    city: str
    address: str


LOCAL_PICKUPS = (
    Pickup("DEMO-MSK-01", "Москва", "Москва, учебный ПВЗ № 1"),
    Pickup("DEMO-MSK-02", "Москва", "Москва, учебный ПВЗ № 2"),
    Pickup("DEMO-SPB-01", "Санкт-Петербург", "Санкт-Петербург, учебный ПВЗ № 1"),
)


def cdek_base():
    return "https://api.edu.cdek.ru/v2" if settings.CDEK_TEST else "https://api.cdek.ru/v2"


def cdek_token():
    key = f"cdek:token:{int(settings.CDEK_TEST)}"
    token = cache.get(key)
    if token:
        return token
    data = json_request("POST", cdek_base() + "/oauth/token", data={
        "grant_type": "client_credentials",
        "client_id": settings.CDEK_CLIENT_ID,
        "client_secret": settings.CDEK_CLIENT_SECRET,
    })
    if not isinstance(data, dict) or not data.get("access_token"):
        raise ProviderError("СДЭК не авторизовал магазин")
    token = data["access_token"]
    cache.set(key, token, max(1, int(data.get("expires_in", 300)) - 30))
    return token


def cdek_get(path, params):
    headers = {"Authorization": f"Bearer {cdek_token()}", "X-App-Name": "widget_pvz", "X-App-Version": "4.1.0"}
    return json_request("GET", cdek_base() + path, params=params, headers=headers)


def check_pickup(code, city):
    if not re.fullmatch(r"[A-Za-z0-9-]{1,50}", code):
        raise ProviderError("Выберите пункт выдачи")
    if settings.ADAPTERS == "local":
        for point in LOCAL_PICKUPS:
            if point.code == code and point.city.casefold() == city.casefold():
                return point
    else:
        data = cdek_get("/deliverypoints", {"code": code, "country_code": "RU", "type": "PVZ"})
        for entry in data if isinstance(data, list) else []:
            location = entry.get("location") or {}
            official_city = location.get("city") or ""
            address = location.get("address_full") or location.get("address") or ""
            if (entry.get("code") == code and entry.get("type") == "PVZ"
                    and location.get("country_code") == "RU" and entry.get("is_handout") is True
                    and official_city.casefold() == city.casefold() and 0 < len(address) <= 500):
                return Pickup(code, official_city, address)
    raise ProviderError("Пункт недоступен для выдачи в выбранном городе")


def provider_amount(amount):
    return f"{Decimal(amount) / 100:.2f}"


def order_url(order):
    return settings.PUBLIC_BASE_URL + reverse("order", args=[order.access_token])


def yookassa(method, path, *, payload=None, key=None):
    if not settings.YOOKASSA_SHOP_ID or not settings.YOOKASSA_SECRET_KEY:
        raise ProviderError("Магазину требуется настройка ЮKassa")
    return json_request(
        method, "https://api.yookassa.ru/v3/" + path,
        auth=(settings.YOOKASSA_SHOP_ID, settings.YOOKASSA_SECRET_KEY),
        json=payload, headers={"Idempotence-Key": str(key)} if key else {},
    )


def create_payment(payment):
    order = payment.order
    if settings.ADAPTERS == "local":
        return {
            "id": str(payment.idempotency),
            "confirmation": {"confirmation_url": settings.PUBLIC_BASE_URL + reverse("local_pay", args=[order.access_token])},
        }
    return yookassa("POST", "payments", key=payment.idempotency, payload={
        "amount": {"value": provider_amount(order.total), "currency": "RUB"},
        "capture": True,
        "confirmation": {"type": "redirect", "return_url": order_url(order)},
        "description": str(order),
        "metadata": {"order_id": str(order.pk), "attempt": str(payment.idempotency)},
    })


def safe_confirmation(url):
    parsed = urlparse(url)
    if settings.ADAPTERS == "local":
        return (parsed.scheme, parsed.netloc) == (
            urlparse(settings.PUBLIC_BASE_URL).scheme, urlparse(settings.PUBLIC_BASE_URL).netloc,
        )
    return parsed.scheme == "https" and parsed.hostname is not None and (
        parsed.hostname in {"yookassa.ru", "yoomoney.ru"}
        or parsed.hostname.endswith((".yookassa.ru", ".yoomoney.ru"))
    )


def get_payment(provider_id):
    return yookassa("GET", f"payments/{provider_id}")


def cancel_payment(payment):
    return yookassa("POST", f"payments/{payment.provider_id}/cancel", key=f"cancel-{payment.idempotency}", payload={})


def telegram(method, payload):
    if not settings.TELEGRAM_BOT_TOKEN:
        raise ProviderError("Бот Telegram не настроен")
    data = json_request("POST", f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/{method}", json=payload)
    if not data.get("ok"):
        raise ProviderError("Telegram отклонил запрос")
    return data.get("result")
