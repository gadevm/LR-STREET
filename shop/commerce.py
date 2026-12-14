import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.urls import reverse
from django.utils import timezone

from . import providers
from .models import Notification, Order, OrderLine, OrderLog, Payment, Product, Promo, RefundRecord, StoreSettings, Variant


class ShopError(Exception):
    pass


class QuoteChanged(ShopError):
    pass


@dataclass
class Entry:
    variant: Variant
    quantity: int
    discount: int = 0

    @property
    def gross(self):
        return self.variant.current_price * self.quantity


@dataclass
class Quote:
    lines: list
    subtotal: int
    discount: int
    delivery: int
    promo: Promo | None

    @property
    def total(self):
        return self.subtotal - self.discount + self.delivery

    def snapshot(self):
        return [self.total, self.delivery, self.promo.code if self.promo else "", [
            [line.variant.pk, line.variant.current_price, line.quantity, line.discount] for line in self.lines
        ]]

    def signed(self, session_key):
        return signing.dumps([session_key, self.snapshot()], salt="checkout-quote")


def offer_available(store):
    return bool(store and not store.maintenance and (not settings.PRODUCTION or (
        store.seller_ready and store.seller_text and store.privacy_text and store.return_text
        and store.dispatch_text and (store.support_email or store.support_telegram)
    )))


def price_cart(cart, code="", *, lock=False, store=None):
    if not cart or len(cart) > 40:
        raise ShopError("Добавьте товары в корзину")
    products = Product.objects.public().prefetch_related("images")
    variants = Variant.objects.filter(pk__in=cart, active=True, product__in=products).order_by("pk")
    if lock:
        variants = variants.select_for_update()
    variants = list(variants.prefetch_related(Prefetch("product", queryset=products)))
    if len(variants) != len(cart):
        raise ShopError("В корзине есть снятый с продажи товар. Обновите корзину.")
    entries = []
    for variant in variants:
        quantity = cart[str(variant.pk)]
        if not isinstance(quantity, int) or not 1 <= quantity <= min(variant.available, 25):
            raise ShopError(f"Недостаточно товара «{variant.product.name}», {variant.color}, {variant.size}.")
        entries.append(Entry(variant, quantity))

    subtotal = sum(line.gross for line in entries)
    promo = None
    eligible = [line for line in entries if line.variant.sale_price is None]
    discount = 0
    if code:
        promos = Promo.objects.filter(code=code.strip().upper(), enabled=True)
        if lock:
            promos = promos.select_for_update()
        promo = promos.first()
        now = timezone.now()
        if (not promo or (promo.starts and promo.starts > now) or (promo.ends and promo.ends <= now)
                or promo.minimum > subtotal or not eligible):
            raise ShopError("Промокод недоступен для этой корзины")
        if promo.max_uses is not None and promo.order_set.filter(promo_slot=True).count() >= promo.max_uses:
            raise ShopError("Лимит использований промокода исчерпан")
        base = sum(line.gross for line in eligible)
        discount = min(base, promo.amount or base * promo.percent // 100)
        remainder = discount
        for line in eligible:
            line.discount = discount * line.gross // base
            remainder -= line.discount
        for line in eligible[:remainder]:
            line.discount += 1
    store = store or StoreSettings.objects.filter(pk=1).first()
    if store is None or store.delivery_fee is None:
        raise ShopError("Тариф доставки пока недоступен")
    delivery = store.delivery_fee
    if store.free_delivery_from is not None and subtotal - discount >= store.free_delivery_from:
        delivery = 0
    return Quote(entries, subtotal, discount, delivery, promo)


def get_previous_order(key, session_key):
    order = Order.objects.filter(checkout_key=key).first()
    if order and order.session_key != session_key:
        raise ShopError("Начните оформление заново")
    return order


@transaction.atomic
def reserve_order(cart, data, pickup, *, key, session_key, customer=None, notify_email=True):
    existing = get_previous_order(key, session_key)
    if existing:
        return existing
    store = StoreSettings.objects.filter(pk=1).first()
    if not offer_available(store):
        raise ShopError("Сейчас магазин не принимает новые заказы")
    try:
        quote = price_cart(cart, data["promo"], lock=True, store=store)
    except ShopError:
        existing = get_previous_order(key, session_key)
        if existing:
            return existing
        raise
    existing = get_previous_order(key, session_key)
    if existing:
        return existing
    try:
        snapshot = signing.loads(data["quote"], salt="checkout-quote", max_age=60 * 60 * 4)
    except signing.BadSignature:
        snapshot = None
    if snapshot != [session_key, quote.snapshot()]:
        raise QuoteChanged("Состав или стоимость изменились. Проверьте сумму и подтвердите заказ.")
    if quote.total <= 0:
        raise ShopError("Сумма к оплате должна быть больше нуля")
    promo = quote.promo
    try:
        with transaction.atomic():
            order = Order.objects.create(
                checkout_key=key, session_key=session_key, customer=customer, email=data["email"],
                nickname=data["nickname"], recipient=data["recipient"], phone=data["phone"],
                pickup_code=pickup.code, pickup_city=pickup.city, pickup_address=pickup.address,
                merchandise=quote.subtotal, discount=quote.discount, delivery=quote.delivery, total=quote.total,
                promo=promo, promo_code=promo.code if promo else "", promo_blogger=promo.blogger if promo else "",
                promo_slot=bool(promo), reserved_until=timezone.now() + timedelta(minutes=settings.RESERVATION_MINUTES),
                test=settings.ADAPTERS == "local" or settings.YOOKASSA_TEST,
            )
    except IntegrityError:
        existing = get_previous_order(key, session_key)
        if existing:
            return existing
        raise
    for line in quote.lines:
        variant = line.variant
        photos = list(variant.product.images.all())
        photo = next((image for image in photos if image.color == variant.color), photos[0] if photos else None)
        OrderLine.objects.create(
            order=order, variant=variant, name=variant.product.name, sku=variant.sku, color=variant.color,
            size=variant.size, unit_price=variant.current_price, quantity=line.quantity, discount=line.discount,
            photo=photo.image.name if photo else "",
        )
        before = variant.available
        variant.reserved += line.quantity
        variant.save(update_fields=["reserved"])
        inventory_events(variant, before)
    OrderLog.objects.create(order=order, action="Оформлен")
    if not notify_email:
        return order
    queue(f"order:{order.pk}:created:email", "email", order.email, {
        "subject": f"{order} · LR STREET",
        "text": f"{order} ожидает оплаты. Статус заказа: {providers.order_url(order)}",
    }, order)
    return order


def queue(key, channel, recipient, payload, order=None):
    if recipient:
        return Notification.objects.get_or_create(
            key=key, defaults={"channel": channel, "recipient": recipient, "payload": payload, "order": order},
        )[0]
    return None


def staff_targets():
    return {"group": settings.TELEGRAM_GROUP_CHAT_ID, "owner": settings.TELEGRAM_OWNER_CHAT_ID}


def rub(amount):
    if amount < 0:
        return "−" + rub(-amount)
    whole, cents = divmod(amount, 100)
    number = f"{whole:,}".replace(",", " ")
    return f"{number},{cents:02d} ₽" if cents else f"{number} ₽"


def staff_message(order):
    lines = [f"LR STREET · {order} · {order.get_payment_state_display().upper()}",
             order.get_state_display(), ""]
    for line in order.lines.all():
        lines.append(f"{line.name} · {line.color} · {line.size} · {line.quantity} × {rub(line.unit_price)}")
    lines.append(f"Товары {rub(order.merchandise)}")
    if order.discount:
        lines.append(f"Скидка {rub(order.discount)}")
    lines.extend([f"Доставка {rub(order.delivery)}", f"Оплачено {rub(order.total)}",
                  f"СДЭК · ПВЗ {order.pickup_code}", order.pickup_address])
    order_admin = settings.PUBLIC_BASE_URL + reverse("admin:shop_order_change", args=[order.pk])
    row = []
    if order.state == Order.State.NEW:
        row.append({"text": "Принять", "callback_data": f"accept:{order.pk}"})
    if order.state in {Order.State.NEW, Order.State.PACKING}:
        row.append({"text": "Отправлено", "url": order_admin + "#order-workflow"})
        row.append({"text": "Отменить", "callback_data": f"askcancel:{order.pk}"})
    return {"text": "\n".join(lines), "reply_markup": {"inline_keyboard": [
        *([row] if row else []), [{"text": "Открыть заказ в админке", "url": order_admin}],
    ]}}


def state_notice(order, event):
    key = f"order:{order.pk}:{event}"
    text = f"{order} · {order.get_state_display()}"
    if event == "paid":
        text = f"{order} оплачен. Сумма {rub(order.total)}."
    if order.tracking:
        text += f"\nТрек СДЭК: {order.tracking}"
    if event.startswith("cancel-rejected"):
        text += f"\nЗапрос отмены отклонён. {order.cancel_reason}"
    if event.startswith("refund"):
        text += f"\n{order.get_refund_state_display()}: {rub(order.refunded_amount)}"
    queue(f"{key}:email", "email", order.email, {
        "subject": f"{order} · LR STREET", "text": f"{text}\n{providers.order_url(order)}",
    }, order)
    queue(f"{key}:customer-tg", "customer-tg", order.telegram_chat, {"text": text}, order)
    if event == "paid":
        for name, recipient in staff_targets().items():
            queue(f"order:{order.pk}:paid:{name}", "staff-tg", recipient, staff_message(order), order)
    elif order.paid_at:
        for name, recipient in staff_targets().items():
            queue(f"{key}:edit:{name}", "edit-tg", recipient, {"source": f"order:{order.pk}:paid:{name}"}, order)
    if event.startswith("cancel-request"):
        queue(f"{key}:owner", "telegram", settings.TELEGRAM_OWNER_CHAT_ID, {
            "text": f"{order} · запрошена отмена. {settings.PUBLIC_BASE_URL}{reverse('admin:shop_order_change', args=[order.pk])}",
        }, order)


def inventory_events(variant, before):
    after = variant.available
    if after > variant.low_stock_threshold and variant.low_notified:
        variant.low_notified = False
        variant.save(update_fields=["low_notified"])
    if before > variant.low_stock_threshold >= after and not variant.low_notified:
        variant.low_notified = True
        variant.save(update_fields=["low_notified"])
        queue(f"low:{variant.pk}:{timezone.now().isoformat()}", "telegram", settings.TELEGRAM_OWNER_CHAT_ID, {
            "text": f"Малый остаток · {variant} · {variant.sku} · {after} шт.",
        })
    if before == 0 < after and variant.active and Product.objects.public().filter(pk=variant.product_id).exists():
        for subscriber in variant.subscriptions.filter(active=True, confirmed=True, notified=False).select_for_update():
            subscriber.notified = True
            subscriber.save(update_fields=["notified"])
            path = reverse("product", args=[variant.product.slug])
            unsubscribe = reverse("subscription_action", args=["unsubscribe", subscriber.token])
            queue(f"stock:{subscriber.pk}:{subscriber.token}", "email", subscriber.email, {
                "subject": "Ваш размер снова в наличии · LR STREET",
                "text": f"{variant}\n{settings.PUBLIC_BASE_URL}{path}\nОтписаться: {settings.PUBLIC_BASE_URL}{unsubscribe}",
                "subscription": subscriber.pk,
                "subscription_token": subscriber.token,
            })


def change_stock(order, action):
    lines = list(order.lines.order_by("variant_id"))
    variants = {variant.pk: variant for variant in Variant.objects.select_for_update()
                .filter(pk__in=[line.variant_id for line in lines]).order_by("pk")}
    if len(variants) != len(lines):
        raise ShopError("Нужна сверка остатков заказа")
    for line in lines:
        variant = variants[line.variant_id]
        before = variant.available
        if action in {"release", "sell"}:
            variant.reserved -= line.quantity
        if action == "sell":
            variant.stock -= line.quantity
        if action == "return":
            variant.stock += line.quantity
        variant.save(update_fields=["reserved", "stock"])
        inventory_events(variant, before)


def begin_payment(order):
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if order.payment_state != Order.PaymentState.WAIT or not order.reserve_active or order.reserved_until <= timezone.now():
            raise ShopError("Этот заказ больше не ожидает оплаты")
        if order.state == Order.State.PAUSED:
            raise ShopError("Оформление остановлено запросом отмены")
        payment = order.payments.exclude(state=Payment.State.CANCELED).order_by("-pk").first()
        if payment is None:
            payment = Payment.objects.create(order=order)
        if payment.provider_id and payment.confirmation_url:
            return payment.confirmation_url
        if (payment.state == Payment.State.REVIEW or payment.created < timezone.now() - timedelta(hours=23)):
            raise ShopError("Платёж требует сверки сотрудником")
    response = providers.create_payment(payment)
    identifier = response.get("id", "")
    url = (response.get("confirmation") or {}).get("confirmation_url", "")
    if not isinstance(url, str) or not providers.safe_confirmation(url) or not valid_provider_id(identifier):
        raise providers.ProviderError("ЮKassa не вернула подтверждение оплаты", uncertain=True)
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.provider_id and payment.provider_id != identifier:
            payment.problem = "Разные идентификаторы при повторе платежа"
            payment.save(update_fields=["problem"])
            return payment.confirmation_url
        payment.provider_id = identifier
        payment.confirmation_url = url
        if payment.state == Payment.State.NEW:
            payment.state = Payment.State.PENDING
        payment.save(update_fields=["provider_id", "confirmation_url", "state"])
    return url


def valid_provider_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9-]{1,64}", value) is not None


def amount_matches(value, amount):
    try:
        return value.get("currency") == "RUB" and Decimal(value.get("value", "")) == Decimal(amount) / 100
    except (AttributeError, TypeError, InvalidOperation):
        return False


@transaction.atomic
def reconcile(payment_id, data):
    linked = Payment.objects.filter(provider_id=payment_id).values_list("order_id", flat=True).first()
    if not linked:
        raise ShopError("Попытка платежа ещё не зарегистрирована")
    order = Order.objects.select_for_update().get(pk=linked)
    payment = Payment.objects.select_for_update().get(provider_id=payment_id)
    status = data.get("status")
    metadata = data.get("metadata") or {}
    if (data.get("id") != payment_id or str(metadata.get("order_id")) != str(order.pk)
            or metadata.get("attempt") != str(payment.idempotency)
            or not amount_matches(data.get("amount"), order.total) or data.get("test") is not order.test
            or status not in {"pending", "waiting_for_capture", "succeeded", "canceled"}):
        payment.problem = "Ответ провайдера не совпал с данными заказа"
        payment.save(update_fields=["problem"])
        if order.payment_state != Order.PaymentState.PAID:
            order.payment_state = Order.PaymentState.REVIEW
            order.save(update_fields=["payment_state"])
        return order
    if status in {"pending", "waiting_for_capture"} or payment.state == Payment.State.PAID:
        return order
    if status == "succeeded":
        if order.paid_at or not order.reserve_active or order.state == Order.State.CANCELED:
            payment.state = Payment.State.REVIEW
            payment.problem = "Поздняя или повторная успешная оплата"
            payment.save(update_fields=["state", "problem"])
            if not order.paid_at:
                order.payment_state = Order.PaymentState.REVIEW
                order.save(update_fields=["payment_state"])
            return order
        change_stock(order, "sell")
        order.payment_state = Order.PaymentState.PAID
        order.paid_at = timezone.now()
        order.reserve_active = False
        payment.state = Payment.State.PAID
        payment.problem = ""
        payment.save(update_fields=["state", "problem"])
        order.save(update_fields=["payment_state", "paid_at", "reserve_active"])
        OrderLog.objects.create(order=order, action="Оплачен")
        state_notice(order, "paid")
        if not order.test:
            from .tracking import record_event
            record_event(order.session_key, "paid")
    else:
        if payment.state == Payment.State.CANCELED:
            return order
        payment.state = Payment.State.CANCELED
        payment.save(update_fields=["state"])
        if order.reserve_active and not order.payments.exclude(pk=payment.pk).exclude(state=Payment.State.CANCELED).exists():
            release_order(order)
    return order


def local_payment_result(payment, succeeded):
    return {
        "id": payment.provider_id, "status": "succeeded" if succeeded else "canceled",
        "metadata": {"order_id": str(payment.order_id), "attempt": str(payment.idempotency)},
        "amount": {"value": providers.provider_amount(payment.order.total), "currency": "RUB"}, "test": True,
    }


def release_order(order):
    if order.reserve_active:
        change_stock(order, "release")
    order.reserve_active = False
    order.promo_slot = False
    order.payment_state = Order.PaymentState.CANCELED
    order.state = Order.State.CANCELED
    order.save(update_fields=["reserve_active", "promo_slot", "payment_state", "state"])
    log = OrderLog.objects.create(order=order, action="Платёж отменён")
    state_notice(order, f"canceled-{log.pk}")


@transaction.atomic
def register_refund(refund_id, data):
    if data.get("id") != refund_id or data.get("status") != "succeeded":
        return
    payment = Payment.objects.filter(provider_id=data.get("payment_id"), state=Payment.State.PAID).first()
    if not payment:
        raise ShopError("Возврат требует сверки исходной оплаты")
    order = Order.objects.select_for_update().get(pk=payment.order_id)
    if RefundRecord.objects.filter(provider_id=refund_id).exists():
        return
    try:
        amount = Decimal(data["amount"]["value"]) * 100
        if not amount.is_finite() or amount != amount.to_integral_value():
            raise InvalidOperation
    except (KeyError, TypeError, InvalidOperation) as exc:
        raise ShopError("Сумма возврата требует сверки") from exc
    if not amount_matches(data.get("amount"), int(amount)) or not 0 < amount <= order.total - order.refunded_amount:
        raise ShopError("Сумма возврата требует сверки")
    RefundRecord.objects.create(order=order, provider_id=refund_id, amount=int(amount))
    order.refunded_amount += int(amount)
    order.refund_state = Order.Refund.DONE if order.refunded_amount == order.total else Order.Refund.PARTIAL
    fields = ["refunded_amount", "refund_state"]
    if order.refund_state == Order.Refund.DONE and order.state not in {Order.State.SHIPPED, Order.State.DONE}:
        order.state = Order.State.CANCELED
        order.promo_slot = False
        fields.extend(["state", "promo_slot"])
    order.save(update_fields=fields)
    log = OrderLog.objects.create(order=order, action="Возврат подтверждён", detail=rub(int(amount)))
    state_notice(order, f"refund-{log.pk}")
