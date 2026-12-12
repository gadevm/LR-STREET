import re
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import F, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from . import providers
from .cart import basket
from .commerce import ShopError, begin_payment, local_payment_result, offer_available, price_cart, queue, reconcile
from .forms import CheckoutForm, CodeForm, EmailForm, ReviewForm
from .identity import current_customer, send_code, sign_in, verify_code
from .models import Category, Landing, Order, Payment, Product, Review, StoreSettings, Subscription, Tag, TelegramLink, Variant, guest_token
from .order_actions import employee_role, transition
from .tracking import browser_id, rate, track


def product_queryset():
    return Product.objects.public().prefetch_related("images", "variants", "categories", "tags")


def home(request):
    track(request, "visit")
    preview = request.GET.get("preview") == "1" and employee_role(request.user)
    landing = Landing.objects.filter(pk=1).first() or Landing()
    items = product_queryset()
    if landing.pk and landing.products.exists():
        items = items.filter(pk__in=landing.products.all())
    categories = Category.objects.filter(products__in=Product.objects.public()).distinct()
    tags = Tag.objects.filter(products__in=Product.objects.public()).distinct()
    return render(request, "shop/home.html", {"landing": landing, "products": items[:4], "categories": categories,
                                               "tags": tags, "preview": preview})


def catalog(request):
    track(request, "visit")
    public = Product.objects.public()
    products = product_queryset()
    options = request.GET
    query = options.get("q", "").strip()[:100]
    if query:
        products = products.filter(
            Q(name__icontains=query) | Q(categories__name__icontains=query) | Q(variants__sku__icontains=query),
        )
    for lookup, name in (("categories__slug", "category"), ("categories__section", "section"), ("tags__slug", "tag")):
        value = options.get(name, "")[:80]
        if value and (name != "section" or value in {"1", "2"}):
            products = products.filter(**{lookup: value})
    variants = Variant.objects.filter(active=True, product__in=public)
    options_variants = variants
    for key in ("color", "size"):
        value = options.get(key, "")[:60]
        if value:
            variants = variants.filter(**{key: value})
    if options.get("available") == "1":
        variants = variants.filter(stock__gt=F("reserved"))
    collection = options.get("collection")
    if collection == "new":
        products = products.filter(new_until__gte=timezone.now())
    elif collection == "hit":
        products = products.filter(featured=True)
    elif collection == "sale":
        variants = variants.filter(sale_price__isnull=False)
    for param, lookup in (("min", "gte"), ("max", "lte")):
        try:
            bound = Decimal(options.get(param, ""))
            if bound.is_finite() and 0 <= bound <= 10000000:
                variants = variants.filter(
                    Q(**{f"sale_price__{lookup}": int(bound * 100)})
                    | Q(sale_price__isnull=True, **{f"price__{lookup}": int(bound * 100)}),
                )
        except InvalidOperation:
            pass
    if options.get("color") or options.get("size") or options.get("available") or options.get("min") or options.get("max") or collection == "sale":
        products = products.filter(pk__in=variants.values("product_id"))
    categories = Category.objects.filter(products__in=public).distinct()
    tags = Tag.objects.filter(products__in=public).distinct()
    from django.core.paginator import Paginator
    page = Paginator(products.distinct(), 24).get_page(options.get("page"))
    query_string = options.copy()
    query_string.pop("page", None)
    return render(request, "shop/catalog.html", {
        "products": page, "page_obj": page, "query_string": query_string.urlencode(),
        "categories": categories, "tags": tags, "filters": options,
        "colors": options_variants.order_by("color").values_list("color", flat=True).distinct(),
        "sizes": options_variants.order_by("size").values_list("size", flat=True).distinct(),
        "show_new": public.filter(new_until__gte=timezone.now()).exists(),
        "show_hit": public.filter(featured=True).exists(),
        "show_sale": options_variants.filter(sale_price__isnull=False).exists(),
    })


def favorite_ids(request):
    customer = current_customer(request)
    return customer.favorites.values_list("pk", flat=True) if customer else request.session.get("favorites", [])


def product(request, slug):
    preview = request.GET.get("preview") == "1" and employee_role(request.user)
    queryset = Product.objects.all() if preview else Product.objects.public()
    item = get_object_or_404(queryset.prefetch_related("images", "variants", "categories"), slug=slug)
    if not preview:
        track(request, "visit")
        track(request, "product")
    variants = [variant for variant in item.variants.all() if variant.active]
    photos = [{"url": image.image.url, "color": image.color, "alt": image.alt or item.name} for image in item.images.all()]
    variants_data = [{"id": variant.pk, "color": variant.color, "size": variant.size, "sku": variant.sku,
                      "price": variant.current_price, "old": variant.price if variant.sale_price else None,
                      "stock": variant.available} for variant in variants]
    default = next((variant for variant in variants if variant.available), variants[0] if variants else None)
    related = product_queryset().filter(variants__active=True, variants__stock__gt=F("variants__reserved")).exclude(pk=item.pk)
    suggestions = list(related.filter(pk__in=item.recommendations.all()).distinct()[:4])
    if len(suggestions) < 4:
        suggestions.extend(related.filter(categories__in=item.categories.all()).exclude(
            pk__in=[suggestion.pk for suggestion in suggestions],
        ).distinct()[:4 - len(suggestions)])
    chart = item.size_chart or next((category.size_chart for category in item.categories.all() if category.size_chart), "")
    return render(request, "shop/product.html", {
        "item": item, "preview": preview, "variants": variants, "variants_data": variants_data, "photos": photos,
        "default": default, "suggestions": suggestions, "chart": chart, "favorite": item.pk in favorite_ids(request),
        "reviews": item.reviews.filter(status=Review.Status.PUBLIC).order_by("-created"),
    })


def redirect_back(request, default):
    url = request.POST.get("next", "")
    if url.startswith("/") and not url.startswith("//") and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        return redirect(url)
    return redirect(default)


def cart_page(request):
    return render(request, "shop/cart.html")


@require_POST
def cart_change(request):
    contents = basket(request).copy()
    operation = request.POST.get("operation")
    key = request.POST.get("variant", "")
    if not re.fullmatch(r"[0-9]{1,12}", key):
        raise Http404
    if operation == "remove":
        contents.pop(key, None)
    else:
        variant = get_object_or_404(Variant.objects.filter(active=True, product__in=Product.objects.public()), pk=key)
        try:
            quantity = int(request.POST.get("quantity", "1"))
        except ValueError:
            quantity = 0
        if operation == "add":
            quantity += contents.get(key, 0)
        if not 1 <= quantity <= min(25, variant.available):
            messages.error(request, "Укажите количество в пределах доступного остатка.")
            return redirect_back(request, "cart")
        if operation == "buy" and offer_available(StoreSettings.objects.filter(pk=1).first()):
            request.session["buy_now"] = {key: quantity}
            track(request, "cart")
            return redirect(reverse("checkout") + "?mode=buy")
        if operation not in {"add", "update"}:
            raise Http404
        if key not in contents and len(contents) >= 40:
            messages.error(request, "В корзине можно сохранить до 40 вариаций.")
            return redirect_back(request, "cart")
        contents[key] = quantity
        track(request, "cart")
    request.session["basket"] = contents
    if operation == "add":
        messages.success(request, "Товар добавлен в корзину")
        return redirect(reverse("cart") + "?open=1")
    return redirect_back(request, "cart")


def checkout(request):
    session_key = browser_id(request)
    customer = current_customer(request)
    mode = "buy" if request.GET.get("mode") == "buy" else ""
    contents = request.session.get("buy_now", {}) if mode else basket(request)
    if request.method == "POST" and not rate(request, "checkout", 45, 600):
        return HttpResponse("Слишком много попыток", status=429)
    checkout_key = request.POST.get("checkout_key", "")
    try:
        existing = Order.objects.filter(checkout_key=uuid.UUID(checkout_key), session_key=session_key).first()
    except ValueError:
        existing = None
    if existing:
        return pay_or_status(request, existing)
    track(request, "checkout")
    store = StoreSettings.objects.filter(pk=1).first()
    if not offer_available(store):
        return render(request, "shop/checkout.html", {"closed": True, "mode": mode}, status=503)
    quote = None
    code = request.POST.get("promo", "")[:40]
    priced_code = code
    try:
        quote = price_cart(contents, code, store=store)
    except ShopError as exc:
        messages.error(request, str(exc))
        if code:
            try:
                quote = price_cart(contents, store=store)
                priced_code = ""
            except ShopError:
                pass
    data = request.POST.copy()
    initial = {"email": customer.email if customer else "", "nickname": customer.nickname if customer else "",
               "checkout_key": uuid.uuid4(), "quote": quote.signed(session_key) if quote else ""}
    form = CheckoutForm(initial=initial)
    if request.method == "POST":
        intent = data.get("intent")
        form = CheckoutForm(data)
        if intent == "pay" and quote and priced_code == code and form.is_valid():
            try:
                pickup = providers.check_pickup(form.cleaned_data["pickup"], form.cleaned_data["city"])
                claimed_customer = customer if customer and customer.email == form.cleaned_data["email"] else None
                from .commerce import reserve_order
                order = reserve_order(contents, form.cleaned_data, pickup, key=form.cleaned_data["checkout_key"],
                                      session_key=session_key, customer=claimed_customer)
            except (ShopError, providers.ProviderError) as exc:
                messages.error(request, str(exc))
            else:
                request.session.pop("buy_now" if mode else "basket", None)
                return pay_or_status(request, order)
        data["quote"] = initial["quote"]
        data["checkout_key"] = checkout_key or initial["checkout_key"]
        if intent != "pay":
            form = CheckoutForm(initial=data)
        else:
            errors = form.errors
            form = CheckoutForm(data)
            form._errors = errors
    return render(request, "shop/checkout.html", {"form": form, "quote": quote, "mode": mode,
                   "maps_key": settings.MAPS_BROWSER_KEY, "picked_label": data.get("pickup_label", "")})


def pay_or_status(request, order):
    try:
        return redirect(begin_payment(order))
    except (ShopError, providers.ProviderError) as exc:
        messages.info(request, str(exc))
        return redirect("order", token=order.access_token)


def order_status(request, token):
    order = get_object_or_404(Order.objects.prefetch_related("lines"), access_token=token)
    customer = current_customer(request)
    can_manage = customer is not None and customer.pk == order.customer_id
    reviews = []
    if order.state == Order.State.DONE:
        seen = set()
        for line in order.lines.select_related("variant__product"):
            product_id = line.variant.product_id
            if product_id not in seen:
                reviews.append(line.variant.product)
                seen.add(product_id)
    return render(request, "shop/order.html", {
        "order": order, "can_manage": can_manage, "reviews_to_write": reviews,
        "telegram_bot": settings.TELEGRAM_BOT_USERNAME,
    })


@require_POST
def order_pay(request, token):
    if not rate(request, "order-pay", 30, 600):
        return HttpResponse(status=429)
    return pay_or_status(request, get_object_or_404(Order, access_token=token))


@require_http_methods(["GET", "POST"])
def local_pay(request, token):
    if settings.ADAPTERS != "local":
        raise Http404
    order = get_object_or_404(Order, access_token=token)
    payment = get_object_or_404(order.payments, state__in=[Payment.State.PENDING, Payment.State.PAID, Payment.State.CANCELED])
    if request.method == "POST":
        if request.POST.get("result") not in {"paid", "canceled"}:
            return HttpResponse(status=400)
        reconcile(payment.provider_id, local_payment_result(payment, request.POST["result"] == "paid"))
        return redirect("order", token=token)
    return render(request, "shop/local_pay.html", {"order": order})


def favorites(request):
    return render(request, "shop/favorites.html", {"products": product_queryset().filter(pk__in=favorite_ids(request))})


@require_POST
def toggle_favorite(request, slug):
    item = get_object_or_404(Product.objects.public(), slug=slug)
    customer = current_customer(request)
    if customer:
        if customer.favorites.filter(pk=item.pk).exists():
            customer.favorites.remove(item)
        else:
            customer.favorites.add(item)
    else:
        saved = list(request.session.get("favorites", []))
        if item.pk in saved:
            saved.remove(item.pk)
        elif len(saved) < 200:
            saved.append(item.pk)
        request.session["favorites"] = saved
    return redirect_back(request, reverse("product", args=[slug]))


@require_http_methods(["GET", "POST"])
def login(request):
    next_url = request.GET.get("next", "")
    if not next_url.startswith("/") or not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        next_url = reverse("account")
    email_form = EmailForm()
    code_form = CodeForm()
    awaiting = request.session.get("otp_email")
    if request.method == "POST":
        if not rate(request, "customer-login", 25, 600):
            return HttpResponse("Слишком много попыток", status=429)
        if request.POST.get("action") == "send":
            email_form = EmailForm(request.POST)
            if email_form.is_valid():
                email = email_form.cleaned_data["email"]
                try:
                    send_code(email, "login")
                except ShopError as exc:
                    messages.error(request, str(exc))
                else:
                    request.session["otp_email"] = email
                    messages.success(request, "Код отправлен на email")
                    return redirect(request.get_full_path())
        elif awaiting:
            code_form = CodeForm(request.POST)
            if code_form.is_valid() and verify_code(awaiting, "login", code_form.cleaned_data["code"]):
                request.session.pop("otp_email", None)
                sign_in(request, awaiting)
                return redirect(next_url)
            messages.error(request, "Код недействителен. Проверьте письмо или запросите новый.")
    return render(request, "shop/login.html", {"email_form": email_form, "code_form": code_form, "awaiting": awaiting})


def account(request):
    customer = current_customer(request)
    if not customer:
        return redirect("login")
    if request.method == "POST":
        nick = request.POST.get("nickname", "").strip()
        if nick and not re.fullmatch(r"@[A-Za-z0-9_]{5,32}", nick):
            messages.error(request, "Укажите ник в формате @username.")
        else:
            customer.nickname = nick
            customer.save(update_fields=["nickname"])
            messages.success(request, "Профиль сохранён")
        return redirect("account")
    return render(request, "shop/account.html", {
        "customer": customer, "orders": Order.objects.filter(customer=customer),
        "subscriptions": Subscription.objects.filter(email=customer.email, active=True).select_related("variant__product"),
    })


@require_POST
def logout(request):
    request.session.pop("customer", None)
    request.session.pop("otp_email", None)
    request.session.cycle_key()
    return redirect("home")


@require_POST
def repeat_order(request, token):
    order = get_object_or_404(Order, access_token=token)
    contents = basket(request).copy()
    for line in order.lines.select_related("variant"):
        variant = line.variant
        key = str(variant.pk)
        if (len(contents) < 40 or key in contents) and variant.active and Product.objects.public().filter(pk=variant.product_id).exists():
            count = min(25, variant.available, line.quantity + contents.get(key, 0))
            if count > 0:
                contents[key] = count
    request.session["basket"] = contents
    messages.info(request, "Проверьте доступные позиции и актуальные цены.")
    return redirect("cart")


@require_POST
def cancel_request(request, token):
    order = get_object_or_404(Order, access_token=token)
    if not rate(request, "cancel", 20, 600):
        return HttpResponse(status=429)
    try:
        customer = current_customer(request)
        if not customer or customer.pk != order.customer_id:
            purpose = f"cancel:{order.pk}"
            if request.POST.get("action") == "send":
                send_code(order.email, purpose)
                messages.success(request, "Код для отмены отправлен на email заказа.")
                return redirect("order", token=token)
            if not verify_code(order.email, purpose, request.POST.get("code", "")[:6]):
                raise ShopError("Для запроса отмены нужен действующий код из письма.")
        transition(order.pk, "customer-cancel", detail=request.POST.get("reason", ""))
        messages.success(request, "Запрос отмены принят.")
    except ShopError as exc:
        messages.error(request, str(exc))
    return redirect("order", token=token)


@require_POST
def subscribe(request, slug):
    item = get_object_or_404(Product.objects.public(), slug=slug)
    if not rate(request, "stock", 15, 900):
        return HttpResponse("Слишком много попыток", status=429)
    variant_id = request.POST.get("variant", "")
    if not variant_id.isdecimal() or len(variant_id) > 12:
        raise Http404
    with transaction.atomic():
        variant = get_object_or_404(Variant.objects.select_for_update(), product=item, active=True, pk=variant_id)
        if variant.available:
            messages.info(request, "Этот вариант сейчас в наличии.")
            return redirect("product", slug=slug)
        form = EmailForm(request.POST)
        customer = current_customer(request)
        if not customer and not form.is_valid():
            messages.error(request, "Введите действительный email.")
            return redirect("product", slug=slug)
        email = customer.email if customer else form.cleaned_data["email"]
        subscriber, created = Subscription.objects.select_for_update().get_or_create(
            variant=variant, email=email, defaults={"confirmed": bool(customer)},
        )
        if not created and (not subscriber.active or subscriber.notified):
            subscriber.token = guest_token()
            subscriber.active = True
            subscriber.notified = False
        if customer:
            subscriber.confirmed = True
        subscriber.save()
        if not subscriber.confirmed:
            pickup = settings.PUBLIC_BASE_URL + reverse("subscription_action", args=["confirm", subscriber.token])
            queue(f"subscription:{subscriber.pk}:{subscriber.token}", "email", email, {
                "subject": "Подтвердите подписку · LR STREET", "text": pickup,
                "subscription": subscriber.pk, "subscription_token": subscriber.token,
            })
    messages.success(request, "Подписка сохранена." if subscriber.confirmed else "Подтвердите адрес по ссылке из письма.")
    return redirect("product", slug=slug)


@require_http_methods(["GET", "POST"])
def subscription_action(request, action, token):
    if action not in {"confirm", "unsubscribe"}:
        raise Http404
    subscriber = get_object_or_404(Subscription.objects.select_related("variant__product"), token=token)
    if request.method == "POST":
        from .commerce import inventory_events
        with transaction.atomic():
            variant = Variant.objects.select_for_update().get(pk=subscriber.variant_id)
            subscriber = get_object_or_404(Subscription.objects.select_for_update(), pk=subscriber.pk, token=token)
            if action == "confirm" and subscriber.active:
                subscriber.confirmed = True
            elif action == "unsubscribe":
                subscriber.active = False
            subscriber.save(update_fields=["active", "confirmed"])
            if action == "confirm" and variant.available:
                inventory_events(variant, 0)
        messages.success(request, "Подписка обновлена.")
        return redirect("product", slug=variant.product.slug)
    return render(request, "shop/subscription.html", {"action": action, "item": subscriber.variant.product})


@require_http_methods(["GET", "POST"])
def review(request, token, slug):
    order = get_object_or_404(Order, access_token=token, state=Order.State.DONE)
    item = get_object_or_404(Product, slug=slug, pk__in=order.lines.values("variant__product"))
    form = ReviewForm(request.POST or None)
    if request.method == "POST" and form.is_valid() and rate(request, "review", 15, 900):
        public_name = form.cleaned_data["public_name"] or "Покупатель"
        public_text = form.cleaned_data["text"]
        sensitive = re.search(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}|(?:\+?\d[ ()-]?){10,}", f"{public_name} {public_text}")
        if sensitive or order.recipient.casefold() in f"{public_name} {public_text}".casefold():
            form.add_error("text", "Уберите личные данные из публичного отзыва.")
        else:
            _, created = Review.objects.get_or_create(order=order, product=item, defaults={
                "public_name": public_name, "rating": form.cleaned_data["rating"], "text": public_text,
            })
            messages.info(request, "Отзыв отправлен на модерацию." if created else "Отзыв на этот товар уже оставлен.")
            return redirect("order", token=token)
    return render(request, "shop/review.html", {"item": item, "form": form})


@require_POST
def link_telegram(request, token):
    order = get_object_or_404(Order, access_token=token)
    if not rate(request, "telegram-link", 15, 600):
        return HttpResponse(status=429)
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        order.telegram_links.filter(used=False).update(used=True)
        if request.POST.get("action") == "unlink":
            order.telegram_chat = ""
            order.save(update_fields=["telegram_chat"])
            messages.success(request, "Уведомления в Telegram отключены.")
            return redirect("order", token=token)
        if not settings.TELEGRAM_BOT_USERNAME:
            raise Http404
        link = TelegramLink.objects.create(order=order, expires=timezone.now() + timedelta(minutes=15))
    return redirect(f"https://t.me/{settings.TELEGRAM_BOT_USERNAME}?start={link.token}")


def support(request):
    return render(request, "shop/support.html")
