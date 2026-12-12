import pyotp
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shop.models import Employee


class Command(BaseCommand):
    help = "Инициализирует или заменяет TOTP сотрудника. Показывает секрет один раз в терминале."

    def add_arguments(self, parser):
        parser.add_argument("username")

    @transaction.atomic
    def handle(self, *args, **options):
        user = get_user_model().objects.filter(username=options["username"], is_staff=True).first()
        if not user:
            raise CommandError("Сотрудник не найден")
        if user.is_superuser:
            employee, _ = Employee.objects.get_or_create(user=user, defaults={"role": Employee.Role.OWNER})
        else:
            try:
                employee = Employee.objects.get(user=user)
            except Employee.DoesNotExist as exc:
                raise CommandError("Назначьте роль в админке") from exc
        employee.otp_secret = pyotp.random_base32()
        employee.otp_last_step = -1
        employee.save(update_fields=["otp_secret", "otp_last_step"])
        self.stdout.write(f"LR STREET / {user.username} — TOTP: {employee.otp_secret}")
