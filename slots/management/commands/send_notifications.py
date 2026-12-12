import time

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError, close_old_connections

from slots.notifications import claim_notification, deliver

CATALOG_REFRESH_SECONDS = 60


class Command(BaseCommand):
    help = "Deliver queued Telegram notifications."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Drain the current queue and exit.")
        parser.add_argument("--dry-run", action="store_true", help="Use a local delivery simulation.")
        parser.add_argument("--refresh-demo-catalog", action="store_true", help="Replenish expired sample slots.")

    def handle(self, *args, **options):
        if options["dry_run"] and not settings.DEMO_MODE:
            raise CommandError("--dry-run requires local DEMO_MODE=1.")
        if not options["dry_run"] and (settings.DEMO_MODE or not settings.TELEGRAM_BOT_TOKEN):
            raise CommandError("Real delivery requires a bot token and DEMO_MODE disabled.")

        def log_message(chat_id, text, label, link):
            self.stdout.write(f"Демо-уведомление: {text.splitlines()[0]} → {chat_id}")

        self.stdout.write("Очередь Telegram запущена.")
        next_catalog_refresh = time.monotonic() + CATALOG_REFRESH_SECONDS
        while True:
            close_old_connections()
            try:
                if options["refresh_demo_catalog"] and time.monotonic() >= next_catalog_refresh:
                    call_command("seed_demo", catalog_only=True, verbosity=0, stdout=self.stdout)
                    next_catalog_refresh = time.monotonic() + CATALOG_REFRESH_SECONDS
                job = claim_notification()
                if job:
                    if options["dry_run"]:
                        deliver(job, sender=log_message)
                    else:
                        deliver(job)
                    continue
                if options["once"]:
                    return
            except OperationalError:
                if options["once"]:
                    raise
                self.stderr.write("База временно занята, повторяю очередь.")
            time.sleep(2)
