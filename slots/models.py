from urllib.parse import urlencode
from uuid import uuid4

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class Category(models.Model):
    slug = models.SlugField(unique=True, max_length=40)
    name = models.CharField(max_length=60, unique=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class TelegramProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="telegram")
    telegram_id = models.PositiveBigIntegerField(unique=True)
    notifications_enabled = models.BooleanField(default=False)
    categories = models.ManyToManyField(Category, blank=True, related_name="subscribers")

    def __str__(self):
        return str(self.telegram_id)


class TelegramBrowserLogin(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    expires_at = models.DateTimeField(db_index=True)
    profile = models.ForeignKey(TelegramProfile, on_delete=models.CASCADE, null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    verification_digest = models.CharField(max_length=64, blank=True)
    failed_checks = models.PositiveSmallIntegerField(default=0)


class Business(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "На рассмотрении"
        APPROVED = "approved", "Одобрен"
        REJECTED = "rejected", "Отклонён"

    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="business")
    name = models.CharField("Название", max_length=100)
    address = models.CharField("Адрес", max_length=160)
    map_url = models.URLField("Ссылка на Яндекс Карты", max_length=500, blank=True)
    maps_rating = models.DecimalField(
        "Рейтинг на Яндекс Картах", max_digits=2, decimal_places=1, null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )
    maps_review_count = models.PositiveIntegerField("Отзывы на Яндекс Картах", null=True, blank=True)
    is_demo = models.BooleanField("Тестовое заведение", default=False)
    max_discount = models.PositiveSmallIntegerField(
        "Максимальная скидка, %", default=20, validators=[MaxValueValidator(99)]
    )
    status = models.CharField("Статус", max_length=12, choices=Status, default=Status.PENDING)

    def __str__(self):
        return self.name


class Service(models.Model):
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="services")
    category = models.ForeignKey(Category, verbose_name="Категория", on_delete=models.PROTECT)
    title = models.CharField("Название услуги", max_length=100)
    duration = models.PositiveSmallIntegerField(
        "Длительность, мин", validators=[MinValueValidator(5), MaxValueValidator(480)]
    )
    price = models.PositiveIntegerField(
        "Обычная цена, ₽", validators=[MinValueValidator(1), MaxValueValidator(1_000_000)]
    )
    active = models.BooleanField("Показывать при публикации", default=True)

    def __str__(self):
        return self.title


class Slot(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Свободно"
        BOOKED = "booked", "Забронировано"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    browser_owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    browser_source = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    service = models.ForeignKey(Service, on_delete=models.PROTECT, related_name="slots")
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    title = models.CharField(max_length=100)
    business_name = models.CharField(max_length=100)
    address = models.CharField(max_length=160)
    duration = models.PositiveSmallIntegerField()
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    discount = models.PositiveSmallIntegerField()
    original_price = models.PositiveIntegerField(help_text="Копейки")
    price = models.PositiveIntegerField(help_text="Копейки")
    fee = models.PositiveIntegerField(help_text="Копейки")
    status = models.CharField(max_length=8, choices=Status, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["status", "starts_at"])]
        constraints = [
            models.UniqueConstraint(fields=["browser_owner", "browser_source"], name="one_browser_copy_per_slot"),
        ]

    @property
    def availability(self):
        if self.status == self.Status.BOOKED:
            return self.Status.BOOKED
        if self.service.business.status != Business.Status.APPROVED:
            return "unavailable"
        if self.starts_at <= timezone.now():
            return "expired"
        return self.Status.OPEN

    @property
    def map_link(self):
        return self.service.business.map_url or (
            "https://yandex.ru/maps/?" + urlencode({"text": f"{settings.CITY_NAME}, {self.address}"})
        )

    def __str__(self):
        return self.title


class Booking(models.Model):
    slot = models.ForeignKey(Slot, on_delete=models.PROTECT, related_name="bookings")
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bookings")
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["slot"], condition=models.Q(cancelled_at__isnull=True),
                                    name="one_active_booking_per_slot"),
        ]

    def __str__(self):
        return str(self.slot)


class Notification(models.Model):
    class Kind(models.TextChoices):
        MASTER_BOOKING = "master_booking", "Новая бронь для бизнеса"
        MASTER_CANCELLATION = "master_cancel", "Отмена брони для бизнеса"
        CLIENT_BOOKING = "client_booking", "Подтверждение клиенту"
        URGENT_SLOT = "urgent_slot", "Срочное окно"

    class Status(models.TextChoices):
        QUEUED = "queued", "В очереди"
        SENDING = "sending", "Отправляется"
        SENT = "sent", "Отправлено"
        SKIPPED = "skipped", "Пропущено"
        FAILED = "failed", "Не доставлено"

    slot = models.ForeignKey(Slot, on_delete=models.CASCADE)
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, null=True, blank=True)
    recipient = models.ForeignKey(TelegramProfile, on_delete=models.CASCADE)
    kind = models.CharField(max_length=16, choices=Kind)
    status = models.CharField(max_length=8, choices=Status, default=Status.QUEUED)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    attempts = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=120, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["slot", "recipient", "kind"], condition=models.Q(booking__isnull=True),
                                    name="unique_slot_notification"),
            models.UniqueConstraint(fields=["booking", "recipient", "kind"], name="unique_booking_notification"),
        ]
        indexes = [models.Index(fields=["status", "next_attempt_at"])]
