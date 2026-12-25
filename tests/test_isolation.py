"""Nobody can see or touch a household they are not in."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from shopping.models import Event, Item, Member, ShoppingList
from tests.conftest import add_item, add_list


def household_routes(patterns=None, namespace="") -> list[tuple[str, list[str]]]:
    """Every address with a household in it. New ones are tested without having to remember."""
    found = []
    for pattern in get_resolver().url_patterns if patterns is None else patterns:
        if isinstance(pattern, URLResolver):
            inner = f"{pattern.namespace}:" if pattern.namespace else namespace
            if pattern.app_name != "admin":
                found += household_routes(pattern.url_patterns, inner)
        elif isinstance(pattern, URLPattern) and "household_id" in pattern.pattern.converters:
            found.append((f"{namespace}{pattern.name}", list(pattern.pattern.converters)))
    return found


ROUTES = household_routes()


def test_there_are_routes_to_check():
    assert {"api:items", "api:item", "api:sync", "web:board", "web:set-state"} <= {
        name for name, _ in ROUTES
    }


@pytest.fixture
def things(home: SimpleNamespace) -> SimpleNamespace:
    row = add_list(home.owner)
    item = add_item(home.owner, "Secret present", list=row.pk)
    return SimpleNamespace(
        home=home,
        ids={
            "list_id": row.pk,
            "item_id": item.pk,
            "member_id": home.member.pk,
            "invitation_id": uuid4(),
        },
    )


def snapshot() -> list[object]:
    return [
        list(model.objects.order_by("pk").values()) for model in (Item, ShoppingList, Member, Event)
    ]


@pytest.mark.parametrize(("route", "parameters"), ROUTES, ids=[name for name, _ in ROUTES])
@pytest.mark.parametrize("method", ["get", "post", "patch", "delete"])
def test_an_outsider_finds_nothing(things, route, parameters, method):
    home, before = things.home, snapshot()
    ids = things.ids | {"household_id": home.household.pk}
    url = reverse(route, kwargs={name: ids[name] for name in parameters})
    if route.startswith("api:"):
        response = getattr(home.zoe, method)(url)
    else:
        browser = Client()
        browser.force_login(home.neighbour.user)
        response = getattr(browser, method)(url)

    assert response.status_code in {404, 405}
    assert b"Secret" not in response.content
    assert snapshot() == before

    # The same answer as for a household that does not exist, so ids cannot be probed.
    ghost = reverse(route, kwargs={name: uuid4() for name in parameters})
    client = home.zoe if route.startswith("api:") else browser
    other = getattr(client, method)(ghost)
    assert (other.status_code, other.content) == (response.status_code, response.content)


@pytest.mark.parametrize(
    ("route", "parameters"),
    [route for route in ROUTES if len(route[1]) > 1],
    ids=[name for name, parameters in ROUTES if len(parameters) > 1],
)
def test_ids_of_another_household_do_not_work_through_your_own(things, route, parameters):
    home, before = things.home, snapshot()
    ids = things.ids | {"household_id": home.neighbour.household_id}
    url = reverse(route, kwargs={name: ids[name] for name in parameters})
    if route.startswith("api:"):
        for method in ("get", "patch", "delete"):
            response = getattr(home.zoe, method)(url, {}, HTTP_IF_MATCH="*")
            assert response.status_code in {404, 405}, method
    else:
        browser = Client()
        browser.force_login(home.neighbour.user)
        for method in ("get", "post"):
            data = {"state": "bought", "version": "1", "role": "viewer", "name": "x"}
            response = getattr(browser, method)(url, data, follow=True)
            assert b"Secret" not in response.content
    assert snapshot() == before


def test_references_to_another_household_are_refused(things):
    home, ids = things.home, things.ids
    url = home.neighbour_url
    own = home.zoe.post(f"{url}/items", {"text": "Bread"}).json()
    attempts: list[tuple[str, str, dict[str, Any]]] = [
        ("post", "items", {"text": "x", "list": str(ids["list_id"])}),
        ("post", "items", {"text": "x", "assignees": [str(ids["member_id"])]}),
        ("post", "lists", {"title": "x", "assignees": [str(ids["member_id"])]}),
        ("post", "invitations", {"member": str(ids["member_id"])}),
        ("patch", f"items/{own['id']}", {"list": str(ids["list_id"])}),
        ("patch", f"items/{own['id']}", {"assignees": [str(ids["member_id"])]}),
        ("patch", f"items/{own['id']}", {"state": "bought", "by": str(ids["member_id"])}),
    ]
    for method, path, body in attempts:
        response = getattr(home.zoe, method)(f"{url}/{path}", body, HTTP_IF_MATCH="*")
        assert response.status_code == 400, (path, body)
        assert response.json()["errors"][0]["field"] in body
    assert home.zoe.get(f"{url}/items").json()["results"] == [own]


def test_reusing_an_id_of_another_household_reveals_nothing_but_the_clash(things):
    home = things.home
    response = home.zoe.post(
        f"{home.neighbour_url}/items", {"id": str(things.ids["item_id"]), "text": "x"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "id_taken"
    assert "Secret" not in response.content.decode()


def test_sync_cannot_reach_another_household(things):
    home, ids, before = things.home, things.ids, snapshot()
    operations: list[dict[str, Any]] = [
        {"type": "item.update", "target": str(ids["item_id"]), "data": {"text": "mine now"}},
        {"type": "item.delete", "target": str(ids["item_id"])},
        {"type": "list.update", "target": str(ids["list_id"]), "data": {"title": "mine now"}},
        {"type": "list.delete", "target": str(ids["list_id"])},
        {"type": "item.create", "target": str(ids["item_id"]), "data": {"text": "x"}},
        {
            "type": "item.create",
            "target": str(uuid4()),
            "data": {"text": "x", "list": str(ids["list_id"])},
        },
    ]
    body = {
        "device": str(uuid4()),
        "operations": [o | {"id": str(uuid4()), "at": "2026-01-01T00:00:00Z"} for o in operations],
    }
    response = home.zoe.post(f"{home.neighbour_url}/sync", body)
    assert [r["status"] for r in response.json()["results"]] == ["rejected"] * 6
    assert snapshot() == before


def test_someone_who_was_removed_loses_access_at_once(home):
    assert home.luis.get(f"{home.url}/items").status_code == 200
    assert home.ana.delete(f"{home.url}/members/{home.member.pk}").status_code == 204
    assert home.luis.get(f"{home.url}/items").status_code == 404
    assert home.luis.post(f"{home.url}/items", {"text": "x"}).status_code == 404


def test_the_database_refuses_a_list_of_another_household(things, django_db_blocker):
    from django.db import IntegrityError, connection, transaction

    theirs = add_item(things.home.neighbour, "Bread")
    with pytest.raises(IntegrityError, match="item_list_same_household"), transaction.atomic():
        Item.objects.filter(pk=theirs.pk).update(list=things.ids["list_id"])
        connection.check_constraints()
