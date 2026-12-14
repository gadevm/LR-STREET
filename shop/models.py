import secrets
import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


def guest_token():
    return secrets.token_urlsafe(32)


class Category(models.Model):
    POSTURE = [(1, "Верх"), (2, "Низ")]
    name = models.CharField("Название", max_length=80)
    slug = models.SlugField("Адрес", unique=True)
    section = models.PositiveSmallIntegerField("Раздел", choices=POSTURE, default=1)
    position = models.PositiveIntegerField("Позиция", default=0)
    size_chart = models.TextField("Мерки в сантиметрах", blank=True)

    class Meta:
        ordering = ["section", "position", "name"]
        verbose_name = "Категория"
        verbose_name_plural = "Категории"

    def __str__(self):
        return self.name


class Tag(models.Model):
    name = models.CharField("Название", max_length=80)
    slug = models.SlugField("Адрес", unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Стиль"
        verbose_name_plural = "Стили"

    def __str__(self):
        return self.name


class ProductQuerySet(models.QuerySet):
    def public(self):
        products = self.filter(published=True).filter(Q(publish_at__isnull=True) | Q(publish_at__lte=timezone.now()))
        return products.filter(demo=False) if settings.PRODUCTION else products


class Product(models.Model):
    class Source(models.TextChoices):
        UNKNOWN = "", "Не указан"
        MADE = "made", "Производство"
        BOUGHT = "bought", "Закупка"

    name = models.CharField("Название", max_length=150)
    slug = models.SlugField("Адрес", unique=True, max_length=150)
    description = models.TextField("Описание", blank=True)
    categories = models.ManyToManyField(Category, verbose_name="Категории", related_name="products", blank=True)
    tags = models.ManyToManyField(Tag, verbose_name="Стили", related_name="products", blank=True)
    size_chart = models.TextField("Мерки модели в сантиметрах", blank=True)
    source = models.CharField("Источник", max_length=10, choices=Source, blank=True)
    published = models.BooleanField("Опубликован", default=False)
    publish_at = models.DateTimeField("Публикация по Москве", null=True, blank=True)
    new_until = models.DateTimeField("Показывать NEW до", null=True, blank=True)
    featured = models.BooleanField("Хит", default=False)
    recommendations = models.ManyToManyField("self", symmetrical=False, blank=True, verbose_name="Рекомендации")
    demo = models.BooleanField("Демонстрационный товар", default=False)
    created = models.DateTimeField(auto_now_add=True)
    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ["-created", "-pk"]
        verbose_name = "Товар"
        verbose_name_plural = "Товары"

    def __str__(self):
        return self.name

    @property
    def new(self):
        return self.new_until and self.new_until >= timezone.now()


class Variant(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    sku = models.CharField("Артикул", max_length=65, unique=True)
    color = models.CharField("Цвет", max_length=55)
    size = models.CharField("Размер", max_length=35, default="Единый")
    price = models.PositiveIntegerField("Цена", help_text="В копейках")
    sale_price = models.PositiveIntegerField("Цена со скидкой", null=True, blank=True)
    stock = models.PositiveIntegerField("Остаток", default=0)
    reserved = models.PositiveIntegerField("Зарезервировано", default=0, editable=False)
    low_stock_threshold = models.PositiveIntegerField("Порог малого остатка", default=2)
    active = models.BooleanField("Доступна на витрине", default=True)
    low_notified = models.BooleanField(default=False, editable=False)

    class Meta:
        ordering = ["pk"]
        verbose_name = "Вариация"
        verbose_name_plural = "Вариации"
        constraints = [
            models.UniqueConstraint(fields=["product", "color", "size"], name="unique_variant"),
            models.CheckConstraint(condition=Q(stock__gte=F("reserved")), name="variant_stock_covers_reserve"),
            models.CheckConstraint(
                condition=Q(price__gt=0) & (Q(sale_price__isnull=True) | Q(sale_price__lt=F("price"), sale_price__gt=0)),
                name="variant_prices_valid",
            ),
        ]

    @property
    def available(self):
        return self.stock - self.reserved

    @property
    def current_price(self):
        return self.sale_price if self.sale_price is not None else self.price

    def __str__(self):
        return f"{self.product} · {self.color} · {self.size}"


def image_name(instance, name):
    return f"products/{uuid.uuid4().hex}.webp"


class ProductImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField("Фото", upload_to=image_name)
    thumb = models.ImageField(upload_to=image_name, blank=True, editable=False)
    color = models.CharField("Цвет для галереи", max_length=55, blank=True)
    alt = models.CharField("Описание фото", max_length=150, blank=True)
    cover = models.BooleanField("Обложка", default=False)
    position = models.PositiveIntegerField("Позиция", default=0)

    class Meta:
        ordering = ["-cover", "position", "pk"]
        verbose_name = "Фотография"
        verbose_name_plural = "Фотографии"


class StoreSettings(models.Model):
    delivery_fee = models.PositiveIntegerField("Доставка, коп.", default=35000, null=True, blank=True)
    free_delivery_from = models.PositiveIntegerField("Бесплатная доставка от, коп.", null=True, blank=True)
    maintenance = models.BooleanField("Техработы", default=False)
    seller_ready = models.BooleanField("Владелец подтвердил готовность принимать оплату", default=False)
    support_telegram = models.URLField("Telegram поддержки", blank=True)
    support_email = models.EmailField("Email поддержки", blank=True)
    dispatch_text = models.TextField("Доставка и сроки", blank=True)
    return_text = models.TextField("Условия возврата", blank=True)
    privacy_text = models.TextField("Обработка данных", blank=True)
    seller_text = models.TextField("Реквизиты продавца и условия продажи", blank=True)
    daily_report = models.BooleanField("Ежедневный отчёт", default=True)
    daily_report_time = models.TimeField("Время отчёта, Москва", default="21:00")

    class Meta:
        verbose_name = "Настройки магазина"
        verbose_name_plural = "Настройки магазина"

    def __str__(self):
        return "Настройки магазина"


class Landing(models.Model):
    banner = models.CharField("Баннер", max_length=200, blank=True)
    title = models.CharField("Заголовок", max_length=140, default="Wear your attitude.")
    collection_title = models.CharField("Название подборки", max_length=140, default="First Collection")
    description = models.TextField("Описание коллекции", default="От повседневного Casual до элегантной классики — для тех, кто ценит комфорт, качество и индивидуальность.")
    manifest = models.TextField("Текст о бренде", default="Не следуй за стилем —\nсоздавай свой.")
    products = models.ManyToManyField(Product, blank=True, verbose_name="Подборка товаров")

    class Meta:
        verbose_name = "Главная страница"
        verbose_name_plural = "Главная страница"

    def __str__(self):
        return "Главная страница"


class Promo(models.Model):
    code = models.CharField("Код", max_length=40, unique=True)
    blogger = models.CharField("Блогер", max_length=100, blank=True)
    percent = models.PositiveSmallIntegerField("Процент", default=0)
    amount = models.PositiveIntegerField("Фиксированная скидка, коп.", default=0)
    minimum = models.PositiveIntegerField("Минимум товаров, коп.", default=0)
    max_uses = models.PositiveIntegerField("Лимит использований", null=True, blank=True)
    starts = models.DateTimeField("Начало", null=True, blank=True)
    ends = models.DateTimeField("Окончание", null=True, blank=True)
    enabled = models.BooleanField("Действует", default=True)

    class Meta:
        verbose_name = "Промокод"
        verbose_name_plural = "Промокоды"
        constraints = [models.CheckConstraint(
            condition=Q(percent__range=(1, 100), amount=0) | Q(percent=0, amount__gt=0), name="promo_discount_valid",
        )]

    def save(self, *args, **kwargs):
        self.code = self.code.strip().upper()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.code


class Customer(models.Model):
    email = models.EmailField(unique=True)
    nickname = models.CharField(max_length=33, blank=True)
    favorites = models.ManyToManyField(Product, blank=True)


class Order(models.Model):
    class PaymentState(models.TextChoices):
        WAIT = "waiting", "Ожидает оплаты"
        PAID = "paid", "Оплачен"
        CANCELED = "canceled", "Платёж отменён"
        REVIEW = "review", "Требует сверки"

    class State(models.TextChoices):
        NEW = "new", "Новый"
        PACKING = "packing", "В сборке"
        SHIPPED = "shipped", "Отправлен"
        DONE = "done", "Завершён"
        PAUSED = "paused", "Отмена запрошена"
        CANCELED = "canceled", "Отменён"

    class Refund(models.TextChoices):
        NONE = "", "Возврат не запрошен"
        WAIT = "waiting", "Ожидает возврата"
        PARTIAL = "partial", "Частично возвращён"
        DONE = "refunded", "Возвращён"

    checkout_key = models.UUIDField(unique=True, editable=False)
    access_token = models.CharField(max_length=45, unique=True, default=guest_token, editable=False)
    session_key = models.CharField(max_length=64, blank=True)
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL)
    email = models.EmailField("Email")
    nickname = models.CharField("Telegram-ник", max_length=33, blank=True)
    recipient = models.CharField("Получатель", max_length=150)
    phone = models.CharField("Телефон", max_length=25)
    pickup_code = models.CharField("Код ПВЗ", max_length=50)
    pickup_city = models.CharField("Город ПВЗ", max_length=100)
    pickup_address = models.CharField("Адрес ПВЗ", max_length=500)
    merchandise = models.PositiveIntegerField("Товары, коп.")
    discount = models.PositiveIntegerField("Скидка, коп.", default=0)
    delivery = models.PositiveIntegerField("Доставка, коп.")
    total = models.PositiveIntegerField("Итого, коп.")
    promo = models.ForeignKey(Promo, null=True, blank=True, on_delete=models.PROTECT)
    promo_code = models.CharField(max_length=40, blank=True)
    promo_blogger = models.CharField(max_length=100, blank=True)
    promo_slot = models.BooleanField(default=False)
    payment_state = models.CharField("Оплата", max_length=12, choices=PaymentState, default=PaymentState.WAIT)
    state = models.CharField("Сборка", max_length=12, choices=State, default=State.NEW)
    refund_state = models.CharField("Возврат", max_length=12, choices=Refund, blank=True)
    refunded_amount = models.PositiveIntegerField(default=0)
    reserved_until = models.DateTimeField()
    reserve_active = models.BooleanField(default=True)
    stock_returned = models.BooleanField(default=False)
    assigned = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    tracking = models.CharField("Трек-номер", max_length=50, blank=True)
    cancel_reason = models.TextField("Причина отмены", blank=True)
    before_pause = models.CharField(max_length=12, choices=State, blank=True)
    telegram_chat = models.CharField(max_length=24, blank=True)
    test = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pk"]
        verbose_name = "Заказ"
        verbose_name_plural = "Заказы"

    def __str__(self):
        return f"Заказ №{self.pk}"


class OrderLine(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="lines")
    variant = models.ForeignKey(Variant, on_delete=models.PROTECT)
    name = models.CharField(max_length=150)
    sku = models.CharField(max_length=65)
    color = models.CharField(max_length=55)
    size = models.CharField(max_length=35)
    unit_price = models.PositiveIntegerField()
    quantity = models.PositiveIntegerField()
    discount = models.PositiveIntegerField(default=0)
    photo = models.CharField(max_length=255, blank=True)

    @property
    def total(self):
        return self.unit_price * self.quantity - self.discount


class Payment(models.Model):
    class State(models.TextChoices):
        NEW = "new", "Создаётся"
        PENDING = "pending", "В ожидании"
        PAID = "succeeded", "Оплачен"
        CANCELED = "canceled", "Отменён"
        REVIEW = "review", "Требует сверки"

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payments")
    idempotency = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    provider_id = models.CharField(max_length=64, null=True, blank=True, unique=True)
    confirmation_url = models.URLField(max_length=2048, blank=True)
    state = models.CharField(max_length=12, choices=State, default=State.NEW)
    problem = models.CharField(max_length=140, blank=True)
    created = models.DateTimeField(auto_now_add=True)


class RefundRecord(models.Model):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="refunds")
    provider_id = models.CharField(max_length=64, unique=True)
    amount = models.PositiveIntegerField()
    refunded_at = models.DateTimeField(default=timezone.now)


class OrderLog(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="history")
    action = models.CharField(max_length=60)
    detail = models.CharField(max_length=500, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)


class Notification(models.Model):
    class State(models.TextChoices):
        WAIT = "waiting", "В очереди"
        SENDING = "sending", "Отправляется"
        DONE = "sent", "Отправлено"
        REVIEW = "review", "Требует проверки"
        FAILED = "failed", "Ошибка"

    key = models.CharField(max_length=160, unique=True)
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="notifications", null=True, blank=True)
    channel = models.CharField(max_length=15)
    recipient = models.CharField(max_length=254)
    payload = models.JSONField(default=dict)
    state = models.CharField(max_length=10, choices=State, default=State.WAIT)
    attempts = models.PositiveIntegerField(default=0)
    due = models.DateTimeField(default=timezone.now, db_index=True)
    message_id = models.CharField(max_length=50, blank=True)
    problem = models.CharField(max_length=140, blank=True)

    class Meta:
        verbose_name = "Задача уведомления"
        verbose_name_plural = "Уведомления"


class EmailChallenge(models.Model):
    key = models.CharField(max_length=130, unique=True)
    digest = models.CharField(max_length=64)
    expires = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    created = models.DateTimeField(auto_now=True)


class RateLimit(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    count = models.PositiveIntegerField(default=0)
    expires = models.DateTimeField(db_index=True)


class Subscription(models.Model):
    variant = models.ForeignKey(Variant, on_delete=models.CASCADE, related_name="subscriptions")
    email = models.EmailField()
    confirmed = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    notified = models.BooleanField(default=False)
    token = models.CharField(max_length=45, unique=True, default=guest_token, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["variant", "email"], name="subscribe_once")]


class Review(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "На модерации"
        PUBLIC = "public", "Опубликован"
        REJECTED = "rejected", "Отклонён"

    order = models.ForeignKey(Order, on_delete=models.CASCADE)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="reviews")
    public_name = models.CharField("Публичное имя", max_length=45, default="Покупатель")
    rating = models.PositiveSmallIntegerField("Оценка")
    text = models.TextField("Отзыв", max_length=2000)
    status = models.CharField("Модерация", max_length=12, choices=Status, default=Status.PENDING)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Отзыв"
        verbose_name_plural = "Отзывы"
        constraints = [
            models.UniqueConstraint(fields=["order", "product"], name="review_once"),
            models.CheckConstraint(condition=Q(rating__range=(1, 5)), name="review_rating_range"),
        ]


class Employee(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Владелец"
        ADMIN = "admin", "Администратор"
        MANAGER = "manager", "Менеджер"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="employee")
    role = models.CharField("Роль", max_length=10, choices=Role)
    telegram_id = models.CharField("ID в Telegram", max_length=24, null=True, blank=True, unique=True)
    otp_secret = models.CharField(max_length=32, blank=True, editable=False)
    otp_last_step = models.BigIntegerField(default=-1, editable=False)

    class Meta:
        verbose_name = "Сотрудник"
        verbose_name_plural = "Сотрудники"


class TelegramLink(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="telegram_links")
    token = models.CharField(max_length=45, default=guest_token, unique=True)
    expires = models.DateTimeField()
    used = models.BooleanField(default=False)


class TelegramUpdate(models.Model):
    update_id = models.BigIntegerField(unique=True)
    created = models.DateTimeField(auto_now_add=True)


class Funnel(models.Model):
    session = models.CharField(max_length=64)
    step = models.CharField(max_length=15)
    day = models.DateField(db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["session", "step", "day"], name="one_daily_event")]


class LocalDelivery(models.Model):
    """Outgoing Telegram messages captured by the local adapter."""

    operation = models.CharField(max_length=160, unique=True)
    recipient = models.CharField(max_length=254)
    body = models.JSONField(default=dict)
    created = models.DateTimeField(auto_now_add=True)


class BotFile(models.Model):
    title = models.CharField(max_length=32)
    stars = models.PositiveIntegerField()
    file_id = models.TextField()
    listed = models.BooleanField(default=False)


class BotInvoice(models.Model):
    buyer = models.BigIntegerField()
    item = models.ForeignKey(BotFile, on_delete=models.PROTECT)
    stars = models.PositiveIntegerField()
    payload = models.CharField(max_length=64, unique=True, default=guest_token)
    checkout = models.CharField(max_length=255, blank=True)
    created = models.DateTimeField(auto_now_add=True)


class BotReceipt(models.Model):
    invoice = models.OneToOneField(BotInvoice, on_delete=models.PROTECT)
    charge = models.CharField(max_length=255, unique=True)
    delivered = models.BooleanField(default=False)
    refunded = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)


class StoreChat(models.Model):
    uid = models.BigIntegerField(primary_key=True)
    cart = models.JSONField(default=dict)
    favorites = models.ManyToManyField(Product, blank=True)
    promo = models.CharField(max_length=40, blank=True)
    step = models.CharField(max_length=80, blank=True)
    draft = models.JSONField(default=dict)
    search = models.CharField(max_length=80, blank=True)
    updated = models.DateTimeField(auto_now=True)


class StoreSale(models.Model):
    order = models.OneToOneField(Order, on_delete=models.PROTECT)
    buyer = models.ForeignKey(StoreChat, on_delete=models.PROTECT)
    checkout = models.CharField(max_length=255, blank=True)
    tg_charge = models.CharField(max_length=255, unique=True, null=True)
    provider_charge = models.CharField(max_length=255, unique=True, null=True)
    refund_requested = models.BooleanField(default=False)
