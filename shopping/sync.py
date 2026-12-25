"""Copying a household to devices that are often offline. The rules are in docs/api.md."""

import hashlib
import json
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Callable
from datetime import timedelta
from heapq import merge
from typing import Any, NamedTuple

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.translation import gettext as _

from ops.metrics import SYNC_OPERATIONS
from shopping import errors, services
from shopping.models import (
    Household,
    Item,
    Member,
    ShoppingList,
    SyncedQuerySet,
    SyncOperation,
)
from shopping.services import Writer

# How long a device can stay offline before it has to read everything again.
RETENTION = timedelta(days=90)

type Row = Item | ShoppingList | Member


class Cursor(NamedTuple):
    seq: int
    purged_seq: int

    def encode(self) -> str:
        return urlsafe_b64encode(f"{self.seq}.{self.purged_seq}".encode()).decode().rstrip("=")

    @classmethod
    def decode(cls, value: str) -> Cursor:
        try:
            padded = value + "=" * (-len(value) % 4)
            seq, purged_seq = urlsafe_b64decode(padded).decode().split(".")
            return cls(int(seq), int(purged_seq))
        except ValueError:
            raise errors.Invalid(_("The cursor is not valid."), field="cursor") from None


class Page(NamedTuple):
    household: Household
    rows: list[Row]
    cursor: str
    has_more: bool


def pull(household: Household, cursor: str | None, limit: int) -> Page:
    """Rows that changed after the cursor, in order, deleted ones included."""
    household.refresh_from_db()
    head, purged = household.seq, household.purged_seq
    since = Cursor.decode(cursor) if cursor else Cursor(0, purged)
    # A cursor from the future means that the database went back to a backup.
    if since.seq < purged != since.purged_seq or since.seq > head:
        raise errors.CursorExpired

    def after[M: (Item, ShoppingList, Member)](queryset: SyncedQuerySet[M]) -> SyncedQuerySet[M]:
        # The upper bound matters: a change committed between two of these queries would show up in
        # one of them only, and a page that ends there would hide its neighbours for good.
        return queryset.filter(household=household, seq__gt=since.seq, seq__lte=head).order_by(
            "seq"
        )[: limit + 1]

    found: list[Row] = list(
        merge(
            after(Member.objects.all()),
            after(ShoppingList.objects.prefetch_related("assignees")),
            after(Item.objects.prefetch_related("assignees")),
            key=lambda row: row.seq,
        )
    )
    rows, has_more = found[:limit], len(found) > limit
    seq = rows[-1].seq if has_more else head

    household.refresh_from_db(fields=["purged_seq"])
    if household.purged_seq != purged:
        return pull(household, cursor, limit)
    # Past the erased rows there is nothing left to miss.
    known = purged if seq >= purged else since.purged_seq
    return Page(household, rows, Cursor(seq, known).encode(), has_more)


def push(member: Member, device: str, operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Applies the operations in order. Each one succeeds or fails alone, and gets an answer."""
    with services.writing(member, device=device) as writer:
        done = {
            operation.id: operation
            for operation in SyncOperation.objects.filter(
                household=writer.household, id__in=[operation["id"] for operation in operations]
            )
        }
        results = []
        for operation in operations:
            fingerprint = hashlib.sha256(
                json.dumps(operation, sort_keys=True, default=str).encode()
            ).hexdigest()
            earlier = done.get(operation["id"])
            if earlier is None:
                result = _apply(writer, operation)
                done[operation["id"]] = SyncOperation.objects.create(
                    household=writer.household,
                    id=operation["id"],
                    fingerprint=fingerprint,
                    result=result,
                )
                SYNC_OPERATIONS.labels(result["status"]).inc()
            elif earlier.fingerprint == fingerprint:
                result = earlier.result
                SYNC_OPERATIONS.labels("repeated").inc()
            else:
                result = _rejected(
                    operation,
                    errors.Invalid(_("That operation id was already used for another change.")),
                )
            results.append(result)
        return results


def _rejected(operation: dict[str, Any], error: errors.DomainError) -> dict[str, Any]:
    return {
        "id": str(operation["id"]),
        "status": "rejected",
        "conflicts": [],
        "code": error.code,
        "detail": str(error.detail),
    }


def _apply(writer: Writer, operation: dict[str, Any]) -> dict[str, Any]:
    try:
        if "invalid" in operation:
            raise errors.Invalid(operation["invalid"])
        with transaction.atomic():
            outcome = HANDLERS[operation["type"]](writer, operation)
    except errors.DomainError as error:
        return _rejected(operation, error)
    status = "applied" if outcome.changed else "unchanged"
    if outcome.conflicts:
        status = "conflict"
    return {
        "id": str(operation["id"]),
        "status": status,
        "conflicts": outcome.conflicts,
        "code": None,
        "detail": None,
    }


def _create_item(writer: Writer, operation: dict[str, Any]) -> services.Outcome:
    values = {"id": operation["target"], "at": operation["at"], **operation["data"]}
    try:
        _row, created = services.create_item(writer, **values)
    except errors.Deleted:
        # Its list is gone, but the need for it is not.
        _row, created = services.create_item(writer, **{**values, "list": None})
    return services.Outcome(changed=created)


def _create_list(writer: Writer, operation: dict[str, Any]) -> services.Outcome:
    _row, created = services.create_list(
        writer, id=operation["target"], at=operation["at"], **operation["data"]
    )
    return services.Outcome(changed=created)


def _update[T: (Item, ShoppingList)](
    model: type[T],
) -> Callable[[Writer, dict[str, Any]], services.Outcome]:
    def update(writer: Writer, operation: dict[str, Any]) -> services.Outcome:
        changes = dict(operation["data"])
        by = changes.pop("by", None)
        return services.update_entry(
            writer,
            services.find(model, writer.household, operation["target"]),
            changes,
            base_version=operation["base_version"],
            by=by,
            at=operation["at"],
        )

    return update


def _changed_by_others(writer: Writer, row: Item | ShoppingList, base_version: int) -> bool:
    return any(writer.is_stale(row, name, base_version) for name in row.clock)


def _delete_item(writer: Writer, operation: dict[str, Any]) -> services.Outcome:
    item = services.find(Item, writer.household, operation["target"])
    if item.deleted_at:
        return services.Outcome()
    if _changed_by_others(writer, item, operation["base_version"]):
        return services.Outcome(conflicts=["deleted"])
    services.delete_item(writer, item, operation["at"])
    return services.Outcome(changed=True)


def _delete_list(writer: Writer, operation: dict[str, Any]) -> services.Outcome:
    row = services.find(ShoppingList, writer.household, operation["target"])
    if row.deleted_at:
        return services.Outcome()
    if _changed_by_others(writer, row, operation["base_version"]):
        return services.Outcome(conflicts=["deleted"])
    seen = Cursor.decode(operation["cursor"]).seq if operation["cursor"] else 0
    services.delete_list(writer, row, operation["at"], seen_seq=seen)
    return services.Outcome(changed=True)


HANDLERS: dict[str, Callable[[Writer, dict[str, Any]], services.Outcome]] = {
    "item.create": _create_item,
    "item.update": _update(Item),
    "item.delete": _delete_item,
    "list.create": _create_list,
    "list.update": _update(ShoppingList),
    "list.delete": _delete_list,
}


def purge(household_id: Any) -> int:
    """Erases for good what was deleted longer ago than RETENTION."""
    limit = timezone.now() - RETENTION
    with transaction.atomic():
        household = Household.objects.select_for_update().get(pk=household_id)
        items = Item.objects.filter(household=household, deleted_at__lt=limit)
        lists = ShoppingList.objects.filter(household=household, deleted_at__lt=limit)
        erased = 0
        for queryset in (items, lists):
            top = queryset.aggregate(top=Max("seq"))["top"] or 0
            household.purged_seq = max(household.purged_seq, top)
            erased += queryset.count()
            queryset.delete()
        household.save(update_fields=["purged_seq"])
        return erased
