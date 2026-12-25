import logging
import re
import time
import uuid
from collections.abc import Callable
from hmac import compare_digest

from django.conf import settings
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.http import HttpRequest, HttpResponse, JsonResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from ops import metrics

type GetResponse = Callable[[HttpRequest], HttpResponse]

PLATFORM_PATHS = {"/healthz", "/readyz", "/metrics"}
METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{8,64}")

log = logging.getLogger("request")


def route_of(request: HttpRequest) -> str:
    """The URL pattern, never the address: it may hold a secret, and it has no upper bound."""
    if request.resolver_match:
        return f"/{request.resolver_match.route}"
    return "static" if request.path.startswith("/static/") else "unmatched"


class ObservabilityMiddleware:
    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.path in PLATFORM_PATHS:
            return self.get_response(request)

        given = request.headers.get("X-Request-ID", "")
        request_id = given if REQUEST_ID.fullmatch(given) else uuid.uuid4().hex
        request.META["REQUEST_ID"] = request_id
        start = time.perf_counter()
        with metrics.IN_PROGRESS.track_inprogress():
            response = self.get_response(request)
        seconds = time.perf_counter() - start

        route = route_of(request)
        method = request.method if request.method in METHODS else "OTHER"
        metrics.REQUESTS.labels(method, route, response.status_code).inc()
        metrics.DURATION.labels(method, route).observe(seconds)
        user = getattr(request, "user", None)
        log.info(
            "%s %s %s",
            method,
            route,
            response.status_code,
            extra={
                "method": method,
                "route": route,
                "status": response.status_code,
                "duration_ms": round(seconds * 1000, 1),
                "request_id": request_id,
                "user_id": getattr(user, "pk", None),
            },
        )
        response["X-Request-ID"] = request_id
        return response


class PlatformEndpointsMiddleware:
    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response
        self.migrated = False

    def __call__(self, request: HttpRequest) -> HttpResponse:
        match request.path:
            case "/healthz":
                return JsonResponse({"status": "ok"})
            case "/readyz":
                return self.ready()
            case "/metrics":
                return self.metrics(request)
        return self.get_response(request)

    def ready(self) -> HttpResponse:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            if not self.migrated:
                executor = MigrationExecutor(connection)
                pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
                if pending:
                    return JsonResponse({"status": "migrations pending"}, status=503)
                self.migrated = True
        except DatabaseError:
            return JsonResponse({"status": "database unavailable"}, status=503)
        return JsonResponse({"status": "ok"})

    def metrics(self, request: HttpRequest) -> HttpResponse:
        if not settings.METRICS_TOKEN:
            return HttpResponse(status=404)
        given = request.headers.get("Authorization", "")
        if not compare_digest(given.encode(), f"Bearer {settings.METRICS_TOKEN}".encode()):
            return HttpResponse(status=401, headers={"WWW-Authenticate": "Bearer"})
        return HttpResponse(generate_latest(), content_type=CONTENT_TYPE_LATEST)
