import os
import time
from datetime import timedelta

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.utils import timezone

from shop.models import StoreChat
from shop.storefront_bot import Store


class TelegramError(OSError):
    pass


class Command(BaseCommand):
    help = "Запуск отдельного бота витрины LR STREET"

    def handle(self, *args, **options):
        token = os.getenv("STOREFRONT_TOKEN", "").strip()
        admins = {int(i) for i in os.getenv("STOREFRONT_ADMINS", "").split(",") if i.strip().isdigit()}
        support = os.getenv("STOREFRONT_SUPPORT", "").strip()
        terms = os.getenv("STOREFRONT_TERMS", "").strip()
        if (
            not token
            or token == settings.TELEGRAM_BOT_TOKEN
            or not admins
            or not support
            or len(terms) > 3500
        ):
            raise CommandError(
                "Проверьте отдельный токен витрины, ID администраторов, поддержку и длину условий."
            )

        def api(method, **data):
            photo = data.pop("photo", None)
            body = {"files": {"photo": photo}, "data": data} if photo else {"json": data}
            try:
                response = requests.post(
                    f"https://api.telegram.org/bot{token}/{method}",
                    timeout=(4, 35 if method == "getUpdates" else 10),
                    **body,
                )
                result = response.json()
            except (requests.RequestException, ValueError):
                raise TelegramError(method) from None
            if not result.get("ok"):
                raise TelegramError(method, result.get("error_code"))
            return result["result"]

        bot = Store(api, admins, support, terms)
        if api("getWebhookInfo").get("url"):
            raise CommandError("У этого бота уже настроен webhook. Используйте отдельного бота.")
        api(
            "setMyCommands",
            commands=[
                {"command": cmd, "description": label}
                for cmd, label in (
                    ("start", "Главное меню"),
                    ("catalog", "Коллекция"),
                    ("cart", "Корзина"),
                    ("orders", "Мои заказы"),
                    ("support", "Поддержка"),
                    ("cancel", "Прервать ввод"),
                )
            ],
        )
        next_cleanup = 0
        offset = 0
        while True:
            try:
                updates = api(
                    "getUpdates",
                    offset=offset,
                    timeout=25,
                    allowed_updates=["message", "callback_query", "pre_checkout_query"],
                )
            except TelegramError:
                self.stderr.write("Сбой получения обновлений. Повтор через 5 секунд.")
                time.sleep(5)
                continue
            if time.monotonic() >= next_cleanup:
                close_old_connections()
                StoreChat.objects.filter(updated__lt=timezone.now() - timedelta(hours=4)).exclude(
                    draft={}
                ).update(draft={}, step="")
                next_cleanup = time.monotonic() + 900
            updates.sort(key=lambda item: "pre_checkout_query" not in item)
            high_water = max((u["update_id"] + 1 for u in updates), default=offset)
            for update in updates:
                close_old_connections()
                try:
                    bot.handle(update)
                except Exception as exc:
                    self.stderr.write(f"Update {update['update_id']} · {type(exc).__name__}")
                    origin = update.get("callback_query", {}).get("message") or update.get("message", {})
                    if origin.get("chat", {}).get("type") == "private" and "successful_payment" not in origin:
                        try:
                            bot.send(
                                origin["chat"]["id"],
                                "Не удалось выполнить действие. Проверьте /orders или обратитесь в /support.",
                            )
                        except TelegramError:
                            pass
                    if "successful_payment" in update.get("message", {}) or "refunded_payment" in update.get(
                        "message", {}
                    ):
                        time.sleep(3)
                        break
            else:
                offset = high_water
