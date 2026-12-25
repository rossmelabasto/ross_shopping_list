"""The main flow, in a real browser with two people at once.

It uses the Chromium that Playwright installs, or the one in CHROMIUM_PATH."""

import os
from collections.abc import Iterator
from typing import Any

import pytest

playwright = pytest.importorskip("playwright.sync_api", reason="needs the e2e dependencies")

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]
PASSWORD = "a-made-up-password-7"


@pytest.fixture
def browser(monkeypatch) -> Iterator[Any]:
    # Playwright runs an event loop in this thread, and Django refuses to query inside one.
    monkeypatch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    with playwright.sync_playwright() as engine:
        browser = engine.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        yield browser
        browser.close()


def open_page(browser, problems: list[str]):
    page = browser.new_context(viewport={"width": 360, "height": 740}, locale="en").new_page()
    page.set_default_timeout(10_000)
    # Includes anything the Content Security Policy blocks.
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda error: problems.append(str(error)))
    return page


def sign_up(page, name: str) -> None:
    page.get_by_label("Your name").fill(name)
    page.get_by_label("Username").fill(name.lower())
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_label("Password confirmation").fill(PASSWORD)
    page.get_by_role("button", name="Create the account").click()


def test_two_people_share_the_shopping(live_server, browser, settings):
    settings.SIGNUP_OPEN = True
    settings.BRAND_CSS_URL = ""
    expect = playwright.expect
    problems: list[str] = []
    ana, luis = open_page(browser, problems), open_page(browser, problems)

    ana.goto(f"{live_server.url}/signup")
    sign_up(ana, "Ana")
    ana.get_by_label("Name of the household").fill("Home")
    ana.get_by_role("button", name="Create it").click()

    # Two things in a row, without touching the field again.
    field = ana.get_by_label("What do we need?")
    field.fill("Milk")
    field.press("Enter")
    expect(ana.get_by_role("status")).to_contain_text("Added: Milk")
    expect(field).to_have_value("")
    expect(field).to_be_focused()
    ana.keyboard.type("Bread")
    ana.keyboard.press("Enter")
    expect(ana.get_by_role("link", name="Bread")).to_be_visible()

    ana.get_by_role("link", name="People").click()
    ana.get_by_role("button", name="Create a link").click()
    link = ana.get_by_label("Send this link").input_value()

    luis.goto(link)
    luis.get_by_role("link", name="Create an account").click()
    sign_up(luis, "Luis")
    luis.get_by_role("button", name="Bought: Milk").click()
    expect(luis.get_by_role("status")).to_contain_text("Bought: Milk")
    expect(luis.get_by_role("link", name="Milk")).to_have_count(0)
    luis.get_by_role("button", name="Undo").click()
    expect(luis.get_by_role("button", name="Bought: Milk")).to_be_visible()
    luis.get_by_role("button", name="Bought: Milk").click()

    ana.get_by_role("link", name="Shopping").click()
    ana.get_by_role("link", name="To deliver 1").click()
    expect(ana.get_by_text("Luis bought it")).to_be_visible()
    ana.get_by_role("button", name="Delivered: Milk").click()
    ana.get_by_role("link", name="Done 1").click()
    expect(ana.get_by_text("Luis bought it, Ana delivered it")).to_be_visible()

    assert problems == []
