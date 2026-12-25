"""What every client can count on: retries, versions, pages, errors, tokens and limits."""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.test import Client
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import limits
from accounts.models import ApiToken, User
from shopping.models import Invitation, Item, Member
from tests.conftest import add_item, add_list, make_user


def test_the_life_of_an_item(home):
    created = home.ana.post(
        f"{home.url}/items", {"text": "  Milk \n 2 L ", "assignees": [str(home.member.pk)]}
    )
    assert created.status_code == 201
    item = created.json()
    assert (item["text"], item["state"], item["version"]) == ("Milk 2 L", "pending", 1)

    url = f"{home.url}/items/{item['id']}"
    bought = home.luis.patch(url, {"state": "bought"}, HTTP_IF_MATCH=created["ETag"])
    assert bought.json()["bought_by"] == str(home.member.pk)
    done = home.ana.patch(url, {"state": "delivered"}, HTTP_IF_MATCH=bought["ETag"]).json()
    assert (done["bought_by"], done["delivered_by"]) == (str(home.member.pk), str(home.owner.pk))

    assert home.ana.delete(url, HTTP_IF_MATCH='"3"').status_code == 204
    assert home.ana.delete(url, HTTP_IF_MATCH='"3"').status_code == 204  # repeating is harmless
    gone = home.ana.get(url)
    assert (gone.status_code, gone.json()["code"]) == (410, "deleted")


def test_buying_for_someone_without_an_account(home):
    grandma = home.ana.post(f"{home.url}/members", {"name": "Grandma"}).json()
    item = add_item(home.owner)
    body = {"state": "bought", "by": grandma["id"]}
    response = home.luis.patch(f"{home.url}/items/{item.pk}", body, HTTP_IF_MATCH="*")
    assert response.json()["bought_by"] == grandma["id"]
    event = home.ana.get(f"{home.url}/history").json()["results"][0]
    assert (event["actor"], event["detail"]) == (grandma["id"], {"recorded_by": "luis"})


@pytest.mark.parametrize("kind", ["items", "lists"])
def test_a_retry_with_the_same_id_does_not_duplicate(home, kind):
    body = {"id": str(uuid4()), {"items": "text", "lists": "title"}[kind]: "Milk"}
    answers = [home.ana.post(f"{home.url}/{kind}", body) for _ in range(3)]
    assert [a.status_code for a in answers] == [201, 200, 200]
    assert answers[0].json() == answers[2].json()
    assert len(home.ana.get(f"{home.url}/{kind}").json()["results"]) == 1


def test_versions(home):
    url = f"{home.url}/items/{add_item(home.owner).pk}"
    etag = home.ana.get(url)["ETag"]
    assert home.ana.patch(url, {"text": "a"}, HTTP_IF_MATCH=etag).status_code == 200

    stale = home.luis.patch(url, {"text": "b"}, HTTP_IF_MATCH=etag)
    assert (stale.status_code, stale.json()["code"]) == (412, "stale_version")
    assert home.luis.delete(url, HTTP_IF_MATCH=etag).status_code == 412
    assert home.luis.patch(url, {"text": "b"}, HTTP_IF_MATCH="garbage").status_code == 412
    missing = home.luis.patch(url, {"text": "b"})
    assert (missing.status_code, missing.json()["code"]) == (428, "precondition_required")
    # A proxy that compresses weakens the ETag. It is still the same version.
    assert home.luis.patch(url, {"text": "b"}, HTTP_IF_MATCH='W/"2"').status_code == 200
    unchanged = home.luis.patch(url, {"text": "b"}, HTTP_IF_MATCH='"3"')
    assert unchanged["ETag"] == '"3"'


def test_items_of_a_list_take_its_people(home):
    row = add_list(home.owner, assignees=[home.member.pk])
    url = f"{home.url}/items"
    taken = home.ana.post(url, {"text": "Bandages", "list": str(row.pk)}).json()
    assert taken["assignees"] == [str(home.member.pk)]
    nobody = home.ana.post(url, {"text": "x", "list": str(row.pk), "assignees": []}).json()
    assert nobody["assignees"] == []


def test_filters(home):
    row = add_list(home.owner)
    add_item(home.owner, "in the list", list=row.pk)
    mine = add_item(home.owner, "mine", assignees=[home.owner.pk])
    home.ana.patch(f"{home.url}/items/{mine.pk}", {"state": "bought"}, HTTP_IF_MATCH="*")

    def texts(**query: str) -> list[str]:
        found = home.ana.get(f"{home.url}/items", query).json()["results"]
        return [item["text"] for item in found]

    assert texts() == ["in the list", "mine"]
    assert texts(state="bought") == ["mine"]
    assert texts(list=str(row.pk)) == ["in the list"]
    assert texts(loose="true") == ["mine"]
    assert texts(assignee=str(home.owner.pk)) == ["mine"]
    assert home.ana.get(f"{home.url}/items", {"state": "eaten"}).status_code == 400


def test_pages_do_not_repeat_or_skip_when_something_is_added(home):
    for number in range(5):
        add_item(home.owner, f"Thing {number}")
    page = home.ana.get(f"{home.url}/items", {"limit": "2"}).json()
    seen = [item["text"] for item in page["results"]]
    add_item(home.owner, "Thing 5")
    while page["next"]:
        page = home.ana.get(page["next"]).json()
        seen += [item["text"] for item in page["results"]]
    assert seen == [f"Thing {number}" for number in range(6)]


@pytest.mark.parametrize("size", [2, 40])
@pytest.mark.parametrize(
    ("path", "most"), [("items", 4), ("lists", 4), ("sync", 8), ("history", 3), ("members", 3)]
)
def test_the_number_of_queries_does_not_grow(home, django_assert_max_num_queries, size, path, most):
    people = [home.owner.pk, home.member.pk]
    for number in range(size):
        row = add_list(home.owner, assignees=people)
        add_item(home.owner, f"Thing {number}", list=row.pk, assignees=people)
    home.ana.get("/api/v1/me")  # the first use of a token writes when it was used
    with django_assert_max_num_queries(most + 1):
        assert home.ana.get(f"{home.url}/{path}").status_code == 200


def test_errors_are_problem_documents(home, client):
    invalid = home.ana.post(f"{home.url}/items", {"texto": "Milk", "assignees": ["x"]})
    assert invalid["Content-Type"] == "application/problem+json"
    body = invalid.json()
    assert (body["status"], body["code"], body["title"]) == (400, "invalid", "Bad Request")
    assert {error["field"] for error in body["errors"]} == {"text", "assignees.0"}
    typo = home.ana.post(f"{home.url}/items", {"text": "Milk", "importante": True}).json()
    assert typo["errors"] == [{"field": "importante", "detail": "Unknown field."}]
    assert client.get("/api/v1/nothing").json()["code"] == "not_found"
    assert home.ana.put(f"{home.url}/items", {}).json()["code"] == "method_not_allowed"
    broken = home.ana.post(f"{home.url}/items", "{", content_type="application/json").json()
    assert broken["code"] == "parse_error"


def test_an_unexpected_failure_says_nothing_about_the_inside(home, monkeypatch):
    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("password=hunter2")

    monkeypatch.setattr("shopping.services.create_item", fail)
    client = home.ana
    client.raise_request_exception = False
    response = client.post(f"{home.url}/items", {"text": "x"})
    assert response.status_code == 500
    assert response.json()["code"] == "internal"
    assert "hunter2" not in response.content.decode()


# Accounts


def sign_in(username: str = "ana", password: str = "ana-has-a-long-password", **extra):
    body = {"username": username, "password": password, "device_name": "Phone"}
    return APIClient().post("/api/v1/auth/tokens", body, **extra)


def test_tokens_are_shown_once_stored_hashed_and_can_be_revoked(home):
    ApiToken.objects.all().delete()
    secret = sign_in().json()["token"]
    token = ApiToken.objects.get()
    assert secret not in token.token_hash

    app = APIClient()
    app.credentials(HTTP_AUTHORIZATION=f"Bearer {secret}")
    assert app.get("/api/v1/me").json()["username"] == "ana"
    (listed,) = app.get("/api/v1/auth/tokens").json()["results"]
    assert "token" not in listed
    token.refresh_from_db()
    assert token.last_used_at

    url = f"/api/v1/auth/tokens/{listed['id']}"
    assert home.luis.credentials() is None
    assert home.luis.delete(url).status_code == 401
    assert app.delete(url).status_code == 204
    assert app.get("/api/v1/me").status_code == 401


def test_nobody_revokes_the_tokens_of_others(home):
    token = ApiToken.objects.get(user__username="ana")
    assert home.luis.delete(f"/api/v1/auth/tokens/{token.pk}").status_code == 404


def test_a_disabled_account_is_out(home):
    User.objects.filter(username="ana").update(is_active=False)
    assert home.ana.get("/api/v1/me").status_code == 401
    assert sign_in().status_code == 401


def test_an_old_token_does_not_prevent_signing_in(home):
    assert sign_in(HTTP_AUTHORIZATION="Bearer old").status_code == 201


def test_guessing_a_password_is_slowed_down(home):
    codes = [sign_in(password=f"guess {n}").status_code for n in range(12)]
    assert codes == [401] * 10 + [429] * 2
    blocked = sign_in()
    assert blocked.status_code == 429
    assert 0 < int(blocked["Retry-After"]) <= 15 * 60
    assert sign_in("luis", "luis-has-a-long-password").status_code == 201


def test_trying_many_accounts_from_one_address_is_slowed_down(db):
    codes = [sign_in(f"user{n}", "guess").status_code for n in range(32)]
    assert codes == [401] * 30 + [429] * 2


def test_the_address_comes_from_the_trusted_proxies_only(rf, settings):
    request = rf.get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="6.6.6.6, 1.2.3.4")
    assert limits.client_address(request) == "10.0.0.1"
    settings.TRUSTED_PROXY_COUNT = 1
    assert limits.client_address(request) == "1.2.3.4"
    request.META["HTTP_X_FORWARDED_FOR"] = "2001:db8:1:2:aaaa::1"
    assert limits.client_address(request) == "2001:db8:1:2::/64"


def test_the_session_of_the_web_needs_the_csrf_token(home):
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(home.owner.user)
    assert browser.get("/api/v1/me").status_code == 200
    response = browser.post(f"{home.url}/items", {"text": "x"}, content_type="application/json")
    assert response.status_code == 403
    assert not Item.objects.exists()


# Invitations


def test_an_invitation_is_for_one_person(home):
    created = home.ana.post(f"{home.url}/invitations", {"role": "viewer"}).json()
    listed = home.ana.get(f"{home.url}/invitations").json()["results"]
    assert "token" not in listed[0]
    assert not Invitation.objects.filter(token_hash=created["token"]).exists()

    accept = "/api/v1/invitations/accept"
    joined = home.zoe.post(accept, {"token": created["token"]})
    assert (joined.json()["name"], joined.json()["role"]) == ("Home", "viewer")
    assert home.eva.post(accept, {"token": created["token"]}).status_code == 410


def test_expired_and_cancelled_invitations_do_not_work(home):
    accept = "/api/v1/invitations/accept"
    first = home.ana.post(f"{home.url}/invitations", {}).json()
    Invitation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert home.zoe.post(accept, {"token": first["token"]}).status_code == 410
    second = home.ana.post(f"{home.url}/invitations", {}).json()
    assert home.ana.delete(f"{home.url}/invitations/{second['id']}").status_code == 204
    assert home.zoe.post(accept, {"token": second["token"]}).status_code == 410


def test_someone_without_an_account_gets_one_and_keeps_their_things(home):
    grandma = home.ana.post(f"{home.url}/members", {"name": "Grandma"}).json()
    item = add_item(home.owner, assignees=[grandma["id"]])
    invitation = home.ana.post(f"{home.url}/invitations", {"member": grandma["id"]}).json()
    joined = home.zoe.post("/api/v1/invitations/accept", {"token": invitation["token"]}).json()
    assert joined["member_id"] == grandma["id"]
    seen = home.zoe.get(f"{home.url}/items/{item.pk}").json()
    assert seen["assignees"] == [grandma["id"]]
    again = home.ana.post(f"{home.url}/invitations", {"member": grandma["id"]})
    assert again.status_code == 400


def test_someone_who_comes_back_is_the_same_person(home):
    home.luis.delete(f"{home.url}/members/{home.member.pk}")
    token = home.ana.post(f"{home.url}/invitations", {}).json()["token"]
    back = home.luis.post("/api/v1/invitations/accept", {"token": token}).json()
    assert back["member_id"] == str(home.member.pk)
    assert Member.objects.filter(household=home.household).count() == 3


def test_deleting_a_household_deletes_everything_in_it(home):
    add_item(home.owner, list=add_list(home.owner).pk, assignees=[home.member.pk])
    keep = add_item(home.neighbour)
    assert home.ana.delete(home.url).status_code == 204
    assert list(Item.objects.all()) == [keep]
    assert User.objects.filter(username="luis").exists()


def test_deleting_an_account_keeps_the_history(home):
    item = add_item(home.member)
    make_user("extra")
    User.objects.get(username="luis").delete()
    item.refresh_from_db()
    assert item.created_by.name == "luis"
