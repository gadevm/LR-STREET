#!/usr/bin/env bash
# Run from a checkout of feature/telegram-store on the existing VDS.
set -euo pipefail
umask 077
src=$(cd "$(dirname "$0")/.." && pwd)
cd "${LR_STREET_DEMO_DIR:-/opt/lr-street-demo}"
[[ $(cat .lr-street-demo-release) == f216550 ]] || { echo "Проверьте версию магазина"; exit 1; }
base=(docker compose --project-name lr-street-demo -f compose.yaml -f compose.demo.yaml)
bot=("${base[@]}" -f "$src/compose.bot.yaml")
case ${1:-} in
  init)
    if [[ ! -e .env.bot ]]; then
      cat >.env.bot <<'ENV'
STOREFRONT_TOKEN=
STOREFRONT_ADMINS=
STOREFRONT_SUPPORT=
STOREFRONT_MAP=https://pickup.example.org/pickup/
STOREFRONT_POLICY=
STOREFRONT_YOOKASSA=
STOREFRONT_VAT=
STOREFRONT_LIVE=0
STOREFRONT_TERMS=
YOOKASSA_SHOP_ID=
YOOKASSA_SECRET_KEY=
ENV
    fi
    if [[ ! -e .env.map ]]; then
      cat >.env.map <<'ENV'
ALLOWED_HOSTS=pickup.example.org,localhost,127.0.0.1
TRUST_EDGE_CLIENT_IP=1
MAPS_BROWSER_KEY=
CDEK_CLIENT_ID=
CDEK_CLIENT_SECRET=
CDEK_TEST=1
ENV
    fi
    chmod 600 .env.bot .env.map
    echo "Заполните $PWD/.env.bot и $PWD/.env.map"
    ;;
  deploy)
    for var in STOREFRONT_TOKEN STOREFRONT_ADMINS STOREFRONT_SUPPORT STOREFRONT_POLICY STOREFRONT_YOOKASSA STOREFRONT_MAP; do
      grep -Eq "^${var}=.+" .env.bot || { echo "Не заполнено $var"; exit 1; }
    done
    for var in MAPS_BROWSER_KEY CDEK_CLIENT_ID CDEK_CLIENT_SECRET; do
      grep -Eq "^${var}=.+" .env.map || { echo "Не заполнено $var"; exit 1; }
    done
    if grep -q 'pickup.example.org' .env.bot .env.map; then echo "Замените домен карты"; exit 1; fi
    "${bot[@]}" config -q
    backup=$(mktemp /root/lr-before-bot-XXXXXXXX.dump)
    "${base[@]}" exec -T db pg_dump -U silver -Fc silver > "$backup"
    test -s "$backup"
    echo "Резервная копия базы $backup"
    docker build -t lr-street:telegram "$src"
    "${bot[@]}" run --rm --no-deps storefront_bot python manage.py check
    "${bot[@]}" run --rm --no-deps storefront_bot python manage.py migrate --noinput
    "${bot[@]}" up -d --no-deps --force-recreate pickup_map storefront_bot
    "${bot[@]}" ps pickup_map storefront_bot
    ;;
  logs) "${bot[@]}" logs --tail 60 pickup_map storefront_bot ;;
  stop) "${bot[@]}" stop pickup_map storefront_bot ;;
  *) echo "bash ops/telegram.sh init|deploy|logs|stop"; exit 2 ;;
esac
