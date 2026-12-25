"""The web, without a browser: it also has to work without JavaScript."""

import re

import pytest
from django.conf import settings as current
from django.test import Client
from django.utils.translation import gettext, override

from accounts.models import ApiToken, User
from shopping import services
from shopping.models import Item, Role, State
from tests.conftest import add_item, add_list


def browser(member) -> Client:
    client = Client()
    client.force_login(member.user)
    return client


@pytest.fixture
def ana(home) -> Client:
    return browser(home.owner)


@pytest.fixture
def board(home) -> str:
    return f"/h/{home.household.pk}"


def test_buying_and_delivering(home, ana, board):
    page = ana.post(f"{board}/items", {"text": "Milk"}, follow=True)
    assert "Added: Milk" in page.content.decode()
    item = Item.objects.get()
    url = f"{board}/items/{item.pk}/state"
    page = ana.post(url, {"state": "bought", "version": 1}, follow=True).content.decode()
    assert "Bought: Milk" in page
    assert "Undo" in page
    ana.post(url, {"state": "delivered", "version": 2})
    page = ana.get(f"{board}?tab=delivered").content.decode()
    assert "ana bought and delivered it" in page
    ana.post(url, {"state": "pending"})
    item.refresh_from_db()
    assert (item.state, item.bought_by) == (State.PENDING, None)


def test_htmx_gets_only_the_board(home, ana, board):
    add_item(home.owner, "Milk")
    home.household.refresh_from_db()
    part = ana.get(board, HTTP_HX_REQUEST="true").content.decode()
    assert "Milk" in part
    assert "<html" not in part
    assert 'hx-swap-oob="true"' in part
    same = ana.get(board, {"seq": home.household.seq}, HTTP_HX_REQUEST="true")
    assert same.status_code == 204


def test_a_changed_item_does_not_go_back(home, ana, board):
    item = add_item(home.owner)
    with services.writing(home.owner) as writer:
        services.update_entry(writer, item, {"state": "delivered"})
    page = ana.post(
        f"{board}/items/{item.pk}/state", {"state": "pending", "version": 1}, follow=True
    )
    assert "Someone changed it first" in page.content.decode()
    item.refresh_from_db()
    assert item.state == State.DELIVERED


def test_editing_at_the_same_time_keeps_both_changes(home, ana, board):
    item = add_item(home.owner, "Milk")
    with services.writing(home.member) as writer:
        services.update_entry(writer, item, {"important": True})
    form = {"text": "Oat milk", "list": "", "version": 1}
    page = ana.post(f"{board}/items/{item.pk}", form, follow=True).content.decode()
    item.refresh_from_db()
    assert (item.text, item.important) == ("Oat milk", True)
    assert "their version was kept" in page


def test_a_list_with_several_things(home, ana, board):
    form = {
        "title": "Pharmacy",
        "items": "Aspirin\n\n  Bandages  \n",
        "assignees": [str(home.member.pk)],
    }
    page = ana.post(f"{board}/lists", form, follow=True).content.decode()
    assert "To deliver: 0. Done: 0. Total: 2." in page
    assert {str(i.assignees.get()) for i in Item.objects.all()} == {"luis"}
    row = Item.objects.all()[0].list
    assert row
    ana.post(f"{board}/lists/{row.pk}/delete")
    assert not Item.objects.alive().exists()


def test_showing_what_is_for_one_person(home, ana, board):
    add_item(home.owner, "For Luis", assignees=[home.member.pk])
    add_item(home.owner, "For Eva", assignees=[home.viewer.pk])
    add_item(home.owner, "For anyone")
    page = ana.get(board, {"who": str(home.member.pk)}).content.decode()
    assert "For Luis" in page
    assert "For anyone" in page
    assert "For Eva</a>" not in page


def test_viewers_have_no_buttons_and_no_way_around(home, board):
    item = add_item(home.owner)
    eva = browser(home.viewer)
    page = eva.get(board).content.decode()
    assert "Milk" in page
    assert 'method="post"' not in page
    eva.post(f"{board}/items/{item.pk}/state", {"state": "bought", "version": 1})
    eva.post(f"{board}/items", {"text": "Beer"})
    eva.post(f"{board}/people/invite", {"role": "owner"})
    item.refresh_from_db()
    assert item.state == State.PENDING
    assert Item.objects.count() == 1


def test_joining_with_a_link_and_a_new_account(home, ana, board):
    page = ana.post(f"{board}/people/invite", {"role": "member"}, follow=True).content.decode()
    link = re.search(r"http://testserver(/invite/[\w-]+)", page)
    assert link
    assert link[1] not in ana.get(f"{board}/people").content.decode()  # only once

    guest = Client()
    page = guest.get(link[1]).content.decode()
    signup = re.search(r'href="(/signup\?invitation=[\w-]+)"', page)
    assert signup
    form = {
        "first_name": "Nora",
        "username": "nora",
        "password1": "a-long-password-9",
        "password2": "a-long-password-9",
    }
    page = guest.post(signup[1], form, follow=True)
    assert page.redirect_chain[-1][0] == board
    member = User.objects.get(username="nora").memberships.get()
    assert (member.name, member.role) == ("Nora", Role.MEMBER)
    assert Client().get(link[1]).status_code == 410


def test_signing_up_needs_an_invitation_unless_it_is_open(db, client, settings):
    assert client.get("/signup").status_code == 403
    assert client.get("/signup?invitation=made-up").status_code == 403
    settings.SIGNUP_OPEN = True
    assert client.get("/signup").status_code == 200


def test_signing_in_is_limited_on_the_web_too(home, client):
    for _ in range(10):
        client.post("/login", {"username": "ana", "password": "guess"})
    response = client.post("/login", {"username": "ana", "password": "ana-has-a-long-password"})
    assert response.status_code == 429


def test_the_admin_uses_the_same_sign_in(home, ana, admin_client):
    anonymous = Client().get("/admin/", follow=True)
    assert anonymous.redirect_chain[-1][0] == "/login?next=/admin/"
    assert ana.get("/admin/", follow=True).status_code == 404
    item = add_item(home.owner)
    for path in ("", "accounts/user/", "shopping/household/", f"shopping/item/{item.pk}/change/"):
        assert admin_client.get(f"/admin/{path}").status_code == 200, path


def test_signing_in_does_not_redirect_to_other_sites(home, client):
    form = {"username": "ana", "password": "ana-has-a-long-password", "next": "https://evil.test"}
    assert client.post("/login", form).url == "/"


def test_changing_the_password_signs_out_the_apps(home, ana):
    form = {
        "old_password": "ana-has-a-long-password",
        "new_password1": "another-long-password-1",
        "new_password2": "another-long-password-1",
    }
    assert ana.post("/settings/password", form).url == "/settings"
    assert not ApiToken.objects.filter(user__username="ana").exists()
    assert ana.get("/settings").status_code == 200


def test_the_board_speaks_spanish(home, ana, board):
    add_item(home.owner)
    page = ana.get(board, HTTP_ACCEPT_LANGUAGE="es-BO").content.decode()
    assert '<html lang="es"' in page
    assert "¿Qué hace falta?" in page


def test_text_written_by_people_is_escaped(home, ana, board):
    add_item(home.owner, "<script>alert(1)</script>", list=add_list(home.owner, "<b>x").pk)
    page = ana.get(board).content.decode()
    assert "<script>alert" not in page
    assert "<b>x" not in page


@pytest.mark.parametrize("size", [2, 40])
def test_the_number_of_queries_does_not_grow(home, ana, board, django_assert_max_num_queries, size):
    for number in range(size):
        row = add_list(home.owner)
        add_item(home.owner, f"Thing {number}", list=row.pk, assignees=[home.member.pk])
    with django_assert_max_num_queries(10):
        ana.get(board)


def test_every_page_opens(home, ana, board):
    item = add_item(home.owner, list=add_list(home.owner).pk)
    paths = ["", "/history", "/people", "/lists", f"/items/{item.pk}", f"/lists/{item.list_id}"]
    urls = [*(board + path for path in paths), "/settings", "/settings/password", "/households/new"]
    for url in (*urls, "/?all"):
        assert ana.get(url).status_code == 200, url
    assert ana.get("/nothing").status_code == 404


def test_nothing_is_left_without_translating():
    source = (current.BASE_DIR / "locale/es/LC_MESSAGES/django.po").read_text()
    entries = dict(re.findall(r'^msgid "(.+)"\nmsgstr "(.*)"$', source, re.MULTILINE))
    assert len(entries) > 100
    with override("es"):
        assert {
            key for key, value in entries.items() if gettext(key) != value or not value
        } == set()
