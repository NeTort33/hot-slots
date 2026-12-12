from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model, login


class TelegramFramePolicy:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not request.path.startswith("/admin/"):
            response.setdefault("Content-Security-Policy", "frame-ancestors 'self' https://web.telegram.org")
        return response


class BrowserDemoSession:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.browser_demo = (
            settings.DEMO_MODE
            and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
            and not request.path.startswith(("/admin/", "/static/", "/session/"))
        )
        if request.browser_demo and (
            not request.user.is_authenticated
            or request.user.username in {"demo_master", "demo_client", "demo_second"}
        ):
            user = get_user_model().objects.create_user(f"browser_demo_{uuid4().hex}", first_name="Гость")
            login(request, user)
            request.session.set_expiry(0)
        request.browser_demo = request.browser_demo and request.user.username.startswith("browser_demo_")
        return self.get_response(request)
