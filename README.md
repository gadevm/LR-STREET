# LR STREET · Silver

Витрина одежды и мобильная админка. Витрина использует Django 5.2, PostgreSQL, шаблоны, CSS и обычный JavaScript. Исходный лендинг Silver сохранён в истории Git. Карта СДЭК используется для выбора ПВЗ. Отправление оформляется вручную в кабинете СДЭК.

- [Памятка владельцу](docs/OWNER.md)
- [Развёртывание, интеграции и восстановление](docs/DEPLOY.md)
- [Результаты приёмки](docs/QA.md)

## Запуск локально

Понадобятся Python 3.12 и PostgreSQL. Без `DATABASE_URL` доступен быстрый запуск на SQLite. Для проверки параллельных резервов и назначения сотрудника используйте PostgreSQL.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py seed_demo
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:3000
```

Запустите `python manage.py shop_worker` в отдельном терминале. Витрина доступна по `http://127.0.0.1:3000/`, каталог по `/catalog/`, админка по `/admin/`. При выборе другого порта измените `PUBLIC_BASE_URL` в `.env`.

В учебном режиме есть ПВЗ в Москве и Санкт-Петербурге, промокод `SILVER10` и экран тестовой оплаты. Письма появляются в `mail/`. Исходящие сообщения Telegram фиксируются в таблице `shop_localdelivery`. Для учебных заказов используйте вымышленные контакты. Изображения в демокаталоге сгенерированы для проверки загрузки и вёрстки.

## Проверки

```sh
python manage.py makemigrations --check --dry-run
python manage.py test
node --check static/silver/shop.js
```

CI поднимает PostgreSQL, применяет миграции, запускает тесты, `check --deploy` и собирает образ. Агент очереди сверяет зависшие резервы, отправляет уведомления, обрабатывает повторы и публикует суточную сводку. `python manage.py shop_status` выводит состояние очереди и оплат без контактов покупателей.
