import json
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.db import OperationalError, transaction
from django.db.models import F, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST, require_safe
from django.views.decorators.clickjacking import xframe_options_exempt

from .browser_login import LOGIN_LIFETIME, SESSION_KEY, START_PREFIX, consume_browser_login, pending_login, telegram_profile
from .forms import BusinessForm, PublishForm, ServiceForm
from .models import Booking, Business, Category, Service, Slot, TelegramBrowserLogin
from .services import FEE_PERCENT, SlotError, book_browser_sample, book_slot, can_book_at, cancel_booking, publish_slot
from .telegram import mini_app_link, validate_init_data


REVIEW_COUNT_ORDER = F("service__business__maps_review_count").desc(nulls_last=True)
FEED_SORTS = {
    "": ("Сначала ближайшие", ()),
    "price": ("Сначала дешевле", ("price",)),
    "price-desc": ("Сначала дороже", ("-price",)),
    "rating": ("Выше рейтинг", (F("service__business__maps_rating").desc(nulls_last=True), REVIEW_COUNT_ORDER)),
    "reviews": ("Больше отзывов", (REVIEW_COUNT_ORDER,)),
}


def app_context(request):
    return {
        "city": settings.CITY_NAME,
        "bot_link": mini_app_link(),
        "telegram_connected": bool(settings.TELEGRAM_BOT_TOKEN),
        "browser_demo": request.browser_demo,
        "urgent_hours": settings.URGENT_WINDOW_HOURS,
    }


def safe_next(request, target):
    if url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return target
    return reverse("feed")


@require_safe
@never_cache
@ensure_csrf_cookie
@xframe_options_exempt
def feed(request):
    now = timezone.now()
    period = request.GET.get("when", "")
    category = request.GET.get("category", "")
    term = request.GET.get("q", "").strip()[:100]
    slots = available_slots(request, now).select_related("service__business", "category")
    if period == "soon":
        slots = slots.filter(starts_at__lte=now + timedelta(hours=settings.URGENT_WINDOW_HOURS))
    elif period == "today":
        slots = slots.filter(starts_at__date=timezone.localdate(now))
    if category:
        slots = slots.filter(category__slug=category)
    sort = request.GET.get("sort", "")
    if sort not in FEED_SORTS:
        sort = ""
    slots = slots.order_by(*FEED_SORTS[sort][1], "starts_at", "pk")
    if term:
        query = term.casefold()
        slots = [
            slot for slot in slots
            if any(query in value.casefold() for value in (slot.title, slot.business_name, slot.address))
        ]
    context = {
        "slots": slots,
        "categories": Category.objects.all(),
        "period": period, "category_slug": category, "term": term, "sort": sort,
        "sort_options": [(value, label) for value, (label, _) in FEED_SORTS.items()],
    }
    template = "slots/cards.html" if request.GET.get("partial") == "1" else "slots/feed.html"
    return render(request, template, context)


def visible_slots(request, slots):
    scope = Q(browser_owner__isnull=True)
    if request.browser_demo:
        scope |= Q(browser_owner=request.user)
    return slots.filter(scope)


def available_slots(request, now):
    slots = visible_slots(request, can_book_at(now))
    if request.browser_demo:
        booked_sources = Slot.objects.filter(
            browser_owner=request.user, browser_source__isnull=False, status=Slot.Status.BOOKED,
        ).values("browser_source_id")
        slots = slots.exclude(pk__in=booked_sources)
    return slots


def get_slot(request, slot_id):
    return get_object_or_404(
        visible_slots(request, Slot.objects.select_related("service__business", "category")), pk=slot_id
    )


def render_slot(request, slot, *, error="", status=200):
    mine = (request.user.is_authenticated
            and Booking.objects.filter(slot=slot, customer=request.user, cancelled_at__isnull=True).exists())
    is_owner = request.user.pk == slot.service.business.owner_id
    return render(request, "slots/slot.html", {
        "slot": slot, "availability": slot.availability, "mine": mine, "is_owner": is_owner,
        "share_link": mini_app_link(f"slot_{slot.pk.hex}") or request.build_absolute_uri(reverse("slot", args=[slot.pk])),
        "error": error,
    }, status=status)


@require_safe
@never_cache
@ensure_csrf_cookie
@xframe_options_exempt
def slot_detail(request, slot_id):
    slot = get_slot(request, slot_id)
    if request.browser_demo:
        copy = Slot.objects.filter(browser_owner=request.user, browser_source=slot).first()
        if copy:
            return redirect("slot", slot_id=copy.pk)
    return render_slot(request, slot)


@require_POST
@never_cache
@login_required
@xframe_options_exempt
def reserve(request, slot_id):
    slot = get_slot(request, slot_id)
    try:
        if request.browser_demo and slot.browser_owner_id is None:
            booking = book_browser_sample(request.user, slot)
        else:
            booking = book_slot(request.user, slot_id)
    except SlotError as error:
        return render_slot(request, get_slot(request, slot_id), error=str(error), status=409)
    except OperationalError as error:
        if "locked" not in str(error):
            raise
        return render_slot(request, slot, error="Не удалось проверить окно. Попробуйте ещё раз.", status=503)
    return redirect("slot", slot_id=booking.slot_id)


@require_safe
@never_cache
@login_required
@xframe_options_exempt
def my_bookings(request):
    bookings = request.user.bookings.select_related("slot").order_by("-slot__starts_at", "-pk")
    return render(request, "slots/bookings.html", {"bookings": bookings, "now": timezone.now()})


@require_POST
@never_cache
@login_required
@xframe_options_exempt
def cancel_reservation(request, booking_id):
    try:
        cancel_booking(request.user, booking_id)
    except Booking.DoesNotExist:
        raise Http404 from None
    except SlotError as error:
        messages.error(request, str(error))
    except OperationalError as error:
        if "locked" not in str(error):
            raise
        messages.error(request, "Не удалось отменить запись. Попробуйте ещё раз.")
    else:
        messages.success(request, "Запись отменена.")
    return redirect("my_bookings")


@never_cache
@login_required
@xframe_options_exempt
def preferences(request):
    if request.browser_demo:
        if request.method == "POST":
            category_ids = set(request.POST.getlist("categories"))
            request.session["demo_categories"] = [
                category.pk for category in Category.objects.all() if str(category.pk) in category_ids
            ]
            messages.success(request, "Категории сохранены.")
            return redirect("preferences")
        selected = request.session.get("demo_categories", [])
        now = timezone.now()
        matching = available_slots(request, now).filter(
            category_id__in=selected, starts_at__lte=now + timedelta(hours=settings.URGENT_WINDOW_HOURS)
        ).exclude(service__business__owner=request.user).order_by("starts_at")
        return render(request, "slots/preferences.html", {
            "categories": Category.objects.all(), "selected": selected, "matching": matching,
        })
    identity = getattr(request.user, "telegram", None)
    if identity is None:
        return redirect("connect")
    if request.method == "POST":
        category_ids = {value for value in request.POST.getlist("categories") if value.isascii() and value.isdigit() and len(value) < 10}
        with transaction.atomic():
            identity.notifications_enabled = request.POST.get("enable") == "on"
            identity.save(update_fields=["notifications_enabled"])
            identity.categories.set(Category.objects.filter(pk__in=category_ids))
        messages.success(request, "Настройки уведомлений сохранены.")
        return redirect("preferences")
    return render(request, "slots/preferences.html", {
        "categories": Category.objects.all(),
        "selected": set(identity.categories.values_list("pk", flat=True)),
        "notifications_enabled": identity.notifications_enabled,
    })


@require_safe
@never_cache
@login_required
@xframe_options_exempt
def business_home(request):
    business = getattr(request.user, "business", None)
    owner_slots = Slot.objects.none()
    if business:
        owner_slots = Slot.objects.filter(service__business=business).select_related("service__business").order_by("-starts_at")
    bookings = Booking.objects.filter(slot__in=owner_slots).select_related("slot", "customer").order_by("-created_at")
    return render(request, "slots/business.html", {"business": business, "windows": owner_slots, "bookings": bookings})


@never_cache
@login_required
@xframe_options_exempt
def edit_business(request):
    business = getattr(request.user, "business", None)
    form = BusinessForm(request.POST if request.method == "POST" else None, instance=business)
    if form.is_valid():
        business = form.save(commit=False)
        business.owner = request.user
        if request.browser_demo:
            business.is_demo = True
            business.status = Business.Status.APPROVED
        business.save()
        return redirect("business")
    return render(request, "slots/form.html", {
        "form": form, "title": "Профиль бизнеса" if business else "Добавить бизнес",
        "submit": "Сохранить профиль" if business or request.browser_demo else "Отправить на одобрение",
    })


@never_cache
@login_required
@xframe_options_exempt
def edit_service(request, service_id=None):
    business = get_object_or_404(Business, owner=request.user)
    service = get_object_or_404(Service, business=business, pk=service_id) if service_id else None
    form = ServiceForm(request.POST if request.method == "POST" else None, instance=service)
    if form.is_valid():
        service = form.save(commit=False)
        service.business = business
        service.save()
        return redirect("business")
    return render(request, "slots/form.html", {
        "form": form, "title": "Изменить услугу" if service else "Новая услуга", "submit": "Сохранить услугу",
    })


@never_cache
@login_required
@xframe_options_exempt
def publish(request):
    business = get_object_or_404(Business, owner=request.user)
    if business.status != Business.Status.APPROVED:
        messages.error(request, "Публикация откроется после одобрения бизнеса.")
        return redirect("business")
    form = PublishForm(business, request.POST if request.method == "POST" else None, initial={
        "service": request.GET.get("service"),
    })
    if not form.initial["service"] and request.method != "POST":
        form.initial["service"] = form.fields["service"].queryset.first()
    if form.is_valid():
        try:
            slot = publish_slot(
                request.user, form.cleaned_data["service"].pk,
                form.cleaned_data["starts_at"], form.cleaned_data["discount"],
                browser_demo=request.browser_demo,
            )
        except SlotError as error:
            form.add_error(None, str(error))
        else:
            messages.success(
                request, "Окно опубликовано в этой сессии." if request.browser_demo
                else "Окно опубликовано. Ссылкой можно поделиться в Telegram."
            )
            return redirect("slot", slot_id=slot.pk)
    return render(request, "slots/publish.html", {
        "form": form, "max_discount": business.max_discount, "fee_percent": FEE_PERCENT,
        "prices": dict(form.fields["service"].queryset.values_list("id", "price")),
    })


@require_safe
@never_cache
@ensure_csrf_cookie
@xframe_options_exempt
def connect(request):
    target = safe_next(request, request.GET.get("next"))
    if request.browser_demo or request.user.is_authenticated and hasattr(request.user, "telegram"):
        return redirect(target)
    attempt = pending_login(request.session)
    return render(request, "slots/connect.html", {
        "next_path": target,
        "attempt": attempt,
        "browser_login_enabled": bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_BOT_USERNAME),
        "confirmation_link": (
            f"https://t.me/{settings.TELEGRAM_BOT_USERNAME}?start={START_PREFIX}{attempt.pk.hex}"
            if attempt and not attempt.profile_id else ""
        ),
    })


@require_POST
@never_cache
def start_browser_login(request):
    if not (settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_BOT_USERNAME):
        raise Http404
    if request.user.is_authenticated:
        return redirect("feed")
    now = timezone.now()
    previous = request.session.get(SESSION_KEY)
    with transaction.atomic():
        TelegramBrowserLogin.objects.filter(expires_at__lte=now).delete()
        if previous:
            TelegramBrowserLogin.objects.filter(pk=previous).delete()
        attempt = TelegramBrowserLogin.objects.create(expires_at=now + LOGIN_LIFETIME)
    request.session[SESSION_KEY] = attempt.pk.hex
    return redirect(f"{reverse('connect')}?{urlencode({'next': safe_next(request, request.POST.get('next'))})}")


@require_POST
@never_cache
def finish_browser_login(request):
    target = safe_next(request, request.POST.get("next"))
    if request.user.is_authenticated:
        return redirect(target)
    user = consume_browser_login(request.session, request.POST.get("code", ""))
    if user is None:
        messages.error(request, "Код не подошёл. Проверьте сообщение от бота или начните заново.")
        return redirect(f"{reverse('connect')}?{urlencode({'next': target})}")
    request.session.pop(SESSION_KEY, None)
    login(request, user)
    return redirect(target)


@require_POST
@never_cache
@xframe_options_exempt
def telegram_login(request):
    try:
        payload = json.loads(request.body)
        user_data = validate_init_data(payload.get("initData"), settings.TELEGRAM_BOT_TOKEN)
    except (AttributeError, ValueError, UnicodeError):
        return JsonResponse({"error": "Откройте приложение заново в Telegram."}, status=401)
    profile = telegram_profile(user_data["id"], user_data.get("first_name"), user_data.get("last_name"))
    login(request, profile.user)
    return JsonResponse({"ok": True})


@require_POST
@never_cache
@login_required
def demo_business_booking(request, slot_id):
    if not request.browser_demo:
        raise Http404
    slot = get_object_or_404(Slot, pk=slot_id, browser_owner=request.user, service__business__owner=request.user)
    customer, _ = get_user_model().objects.get_or_create(
        username=f"browser_customer_{request.user.pk}", defaults={"first_name": "Тестовый клиент"}
    )
    try:
        book_slot(customer, slot.pk)
    except SlotError as error:
        messages.error(request, str(error))
    return redirect("business")
