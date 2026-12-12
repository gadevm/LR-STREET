import argparse
import os
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import sync_playwright

parser = argparse.ArgumentParser(description="Сквозная проверка демомагазина в Chromium.")
parser.add_argument("--url", default="http://127.0.0.1:3000")
parser.add_argument("--screenshots", type=Path, required=True)
parser.add_argument("--chromium")
args = parser.parse_args()
base = args.url.rstrip("/")
scratch = args.screenshots
scratch.mkdir(parents=True, exist_ok=True)
root = Path(__file__).resolve().parents[1]
suffix = uuid4().hex[:8]
product_slug = f"mobile-test-{suffix}"
product_name = f"Учебный товар {suffix}"


def overflow(page):
    return page.evaluate("document.documentElement.scrollWidth - innerWidth")


def goto(page, path):
    response = page.goto(base + path, wait_until="domcontentloaded")
    assert response.status == 200, (path, response.status)


def buy(page, email, screenshot=None):
    if not page.locator("input[name=pickup]").input_value():
        page.locator("#id_city").fill("Москва")
        page.get_by_role("button", name="Выбрать пункт СДЭК").click()
        page.get_by_role("button", name="DEMO-MSK-01", exact=False).click()
        page.locator("#id_recipient").wait_for()
    page.locator("#id_email").fill(email)
    page.locator("#id_recipient").fill("Тестовый Получатель")
    page.locator("#id_phone").fill("+79990000000")
    page.get_by_role("checkbox").check()
    if screenshot:
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path=scratch / screenshot, full_page=True)
    page.get_by_role("button", name="Перейти к оплате").click()
    page.get_by_role("button", name="Подтвердить тестовую оплату").click(timeout=10000)
    page.get_by_role("heading", name="Оплачен").wait_for(timeout=10000)
    return page.url


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=args.chromium, args=["--no-sandbox"])
    for width in (320, 390, 768, 1440):
        page = browser.new_page(viewport={"width": width, "height": 930}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        for route in ("/", "/catalog/", "/catalog/product/tee/"):
            goto(page, route)
            assert overflow(page) <= 1, (width, route, overflow(page))
        goto(page, "/")
        if width in (390, 1440):
            page.screenshot(path=scratch / f"silver-after-{width}.png", full_page=True)
        page.get_by_role("link", name="Смотреть коллекцию").first.click()
        if width <= 680:
            page.get_by_role("button", name="Поиск и фильтры").click()
            page.get_by_role("dialog", name="Поиск и фильтры").wait_for()
            page.get_by_role("button", name="Закрыть фильтры").click()
        page.get_by_role("link", name="Футболка Oversize", exact=False).first.click()
        page.get_by_role("combobox", name="Размер", exact=True).select_option("XL")
        assert page.get_by_role("button", name="В корзину", exact=True).is_disabled()
        assert page.get_by_role("button", name="Уведомить о наличии").is_visible()
        page.get_by_role("combobox", name="Размер", exact=True).select_option("M")
        assert page.get_by_role("button", name="В корзину", exact=True).is_enabled()
        page.get_by_role("button", name="В корзину", exact=True).click()
        drawer = page.get_by_role("dialog", name="Корзина")
        drawer.wait_for(state="visible", timeout=6000)
        assert overflow(page) <= 1
        drawer.get_by_role("link", name="Оформить заказ").click()
        page.get_by_label("Город доставки").fill("Москва")
        page.get_by_role("button", name="Выбрать пункт СДЭК").click()
        page.get_by_role("button", name="DEMO-MSK-01", exact=False).click()
        assert page.get_by_text("DEMO-MSK-01 · Москва, учебный ПВЗ № 1").is_visible()
        assert overflow(page) <= 1
        page.locator("#id_recipient").wait_for(state="visible", timeout=6000)
        assert not errors, (width, errors)
        if width == 390:
            buy(page, f"guest-{suffix}@example.invalid", "silver-checkout-390.png")
        print(f"PASS viewport {width}", flush=True)
        page.close()

    admin = os.environ.get("SILVER_SMOKE_ADMIN")
    if not admin:
        browser.close()
        raise SystemExit(0)
    page = browser.new_page(viewport={"width": 390, "height": 930})
    goto(page, "/admin/login/")
    page.locator("#id_username").fill(admin)
    page.locator("#id_password").fill(os.environ["SILVER_SMOKE_PASSWORD"])
    page.get_by_role("button", name="Войти").click()
    page.get_by_text("Управление магазином").wait_for(timeout=10000)
    goto(page, "/admin/shop/product/add/")
    page.locator("#id_name").fill(product_name)
    page.locator("#id_name").blur()
    page.locator("#id_slug").fill(product_slug)
    page.locator("#id_description").fill("Карточка для локальной проверки загрузки.")
    page.locator("#id_published").check()
    page.locator("#id_demo").check()
    page.locator("#id_variants-0-sku").fill(f"MOBILE-{suffix}-M")
    page.locator("#id_variants-0-color").fill("Чёрный")
    page.locator("#id_variants-0-size").fill("M")
    page.locator("#id_variants-0-price").fill("2890")
    page.locator("#id_variants-0-stock").fill("1")
    page.locator("#id_images-0-image").set_input_files(root / "shop/demo_media/tee.webp")
    page.locator("#id_images-0-cover").check()
    page.locator("#images-group .add-row a").click()
    page.locator("#id_images-1-image").set_input_files(root / "shop/demo_media/tee-detail.webp")
    page.locator("#id_images-1-position").fill("1")
    page.locator("#variants-group .add-row a").click()
    page.locator("#id_variants-1-sku").fill(f"MOBILE-{suffix}-L")
    page.locator("#id_variants-1-color").fill("Чёрный")
    page.locator("#id_variants-1-size").fill("L")
    page.locator("#id_variants-1-price").fill("2990")
    page.locator("#id_variants-1-stock").fill("2")
    page.screenshot(path=scratch / "silver-admin-390.png")
    page.locator("input[name='_save']").click()
    page.wait_for_load_state("domcontentloaded")
    assert "/add/" not in page.url, page.locator(".errorlist").all_text_contents()
    goto(page, f"/catalog/product/{product_slug}/")
    assert page.get_by_role("heading", name=product_name).is_visible()
    assert page.get_by_role("button", name="Следующая фотография").is_visible()
    page.get_by_role("combobox", name="Размер", exact=True).select_option("L")
    re_price = page.locator("[data-price]").inner_text()
    assert "2" in re_price and "990" in re_price, re_price
    assert overflow(page) <= 1
    print("PASS mobile admin, two photos and sizes", flush=True)

    buyer = browser.new_page(viewport={"width": 390, "height": 930})
    goto(buyer, f"/catalog/product/{product_slug}/")
    buyer.get_by_role("combobox", name="Размер", exact=True).select_option("M")
    buyer.get_by_role("button", name="Купить сейчас").click()
    order_url = buy(buyer, f"mobile-{suffix}@example.invalid")
    goto(buyer, f"/catalog/product/{product_slug}/")
    buyer.get_by_role("combobox", name="Размер", exact=True).select_option("M")
    assert buyer.get_by_role("button", name="В корзину", exact=True).is_disabled()
    goto(page, "/admin/shop/product/")
    page.get_by_role("link", name=product_name).first.click()
    page.locator("#id_variants-0-price").fill("3190")
    page.locator("#id_images-0-image").set_input_files(root / "shop/demo_media/tee-detail.webp")
    page.locator("input[name='_save']").click()
    page.wait_for_load_state("domcontentloaded")
    assert "/change/" not in page.url, page.locator(".errorlist").all_text_contents()
    buyer.goto(order_url)
    snapshot = buyer.locator(".summary-row").first.inner_text().replace("\u00a0", " ").replace("\u202f", " ")
    assert "2 890 ₽" in snapshot, snapshot
    print("PASS last mobile size purchase and order snapshot", flush=True)
    browser.close()
