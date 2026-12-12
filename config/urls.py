from django.contrib import admin
from django.http import HttpResponse
from django.views.decorators.http import require_safe
from django.urls import include, path

@require_safe
def healthcheck(request):
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("healthz/", healthcheck),
    path("admin/", admin.site.urls),
    path("", include("slots.urls")),
]
