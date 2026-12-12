from django import template

from shop.commerce import rub

register = template.Library()


@register.filter
def money(value):
    return rub(value) if value is not None else "—"


@register.filter
def display_variant(product):
    variants = [variant for variant in product.variants.all() if variant.active]
    return min(variants, key=lambda variant: (variant.available <= 0, variant.current_price), default=None)
