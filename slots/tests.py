import hashlib
import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier
from time import time
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .browser_login import SESSION_KEY, confirm_from_telegram
from .management.commands.receive_telegram_logins import Command as TelegramCommand
from .models import Booking, Business, Category, Notification, Service, Slot, TelegramBrowserLogin, TelegramProfile
from .notifications import claim_notification, deliver
from .services import SlotError, book_slot, publish_slot
from .telegram import DeliveryError

TOKEN = "123456:test-token"
User = get_user_model()


def fixtures(*, approved):
    master = User.objects.create_user("master", first_name="Денис")
    client = User.objects.create_user("customer", first_name="Лера")
    business = Business.objects.create(
        owner=master, name="Смена", address="Улица 12", max_discount=20,
        status=Business.Status.APPROVED if approved else Business.Status.PENDING,
    )
    category, _ = Category.objects.get_or_create(slug="barbers", defaults={"name": "Барберы"})
    service = Service.objects.create(
        business=business, category=category, title="Мужская стрижка", duration=45, price=2000,
    )
    owner_identity = TelegramProfile.objects.create(user=master, telegram_id=10001, notifications_enabled=True)
    identity = TelegramProfile.objects.create(user=client, telegram_id=10002, notifications_enabled=True)
    return business, service, owner_identity, identity


def signed_init_data(**overrides):
    values = {"auth_date": str(int(time())), "user": json.dumps({"id": 10003, "first_name": "Артём"}), **overrides}
    check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    values["hash"] = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(values)


@override_settings(DEBUG=True)
class BookingFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.business, cls.service, cls.owner, cls.customer = fixtures(approved=False)

    def test_approval_publish_booking_master_notice(self):
        master = Client()
        master.force_login(self.owner.user)
        client = Client()
        client.force_login(self.customer.user)
        start = (timezone.localtime() + timedelta(minutes=45)).strftime("%d.%m.%Y %H:%M")
        form = {"service": self.service.pk, "starts_at": start, "discount": 20}
        publish = reverse("publish")
        self.assertRedirects(master.post(publish, form), reverse("business"))
        self.assertEqual(Slot.objects.count(), 0)

        reviewer = User.objects.create_superuser("reviewer", password="test-pass")
        admin = Client()
        admin.force_login(reviewer)
        approval = admin.post(reverse("admin:slots_business_changelist"), {
            "action": "approve", "_selected_action": self.business.pk,
        })
        self.assertEqual(approval.status_code, 302)
        self.business.refresh_from_db()
        self.assertEqual(self.business.status, Business.Status.APPROVED)

        self.assertEqual(master.post(publish, form | {"discount": 21}).status_code, 200)
        self.assertEqual(Slot.objects.count(), 0)
        published = master.post(publish, form)
        slot = Slot.objects.get()
        self.assertRedirects(published, reverse("slot", args=[slot.pk]))
        self.assertEqual((slot.price, slot.fee), (160_000, 6_400))
        feed = client.get(reverse("feed"), {"category": "barbers"})
        self.assertContains(feed, "Мужская стрижка")
        self.assertContains(client.get(reverse("feed"), {"q": "мужская"}), "Мужская стрижка")
        self.assertNotContains(client.get(reverse("feed"), {"category": "nails"}), "Мужская стрижка")

        reserve = reverse("reserve", args=[slot.pk])
        self.assertEqual(master.post(reserve).status_code, 409)
        self.assertRedirects(client.post(reserve), reverse("slot", args=[slot.pk]))
        self.assertRedirects(client.post(reserve), reverse("slot", args=[slot.pk]))
        self.assertEqual(Booking.objects.count(), 1)
        self.assertContains(client.get(reverse("slot", args=[slot.pk])), "Вы записаны")
        self.assertContains(master.get(reverse("business")), "Лера")
        self.assertNotContains(client.get(reverse("feed")), "Мужская стрижка")
        messages = []
        while job := claim_notification():
            deliver(job, sender=lambda *args: messages.append(args))
        self.assertEqual([msg[0] for msg in messages], [10001, 10002])
        self.assertIn("Новая бронь", messages[0][1])
        self.assertIn("Клиент: Лера", messages[0][1])

    def test_sample_catalog_has_twenty_idempotent_slots_with_map_links(self):
        for _ in range(2):
            call_command("seed_demo", catalog_only=True, stdout=StringIO())
        self.assertEqual(Slot.objects.filter(service__business__is_demo=True).count(), 20)
        slot = Slot.objects.get(service__business__name="TOPGUN", title="Мужская стрижка")
        page = self.client.get(reverse("slot", args=[slot.pk]))
        self.assertContains(page, slot.starts_at.astimezone(timezone.get_current_timezone()).strftime("%H:%M"))
        self.assertContains(page, "https://yandex.ru/maps/org/topgun/83457376395/")
        self.assertContains(page, "slots/services/barbers.webp")
        self.assertContains(page, "Демо-окно.")

    def test_sample_catalog_replaces_closed_windows_and_preserves_bookings(self):
        call_command("seed_demo", catalog_only=True, stdout=StringIO())
        first, second, unaffected = list(Slot.objects.order_by("starts_at", "pk")[:3])
        booking = book_slot(self.customer.user, first.pk)
        now = timezone.now()
        Slot.objects.filter(pk=second.pk).update(
            starts_at=now - timedelta(hours=2), ends_at=now - timedelta(hours=1),
        )

        call_command("seed_demo", catalog_only=True, stdout=StringIO())

        self.assertTrue(Booking.objects.filter(pk=booking.pk, slot=first).exists())
        self.assertTrue(Slot.objects.filter(pk=unaffected.pk, starts_at=unaffected.starts_at).exists())
        for service_id in (first.service_id, second.service_id):
            replacement = Slot.objects.get(service_id=service_id, status=Slot.Status.OPEN, starts_at__gt=now)
            self.assertGreaterEqual(timezone.localtime(replacement.starts_at).hour, 10)
            self.assertLessEqual(timezone.localtime(replacement.ends_at).hour, 18)
        self.assertFalse(Notification.objects.filter(kind=Notification.Kind.URGENT_SLOT).exists())

    def test_expired_slot_cannot_be_reserved(self):
        self.business.status = Business.Status.APPROVED
        self.business.save()
        slot = publish_slot(self.owner.user, self.service.pk, timezone.now() + timedelta(minutes=1), 0)
        Slot.objects.filter(pk=slot.pk).update(starts_at=timezone.now() - timedelta(seconds=1))
        self.client.force_login(self.customer.user)
        self.assertNotContains(self.client.get(reverse("feed")), self.service.title)
        result = self.client.post(reverse("reserve", args=[slot.pk]))
        self.assertContains(result, "Время этой записи уже прошло.", status_code=409)
        self.assertFalse(Booking.objects.exists())

    def test_booking_limit_resets_after_visit_and_caps_rolling_day(self):
        self.business.status = Business.Status.APPROVED
        self.business.save()
        customer = self.customer.user
        now = timezone.now()
        first, second, third = [
            publish_slot(self.owner.user, self.service.pk, now + timedelta(hours=hour), 0)
            for hour in (1, 2, 3)
        ]
        booked = book_slot(customer, first.pk)
        self.assertEqual(book_slot(customer, first.pk), booked)
        with self.assertRaisesMessage(SlotError, "У вас уже есть активная запись"):
            book_slot(customer, second.pk)
        second.refresh_from_db()
        self.assertEqual(second.status, Slot.Status.OPEN)
        Slot.objects.filter(pk=first.pk).update(ends_at=now - timedelta(minutes=1))
        book_slot(customer, second.pk)
        Slot.objects.filter(pk=second.pk).update(ends_at=now - timedelta(minutes=1))
        with self.assertRaisesMessage(SlotError, "не больше 2 записей за 24 часа"):
            book_slot(customer, third.pk)
        Booking.objects.filter(pk=booked.pk).update(created_at=now - timedelta(hours=25))
        self.assertEqual(book_slot(customer, third.pk).slot_id, third.pk)

    def test_cancellation_reopens_slot_and_keeps_quota_and_notification_history(self):
        self.business.status = Business.Status.APPROVED
        self.business.save()
        customer = self.customer.user
        self.client.force_login(customer)
        now = timezone.now()
        slot = publish_slot(self.owner.user, self.service.pk, now + timedelta(hours=3), 0)
        original = book_slot(customer, slot.pk)
        url = reverse("cancel_reservation", args=[original.pk])
        other = Client()
        other.force_login(self.owner.user)
        self.assertEqual(other.post(url).status_code, 404)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertContains(self.client.get(reverse("my_bookings")), "Отменить запись")
        for _ in range(2):
            self.assertRedirects(self.client.post(url), reverse("my_bookings"))
        self.assertContains(self.client.get(reverse("my_bookings")), "Отменена")
        self.assertContains(other.get(reverse("business")), "Отменена")
        self.assertContains(self.client.get(reverse("feed")), slot.title)

        replacement = book_slot(customer, slot.pk)
        self.assertNotEqual(replacement.pk, original.pk)
        self.client.post(url)
        self.assertRedirects(self.client.post(reverse("cancel_reservation", args=[replacement.pk])), reverse("my_bookings"))
        with self.assertRaisesMessage(SlotError, "не больше 2 записей за 24 часа"):
            book_slot(customer, slot.pk)
        slot.refresh_from_db()
        self.assertEqual(slot.status, Slot.Status.OPEN)
        self.assertEqual(Notification.objects.filter(kind=Notification.Kind.MASTER_CANCELLATION).count(), 2)
        delivered = []
        while job := claim_notification():
            deliver(job, sender=lambda *args: delivered.append(args))
        self.assertEqual(len(delivered), 2)
        self.assertTrue(all(message[0] == self.owner.telegram_id and "Бронь отменена" in message[1] for message in delivered))

    def test_started_booking_cannot_be_cancelled(self):
        self.business.status = Business.Status.APPROVED
        self.business.save()
        slot = publish_slot(self.owner.user, self.service.pk, timezone.now() + timedelta(minutes=10), 0)
        booking = book_slot(self.customer.user, slot.pk)
        Slot.objects.filter(pk=slot.pk).update(starts_at=timezone.now() - timedelta(minutes=1))
        self.client.force_login(self.customer.user)
        response = self.client.post(reverse("cancel_reservation", args=[booking.pk]), follow=True)
        self.assertContains(response, "Запись можно отменить только до её начала")
        booking.refresh_from_db()
        self.assertIsNone(booking.cancelled_at)

    def test_category_preferences_scope_urgency_and_allow_unsubscribing(self):
        self.business.status = Business.Status.APPROVED
        self.business.save()
        self.client.force_login(self.customer.user)
        preferences = reverse("preferences")
        self.assertRedirects(self.client.post(preferences, {
            "enable": "on", "categories": [self.service.category_id],
        }), preferences)
        self.assertContains(self.client.get(preferences), "checked")
        now = timezone.now()
        urgent = publish_slot(self.owner.user, self.service.pk, now + timedelta(minutes=20), 0)
        publish_slot(self.owner.user, self.service.pk, now + timedelta(hours=4), 0)
        notification = Notification.objects.get(kind=Notification.Kind.URGENT_SLOT)
        self.assertEqual(notification.slot_id, urgent.pk)
        self.assertEqual(notification.recipient_id, self.customer.pk)

        self.client.post(preferences, {"enable": "on"})

        def unexpected(*args):
            self.fail("An unsubscribed recipient was messaged.")

        self.assertEqual(deliver(claim_notification(), sender=unexpected), Notification.Status.SKIPPED)

    def test_delivery_retry_preserves_booking(self):
        self.business.status = Business.Status.APPROVED
        self.business.save()
        slot = publish_slot(self.owner.user, self.service.pk, timezone.now() + timedelta(minutes=40), 0)
        booking = book_slot(self.customer.user, slot.pk)
        job = claim_notification()

        def unavailable(*args):
            raise DeliveryError("Telegram API 429", retry_after=20)

        self.assertEqual(deliver(job, sender=unavailable), Notification.Status.QUEUED)
        job.refresh_from_db()
        self.assertGreater(job.next_attempt_at, timezone.now())
        self.assertTrue(Booking.objects.filter(pk=booking.pk).exists())

    @override_settings(TELEGRAM_BOT_TOKEN=TOKEN)
    def test_telegram_login_checks_csrf_signature_and_date(self):
        client = Client(enforce_csrf_checks=True)
        client.get(reverse("feed"))
        headers = {"X-CSRFToken": client.cookies["csrftoken"].value}
        url = reverse("telegram_login")

        def attempt(data, request_headers):
            return client.post(url, {"initData": data}, content_type="application/json", headers=request_headers)

        signed = signed_init_data()
        self.assertEqual(attempt(signed, {}).status_code, 403)
        self.assertEqual(attempt(signed.replace("10003", "99999"), headers).status_code, 401)
        self.assertEqual(attempt(signed_init_data(auth_date=str(int(time()) - 301)), headers).status_code, 401)
        self.assertEqual(attempt(signed, headers).status_code, 200)
        self.assertTrue(TelegramProfile.objects.filter(telegram_id=10003).exists())
        self.assertContains(client.get(reverse("my_bookings")), "Записей пока нет")


@override_settings(DEBUG=True, DEMO_MODE=True)
class BrowserSessionTests(TestCase):
    def test_bookings_categories_and_business_are_session_scoped(self):
        call_command("seed_demo", catalog_only=True, stdout=StringIO())
        slot = Slot.objects.filter(browser_owner__isnull=True).first()
        self.assertContains(self.client.get(reverse("feed")), slot.title)
        second = Client()
        response = self.client.post(reverse("reserve", args=[slot.pk]), follow=True)
        self.assertContains(response, "Вы записаны")
        self.assertContains(self.client.get(reverse("my_bookings")), slot.title)
        self.assertNotContains(second.get(reverse("my_bookings")), slot.title)
        self.assertEqual(second.get(response.request["PATH_INFO"]).status_code, 404)
        slot.refresh_from_db()
        self.assertEqual(slot.status, Slot.Status.OPEN)

        preferences = reverse("preferences")
        self.client.post(preferences, {"categories": [slot.category_id]})
        self.assertEqual(self.client.session["demo_categories"], [slot.category_id])
        self.assertNotIn("demo_categories", second.session)

        self.client.post(reverse("edit_business"), {"name": "Демо салон", "address": "Адрес", "max_discount": 20})
        business = Business.objects.get(name="Демо салон")
        self.assertEqual(business.status, Business.Status.APPROVED)
        self.client.post(reverse("add_service"), {
            "title": "Демо укладка", "category": slot.category_id, "duration": 30, "price": 1200, "active": "on",
        })
        start = (timezone.localtime() + timedelta(minutes=45)).strftime("%d.%m.%Y %H:%M")
        self.client.post(reverse("publish"), {"service": business.services.get().pk, "starts_at": start, "discount": 10})
        own_slot = Slot.objects.get(service__business=business)
        self.assertContains(self.client.get(reverse("business")), "Демо укладка")
        self.assertNotContains(second.get(reverse("feed")), "Демо укладка")
        self.client.post(reverse("demo_business_booking", args=[own_slot.pk]))
        self.assertContains(self.client.get(reverse("business")), "Тестовый клиент")
        self.assertFalse(Notification.objects.exists())


@override_settings(DEBUG=True, TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_BOT_USERNAME="test_bot")
class TelegramWebsiteTests(TestCase):
    @override_settings(TELEGRAM_MINI_APP_URL="https://slots.example")
    def test_bot_welcomes_users_and_keeps_login_deep_link_separate(self):
        command = TelegramCommand()
        message = {"chat": {"type": "private", "id": 10003}, "from": {"id": 10003}}
        with patch("slots.management.commands.receive_telegram_logins.send_message") as send:
            for action in ("/start", "/help"):
                command.handle_message(message | {"text": action})
                args = send.call_args.args
                self.assertEqual((args[0], args[2], args[3]), (10003, "Открыть окна", "https://slots.example/"))
                self.assertIn("Моих записях", args[1])
            command.handle_message(message | {"text": "/app"})
            self.assertIn("Откройте ленту", send.call_args.args[1])
            command.handle_message(message | {"text": "/start login_bad"})
            self.assertIn("Ссылка для входа больше не действует", send.call_args.args[1])
            command.handle_message({"chat": {"type": "group", "id": 10003}, "text": "/help"})
            self.assertEqual(send.call_count, 4)

    def test_browser_and_mini_app_share_account_and_booking_notifications(self):
        shop, service, owner, _ = fixtures(approved=True)
        other = Client()
        target = reverse("preferences")
        self.client.post(reverse("start_browser_login"), {"next": target})
        attempt = TelegramBrowserLogin.objects.get(pk=self.client.session[SESSION_KEY])
        message = {
            "chat": {"type": "private", "id": 10003},
            "from": {"id": 10003, "first_name": "Артём"},
            "text": f"/start login_{attempt.pk.hex}",
        }
        self.assertIsNone(confirm_from_telegram(message | {"chat": {"type": "group", "id": 10003}}))
        chat_id, code = confirm_from_telegram(message)
        self.assertEqual(chat_id, 10003)
        self.assertIsNone(confirm_from_telegram(message))
        attempt.refresh_from_db()
        form = {"code": code, "next": target}
        self.assertNotIn("_auth_user_id", other.session)
        other.post(reverse("finish_browser_login"), form)
        self.assertNotIn("_auth_user_id", other.session)
        self.assertContains(self.client.get(reverse("connect")), "Код из Telegram")
        self.client.post(reverse("finish_browser_login"), form | {"code": ""})
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertRedirects(self.client.post(reverse("finish_browser_login"), form), target)
        attempt.refresh_from_db()
        self.assertIsNotNone(attempt.consumed_at)
        self.client.post(target, {"enable": "on", "categories": [service.category_id]})

        mini_app = Client()
        self.assertEqual(mini_app.post(
            reverse("telegram_login"), {"initData": signed_init_data()}, content_type="application/json",
        ).status_code, 200)
        self.assertEqual(mini_app.session["_auth_user_id"], self.client.session["_auth_user_id"])
        self.assertContains(mini_app.get(target), "checked")
        slot = publish_slot(owner.user, service.pk, timezone.now() + timedelta(minutes=45), 10)
        self.client.post(reverse("reserve", args=[slot.pk]))
        self.assertContains(mini_app.get(reverse("my_bookings")), slot.title)
        self.assertTrue(Notification.objects.filter(
            slot=slot, recipient=attempt.profile, kind=Notification.Kind.CLIENT_BOOKING,
        ).exists())

    def test_too_many_wrong_codes_requires_a_new_link(self):
        self.client.post(reverse("start_browser_login"))
        attempt = TelegramBrowserLogin.objects.get(pk=self.client.session[SESSION_KEY])
        _, code = confirm_from_telegram({
            "chat": {"type": "private", "id": 10003},
            "from": {"id": 10003},
            "text": f"/start login_{attempt.pk.hex}",
        })
        for _ in range(5):
            self.client.post(reverse("finish_browser_login"), {"code": "INVALID!"})
        self.client.post(reverse("finish_browser_login"), {"code": code})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_expired_link_cannot_be_confirmed(self):
        attempt = TelegramBrowserLogin.objects.create(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIsNone(confirm_from_telegram({
            "chat": {"type": "private", "id": 10003},
            "from": {"id": 10003},
            "text": f"/start login_{attempt.pk.hex}",
        }))
        self.assertFalse(TelegramProfile.objects.filter(telegram_id=10003).exists())


@override_settings(DEBUG=True)
class FeedSortingTests(TestCase):
    def test_orders_filtered_results_and_places_missing_review_data_last(self):
        category = Category.objects.get(slug="barbers")
        now = timezone.now()
        inputs = [
            ("Раннее окно", 2200, None, None),
            ("Много отзывов", 1800, "4.8", 80),
            ("Высокий рейтинг", 2000, "5.0", 10),
            ("Низкая цена", 1100, "4.8", 5),
        ]
        for index, (title, price, rating, reviews) in enumerate(inputs):
            owner = User.objects.create_user(f"feed_sort_{index}")
            business = Business.objects.create(
                owner=owner, name="Салон", address="Адрес", status=Business.Status.APPROVED,
                maps_rating=rating, maps_review_count=reviews,
            )
            service = Service.objects.create(
                business=business, category=category, title=title, duration=30, price=price,
            )
            publish_slot(owner, service.pk, now + timedelta(minutes=20 + index), 0)

        for sort, expected in {
            "": [0, 1, 2, 3], "price": [3, 1, 2, 0], "price-desc": [0, 2, 1, 3],
            "rating": [2, 1, 3, 0], "reviews": [1, 2, 3, 0], "unknown": [0, 1, 2, 3],
        }.items():
            with self.subTest(sort=sort):
                page = self.client.get(reverse("feed"), {"category": "barbers", "sort": sort})
                self.assertEqual([slot.title for slot in page.context["slots"]], [inputs[i][0] for i in expected])
        partial = self.client.get(reverse("feed"), {"sort": "price", "q": "цена", "partial": "1"})
        self.assertEqual([slot.title for slot in partial.context["slots"]], ["Низкая цена"])


@override_settings(DEBUG=True)
class ConcurrentBookingTests(TransactionTestCase):
    def test_same_account_cannot_book_two_different_windows_at_once(self):
        _, service, owner, customer = fixtures(approved=True)
        now = timezone.now()
        slots = [publish_slot(owner.user, service.pk, now + timedelta(hours=hour), 0) for hour in (1, 2)]
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(customer.user)
        start = Barrier(2)

        def reserve(pair):
            client, slot = pair
            try:
                start.wait(timeout=5)
                return client.post(reverse("reserve", args=[slot.pk])).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(reserve, zip(clients, slots))), [302, 409])
        self.assertEqual(Booking.objects.filter(customer=customer.user).count(), 1)
        self.assertEqual(Slot.objects.filter(status=Slot.Status.OPEN).count(), 1)

    def test_two_simultaneous_requests_give_one_booking_and_one_master_notice(self):
        business, service, owner, customer = fixtures(approved=True)
        slot = publish_slot(owner.user, service.pk, timezone.now() + timedelta(minutes=25), 0)
        second = User.objects.create_user("other")
        clients = [Client(), Client()]
        clients[0].force_login(customer.user)
        clients[1].force_login(second)
        start = Barrier(2)

        def reserve(client):
            try:
                start.wait(timeout=5)
                return client.post(reverse("reserve", args=[slot.pk])).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(reserve, clients)), [302, 409])
        self.assertEqual(Booking.objects.filter(slot=slot).count(), 1)
        self.assertEqual(Notification.objects.filter(slot=slot, kind=Notification.Kind.MASTER_BOOKING).count(), 1)
