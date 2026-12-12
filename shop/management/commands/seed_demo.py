from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from shop.models import Category, Landing, Product, ProductImage, Promo, Tag, Variant

MEDIA = Path(__file__).resolve().parents[2] / "demo_media"

ITEMS = [
    ("tee", "Футболка Oversize", "Свободный крой со спущенной линией плеча и круглой горловиной.",
     "tees", ["streetwear", "oversize", "casual"], "Чёрный", 349000, [("M", 8), ("L", 3), ("XL", 0)]),
    ("hoodie", "Худи Street", "Плотное худи свободного кроя с глубоким капюшоном и карманом.",
     "hoodies", ["streetwear", "oversize"], "Графит", 699000, [("M", 4), ("L", 8)]),
    ("shirt", "Рубашка Classic", "Прямой силуэт, мягкая линия плеча и классический воротник.",
     "shirts", ["casual", "classic"], "Серебристый", 479000, [("M", 3), ("L", 2)]),
    ("cap", "Кепка LR", "Лёгкая шестипанельная кепка с регулируемой застёжкой.",
     "accessories", ["streetwear"], "Чёрный", 199000, [("Единый", 6)]),
]


class Command(BaseCommand):
    help = "Добавить четыре демонстрационных товара и учебный промокод SILVER10."

    @transaction.atomic
    def handle(self, *args, **options):
        if settings.PRODUCTION:
            raise CommandError("Демокаталог недоступен в рабочей среде")
        names = [
            ("tees", "Футболки", 1), ("hoodies", "Худи", 1), ("shirts", "Рубашки", 1),
            ("jackets", "Куртки", 1), ("pants", "Штаны", 2), ("accessories", "Аксессуары", 1),
        ]
        categories = {}
        for position, (slug, name, section) in enumerate(names):
            categories[slug], _ = Category.objects.get_or_create(slug=slug, defaults={
                "name": name, "position": position, "section": section,
                "size_chart": "M — грудь 92–98 см\nL — грудь 99–106 см\nXL — грудь 107–114 см" if slug != "accessories" else "Единый — обхват головы 54–60 см",
            })
        tags = {}
        for name in ("Streetwear", "Oversize", "Casual", "Classic"):
            tags[name.lower()], _ = Tag.objects.get_or_create(slug=name.lower(), defaults={"name": name})
        landing = Landing.objects.get(pk=1)
        for slug, name, description, category, styles, color, price, sizes in ITEMS:
            item, created = Product.objects.get_or_create(slug=slug, defaults={
                "name": name, "description": description, "published": True, "demo": True,
                "featured": slug == "hoodie", "new_until": timezone.now() + timedelta(days=30) if slug == "tee" else None,
            })
            if not created:
                continue
            item.categories.add(categories[category])
            item.tags.add(*(tags[style] for style in styles))
            landing.products.add(item)
            for index, (size, stock) in enumerate(sizes, 1):
                Variant.objects.create(product=item, sku=f"DEMO-{slug.upper()}-{index}", color=color, size=size,
                                       stock=stock, price=price, sale_price=179000 if slug == "cap" else None)
            for position, suffix in enumerate(("", "-detail")):
                path = MEDIA / f"{slug}{suffix}.webp"
                if not path.exists():
                    continue
                image = ProductImage(product=item, position=position, cover=position == 0, color=color, alt=name)
                image.image.save(path.name, ContentFile(path.read_bytes()), save=False)
                image.save()
        Promo.objects.get_or_create(code="SILVER10", defaults={"percent": 10, "blogger": "Учебный промокод"})
        self.stdout.write(self.style.SUCCESS("Демокаталог готов. Учебный промокод SILVER10."))
