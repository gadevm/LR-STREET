"""Orders share the storefront's inventory, discounts and reservation expiry."""

import json
import os
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .commerce import ShopError, change_stock, release_order, reserve_order
from .models import Order, OrderLog, StoreChat, StoreSale, StoreSettings


def provider():
    return os.getenv("STOREFRONT_YOOKASSA", "").strip()


def ready():
    token = provider()
    if not token or settings.ADAPTERS != "provider":
        raise ShopError("Оплата пока не подключена. Корзина сохранена.")
    if ":TEST:" not in token and not (
        ":LIVE:" in token
        and os.getenv("STOREFRONT_LIVE") == "1"
        and not settings.CDEK_TEST
        and not settings.DEBUG
        and StoreSettings.objects.filter(pk=1, seller_ready=True).exists()
        and os.getenv("STOREFRONT_POLICY")
    ):
        raise ShopError("Приём реальных платежей ещё не включён.")


@transaction.atomic
def place(uid, key, pickup):
    ready()
    chat = StoreChat.objects.select_for_update().get(pk=uid)
    data = chat.draft
    if not key or data.get("key") != key or chat.step != "review":
        raise ShopError("Подтверждение устарело. Откройте корзину.")
    if data["pickup"] != vars(pickup):
        raise ShopError("Адрес изменился. Выберите пункт заново.")
    if chat.storesale_set.filter(order__reserve_active=True).exists():
        raise ShopError("Сначала оплатите или отмените предыдущий заказ в /orders.")
    order = reserve_order(
        chat.cart, data, pickup, key=UUID(key), session_key=f"bot-{uid}", notify_email=False
    )
    order.test = ":TEST:" in provider()
    if not order.test and order.lines.filter(variant__product__demo=True).exists():
        raise ShopError("Учебные товары нельзя оплатить реальными деньгами.")
    order.save(update_fields=["test"])
    sale = StoreSale.objects.create(order=order, buyer=chat)
    chat.cart, chat.draft, chat.promo, chat.step = {}, {}, "", ""
    chat.save()
    return sale


def receipt(order, vat):
    items = []

    def add(name, count, value, subject):
        if count and value:
            items.append(
                dict(
                    description=name[:128],
                    quantity=str(count),
                    amount={"value": f"{value // 100}.{value % 100:02d}", "currency": "RUB"},
                    vat_code=int(vat),
                    payment_mode="full_prepayment",
                    payment_subject=subject,
                )
            )

    for line in order.lines.all():
        amount, remainder = divmod(line.total, line.quantity)
        name = f"{line.name} {line.color} {line.size}"
        add(name, line.quantity - remainder, amount, "commodity")
        add(name, remainder, amount + 1, "commodity")
    add("Доставка СДЭК", 1, order.delivery, "service")
    return json.dumps({"receipt": {"customer": {"email": order.email}, "items": items}}, ensure_ascii=False)


def payable(sale):
    o = sale.order
    return (
        o.reserve_active
        and o.state == Order.State.NEW
        and o.payment_state == Order.PaymentState.WAIT
        and o.reserved_until > timezone.now()
        and o.test == (":TEST:" in provider())
        and not StoreSettings.objects.filter(pk=1, maintenance=True).exists()
    )


def invoice(bot, sale):
    ready()
    o = sale.order
    if not payable(sale) or sale.checkout:
        raise ShopError("Счёт уже обрабатывается или истёк. Проверьте /orders.")
    extra = {}
    if vat := os.getenv("STOREFRONT_VAT"):
        extra["provider_data"] = receipt(o, vat)
    bot.api(
        "sendInvoice",
        chat_id=sale.buyer_id,
        title=f"LR STREET · №{o.pk}",
        description=f"{'ТЕСТ · ' if o.test else ''}СДЭК · {o.pickup_city} · {o.pickup_code}",
        payload="lr:" + o.checkout_key.hex,
        provider_token=provider(),
        currency="RUB",
        prices=[dict(label="Одежда", amount=o.merchandise - o.discount)]
        + ([dict(label="Доставка СДЭК", amount=o.delivery)] if o.delivery else []),
        start_parameter="orders",
        **extra,
    )


def lookup(uid, data):
    try:
        key = UUID(data["invoice_payload"][3:])
    except (ValueError, KeyError):
        return None
    return (
        StoreSale.objects.select_for_update()
        .select_related("order")
        .filter(order__checkout_key=key, buyer_id=uid, order__total=data["total_amount"])
        .first()
    )


@transaction.atomic
def approve(q):
    try:
        ready()
    except ShopError:
        return False
    sale = lookup(q["from"]["id"], q)
    if not sale or q["currency"] != "RUB" or not payable(sale) or sale.checkout not in ("", q["id"]):
        return False
    sale.checkout = q["id"]
    sale.save(update_fields=["checkout"])
    sale.order.reserved_until = timezone.now() + timedelta(minutes=30)
    sale.order.save(update_fields=["reserved_until"])
    return True


@transaction.atomic
def capture(uid, data):
    sale = lookup(uid, data)
    if (
        not sale
        or not sale.checkout
        or data["currency"] != "RUB"
        or not data.get("provider_payment_charge_id")
    ):
        raise ShopError("Требуется сверка платежа")
    if sale.tg_charge:
        if (
            sale.tg_charge != data["telegram_payment_charge_id"]
            or sale.provider_charge != data["provider_payment_charge_id"]
        ):
            raise ShopError("Повторное списание требует сверки")
        return None
    o = sale.order
    sale.tg_charge = data["telegram_payment_charge_id"]
    sale.provider_charge = data["provider_payment_charge_id"]
    sale.save()
    if o.reserve_active and o.state == Order.State.NEW and o.payment_state == Order.PaymentState.WAIT:
        change_stock(o, "sell")
        o.reserve_active = False
        o.payment_state = Order.PaymentState.PAID
        o.paid_at = timezone.now()
    else:
        o.payment_state = Order.PaymentState.REVIEW
    o.save()
    OrderLog.objects.create(order=o, action="ЮKassa · " + o.get_payment_state_display())
    return sale


@transaction.atomic
def move(uid, admin, number, action, tracking=""):
    sales = StoreSale.objects.select_related("order").select_for_update()
    sale = sales.filter(order_id=number).first()
    if not sale or (not admin and sale.buyer_id != uid):
        raise ShopError("Заказ не найден.")
    o = sale.order
    if action == "cancel" and o.state in ("new", "packing"):
        if o.payment_state == "waiting" and o.reserve_active and not sale.checkout:
            release_order(o)
        elif o.payment_state == "paid" and not sale.refund_requested:
            sale.refund_requested = True
            sale.save(update_fields=["refund_requested"])
            o.before_pause, o.state = o.state, "paused"
        else:
            raise ShopError("Платёж в обработке. Обратитесь в поддержку.")
    elif admin and o.payment_state == "paid":
        if action == "pack" and o.state == "new":
            o.state = "packing"
        elif action == "ship" and o.state == "packing" and tracking:
            o.tracking, o.state = tracking, "shipped"
        elif action == "finish" and o.state == "shipped":
            o.state = "done"
        elif action == "restore" and o.state == "paused" and sale.refund_requested:
            o.state, sale.refund_requested = o.before_pause, False
            sale.save(update_fields=["refund_requested"])
        else:
            raise ShopError("Обновите карточку заказа.")
    else:
        raise ShopError("Действие недоступно.")
    o.save()
    OrderLog.objects.create(order=o, action=o.get_state_display(), detail=f"Telegram {uid}")
    return sale


def verify_refund(number):
    from .commerce import amount_matches, valid_provider_id
    from .providers import get_payment

    sale = StoreSale.objects.get(order_id=number)
    if not valid_provider_id(sale.provider_charge):
        raise ShopError("Для сверки нужен идентификатор ЮKassa.")
    data = get_payment(sale.provider_charge)
    if (
        data.get("id") != sale.provider_charge
        or data.get("test") != sale.order.test
        or not amount_matches(data.get("refunded_amount"), sale.order.total)
    ):
        raise ShopError("ЮKassa пока не подтвердила полный возврат.")
    with transaction.atomic():
        sale = StoreSale.objects.select_related("order").select_for_update().get(order_id=number)
        o = sale.order
        if not sale.refund_requested or o.state != "paused" or o.stock_returned:
            raise ShopError("Проверьте статус заказа.")
        change_stock(o, "return")
        o.stock_returned, o.promo_slot = True, False
        o.refund_state, o.state, o.refunded_amount = Order.Refund.DONE, Order.State.CANCELED, o.total
        o.save()
        OrderLog.objects.create(order=o, action="Возврат подтверждён ЮKassa")
        return sale
