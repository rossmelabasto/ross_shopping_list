"""The importer, against a synthetic database with the schema of the old app."""

import sqlite3
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from shopping import legacy, services
from shopping.models import Item, Member, ShoppingList, State
from tests.conftest import add_item

SCHEMA = """
CREATE TABLE items (
  id TEXT PRIMARY KEY, text TEXT NOT NULL, assignee TEXT NOT NULL, creator TEXT NOT NULL,
  done INTEGER NOT NULL DEFAULT 0, done_by TEXT,
  created INTEGER NOT NULL, updated INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pendiente', bought_by TEXT, delivered_by TEXT,
  pinned INTEGER NOT NULL DEFAULT 0, list_id TEXT, demo INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE lists (
  id TEXT PRIMARY KEY, title TEXT NOT NULL, assignee TEXT NOT NULL, creator TEXT NOT NULL,
  pinned INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL, updated INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0, demo INTEGER NOT NULL DEFAULT 0
);
"""
T = 1_760_000_000_000
NAMES = {"uno": "Uno", "dos": "Dos", "tres": "Tres"}
LISTS = [
    ("10000000-0000-4000-8000-000000000001", "Mercado", "uno,dos", "tres", 1, T, T + 5, 0, 0),
    ("10000000-0000-4000-8000-000000000002", "Borrada", "uno", "uno", 0, T, T, 1, 0),
    ("10000000-0000-4000-8000-000000000003", "Ejemplo", "uno", "uno", 0, T, T, 0, 1),
]
ITEMS = [
    # id, text, assignee, creator, status, bought_by, delivered_by, pinned, list, deleted, demo
    ("a0000001", "Arroz", "uno", "dos", "pendiente", None, None, 1, None, 0, 0),
    ("a0000002", "Azúcar", "uno,dos,tres", "dos", "comprado", "uno", None, 0, LISTS[0][0], 0, 0),
    ("a0000003", "Té", "dos", "uno", "entregado", "dos", "tres", 0, LISTS[0][0], 0, 0),
    ("a0000004", "Sin dueño", "dos", "uno", "entregado", None, None, 0, None, 0, 0),
    ("a0000005", "Huérfana", "dos", "uno", "pendiente", None, None, 0, LISTS[1][0], 0, 0),
    ("a0000006", "Borrada", "dos", "uno", "pendiente", None, None, 0, None, 1, 0),
    ("a0000007", "Ejemplo", "dos", "uno", "pendiente", None, None, 0, None, 0, 1),
]


def build(path: Path, lists=LISTS, items=ITEMS) -> Path:
    path.unlink(missing_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.executemany("INSERT INTO lists VALUES (?,?,?,?,?,?,?,?,?)", lists)
        db.executemany(
            "INSERT INTO items (id, text, assignee, creator, status, bought_by, delivered_by,"
            " pinned, list_id, deleted, demo, created, updated)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(*item, T + number, T + number * 2) for number, item in enumerate(items)],
        )
    db.close()
    return path


@pytest.fixture
def old(tmp_path: Path) -> Path:
    return build(tmp_path / "old.db")


def run(path: Path, household, capsys) -> str:
    members = [f"--member={old}={name}" for old, name in NAMES.items()]
    call_command("import_sqlite", str(path), f"--household={household.pk}", *members)
    return str(capsys.readouterr().out)


def change(path: Path, sql: str) -> None:
    with sqlite3.connect(path) as db:
        db.execute(sql)
    db.close()


def test_everything_arrives_equal(home, old, capsys):
    out = run(old, home.household, capsys)
    assert "0 differences" in out
    assert "6 created" in out  # one list and five items: not the deleted ones nor the examples
    assert out.count("Assumed:") == 3

    sugar = Item.objects.get(text="Azúcar")
    assert (sugar.state, str(sugar.bought_by), str(sugar.list)) == (State.BOUGHT, "Uno", "Mercado")
    assert {m.name for m in sugar.assignees.all()} == {"Uno", "Dos", "Tres"}
    assert int(sugar.created_at.timestamp() * 1000) == T + 1
    assert Item.objects.get(text="Huérfana").list is None
    assert Item.objects.get(text="Sin dueño").delivered_by == Member.objects.get(name="Uno")


def test_repeating_changes_nothing(home, old, capsys):
    run(old, home.household, capsys)
    before = list(Item.objects.values()), Member.objects.count()
    home.household.refresh_from_db()
    seq = home.household.seq
    out = run(old, home.household, capsys)
    assert "6 already the same" in out
    assert (list(Item.objects.values()), Member.objects.count()) == before
    home.household.refresh_from_db()
    assert home.household.seq == seq  # the devices have nothing new to download


def test_repeating_follows_the_old_app_but_respects_what_changed_here(home, old, capsys):
    run(old, home.household, capsys)
    rice = Item.objects.get(text="Arroz")
    with services.writing(home.owner) as writer:
        services.update_entry(writer, rice, {"text": "Arroz integral"})
    change(old, "UPDATE items SET text = 'Arroz blanco' WHERE id = 'a0000001'")
    change(old, "UPDATE items SET text = 'Té verde' WHERE id = 'a0000003'")
    change(old, "UPDATE items SET deleted = 1 WHERE id = 'a0000002'")

    out = run(old, home.household, capsys)
    assert "0 differences" in out
    texts = set(Item.objects.alive().values_list("text", flat=True))
    assert texts == {"Arroz integral", "Té verde", "Sin dueño", "Huérfana"}


def test_a_difference_is_reported(home, old, capsys, monkeypatch):
    real = legacy._copy_row

    def lossy(writer, model, pk, row, wanted, updated_at):
        if wanted:
            wanted = wanted | {"important": False}
        return real(writer, model, pk, row, wanted, updated_at)

    monkeypatch.setattr(legacy, "_copy_row", lossy)
    with pytest.raises(CommandError, match="not equal"):
        run(old, home.household, capsys)
    out = capsys.readouterr().out
    assert "Item a0000001: important is different" in out


def test_people_must_be_named(home, old):
    with pytest.raises(CommandError, match="dos, tres"):
        call_command(
            "import_sqlite", str(old), f"--household={home.household.pk}", "--member=uno=A"
        )
    assert not Item.objects.exists()


def test_an_older_schema_is_refused(home, tmp_path):
    path = tmp_path / "older.db"
    change(path, "CREATE TABLE lists (id TEXT)")
    with pytest.raises(CommandError, match="Start the old server"):
        call_command("import_sqlite", str(path), f"--household={home.household.pk}")


def test_the_same_database_does_not_go_to_two_households(home, old, capsys):
    run(old, home.household, capsys)
    with pytest.raises(CommandError, match="another household"):
        run(old, home.neighbour.household, capsys)
    assert not Item.objects.filter(household=home.neighbour.household).exists()


def test_the_new_items_coexist(home, old, capsys):
    mine = add_item(home.owner, "Bread")
    run(old, home.household, capsys)
    assert Item.objects.alive().count() == 6
    assert Item.objects.filter(pk=mine.pk).exists()


people = st.sampled_from(sorted(NAMES))
groups = st.lists(people, min_size=1, unique=True).map(",".join)
flags = st.integers(0, 1)
word = st.text(
    st.characters(codec="utf-8", exclude_categories=["C", "Z"]), min_size=1, max_size=200
)


@given(
    lists=st.lists(st.tuples(word, groups, people, flags, flags, flags), max_size=5),
    items=st.lists(
        st.tuples(
            word,
            groups,
            people,
            st.sampled_from(sorted(legacy.STATES)),
            st.none() | people,
            st.none() | people,
            flags,
            st.none() | st.integers(0, 6),
            flags,
            flags,
        ),
        max_size=12,
    ),
)
@settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
def test_any_database_arrives_equal(home, tmp_path, lists, items):
    Item.objects.all().delete()
    ShoppingList.objects.all().delete()
    list_id = "20000000-0000-4000-8000-{:012}".format
    path = build(
        tmp_path / "random.db",
        [
            (list_id(n), title, who, creator, pinned, T + n, T + n, deleted, demo)
            for n, (title, who, creator, pinned, deleted, demo) in enumerate(lists)
        ],
        [
            (f"{n:08}", *item[:7], None if item[7] is None else list_id(item[7]), *item[8:])
            for n, item in enumerate(items)
        ],
    )
    for _ in range(2):
        report = legacy.copy(legacy.Source.read(path), home.owner, NAMES)
        assert report.differences == []
    kept = sum(1 for item in items if not item[8] and not item[9])
    assert Item.objects.alive().count() == kept
