import secrets
import uuid
from typing import ClassVar, Self

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import hash_secret


class Role(models.TextChoices):
    OWNER = "owner", _("Owner")
    MEMBER = "member", _("Member")
    VIEWER = "viewer", _("Can only look")


class State(models.TextChoices):
    PENDING = "pending", _("To buy")
    BOUGHT = "bought", _("To deliver")
    DELIVERED = "delivered", _("Done")


class Household(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=60)
    created_at = models.DateTimeField(auto_now_add=True)
    # Every change in the household takes the next number. Writers lock this row, so the numbers
    # become visible in order and a device that has read up to N never misses one below N.
    seq = models.BigIntegerField(default=0, editable=False)
    # The highest number among the deleted rows that were erased for good.
    purged_seq = models.BigIntegerField(default=0, editable=False)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name


class SyncedQuerySet[M: models.Model](models.QuerySet[M]):
    def alive(self) -> Self:
        return self.filter(deleted_at=None)


class Synced(models.Model):
    """A row that devices copy. Deleting it leaves a mark, so that they find out."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    household = models.ForeignKey(Household, on_delete=models.CASCADE)
    seq = models.BigIntegerField(editable=False)
    version = models.PositiveIntegerField(default=1, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint("household", "seq", name="%(class)s_household_seq"),
        ]


class Member(Synced):
    """A person in a household. The account is optional: someone can be assigned things, or have
    bought them, without ever signing in."""

    COLORS: ClassVar = 6

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="memberships",
    )
    name = models.CharField(max_length=40)
    role = models.CharField(max_length=10, choices=Role, default=Role.MEMBER)
    color = models.PositiveSmallIntegerField(default=0)

    objects = SyncedQuerySet["Member"].as_manager()

    class Meta(Synced.Meta):
        ordering = ["created_at", "id"]
        constraints = [
            *Synced.Meta.constraints,
            models.UniqueConstraint("household", "user", name="member_once_per_household"),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def can_edit(self) -> bool:
        return self.role != Role.VIEWER

    @property
    def is_owner(self) -> bool:
        return self.role == Role.OWNER


class Entry(Synced):
    """What lists and items share."""

    important = models.BooleanField(default=False)
    assignees = models.ManyToManyField(Member, blank=True, related_name="assigned_%(class)ss")
    created_by = models.ForeignKey(Member, on_delete=models.RESTRICT, related_name="+")
    # Per field: the version that last changed it, and the device that did.
    clock = models.JSONField(default=dict, editable=False)

    class Meta(Synced.Meta):
        abstract = True


class ShoppingList(Entry):
    title = models.CharField(max_length=200)

    objects = SyncedQuerySet["ShoppingList"].as_manager()

    class Meta(Entry.Meta):
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return self.title


class Item(Entry):
    # The database also checks that the list is in the same household (see migration 0002).
    list = models.ForeignKey(
        ShoppingList, on_delete=models.RESTRICT, null=True, blank=True, related_name="items"
    )
    text = models.CharField(max_length=200)
    state = models.CharField(max_length=10, choices=State, default=State.PENDING)
    bought_by = models.ForeignKey(
        Member, on_delete=models.RESTRICT, null=True, blank=True, related_name="+"
    )
    bought_at = models.DateTimeField(null=True, blank=True)
    delivered_by = models.ForeignKey(
        Member, on_delete=models.RESTRICT, null=True, blank=True, related_name="+"
    )
    delivered_at = models.DateTimeField(null=True, blank=True)

    objects = SyncedQuerySet["Item"].as_manager()

    class Meta(Entry.Meta):
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(
                "household", "state", "created_at", name="item_alive", condition=Q(deleted_at=None)
            ),
        ]
        constraints = [
            *Entry.Meta.constraints,
            models.CheckConstraint(
                name="item_state_matches_people",
                condition=(
                    Q(state=State.PENDING, bought_by=None, delivered_by=None)
                    | Q(state=State.BOUGHT, bought_by__isnull=False, delivered_by=None)
                    | Q(state=State.DELIVERED, bought_by__isnull=False, delivered_by__isnull=False)
                ),
            ),
        ]

    def __str__(self) -> str:
        return self.text


class Invitation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="invitations")
    role = models.CharField(max_length=10, choices=Role, default=Role.MEMBER)
    # Set when the invitation is for someone already in the household without an account.
    member = models.ForeignKey(Member, on_delete=models.CASCADE, null=True, blank=True)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    created_by = models.ForeignKey(Member, on_delete=models.RESTRICT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.household} ({self.role})"

    @staticmethod
    def new_secret() -> tuple[str, str]:
        secret = secrets.token_urlsafe(24)
        return secret, hash_secret(secret)

    @classmethod
    def usable(cls, secret: str) -> Self | None:
        return (
            cls.objects.select_related("household", "member")
            .filter(token_hash=hash_secret(secret), accepted_at=None, expires_at__gt=timezone.now())
            .first()
        )


class Event(models.Model):
    """History. It keeps the text as it was, so it survives edits and deletions."""

    class Kind(models.TextChoices):
        CREATED = "created", _("added")
        EDITED = "edited", _("changed")
        BOUGHT = "bought", _("bought")
        DELIVERED = "delivered", _("delivered")
        REOPENED = "reopened", _("put back on the list")
        DELETED = "deleted", _("deleted")
        CONFLICT = "conflict", _("sent a late change that was not applied to")
        BOUGHT_TWICE = "bought_twice", _("also bought")
        JOINED = "joined", _("joined")
        LEFT = "left", _("left")
        REMOVED = "removed", _("removed")

    class Subject(models.TextChoices):
        ITEM = "item"
        LIST = "list"
        MEMBER = "member"

    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(Member, on_delete=models.RESTRICT, related_name="+")
    kind = models.CharField(max_length=12, choices=Kind)
    subject_type = models.CharField(max_length=6, choices=Subject)
    subject_id = models.UUIDField()
    subject_text = models.CharField(max_length=200)
    detail = models.JSONField(default=dict)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["household", "-id"], name="event_household"),
            models.Index(fields=["subject_id", "-id"], name="event_subject"),
        ]

    def __str__(self) -> str:
        return f"{self.actor} {self.kind} {self.subject_text}"


class SyncOperation(models.Model):
    """A change that a device already sent, with the answer it got. Sending it again repeats the
    answer, not the change."""

    pk = models.CompositePrimaryKey("household_id", "id")
    household = models.ForeignKey(Household, on_delete=models.CASCADE)
    id = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    result = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self) -> str:
        return str(self.id)
