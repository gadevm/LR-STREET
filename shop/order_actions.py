import re

from django.db import transaction
from django.utils import timezone

from .commerce import ShopError, change_stock, release_order, state_notice
from .models import Employee, Order, OrderLog, Payment


def employee_role(user):
    if not user or not user.is_authenticated or not user.is_active or not user.is_staff:
        return None
    if user.is_superuser:
        return Employee.Role.OWNER
    employee = Employee.objects.filter(user=user).first()
    return employee.role if employee else None


def visible_orders(user, queryset=None):
    from django.db.models import Q

    queryset = Order.objects.all() if queryset is None else queryset
    role = employee_role(user)
    if role == Employee.Role.MANAGER:
        return queryset.filter(Q(assigned=user) | Q(assigned__isnull=True, state=Order.State.NEW, paid_at__isnull=False))
    return queryset if role else queryset.none()


@transaction.atomic
def transition(order_id, action, *, user=None, detail="", tracking=""):
    order = Order.objects.select_for_update().get(pk=order_id)
    role = employee_role(user)
    if action != "customer-cancel" and (not role or not visible_orders(user).filter(pk=order_id).exists()):
        raise ShopError("Действие недоступно")
    if action in {"approve", "reject", "restock"} and role != Employee.Role.OWNER:
        raise ShopError("Действие доступно владельцу")
    previous = order.state
    if action == "accept":
        if order.payment_state != Order.PaymentState.PAID or previous != Order.State.NEW:
            raise ShopError("Заказ уже принят или недоступен для сборки")
        order.state = Order.State.PACKING
        order.assigned = user
        title = "Принят в сборку"
    elif action == "ship":
        if order.payment_state != Order.PaymentState.PAID or previous != Order.State.PACKING:
            raise ShopError("Отправка доступна для оплаченного заказа в сборке")
        if not re.fullmatch(r"[A-Za-z0-9-]{5,50}", tracking):
            raise ShopError("Введите действительный трек-номер")
        order.tracking = tracking
        order.state = Order.State.SHIPPED
        title = "Отправлен"
    elif action == "finish":
        if previous != Order.State.SHIPPED:
            raise ShopError("Завершить можно отправленный заказ")
        order.state = Order.State.DONE
        title = "Завершён"
    elif action in {"cancel", "customer-cancel"}:
        if previous not in {Order.State.NEW, Order.State.PACKING} or not detail.strip():
            raise ShopError("Укажите причину. Отмена доступна до отправки.")
        order.cancel_reason = detail.strip()[:500]
        order.before_pause = previous
        order.state = Order.State.PAUSED
        title = "Отмена запрошена"
        action = "cancel-request"
        if (not order.paid_at and order.reserve_active
                and not order.payments.exclude(state=Payment.State.CANCELED).exists()):
            release_order(order)
            title = "Неоплаченный заказ отменён"
    elif action == "approve":
        if previous != Order.State.PAUSED or order.payment_state != Order.PaymentState.PAID:
            raise ShopError("Дождитесь сверки оплаты по запросу отмены")
        order.state = Order.State.CANCELED
        order.refund_state = Order.Refund.WAIT
        title = "Отмена одобрена"
    elif action == "reject":
        if previous != Order.State.PAUSED or not detail.strip():
            raise ShopError("Укажите причину отклонения запроса")
        order.state = order.before_pause or Order.State.NEW
        order.before_pause = ""
        order.cancel_reason = detail.strip()[:500]
        title = "Отмена отклонена"
        action = "cancel-rejected"
    elif action == "restock":
        if (order.refund_state != Order.Refund.DONE or order.stock_returned or
                previous not in {Order.State.CANCELED, Order.State.DONE, Order.State.SHIPPED}):
            raise ShopError("Пополнение доступно один раз после полного возврата")
        change_stock(order, "return")
        order.stock_returned = True
        title = "Возврат товара на склад подтверждён"
    else:
        raise ShopError("Неизвестное действие")
    order.save(update_fields=[
        "state", "assigned", "tracking", "before_pause", "cancel_reason", "refund_state", "stock_returned",
    ])
    log = OrderLog.objects.create(order=order, actor=user, action=title, detail=detail.strip()[:500])
    state_notice(order, f"{action}-{log.pk}")
    return order
