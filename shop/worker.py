from datetime import datetime, timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import connection, transaction
from django.db.models import F, Sum
from django.utils import timezone

from . import providers
from .commerce import (
    ShopError, local_payment_result, queue, reconcile, release_order, rub, staff_message,
)
from .models import (
    EmailChallenge, LocalDelivery, Notification, Order, Payment, RateLimit, RefundRecord, StoreSettings, TelegramUpdate, Variant,
)


def dispatch(job):
    payload = job.payload
    if job.channel == "email":
        if payload.get("subscription"):
            from .models import Subscription
            if not Subscription.objects.filter(
                pk=payload["subscription"], active=True, token=payload.get("subscription_token"),
            ).exists():
                return ""
        send_mail(payload["subject"], payload["text"], settings.DEFAULT_FROM_EMAIL, [job.recipient])
        return ""
    if job.channel == "customer-tg" and (
        job.order.telegram_chat != job.recipient or not job.order.telegram_chat
    ):
        return ""
    method = "sendMessage"
    body = {"chat_id": job.recipient}
    if job.channel == "staff-tg":
        body.update(staff_message(job.order))
    elif job.channel == "edit-tg":
        original = Notification.objects.filter(key=payload["source"]).first()
        if not original or not original.message_id:
            if original and original.state in {Notification.State.WAIT, Notification.State.SENDING}:
                raise providers.ProviderError("Ожидается исходное сообщение", retry_after=45)
            return ""
        method = "editMessageText"
        body.update(staff_message(job.order))
        body["message_id"] = original.message_id
    else:
        body.update(payload)
    if settings.ADAPTERS == "local":
        delivery, _ = LocalDelivery.objects.get_or_create(
            operation=job.key, defaults={"recipient": job.recipient, "body": {"method": method, **body}},
        )
        return str(delivery.pk)
    try:
        result = providers.telegram(method, body)
    except providers.ProviderError as exc:
        if method == "editMessageText" and exc.unchanged:
            # The next event may have already written the same text.
            return str(body["message_id"])
        raise
    return str(result.get("message_id", "")) if isinstance(result, dict) else ""


def has_potential_duplicate(job):
    return job.channel not in {"edit-tg"} and settings.ADAPTERS != "local"


def claim_job():
    with transaction.atomic():
        queryset = Notification.objects.filter(state=Notification.State.WAIT, due__lte=timezone.now()).order_by("due", "pk")
        queryset = queryset.select_for_update(skip_locked=connection.features.has_select_for_update_skip_locked)
        job = queryset.first()
        if job is None:
            return None
        job.state = Notification.State.SENDING
        job.attempts += 1
        job.due = timezone.now() + timedelta(minutes=5)
        job.save(update_fields=["state", "attempts", "due"])
        return job


def process_jobs(limit=100):
    Notification.objects.filter(state=Notification.State.SENDING, due__lt=timezone.now()).update(
        state=Notification.State.REVIEW, problem="Процесс прервался после начала отправки",
    )
    for _ in range(limit):
        job = claim_job()
        if job is None:
            break
        try:
            job.message_id = dispatch(job)
        except (providers.ProviderError, OSError) as exc:
            if isinstance(exc, providers.ProviderError):
                job.problem = str(exc)
                uncertain = exc.uncertain and has_potential_duplicate(job)
                retry = exc.retry_after
            else:
                job.problem = "Почтовый сервис недоступен"
                uncertain = isinstance(exc, TimeoutError) and has_potential_duplicate(job)
                retry = None
            if uncertain:
                job.state = Notification.State.REVIEW
            elif job.attempts >= 9 and retry != 45:
                job.state = Notification.State.FAILED
            else:
                job.state = Notification.State.WAIT
                wait = max(retry or 0, min(3600, 10 * 2 ** min(job.attempts, 9)))
                job.due = timezone.now() + timedelta(seconds=wait)
        else:
            job.state = Notification.State.DONE
            job.problem = ""
        job.save(update_fields=["state", "message_id", "problem", "due"])


def inspect_reservation(order_id):
    order = Order.objects.get(pk=order_id)
    expired = order.reserved_until <= timezone.now() or order.state == Order.State.PAUSED
    payment = order.payments.exclude(state=Payment.State.CANCELED).order_by("-pk").first()
    if not payment:
        if expired:
            with transaction.atomic():
                fresh = Order.objects.select_for_update().get(pk=order_id)
                if (fresh.reserve_active and (fresh.reserved_until <= timezone.now() or fresh.state == Order.State.PAUSED)
                        and not fresh.payments.exclude(state=Payment.State.CANCELED).exists()):
                    release_order(fresh)
        return
    if not payment.provider_id:
        # Retry an interrupted creation with the same key. Keep the reserve if the
        # key is too old or the provider cannot establish the outcome.
        if payment.created < timezone.now() - timedelta(hours=23):
            Payment.objects.filter(pk=payment.pk).update(problem="Срок ключа истёк, требуется сверка")
            return
        if not expired:
            return
        response = providers.create_payment(payment)
        from .commerce import valid_provider_id
        identifier = response.get("id")
        if not valid_provider_id(identifier):
            raise providers.ProviderError("Не удалось сверить платёж")
        with transaction.atomic():
            Order.objects.select_for_update().get(pk=order_id)
            fresh_payment = Payment.objects.select_for_update().get(pk=payment.pk)
            if fresh_payment.provider_id and fresh_payment.provider_id != identifier:
                raise providers.ProviderError("Результат сверки расходится с попыткой")
            fresh_payment.provider_id = identifier
            fresh_payment.save(update_fields=["provider_id"])
        payment.refresh_from_db()
    if settings.ADAPTERS == "local":
        if expired:
            reconcile(payment.provider_id, local_payment_result(payment, False))
        return
    data = providers.get_payment(payment.provider_id)
    order = reconcile(payment.provider_id, data)
    if not expired or not order.reserve_active or order.payment_state == Order.PaymentState.REVIEW:
        return
    if data.get("status") in {"pending", "waiting_for_capture"}:
        providers.cancel_payment(payment)
        reconcile(payment.provider_id, providers.get_payment(payment.provider_id))


def reconcile_reservations(limit=100):
    cutoff = timezone.now() - timedelta(seconds=45)
    orders = Order.objects.filter(reserve_active=True, created__lt=cutoff).order_by("reserved_until")
    for order_id in orders.values_list("pk", flat=True).iterator():
        if limit <= 0:
            break
        try:
            inspect_reservation(order_id)
        except (providers.ProviderError, ShopError):
            Payment.objects.filter(order_id=order_id, problem="").update(problem="Сверка временно недоступна")
        limit -= 1


def daily_report(now=None):
    store = StoreSettings.objects.filter(pk=1, daily_report=True).first()
    if not store:
        return
    local = timezone.localtime(now or timezone.now())
    end = datetime.combine(local.date(), store.daily_report_time, tzinfo=local.tzinfo)
    if end > local:
        end -= timedelta(days=1)
    start = end - timedelta(days=1)
    payments = Order.objects.filter(test=False, paid_at__gte=start, paid_at__lt=end)
    refunds = RefundRecord.objects.filter(order__test=False, refunded_at__gte=start, refunded_at__lt=end)
    total = payments.aggregate(value=Sum("total"))["value"] or 0
    returned = refunds.aggregate(value=Sum("amount"))["value"] or 0
    packing = Order.objects.filter(
        test=False, payment_state=Order.PaymentState.PAID, state__in=[Order.State.NEW, Order.State.PACKING],
    ).count()
    low = Variant.objects.filter(active=True, product__published=True, product__demo=False,
                                 stock__lte=F("reserved") + F("low_stock_threshold")).select_related("product")
    text = [
        f"LR STREET · {start:%d.%m %H:%M} – {end:%d.%m %H:%M} МСК",
        f"Оплат: {payments.count()} · {rub(total)}",
        f"Возвраты: {rub(returned)} · Итого: {rub(total - returned)}",
        f"К сборке: {packing}",
    ]
    text.extend(f"{variant.sku} · {variant} · {variant.available} шт." for variant in low[:20])
    queue(f"daily:{end:%Y-%m-%d}", "telegram", settings.TELEGRAM_OWNER_CHAT_ID, {"text": "\n".join(text)[:3800]})


def cleanup():
    now = timezone.now()
    RateLimit.objects.filter(expires__lt=now - timedelta(days=1)).delete()
    EmailChallenge.objects.filter(expires__lt=now - timedelta(days=1)).delete()
    TelegramUpdate.objects.filter(created__lt=now - timedelta(days=7)).delete()
