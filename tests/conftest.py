import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from rest_framework.test import APIClient

from accounts.models import ApiToken, User
from shopping import services
from shopping.models import Item, Member, Role, ShoppingList


def make_user(username: str) -> User:
    return User.objects.create_user(username, password=f"{username}-has-a-long-password")


def api_client(user: User) -> APIClient:
    """Signed in the way an app is: with a token."""
    client = APIClient()
    _, secret = ApiToken.issue(user, "test phone")
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {secret}")
    return client


def join(owner: Member, user: User, role: str) -> Member:
    with services.writing(owner, "own") as writer:
        _, secret = services.invite(writer, role)
    return services.accept_invitation(user, secret)


def add_item(member: Member, text: str = "Milk", **values: Any) -> Item:
    with services.writing(member) as writer:
        return services.create_item(writer, text=text, **values)[0]


def add_list(member: Member, title: str = "Pharmacy", **values: Any) -> ShoppingList:
    with services.writing(member) as writer:
        return services.create_list(writer, title=title, **values)[0]


@pytest.fixture(autouse=True)
def fast_passwords(settings: Any) -> None:
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def home(db: None) -> SimpleNamespace:
    """A household with someone in each role, and another one next door."""
    ana, luis, eva, zoe = (make_user(name) for name in ("ana", "luis", "eva", "zoe"))
    owner = services.create_household(ana, "Home")
    neighbour = services.create_household(zoe, "Next door")
    space = SimpleNamespace(
        household=owner.household,
        url=f"/api/v1/households/{owner.household_id}",
        owner=owner,
        member=join(owner, luis, Role.MEMBER),
        viewer=join(owner, eva, Role.VIEWER),
        neighbour=neighbour,
        neighbour_url=f"/api/v1/households/{neighbour.household_id}",
        ana=api_client(ana),
        luis=api_client(luis),
        eva=api_client(eva),
        zoe=api_client(zoe),
    )
    owner.household.refresh_from_db()
    return space


class Device:
    """An app that works offline: it keeps a copy, a queue of changes and a cursor. It follows the
    rules of docs/api.md, so it is also the reference for writing a real one."""

    def __init__(self, client: APIClient, url: str) -> None:
        self.client, self.url = client, f"{url}/sync"
        self.id = str(uuid4())
        self.cursor = ""
        self.copy: dict[str, dict[str, Any]] = {}
        self.queue: list[dict[str, Any]] = []
        self.answers: dict[str, dict[str, Any]] = {}

    def do(self, type: str, target: str, **data: Any) -> dict[str, Any]:
        known = self.copy.get(target)
        operation = {
            "id": str(uuid4()),
            "type": type,
            "target": target,
            "at": "2026-01-02T03:04:05Z",
            "base_version": known["version"] if known else 0,
            "cursor": self.cursor,
            "data": data,
        }
        self.queue.append(operation)
        return operation

    def push(self, lose_answer: bool = False) -> list[dict[str, Any]]:
        if not self.queue:
            return []
        body = {"device": self.id, "operations": self.queue}
        response = self.client.post(self.url, body)
        assert response.status_code == 200, response.content
        if lose_answer:
            return []
        results: list[dict[str, Any]] = json.loads(response.content)["results"]
        self.answers |= {result["id"]: result for result in results}
        self.queue = []
        return results

    def pull(self, limit: int = 200) -> None:
        more = True
        while more:
            response = self.client.get(self.url, {"cursor": self.cursor, "limit": str(limit)})
            if response.status_code == 410:
                self.copy, self.cursor = {}, ""
                continue
            assert response.status_code == 200, response.content
            page = json.loads(response.content)
            for change in page["changes"]:
                if change["deleted"]:
                    self.copy.pop(change["id"], None)
                else:
                    self.copy[change["id"]] = change[change["type"]] | {"type": change["type"]}
            self.cursor, more = page["cursor"], page["has_more"]

    def sync(self) -> list[dict[str, Any]]:
        results = self.push()
        self.pull()
        return results

    def texts(self) -> set[str]:
        return {row["text"] for row in self.copy.values() if row["type"] == "item"}


@pytest.fixture
def phones(home: SimpleNamespace) -> tuple[Device, Device]:
    return Device(home.ana, home.url), Device(home.luis, home.url)
