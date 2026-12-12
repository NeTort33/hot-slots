from datetime import timedelta
from secrets import token_hex
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import TelegramBrowserLogin, TelegramProfile

LOGIN_LIFETIME = timedelta(minutes=5)
SESSION_KEY = "telegram_browser_login"
START_PREFIX = "login_"
MAX_CODE_ATTEMPTS = 5


@transaction.atomic
def telegram_profile(user_id, first_name="", last_name=""):
    profile = TelegramProfile.objects.select_related("user").filter(telegram_id=user_id).first()
    names = {
        "first_name": str(first_name or "")[:150],
        "last_name": str(last_name or "")[:150],
    }
    users = get_user_model()
    if profile is None:
        user = users.objects.create_user(username=f"telegram_{user_id}", **names)
        return TelegramProfile.objects.create(user=user, telegram_id=user_id)
    if any(getattr(profile.user, key) != value for key, value in names.items()):
        users.objects.filter(pk=profile.user_id).update(**names)
    return profile


def pending_login(session):
    key = session.get(SESSION_KEY)
    if key:
        return TelegramBrowserLogin.objects.select_related("profile__user").filter(
            pk=key, expires_at__gt=timezone.now(), consumed_at__isnull=True, failed_checks__lt=MAX_CODE_ATTEMPTS,
        ).first()
    return None


@transaction.atomic
def confirm_from_telegram(message):
    chat = message.get("chat", {})
    sender = message.get("from", {})
    user_id = sender.get("id")
    if (
        chat.get("type") != "private" or chat.get("id") != user_id
        or type(user_id) is not int or not 0 < user_id < 2**52
        or sender.get("is_bot")
    ):
        return None
    parts = message.get("text", "").split()
    if len(parts) != 2 or parts[0] != "/start" or not parts[1].startswith(START_PREFIX):
        return None
    code = parts[1].removeprefix(START_PREFIX)
    if len(code) != 32:
        return None
    try:
        key = UUID(hex=code)
    except ValueError:
        return None
    pending = TelegramBrowserLogin.objects.filter(
        pk=key, expires_at__gt=timezone.now(), consumed_at__isnull=True, profile__isnull=True,
    ).first()
    if pending is None:
        return None
    pending.profile = telegram_profile(user_id, sender.get("first_name"), sender.get("last_name"))
    code = token_hex(4).upper()
    pending.verification_digest = code_digest(pending.pk, code)
    pending.save(update_fields=["profile", "verification_digest"])
    return user_id, code


def code_digest(attempt_id, code):
    return salted_hmac("telegram-browser-login", f"{attempt_id.hex}:{code}", algorithm="sha256").hexdigest()


@transaction.atomic
def consume_browser_login(session, submitted_code):
    attempt = pending_login(session)
    if not attempt or not attempt.profile_id or not attempt.verification_digest:
        return None
    code = submitted_code.strip().upper()
    if len(code) != 8 or not constant_time_compare(attempt.verification_digest, code_digest(attempt.pk, code)):
        attempt.failed_checks += 1
        attempt.save(update_fields=["failed_checks"])
        return None
    attempt.consumed_at = timezone.now()
    attempt.verification_digest = ""
    attempt.save(update_fields=["consumed_at", "verification_digest"])
    return attempt.profile.user
