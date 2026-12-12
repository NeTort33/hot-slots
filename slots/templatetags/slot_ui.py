from datetime import timedelta

from django import template
from django.utils import timezone

from slots.notifications import format_price

register = template.Library()


@register.filter
def money(kopecks):
    return format_price(kopecks)


@register.filter
def day_label(value):
    day = timezone.localdate(value)
    today = timezone.localdate()
    if day == today:
        return "Сегодня"
    if day == today + timedelta(days=1):
        return "Завтра"
    return day.strftime("%d.%m")


@register.filter
def soon_label(value):
    minutes = max(1, int((value - timezone.now()).total_seconds() // 60))
    if minutes > 120:
        return ""
    hours, minutes = divmod(minutes, 60)
    if not hours:
        return f"Через {minutes} мин"
    return f"Через {hours} ч {minutes} мин" if minutes else f"Через {hours} ч"


@register.filter
def service_photo(slug):
    if slug not in {"barbers", "hair", "nails", "brows", "massage"}:
        slug = "beauty"
    return f"slots/services/{slug}.webp"
