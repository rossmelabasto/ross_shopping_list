# ross_shopping_list

Shopping lists for the people you live with. Each thing goes from "to buy" to "to deliver" to "done", and it is written down who did each step. You host it, and several households can share one server without seeing each other.

A Django API with a web client, made for two hard cases: phones that lose signal inside the supermarket, and people who want large letters and one button.

![The list on a phone, in the dark and light themes](docs/images/phone.png)

## Try it

You need Docker.

```bash
docker compose up --build --detach
docker compose exec app python manage.py seed_demo --password=choose-one
```

Open http://127.0.0.1:18080 and sign in as `marta`. The household and its people are made up. The web is in English and Spanish, following the browser.

## How it works

- **Offline changes are not lost or repeated.** A device sends its queue of changes, each with its own id. If the answer is lost, it sends them again and gets the same answers, without applying them twice.
- **Conflicts are decided field by field.** If one person renames an item while another marks it as important, both changes stay. If both rename it, the first stays, the second is told, and the name that lost is kept in the history.
- **Buying always counts.** It says what happened in the real world, so it merges even if it arrives hours late.
- **A device never skips a change.** Changes are numbered under a lock, in the order in which they become visible. Comparing timestamps would miss a transaction that started first and finished last.
- **A household is a closed door.** Outsiders get the same 404 as for one that does not exist. Tests walk every address that has a household in it, so a new endpoint is checked without remembering to.
- **Accounts are optional.** Things can be assigned to someone who never signs in, and that person can get an account later with an invitation.

[Architecture](docs/architecture.md) has the decisions and their costs. [API](docs/api.md) has the conflict rules, and [openapi.yaml](docs/openapi.yaml) the reference.

## Work on it

You need [uv](https://docs.astral.sh/uv/) and Docker.

```bash
uv sync
docker compose up --detach db
export DEBUG=true DATABASE_URL=postgresql://shopping:local@127.0.0.1:15433/shopping
uv run python manage.py migrate
uv run python manage.py runserver
```

Django 6.1, Django REST Framework, PostgreSQL 17, htmx. Checked with ruff, mypy in strict mode and pytest.

## Tests

```bash
uv run pytest                                  # needs the database
uv sync --group e2e && uv run playwright install chromium
uv run pytest -m e2e                           # two people in a real browser
```

- **Random phones.** Hypothesis invents up to 30 steps for two phones: changes with and without signal, lost answers, pages cut anywhere. In the end both must have what the server has, and every change must have exactly one answer.
- **Real concurrency.** Threads with their own connections to PostgreSQL retry, edit, leave and accept invitations at the same moment.
- **Permissions.** Every endpoint with every role, and every address with ids from another household.
- **Constant queries.** The same limit of queries with 2 rows and with 40.

The tests were checked by breaking the code on purpose, including the lock, the operation ids, the conflict rules and the household filters. That found a weak one: the test of the concurrent reader passed without the upper bound it was meant to protect, until it cut the page at every possible place.

## Measured

One container on a laptop (Core Ultra 7 255HX, PostgreSQL in another container, a busy machine), six devices for 10 seconds, each one sending a change, pulling and listing in a loop. It says that the design is not slow for a family, and nothing about capacity.

| p50 / p95, ms | Six households | Six devices in one household |
| --- | --- | --- |
| Send a change | 29 / 50 | 50 / 84 |
| Pull changes | 16 / 31 | 21 / 34 |
| List what is left to buy | 15 / 29 | 16 / 30 |

The second column shows the price of the lock: writes in one household wait for each other. The container used 98 MiB, and the image is 295 MB.

## Run it on a server

[docs/operations.md](docs/operations.md) is the contract: configuration, probes, metrics, migrations, rolling deploys and backups. In short, put it behind a proxy with TLS, set `SECRET_KEY`, `DATABASE_URL` and `ALLOWED_HOSTS`, and run `migrate` before each new version.

By default the pages load the color tokens from brand.rossmel.com. Set `BRAND_CSS_URL` to an empty value to load nothing from outside: the same colors are included.

## Moving from the previous app

This project replaces the server of a private app, written for one family with their names in the code. `import_sqlite` copies its database to a household:

```bash
uv run python manage.py import_sqlite old.db --household ID --member old_name=Name
```

It opens the old database in read-only mode, then reads everything back and compares it. It can be repeated: what nobody has changed here follows the old app, and the rest is left alone. It has been tested with synthetic databases with the same schema, not with real data.

## Known limits

- There is no mobile app for this API yet. The web needs a connection.
- Changes by other people appear on the web within 20 seconds, not at once.
- There is no email, so an administrator resets forgotten passwords.
- Writes in one household wait for each other. It is made for families, not for hundreds of people editing one list.

Built by [Rossmel Abasto](https://portfolio.rossmel.com) with Claude Code. MIT license.
