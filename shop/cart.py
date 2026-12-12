from django.db.models import Prefetch

from .models import Product, Variant


def basket(request):
    return request.session.get("basket", {})


def rows(contents):
    variants = Variant.objects.filter(pk__in=contents, active=True, product__in=Product.objects.public()).prefetch_related(
        Prefetch("product", queryset=Product.objects.prefetch_related("images")),
    )
    by_id = {str(variant.pk): variant for variant in variants}
    result = []
    for key, quantity in contents.items():
        variant = by_id.get(key)
        result.append({
            "key": key, "variant": variant, "quantity": quantity,
            "total": quantity * variant.current_price if variant else 0,
            "photo": next(iter(variant.product.images.all()), None) if variant else None,
            "valid": bool(variant and 1 <= quantity <= variant.available),
        })
    return result


def navbar_cart(request):
    contents = basket(request)
    rows_ = rows(contents)
    return {
        "cart_rows": rows_, "cart_count": sum(contents.values()),
        "cart_total": sum(row["total"] for row in rows_),
        "cart_valid": bool(rows_ and all(row["valid"] for row in rows_)),
    }
