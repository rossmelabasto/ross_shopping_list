# API

Everything is under `/api/v1`. The full reference is [openapi.yaml](openapi.yaml), also served at `/api/v1/openapi`. This page has what a schema cannot say.

The schema is generated from the code and a test compares them. After changing an endpoint:

```bash
uv run python manage.py spectacular --validate --fail-on-warn --file docs/openapi.yaml
```

## Signing in

Apps send `Authorization: Bearer rsl_…`. They get the token once, from `POST /auth/tokens` with a username, a password and the name of the device. Only its hash is stored. Signing out of a device deletes its token, and changing the password on the web deletes all of them.

The web uses a session cookie, which also works on the API with the CSRF token.

## Households

Everything that belongs to a household is under `/households/{household_id}/`. For someone who is not in it, the answer is the same 404 as for a household that does not exist.

| Role     | Look | Change lists and items | People, invitations, name, deletion |
| -------- | ---- | ---------------------- | ----------------------------------- |
| `owner`  | yes  | yes                    | yes                                 |
| `member` | yes  | yes                    | their own name and color, and leave |
| `viewer` | yes  | no                     | their own name and color, and leave |

A member can exist without an account, so that things can be assigned to them or marked as bought by them (`by`). An invitation with `member` gives that person an account and keeps their history.

## Retries

Choose the `id` of a new list or item yourself (a random UUID). If the answer is lost, send the same request again: the first one gets 201, and the next ones 200 with what already exists.

## Versions

Every list, item and member has a `version`, also sent as `ETag`. `PATCH` and `DELETE` on lists and items, and `PATCH` on members, need `If-Match`:

| `If-Match`        | Answer                                            |
| ----------------- | ------------------------------------------------- |
| missing           | 428                                               |
| an older version  | 412, nothing changes                              |
| the current one   | the change is applied, with the new `ETag`        |
| `*`               | the change is applied to whatever version it has  |

What was deleted answers 410.

## Pages and errors

Collections answer `{ next, previous, results }`. `next` is the address of the next page, or null. `limit` goes up to 200.

Errors are problem documents (RFC 9457, `application/problem+json`). `code` is stable and meant for programs, `detail` is for people and is translated.

```json
{
  "type": "about:blank",
  "title": "Bad Request",
  "status": 400,
  "code": "invalid",
  "detail": "The request is not valid.",
  "errors": [{ "field": "text", "detail": "This field is required." }]
}
```

Unknown fields are errors. Too many attempts to sign in answer 429 with `Retry-After`.

## Sync

For apps that must work offline. The device keeps a copy of the household, a queue of its own changes and a cursor.

1. **Send** the queue with `POST …/sync`. Remove from it what got an answer.
2. **Read** with `GET …/sync?cursor=…` and apply every change, in order, until `has_more` is false. Save the new cursor together with the changes. While `has_more` is true, an item can mention a list that comes later.

If the answer to 1 is lost, send the same operations again with the same ids. The server repeats the answers, not the changes.

### Operations

```json
{
  "device": "7f6c1f0e-…",
  "operations": [
    {
      "id": "b1c0…",
      "type": "item.update",
      "target": "4a7e…",
      "at": "2026-12-24T14:03:00Z",
      "base_version": 3,
      "data": { "state": "bought" }
    }
  ]
}
```

- `type` is `item.create`, `item.update`, `item.delete`, `list.create`, `list.update` or `list.delete`. `target` is the id of the thing, chosen by the device when creating it.
- `base_version` is the version the device last received from the server, or 0 if it never did. The device does not count its own pending changes.
- `cursor` is for `list.delete`: the cursor the device had when the person deleted the list.
- `at` is when it happened. A time in the future is replaced by the current time.
- `device` is random, created when the app is installed.

Up to 100 operations per request, applied in order. Each one succeeds or fails on its own:

| `status`    | Meaning                                                                             |
| ----------- | ----------------------------------------------------------------------------------- |
| `applied`   | Done.                                                                               |
| `unchanged` | It was already so.                                                                  |
| `conflict`  | The fields in `conflicts` keep the value someone else gave them. The rest was done. |
| `rejected`  | Not done. `code` and `detail` say why.                                              |

A malformed operation (without an id, for example) is an error of the whole request, because there is nothing to answer it by.

### Conflict rules

1. **Each field is on its own.** One person renames the item and another marks it as important: both changes stay.
2. **Same field, the first to arrive stays.** The second is told, and the value that was not applied is kept in the history.
3. **Buying and delivering always count.** They say what happened, so they never conflict, whatever version the device had. The first buyer stays. If someone else also bought it, the history says so. A late "bought" does not undo a "delivered".
4. **Putting back on the list needs the latest state.** If someone bought or delivered it meanwhile, it is a conflict.
5. **Deleting needs to have seen the latest changes.** If someone else changed it meanwhile, it is a conflict and it stays.
6. **Changing something deleted is rejected** with the code `deleted`. The app can offer to add it again.
7. **A new item outlives its list.** If the list was deleted meanwhile, the item is created outside of any list. If the list is deleted by a device that had not seen the item, the item is kept, also outside.
8. **A device does not conflict with itself.** Several changes made offline to the same field are applied in order.

### Old devices

Deleted things are erased for good after 90 days. A device that was away for longer gets 410 with the code `cursor_expired`: it must send its queue, forget its copy and read everything without a cursor. The same happens after the server goes back to a backup, if the cursor is ahead of it.
