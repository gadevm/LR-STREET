from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from shop.models import Notification, Order, Payment


class Command(BaseCommand):
    help = "Проверка очереди и оплат для мониторинга. Выводит только счётчики."

    def handle(self, *args, **options):
        now = timezone.now()
        overdue = Order.objects.filter(reserve_active=True, reserved_until__lt=now - timedelta(minutes=15)).count()
        disputed = Payment.objects.filter(Q(state=Payment.State.REVIEW) | ~Q(problem="")).count()
        queue = Notification.objects.filter(
            Q(state__in=[Notification.State.REVIEW, Notification.State.FAILED])
            | Q(state=Notification.State.WAIT, due__lt=now - timedelta(minutes=15))
            | Q(state=Notification.State.SENDING, due__lt=now),
        ).count()
        self.stdout.write(f"Просроченные резервы {overdue} · сверка оплат {disputed} · очередь {queue}")
        if overdue or disputed or queue:
            raise CommandError("Требуется проверка в админке")
