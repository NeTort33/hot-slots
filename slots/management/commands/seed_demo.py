from datetime import time, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from slots.models import Business, Category, Service, Slot
from slots.services import booking_price

OPENING_TIME = time(10)
CLOSING_TIME = time(18)
SLOT_GAP = timedelta(minutes=15)


def within_business_hours(start, end):
    return start.date() == end.date() and OPENING_TIME <= start.time() and end.time() <= CLOSING_TIME


def next_demo_start(business, start, duration, existing):
    while True:
        opening = start.replace(hour=10, minute=0, second=0, microsecond=0)
        start = max(start, opening)
        end = start + duration
        if not within_business_hours(start, end):
            start = opening + timedelta(days=1)
            continue
        overlap = Slot.objects.filter(
            service__business=business, browser_owner__isnull=True, ends_at__gt=start, starts_at__lt=end,
        ).exclude(pk=existing.pk if existing else None).order_by("-ends_at").first()
        if overlap is None:
            return start
        start = timezone.localtime(overlap.ends_at) + SLOT_GAP


# Venue scores are snapshots of the linked Yandex listings. Times and prices are sample data.
CATALOG = [
    ("topgun", "TOPGUN", "Ново-Садовая ул., 138", "topgun/83457376395", "5.0", 425, [
        ("barbers", "Мужская стрижка", 45, 2000, 20),
        ("barbers", "Оформление бороды", 30, 1200, 10),
        ("barbers", "Стрижка и укладка", 50, 2300, 15),
        ("barbers", "Стрижка машинкой", 30, 1200, 15),
    ]),
    ("ogsen", "Ogsen Studio", "Демократическая ул., 7", "ogsen_studio/225547118625", None, None, [
        ("barbers", "Стрижка и борода", 75, 3200, 20),
        ("hair", "Укладка на брашинг", 45, 1900, 15),
        ("brows", "Коррекция бровей", 30, 1200, 10),
        ("nails", "Маникюр с покрытием", 90, 2400, 15),
    ]),
    ("prestige", "Престиж", "Садовая ул., 200", "prestige/1023668333", "4.7", 47, [
        ("nails", "Классический маникюр", 45, 1400, 15),
        ("hair", "Женская стрижка", 60, 2600, 10),
        ("nails", "Педикюр с покрытием", 90, 2900, 20),
        ("hair", "Укладка и уход", 60, 2800, 15),
    ]),
    ("leana", "Leana", "5-я просека, 111", "leana/6884072220", "4.8", 79, [
        ("hair", "Уход для волос", 45, 2100, 15),
        ("nails", "Экспресс-маникюр", 40, 1300, 10),
        ("brows", "Оформление и окрашивание бровей", 45, 1650, 15),
        ("brows", "Ламинирование ресниц", 60, 2600, 20),
    ]),
    ("bali", "Массаж на Бали", "Ново-Садовая ул., 162В", "massazh_na_bali/181361290720", "5.0", 51, [
        ("massage", "Расслабляющий массаж", 60, 3600, 20),
        ("massage", "Массаж спины", 45, 2700, 15),
        ("massage", "Массаж головы", 30, 2000, 10),
        ("massage", "Массаж шеи и плеч", 40, 2400, 15),
    ]),
]


class Command(BaseCommand):
    help = "Create twenty bookable sample slots with venue map links."

    def add_arguments(self, parser):
        parser.add_argument("--catalog-only", action="store_true", help="Allow seeding the catalog outside local demo mode.")

    @transaction.atomic
    def handle(self, *args, **options):
        if not options["catalog_only"] and not settings.DEMO_MODE:
            raise CommandError("Set DJANGO_DEBUG=1 DEMO_MODE=1 locally or use --catalog-only on staging.")

        # Hide superseded demo fixtures while keeping their existing bookings and links.
        Business.objects.filter(owner__username__in=[
            f"{prefix}{slug}" for prefix in ("demo_shop_", "stage_catalog_")
            for slug in ("barbers", "nails", "brows", "massage", "hair")
        ]).update(status=Business.Status.REJECTED, is_demo=True)

        users = get_user_model()
        categories = {category.slug: category for category in Category.objects.all()}
        now = timezone.localtime()
        refreshed = 0
        for index, (key, name, address, maps_path, rating, review_count, services) in enumerate(CATALOG):
            owner, _ = users.objects.get_or_create(username=f"sample_venue_{key}")
            business, _ = Business.objects.update_or_create(owner=owner, defaults={
                "name": name, "address": address, "status": Business.Status.APPROVED,
                "map_url": f"https://yandex.ru/maps/org/{maps_path}/", "is_demo": True,
                "maps_rating": rating, "maps_review_count": review_count,
            })
            earliest = now + timedelta(minutes=25 + index * 12)
            starts_at = (
                earliest + timedelta(minutes=(-earliest.minute) % 5)
            ).replace(second=0, microsecond=0)
            for slug, title, duration, rubles, discount in services:
                service, _ = Service.objects.get_or_create(business=business, title=title, defaults={
                    "category": categories[slug], "duration": duration, "price": rubles,
                })
                existing = Slot.objects.filter(
                    service=service, browser_owner__isnull=True, starts_at__gt=now, status=Slot.Status.OPEN,
                ).order_by("starts_at").first()
                if existing:
                    existing_start = timezone.localtime(existing.starts_at)
                    existing_end = timezone.localtime(existing.ends_at)
                    if within_business_hours(existing_start, existing_end):
                        starts_at = max(starts_at, existing_end + SLOT_GAP)
                        continue

                duration_delta = timedelta(minutes=service.duration)
                starts_at = next_demo_start(business, starts_at, duration_delta, existing)
                ends_at = starts_at + duration_delta
                if existing:
                    existing.starts_at = starts_at
                    existing.ends_at = ends_at
                    existing.save(update_fields=["starts_at", "ends_at"])
                else:
                    price, fee = booking_price(service.price, discount)
                    Slot.objects.create(
                        service=service, category=service.category, title=service.title,
                        business_name=business.name, address=business.address, duration=service.duration,
                        starts_at=starts_at, ends_at=ends_at, discount=discount,
                        original_price=service.price * 100, price=price, fee=fee,
                    )
                refreshed += 1
                starts_at = ends_at + SLOT_GAP
        if refreshed or options["verbosity"]:
            self.stdout.write(self.style.SUCCESS(f"Обновлено тестовых окон: {refreshed}."))
