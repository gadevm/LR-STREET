from unittest.mock import Mock

from django.test import TestCase

from shop.models import BotFile, BotReceipt, Product, Variant
from shop.storefront_bot import Store


class StoreTests(TestCase):
    def setUp(self):
        self.api = Mock()
        self.bot = Store(self.api, {11}, "@support", "Условия")
        self.item = BotFile.objects.create(title="Файл", file_id="abc", listed=True, stars=25)

    def send(self, text="", uid=22, **kwargs):
        if ":" in text:
            return self.bot.handle({"callback_query": {"id": "test", "data": text, "from": {"id": uid},
                                    "message": {"chat": {"type": "private", "id": uid}}}})
        self.bot.handle({"message": {"from": {"id": uid}, "chat": {"type": "private", "id": uid},
                                     "text": text, **kwargs}})

    def invoice(self):
        self.send(f"buy:{self.item.pk}")
        self.assertEqual(self.api.call_args.args[0], "sendInvoice")
        return dict(invoice_payload=self.api.call_args.kwargs["payload"], total_amount=25, currency="XTR")

    def checkout(self, data, uid=22):
        self.bot.handle({"pre_checkout_query": {**data, "id": "q", "from": {"id": uid}}})
        return self.api.call_args.kwargs["ok"]

    def test_pay_replay_access_and_refund(self):
        data = self.invoice()
        self.assertTrue(self.checkout(data))
        payment = dict(**data, telegram_payment_charge_id="tx")
        self.send(successful_payment=payment)
        self.send(successful_payment=payment)
        self.assertEqual(sum(call.args[0] == "sendDocument" for call in self.api.call_args_list), 1)
        receipt = BotReceipt.objects.get()
        self.send(f"file:{receipt.pk}", 33)
        self.assertEqual(self.api.call_args.args[0], "sendMessage")
        self.send(f"admin_refund:{receipt.pk}", 11)
        self.assertTrue(BotReceipt.objects.get().refunded)
        self.send(f"file:{receipt.pk}")
        self.assertEqual(self.api.call_args.args[0], "sendMessage")

    def test_invalid_payments(self):
        data = self.invoice()
        self.assertFalse(self.checkout(data, 33))
        self.assertFalse(self.checkout(dict(data, currency="RUB")))
        self.assertFalse(self.checkout(dict(data, total_amount=1)))
        self.send(successful_payment=dict(data, telegram_payment_charge_id="forged"))
        self.assertFalse(BotReceipt.objects.exists())
        self.send(f"admin_off:{self.item.pk}", 11)
        self.assertFalse(self.checkout(data))

    def test_private_admin(self):
        self.send(f"admin_off:{self.item.pk}")
        self.assertTrue(BotFile.objects.get().listed)
        self.send(uid=11, document={"file_id": "doc"}, caption="15 Каталог")
        self.assertFalse(BotFile.objects.get(file_id="doc").listed)

    def test_clothes(self):
        p = Product.objects.create(name="Худи", slug="hoodie", published=True)
        Variant.objects.create(product=p, sku="x", price=15000, sale_price=12000, stock=2, color="Белый")
        self.send(f"item:{p.pk}")
        self.assertIn("120 ₽", self.api.call_args.kwargs["text"])
        self.assertIn("add:", str(self.api.call_args.kwargs["reply_markup"]))
        self.assertEqual(self.api.call_args.args[0], "sendMessage")

    def test_disabled(self):
        self.bot.terms = ""
        self.send(f"buy:{self.item.pk}")
        self.assertEqual(self.api.call_args.args[0], "sendMessage")

    def test_delivery_retry(self):
        data = self.invoice()
        self.assertTrue(self.checkout(data))
        self.api.side_effect = OSError()
        self.send(successful_payment=dict(data, telegram_payment_charge_id="tx"))
        receipt = BotReceipt.objects.get()
        self.assertFalse(receipt.delivered)
        self.api.side_effect = None
        self.send(f"file:{receipt.pk}")
        self.assertEqual(self.api.call_args.args[0], "sendDocument")
        self.assertTrue(BotReceipt.objects.get().delivered)

    def test_featured_callback(self):
        p = Product.objects.create(name="Худи", slug="hoodie", published=True)
        for uid in (22, 11):
            self.bot.handle({"callback_query": {"from": {"id": uid}, "id": "a",
                "message": {"chat": {"type": "private", "id": uid}}, "data": f"admin_pin:{p.pk}"}})
            p.refresh_from_db()
            self.assertEqual(p.featured, uid == 11)
