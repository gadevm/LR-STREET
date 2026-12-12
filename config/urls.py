from django.conf import settings
from django.conf.urls.static import static
from django.db import connection
from django.http import HttpResponse
from django.urls import path

from shop import views, webhooks
from shop.admin import site


def health(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return HttpResponse("OK")


urlpatterns = [
    path("admin/", site.urls),
    path("healthz/", health),
    path("", views.home, name="home"),
    path("catalog/", views.catalog, name="catalog"),
    path("catalog/product/<slug:slug>/", views.product, name="product"),
    path("catalog/product/<slug:slug>/favorite/", views.toggle_favorite, name="toggle_favorite"),
    path("catalog/product/<slug:slug>/subscribe/", views.subscribe, name="subscribe"),
    path("cart/", views.cart_page, name="cart"),
    path("cart/change/", views.cart_change, name="cart_change"),
    path("checkout/", views.checkout, name="checkout"),
    path("checkout/pickups/", webhooks.pickup_list, name="pickup_list"),
    path("checkout/pickup/", webhooks.pickup_verify, name="pickup_verify"),
    path("checkout/cdek/", webhooks.cdek_widget, name="cdek_widget"),
    path("orders/<str:token>/", views.order_status, name="order"),
    path("orders/<str:token>/pay/", views.order_pay, name="order_pay"),
    path("orders/<str:token>/local-pay/", views.local_pay, name="local_pay"),
    path("orders/<str:token>/repeat/", views.repeat_order, name="repeat_order"),
    path("orders/<str:token>/cancel/", views.cancel_request, name="cancel_request"),
    path("orders/<str:token>/telegram/", views.link_telegram, name="link_telegram"),
    path("orders/<str:token>/review/<slug:slug>/", views.review, name="review"),
    path("stock/<str:action>/<str:token>/", views.subscription_action, name="subscription_action"),
    path("favorites/", views.favorites, name="favorites"),
    path("account/", views.account, name="account"),
    path("account/login/", views.login, name="login"),
    path("account/logout/", views.logout, name="logout"),
    path("support/", views.support, name="support"),
    path("webhooks/yookassa/", webhooks.yookassa),
    path("webhooks/telegram/", webhooks.telegram_hook),
]
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
