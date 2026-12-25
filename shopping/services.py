"""Every change to a household goes through here: the API, the web, the sync and the importer."""

import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.models import User
from shopping import errors
from shopping.models import (
    Entry,
    Event,
    Household,
    Invitation,
    Item,
    Member,
    Role,
    ShoppingList,
    State,
)

INVITATION_LIFE = timedelta(days=7)

type Changes = dict[str, Any]
type Need = Literal["look", "edit", "own"]


@dataclass
class Outcome:
    """What a change really did."""

    changed: bool = False
    conflicts: list[str] = field(default_factory=list)


class Writer:
    """One transaction that changes one household. Use `writing()` to get one."""

    def __init__(self, household: Household, actor: Member, device: str | None) -> None:
        self.household = household
        self.actor = actor
        self.device = device
        self.now = timezone.now()

    def next_seq(self) -> int:
        self.household.seq += 1
        return self.household.seq

    def moment(self, at: datetime | None) -> datetime:
        """A device with a fast clock cannot buy things in the future."""
        return min(at, self.now) if at else self.now

    def record(
        self,
        kind: Event.Kind,
        subject: Entry | Member,
        at: datetime | None = None,
        actor: Member | None = None,
        **detail: Any,
    ) -> None:
        types = {
            Item: Event.Subject.ITEM,
            ShoppingList: Event.Subject.LIST,
            Member: Event.Subject.MEMBER,
        }
        Event.objects.create(
            household=self.household,
            actor=actor or self.actor,
            kind=kind,
            subject_type=types[type(subject)],
            subject_id=subject.pk,
            subject_text=str(subject),
            detail=detail,
            at=self.moment(at),
        )

    def save(self, row: Entry | Member, *fields: str) -> None:
        row.version += 1
        row.seq = self.next_seq()
        if isinstance(row, Entry):
            for name in fields:
                row.clock[name] = {"version": row.version, "device": self.device}
        row.save()

    def is_stale(self, row: Entry, name: str, base_version: int) -> bool:
        """Whether someone else changed the field after the version the author was looking at.

        A device does not learn the new version until it syncs, so its own earlier changes do not
        count against it."""
        last = row.clock.get(name)
        if last is None or last["version"] <= base_version:
            return False
        return self.device is None or bool(last["device"] != self.device)


def check_role(member: Member, needs: Need) -> None:
    if (needs == "edit" and not member.can_edit) or (needs == "own" and not member.is_owner):
        raise errors.NotAllowed


@contextmanager
def writing(member: Member, needs: Need = "edit", device: str | None = None) -> Iterator[Writer]:
    """Locks the household and checks the role again: it could have changed while waiting."""
    with transaction.atomic():
        household = Household.objects.select_for_update().filter(pk=member.household_id).first()
        actor = Member.objects.alive().filter(pk=member.pk).first()
        if household is None or actor is None:
            raise errors.NotFound
        check_role(actor, needs)
        writer = Writer(household, actor, device)
        yield writer
        household.save(update_fields=["seq"])


def check_version(row: Entry | Member, expected: int | None) -> None:
    """`None` means that the author does not mind which version they change."""
    if row.deleted_at:
        raise errors.Deleted
    if expected is not None and row.version != expected:
        raise errors.StaleVersion


def membership(user: User, household_id: uuid.UUID) -> Member:
    """The door to a household. An outsider gets the same answer as for one that does not exist."""
    member = (
        Member.objects.alive()
        .select_related("household")
        .filter(household=household_id, user=user)
        .first()
    )
    if member is None:
        raise errors.NotFound
    return member


def clean_text(value: str, limit: int = 200) -> str:
    value = " ".join(value.split())
    if not value or len(value) > limit:
        raise errors.Invalid(_("Write between 1 and %(limit)s characters.") % {"limit": limit})
    return value


# Lookups. They are the only way to turn an id sent by a client into a row.


def find[T: (Item, ShoppingList)](model: type[T], household: Household, pk: uuid.UUID) -> T:
    row = model.objects.filter(household=household, pk=pk).first()
    if row is None:
        raise errors.NotFound
    return row


def find_members(household: Household, ids: Iterable[uuid.UUID], name: str) -> list[Member]:
    wanted = set(ids)
    members = list(Member.objects.alive().filter(household=household, pk__in=wanted))
    if len(members) != len(wanted):
        raise errors.Invalid(_("Someone there is not in this household."), field=name)
    return members


def find_open_list(household: Household, pk: uuid.UUID) -> ShoppingList:
    row = ShoppingList.objects.filter(household=household, pk=pk).first()
    if row is None:
        raise errors.Invalid(_("That list is not in this household."), field="list")
    if row.deleted_at:
        raise errors.Deleted
    return row


# Lists and items


def _already_created[T: (Item, ShoppingList)](
    writer: Writer, model: type[T], pk: uuid.UUID | None
) -> T | None:
    """What an earlier attempt with the same id created."""
    existing = model.objects.filter(pk=pk).first() if pk else None
    if existing and existing.household_id != writer.household.pk:
        raise errors.IdTaken
    return existing


def _insert[T: (Item, ShoppingList)](
    writer: Writer,
    model: type[T],
    pk: uuid.UUID | None,
    at: datetime | None,
    people: list[Member],
    **values: Any,
) -> T:
    row = model(
        id=pk or uuid.uuid4(),
        household=writer.household,
        seq=writer.next_seq(),
        created_by=writer.actor,
        created_at=writer.moment(at),
        clock={"created": {"version": 1, "device": writer.device}},
        **values,
    )
    try:
        with transaction.atomic():
            row.save(force_insert=True)
    except IntegrityError as error:
        # Another household used the same id at the same time.
        raise errors.IdTaken from error
    row.assignees.set(people)
    writer.record(Event.Kind.CREATED, row, at)
    return row


def create_list(
    writer: Writer,
    *,
    title: str,
    id: uuid.UUID | None = None,
    important: bool = False,
    assignees: Iterable[uuid.UUID] = (),
    at: datetime | None = None,
) -> tuple[ShoppingList, bool]:
    """The second value is false when an earlier attempt had already created it."""
    if existing := _already_created(writer, ShoppingList, id):
        return existing, False
    people = find_members(writer.household, assignees, "assignees")
    title = clean_text(title)
    row = _insert(writer, ShoppingList, id, at, people, title=title, important=important)
    return row, True


def create_item(
    writer: Writer,
    *,
    text: str,
    id: uuid.UUID | None = None,
    list: uuid.UUID | None = None,
    important: bool = False,
    assignees: Iterable[uuid.UUID] | None = None,
    at: datetime | None = None,
) -> tuple[Item, bool]:
    """The second value is false when an earlier attempt had already created it."""
    if existing := _already_created(writer, Item, id):
        return existing, False
    parent = find_open_list(writer.household, list) if list else None
    if assignees is None and parent:
        people = [*parent.assignees.alive()]
    else:
        people = find_members(writer.household, assignees or (), "assignees")
    text = clean_text(text)
    row = _insert(writer, Item, id, at, people, text=text, list=parent, important=important)
    return row, True


PROGRESS = [State.PENDING, State.BOUGHT, State.DELIVERED]


def _change_state(
    writer: Writer, item: Item, target: State, by: Member, at: datetime, stale: bool
) -> Outcome:
    """Moving forward always merges, because it says what happened in the real world. Going back is
    an opinion about what the author saw, so it needs to be up to date."""
    if target == State.PENDING:
        if item.state == State.PENDING:
            return Outcome()
        if stale:
            return Outcome(conflicts=["state"])
        item.state = target
        item.bought_by = item.delivered_by = None
        item.bought_at = item.delivered_at = None
        kind = Event.Kind.REOPENED
    elif PROGRESS.index(target) <= PROGRESS.index(State(item.state)):
        if target == State.BOUGHT and item.bought_by_id != by.pk:
            writer.record(Event.Kind.BOUGHT_TWICE, item, at, by)
        return Outcome()
    else:
        if item.bought_by is None:
            item.bought_by, item.bought_at = by, at
        kind = Event.Kind.BOUGHT
        if target == State.DELIVERED:
            item.delivered_by, item.delivered_at = by, at
            kind = Event.Kind.DELIVERED
        item.state = target
    detail = {} if by == writer.actor else {"recorded_by": writer.actor.name}
    writer.record(kind, item, at, by, **detail)
    return Outcome(changed=True)


def update_entry(
    writer: Writer,
    row: Entry,
    changes: Changes,
    *,
    base_version: int | None = None,
    by: uuid.UUID | None = None,
    at: datetime | None = None,
) -> Outcome:
    """Applies each field on its own. A field that someone else changed after `base_version` keeps
    their value and is reported as a conflict; the other fields are applied."""
    if row.deleted_at:
        raise errors.Deleted
    base = row.version if base_version is None else base_version
    moment = writer.moment(at)
    outcome = Outcome()
    applied: list[str] = []
    edited: dict[str, Any] = {}
    lost: dict[str, Any] = {}
    people: list[Member] | None = None

    for name, value in changes.items():
        stale = writer.is_stale(row, name, base)
        if name == "state" and isinstance(row, Item):
            person = find_members(writer.household, [by], "by")[0] if by else writer.actor
            result = _change_state(writer, row, State(value), person, moment, stale)
            if result.changed:
                applied.append(name)
            elif result.conflicts:
                lost[name] = value
            continue

        if name == "assignees":
            people = find_members(writer.household, value, name)
            same = {p.pk for p in people} == {p.pk for p in row.assignees.all()}
        elif name == "list":
            value = find_open_list(writer.household, value) if value else None
            same = getattr(row, "list_id", None) == (value.pk if value else None)
        else:
            value = clean_text(value) if isinstance(value, str) else value
            same = getattr(row, name) == value
        if same:
            continue
        shown = _plain(people if name == "assignees" else value)
        if stale:
            lost[name] = shown
            continue
        if name != "assignees":
            setattr(row, name, value)
        applied.append(name)
        edited[name] = shown

    if applied:
        writer.save(row, *applied)
        if "assignees" in applied and people is not None:
            row.assignees.set(people)
        outcome.changed = True
    if edited:
        writer.record(Event.Kind.EDITED, row, at, **edited)
    if lost:
        outcome.conflicts = list(lost)
        writer.record(Event.Kind.CONFLICT, row, at, **lost)
    return outcome


def _plain(value: Any) -> Any:
    """The value as the history shows it."""
    if isinstance(value, list):
        return [member.name for member in value]
    return str(value) if isinstance(value, ShoppingList) else value


def bury(writer: Writer, row: Entry, at: datetime | None) -> None:
    row.deleted_at = writer.now
    writer.save(row)
    writer.record(Event.Kind.DELETED, row, at)


def delete_item(writer: Writer, item: Item, at: datetime | None = None) -> None:
    if not item.deleted_at:
        bury(writer, item, at)


def delete_list(
    writer: Writer, row: ShoppingList, at: datetime | None = None, seen_seq: int | None = None
) -> None:
    """Deletes the list and its items. With `seen_seq`, the items that the author had not seen yet
    are kept, outside of any list."""
    if row.deleted_at:
        return
    for item in row.items.alive():
        last_change = max(item.clock.values(), key=lambda change: change["version"])
        if (
            seen_seq is None
            or item.seq <= seen_seq
            or (writer.device and last_change["device"] == writer.device)
        ):
            bury(writer, item, at)
        else:
            item.list = None
            writer.save(item, "list")
    bury(writer, row, at)


# People


def create_household(user: User, name: str) -> Member:
    with transaction.atomic():
        household = Household.objects.create(name=clean_text(name, 60), seq=1)
        return Member.objects.create(
            household=household, user=user, name=user.display_name[:40], role=Role.OWNER, seq=1
        )


def delete_household(member: Member) -> None:
    with transaction.atomic():
        with writing(member, "own") as writer:
            household = writer.household
        household.delete()


def add_member(writer: Writer, name: str, role: str = Role.MEMBER) -> Member:
    """Someone without an account. They can get one later with an invitation."""
    member = Member.objects.create(
        household=writer.household,
        name=clean_text(name, 40),
        role=role,
        color=_next_color(writer.household),
        seq=writer.next_seq(),
    )
    writer.record(Event.Kind.CREATED, member)
    return member


def _next_color(household: Household) -> int:
    return Member.objects.filter(household=household).count() % Member.COLORS


def _keep_an_owner(household: Household, leaving: Member) -> None:
    others = Member.objects.alive().filter(household=household, role=Role.OWNER, user__isnull=False)
    if not others.exclude(pk=leaving.pk).exists():
        raise errors.LastOwner


def update_member(writer: Writer, member: Member, changes: Changes) -> None:
    if member.is_owner and changes.get("role", Role.OWNER) != Role.OWNER:
        _keep_an_owner(writer.household, member)
    for name, value in changes.items():
        setattr(member, name, clean_text(value, 40) if name == "name" else value)
    writer.save(member)


def remove_member(writer: Writer, member: Member) -> None:
    """The row stays, because the history and the items they bought still mention them."""
    if member.deleted_at:
        return
    if member.is_owner:
        _keep_an_owner(writer.household, member)
    entries: list[Entry] = [
        *member.assigned_items.alive(),
        *member.assigned_shoppinglists.alive(),
    ]
    for entry in entries:
        entry.assignees.remove(member)
        writer.save(entry, "assignees")
    Invitation.objects.filter(member=member, accepted_at=None).delete()
    member.deleted_at = writer.now
    writer.save(member)
    left = member.pk == writer.actor.pk
    writer.record(Event.Kind.LEFT if left else Event.Kind.REMOVED, member)


def invite(
    writer: Writer, role: str = Role.MEMBER, member: Member | None = None
) -> tuple[Invitation, str]:
    if member and (member.user_id or member.deleted_at):
        raise errors.Invalid(_("That person already has an account or has left."), field="member")
    secret, token_hash = Invitation.new_secret()
    invitation = Invitation.objects.create(
        household=writer.household,
        role=member.role if member else role,
        member=member,
        token_hash=token_hash,
        created_by=writer.actor,
        expires_at=writer.now + INVITATION_LIFE,
    )
    return invitation, secret


def accept_invitation(user: User, secret: str) -> Member:
    invitation = Invitation.usable(secret)
    if invitation is None:
        raise errors.InvitationExpired
    with transaction.atomic():
        household = Household.objects.select_for_update().get(pk=invitation.household_id)
        invitation = Invitation.usable(secret)  # again, now that nobody else can accept it
        if invitation is None:
            raise errors.InvitationExpired
        former = Member.objects.filter(household=household, user=user).first()
        if former and not former.deleted_at:
            raise errors.AlreadyMember
        writer = Writer(household, former or invitation.created_by, None)
        if former:
            # Someone who comes back keeps their history.
            member = former
            member.deleted_at = None
            member.role = invitation.role
            writer.save(member)
        elif invitation.member and not invitation.member.deleted_at:
            member = invitation.member
            member.user = user
            writer.save(member)
        else:
            member = Member.objects.create(
                household=household,
                user=user,
                name=user.display_name[:40],
                role=invitation.role,
                color=_next_color(household),
                seq=writer.next_seq(),
            )
        writer.record(Event.Kind.JOINED, member, actor=member)
        invitation.accepted_at = writer.now
        invitation.save(update_fields=["accepted_at"])
        household.save(update_fields=["seq"])
        return member
