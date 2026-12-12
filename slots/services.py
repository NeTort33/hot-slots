from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Booking, Business, Notification, Service, Slot, TelegramProfile

FEE_PERCENT = 4
BOOKINGS_PER_DAY = 2


class SlotError(ValueError):
    pass


def booking_price(rubles, discount):
    price = rubles * (100 - discount)
    fee = (price * FEE_PERCENT + 50) // 100
    return price, fee


def can_book_at(now):
    return Slot.objects.filter(
        status=Slot.Status.OPEN,
        starts_at__gt=now,
        service__business__status=Business.Status.APPROVED,
    )


@transaction.atomic
def publish_slot(owner, service_id, starts_at, discount, *, browser_demo=False):
    service = Service.objects.select_related("business", "category").filter(
        pk=service_id, business__owner=owner, active=True
    ).first()
    if service is None:
        raise SlotError("Выберите доступную услугу из своего каталога.")
    business = service.business
    if business.status != Business.Status.APPROVED:
        raise SlotError("Публикация откроется после одобрения бизнеса.")
    if not 0 <= discount <= business.max_discount:
        raise SlotError(f"Укажите скидку от 0 до {business.max_discount}%.")
    now = timezone.now()
    if not now < starts_at <= now + timedelta(hours=24):
        raise SlotError("Выберите время в ближайшие 24 часа.")
    ends_at = starts_at + timedelta(minutes=service.duration)
    overlap = Slot.objects.filter(
        service__business=business, starts_at__lt=ends_at, ends_at__gt=starts_at
    ).exists()
    if overlap:
        raise SlotError("На это время уже опубликовано окно. Выберите другое время.")
    price, fee = booking_price(service.price, discount)
    slot = Slot.objects.create(
        service=service, category=service.category, title=service.title,
        browser_owner=owner if browser_demo else None,
        business_name=business.name, address=business.address, duration=service.duration,
        starts_at=starts_at, ends_at=ends_at, discount=discount,
        original_price=service.price * 100, price=price, fee=fee,
    )
    if not browser_demo and starts_at <= now + timedelta(hours=settings.URGENT_WINDOW_HOURS):
        subscribers = TelegramProfile.objects.filter(
            categories=slot.category, notifications_enabled=True
        ).exclude(user=owner)
        Notification.objects.bulk_create([
            Notification(slot=slot, recipient_id=recipient_id, kind=Notification.Kind.URGENT_SLOT)
            for recipient_id in subscribers.values_list("pk", flat=True).iterator()
        ], batch_size=100)
    return slot


@transaction.atomic
def book_slot(customer, slot_id):
    existing = Booking.objects.filter(slot_id=slot_id, customer=customer, cancelled_at__isnull=True).first()
    if existing:
        return existing
    now = timezone.now()
    updated = can_book_at(now).filter(pk=slot_id).exclude(
        service__business__owner=customer
    ).update(status=Slot.Status.BOOKED)
    if not updated:
        slot = Slot.objects.select_related("service__business").filter(pk=slot_id).first()
        if slot and slot.service.business.owner_id == customer.pk:
            raise SlotError("Своё окно можно посмотреть в кабинете бизнеса.")
        if slot and slot.status == Slot.Status.BOOKED:
            raise SlotError("Это окно уже забронировали.")
        if slot and slot.starts_at <= now:
            raise SlotError("Время этой записи уже прошло.")
        raise SlotError("Это окно сейчас недоступно.")
    slot = Slot.objects.select_related("service__business").get(pk=slot_id)
    customer_bookings = Booking.objects.filter(
        customer=customer, slot__service__business__is_demo=slot.service.business.is_demo,
    )
    if customer_bookings.filter(cancelled_at__isnull=True, slot__ends_at__gt=now).exists():
        raise SlotError("У вас уже есть активная запись. Новое окно можно забронировать после её окончания.")
    if customer_bookings.filter(created_at__gt=now - timedelta(hours=24)).count() >= BOOKINGS_PER_DAY:
        raise SlotError(f"Доступно не больше {BOOKINGS_PER_DAY} записей за 24 часа. Попробуйте позже.")
    booking = Booking.objects.create(slot=slot, customer=customer)
    if slot.browser_owner_id:
        return booking
    owner_id = slot.service.business.owner_id
    profiles = TelegramProfile.objects.filter(
        user_id__in=[owner_id, customer.pk], notifications_enabled=True
    )
    Notification.objects.bulk_create([
        Notification(
            slot_id=slot_id, booking=booking, recipient=profile,
            kind=(Notification.Kind.MASTER_BOOKING if profile.user_id == owner_id
                  else Notification.Kind.CLIENT_BOOKING),
        )
        for profile in profiles
    ])
    return booking


@transaction.atomic
def cancel_booking(customer, booking_id):
    booking = Booking.objects.select_related("slot__service__business").filter(
        pk=booking_id, customer=customer,
    ).first()
    if booking is None:
        raise Booking.DoesNotExist
    if booking.cancelled_at:
        return
    now = timezone.now()
    slot = booking.slot
    if slot.starts_at <= now:
        raise SlotError("Запись можно отменить только до её начала.")
    booking.cancelled_at = now
    booking.save(update_fields=["cancelled_at"])
    slot.status = Slot.Status.OPEN
    slot.save(update_fields=["status"])
    if slot.browser_owner_id is None:
        master = TelegramProfile.objects.filter(
            user_id=slot.service.business.owner_id, notifications_enabled=True,
        ).first()
        if master:
            Notification.objects.create(
                booking=booking, slot=slot, recipient=master, kind=Notification.Kind.MASTER_CANCELLATION,
            )


@transaction.atomic
def book_browser_sample(customer, source):
    copy = Slot.objects.filter(browser_owner=customer, browser_source=source).first()
    if copy is None:
        if not can_book_at(timezone.now()).filter(pk=source.pk).exists():
            raise SlotError("Это окно сейчас недоступно.")
        copy = Slot.objects.create(
            browser_owner=customer, browser_source=source, service=source.service, category=source.category,
            title=source.title, business_name=source.business_name, address=source.address,
            duration=source.duration, starts_at=source.starts_at, ends_at=source.ends_at,
            discount=source.discount, original_price=source.original_price, price=source.price, fee=source.fee,
        )
    return book_slot(customer, copy.pk)
