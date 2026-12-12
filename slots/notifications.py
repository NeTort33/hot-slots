from datetime import timedelta

from django.db import transaction
from django.db.models import Case, Value, When
from django.urls import reverse
from django.utils import timezone

from .models import Notification, Slot
from .telegram import DeliveryError, notification_link, send_message

MAX_ATTEMPTS = 4
LEASE = timedelta(minutes=2)


@transaction.atomic
def claim_notification():
    now = timezone.now()
    due = Notification.objects.filter(
        status__in=[Notification.Status.QUEUED, Notification.Status.SENDING],
        next_attempt_at__lte=now,
    )
    due.filter(attempts__gte=MAX_ATTEMPTS).update(
        status=Notification.Status.FAILED, error="Исчерпаны попытки доставки"
    )
    job = due.annotate(priority=Case(
        When(kind__in=[Notification.Kind.MASTER_BOOKING, Notification.Kind.MASTER_CANCELLATION], then=Value(0)),
        When(kind=Notification.Kind.CLIENT_BOOKING, then=Value(1)),
        default=Value(2),
    )).order_by("priority", "next_attempt_at", "pk").first()
    if job is not None:
        job.attempts += 1
        job.status = Notification.Status.SENDING
        job.next_attempt_at = now + LEASE
        job.save(update_fields=["attempts", "status", "next_attempt_at"])
    return job


def format_price(kopecks):
    rubles, cents = divmod(kopecks, 100)
    rubles = f"{rubles:,}".replace(",", "\u202f")
    return f"{rubles},{cents:02d}\u00a0₽" if cents else f"{rubles}\u00a0₽"


def message_for(job):
    slot = job.slot
    date = timezone.localtime(slot.starts_at).strftime("%d.%m в %H:%M")
    details = f"{slot.title}\n{date} · {slot.duration} мин\n{slot.business_name}, {slot.address}"
    link = notification_link(reverse("slot", args=[slot.pk]), f"slot_{slot.pk.hex}")
    if job.kind in (Notification.Kind.MASTER_BOOKING, Notification.Kind.MASTER_CANCELLATION):
        customer = job.booking.customer
        name = customer.get_full_name() or "Клиент"
        if job.kind == Notification.Kind.MASTER_CANCELLATION:
            message = f"Бронь отменена\n\n{details}\nКлиент: {name}"
        else:
            message = f"Новая бронь\n\n{details}\nКлиент: {name}\nОплата на месте: {format_price(slot.price)}"
        return message, "Открыть кабинет", notification_link(reverse("business"), "business")
    if job.kind == Notification.Kind.CLIENT_BOOKING:
        return f"Вы записаны\n\n{details}\nК оплате на месте: {format_price(slot.price)}", "Моя запись", link
    return f"Освободилось окно\n\n{details}\n{format_price(slot.price)}", "Посмотреть окно", link


def deliver(job, sender=send_message):
    job = (Notification.objects.select_related(
        "recipient", "slot__service__business", "booking__customer"
    ).get(pk=job.pk))
    status = Notification.Status.SKIPPED
    error = ""
    if job.kind == Notification.Kind.URGENT_SLOT:
        is_current = job.slot.availability == Slot.Status.OPEN and job.recipient.categories.filter(pk=job.slot.category_id).exists()
    else:
        is_current = job.booking_id is not None and (
            job.kind == Notification.Kind.MASTER_CANCELLATION or job.booking.cancelled_at is None
        )
    if job.recipient.notifications_enabled and is_current:
        try:
            sender(job.recipient.telegram_id, *message_for(job))
            status = Notification.Status.SENT
        except DeliveryError as failure:
            error = str(failure)
            status = Notification.Status.FAILED
            if not failure.permanent and job.attempts < MAX_ATTEMPTS:
                delay = failure.retry_after or 5 * 2**(job.attempts - 1)
                job.next_attempt_at = timezone.now() + timedelta(seconds=delay)
                status = Notification.Status.QUEUED
    Notification.objects.filter(pk=job.pk, attempts=job.attempts).update(
        status=status, error=error, next_attempt_at=job.next_attempt_at,
    )
    return status
