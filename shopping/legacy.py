"""Reads the SQLite database of the app that came before this one, and copies it to a household.

The old app had one implicit household, people written in the code and no accounts."""

import sqlite3
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from shopping import errors, services
from shopping.models import Entry, Event, Household, Item, Member, ShoppingList, State
from shopping.services import Writer

DEVICE = "import"  # in the clock of a row, says that nobody has touched it since
STATES = {
    "pendiente": State.PENDING,
    "comprado": State.BOUGHT,
    "entregado": State.DELIVERED,
}
COLUMNS = {
    "lists": {"id", "title", "assignee", "creator", "pinned", "created", "updated", "deleted"},
    "items": {"id", "text", "assignee", "creator", "status", "bought_by", "delivered_by"}
    | {"pinned", "list_id", "created", "updated", "deleted"},
}

type Record = dict[str, Any]


class LegacyError(Exception):
    pass


@dataclass
class Report:
    done: Counter[str] = field(default_factory=Counter)
    assumed: list[str] = field(default_factory=list)
    differences: list[str] = field(default_factory=list)


@dataclass
class Source:
    lists: list[Record]
    items: list[Record]

    @classmethod
    def read(cls, path: Path) -> Source:
        # Read only: this may be the live file of the old app.
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            tables = {}
            for table, needed in COLUMNS.items():
                found = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                if missing := needed - found:
                    raise LegacyError(
                        f"The table {table} has no {', '.join(sorted(missing))}. "
                        "Start the old server once so that it updates its database."
                    )
                query = f"SELECT * FROM {table} ORDER BY created, id"  # noqa: S608
                rows = [dict(row) for row in db.execute(query)]
                tables[table] = [row for row in rows if not row.get("demo")]
        return cls(**tables)

    def people(self) -> set[str]:
        names: set[str] = set()
        for row in (*self.lists, *self.items):
            if not row["deleted"]:
                names |= {row["creator"], *row["assignee"].split(",")}
                names |= {name for key in ("bought_by", "delivered_by") if (name := row.get(key))}
        return names


def row_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_OID, value)


def moment(milliseconds: int) -> datetime:
    return datetime.fromtimestamp(milliseconds / 1000, UTC)


def find_people(writer: Writer, names: dict[str, str]) -> dict[str, Member]:
    """Old name to member. People who are not in the household yet are added without an account."""
    people = {}
    for old, name in names.items():
        member = Member.objects.alive().filter(household=writer.household, name=name).first()
        people[old] = member or services.add_member(writer, name)
    return people


def expected(
    source: Source, people: dict[str, Member], report: Report
) -> Iterator[tuple[type[Item] | type[ShoppingList], Record, dict[str, Any]]]:
    """Every row of the old database, with the values that it has to have in the new one."""
    alive_lists = {row["id"] for row in source.lists if not row["deleted"]}

    def common(row: Record) -> dict[str, Any]:
        return {
            "important": bool(row["pinned"]),
            "created_by": people[row["creator"]],
            "created_at": moment(row["created"]),
            "assignees": {people[name].pk for name in row["assignee"].split(",")},
        }

    for row in source.lists:
        yield ShoppingList, row, {} if row["deleted"] else common(row) | {"title": row["title"]}
    for row in source.items:
        if row["deleted"]:
            yield Item, row, {}
            continue
        state = STATES[row["status"]]
        bought_by, delivered_by = row["bought_by"], row["delivered_by"]
        if state != State.PENDING and not bought_by:
            bought_by = delivered_by or row["creator"]
            report.assumed.append(f"item {row['id']}: nobody was noted as the buyer")
        if state == State.DELIVERED and not delivered_by:
            delivered_by = bought_by
            report.assumed.append(f"item {row['id']}: nobody was noted as delivering it")
        if row["list_id"] and row["list_id"] not in alive_lists:
            report.assumed.append(f"item {row['id']}: its list no longer exists")
        yield (
            Item,
            row,
            common(row)
            | {
                "text": row["text"],
                "state": state,
                "bought_by": people[bought_by] if state != State.PENDING else None,
                "delivered_by": people[delivered_by] if state == State.DELIVERED else None,
                "list_id": row_id(row["list_id"]) if row["list_id"] in alive_lists else None,
            },
        )


def untouched(row: Entry) -> bool:
    return [change["device"] for change in row.clock.values()] == [DEVICE]


def values_of(row: Entry, names: dict[str, Any]) -> dict[str, Any]:
    found = {name: getattr(row, name) for name in names if name != "assignees"}
    return found | {"assignees": {member.pk for member in row.assignees.all()}}


def copy(source: Source, member: Member, names: dict[str, str]) -> Report:
    """Safe to repeat. What nobody has changed here follows the old app; the rest is left alone."""
    report = Report()
    if unknown := source.people() - set(names):
        raise LegacyError(f"Say who these people are with --member: {', '.join(sorted(unknown))}")
    with services.writing(member, "own", device=DEVICE) as writer:
        people = find_people(writer, names)
        for model, old, wanted in expected(source, people, report):
            pk = row_id(old["id"])
            row = model.objects.filter(pk=pk).first()
            if row and row.household_id != writer.household.pk:
                raise errors.IdTaken(f"{old['id']} was already imported to another household.")
            report.done[_copy_row(writer, model, pk, row, wanted, moment(old["updated"]))] += 1
    _verify(source, member.household, people, report)
    return report


def _copy_row(
    writer: Writer,
    model: type[Item] | type[ShoppingList],
    pk: uuid.UUID,
    row: Entry | None,
    wanted: dict[str, Any],
    updated_at: datetime,
) -> str:
    if not wanted:
        if row and not row.deleted_at and untouched(row):
            services.bury(writer, row, updated_at)
            return "deleted"
        return "skipped, deleted in the old app"
    fields = {name: value for name, value in wanted.items() if name != "assignees"}
    if row is None:
        row = model(id=pk, household=writer.household, seq=writer.next_seq(), **fields)
        row.clock = {"created": {"version": 1, "device": DEVICE}}
        row.save(force_insert=True)
        writer.record(Event.Kind.CREATED, row, wanted["created_at"], wanted["created_by"])
        result = "created"
    elif row.deleted_at or not untouched(row):
        return "kept, changed in this app"
    elif values_of(row, wanted) == wanted:
        return "already the same"
    else:
        for name, value in fields.items():
            setattr(row, name, value)
        writer.save(row)
        result = "updated"
    row.assignees.set(wanted["assignees"])
    model.objects.filter(pk=pk).update(updated_at=updated_at)
    return result


def _verify(
    source: Source, household: Household, people: dict[str, Member], report: Report
) -> None:
    """Reads everything back and compares it with the old database."""
    for model, old, wanted in expected(source, people, Report()):
        row = model.objects.filter(household=household, pk=row_id(old["id"])).first()
        name = f"{model.__name__} {old['id']}"
        if row is None:
            if wanted:
                report.differences.append(f"{name}: missing")
            continue
        if not untouched(row):
            continue
        if bool(row.deleted_at) == bool(wanted):
            report.differences.append(f"{name}: deleted in only one of the two")
        elif wanted:
            found = values_of(row, wanted)
            report.differences += [
                f"{name}: {key} is different" for key in wanted if found[key] != wanted[key]
            ]
