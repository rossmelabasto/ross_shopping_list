"""Two phones make random changes, with and without signal, and lose some answers. In the end both
have what the server has, and no change disappears without an answer."""

from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from hypothesis.extra.django import TestCase

from accounts.models import User
from shopping import services
from shopping.models import Event, Item, Role, ShoppingList
from tests.conftest import Device, api_client, join

FIELDS = {
    "text": st.sampled_from(["Milk", "Bread", "Eggs"]),
    "important": st.booleans(),
    "state": st.sampled_from(["pending", "bought", "delivered"]),
}
phone = st.integers(0, 1)
pick = st.integers(0, 50)  # which of the things it can see
steps = st.lists(
    st.one_of(
        st.tuples(st.just("create"), phone, st.booleans(), pick),
        st.tuples(st.just("create list"), phone),
        st.tuples(
            st.just("update"),
            phone,
            pick,
            st.sampled_from(sorted(FIELDS)).flatmap(
                lambda name: st.tuples(st.just(name), FIELDS[name])
            ),
        ),
        st.tuples(st.just("move"), phone, pick, pick),
        st.tuples(st.just("delete"), phone, pick),
        st.tuples(st.just("delete list"), phone, pick),
        st.tuples(st.just("sync"), phone),
        st.tuples(st.just("lose answer"), phone),
        st.tuples(st.just("pull"), phone, st.integers(1, 4)),
    ),
    max_size=30,
)


class Player(Device):
    """A phone and the person using it, who also sees their own changes that are still in the
    queue."""

    def known(self, type: str) -> list[str]:
        gone = {o["target"] for o in self.queue if o["type"] == f"{type}.delete"}
        new = [o["target"] for o in self.queue if o["type"] == f"{type}.create"]
        old = [pk for pk, row in self.copy.items() if row["type"] == type]
        return [pk for pk in dict.fromkeys(old + new) if pk not in gone]

    def choose(self, type: str, number: int) -> str | None:
        options = self.known(type)
        return options[number % len(options)] if options else None

    def play(self, step: tuple[Any, ...], sent: list[dict[str, Any]]) -> None:
        action = step[0]
        if action == "sync":
            self.sync()
        elif action == "lose answer":
            self.push(lose_answer=True)
        elif action == "pull":
            self.pull(limit=step[2])
        elif action == "create":
            row = self.choose("list", step[3]) if step[2] else None
            sent.append(self.do("item.create", str(uuid4()), text=f"New {len(sent)}", list=row))
        elif action == "create list":
            sent.append(self.do("list.create", str(uuid4()), title=f"List {len(sent)}"))
        elif action == "delete list" and (target := self.choose("list", step[2])):
            sent.append(self.do("list.delete", target))
        elif action == "delete" and (target := self.choose("item", step[2])):
            sent.append(self.do("item.delete", target))
        elif action == "move" and (target := self.choose("item", step[2])):
            sent.append(self.do("item.update", target, list=self.choose("list", step[3])))
        elif action == "update" and (target := self.choose("item", step[2])):
            name, value = step[3]
            sent.append(self.do("item.update", target, **{name: value}))


class Convergence(TestCase):
    @given(steps)
    @settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    def test_phones_converge_and_nothing_is_lost(self, script):
        tag = uuid4().hex[:8]
        one = User.objects.create_user(f"one-{tag}")
        two = User.objects.create_user(f"two-{tag}")
        owner = services.create_household(one, "Home")
        member = join(owner, two, Role.MEMBER)
        url = f"/api/v1/households/{owner.household_id}"
        phones = [Player(api_client(user), url) for user in (one, two)]
        sent: list[dict[str, Any]] = []

        for step in script:
            phones[step[1]].play(step, sent)
        for player in (*phones, *phones):
            player.sync()

        self.check(SimpleNamespace(phones=phones, sent=sent, members={owner.pk, member.pk}))

    def check(self, end: SimpleNamespace) -> None:
        one, two = end.phones
        assert one.copy == two.copy

        items = {str(row.pk): row for row in Item.objects.all()}
        lists = {str(row.pk): row for row in ShoppingList.objects.all()}
        alive = {pk for pk, row in (items | lists).items() if not row.deleted_at}
        assert alive == {pk for pk, row in one.copy.items() if row["type"] != "member"}
        for pk in alive & set(items):
            seen, row = one.copy[pk], items[pk]
            assert (seen["text"], seen["state"], seen["version"]) == (
                row.text,
                row.state,
                row.version,
            )
            assert row.list is None or not row.list.deleted_at

        # Every change got exactly one answer.
        answers = one.answers | two.answers
        assert set(answers) == {operation["id"] for operation in end.sent}

        events: dict[tuple[UUID, str], int] = {}
        for event in Event.objects.exclude(subject_type="member"):
            key = event.subject_id, event.kind
            events[key] = events.get(key, 0) + 1
        for operation in end.sent:
            answer, target = answers[operation["id"]], UUID(operation["target"])
            if operation["type"].endswith(".create"):
                # Nothing created disappears, unless someone deleted it, and nothing is repeated.
                assert answer["status"] == "applied"
                assert events[target, "created"] == 1
                assert str(target) in alive or events[target, "deleted"] == 1
            elif answer["status"] == "conflict" and "deleted" not in answer["conflicts"]:
                assert events[target, "conflict"] >= 1  # what was not applied can be read
            elif answer["status"] == "rejected":
                # Someone deleted it first. That is the only reason to refuse a valid change.
                assert answer["code"] == "deleted"
