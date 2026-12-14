# LR STREET · магазин в Telegram

Клиент выбирает вещи, оформляет доставку и платит в Telegram. Карта использует отдельный HTTPS-адрес. Витрина сайта в этом сценарии не нужна. Контейнеры базы и shop_worker из установки f216550 должны работать. Бот разделяет с сайтом товары, остатки, акции, заказы и фотографии. Изменения ассортимента видны на обоих каналах.

## 1. Подготовка VDS

Для установки на Ubuntu с Nginx укажите A-запись поддомена карты на IP VDS, откройте TCP 80 и 443. Ниже замените pickup.example.org на этот поддомен. Выполняйте от root. Для уже клонированной ветки используйте git pull --ff-only в её каталоге вместо повторного клонирования.

```bash
apt-get update && apt-get install -y git certbot python3-certbot-nginx
git clone --branch feature/telegram-store --single-branch https://github.com/gadevm/LR-STREET.git /opt/lr-street-bot
cd /opt/lr-street-bot
bash ops/telegram.sh init
nano /opt/lr-street-demo/.env.map
nano /opt/lr-street-demo/.env.bot
```

Команда init сохраняет существующие файлы. Секреты остаются на сервере за пределами исходников и Docker-образа. Не отправляйте их в чат. При обновлении ранней версии бота допишите недостающие переменные вручную.

## 2. Настройки

В .env.map заполните следующие поля.

| Переменная | Значение |
|---|---|
| ALLOWED_HOSTS | Домен карты без протокола, localhost и 127.0.0.1 через запятую |
| MAPS_BROWSER_KEY | Браузерный ключ JavaScript API Яндекс Карт с ограничением по домену карты |
| CDEK_CLIENT_ID, CDEK_CLIENT_SECRET | Пара ключей API СДЭК для выбранной среды |
| CDEK_TEST | 1 для учебного API или 0 для настоящих ПВЗ |
| TRUST_EDGE_CLIENT_IP | 1 при использовании приложенного конфига Nginx |

В .env.bot укажите настройки магазина.

| Переменная | Значение |
|---|---|
| STOREFRONT_TOKEN | Токен отдельного бота от @BotFather без webhook |
| STOREFRONT_ADMINS | Числовые Telegram ID владельцев через запятую. У них есть доступ к контактам получателей |
| STOREFRONT_SUPPORT | Контакт поддержки |
| STOREFRONT_MAP | Полная ссылка https://pickup.example.org/pickup/ с завершающим слешем |
| STOREFRONT_POLICY | Текст или ссылка на условия продажи, обработки данных, доставки и возврата. До 3500 знаков |
| STOREFRONT_YOOKASSA | В @BotFather откройте своего бота, Payments, ЮKassa. Сначала используйте выданный тестовый provider token с :TEST: |
| STOREFRONT_VAT | Код НДС по настройкам кассы. Заполнение включает передачу receipt с электронной почтой и доставкой. Пустое значение отключает передачу receipt |
| YOOKASSA_SHOP_ID, YOOKASSA_SECRET_KEY | Доступ API того же магазина для проверки полного возврата |
| STOREFRONT_LIVE | 0 до проверки тестового заказа |
| STOREFRONT_TERMS | Оставьте пустым для магазина одежды. Текст условий включает отдельную витрину файлов за Stars |

## 3. Карта и запуск

Замените значение domain на свой поддомен. Если он уже обслуживается Nginx, перенесите location /pickup/ в существующий HTTPS-блок вместо создания второго сервера.

```bash
cd /opt/lr-street-bot
domain=pickup.example.org
sed "s/pickup.example.org/$domain/g" ops/telegram-map.nginx > /etc/nginx/sites-available/lr-map
ln -s /etc/nginx/sites-available/lr-map /etc/nginx/sites-enabled/lr-map
nginx -t && systemctl reload nginx
certbot --nginx -d "$domain" --redirect
bash ops/telegram.sh deploy
bash ops/telegram.sh logs
curl -fsS "https://$domain/pickup/" | grep '<title>'
```

deploy сохраняет дамп PostgreSQL в /root, собирает образ, применяет миграции и запускает только карту и бота. Для обновлений повторите deploy. Остановить оба сервиса можно командой bash ops/telegram.sh stop. При остановке существующие заказы и товары сохраняются. Восстановление базы описано в DEPLOY.md. Для резервного копирования фотографий отдельно сохраняйте том media.

## 4. Приёмка

1. Владелец и покупатель открывают личный чат и отправляют /start. Проверьте /admin с обоих аккаунтов. У покупателя панель должна быть недоступна.
2. В /admin создайте модель, загрузите фото, добавьте размер в формате «Чёрный | M | 2900 | 5» и опубликуйте. Укажите остаток с учётом резерва. Назначение хита поднимает модель в списке. На рабочей оплате учебные товары скрыты.
3. Проверьте /catalog, поиск, избранное, мерки, корзину, скидку и доставку. Стоимость доставки задаётся StoreSettings, по умолчанию 350 ₽. Карта выбирает ПВЗ. Расчёта тарифа перевозчика и автоматического создания накладной нет.
4. Откройте карту, найдите город, подтвердите ПВЗ, проверьте итог и проведите тестовый платёж. В /orders проверьте статус. После истечения неоплаченного резерва shop_worker освобождает товар. После запроса оплаты резерв продлевается на 30 минут. При позднем платеже потребуется ручная сверка.
5. В /admin откройте заказы бота, примите в сборку. Создайте отправление в кабинете СДЭК, внесите трек и проверьте уведомление покупателю. После выдачи отметьте выполнение вручную.
6. Проверьте отмену до отправки. Для оплаченного заказа проведите полный возврат в кабинете ЮKassa. Нажмите проверку возврата в боте. Остатки вернутся только после подтверждения API. Частичные возвраты разбирайте вручную.

## 5. Перед реальными продажами

Проверьте доступы, условия магазина, стоимость доставки, соответствие схемы чеков и ставки НДС настройкам ЮKassa. В коде передаётся полная предоплата, дополнительные операции по чекам проводятся отдельно. Проверьте доступ к базе и отключите публичный доступ к демонстрационной витрине, если она ещё работает на HTTP. Сохраните базу и работающий worker. Уберите учебные промокоды, включая SILVER10. В настройках магазина подтвердите готовность продавца. При закрытой веб-админке после всех проверок это можно сделать на VDS.

```bash
cd /opt/lr-street-demo
docker compose -p lr-street-demo -f compose.yaml -f compose.demo.yaml exec web python manage.py shell -c "from shop.models import Promo, StoreSettings; Promo.objects.filter(code='SILVER10').update(enabled=False); StoreSettings.objects.filter(pk=1).update(seller_ready=True)"
```

Переключите СДЭК на рабочие ключи с CDEK_TEST=0, установите рабочий provider token с :LIVE:, STOREFRONT_LIVE=1 и ключи проверки возвратов. Повторите deploy. Не меняйте среду при наличии открытых счетов.

[ЮKassa для Telegram](https://yookassa.ru/docs/support/payments/onboarding/integration/cms-module/telegram) · [Telegram Payments](https://core.telegram.org/bots/payments) · [Виджет СДЭК](https://github.com/cdek-it/widget)
