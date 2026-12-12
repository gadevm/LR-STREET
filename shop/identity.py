import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .commerce import ShopError
from .models import Customer, EmailChallenge, Order, Product
from .tracking import allow


def current_customer(request):
    customer_id = request.session.get("customer")
    return Customer.objects.filter(pk=customer_id).first() if customer_id else None


def normalize_email(value):
    return value.strip().casefold()


def code_digest(key, code):
    return salted_hmac("email-otp", f"{key}:{code}", algorithm="sha256").hexdigest()


def send_code(email, purpose):
    if not allow(f"otp:{email}", 3, 900):
        raise ShopError("Код запрашивали слишком часто. Повторите позже.")
    key = f"{purpose}:{salted_hmac('email-id', email, algorithm='sha256').hexdigest()}"
    code = f"{secrets.randbelow(1000000):06d}"
    digest = code_digest(key, code)
    EmailChallenge.objects.update_or_create(key=key, defaults={
        "digest": digest, "expires": timezone.now() + timedelta(minutes=10), "attempts": 0,
    })
    try:
        send_mail("Одноразовый код · LR STREET", f"Код: {code}\nДействует 10 минут.", settings.DEFAULT_FROM_EMAIL, [email])
    except (OSError, ValueError) as exc:
        EmailChallenge.objects.filter(key=key, digest=digest).delete()
        raise ShopError("Почта временно недоступна. Повторите отправку позже.") from exc


@transaction.atomic
def verify_code(email, purpose, code):
    key = f"{purpose}:{salted_hmac('email-id', email, algorithm='sha256').hexdigest()}"
    challenge = EmailChallenge.objects.select_for_update().filter(key=key).first()
    if not challenge or challenge.expires <= timezone.now() or challenge.attempts >= 5:
        return False
    if not constant_time_compare(challenge.digest, code_digest(key, code)):
        challenge.attempts += 1
        challenge.save(update_fields=["attempts"])
        return False
    challenge.delete()
    return True


@transaction.atomic
def sign_in(request, email):
    customer, _ = Customer.objects.get_or_create(email=email)
    Order.objects.filter(email=email, customer__isnull=True).update(customer=customer)
    guest = request.session.pop("favorites", [])
    if guest:
        customer.favorites.add(*Product.objects.public().filter(pk__in=guest))
    request.session.cycle_key()
    request.session["customer"] = customer.pk
    return customer
