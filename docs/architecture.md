# Architecture

A Django monolith with one database. The API, the web and the commands are thin: all of them change data through the same functions.

```mermaid
flowchart LR
  phone([App, often offline]) -->|/api/v1, token| api[shopping/api]
  browser([Browser]) -->|HTML, session| web[web]
  old[(SQLite of the old app)] --> legacy[shopping/legacy]
  api --> services[shopping/services]
  api --> sync[shopping/sync]
  sync --> services
  web --> services
  legacy --> services
  services --> db[(PostgreSQL)]
```

| Part          | What it has                                                                        |
| ------------- | ---------------------------------------------------------------------------------- |
| `accounts/`   | Users, app tokens, rate limits                                                     |
| `shopping/`   | The domain: `models`, `services` (every write), `sync`, `legacy` (the importer)    |
| `shopping/api/` | REST: serializers, views, problem documents                                      |
| `web/`        | Pages with templates and htmx                                                      |
| `ops/`        | Probes, metrics, logs                                                              |
| `config/`     | Settings from environment variables                                                |

## Rules that must hold

1. **Nobody reaches a household they are not in.** Every address with a household passes through `services.membership` before running anything, and ids sent by clients become rows only through `find`, `find_members` and `find_open_list`, which filter by household. The tests walk the list of routes, so a new endpoint is checked without remembering to. If the code failed, a foreign key of two columns still stops an item from being in the list of another household.
2. **One writer per household at a time.** `services.writing` locks the row of the household, checks the role again and opens the transaction.
3. **Changes are numbered in the order in which they become visible.** Under that lock, each changed row takes the next `seq` of its household.
4. **A change that was accepted is applied once and answered always.** Operations are stored with their answer, in the same transaction.

## Decisions

### A counter and a lock instead of timestamps

The usual way to ask "what changed since last time" is to compare `updated_at`. It loses changes: a transaction that started first can commit last, with an earlier time than the one a device already saved. A PostgreSQL sequence has the same problem.

Here the number is taken while holding the lock of the household, which is released when the transaction commits. If a device has read up to 41, every change up to 41 was already visible.

The cost is that two people in the same household cannot write in the same instant. Each waits for a few milliseconds, and different households do not wait for each other.

### Conflicts by field instead of the last one wins

"Last one wins" for the whole row would throw away a rename because someone else marked the item as important. Each row keeps, for each field, the version that last changed it and which device did (`clock`). A change conflicts only if someone else changed that same field after the version its author was looking at.

Buying is different from renaming: it is a fact, not an opinion. That is why progress always merges and going back does not. The rules are in [api.md](api.md#conflict-rules).

CRDTs would allow devices to synchronize without a server. There is a server here, and its order is enough.

### Two ways to write

`PATCH` with `If-Match` is for clients with a connection: if the version is not the current one, they get 412 and decide. `POST /sync` is for changes that already happened, sometimes hours ago, where nobody is looking at the screen to decide. Both use `services.update_entry`.

### Templates and htmx instead of a second React app

The web is forms and lists. Django renders them, checks permissions and translates them in one place, and htmx replaces the board without reloading the page. Without JavaScript, the same forms work with redirects. The Content Security Policy allows no inline script or style.

What is lost: the web does not work offline. The sync API is for apps that need it.

### Members are not users

A member belongs to a household and may have a user. That allows assigning things to someone who will never sign in, and lets history survive when an account is deleted.

### PostgreSQL for the rate limits

They need a counter that all replicas share. One atomic `INSERT … ON CONFLICT` does it, and signing in is rare enough. With Redis there would be one more service to run.

### Hashes for tokens

App tokens and invitations are 32 and 24 random bytes. A fast hash (SHA-256) is enough for them, unlike for passwords, because they cannot be guessed. A copy of the database does not let anyone in.

## Limits

- Writes in one household go one after another. This is meant for families, not for a list that hundreds of people edit at once.
- The rate limit uses fixed windows, so someone can do up to twice the limit around the change of window. It also lets a stranger block sign-ins for a username they know, for up to 15 minutes. Devices that are already signed in are not affected.
- The web asks for changes every 20 seconds. There is no push.
- There is no email: a forgotten password is reset by an administrator in `/admin/`.
- If the only owner deletes their account, the household is left without an owner, and an administrator has to fix it in the database.
- The Android app that this project comes from speaks its old API. It would need a new client to use this server.
- An id that is already used in another household answers 409, which confirms that it exists. The ids are random UUIDs, so they cannot be found by trying.
