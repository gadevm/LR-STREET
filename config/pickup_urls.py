from django.conf import settings
from django.shortcuts import render
from django.urls import path
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt

from shop.webhooks import cdek_widget


@xframe_options_exempt
def pickup(request):
    response = render(request, "bot_map.html", {"api_key": settings.MAPS_BROWSER_KEY})
    response["Content-Security-Policy"] = (
        "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"
    )
    return response


urlpatterns = [path("pickup/", pickup), path("pickup/offices/", csrf_exempt(cdek_widget))]
