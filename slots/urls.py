from django.urls import path

from . import views

urlpatterns = [
    path("", views.feed, name="feed"),
    path("windows/<uuid:slot_id>/", views.slot_detail, name="slot"),
    path("windows/<uuid:slot_id>/book/", views.reserve, name="reserve"),
    path("bookings/", views.my_bookings, name="my_bookings"),
    path("bookings/<int:booking_id>/cancel/", views.cancel_reservation, name="cancel_reservation"),
    path("notifications/", views.preferences, name="preferences"),
    path("business/", views.business_home, name="business"),
    path("business/profile/", views.edit_business, name="edit_business"),
    path("business/services/add/", views.edit_service, name="add_service"),
    path("business/services/<int:service_id>/", views.edit_service, name="edit_service"),
    path("business/publish/", views.publish, name="publish"),
    path("connect/", views.connect, name="connect"),
    path("session/telegram/", views.telegram_login, name="telegram_login"),
    path("session/telegram/start/", views.start_browser_login, name="start_browser_login"),
    path("session/telegram/finish/", views.finish_browser_login, name="finish_browser_login"),
    path("business/windows/<uuid:slot_id>/test-booking/", views.demo_business_booking, name="demo_business_booking"),
]
