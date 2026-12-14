from uuid import uuid4

from django.db import transaction

from .commerce import ShopError, inventory_events
from .models import Product, Variant
from .storefront_bot import button, page_rows, price


def manage(flow, action, n):
    if action == "stocknew":
        return flow.prompt("stocknew", "Введите название модели. Она появится в черновиках.")
    if action == "stock":
        rows = page_rows(
            Product.objects.all(),
            n,
            "stock",
            lambda p: button(("● " if p.published else "○ ") + p.name, f"stockitem:{p.pk}"),
        )
        return flow.prompt("", "Управление ассортиментом", [button("+ Модель", "stocknew")] + rows)
    if action == "stockedit":
        v = Variant.objects.filter(pk=n).first()
        if v:
            return flow.prompt(
                f"stockedit:{n}",
                f"{v}\nВведите цену в рублях и общий остаток через пробел. "
                f"В резерве {v.reserved}. Новая цена сбросит скидку.",
            )
    p = Product.objects.filter(pk=n).first()
    if not p:
        raise ShopError("Товар не найден.")
    questions = {
        "stocksize": "Введите цвет, размер, цену в рублях и остаток через |\nЧёрный | XL | 4200 | 5",
        "stockdesc": "Введите описание.",
        "stockphoto": "Пришлите фотографию модели.",
    }
    if action in questions:
        return flow.prompt(f"{action}:{n}", questions[action])
    if action in ("stockshow", "stockhide"):
        if action == "stockshow" and not p.variants.filter(active=True).exists():
            raise ShopError("Сначала добавьте размер и цену.")
        p.published = action == "stockshow"
        p.save(update_fields=["published"])
    rows = [
        button(f"{v.color} · {v.size} · {price(v.current_price)} · {v.available} шт.", f"stockedit:{v.pk}")
        for v in p.variants.all()[:80]
    ]
    rows += [
        button("+ Размер и цвет", f"stocksize:{n}"),
        button("+ Фото", f"stockphoto:{n}"),
        button("Описание", f"stockdesc:{n}"),
        button(
            "Скрыть" if p.published else "Опубликовать", f"{'stockhide' if p.published else 'stockshow'}:{n}"
        ),
        button("‹ К списку", "stock"),
    ]
    flow.prompt(
        "",
        f"{p.name} · фото {p.images.count()}\n{p.description[:400]}\nВыберите вариант для изменения цены и остатка.",
        rows,
    )


def edit(flow, msg):
    step, _, key = flow.chat.step.partition(":")
    text = msg.get("text", "").strip()
    if step == "stocknew":
        if not 1 <= len(text) <= 150:
            raise ShopError("Название от 1 до 150 символов.")
        p = Product.objects.create(name=text, slug="lr-" + uuid4().hex)
    elif step in ("stocksize", "stockedit"):
        parts = [v.strip() for v in text.split("|")] if step == "stocksize" else text.split()
        if (
            len(parts) != (4 if step == "stocksize" else 2)
            or not all(x.isascii() and x.isdigit() and len(x) <= 6 for x in parts[-2:])
            or int(parts[-2]) == 0
        ):
            raise ShopError("Проверьте формат, целую цену и остаток.")
        with transaction.atomic():
            if step == "stocksize":
                color, size = parts[:2]
                if not 1 <= len(color) <= 55 or not 1 <= len(size) <= 35:
                    raise ShopError("Проверьте цвет и размер.")
                p = Product.objects.get(pk=key)
                if p.variants.filter(color=color, size=size).exists():
                    raise ShopError("Такой вариант уже есть.")
                v = Variant(product=p, sku="LR-" + uuid4().hex)
            else:
                v = Variant.objects.select_for_update().get(pk=key)
                p = v.product
            before = v.available
            v.price, v.stock, v.sale_price = int(parts[-2]) * 100, int(parts[-1]), None
            if v.stock < v.reserved:
                raise ShopError("Остаток меньше резерва.")
            v.save()
            inventory_events(v, before)
    else:
        p = Product.objects.get(pk=key)
        if step == "stockdesc":
            p.description = text
            p.save(update_fields=["description"])
        elif step == "stockphoto":
            if not msg.get("photo"):
                raise ShopError("Отправьте фото без сжатия в архив.")
            save_photo(flow, p, msg["photo"][-1]["file_id"])
    return manage(flow, "stockitem", p.pk)


def save_photo(flow, p, file_id):
    import os
    from io import BytesIO

    import requests
    from django.core.files.base import ContentFile
    from PIL import Image, ImageOps

    from .models import ProductImage

    info = flow.bot.api("getFile", file_id=file_id)
    url = "https://api.telegram.org/file/bot" + os.environ["STOREFRONT_TOKEN"] + "/" + info["file_path"]
    try:
        res = requests.get(url, timeout=10)
        res.raise_for_status()
        with Image.open(BytesIO(res.content)) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
            photo = ProductImage(product=p, cover=not p.images.exists(), alt=p.name)
            for field, limit in [(photo.image, 1600), (photo.thumb, 480)]:
                image.thumbnail((limit, limit))
                buf = BytesIO()
                image.save(buf, "WEBP", quality=86)
                field.save("image.webp", ContentFile(buf.getvalue()), save=False)
            photo.save()
    except (OSError, ValueError):
        raise ShopError("Не удалось сохранить фото. Попробуйте снова.") from None
