from django.conf import settings

from .cart import navbar_cart
from .commerce import offer_available
from .models import StoreSettings


def storefront(request):
    if request.path.startswith("/admin/"):
        return {}
    store = StoreSettings.objects.filter(pk=1).first()
    return {
        **navbar_cart(request), "store": store, "store_open": offer_available(store),
        "demo_mode": settings.ADAPTERS == "local",
        "customer_signed_in": bool(request.session.get("customer")),
    }
