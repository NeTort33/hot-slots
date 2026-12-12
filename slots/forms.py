from datetime import timedelta
from urllib.parse import urlsplit

from django import forms
from django.utils import timezone

from .models import Business, Service


class BusinessForm(forms.ModelForm):
    class Meta:
        model = Business
        fields = ["name", "address", "map_url", "max_discount"]

    def clean_map_url(self):
        url = self.cleaned_data["map_url"]
        if url:
            parts = urlsplit(url)
            maps_hosts = {"yandex.ru", "yandex.com", "yandex.kz", "yandex.by"}
            if parts.scheme != "https" or not (
                (parts.hostname in maps_hosts and parts.path.startswith("/maps/"))
                or parts.hostname == "yandex.maps"
            ):
                raise forms.ValidationError("Укажите HTTPS-ссылку на Яндекс Карты.")
        return url


class ServiceForm(forms.ModelForm):
    class Meta:
        model = Service
        fields = ["title", "category", "duration", "price", "active"]


class PublishForm(forms.Form):
    service = forms.ModelChoiceField(label="Услуга", queryset=Service.objects.none())
    starts_at = forms.DateTimeField(
        label="Начало (местное время)", input_formats=["%d.%m.%Y %H:%M", "%Y-%m-%dT%H:%M"],
        help_text="Формат ДД.ММ.ГГГГ ЧЧ:ММ. Например, 12.12.2026 15:30.",
        widget=forms.DateTimeInput(format="%d.%m.%Y %H:%M", attrs={
            "placeholder": "ДД.ММ.ГГГГ ЧЧ:ММ", "autocomplete": "off",
        }),
    )
    discount = forms.IntegerField(label="Скидка, %", min_value=0, initial=0)

    def __init__(self, business, *args, **kwargs):
        super().__init__(*args, **kwargs)
        services = business.services.filter(active=True).order_by("title")
        self.fields["service"].queryset = services
        self.fields["discount"].max_value = business.max_discount
        self.fields["discount"].widget.attrs.update({"max": business.max_discount})
        now = timezone.localtime()
        self.initial.setdefault("starts_at", (now + timedelta(minutes=60)).replace(second=0, microsecond=0))
        self.initial.setdefault("service", services.first())
