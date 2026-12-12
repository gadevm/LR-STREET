import re
import uuid

import pyotp
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.db import close_old_connections, connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import providers
from .commerce import (
    QuoteChanged, ShopError, begin_payment, inventory_events, local_payment_result, price_cart,
    reconcile, register_refund, reserve_order,
)
from .models import (
    Customer, Employee, LocalDelivery, Notification, Order, Payment, Product, Promo, Review, StoreSettings,
    Subscription, TelegramLink, Variant,
)
from .order_actions import transition
from .worker import daily_report, inspect_reservation, process_jobs


def stock_pair():
    tee = Product.objects.create(name="Футболка Oversize", slug="tee-test", published=True)
    hoodie = Product.objects.create(name="Худи Street", slug="hoodie-test", published=True)
    a = Variant.objects.create(product=tee, sku="TEE-M", color="Чёрный", size="M", stock=4, price=349000)
    b = Variant.objects.create(product=hoodie, sku="HOODIE-L", color="Графит", size="L", stock=4, price=699000)
    return a, b


def customer_data(cart, session, code=""):
    quote = price_cart(cart, code)
    return {"email": "buyer@example.invalid", "nickname": "", "recipient": "Тестовый Покупатель",
            "phone": "+79990000000", "promo": code, "quote": quote.signed(session)}


def reserve(cart, session="test-session", code="", key=None):
    return reserve_order(cart, customer_data(cart, session, code), providers.LOCAL_PICKUPS[0],
                         key=key or uuid.uuid4(), session_key=session)


def paid(order):
    begin_payment(order)
    payment = order.payments.get()
    reconcile(payment.provider_id, local_payment_result(payment, True))
    order.refresh_from_db()
    return payment


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class CommerceTests(TestCase):
    def setUp(self):
        self.tee, self.hoodie = stock_pair()
        self.cart = {str(self.tee.pk): 1, str(self.hoodie.pk): 1}

    def member(self, username, role):
        user = User.objects.create_user(username=username, password="valid-test-password", is_staff=True)
        Employee.objects.create(user=user, role=role)
        return user

    def test_delivery_and_promo_examples_with_limit(self):
        Promo.objects.create(code="SILVER10", percent=10, max_uses=1)
        self.assertEqual(price_cart(self.cart).total, 1083000)
        self.assertEqual(price_cart(self.cart, "silver10").total, 978200)
        StoreSettings.objects.filter(pk=1).update(free_delivery_from=1000000)
        self.assertEqual(price_cart(self.cart).total, 1048000)
        self.assertEqual(price_cart(self.cart, "SILVER10").total, 978200)
        order = reserve(self.cart, code="silver10")
        self.assertEqual(list(order.lines.values_list("discount", flat=True)), [34900, 69900])
        with self.assertRaisesMessage(ShopError, "Лимит использований"):
            price_cart(self.cart, "SILVER10")
        begin_payment(order)
        payment = order.payments.get()
        reconcile(payment.provider_id, local_payment_result(payment, False))
        self.assertEqual(price_cart(self.cart, "SILVER10").total, 978200)

    def test_checkout_detects_stale_price_and_keeps_idempotency(self):
        key = uuid.uuid4()
        data = customer_data(self.cart, "browser")
        self.tee.price += 1000
        self.tee.save(update_fields=["price"])
        with self.assertRaises(QuoteChanged):
            reserve_order(self.cart, data, providers.LOCAL_PICKUPS[0], key=key, session_key="browser")
        order = reserve(self.cart, session="browser", key=key)
        replay = reserve_order(self.cart, data, providers.LOCAL_PICKUPS[0], key=key, session_key="browser")
        self.assertEqual(order.pk, replay.pk)
        with self.assertRaises(ShopError):
            reserve_order(self.cart, data, providers.LOCAL_PICKUPS[0], key=key, session_key="other")
        self.assertEqual(Order.objects.count(), 1)

    def test_paid_does_not_depend_on_return_and_staff_jobs_are_independent(self):
        order = reserve(self.cart)
        payment = paid(order)
        self.tee.refresh_from_db()
        self.assertEqual((self.tee.stock, self.tee.reserved), (3, 0))
        data = local_payment_result(payment, True)
        reconcile(payment.provider_id, data)
        self.tee.refresh_from_db()
        self.assertEqual((self.tee.stock, self.tee.reserved), (3, 0))
        owner = "100001"
        from .worker import dispatch
        def unavailable_owner(job):
            if job.channel == "staff-tg" and job.recipient == owner:
                raise providers.ProviderError("HTTP 429", retry_after=1)
            return dispatch(job)
        with patch("shop.worker.dispatch", side_effect=unavailable_owner):
            process_jobs()
        group = LocalDelivery.objects.get(recipient="-100001")
        self.assertIn(order.pickup_address, group.body["text"])
        self.assertNotIn(order.email, group.body["text"])
        self.assertNotIn(order.recipient, group.body["text"])
        job = order.notifications.get(channel="staff-tg", recipient=owner)
        self.assertEqual(job.state, Notification.State.WAIT)
        self.assertEqual(LocalDelivery.objects.filter(recipient=owner).count(), 0)
        Notification.objects.filter(pk=job.pk).update(due=timezone.now())
        process_jobs()
        self.assertEqual(LocalDelivery.objects.filter(recipient="-100001").count(), 1)
        self.assertEqual(LocalDelivery.objects.filter(recipient=owner).count(), 1)
        self.assertIn(order.pickup_address, LocalDelivery.objects.get(recipient=owner).body["text"])

    def test_verify_amount_mode_and_merchant_snapshot(self):
        order = reserve(self.cart)
        begin_payment(order)
        payment = order.payments.get()
        data = local_payment_result(payment, True)
        reconcile(payment.provider_id, {**data, "amount": {"currency": "RUB", "value": "0.01"}})
        order.refresh_from_db()
        self.assertIsNone(order.paid_at)
        self.assertTrue(order.reserve_active)
        self.assertEqual(order.payment_state, Order.PaymentState.REVIEW)
        self.tee.price = 12300
        self.tee.save(update_fields=["price"])
        reconcile(payment.provider_id, data)
        order.refresh_from_db()
        self.assertEqual(order.total, 1083000)
        self.assertEqual(order.lines.get(variant=self.tee).unit_price, 349000)

    def test_cancel_blocks_shipping_and_refund_and_inventory_are_idempotent(self):
        order = reserve(self.cart)
        payment = paid(order)
        manager = self.member("manager", Employee.Role.MANAGER)
        owner = self.member("owner", Employee.Role.OWNER)
        transition(order.pk, "accept", user=manager)
        transition(order.pk, "customer-cancel", detail="Ошибся с размером")
        with self.assertRaises(ShopError):
            transition(order.pk, "ship", user=manager, tracking="123456")
        with self.assertRaises(ShopError):
            transition(order.pk, "approve", user=manager)
        transition(order.pk, "approve", user=owner)
        first = {"id": "test-refund-a", "payment_id": payment.provider_id, "status": "succeeded",
                 "amount": {"currency": "RUB", "value": "350.00"}}
        register_refund(first["id"], first)
        register_refund(first["id"], first)
        order.refresh_from_db()
        self.assertEqual(order.refund_state, Order.Refund.PARTIAL)
        self.assertEqual(order.refunded_amount, 35000)
        second = {**first, "id": "test-refund-b", "amount": {"currency": "RUB", "value": "10480.00"}}
        register_refund(second["id"], second)
        transition(order.pk, "restock", user=owner)
        with self.assertRaises(ShopError):
            transition(order.pk, "restock", user=owner)
        self.tee.refresh_from_db()
        self.assertEqual((self.tee.stock, self.tee.reserved), (4, 0))

    def test_maintenance_and_late_payment(self):
        order = reserve(self.cart)
        begin_payment(order)
        payment = order.payments.get()
        StoreSettings.objects.filter(pk=1).update(maintenance=True)
        with self.assertRaisesMessage(ShopError, "не принимает"):
            reserve(self.cart)
        reconcile(payment.provider_id, local_payment_result(payment, True))
        order.refresh_from_db()
        self.assertEqual(order.payment_state, Order.PaymentState.PAID)
        daily_report()
        daily_report()
        self.assertEqual(Notification.objects.filter(key__startswith="daily:").count(), 1)

    def test_expired_reserve_and_second_success_is_marked_for_review(self):
        order = reserve(self.cart)
        begin_payment(order)
        payment = order.payments.get()
        Order.objects.filter(pk=order.pk).update(reserved_until=timezone.now() - timedelta(minutes=5))
        inspect_reservation(order.pk)
        order.refresh_from_db()
        self.assertFalse(order.reserve_active)
        self.assertEqual(order.state, Order.State.CANCELED)
        reconcile(payment.provider_id, local_payment_result(payment, True))
        order.refresh_from_db()
        self.assertEqual(order.payment_state, Order.PaymentState.REVIEW)
        self.tee.refresh_from_db()
        self.assertEqual(self.tee.stock, 4)

    def test_account_guest_access_review_and_subscription(self):
        order = reserve(self.cart)
        paid(order)
        self.assertEqual(self.client.get("/orders/1/").status_code, 404)
        self.assertEqual(self.client.get(reverse("account")).status_code, 302)
        self.client.post(reverse("toggle_favorite", args=[self.tee.product.slug]))
        self.client.post(reverse("login"), {"action": "send", "email": order.email})
        code = re.search(r"\b\d{6}\b", mail.outbox[-1].body).group()
        self.assertEqual(self.client.post(reverse("login"), {"action": "verify", "code": code}).status_code, 302)
        order.refresh_from_db()
        self.assertIsNotNone(order.customer_id)
        self.assertContains(self.client.get(reverse("favorites")), self.tee.product.name)
        self.assertContains(self.client.get(reverse("account")), f"№{order.pk}")
        manager = self.member("review-manager", Employee.Role.MANAGER)
        transition(order.pk, "accept", user=manager)
        transition(order.pk, "ship", user=manager, tracking="123456")
        self.assertContains(self.client.get(reverse("order", args=[order.access_token])), "123456")
        transition(order.pk, "finish", user=manager)
        path = reverse("review", args=[order.access_token, self.tee.product.slug])
        self.client.post(path, {"rating": 5, "text": "Отличный крой"})
        self.client.post(path, {"rating": 5, "text": "Повтор"})
        review = Review.objects.get()
        self.assertEqual(review.public_name, "Покупатель")
        self.assertNotContains(self.client.get(reverse("product", args=[self.tee.product.slug])), "Отличный крой")
        Review.objects.filter(pk=review.pk).update(status=Review.Status.PUBLIC)
        self.assertContains(self.client.get(reverse("product", args=[self.tee.product.slug])), "Отличный крой")
        Variant.objects.filter(pk=self.hoodie.pk).update(stock=0)
        self.client.post(reverse("subscribe", args=[self.hoodie.product.slug]), {"variant": self.hoodie.pk})
        self.assertTrue(Subscription.objects.get().confirmed)
        with transaction.atomic():
            self.hoodie.refresh_from_db()
            self.hoodie.stock = 4
            self.hoodie.save()
            inventory_events(self.hoodie, 0)
            inventory_events(self.hoodie, 0)
        self.assertEqual(Notification.objects.filter(key__startswith="stock:").count(), 1)

    def test_buy_now_preserves_basket_and_pickup_is_verified(self):
        self.client.post(reverse("cart_change"), {"operation": "add", "variant": self.tee.pk})
        self.client.post(reverse("cart_change"), {"operation": "buy", "variant": self.hoodie.pk})
        self.assertEqual(self.client.session["basket"], {str(self.tee.pk): 1})
        path = reverse("checkout") + "?mode=buy"
        quote_page = self.client.get(path)
        fields = quote_page.context["form"].initial
        form = {
            "email": "buyer@example.invalid", "nickname": "", "recipient": "Тестовый Получатель",
            "phone": "+79990000000", "city": "Москва", "pickup": "DEMO-SPB-01", "promo": "", "terms": "on",
            "quote": fields["quote"], "checkout_key": fields["checkout_key"], "intent": "pay",
        }
        self.assertEqual(self.client.post(path, form).status_code, 200)
        self.assertFalse(Order.objects.exists())
        form["pickup"] = "DEMO-MSK-01"
        form["pickup_label"] = "Подменённый адрес"
        form["total"] = "1"
        self.assertEqual(self.client.post(path, form).status_code, 302)
        self.assertEqual(self.client.session["basket"], {str(self.tee.pk): 1})
        order = Order.objects.get()
        self.assertEqual(order.pickup_address, providers.LOCAL_PICKUPS[0].address)
        self.assertEqual(order.total, 734000)
        self.assertEqual(self.client.post(path, form).status_code, 302)
        self.assertEqual(Order.objects.count(), 1)

    def test_signed_in_buyer_creates_and_retrieves_their_order(self):
        email = "account@example.invalid"
        self.client.post(reverse("login"), {"action": "send", "email": email})
        code = re.search(r"\b\d{6}\b", mail.outbox[-1].body).group()
        self.client.post(reverse("login"), {"action": "verify", "code": code})
        self.client.post(reverse("cart_change"), {"operation": "add", "variant": self.tee.pk})
        checkout = reverse("checkout")
        initial = self.client.get(checkout).context["form"].initial
        response = self.client.post(checkout, {
            "email": email, "recipient": "Учебный получатель", "phone": "+79990000000", "city": "Москва",
            "pickup": "DEMO-MSK-01", "promo": "", "terms": "on", "quote": initial["quote"],
            "checkout_key": initial["checkout_key"], "intent": "pay",
        })
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.customer, Customer.objects.get(email=email))
        paid(order)
        self.assertContains(self.client.get(reverse("account")), f"№{order.pk}")
        self.assertNotContains(Client().get(reverse("order", args=[order.access_token])), order.email)

    @override_settings(ADMIN_REQUIRE_OTP=True)
    def test_staff_login_requires_totp_and_a_current_role(self):
        password = "valid-test-password"
        user = self.member("otp-manager", Employee.Role.MANAGER)
        key = pyotp.random_base32()
        Employee.objects.filter(user=user).update(otp_secret=key)
        path = reverse("admin:login")
        credentials = {"username": user.username, "password": password, "next": reverse("admin:index")}
        self.assertEqual(self.client.post(path, credentials).status_code, 200)
        credentials["otp"] = pyotp.TOTP(key).now()
        self.assertEqual(self.client.post(path, credentials).status_code, 302)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
        self.assertEqual(Client().post(path, credentials).status_code, 200)
        User.objects.filter(pk=user.pk).update(is_staff=False)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

    @override_settings(ADAPTERS="provider")
    def test_cdek_widget_forwards_only_supported_pickup_query(self):
        query = {"action": "byCoordinate", "country_code": "BY", "type": "POSTAMAT",
                 "latitude_right_top": "56", "longitude_right_top": "38", "latitude_left_bottom": "55",
                 "longitude_left_bottom": "37", "ignored": "ignored"}
        points = [
            {"code": "MSK1", "type": "PVZ", "is_handout": True, "location": {"country_code": "RU"}},
            {"code": "MINSK1", "type": "PVZ", "is_handout": True, "location": {"country_code": "BY"}},
        ]
        with patch("shop.providers.cdek_get", return_value={"delivery_points": points}) as provider:
            response = self.client.get(reverse("cdek_widget"), query)
        self.assertEqual(response.json(), points[:1])
        provider.assert_called_once_with("/deliverypoints/byPolygons", {
            "country_code": "RU", "type": "PVZ", "is_handout": "true", "latitude_right_top": 56.0,
            "longitude_right_top": 38.0, "latitude_left_bottom": 55.0, "longitude_left_bottom": 37.0,
        })

    @override_settings(TELEGRAM_WEBHOOK_SECRET="test-hook-secret", TELEGRAM_BOT_USERNAME="silver_test_bot")
    def test_telegram_callbacks_check_roles_and_link_is_single_use(self):
        order = reserve(self.cart)
        paid(order)
        manager = self.member("telegram-manager", Employee.Role.MANAGER)
        Employee.objects.filter(user=manager).update(telegram_id="123456")
        headers = {"HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN": "test-hook-secret"}
        path = "/webhooks/telegram/"
        def callback(update, user, chat=-100001):
            return self.client.post(path, {
                "update_id": update, "callback_query": {"id": str(update), "from": {"id": user},
                "message": {"chat": {"id": chat}}, "data": f"accept:{order.pk}"},
            }, content_type="application/json", **headers)
        self.assertEqual(callback(1, 123456, -300000).status_code, 200)
        self.assertEqual(callback(2, 222222).status_code, 200)
        order.refresh_from_db()
        self.assertIsNone(order.assigned_id)
        callback(3, 123456)
        callback(3, 123456)
        order.refresh_from_db()
        self.assertEqual(order.assigned, manager)
        self.assertEqual(order.history.filter(action="Принят в сборку").count(), 1)
        self.client.post(reverse("link_telegram", args=[order.access_token]))
        token = TelegramLink.objects.get(order=order).token
        for update, chat in ((4, 111), (5, 333)):
            self.client.post(path, {"update_id": update, "message": {
                "text": f"/start {token}", "chat": {"id": chat, "type": "private"}, "from": {"id": chat},
            }}, content_type="application/json", **headers)
        order.refresh_from_db()
        self.assertEqual(order.telegram_chat, "111")
        process_jobs()
        self.assertTrue(LocalDelivery.objects.filter(recipient="111").exists())
        self.assertTrue(LocalDelivery.objects.filter(body__method="editMessageText").exists())

    @override_settings(ADAPTERS="provider", YOOKASSA_TEST=True)
    def test_webhook_fetches_provider_state_and_rejects_mismatch(self):
        order = reserve(self.cart)
        payment = order.payments.create(provider_id="provider-payment", state=Payment.State.PENDING)
        verified = local_payment_result(payment, True)
        event = {"event": "payment.succeeded", "object": {"id": payment.provider_id,
                                                        "amount": {"currency": "RUB", "value": "1.00"}}}
        with patch("shop.providers.get_payment", return_value=verified) as provider:
            first = self.client.post("/webhooks/yookassa/", event, content_type="application/json")
            second = self.client.post("/webhooks/yookassa/", event, content_type="application/json")
        self.assertEqual([first.status_code, second.status_code], [200, 200])
        self.assertEqual(provider.call_count, 2)
        order.refresh_from_db()
        self.assertEqual(order.payment_state, Order.PaymentState.PAID)
        self.assertEqual(order.notifications.filter(channel="staff-tg").count(), 2)


@skipUnless(connection.vendor == "postgresql", "Проверка блокировок требует PostgreSQL")
class PostgreSQLRaceTests(TransactionTestCase):
    def setUp(self):
        StoreSettings.objects.get_or_create(pk=1)
        self.tee, self.hoodie = stock_pair()

    def race(self, fn):
        barrier = Barrier(2)
        def run(index):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return fn(index)
            except ShopError:
                return None
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, range(2)))

    def test_last_item_has_one_reservation(self):
        self.tee.stock = 1
        self.tee.save(update_fields=["stock"])
        cart = {str(self.tee.pk): 1}
        sessions = ["first", "second"]
        forms = [customer_data(cart, session) for session in sessions]
        result = self.race(lambda index: reserve_order(
            cart, forms[index], providers.LOCAL_PICKUPS[0], key=uuid.uuid4(), session_key=sessions[index],
        ))
        self.assertEqual(sum(value is not None for value in result), 1)
        self.tee.refresh_from_db()
        self.assertEqual(self.tee.reserved, 1)
        self.assertEqual(Order.objects.count(), 1)

    def test_simultaneous_staff_only_assign_once(self):
        order = reserve({str(self.tee.pk): 1})
        paid(order)
        users = []
        for username in ("first", "second"):
            user = User.objects.create_user(username=username, is_staff=True)
            Employee.objects.create(user=user, role=Employee.Role.MANAGER)
            users.append(user)
        result = self.race(lambda index: transition(order.pk, "accept", user=users[index]))
        self.assertEqual(sum(value is not None for value in result), 1)
        order.refresh_from_db()
        self.assertIn(order.assigned_id, [user.pk for user in users])
        self.assertEqual(order.history.filter(action="Принят в сборку").count(), 1)
