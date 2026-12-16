#!/usr/bin/env bash
# Подключает Resend для писем сайта (коды входа, приглашения специалистам, подписка). Запуск на mimi:
#
#   bash /home/deploy/florida/deploy/set-mail-key.sh
#
# 1) спрашивает ключ Resend (ввод скрыт, нигде не печатается) и адрес для пробных писем;
# 2) шлёт пробное письмо прямо через Resend, ещё ничего не меняя на сайте;
# 3) вписывает ключ в deploy/.env.prod, перезапускает web и шлёт второе письмо уже с сайта.
# Не получилось на шаге 3 — возвращает прежние настройки. Почта в админке и приглашения бизнесам
# остаются на ящике Zoho.
set -euo pipefail

APP_DIR="${APP_DIR:-/home/deploy/florida}"
MAIL_HOST="${MAIL_HOST:-smtp.resend.com}"
MAIL_PORT="${MAIL_PORT:-587}"
MAIL_USER="${MAIL_USER:-resend}"
MAIL_FROM="${MAIL_FROM:-info@tutflorida.com}"
ENV_FILE=deploy/.env.prod
cd "$APP_DIR"
[ -f "$ENV_FILE" ] || { echo "Нет файла $APP_DIR/$ENV_FILE. Ничего не изменено."; exit 1; }

read -rsp "Ключ Resend (начинается с re_, ввод не виден): " KEY; echo
case "$KEY" in
  *[!A-Za-z0-9_-]*) echo "В ключе лишние символы. Скопируйте его целиком, без пробелов. Ничего не изменено."; exit 1;;
  re_?*) ;;
  *) echo "Это не похоже на ключ Resend. Ничего не изменено."; exit 1;;
esac
read -rp "Куда прислать пробные письма: " TO
case "$TO" in ?*@?*.?*) ;; *) echo "Это не похоже на e-mail. Ничего не изменено."; exit 1;; esac

echo "Отправляю пробное письмо прямо через Resend…"
MAIL_KEY="$KEY" python3 - "$MAIL_HOST" "$MAIL_PORT" "$MAIL_USER" "$MAIL_FROM" "$TO" <<'PY' || {
import os, smtplib, ssl, sys
from email.message import EmailMessage

host, port, user, sender, to = sys.argv[1:]
msg = EmailMessage()
msg["Subject"], msg["From"], msg["To"] = "Проверка Resend для TutFlorida (1 из 2)", f"TutFlorida <{sender}>", to
msg.set_content("Ключ и домен работают. Следом придёт второе письмо, уже с сайта.")
try:
    with smtplib.SMTP(host, int(port), timeout=30) as s:
        s.starttls(context=ssl.create_default_context())
        s.login(user, os.environ["MAIL_KEY"])
        s.send_message(msg)
except Exception as exc:
    print(f"  {type(exc).__name__}: {exc}")
    sys.exit(1)
PY
  echo "Не ушло, настройки сайта не тронуты. Проверьте в Resend:"
  echo "  • домен tutflorida.com в разделе Domains отмечен как Verified;"
  echo "  • ключ не удалён, и ему разрешён домен tutflorida.com."
  exit 1
}

# Автообновление сайта не должно пересобирать web одновременно с нами.
exec 9>"$HOME/.florida-deploy.lock"
flock -w 900 9 || { echo "Сайт сейчас обновляется слишком долго. Повторите позже, ничего не изменено."; exit 1; }

BAK="$ENV_FILE.bak-before-mail-key-$(date +%Y%m%d-%H%M%S)"
cp -p "$ENV_FILE" "$BAK"
chmod 600 "$BAK"

restart_web() {
  docker compose up -d --no-deps web 9>&-
  for _ in $(seq 1 60); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q web)" 2>/dev/null)" = healthy ] && return 0
    sleep 3
  done
  return 1
}

umask 077
{
  grep -vE '^(EMAIL_HOST|EMAIL_PORT|EMAIL_HOST_USER|EMAIL_HOST_PASSWORD|EMAIL_USE_TLS|EMAIL_USE_SSL)=' "$BAK"
  printf 'EMAIL_HOST=%s\nEMAIL_PORT=%s\nEMAIL_HOST_USER=%s\nEMAIL_HOST_PASSWORD=%s\nEMAIL_USE_TLS=1\n' \
    "$MAIL_HOST" "$MAIL_PORT" "$MAIL_USER" "$KEY"
} > "$ENV_FILE.tmp"
mv "$ENV_FILE.tmp" "$ENV_FILE"
unset KEY

echo "Перезапускаю сайт (до минуты, база не трогается)…"
if restart_web && docker compose exec -T web python manage.py sendtestemail "$TO" < /dev/null; then
  echo "Готово: письма сайта идут через Resend. На $TO должны прийти два письма, проверьте и папку «Спам»."
else
  echo "С сайта письмо не ушло. Возвращаю прежние настройки…"
  cp -p "$BAK" "$ENV_FILE"
  restart_web || echo "Сайт не отвечает: посмотрите docker compose logs web"
  exit 1
fi
