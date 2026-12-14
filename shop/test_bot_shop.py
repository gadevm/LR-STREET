import os
from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from django.utils import timezone

from . import bot_orders
from .models import Order, Product, Promo, StoreChat, Variant
from .providers import Pickup
from .storefront_bot import Store
from .worker import inspect_reservation


@override_settings(ADAPTERS="provider")
class CheckoutTests(TestCase):
    def setUp(self):
        env = patch.dict(
            os.environ,
            STOREFRONT_YOOKASSA="100:TEST:token",
            STOREFRONT_VAT="1",
            STOREFRONT_MAP="https://testserver/pickup/",
        )
        env.start()
        self.addCleanup(env.stop)
        self.api = Mock()
        self.bot = Store(self.api, {11}, "@support", "")
        self.p = Product.objects.create(name="Худи", slug="shirt", published=True)
        self.v = Variant.objects.create(
            product=self.p, sku="V", price=230000, stock=3, color="Белый", size="S"
        )
        self.pickup = Pickup("MSK1", "Москва", "Проверенный адрес")
        verify = patch("shop.providers.check_pickup", return_value=self.pickup)
        self.verify = verify.start()
        self.addCleanup(verify.stop)

    def send(self, text="", uid=22, click=False, **data):
        msg = {"chat": {"type": "private", "id": uid}, "from": {"id": uid}, "text": text, **data}
        if click:
            self.bot.handle(
                {"callback_query": {"id": "q", "data": text, "message": msg, "from": msg["from"]}}
            )
        else:
            self.bot.handle({"message": msg})

    def click(self, text, uid=22):
        self.send(text, uid, True)

    def review(self):
        self.click(f"add:{self.v.pk}")
        self.click("checkout")
        self.send("Иван Иванов")
        self.send("+7 900 000 00 00")
        self.send("buyer@example.org")
        self.assertIn("web_app", str(self.api.call_args.kwargs))
        self.send(web_app_data={"data": '{"code":"MSK1","city":"Москва","address":"подмена"}'})
        chat = StoreChat.objects.get(pk=22)
        self.assertEqual(chat.draft["pickup"]["address"], self.pickup.address)
        return "confirm:" + chat.draft["key"]

    def checkout(self):
        self.confirm = self.review()
        self.click(self.confirm)
        args = self.api.call_args.kwargs
        self.assertEqual(self.api.call_args.args[0], "sendInvoice")
        self.assertEqual(args["currency"], "RUB")
        self.assertIn("receipt", args["provider_data"])
        self.assertEqual(sum(r["amount"] for r in args["prices"]), 265000)
        return dict(invoice_payload=args["payload"], total_amount=265000, currency="RUB")

    def pay(self):
        data = self.checkout()
        self.bot.handle({"pre_checkout_query": dict(data, id="checkout", **{"from": {"id": 22}})})
        self.assertTrue(self.api.call_args.kwargs["ok"])
        charge = dict(data, telegram_payment_charge_id="tx", provider_payment_charge_id="yk")
        self.send(successful_payment=charge)
        self.send(successful_payment=charge)
        return Order.objects.get()

    def test_paid_to_delivery(self):
        o = self.pay()
        self.assertEqual(o.payment_state, "paid")
        self.v.refresh_from_db()
        self.assertEqual((self.v.stock, self.v.reserved), (2, 0))
        self.click(f"order:{o.pk}", 33)
        self.assertNotIn(o.phone, str(self.api.call_args))
        self.click(f"pack:{o.pk}", 22)
        self.assertEqual(Order.objects.get().state, "new")
        self.click(f"pack:{o.pk}", 11)
        self.click(f"tracking:{o.pk}", 11)
        self.send("SDEK12345", 11)
        self.click(f"finish:{o.pk}", 11)
        o.refresh_from_db()
        self.assertEqual((o.state, o.tracking), ("done", "SDEK12345"))

    def test_invalid_payments_and_duplicate_checkout(self):
        d = self.checkout()
        self.click(self.confirm)
        self.assertEqual(Order.objects.count(), 1)
        q = dict(d, id="1", **{"from": {"id": 22}})
        self.assertFalse(bot_orders.approve(dict(q, total_amount=1)))
        self.assertFalse(bot_orders.approve(dict(q, **{"from": {"id": 33}})))
        self.assertTrue(bot_orders.approve(q))
        self.assertFalse(bot_orders.approve(dict(q, id="2")))

    def test_expiry(self):
        d = self.checkout()
        Order.objects.update(reserved_until=timezone.now() - timedelta(minutes=2))
        inspect_reservation(Order.objects.get().pk)
        self.assertFalse(bot_orders.approve(dict(d, id="1", **{"from": {"id": 22}})))
        self.assertEqual(Variant.objects.get().reserved, 0)

    def test_changed_price(self):
        key = self.review()
        Variant.objects.update(price=350000)
        self.click(key)
        self.assertFalse(Order.objects.exists())
        self.assertTrue(StoreChat.objects.get(pk=22).cart)

    def test_changed_pickup(self):
        key = self.review()
        self.verify.return_value = Pickup("MSK1", "Москва", "Другой адрес")
        self.click(key)
        self.assertFalse(Order.objects.exists())

    def test_cart_and_promo(self):
        Promo.objects.create(code="SAVE", percent=10)
        self.click(f"like:{self.p.pk}")
        self.click("favorites")
        self.assertIn("Худи", str(self.api.call_args))
        self.click(f"add:{self.v.pk}")
        self.click("promo")
        self.send("save")
        self.assertIn("2420 ₽", self.api.call_args.kwargs["text"])
        self.click(f"minus:{self.v.pk}")
        self.assertEqual(StoreChat.objects.get(pk=22).cart, {})

    def test_inventory(self):
        self.click("stocknew", 11)
        self.send("Футболка", 11)
        p = Product.objects.get(name="Футболка")
        self.click(f"stocksize:{p.pk}", 11)
        self.send("Красный | M | 1700 | 10", 11)
        self.click(f"stockshow:{p.pk}", 11)
        self.assertEqual(Product.objects.public().get(pk=p.pk).variants.get().stock, 10)

    def test_refund(self):
        o = self.pay()
        self.click(f"cancel:{o.pk}")
        with patch(
            "shop.providers.get_payment",
            return_value={
                "id": "yk",
                "test": True,
                "refunded_amount": {"currency": "RUB", "value": "2650.00"},
            },
        ):
            self.click(f"verifyrefund:{o.pk}", 11)
            self.click(f"verifyrefund:{o.pk}", 11)
        self.assertEqual(Variant.objects.get().stock, 3)
        self.assertEqual(Order.objects.get().refund_state, "refunded")

    @override_settings(ROOT_URLCONF="config.pickup_urls")
    def test_map_only(self):
        self.assertEqual(self.client.get("/admin/").status_code, 404)
        self.assertContains(self.client.get("/pickup/"), "tg.sendData")
        with patch("shop.providers.cdek_get", return_value=[]):
            self.assertEqual(self.client.get("/pickup/offices/?action=offices").json(), [])

    def test_refuse_live_without_launch(self):
        with patch.dict(os.environ, STOREFRONT_YOOKASSA="100:LIVE:token", STOREFRONT_LIVE="0"):
            self.click(f"add:{self.v.pk}")
            self.click("checkout")
            self.assertIn("не включён", self.api.call_args.kwargs["text"])
            self.assertFalse(Order.objects.exists())

    def test_cancel_before_payment(self):
        self.checkout()
        o = Order.objects.get()
        self.click(f"cancel:{o.pk}", 33)
        self.assertEqual(Variant.objects.get().reserved, 1)
        self.click(f"cancel:{o.pk}", 22)
        self.assertEqual(Variant.objects.get().reserved, 0)
        self.assertEqual(Order.objects.get().state, "canceled")

    def test_late_payment(self):
        data = self.checkout()
        self.assertTrue(bot_orders.approve(dict(data, id="q", **{"from": {"id": 22}})))
        Order.objects.update(reserved_until=timezone.now() - timedelta(minutes=2))
        inspect_reservation(Order.objects.get().pk)
        self.send(
            successful_payment=dict(data, telegram_payment_charge_id="tx", provider_payment_charge_id="yk")
        )
        self.assertEqual(Order.objects.get().payment_state, "review")
        self.assertEqual(Variant.objects.get().stock, 3)
