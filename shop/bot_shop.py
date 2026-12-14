import json
import os
import re
from datetime import timedelta
from io import BytesIO
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import Q
from django.utils import timezone
from PIL import Image

from . import bot_orders as orders
from . import providers
from .commerce import ShopError, price_cart
from .models import Category, Product, StoreChat, StoreSale, StoreSettings, Variant
from .storefront_bot import button, page_rows, price


def row(*pairs):
    return [button(label, data)[0] for label, data in pairs]


def inventory():
    products = Product.objects.public().order_by("-featured", "-created", "-pk")
    return products.exclude(demo=True) if ":LIVE:" in orders.provider() else products


def notify(bot, sale):
    o = sale.order
    text = f"{'ТЕСТ · ' if o.test else ''}LR STREET · №{o.pk}\n{o.get_payment_state_display()} · {o.get_state_display()}\n{price(o.total)}"
    if o.refund_state:
        text += f"\n{o.get_refund_state_display()}"
    if o.tracking:
        text += f"\nСДЭК · {o.tracking}"
    for uid in bot.admins | {sale.buyer_id}:
        try:
            bot.send(uid, text, [button("Открыть заказ", f"order:{o.pk}")])
        except OSError:
            continue


class Shopping:
    def __init__(self, bot, uid):
        self.bot, self.uid = bot, uid
        self.admin = uid in bot.admins
        self.chat, _ = StoreChat.objects.get_or_create(uid=uid)
        if self.chat.updated < timezone.now() - timedelta(hours=4):
            self.chat.draft, self.chat.step = {}, ""
            self.chat.save()

    def send(self, text, rows=None):
        self.bot.send(self.uid, text, rows)

    def prompt(self, step, text, rows=None):
        self.chat.step = step
        self.chat.save()
        self.send(text, rows)

    def dispatch(self, action, arg, msg, callback):
        c = self.chat
        args = arg.split(":")
        n, page = [int(x) if re.fullmatch(r"[0-9]{1,15}", x) else 0 for x in (args + ["0"])[:2]]
        if not callback and c.step and not action.startswith("/"):
            return self.answer(msg)
        if action in ("home", "/start", "/cancel"):
            if c.step == "map":
                self.bot.api(
                    "sendMessage",
                    chat_id=self.uid,
                    text="Оформление прервано. Корзина сохранена.",
                    reply_markup={"remove_keyboard": True},
                )
            c.step, c.draft = "", {}
            c.save()
        if action in (
            "orders",
            "/orders",
            "manage",
            "order",
            "pay",
            "cancelask",
            "cancel",
            "pack",
            "tracking",
            "finish",
            "restore",
            "verifyrefund",
        ):
            return self.order_action(action, n)
        if self.admin and action.startswith("stock"):
            from .bot_stock import manage

            return manage(self, action, n)
        if action == "policy":
            return self.send(os.getenv("STOREFRONT_POLICY") or "Условия пока не добавлены.")
        if StoreSettings.objects.filter(pk=1, maintenance=True).exists():
            return self.send("Витрина временно закрыта. Ваши заказы — /orders.")
        if action in ("catalog", "/catalog"):
            cats = Category.objects.filter(products__in=inventory()).distinct()
            rows = page_rows(cats, n, "catalog", lambda x: button(x.name, f"category:{x.pk}:0"))
            return self.send(
                "LR STREET  /  Коллекция", [row(("Все модели", "all"), ("Поиск", "search"))] + rows
            )
        if action == "search":
            return self.prompt("search", "Введите название модели, цвет, размер или артикул.")
        if action in ("category", "all", "favorites", "results"):
            products = inventory().prefetch_related("variants")
            title = "Коллекция"
            if action == "category":
                products = products.filter(categories=n)
                title = Category.objects.filter(pk=n).values_list("name", flat=True).first() or title
            elif action == "favorites":
                products = products.filter(storechat=c)
                title = "Избранное"
            elif action == "results":
                products = products.filter(
                    Q(name__icontains=c.search)
                    | Q(variants__color__icontains=c.search)
                    | Q(variants__size__iexact=c.search)
                    | Q(variants__sku__icontains=c.search)
                ).distinct()
                title = f"Поиск · {c.search}"

            def card(p):
                values = [v.current_price for v in p.variants.all() if v.active and v.available > 0]
                tag = price(min(values)) if values else "нет в наличии"
                return button(f"{'★ ' if p.featured else ''}{p.name[:34]} · {tag}", f"item:{p.pk}")

            rows = page_rows(products, page, f"{action}:{n}", card)
            self.send(
                title if rows else title + "\nПока ничего нет.",
                rows + [row(("‹ Каталог", "catalog"), ("Корзина", "cart"))],
            )
            return
        if action in ("item", "like", "unlike", "sizes"):
            return self.product(action, n, page)
        if action in ("add", "minus", "remove", "clear", "nopromo", "/cart", "cart"):
            return self.basket(action, n)
        if action == "promo":
            return self.prompt("promo", "Введите промокод.", [button("‹ Корзина", "cart")])
        if action == "checkout":
            orders.ready()
            if StoreSale.objects.filter(buyer=c, order__reserve_active=True).exists():
                return self.send(
                    "Есть неоплаченный заказ. Завершите или отмените его.",
                    [button("Открыть заказы", "orders")],
                )
            price_cart(c.cart, c.promo)
            c.draft = {"nickname": "", "promo": c.promo}
            return self.prompt("recipient", "1 / 4 · Получатель\nВведите фамилию и имя как в документе.")
        if action == "confirm":
            if c.step != "review" or c.draft.get("key") != arg:
                raise ShopError("Эта кнопка устарела. Проверьте /orders.")
            point = c.draft["pickup"]
            pickup = providers.check_pickup(point["code"], point["city"])
            sale = orders.place(self.uid, arg, pickup)
            self.send(f"Заказ №{sale.order_id} создан. Повторно открыть счёт можно в /orders.")
            return orders.invoice(self.bot, sale)
        rows = [
            button("Смотреть коллекцию →", "catalog"),
            row(("♡ Избранное", "favorites"), (f"Корзина · {sum(c.cart.values())}", "cart")),
            row(("Мои заказы", "orders"), ("Поддержка", "/support")),
            button("Доставка и возврат", "policy"),
        ]
        if self.bot.terms:
            rows.append(row(("Файлы ⭐", "digital"), ("Мои файлы", "mine")))
        if self.admin:
            rows.append(button("Управление", "admin"))
        self.send(
            "LR STREET\n\nВыберите модель и размер. Доставим в удобный пункт СДЭК."
            + ("\n\nТестовая оплата" if ":TEST:" in orders.provider() else ""),
            rows,
        )

    def product(self, action, n, page):
        p = inventory().filter(pk=n).first()
        if not p:
            raise ShopError("Модель снята с продажи.")
        if action == "sizes":
            chart = p.size_chart or "\n".join(x.size_chart for x in p.categories.all() if x.size_chart)
            return self.send(chart or "Мерки уточните у поддержки.", [button("‹ К модели", f"item:{n}")])
        if action in ("like", "unlike"):
            (self.chat.favorites.add if action == "like" else self.chat.favorites.remove)(p)
        liked = self.chat.favorites.filter(pk=n).exists()
        photos = list(p.images.all())
        rows = []
        if photos:
            page %= len(photos)
            if action == "item":
                try:
                    with photos[page].image.open("rb") as file, Image.open(file) as im:
                        im.thumbnail((1400, 1400))
                        buf = BytesIO()
                        im.convert("RGB").save(buf, "JPEG", quality=86)
                        buf.seek(0)
                        buf.name = "model.jpg"
                        self.bot.api("sendPhoto", chat_id=self.uid, photo=buf)
                except (OSError, ValueError):
                    pass
            if len(photos) > 1:
                rows.append(
                    row(
                        ("‹ Фото", f"item:{n}:{(page - 1) % len(photos)}"),
                        (f"{page + 1}/{len(photos)} ›", f"item:{n}:{(page + 1) % len(photos)}"),
                    )
                )
        variants = [v for v in p.variants.filter(active=True) if v.available > 0]
        for v in variants[:80]:
            rows.append(button(f"+ {v.color[:22]} · {v.size[:14]} · {price(v.current_price)}", f"add:{v.pk}"))
        rows += [
            row(
                ("♥ Убрать" if liked else "♡ Сохранить", f"{'unlike' if liked else 'like'}:{n}"),
                ("Мерки", f"sizes:{n}"),
            ),
            row(("‹ Каталог", "catalog"), ("Корзина", "cart")),
        ]
        label = (
            "От " + price(min(v.current_price for v in variants)) + " · Нажмите размер для добавления"
            if variants
            else "Нет в наличии"
        )
        self.send(f"{p.name}\n{p.description[:1100]}\n\n{label}", rows)

    def basket(self, action, n):
        c = self.chat
        key = str(n)
        if action == "add":
            v = Variant.objects.filter(pk=n, active=True, product__in=inventory()).first()
            if (
                not v
                or c.cart.get(key, 0) >= min(25, v.available)
                or (key not in c.cart and len(c.cart) >= 20)
            ):
                raise ShopError("Нельзя добавить больше. Проверьте остаток и корзину.")
            c.cart[key] = c.cart.get(key, 0) + 1
        if action in ("minus", "remove") and key in c.cart:
            c.cart[key] -= 1
            if action == "remove" or c.cart[key] <= 0:
                del c.cart[key]
        if action == "clear":
            c.cart = {}
        if action == "nopromo" or not c.cart:
            c.promo = ""
        c.step, c.draft = "", {}
        c.save()
        if not c.cart:
            return self.send("Корзина пуста", [button("К коллекции", "catalog")])
        rows, lines = [], []
        for i, (k, qty) in enumerate(c.cart.items(), 1):
            v = Variant.objects.select_related("product").filter(pk=k).first()
            lines.append(
                f"{i}. {str(v)[:90] if v else 'Снято с продажи'} × {qty}"
                + (f" · {price(qty * v.current_price)}" if v else "")
            )
            rows.append(row((f"{i}  −", f"minus:{k}"), ("+", f"add:{k}"), ("Удалить", f"remove:{k}")))
        try:
            q = price_cart(c.cart, c.promo)
            lines += ["", totals(q)]
            rows.append(button("Оформить заказ →", "checkout"))
        except ShopError as error:
            lines.append(str(error))
        rows += [
            button("Убрать промокод", "nopromo") if c.promo else button("Ввести промокод", "promo"),
            row(("К коллекции", "catalog"), ("Очистить", "clear")),
        ]
        self.send("Корзина\n\n" + "\n".join(lines), rows)

    def answer(self, msg):
        c, text = self.chat, msg.get("text", "").strip()
        if c.step.startswith("stock") and self.admin:
            from .bot_stock import edit

            return edit(self, msg)
        if c.step.startswith("track:") and self.admin:
            if not re.fullmatch("[a-zA-Z0-9-]{5,50}", text):
                raise ShopError("Проверьте трек-номер.")
            sale = orders.move(self.uid, True, int(c.step.split(":")[1]), "ship", text)
            c.step = ""
            c.save()
            return notify(self.bot, sale)
        if c.step == "search":
            c.search, c.step = text[:80], ""
            c.save()
            return self.dispatch("results", "", {}, True)
        if c.step == "promo":
            price_cart(c.cart, text[:40])
            c.promo = text[:40]
            return self.basket("cart", 0)
        if c.step == "recipient":
            if len(text.split()) < 2 or len(text) > 150 or any(t.isdigit() for t in text):
                raise ShopError("Введите фамилию и имя.")
            c.draft["recipient"] = text
            return self.prompt("phone", "2 / 4 · Телефон для СДЭК\nВведите номер с кодом страны.")
        if c.step == "phone":
            phone = re.sub(r"[() +\-]", "", text)
            if not re.fullmatch("[78][0-9]{10}", phone):
                raise ShopError("Нужен российский номер из 11 цифр.")
            c.draft["phone"] = "+7" + phone[1:]
            return self.prompt("email", "3 / 4 · Электронная почта для чека")
        if c.step == "email":
            try:
                validate_email(text)
                if len(text) > 254:
                    raise ValidationError("email")
            except ValidationError:
                raise ShopError("Проверьте адрес электронной почты.")
            url = os.getenv("STOREFRONT_MAP", "")
            if not url.startswith("https://"):
                raise ShopError("Карта пока не настроена.")
            c.draft["email"], c.step = text, "map"
            c.save()
            return self.bot.api(
                "sendMessage",
                chat_id=self.uid,
                text="4 / 4 · Выберите ПВЗ на карте СДЭК",
                reply_markup={
                    "keyboard": [[{"text": "Открыть карту СДЭК", "web_app": {"url": url}}]],
                    "resize_keyboard": True,
                    "one_time_keyboard": True,
                },
            )
        if c.step == "map":
            try:
                data = json.loads(msg["web_app_data"]["data"])
                code, city = data["code"], data["city"]
                if not isinstance(code, str) or not isinstance(city, str) or not 1 <= len(city) <= 100:
                    raise ValueError()
            except (KeyError, ValueError, TypeError):
                raise ShopError("Выберите пункт на карте кнопкой под полем ввода.")
            pickup = providers.check_pickup(code, city)
            q = price_cart(c.cart, c.promo)
            c.draft.update(pickup=vars(pickup), quote=q.signed(f"bot-{self.uid}"), key=uuid4().hex)
            self.bot.api(
                "sendMessage",
                chat_id=self.uid,
                text="Пункт подтверждён СДЭК",
                reply_markup={"remove_keyboard": True},
            )
            lines = [f"{str(x.variant)[:85]} × {x.quantity}" for x in q.lines]
            return self.prompt(
                "review",
                "Проверьте заказ\n"
                + "\n".join(lines)
                + f"\n\n{c.draft['recipient']} · {c.draft['phone']}\n{c.draft['email']}\nСДЭК {code} · {pickup.address}\n\n{totals(q)}",
                [
                    button("Условия продажи и обработка данных", "policy"),
                    button("Принимаю условия · К оплате", "confirm:" + c.draft["key"]),
                    button("Изменить", "cart"),
                ],
            )
        return self.send(
            "Используйте кнопки подтверждения или вернитесь в корзину.", [button("Корзина", "cart")]
        )

    def order_action(self, action, n):
        sales = StoreSale.objects.select_related("order").order_by("-order_id")
        if not self.admin or action in ("orders", "/orders", "pay"):
            sales = sales.filter(buyer_id=self.uid)
        if action in ("manage", "orders", "/orders"):
            rows = page_rows(
                sales,
                n,
                action,
                lambda s: button(
                    f"№{s.order_id} · {s.order.get_state_display()} · {price(s.order.total)}",
                    f"order:{s.order_id}",
                ),
            )
            return self.send("Заказы" if rows else "Заказов пока нет.", rows)
        sale = sales.filter(order_id=n).first()
        if not sale:
            raise ShopError("Заказ не найден.")
        o = sale.order
        if action == "verifyrefund" and self.admin:
            return notify(self.bot, orders.verify_refund(n))
        if action == "pay":
            return orders.invoice(self.bot, sale)
        if action == "cancelask":
            return self.send(
                f"Отменить заказ №{n}? После оплаты потребуется подтверждение менеджера.",
                [button("Да, отменить", f"cancel:{n}"), button("Назад", f"order:{n}")],
            )
        if action == "tracking" and self.admin and o.state == "packing":
            return self.prompt(f"track:{n}", f"Введите трек-номер СДЭК для заказа №{n}.")
        if action in ("pack", "finish", "restore", "cancel"):
            return notify(self.bot, orders.move(self.uid, self.admin, n, action))
        rows = []
        if self.uid == sale.buyer_id and orders.payable(sale) and not sale.checkout:
            rows.append(button("Оплатить · ЮKassa", f"pay:{n}"))
        if self.admin and o.payment_state == "paid":
            if o.state == "paused":
                rows.append(button("Проверить возврат в ЮKassa", f"verifyrefund:{n}"))
            actions = {
                "new": ("Принять в сборку", "pack"),
                "packing": ("Добавить трек", "tracking"),
                "shipped": ("Выдан покупателю", "finish"),
                "paused": ("Отклонить отмену", "restore"),
            }
            if o.state in actions:
                label, cmd = actions[o.state]
                rows.append(button(label, f"{cmd}:{n}"))
        if o.state in ("new", "packing") and (not sale.checkout or o.payment_state == "paid"):
            rows.append(button("Запросить отмену", f"cancelask:{n}"))
        lines = [f"{l.name[:60]} · {l.color} · {l.size} × {l.quantity}" for l in o.lines.all()]
        self.send(
            f"{'ТЕСТ · ' if o.test else ''}Заказ №{n} · {price(o.total)}\n{o.get_state_display()} · {o.get_payment_state_display()}\n"
            + "\n".join(lines)
            + f"\n\n{o.recipient} · {o.phone}\nСДЭК {o.pickup_code} · {o.pickup_address}"
            + (f"\n{o.get_refund_state_display()}" if o.refund_state else "")
            + (f"\nТрек · {o.tracking}" if o.tracking else "")
            + (f"\nЮKassa · {sale.provider_charge}" if self.admin and sale.provider_charge else ""),
            rows,
        )


def totals(q):
    return f"Товары · {price(q.subtotal)}\nСкидка · {price(q.discount)}\nСДЭК · {price(q.delivery)}\nИтого · {price(q.total)}"
