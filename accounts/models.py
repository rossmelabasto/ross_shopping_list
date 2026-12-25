import hashlib
import secrets
import uuid
from datetime import timedelta
from typing import ClassVar, Self

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone


def hash_secret(secret: str) -> str:
    """Plain SHA-256 is enough because these secrets are random, not chosen by a person."""
    return hashlib.sha256(secret.encode()).hexdigest()


class User(AbstractUser):
    @property
    def display_name(self) -> str:
        return self.get_full_name() or self.username


class ApiToken(models.Model):
    PREFIX: ClassVar = "rsl_"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tokens")
    name = models.CharField(max_length=60)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.user} on {self.name}"

    @classmethod
    def issue(cls, user: User, name: str) -> tuple[Self, str]:
        secret = cls.PREFIX + secrets.token_urlsafe(32)
        return cls.objects.create(user=user, name=name, token_hash=hash_secret(secret)), secret

    def touch(self) -> None:
        """Once an hour is precise enough, and saves a write on every request."""
        now = timezone.now()
        if self.last_used_at is None or now - self.last_used_at > timedelta(hours=1):
            ApiToken.objects.filter(pk=self.pk).update(last_used_at=now)


class RateLimit(models.Model):
    pk = models.CompositePrimaryKey("key", "window_start")
    key = models.CharField(max_length=80)
    window_start = models.DateTimeField(db_index=True)
    count = models.PositiveIntegerField()

    def __str__(self) -> str:
        return f"{self.key}: {self.count}"
