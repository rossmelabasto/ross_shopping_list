# Operations contract

What the container promises to whoever runs it, on Kubernetes or anywhere else. If the code and this page disagree, it is a bug.

## Image

- One image, three uses: serve the web and the API, run migrations, run the daily cleanup.
- Listens on port **8000**, plain HTTP. TLS ends at the proxy or ingress.
- Runs as uid and gid **10001**, needs no Linux capabilities, and works with a read-only root filesystem if `/tmp` is writable (an `emptyDir` is enough).
- Keeps no state on disk. Sessions, rate limits and everything else live in PostgreSQL, so any number of replicas can run without sticky sessions.
- Static files are inside the image and served by the app. No volume and no CDN are needed.

| Use       | Command                            | When                                      |
| --------- | ---------------------------------- | ----------------------------------------- |
| Serve     | the image's default command        | always, one or more replicas              |
| Migrate   | `python manage.py migrate --noinput` | once per release, before the new replicas |
| Clean up  | `python manage.py cleanup`         | daily, one at a time                      |

First administrator: `python manage.py createsuperuser`, interactive, or `createsuperuser --noinput` with `DJANGO_SUPERUSER_USERNAME`, `DJANGO_SUPERUSER_PASSWORD` and `DJANGO_SUPERUSER_EMAIL`.

## HTTP endpoints for the platform

| Path       | Meaning                                                                              | Answers                      |
| ---------- | ------------------------------------------------------------------------------------ | ---------------------------- |
| `/healthz` | The process can answer. It does not touch the database. Use it for liveness.          | 200                          |
| `/readyz`  | The database answers and every migration in this image is applied. Use for readiness. | 200, or 503 with the reason  |
| `/metrics` | Prometheus text format. Needs `Authorization: Bearer $METRICS_TOKEN`.                 | 200, 401, or 404 if disabled |

The three ignore `ALLOWED_HOSTS` and the redirect to HTTPS, so a kubelet can call them by pod IP over plain HTTP. Do not use `/readyz` for liveness: restarting the app does not fix a database.

`/metrics` is off (404) while `METRICS_TOKEN` is empty. With several replicas, scrape each pod, not the service: every process counts its own requests.

## Configuration

Only environment variables. The app refuses to start if a required one is missing.

| Variable                  | Required | Default                | Meaning                                                                                                     |
| ------------------------- | -------- | ---------------------- | ----------------------------------------------------------------------------------------------------------- |
| `DATABASE_URL`            | yes      |                        | `postgresql://user:password@host:5432/name`. Add `?sslmode=require` if the network is not yours. **Secret** |
| `SECRET_KEY`              | yes      |                        | At least 50 random characters. Changing it closes every session. **Secret**                                 |
| `ALLOWED_HOSTS`           | yes      |                        | Public host names, separated by commas                                                                      |
| `METRICS_TOKEN`           | no       | empty, metrics off     | Bearer token for `/metrics`. **Secret**                                                                     |
| `HTTPS`                   | no       | `true`                 | Secure cookies, HSTS, redirect to HTTPS and trust in `X-Forwarded-Proto`. `false` only for local use         |
| `TRUSTED_PROXY_COUNT`     | no       | `0`                    | How many proxies in front add to `X-Forwarded-For`. Used for rate limits by address                          |
| `CSRF_TRUSTED_ORIGINS`    | no       | empty                  | Only if the proxy changes the `Host` header. For example `https://shopping.example.com`                      |
| `SIGNUP_OPEN`             | no       | `false`                | `true` lets anyone create an account. Otherwise an invitation is needed                                      |
| `WEB_THREADS`             | no       | `8`                    | Requests handled at the same time by each replica, and its maximum of database connections                   |
| `DB_STATEMENT_TIMEOUT_MS` | no       | `10000` when serving   | Longest query while serving. Commands such as `migrate` have no limit unless this is set                     |
| `LOG_LEVEL`               | no       | `INFO`                 |                                                                                                             |
| `TIME_ZONE`               | no       | `UTC`                  | For dates shown on the web, for example `America/La_Paz`                                                     |
| `BRAND_CSS_URL`           | no       | `https://brand.rossmel.com/marca-auto.css` | Color tokens. Empty to load nothing from outside: the same values are inside the image  |
| `DEBUG`                   | no       | `false`                | Never `true` outside a laptop                                                                                |

The proxy must overwrite `X-Forwarded-Proto` and must not pass along the one sent by a client. If there is no such proxy, do not expose the app.

## Processes and connections

Each container runs one gunicorn worker with `WEB_THREADS` threads. Scale with replicas, not with workers, so that metrics and memory are per pod.

PostgreSQL needs room for `replicas × WEB_THREADS` connections, plus the migration and cleanup jobs. During a rolling deploy, count old and new replicas together. Connections are reused for 60 seconds and checked before use. PgBouncer in transaction mode rejects the startup option used for the statement timeout: set `DB_STATEMENT_TIMEOUT_MS=0` with it.

## Rolling deploys

1. Run the migration job with the new image and wait for it to succeed.
2. Roll out the new replicas. A new replica is not ready until its migrations are applied, so a skipped step 1 stops the rollout instead of serving errors.

Old replicas keep serving after step 1: `/readyz` only looks for migrations that are missing, not for extra ones. This works because every migration must be compatible with the previous release:

- Add first, remove one release later. A new column is nullable or has a database default (`db_default`).
- Never rename in one step.
- Build indexes on tables with data using `AddIndexConcurrently`.

To go back, deploy the previous image and leave the database as it is.

Run one migration job at a time. To avoid blocking traffic behind a lock, run it with `PGOPTIONS="-c lock_timeout=5s"` and let it retry.

## Shutdown

On `SIGTERM` the server stops accepting connections, finishes the requests in progress for up to 25 seconds, and exits with 0. On Kubernetes add a `preStop` sleep of 5 seconds, so the service stops sending traffic first, and `terminationGracePeriodSeconds: 40`.

## Logs

JSON, one object per line, on stdout. Every request writes one line:

```json
{"time": "2026-12-24T23:10:04.123+00:00", "level": "INFO", "logger": "request", "message": "GET /api/v1/households/<uuid:household_id>/items 200", "method": "GET", "route": "/api/v1/households/<uuid:household_id>/items", "status": 200, "duration_ms": 8.4, "request_id": "0b0f…", "user_id": 3}
```

The route is logged, not the address, because invitation links carry a secret. `X-Request-ID` is accepted from the proxy if it looks like an id, generated otherwise, and returned in the response. Probes and scrapes are not logged, except a failed `/readyz`.

## Metrics

| Metric                          | Type      | Labels                      |
| ------------------------------- | --------- | --------------------------- |
| `http_requests_total`           | counter   | `method`, `route`, `status` |
| `http_request_duration_seconds` | histogram | `method`, `route`           |
| `http_requests_in_progress`     | gauge     |                             |
| `sync_operations_total`         | counter   | `result`                    |
| `rate_limited_total`            | counter   | `scope`                     |

Process metrics (`process_resident_memory_bytes`, `process_cpu_seconds_total`) are included. Useful alerts: share of `status=~"5.."`, p95 of the histogram, and `/readyz` failing.

## Backups

Everything is in PostgreSQL: `pg_dump` is a complete backup. `SECRET_KEY` is not needed to restore data.

## Resources

One replica used 85 MiB after a few pages and 98 MiB under the load described in the README. Starting point, to be adjusted with your own measurements: requests of 100m CPU and 192 MiB, limit of 384 MiB.
