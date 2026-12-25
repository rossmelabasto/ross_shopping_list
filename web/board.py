"""What the main page shows."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db.models import Count, Prefetch, Q

from shopping.models import Item, Member, ShoppingList, State

DONE_SHOWN = 60


@dataclass
class Group:
    row: ShoppingList
    items: list[Item]
    total: int
    bought: int
    delivered: int

    @property
    def percent(self) -> int:
        return round(100 * (self.bought + 2 * self.delivered) / (2 * self.total))


def board(member: Member, tab: str, who: str) -> dict[str, Any]:
    state = State(tab) if tab in State.values else State.PENDING
    people = list(Member.objects.alive().filter(household=member.household))
    person = next((p for p in people if str(p.pk) == who), None)

    items = Item.objects.alive().filter(household=member.household)
    if person:
        items = items.filter(Q(assignees=person) | Q(assignees=None))
    counts = dict(items.values_list("state").annotate(n=Count("pk")))

    order = ["-updated_at"] if state == State.DELIVERED else ["-important", "created_at", "id"]
    shown = list(
        items.filter(state=state)
        .select_related("bought_by", "delivered_by")
        .prefetch_related(Prefetch("assignees", queryset=Member.objects.alive()))
        .order_by(*order)[: DONE_SHOWN if state == State.DELIVERED else None]
    )
    by_list: dict[UUID | None, list[Item]] = {}
    for item in shown:
        by_list.setdefault(item.list_id, []).append(item)

    alive = Q(items__deleted_at=None)
    lists = (
        ShoppingList.objects.alive()
        .filter(household=member.household)
        .annotate(
            total=Count("items", filter=alive),
            bought=Count("items", filter=alive & Q(items__state=State.BOUGHT)),
            delivered=Count("items", filter=alive & Q(items__state=State.DELIVERED)),
        )
        .order_by("-important", "created_at", "id")
    )
    groups = [
        Group(row, by_list.get(row.pk, []), row.total, row.bought, row.delivered)
        for row in lists
        # An empty list appears while buying, so that it can be filled or deleted.
        if row.pk in by_list or (state == State.PENDING and row.total == 0 and not person)
    ]
    return {
        "member": member,
        "household": member.household,
        "people": people,
        "person": person,
        "tab": state.value,
        "tabs": [(s.value, s.label, counts.get(s.value, 0)) for s in State],
        "loose": by_list.get(None, []),
        "groups": groups,
        "done_shown": DONE_SHOWN,
    }
