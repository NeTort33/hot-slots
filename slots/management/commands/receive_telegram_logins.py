from random import uniform
from time import sleep

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError, close_old_connections

from slots.browser_login import START_PREFIX, confirm_from_telegram
from slots.telegram import DeliveryError, notification_link, send_message, telegram_request

WELCOME = (
    "Горящие окна — свободные записи на услуги в Самаре.\n\n"
    "1. Откройте ленту и выберите услугу и время.\n"
    "2. Подтвердите бронь. Она появится в «Моих записях».\n"
    "3. Если это настоящая запись, оплатите услугу на месте. Тестовые окна отмечены в ленте.\n\n"
    "В «Уведомлениях» можно включить сообщения о срочных окнах. "
    "Мастера публикуют свои окна в разделе «Бизнес» после одобрения."
)


class Command(BaseCommand):
    help = "Handle Telegram bot commands and browser sign-ins."

    def handle(self, *args, **options):
        if settings.DEMO_MODE or not (settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_BOT_USERNAME):
            raise CommandError("Telegram browser login requires a configured bot outside DEMO_MODE.")

        offset = 0
        delay = 1
        self.stdout.write("Команды бота и вход через Telegram запущены.")
        while True:
            close_old_connections()
            try:
                updates = telegram_request("getUpdates", {
                    "offset": offset, "timeout": 20, "limit": 20, "allowed_updates": ["message"],
                }, timeout=25)
                for update in updates:
                    self.handle_message(update.get("message", {}))
                    offset = update["update_id"] + 1
                delay = 1
            except DeliveryError as error:
                if error.permanent:
                    raise CommandError(str(error)) from None
                self.stderr.write(str(error))
                sleep((error.retry_after or 0) + uniform(0, delay))
                delay = min(delay * 2, 30)
            except OperationalError:
                self.stderr.write("База временно недоступна при подтверждении входа.")
                sleep(uniform(0, delay))
                delay = min(delay * 2, 30)

    def handle_message(self, message):
        chat = message.get("chat", {})
        sender = message.get("from", {})
        chat_id = chat.get("id")
        if chat.get("type") != "private" or type(chat_id) is not int or sender.get("is_bot") or sender.get("id") != chat_id:
            return
        parts = message.get("text", "").split()
        if not parts or parts[0] not in {"/start", "/help", "/app"}:
            return

        text, label, link = WELCOME, "Открыть окна", notification_link("/", "")
        if parts[0] == "/start" and len(parts) == 2 and parts[1].startswith(START_PREFIX):
            confirmation = confirm_from_telegram(message)
            if confirmation:
                _, code = confirmation
                text = f"Код входа в «Горящие окна»: {code}\nВведите его на сайте. Код действует 5 минут."
                label, link = "", ""
            else:
                text = "Ссылка для входа больше не действует. Запросите новый код на сайте."
        elif parts[0] == "/app":
            text = "Откройте ленту свободных окон в Самаре."
        try:
            send_message(chat_id, text, label, link)
        except DeliveryError as error:
            self.stderr.write(str(error))
