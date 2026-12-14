# LR STREET в Telegram

Бот работает в личных чатах и использует PostgreSQL и фотографии магазина версии f216550. Одежду покупатель оформляет на сайте. Перед приёмом реальных заказов настройте HTTPS и боевые интеграции по DEPLOY.md. Деморежим сайта не принимает реальные платежи за одежду.

Для цифровых документов предусмотрена отдельная оплата Telegram Stars. Оставьте STOREFRONT_TERMS пустой до проверки поддержки, условий продажи и выдачи в тестовой среде. Не используйте этот раздел для оплаты одежды.

## Установка на существующую демоверсию VDS

Выполняйте от root. Сохраните резервную копию базы. Проверьте, что установлен релиз f216550. Команды собирают отдельный образ из ветки бота и добавляют три таблицы. Сайт и его образ остаются прежними.

```bash
set -e
cd /opt/lr-street-demo
test "$(cat .lr-street-demo-release)" = f216550
umask 077
docker compose -p lr-street-demo -f compose.yaml -f compose.demo.yaml exec -T db pg_dump -U silver -Fc silver > "/root/lr-before-bot-$(date +%s).dump"
git clone --branch feature/telegram-store --single-branch https://github.com/gadevm/LR-STREET.git /opt/lr-street-bot
cd /opt/lr-street-bot
docker build -t lr-street:telegram .
touch /opt/lr-street-demo/.env.bot
chmod 600 /opt/lr-street-demo/.env.bot
nano /opt/lr-street-demo/.env.bot
```

Создайте отдельного бота у @BotFather без webhook. Вставьте в .env.bot свои значения. Используйте числовой ID личного аккаунта администратора. Несколько ID разделяйте запятой. Не публикуйте токен в чате или Git.

```dotenv
STOREFRONT_TOKEN=
STOREFRONT_ADMINS=
STOREFRONT_SUPPORT=
STOREFRONT_TERMS=
```

Поддержка — контакт продавца для /paysupport. Условия — текст или ссылка на условия продажи цифровых файлов, до 3500 символов. Настройте PUBLIC_BASE_URL в основном .env на доступный адрес сайта.

```bash
cd /opt/lr-street-demo
bot_compose() {
  docker compose -p lr-street-demo -f compose.yaml -f /opt/lr-street-bot/compose.bot.yaml "$@"
}
bot_compose run --rm --no-deps storefront_bot python manage.py migrate shop 0003 --noinput
bot_compose up -d --no-deps storefront_bot
bot_compose logs --tail 30 storefront_bot
```

После изменения .env.bot повторите команду up с --force-recreate. Остановка — bot_compose stop storefront_bot. Запускайте только один экземпляр. Для нового сеанса терминала заново определите функцию из блока выше.

## Проверка

- Отправьте /start и /catalog. Проверьте фото, размеры, наличие и переход к модели на сайте.
- Откройте /admin. Проверьте последние заказы и управление хитами. Изменения хитов влияют и на сайт. Обычный пользователь не должен видеть панель.
- Отправьте администратором собственный документ с подписью «50 Лукбук». Проверьте черновик, затем опубликуйте. Число задаёт цену от 1 до 9999 Stars. Название до 32 символов.
- В тестовой среде Telegram проверьте покупку с другого аккаунта, повторную выдачу через /purchases и возврат через /admin. После возврата повторная выдача закрывается, уже скачанные копии остаются у покупателя.
- Если документ не доставлен, покупатель может получить его через /purchases. При споре сверьте номер покупки и историю Stars. Для платежа без соответствующего счёта потребуется ручная сверка.

[Документация Telegram Stars](https://core.telegram.org/bots/payments-stars)
