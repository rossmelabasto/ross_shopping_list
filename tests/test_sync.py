"""The conflict rules of docs/api.md, one by one."""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.utils import timezone

from shopping import services, sync
from shopping.models import Event, Item, State, SyncOperation
from tests.conftest import Device, add_item, add_list


@pytest.fixture
def shared(home, phones):
    """An item that both phones already know."""
    item = str(add_item(home.owner, "Milk").pk)
    for phone in phones:
        phone.pull()
    return item


def status(phone: Device) -> str:
    (result,) = phone.sync()
    return str(result["status"])


def test_a_change_reaches_the_other_phone(phones):
    a, b = phones
    a.do("item.create", str(uuid4()), text="Eggs", important=True)
    a.sync()
    b.sync()
    assert a.copy == b.copy
    assert b.texts() == {"Eggs"}


def test_a_lost_answer_does_not_duplicate_anything(home, phones, shared):
    a, b = phones
    a.do("item.create", str(uuid4()), text="Eggs")
    a.do("item.update", shared, state="bought")
    a.push(lose_answer=True)
    b.do("item.update", shared, state="delivered")
    b.sync()
    before = home.household.seq, Event.objects.count(), Item.objects.count()
    assert [r["status"] for r in a.sync()] == ["applied", "applied"]
    home.household.refresh_from_db()
    assert (Event.objects.count(), Item.objects.count()) == before[1:]
    assert a.copy[shared]["state"] == "delivered"


def test_an_operation_id_cannot_be_reused_for_something_else(phones, shared):
    a, _ = phones
    operation = a.do("item.update", shared, text="Oat milk")
    a.sync()
    a.queue = [operation | {"data": {"text": "Beer"}}]
    assert status(a) == "rejected"
    assert a.texts() == {"Oat milk"}


def test_different_fields_merge(phones, shared):
    a, b = phones
    a.do("item.update", shared, text="Oat milk")
    b.do("item.update", shared, important=True)
    assert status(a) == "applied"
    assert status(b) == "applied"
    a.pull()
    assert a.copy == b.copy
    assert (a.copy[shared]["text"], a.copy[shared]["important"]) == ("Oat milk", True)


def test_same_field_keeps_the_first_and_reports_the_second(home, phones, shared):
    a, b = phones
    a.do("item.update", shared, text="Oat milk")
    b.do("item.update", shared, text="Goat milk", important=True)
    a.sync()
    (result,) = b.sync()
    assert (result["status"], result["conflicts"]) == ("conflict", ["text"])
    assert b.copy[shared]["text"] == "Oat milk"
    assert b.copy[shared]["important"] is True  # the rest of the change is not lost
    event = Event.objects.get(kind=Event.Kind.CONFLICT)
    assert event.detail == {"text": "Goat milk"}  # nor is what could not be applied


def test_both_writing_the_same_is_not_a_conflict(phones, shared):
    a, b = phones
    for phone in phones:
        phone.do("item.update", shared, text="Oat milk")
    a.sync()
    assert status(b) == "unchanged"


def test_a_phone_does_not_conflict_with_itself(phones, shared):
    a, _ = phones
    a.do("item.update", shared, text="Oat milk")
    a.push(lose_answer=True)
    # It has not seen version 2, and changes its mind.
    a.do("item.update", shared, text="Almond milk")
    a.do("item.update", shared, text="Soy milk")
    assert [r["status"] for r in a.sync()] == ["applied"] * 3
    assert a.texts() == {"Soy milk"}


def test_a_phone_does_conflict_with_what_came_after_its_own_change(phones, shared):
    a, b = phones
    a.do("item.update", shared, text="Oat milk")
    a.push(lose_answer=True)
    b.pull()
    b.do("item.update", shared, text="Goat milk")
    b.sync()
    a.do("item.update", shared, text="Soy milk")
    assert [r["status"] for r in a.sync()] == ["applied", "conflict"]
    assert a.texts() == {"Goat milk"}


def test_the_first_buyer_stays_and_the_second_is_recorded(home, phones, shared):
    a, b = phones
    a.do("item.update", shared, state="bought")
    b.do("item.update", shared, state="bought")
    a.sync()
    assert status(b) == "unchanged"
    assert b.copy[shared]["bought_by"] == str(home.owner.pk)
    assert Event.objects.get(kind=Event.Kind.BOUGHT_TWICE).actor == home.member


def test_a_late_purchase_does_not_undo_the_delivery(phones, shared):
    a, b = phones
    a.do("item.update", shared, state="delivered")
    b.do("item.update", shared, state="bought")
    a.sync()
    assert status(b) == "unchanged"
    assert b.copy[shared]["state"] == "delivered"


def test_delivering_merges_with_a_purchase_the_phone_had_not_seen(home, phones, shared):
    a, b = phones
    a.do("item.update", shared, state="bought")
    b.do("item.update", shared, state="delivered")
    a.sync()
    assert status(b) == "applied"
    assert b.copy[shared]["bought_by"] == str(home.owner.pk)
    assert b.copy[shared]["delivered_by"] == str(home.member.pk)


def test_putting_back_needs_to_have_seen_the_latest_state(home, phones, shared):
    a, b = phones
    a.do("item.update", shared, state="bought")
    a.sync()
    b.pull()
    a.do("item.update", shared, state="delivered")
    a.sync()
    b.do("item.update", shared, state="pending")
    assert status(b) == "conflict"
    assert b.copy[shared]["state"] == "delivered"
    b.do("item.update", shared, state="pending")
    assert status(b) == "applied"
    assert (b.copy[shared]["bought_by"], b.copy[shared]["delivered_by"]) == (None, None)


def test_deleting_what_someone_changed_is_refused(phones, shared):
    a, b = phones
    a.do("item.update", shared, text="Milk, the big one")
    b.do("item.delete", shared)
    a.sync()
    assert status(b) == "conflict"
    assert b.texts() == {"Milk, the big one"}


def test_changing_what_someone_deleted_is_reported(phones, shared):
    a, b = phones
    a.do("item.delete", shared)
    b.do("item.update", shared, text="Milk, the big one")
    a.sync()
    (result,) = b.sync()
    assert (result["status"], result["code"]) == ("rejected", "deleted")
    assert b.copy == a.copy


def test_a_new_item_survives_the_deletion_of_its_list(home, phones):
    a, b = phones
    row = str(add_list(home.owner).pk)
    a.pull()
    b.pull()
    a.do("list.delete", row)
    a.sync()
    new = str(uuid4())
    b.do("item.create", new, text="Bandages", list=row)
    assert status(b) == "applied"
    assert b.copy[new]["list"] is None


def test_deleting_a_list_keeps_the_items_the_phone_had_not_seen(home, phones):
    a, b = phones
    row = str(add_list(home.owner).pk)
    add_item(home.owner, "Aspirin", list=row)
    a.pull()
    b.pull()
    b.do("item.create", str(uuid4()), text="Bandages", list=row)
    b.sync()
    # Added and deleted while offline: the phone does know about this one.
    a.do("item.create", str(uuid4()), text="Alcohol", list=row)
    a.do("list.delete", row)
    a.sync()
    b.pull()
    assert a.texts() == b.texts() == {"Bandages"}
    assert Item.objects.get(text="Bandages").list is None


def test_one_bad_change_does_not_block_the_others(phones, shared):
    a, _ = phones
    a.do("item.update", str(uuid4()), text="nobody knows this one")
    a.do("item.update", shared, text="x" * 201)
    a.do("item.update", shared, colour="blue")
    a.do("item.update", shared, text="Oat milk")
    assert [r["status"] for r in a.sync()] == ["rejected", "rejected", "rejected", "applied"]
    assert a.texts() == {"Oat milk"}


def test_a_rejected_change_leaves_nothing_behind(home, phones, shared):
    a, _ = phones
    home.household.refresh_from_db()
    seq = home.household.seq
    a.do("item.update", shared, text="half", assignees=[str(uuid4())])
    a.sync()
    home.household.refresh_from_db()
    assert (home.household.seq, a.texts()) == (seq, {"Milk"})


def test_a_fast_clock_cannot_buy_in_the_future(phones, shared):
    a, _ = phones
    a.do("item.update", shared, state="bought")
    a.queue[0]["at"] = "2999-01-01T00:00:00Z"
    a.sync()
    bought_at = Item.objects.get(pk=shared).bought_at
    assert bought_at
    assert bought_at <= timezone.now()


@pytest.mark.parametrize("limit", [1, 2, 3, 200])
def test_pages_add_up_to_everything(home, phones, limit):
    row = add_list(home.owner)
    for number in range(5):
        add_item(home.owner, f"Thing {number}", list=row.pk if number % 2 else None)
    a, b = phones
    a.pull(limit=limit)
    b.pull()
    assert a.copy == b.copy
    assert len(a.copy) == 3 + 1 + 5  # people, list, items


def test_leaving_unassigns_and_tells_the_phones(home, phones):
    a, _ = phones
    item = add_item(home.owner, assignees=[home.viewer.pk])
    a.pull()
    with services.writing(home.owner, "own") as writer:
        services.remove_member(writer, home.viewer)
    a.pull()
    assert a.copy[str(item.pk)]["assignees"] == []
    assert str(home.viewer.pk) not in a.copy


def age_deletions() -> None:
    old = timezone.now() - sync.RETENTION - timedelta(days=1)
    Item.objects.exclude(deleted_at=None).update(deleted_at=old)
    SyncOperation.objects.update(created_at=old)


def test_a_phone_that_missed_an_erased_deletion_starts_again(home, phones, shared):
    a, b = phones
    add_item(home.owner, "Bread")
    a.do("item.delete", shared)
    a.sync()
    age_deletions()
    call_command("cleanup")
    assert not Item.objects.filter(pk=shared).exists()

    response = home.luis.get(f"{home.url}/sync", {"cursor": b.cursor})
    assert (response.status_code, response.json()["code"]) == (410, "cursor_expired")
    b.pull()
    assert b.copy == a.copy

    # The one that saw the deletion goes on, and so does someone who starts now, page by page.
    assert home.ana.get(f"{home.url}/sync", {"cursor": a.cursor}).status_code == 200
    fresh = Device(home.ana, home.url)
    fresh.pull(limit=1)
    assert fresh.copy == a.copy


def test_a_cursor_from_before_restoring_a_backup_is_refused(home, phones, shared):
    a, _ = phones
    home.household.seq -= 1
    home.household.save()
    assert home.ana.get(f"{home.url}/sync", {"cursor": a.cursor}).status_code == 410


@pytest.mark.parametrize("cursor", ["x", "!!!", "MTIz", "é"])
def test_a_broken_cursor_is_a_client_error(home, cursor):
    assert home.ana.get(f"{home.url}/sync", {"cursor": cursor}).status_code == 400


def test_history_keeps_who_did_what(home, phones, shared):
    a, b = phones
    a.do("item.update", shared, state="bought")
    a.sync()
    b.do("item.update", shared, state="delivered")
    b.sync()
    kinds = home.ana.get(f"{home.url}/history", {"subject": shared}).json()["results"]
    assert [(e["kind"], e["actor"]) for e in kinds] == [
        ("delivered", str(home.member.pk)),
        ("bought", str(home.owner.pk)),
        ("created", str(home.owner.pk)),
    ]
    assert Item.objects.get(pk=shared).state == State.DELIVERED
