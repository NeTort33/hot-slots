import hashlib
import hmac
import json
from time import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlsplit
from urllib.request import Request, urlopen

from django.conf import settings


def validate_init_data(raw_data, bot_token):
    if not bot_token or not isinstance(raw_data, str) or not raw_data or len(raw_data) > 8192:
        raise ValueError("Invalid init data.")
    pairs = parse_qsl(raw_data, strict_parsing=True, keep_blank_values=True, max_num_fields=20)
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate init data.")
    received_hash = values.pop("hash", "")
    if len(received_hash) != 64 or not received_hash.isascii():
        raise ValueError("Invalid init data hash.")
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected_hash = hmac.new(key, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(received_hash, expected_hash):
        raise ValueError("Invalid init data signature.")
    try:
        age = time() - int(values["auth_date"])
        user = json.loads(values["user"])
        user_id = user["id"]
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Invalid Telegram account.") from error
    if not -30 <= age <= 300 or type(user_id) is not int or not 0 < user_id < 2**52:
        raise ValueError("Expired or invalid init data.")
    return user


def mini_app_link(start=None):
    if not settings.TELEGRAM_BOT_USERNAME:
        return ""
    bot_link = f"https://t.me/{settings.TELEGRAM_BOT_USERNAME}"
    if not settings.TELEGRAM_MAIN_APP_ENABLED:
        return "" if start else bot_link
    link = f"{bot_link}?startapp"
    return f"{link}={start}" if start else link



def notification_link(path, start):
    if settings.TELEGRAM_MINI_APP_URL:
        return settings.TELEGRAM_MINI_APP_URL + path
    return mini_app_link(start)


class DeliveryError(Exception):
    def __init__(self, message, *, retry_after=None, permanent=False):
        super().__init__(message)
        self.retry_after = retry_after
        self.permanent = permanent


def send_message(chat_id, text, label, link):
    payload = {"chat_id": chat_id, "text": text}
    if link:
        button = {"text": label}
        if urlsplit(link).hostname == "t.me":
            button["url"] = link
        else:
            button["web_app"] = {"url": link}
        payload["reply_markup"] = {"inline_keyboard": [[button]]}
    telegram_request("sendMessage", payload)


def telegram_request(method, payload, *, timeout=8):
    request = Request(
        f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/{method}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except HTTPError as error:
        if error.code == 429:
            try:
                retry_after = int(json.load(error).get("parameters", {}).get("retry_after", 30))
            except (TypeError, ValueError, OSError):
                retry_after = 30
            raise DeliveryError("Telegram API 429", retry_after=max(1, retry_after)) from None
        raise DeliveryError(f"Telegram API {error.code}", permanent=400 <= error.code < 500) from None
    except (URLError, OSError, ValueError):
        raise DeliveryError("Ответ Telegram недоступен") from None
    if not result.get("ok"):
        raise DeliveryError("Telegram не принял сообщение")
    return result.get("result")
