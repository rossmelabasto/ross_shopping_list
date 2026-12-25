from datetime import timedelta
from typing import Any

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import RateLimit
from shopping import sync
from shopping.models import Household, Invitation, SyncOperation


class Command(BaseCommand):
    help = "Erases expired sessions, rate limits, invitations and old deleted rows. Run it daily."

    def handle(self, *args: Any, **options: Any) -> None:
        now = timezone.now()
        call_command("clearsessions")
        RateLimit.objects.filter(window_start__lt=now - timedelta(days=1)).delete()
        Invitation.objects.filter(expires_at__lt=now - timedelta(days=30)).delete()
        SyncOperation.objects.filter(created_at__lt=now - sync.RETENTION).delete()
        old = now - sync.RETENTION
        households = Household.objects.filter(item__deleted_at__lt=old) | Household.objects.filter(
            shoppinglist__deleted_at__lt=old
        )
        erased = sum(sync.purge(pk) for pk in set(households.values_list("pk", flat=True)))
        self.stdout.write(f"Erased {erased} old deleted rows.")
