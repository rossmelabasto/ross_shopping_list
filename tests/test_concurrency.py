"""Real threads against real PostgreSQL. Each thread has its own connection and transaction."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from django.db import connection, connections

from shopping import errors, services, sync
from shopping.models import Household, Item, Member, Role, ShoppingList
from tests.conftest import Device, add_item, join, make_user

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def home(transactional_db: None) -> SimpleNamespace:
    owner = services.create_household(make_user("ana"), "Home")
    member = join(owner, make_user("luis"), Role.MEMBER)
    owner.household.refresh_from_db()
    return SimpleNamespace(household=owner.household, owner=owner, member=member)


def at_once(count: int, work: Callable[[int], Any]) -> list[Any]:
    barrier = Barrier(count)

    def run(number: int) -> Any:
        try:
            barrier.wait(timeout=10)
            return work(number)
        except errors.DomainError as error:
            return error.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(run, range(count)))


def test_no_change_is_lost_and_the_numbers_do_not_repeat(home):
    def add(number: int) -> None:
        for _ in range(5):
            add_item(home.owner if number % 2 else home.member, f"Thing {number}")

    before = home.household.seq
    at_once(8, add)
    home.household.refresh_from_db()
    numbers = sorted(Item.objects.values_list("seq", flat=True))
    assert numbers == list(range(before + 1, before + 41))
    assert home.household.seq == before + 40


def test_the_same_retry_twice_at_the_same_time_creates_one_item(home):
    pk = uuid4()

    def create(_: int) -> bool:
        with services.writing(home.owner) as writer:
            return services.create_item(writer, id=pk, text="Milk")[1]

    assert sorted(at_once(6, create)) == [False] * 5 + [True]
    assert Item.objects.count() == 1


def test_the_same_sync_twice_at_the_same_time_applies_once(home):
    operation = {
        "id": uuid4(),
        "type": "item.create",
        "target": uuid4(),
        "at": None,
        "base_version": 0,
        "cursor": "",
        "data": {"text": "Milk"},
    }
    answers = at_once(4, lambda _: sync.push(home.owner, "phone", [operation]))
    assert answers == [answers[0]] * 4
    assert Item.objects.get().version == 1


def test_two_households_with_the_same_id_at_the_same_time(home):
    other = services.create_household(make_user("zoe"), "Next door")
    pk = uuid4()

    def create(number: int) -> str:
        with services.writing((home.owner, other)[number]) as writer:
            services.create_item(writer, id=pk, text="Milk")
        return "created"

    assert sorted(at_once(2, create)) == ["created", "id_taken"]


def test_of_two_edits_of_the_same_version_one_wins(home):
    item = add_item(home.owner)

    def edit(number: int) -> str:
        with services.writing(home.owner) as writer:
            row = services.find(Item, home.household, item.pk)
            services.check_version(row, 1)
            services.update_entry(writer, row, {"text": f"Milk {number}"})
        return "saved"

    assert sorted(at_once(5, edit)) == ["saved"] + ["stale_version"] * 4


def test_two_owners_cannot_leave_at_the_same_time(home):
    with services.writing(home.owner, "own") as writer:
        services.update_member(writer, home.member, {"role": Role.OWNER})

    def leave(number: int) -> str:
        me = (home.owner, home.member)[number]
        with services.writing(me, "look") as writer:
            services.remove_member(writer, Member.objects.get(pk=me.pk))
        return "left"

    assert sorted(at_once(2, leave)) == ["last_owner", "left"]


def test_an_invitation_works_once(home):
    with services.writing(home.owner, "own") as writer:
        _, secret = services.invite(writer)
    guests = [make_user(f"guest{number}") for number in range(4)]

    def accept(number: int) -> str:
        services.accept_invitation(guests[number], secret)
        return "joined"

    assert sorted(at_once(4, accept)) == ["invitation_expired"] * 3 + ["joined"]


def test_a_role_lost_while_waiting_counts(home):
    """The request was allowed when it arrived, but the owner changed the role before its turn."""
    inside, waiting = Event(), Event()

    def demote() -> None:
        try:
            with services.writing(home.owner, "own") as writer:
                inside.set()
                waiting.wait(timeout=10)
                member = Member.objects.get(pk=home.member.pk)
                services.update_member(writer, member, {"role": Role.VIEWER})
        finally:
            connections.close_all()

    with ThreadPoolExecutor(1) as pool:
        demoting = pool.submit(demote)
        inside.wait(timeout=10)
        waiting.set()
        with pytest.raises(errors.NotAllowed):
            add_item(home.member)
        demoting.result()


@pytest.mark.parametrize("limit", range(1, 13))  # every place where the page can be cut
def test_a_reader_never_skips_a_change_that_was_not_committed_yet(home, limit):
    """Changes land between the queries of a pull. The next pull has to bring them."""
    queries = iter(range(100))

    def meanwhile(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        result = execute(sql, params, many, context)
        if sql.startswith("SELECT") and next(queries) < 4:
            with ThreadPoolExecutor(1) as pool:
                pool.submit(write).result()
        return result

    def write() -> None:
        try:
            with services.writing(home.owner) as writer:
                row, _ = services.create_list(writer, title="List")
                services.create_item(writer, text="Thing", list=row.pk)
        finally:
            connections.close_all()

    seen, cursor, more = set(), None, True
    with connection.execute_wrapper(meanwhile):
        first = sync.pull(home.household, None, limit)
    seen |= {row.pk for row in first.rows}
    cursor = first.cursor
    while more:
        page = sync.pull(home.household, cursor, limit)
        seen |= {row.pk for row in page.rows}
        cursor, more = page.cursor, page.has_more

    everything = {
        pk
        for model in (Member, Item, ShoppingList)
        for pk in model.objects.values_list("pk", flat=True)
    }
    assert Item.objects.count() == 4
    assert seen == everything


def test_many_phones_at_once_end_up_the_same(home):
    from tests.conftest import api_client

    phones = [
        Device(api_client(member.user), f"/api/v1/households/{home.household.pk}")
        for member in (home.owner, home.member) * 2
    ]
    shared = str(add_item(home.owner).pk)

    def use(number: int) -> None:
        phone = phones[number]
        for turn in range(6):
            phone.do("item.create", str(uuid4()), text=f"{number}.{turn}")
            phone.do("item.update", shared, text=f"Milk {number}.{turn}")
            phone.sync()

    at_once(4, use)
    for phone in phones:
        phone.pull()
    assert all(phone.copy == phones[0].copy for phone in phones)
    assert Item.objects.count() == 25
    assert Household.objects.get().seq >= 25
