import pytest

from shopping.models import Role
from tests.conftest import add_item, add_list

# What each role gets: owner, member, viewer.
MATRIX = [
    ("get", "", None, (200, 200, 200)),
    ("patch", "", {"name": "Casa"}, (200, 403, 403)),
    ("get", "/members", None, (200, 200, 200)),
    ("post", "/members", {"name": "Grandma"}, (201, 403, 403)),
    ("patch", "/members/{other}", {"name": "New"}, (200, 403, 403)),
    ("delete", "/members/{other}", None, (204, 403, 403)),
    ("patch", "/members/{self}", {"name": "New"}, (200, 200, 200)),
    ("patch", "/members/{self}", {"role": "owner"}, (200, 403, 403)),
    ("get", "/invitations", None, (200, 403, 403)),
    ("post", "/invitations", {}, (201, 403, 403)),
    ("get", "/lists", None, (200, 200, 200)),
    ("post", "/lists", {"title": "Market"}, (201, 201, 403)),
    ("get", "/lists/{list}", None, (200, 200, 200)),
    ("patch", "/lists/{list}", {"title": "Market"}, (200, 200, 403)),
    ("delete", "/lists/{list}", None, (204, 204, 403)),
    ("get", "/items", None, (200, 200, 200)),
    ("post", "/items", {"text": "Bread"}, (201, 201, 403)),
    ("get", "/items/{item}", None, (200, 200, 200)),
    ("patch", "/items/{item}", {"state": "bought"}, (200, 200, 403)),
    ("delete", "/items/{item}", None, (204, 204, 403)),
    ("get", "/history", None, (200, 200, 200)),
    ("get", "/sync", None, (200, 200, 200)),
    ("post", "/sync", {"device": "0" * 32, "operations": []}, (400, 400, 403)),
    ("delete", "", None, (204, 403, 403)),
]


@pytest.mark.parametrize("role", [0, 1, 2], ids=["owner", "member", "viewer"])
@pytest.mark.parametrize(("method", "path", "body", "expected"), MATRIX)
def test_roles(home, role, method, path, body, expected):
    client = (home.ana, home.luis, home.eva)[role]
    member = (home.owner, home.member, home.viewer)[role]
    other = home.viewer if role == 1 else home.member
    path = path.format(
        self=member.pk, other=other.pk, list=add_list(home.owner).pk, item=add_item(home.owner).pk
    )
    response = getattr(client, method)(home.url + path, body, HTTP_IF_MATCH="*")
    assert response.status_code == expected[role], response.content


def test_anonymous_gets_401(home, client):
    for path in ("/api/v1/me", "/api/v1/households", f"{home.url}/items"):
        response = client.get(path)
        assert response.status_code == 401
        assert response["WWW-Authenticate"] == "Bearer"
        assert response["Content-Type"] == "application/problem+json"


def test_viewers_and_members_can_leave(home):
    assert home.eva.delete(f"{home.url}/members/{home.viewer.pk}").status_code == 204
    assert home.luis.delete(f"{home.url}/members/{home.member.pk}").status_code == 204


def test_the_last_owner_stays(home):
    mine = f"{home.url}/members/{home.owner.pk}"
    for response in (
        home.ana.delete(mine),
        home.ana.patch(mine, {"role": "viewer"}, HTTP_IF_MATCH="*"),
    ):
        assert response.status_code == 409
        assert response.json()["code"] == "last_owner"

    other = f"{home.url}/members/{home.member.pk}"
    assert home.ana.patch(other, {"role": "owner"}, HTTP_IF_MATCH="*").status_code == 200
    assert home.ana.delete(mine).status_code == 204


def test_someone_without_an_account_cannot_be_the_only_owner(home):
    response = home.ana.post(f"{home.url}/members", {"name": "Grandma", "role": Role.OWNER})
    assert response.status_code == 400
