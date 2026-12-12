import time
from uuid import uuid4
from datetime import timedelta
from io import BytesIO

import pyotp
from PIL import Image, ImageOps, UnidentifiedImageError
from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Count, Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.html import format_html
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from . import providers
from .commerce import ShopError, inventory_events, register_refund, rub, valid_provider_id
from .models import (
    Category, Employee, Funnel, Landing, Notification, Order, OrderLine, OrderLog, Payment, Product,
    ProductImage, Promo, RefundRecord, Review, StoreSettings, Tag, Variant,
)
from .order_actions import employee_role, transition, visible_orders
from .tracking import allow, rate


class StaffLoginForm(AdminAuthenticationForm):
    otp = forms.RegexField(r"^[0-9]{6}$", label="Код из приложения", required=False,
                           widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}))

    def clean(self):
        username = (self.cleaned_data.get("username") or "").casefold()
        if not rate(self.request, "staff-login", 30, 600) or not allow(f"staff:{username}", 6, 600):
            raise forms.ValidationError("Слишком много попыток. Повторите позже.")
        return super().clean()

    @transaction.atomic
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not employee_role(user):
            raise forms.ValidationError("Вход сотрудника недоступен.")
        if settings.ADMIN_REQUIRE_OTP:
            employee = Employee.objects.select_for_update().filter(user=user).first()
            code = self.cleaned_data.get("otp", "")
            step = int(time.time()) // 30
            if (not employee or not employee.otp_secret or employee.otp_last_step >= step
                    or not pyotp.TOTP(employee.otp_secret).verify(code)):
                raise forms.ValidationError("Проверьте одноразовый код или обратитесь к владельцу.")
            employee.otp_last_step = step
            employee.save(update_fields=["otp_last_step"])


class SilverAdmin(admin.AdminSite):
    site_header = "LR STREET · Silver"
    site_title = "LR STREET"
    index_title = "Управление магазином"
    login_form = StaffLoginForm
    login_template = "admin/silver_login.html"
    index_template = "admin/silver_index.html"

    def has_permission(self, request):
        return bool(employee_role(request.user) and (
            not settings.ADMIN_REQUIRE_OTP or request.session.get("staff_otp") == request.user.pk
        ))

    @method_decorator(csrf_protect)
    def login(self, request, extra_context=None):
        response = super().login(request, extra_context)
        if request.method == "POST" and response.status_code == 302 and employee_role(request.user):
            request.session["staff_otp"] = request.user.pk
        return response

    def get_urls(self):
        return [
            path("analytics/", self.admin_view(self.analytics), name="analytics"),
        ] + super().get_urls()

    def analytics(self, request):
        if employee_role(request.user) not in {Employee.Role.OWNER, Employee.Role.ADMIN}:
            raise Http404
        try:
            days = max(1, min(366, int(request.GET.get("days", 30))))
        except ValueError:
            days = 30
        first_day = timezone.localdate() - timedelta(days=days - 1)
        test = request.GET.get("test") == "1"
        orders = Order.objects.filter(test=test, paid_at__date__gte=first_day)
        refunds = RefundRecord.objects.filter(order__test=test, refunded_at__date__gte=first_day)
        count = orders.count()
        total = orders.aggregate(value=Sum("total"))["value"] or 0
        returned = refunds.aggregate(value=Sum("amount"))["value"] or 0
        visits = Funnel.objects.filter(step="visit", day__gte=first_day).values("session")
        funnel = dict(Funnel.objects.filter(day__gte=first_day, session__in=visits).values("step").annotate(
            count=Count("session", distinct=True),
        ).values_list("step", "count"))
        if test:
            funnel = {}
        products = OrderLine.objects.filter(order__in=orders).values("name").annotate(
            count=Sum("quantity"), sales=Sum(models_total()),
        ).order_by("-count")
        promoters = list(orders.exclude(promo_code="").values("promo_code", "promo_blogger").annotate(
            uses=Count("pk"), gross=Sum("total"), discounts=Sum("discount"), postage=Sum("delivery"),
        ).order_by("promo_code"))
        refunds_by_code = dict(refunds.exclude(order__promo_code="").values("order__promo_code").annotate(
            value=Sum("amount"),
        ).values_list("order__promo_code", "value"))
        for promoter in promoters:
            promoter["refunds"] = refunds_by_code.get(promoter["promo_code"], 0)
            promoter["net"] = promoter["gross"] - promoter["refunds"]
        denominator = funnel.get("visit", 0)
        return render(request, "admin/silver_analytics.html", {
            **self.each_context(request), "title": "Аналитика", "days": days, "test": test, "count": count,
            "total": total, "returned": returned, "net": total - returned, "average": total // count if count else None,
            "steps": [(label, funnel.get(key, 0)) for key, label in [
                ("visit", "Посещение"), ("product", "Карточка"), ("cart", "Корзина"), ("checkout", "Оформление"), ("paid", "Оплата"),
            ]], "conversion": f"{100 * funnel.get('paid', 0) / denominator:.1f}%" if denominator else "—",
            "products": products, "promoters": promoters,
        })


def models_total():
    from django.db.models import F
    return F("unit_price") * F("quantity") - F("discount")


site = SilverAdmin(name="admin")


class AdminGate(admin.ModelAdmin):
    roles = {Employee.Role.OWNER, Employee.Role.ADMIN}

    def has_module_permission(self, request):
        return employee_role(request.user) in self.roles

    def has_view_permission(self, request, obj=None):
        return employee_role(request.user) in self.roles

    def has_add_permission(self, request):
        return self.has_view_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_view_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return employee_role(request.user) == Employee.Role.OWNER


class OwnerGate(AdminGate):
    roles = {Employee.Role.OWNER}


class RubleField(forms.DecimalField):
    def __init__(self, **kwargs):
        super().__init__(min_value=0, decimal_places=2, max_digits=10, **kwargs)

    def prepare_value(self, value):
        from decimal import Decimal
        return Decimal(value) / 100 if isinstance(value, int) else value

    def clean(self, value):
        amount = super().clean(value)
        return int(amount * 100) if amount is not None else None

    def has_changed(self, initial, data):
        if self.disabled or (initial in self.empty_values and data in self.empty_values):
            return False
        try:
            return initial != self.clean(data)
        except forms.ValidationError:
            return True


class VariantForm(forms.ModelForm):
    price = RubleField(label="Цена, ₽")
    sale_price = RubleField(label="Цена со скидкой, ₽", required=False)

    class Meta:
        model = Variant
        fields = "__all__"

    def clean(self):
        data = super().clean()
        price = data.get("price")
        sale = data.get("sale_price")
        stock = data.get("stock")
        if price is not None and (price <= 0 or sale is not None and not 0 < sale < price):
            self.add_error("sale_price", "Укажите положительную цену. Цена со скидкой должна быть ниже обычной.")
        if stock is not None and self.instance.pk:
            current = Variant.objects.select_for_update().get(pk=self.instance.pk)
            self.instance.reserved = current.reserved
            self.instance.low_notified = current.low_notified
            if "stock" not in self.changed_data:
                data["stock"] = current.stock
            if data["stock"] < current.reserved:
                self.add_error("stock", "Остаток не может быть меньше количества в резерве.")
        return data


class ImageForm(forms.ModelForm):
    class Meta:
        model = ProductImage
        fields = "__all__"

    def clean_image(self):
        uploaded = self.cleaned_data["image"]
        if "image" not in self.changed_data:
            return uploaded
        if uploaded.size > 12 * 1024 * 1024:
            raise forms.ValidationError("Размер фото ограничен 12 МБ.")
        try:
            with Image.open(uploaded) as image:
                if image.format not in {"JPEG", "PNG", "WEBP"} or getattr(image, "is_animated", False):
                    raise forms.ValidationError("Загрузите неподвижное фото JPEG, PNG или WebP.")
                if max(image.size) > 8000 or image.width * image.height > 32_000_000 or min(image.size) < 120:
                    raise forms.ValidationError("Допустимый размер фото от 120 пикселей до 32 мегапикселей.")
                image = ImageOps.exif_transpose(image).convert("RGB")
                image.thumbnail((1800, 1800))
                full = BytesIO()
                image.save(full, "WEBP", quality=86)
                image.thumbnail((640, 640))
                thumb = BytesIO()
                image.save(thumb, "WEBP", quality=83)
        except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise forms.ValidationError("Файл не удалось прочитать как фотографию.") from exc
        self.silver_thumb = ContentFile(thumb.getvalue(), name="thumb.webp")
        return ContentFile(full.getvalue(), name="photo.webp")

    def save(self, commit=True):
        image = super().save(commit=False)
        if hasattr(self, "silver_thumb"):
            image.thumb = self.silver_thumb
        if commit:
            image.save()
        return image


class VariantInline(admin.TabularInline):
    model = Variant
    form = VariantForm
    extra = 1
    readonly_fields = ["reserved"]
    can_delete = False


class PhotoInline(admin.StackedInline):
    model = ProductImage
    form = ImageForm
    extra = 1
    readonly_fields = ["preview"]

    @admin.display(description="Фото в каталоге")
    def preview(self, obj):
        return format_html('<img src="{}" width="100" alt="">', (obj.thumb or obj.image).url) if obj.image else "—"


@admin.register(Product, site=site)
class ProductAdmin(AdminGate):
    list_display = ["name", "published", "demo", "featured", "publish_at"]
    list_filter = ["published", "demo", "featured", "categories"]
    search_fields = ["name", "slug", "variants__sku"]
    prepopulated_fields = {"slug": ("name",)}
    filter_horizontal = ["categories", "tags", "recommendations"]
    inlines = [VariantInline, PhotoInline]
    readonly_fields = ["quick_links"]
    actions = ["publish", "unpublish"]

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (
            obj is None or not OrderLine.objects.filter(variant__product=obj).exists()
        )

    @admin.display(description="Действия")
    def quick_links(self, obj):
        if not obj.pk:
            return "—"
        return format_html('<a href="{}?preview=1">Открыть предпросмотр</a> · <a href="{}">Копировать карточку</a>',
                           reverse("product", args=[obj.slug]), reverse("admin:product_copy", args=[obj.pk]))

    @admin.action(description="Опубликовать выбранные товары")
    def publish(self, request, queryset):
        queryset.update(published=True)

    @admin.action(description="Снять выбранные товары с продажи")
    def unpublish(self, request, queryset):
        queryset.update(published=False)

    def get_urls(self):
        return [path("<int:pk>/copy/", self.admin_site.admin_view(self.copy), name="product_copy")] + super().get_urls()

    @transaction.atomic
    def copy(self, request, pk):
        if not self.has_add_permission(request):
            raise Http404
        original = get_object_or_404(Product, pk=pk)
        if request.method == "GET":
            return render(request, "admin/silver_action.html", {
                **self.admin_site.each_context(request), "title": f"Копировать «{original.name}»",
            })
        seed = uuid4().hex[:12]
        duplicate = Product.objects.create(
            name=f"{original.name[:130]} · копия", slug=f"{original.slug[:125]}-{seed}", description=original.description,
            size_chart=original.size_chart, source=original.source, demo=original.demo,
        )
        duplicate.categories.set(original.categories.all())
        duplicate.tags.set(original.tags.all())
        for variant in original.variants.all():
            Variant.objects.create(product=duplicate, sku=f"{variant.sku[:45]}-{seed}", color=variant.color,
                                   size=variant.size, price=variant.price, sale_price=variant.sale_price, stock=0,
                                   low_stock_threshold=variant.low_stock_threshold, active=variant.active)
        for photo in original.images.all():
            ProductImage.objects.create(product=duplicate, image=photo.image.name, thumb=photo.thumb.name,
                                        alt=photo.alt, color=photo.color, cover=photo.cover, position=photo.position)
        return redirect("admin:shop_product_change", duplicate.pk)

    def save_formset(self, request, form, formset, change):
        if formset.model is not Variant:
            return super().save_formset(request, form, formset, change)
        variants = formset.save(commit=False)
        for variant in variants:
            current = Variant.objects.select_for_update().filter(pk=variant.pk).first() if variant.pk else None
            before = current.available if current else 0
            variant.save()
            inventory_events(variant, before)
        formset.save_m2m()


@admin.register(Variant, site=site)
class StockAdmin(AdminGate):
    roles = {Employee.Role.OWNER, Employee.Role.ADMIN, Employee.Role.MANAGER}
    list_display = ["sku", "product", "color", "size", "stock", "reserved", "available"]
    search_fields = ["sku", "product__name"]
    list_filter = ["active", "color", "size"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ChoiceAdmin(AdminGate):
    prepopulated_fields = {"slug": ("name",)}


site.register(Category, ChoiceAdmin)
site.register(Tag, ChoiceAdmin)


@admin.register(Promo, site=site)
class PromoAdmin(AdminGate):
    list_display = ["code", "blogger", "percent", "amount", "enabled", "max_uses"]
    search_fields = ["code", "blogger"]

    class Form(forms.ModelForm):
        amount = RubleField(label="Фиксированная скидка, ₽")
        minimum = RubleField(label="Минимум товаров, ₽")

        class Meta:
            model = Promo
            fields = "__all__"

        def clean_code(self):
            return self.cleaned_data["code"].upper()

    form = Form


class SingletonAdmin(AdminGate):
    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StoreSettings, site=site)
class SettingsAdmin(SingletonAdmin):
    roles = {Employee.Role.OWNER}

    class Form(forms.ModelForm):
        delivery_fee = RubleField(label="Доставка, ₽", required=False)
        free_delivery_from = RubleField(label="Бесплатная доставка от, ₽", required=False)

        class Meta:
            model = StoreSettings
            fields = "__all__"

        def clean_support_telegram(self):
            url = self.cleaned_data["support_telegram"]
            if url and not url.startswith("https://t.me/"):
                raise forms.ValidationError("Укажите ссылку https://t.me/…")
            return url

    form = Form


@admin.register(Landing, site=site)
class LandingAdmin(SingletonAdmin):
    filter_horizontal = ["products"]
    readonly_fields = ["preview"]

    @admin.display(description="Предпросмотр")
    def preview(self, obj):
        return format_html('<a href="{}?preview=1">Открыть главную</a>', reverse("home"))


@admin.register(Review, site=site)
class ReviewAdmin(AdminGate):
    list_display = ["product", "public_name", "rating", "status", "created"]
    list_filter = ["status", "rating"]
    readonly_fields = ["order", "product", "public_name", "rating", "text", "created"]

    def has_add_permission(self, request):
        return False


class OrderLineInline(admin.TabularInline):
    model = OrderLine
    fields = readonly_fields = ["name", "sku", "color", "size", "unit_price", "quantity", "discount", "photo"]
    can_delete = False
    extra = 0

    def has_add_permission(self, request, obj):
        return False


class HistoryInline(admin.TabularInline):
    model = OrderLog
    fields = readonly_fields = ["created", "actor", "action", "detail"]
    can_delete = False
    extra = 0

    def has_add_permission(self, request, obj):
        return False


@admin.register(Order, site=site)
class OrderAdmin(AdminGate):
    roles = {Employee.Role.OWNER, Employee.Role.ADMIN, Employee.Role.MANAGER}
    list_display = ["id", "created", "payment_state", "state", "order_total", "pickup_city", "assigned", "test"]
    list_filter = ["payment_state", "state", "refund_state", "test"]
    search_fields = ["=id", "tracking", "pickup_code"]
    inlines = [OrderLineInline, HistoryInline]
    readonly_fields = [
        "email", "nickname", "recipient", "phone", "pickup_code", "pickup_city", "pickup_address", "order_total",
        "merchandise", "discount", "delivery", "promo_code", "payment_state", "state", "refund_state",
        "refunded_amount", "assigned", "tracking", "test", "created", "paid_at", "notification_status", "payment_check",
    ]
    fields = readonly_fields
    change_form_template = "admin/silver_order.html"

    def get_queryset(self, request):
        return visible_orders(request.user, super().get_queryset(request)).select_related("assigned")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Итого")
    def order_total(self, obj):
        return rub(obj.total)

    @admin.display(description="Уведомления")
    def notification_status(self, obj):
        return " · ".join(f"{job.channel}: {job.get_state_display()}" for job in obj.notifications.order_by("pk"))

    @admin.display(description="Сверка оплаты")
    def payment_check(self, obj):
        return " · ".join(
            f"{payment.get_state_display()} {payment.provider_id or ''} {payment.problem}".strip()
            for payment in obj.payments.all()
        ) or "—"

    def change_view(self, request, object_id, form_url="", extra_context=None):
        obj = self.get_object(request, object_id)
        can_act = obj and self.has_view_permission(request, obj)
        return super().change_view(request, object_id, form_url, {
            **(extra_context or {}), "can_act": can_act, "is_owner": employee_role(request.user) == Employee.Role.OWNER,
        })

    def get_urls(self):
        return [path("<int:pk>/workflow/", self.admin_site.admin_view(self.workflow), name="order_workflow")] + super().get_urls()

    @staticmethod
    def reconcile_refund(request, order, identifier):
        if employee_role(request.user) != Employee.Role.OWNER or not valid_provider_id(identifier):
            raise ShopError("Для сверки возврата нужен владелец и ID операции")
        payment = order.payments.filter(state=Payment.State.PAID).first()
        if not payment:
            raise ShopError("Оплата заказа не подтверждена")
        if settings.ADAPTERS == "local":
            try:
                amount = int(request.POST.get("amount", ""))
            except ValueError as exc:
                raise ShopError("Введите сумму учебного возврата в копейках") from exc
            data = {"id": identifier, "payment_id": payment.provider_id, "status": "succeeded",
                    "amount": {"currency": "RUB", "value": providers.provider_amount(amount)}}
        else:
            data = providers.yookassa("GET", f"refunds/{identifier}")
        if data.get("payment_id") != payment.provider_id or data.get("status") != "succeeded":
            raise ShopError("ЮKassa не подтвердила возврат для этого заказа")
        register_refund(identifier, data)

    def workflow(self, request, pk):
        if request.method != "POST":
            return HttpResponse(status=405)
        order = get_object_or_404(self.get_queryset(request), pk=pk)
        action = request.POST.get("action", "")
        try:
            if action == "refund":
                self.reconcile_refund(request, order, request.POST.get("refund_id", ""))
            else:
                transition(pk, action, user=request.user, detail=request.POST.get("detail", "")[:500],
                           tracking=request.POST.get("tracking", "")[:50].strip())
        except (ShopError, providers.ProviderError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Заказ обновлён.")
        return redirect("admin:shop_order_change", pk)


@admin.register(Notification, site=site)
class NotificationAdmin(OwnerGate):
    list_display = ["key", "order", "channel", "state", "attempts", "due", "problem"]
    list_filter = ["state", "channel"]
    readonly_fields = list_display + ["message_id"]
    fields = readonly_fields
    actions = ["retry"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Повторить после проверки получателя")
    def retry(self, request, queryset):
        queryset.filter(state__in=[Notification.State.REVIEW, Notification.State.FAILED]).update(
            state=Notification.State.WAIT, due=timezone.now(), attempts=0,
        )


class StaffRecord(admin.StackedInline):
    model = Employee
    extra = 0
    fields = ["role", "telegram_id"]


@admin.register(User, site=site)
class StaffUsers(OwnerGate, UserAdmin):
    inlines = [StaffRecord]
    list_display = ["username", "email", "is_staff", "is_active"]
    list_filter = ["is_staff", "is_active"]
    fieldsets = [
        (None, {"fields": ["username", "password"]}),
        ("Сотрудник", {"fields": ["email", "is_staff", "is_active"]}),
    ]
    add_fieldsets = [(None, {"classes": ["wide"], "fields": ["username", "password1", "password2"]})]
    filter_horizontal = []
