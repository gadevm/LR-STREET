"""Private-chat storefront. Keep the existing order notification webhook separate."""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import bot_orders, providers
from .commerce import ShopError
from .models import BotFile, BotInvoice, BotReceipt, Order, Product, StoreSettings


def button(label, action):
    return [{"text": label[:60], "callback_data": action}]


def price(amount):
    return f"{amount // 100} ₽" if amount % 100 == 0 else f"{amount / 100:.2f} ₽"


def page_rows(query, page, prefix, render):
    start = min(page, 100000) * 6
    items = list(query[start : start + 7])
    rows = [render(item) for item in items[:6]]
    nav = []
    if page:
        nav += button("‹ Назад", f"{prefix}:{page - 1}")
    if len(items) > 6:
        nav += button("Далее ›", f"{prefix}:{page + 1}")
    return rows + ([nav] if nav else [])


class Store:
    def __init__(self, api, admins, support, terms):
        self.api, self.admins = api, admins
        self.support, self.terms = support, terms

    def send(self, uid, text, rows=None):
        keys = list(rows or [])
        keys.append(button("⌂ Меню", "home"))
        self.api("sendMessage", chat_id=uid, text=text[:4096], reply_markup={"inline_keyboard": keys})

    def handle(self, update):
        if "pre_checkout_query" in update:
            q = update["pre_checkout_query"]
            if q["invoice_payload"].startswith("lr:"):
                ok = bot_orders.approve(q)
                return self.api(
                    "answerPreCheckoutQuery",
                    pre_checkout_query_id=q["id"],
                    ok=ok,
                    **({} if ok else {"error_message": "Счёт устарел. Проверьте /orders."}),
                )
            return self.checkout(q)
        cb = update.get("callback_query", {})
        msg = cb.get("message") or update.get("message", {})
        uid = (cb or msg).get("from", {}).get("id")
        if not uid or msg.get("chat", {}).get("type") != "private" or msg["chat"]["id"] != uid:
            return
        if cb:
            self.api("answerCallbackQuery", callback_query_id=cb["id"])
        if "successful_payment" in msg:
            payment = msg["successful_payment"]
            if payment["invoice_payload"].startswith("lr:"):
                from .bot_shop import notify

                try:
                    sale = bot_orders.capture(uid, payment)
                except ShopError:
                    for admin in self.admins:
                        self.send(admin, f"Сверьте платёж ЮKassa {payment.get('provider_payment_charge_id')}")
                    return self.send(uid, "Платёж требует сверки. Свяжитесь с /support.")
                if sale:
                    notify(self, sale)
                return
            return self.paid(uid, payment)
        if "refunded_payment" in msg:
            BotReceipt.objects.filter(
                invoice__buyer=uid, charge=msg["refunded_payment"]["telegram_payment_charge_id"]
            ).update(refunded=True)
            return
        raw = cb.get("data") or msg.get("text", "").strip()
        action, _, arg = raw.partition(":")
        n = int(arg) if arg.isascii() and arg.isdigit() and len(arg) <= 16 else 0
        if action in ("/paysupport", "/support", "/help"):
            return self.send(uid, f"Поддержка LR STREET\n{self.support}\nУкажите номер заказа из /orders.")
        from .bot_shop import Shopping

        if not cb and not raw.startswith("/") and "document" not in msg:
            try:
                return Shopping(self, uid).dispatch("", "", msg, False)
            except (ShopError, providers.ProviderError) as error:
                return self.send(
                    uid, str(error), [button("Корзина", "cart"), button("Поддержка", "/support")]
                )
        if action == "/terms":
            return self.send(uid, self.terms or "Продажа файлов отключена.")
        if uid in self.admins and (action.startswith("admin") or action == "/admin" or "document" in msg):
            return self.admin(uid, action, n, msg)
        if action in ("/purchases", "mine"):
            receipts = (
                BotReceipt.objects.filter(invoice__buyer=uid, refunded=False)
                .select_related("invoice__item")
                .order_by("-pk")
            )
            rows = page_rows(
                receipts, n, "mine", lambda r: button(f"№{r.pk} · {r.invoice.item.title}", f"file:{r.pk}")
            )
            return self.send(uid, "Мои покупки" if rows else "Покупок пока нет.", rows)
        if action == "file":
            receipt = BotReceipt.objects.filter(pk=n, invoice__buyer=uid, refunded=False).first()
            return self.deliver(receipt) if receipt else self.send(uid, "Покупка недоступна.")
        if (
            action in ("digital", "info", "buy")
            and StoreSettings.objects.filter(pk=1, maintenance=True).exists()
        ):
            return self.send(uid, "Магазин на техобслуживании. Покупки доступны в /purchases.")
        if self.terms and action == "digital":
            rows = page_rows(
                BotFile.objects.filter(listed=True).order_by("-pk"),
                n,
                "digital",
                lambda f: button(f"{f.title} · ⭐ {f.stars}", f"info:{f.pk}"),
            )
            return self.send(uid, "Цифровые файлы" if rows else "Файлов пока нет.", rows)
        if self.terms and action in ("info", "buy"):
            item = BotFile.objects.filter(pk=n, listed=True).first()
            if not item:
                return self.send(uid, "Файл снят с продажи.")
            if BotReceipt.objects.filter(invoice__buyer=uid, invoice__item=item, refunded=False).exists():
                return self.send(uid, "Уже куплено. Скачать в /purchases.")
            if action == "info":
                return self.send(
                    uid,
                    f"{item.title} · ⭐ {item.stars}\nФайл придёт в этот чат.\n\n{self.terms}",
                    [button("Принимаю условия · Купить", f"buy:{n}")],
                )
            inv = BotInvoice.objects.create(buyer=uid, item=item, stars=item.stars)
            return self.api(
                "sendInvoice",
                chat_id=uid,
                title=item.title,
                description="Цифровой файл LR STREET в этом чате",
                payload=inv.payload,
                provider_token="",
                currency="XTR",
                start_parameter="store",
                prices=[{"label": item.title, "amount": inv.stars}],
            )
        try:
            return Shopping(self, uid).dispatch(action, arg, msg, bool(cb))
        except (ShopError, providers.ProviderError) as error:
            return self.send(uid, str(error), [button("Корзина", "cart"), button("Мои заказы", "orders")])

    def checkout(self, q):
        ok = False
        with transaction.atomic():
            item_id = (
                BotInvoice.objects.filter(payload=q["invoice_payload"])
                .values_list("item_id", flat=True)
                .first()
            )
            item = BotFile.objects.select_for_update().filter(pk=item_id, listed=True).first()
            if item and self.terms and q["currency"] == "XTR" and q["total_amount"] == item.stars:
                uid = q["from"]["id"]
                invoices = BotInvoice.objects.filter(buyer=uid, item=item)
                now = timezone.now()
                busy = (
                    invoices.filter(botreceipt__refunded=False).exists()
                    or invoices.exclude(checkout__in=["", q["id"]])
                    .filter(created__gte=now - timedelta(minutes=30), botreceipt__isnull=True)
                    .exists()
                )
                if not busy and not StoreSettings.objects.filter(pk=1, maintenance=True).exists():
                    ok = bool(
                        invoices.filter(
                            payload=q["invoice_payload"],
                            stars=item.stars,
                            checkout__in=["", q["id"]],
                            created__gte=now - timedelta(minutes=15),
                            botreceipt__isnull=True,
                        ).update(checkout=q["id"])
                    )
        self.api(
            "answerPreCheckoutQuery",
            pre_checkout_query_id=q["id"],
            ok=ok,
            **(
                {}
                if ok
                else {"error_message": "Счёт недоступен. Проверьте /purchases или откройте каталог заново."}
            ),
        )

    def paid(self, uid, payment):
        charge = payment["telegram_payment_charge_id"]
        with transaction.atomic():
            inv = (
                BotInvoice.objects.select_for_update()
                .filter(payload=payment["invoice_payload"], buyer=uid, stars=payment["total_amount"])
                .exclude(checkout="")
                .first()
            )
            if not inv or payment["currency"] != "XTR":
                return self.send(uid, "Платёж требует сверки. Обратитесь в /paysupport.")
            receipt, _ = BotReceipt.objects.get_or_create(invoice=inv, defaults={"charge": charge})
        if receipt.charge != charge:
            return self.send(uid, "Повторный платёж. Обратитесь в /paysupport.")
        if not receipt.delivered and not receipt.refunded:
            try:
                self.deliver(receipt)
            except OSError:
                # The receipt is durable. A blocked chat must not stall other payments.
                self.send_retry_notice(uid)

    def send_retry_notice(self, uid):
        try:
            self.send(uid, "Платёж принят. Получите файл через /purchases или напишите в /paysupport.")
        except OSError:
            pass

    def deliver(self, receipt):
        inv = receipt.invoice
        self.api(
            "sendDocument",
            chat_id=inv.buyer,
            document=inv.item.file_id,
            caption=f"LR STREET · {inv.item.title} · №{receipt.pk}\nСкачать повторно — /purchases",
        )
        BotReceipt.objects.filter(pk=receipt.pk).update(delivered=True)

    def admin(self, uid, action, n, msg):
        if "document" in msg:
            amount, _, title = msg.get("caption", "").strip().partition(" ")
            if not (
                amount.isascii()
                and amount.isdigit()
                and len(amount) <= 4
                and 1 <= int(amount) <= 9999
                and 1 <= len(title.strip()) <= 32
            ):
                return self.send(
                    uid, "Подпись к документу — цена в Stars и название до 32 символов. Пример «50 Лукбук»."
                )
            item = BotFile.objects.create(
                title=title.strip(), stars=int(amount), file_id=msg["document"]["file_id"]
            )
            return self.send(
                uid,
                f"Черновик · {item.title} · ⭐ {item.stars}",
                [button("Опубликовать", f"admin_on:{item.pk}")],
            )
        if action in ("admin_on", "admin_off"):
            BotFile.objects.filter(pk=n).update(listed=action == "admin_on")
            action, n = "admin_files", 0
        if action == "admin_files":
            rows = page_rows(
                BotFile.objects.order_by("-pk"),
                n,
                action,
                lambda f: button(
                    ("Скрыть" if f.listed else "Показать") + f" · {f.title} · {f.stars} ⭐",
                    ("admin_off:" if f.listed else "admin_on:") + str(f.pk),
                ),
            )
            return self.send(
                uid,
                "Для добавления отправьте документ с подписью «50 Лукбук».",
                rows + [button("Управление", "admin")],
            )
        if action == "admin_sales":
            sales = BotReceipt.objects.filter(refunded=False).select_related("invoice__item").order_by("-pk")
            rows = page_rows(
                sales,
                n,
                action,
                lambda r: button(
                    f"№{r.pk} · {r.invoice.item.title} · ⭐ {r.invoice.stars}", f"admin_review:{r.pk}"
                ),
            )
            return self.send(uid, "Покупки файлов · выберите для возврата", rows)
        if action in ("admin_review", "admin_refund"):
            sale = BotReceipt.objects.filter(pk=n, refunded=False).first()
            if not sale:
                return self.send(uid, "Нет активной покупки.")
            if action == "admin_review":
                return self.send(
                    uid,
                    f"Вернуть ⭐ {sale.invoice.stars} за покупку №{n}? Уже скачанный файл останется у покупателя.",
                    [button("Подтвердить возврат", f"admin_refund:{n}")],
                )
            self.api("refundStarPayment", user_id=sale.invoice.buyer, telegram_payment_charge_id=sale.charge)
            sale.refunded = True
            sale.save(update_fields=["refunded"])
            return self.send(uid, "Возврат выполнен.")
        if action in ("admin_pin", "admin_unpin"):
            Product.objects.public().filter(pk=n).update(featured=action == "admin_pin")
            action, n = "admin_clothes", 0
        if action == "admin_clothes":
            rows = page_rows(
                Product.objects.public(),
                n,
                action,
                lambda p: button(
                    ("Убрать из хитов · " if p.featured else "В хиты · ") + p.name,
                    ("admin_unpin:" if p.featured else "admin_pin:") + str(p.pk),
                ),
            )
            return self.send(uid, "Хиты на сайте и в боте", rows + [button("Управление", "admin")])
        if action == "admin_orders":
            lines = [
                f"№{o.pk} · {price(o.total)} · {o.get_payment_state_display()} · {o.get_state_display()}"
                for o in Order.objects.order_by("-pk")[:10]
            ]
            return self.send(uid, "\n".join(lines) or "Заказов пока нет.", [button("Управление", "admin")])
        self.send(
            uid,
            f"LR STREET / Управление\nМоделей на витрине — {Product.objects.public().count()}\n"
            f"Продажа файлов — {'включена' if self.terms else 'выключена'}",
            [
                button("Заказы бота", "manage"),
                button("Товары и склад", "stock"),
                button("Добавить модель", "stocknew"),
                button("Хиты одежды", "admin_clothes"),
                button("Последние заказы сайта", "admin_orders"),
                button("Управлять файлами", "admin_files"),
                button("Оплаты и возвраты ⭐", "admin_sales"),
            ],
        )
