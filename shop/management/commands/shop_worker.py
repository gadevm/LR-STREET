import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from shop.worker import cleanup, daily_report, process_jobs, reconcile_reservations


class Command(BaseCommand):
    help = "Обрабатывает уведомления, сверку оплат, резервы и суточную сводку."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--interval", type=int, default=15)

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            reconcile_reservations()
            daily_report()
            process_jobs()
            cleanup()
            if options["once"]:
                return
            time.sleep(max(1, options["interval"]))
