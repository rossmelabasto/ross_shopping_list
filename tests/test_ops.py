"""The promises of docs/operations.md that do not need a container."""

import json
import logging
import os
import subprocess
import sys

import pytest
from django.conf import settings as current
from django.core.management import call_command
from django.db import DatabaseError, connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import Client

from ops.logs import JsonFormatter
from ops.middleware import PlatformEndpointsMiddleware
from tests.conftest import add_item

SECRET = "a-long-enough-key-for-the-tests-0123456789-0123456789"


def production(*command: str, **changes: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ["PATH"],
        "DATABASE_URL": os.environ["DATABASE_URL"],
        "SECRET_KEY": SECRET,
        "ALLOWED_HOSTS": "shopping.example.com",
    } | changes
    env = {name: value for name, value in env.items() if value}
    return subprocess.run(
        [sys.executable, "manage.py", *command],
        env=env,
        cwd=current.BASE_DIR,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_deployment_checklist_passes():
    result = production("check", "--deploy", "--fail-level", "WARNING")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "missing", [{"SECRET_KEY": ""}, {"SECRET_KEY": "short"}, {"ALLOWED_HOSTS": ""}]
)
def test_it_does_not_start_half_configured(missing):
    result = production("check", **missing)
    assert result.returncode != 0
    assert next(iter(missing)) in result.stderr


def test_the_migrations_are_up_to_date(db):
    call_command("makemigrations", "--check", "--dry-run")


def test_the_published_schema_is_up_to_date(tmp_path):
    path = tmp_path / "openapi.yaml"
    call_command("spectacular", "--validate", "--fail-on-warn", "--file", str(path))
    published = current.BASE_DIR / "docs" / "openapi.yaml"
    assert path.read_text() == published.read_text(), "Run the command in docs/api.md"


def test_probes_ignore_the_host_and_https(db, client, settings):
    settings.ALLOWED_HOSTS = ["shopping.example.com"]
    settings.SECURE_SSL_REDIRECT = True
    for path in ("/healthz", "/readyz"):
        response = Client().get(path, HTTP_HOST="10.1.2.3:8000")
        assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_not_ready_without_a_database(client, monkeypatch):
    def fail(*args: object) -> None:
        raise DatabaseError

    monkeypatch.setattr("ops.middleware.connection.cursor", fail)
    response = client.get("/readyz")
    assert (response.status_code, response.json()) == (503, {"status": "database unavailable"})
    assert client.get("/healthz").status_code == 200


def test_not_ready_with_migrations_pending(db, monkeypatch, rf):
    monkeypatch.setattr(
        "ops.middleware.MigrationExecutor.migration_plan", lambda *args: [("one", False)]
    )
    response = PlatformEndpointsMiddleware(lambda request: None)(rf.get("/readyz"))  # type: ignore[arg-type,return-value]
    assert response.status_code == 503


def test_the_previous_release_stays_ready_after_the_next_migrations(db, rf):
    MigrationRecorder(connection).record_applied("shopping", "9999_from_the_next_release")
    response = PlatformEndpointsMiddleware(lambda request: None)(rf.get("/readyz"))  # type: ignore[arg-type,return-value]
    assert response.status_code == 200


def test_metrics_need_their_token(client, home, settings):
    assert client.get("/metrics").status_code == 404
    settings.METRICS_TOKEN = "scrape-me"
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", HTTP_AUTHORIZATION="Bearer no").status_code == 401

    item = add_item(home.owner)
    home.ana.get(f"{home.url}/items/{item.pk}")
    body = client.get("/metrics", HTTP_AUTHORIZATION="Bearer scrape-me").content.decode()
    route = "/api/v1/households/<uuid:household_id>/items/<uuid:item_id>"
    assert f'http_requests_total{{method="GET",route="{route}",status="200"}}' in body
    assert str(item.pk) not in body


def test_logs_are_json_and_do_not_hold_secrets(home, caplog):
    invitation = home.ana.post(f"{home.url}/invitations", {}).json()
    with caplog.at_level(logging.INFO, logger="request"):
        response = Client().get(f"/invite/{invitation['token']}", HTTP_X_REQUEST_ID="from-proxy-1")
    assert response["X-Request-ID"] == "from-proxy-1"
    record = [r for r in caplog.records if r.name == "request"][-1]
    line = json.loads(JsonFormatter().format(record))
    assert line["route"] == "/invite/<str:token>"
    assert (line["status"], line["request_id"]) == (200, "from-proxy-1")
    assert invitation["token"] not in json.dumps(line)


def test_a_strange_request_id_is_replaced(client):
    assert client.get("/login", HTTP_X_REQUEST_ID='x"\n{evil}')["X-Request-ID"].isalnum()


def test_security_headers(client, db):
    response = client.get("/login")
    policy = response["Content-Security-Policy"]
    assert "default-src 'none'" in policy
    assert "unsafe" not in policy
    assert response["X-Frame-Options"] == "DENY"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Referrer-Policy"] == "same-origin"


def test_the_demo_and_the_cleanup_run(db, capsys):
    call_command("seed_demo", "--password=made-up-for-the-test")
    call_command("cleanup")
    assert "Erased 0" in capsys.readouterr().out
    assert Client().login(username="marta", password="made-up-for-the-test")
