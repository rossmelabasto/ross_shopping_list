"""Rate limits kept in PostgreSQL, so every replica shares them without needing Redis."""

from datetime import UTC, datetime
from ipaddress import IPv6Address, ip_address, ip_network
from typing import NamedTuple

from django.conf import settings
from django.db import connection
from django.http import HttpRequest
from django.utils import timezone
from django.utils.crypto import salted_hmac

from ops.metrics import RATE_LIMITED


class Limit(NamedTuple):
    scope: str
    attempts: int
    seconds: int


LOGIN_BY_ADDRESS = Limit("login_address", 30, 15 * 60)
LOGIN_BY_USERNAME = Limit("login_username", 10, 15 * 60)
SIGNUP = Limit("signup", 10, 60 * 60)
INVITATION = Limit("invitation", 30, 60 * 60)


class RateLimited(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("Too many attempts")
        self.retry_after = retry_after


def client_address(request: HttpRequest) -> str:
    address: str = request.META.get("REMOTE_ADDR", "")
    if proxies := settings.TRUSTED_PROXY_COUNT:
        # Each proxy appends the address it saw. Anything further left was written by the client.
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")
        if len(forwarded) >= proxies:
            address = forwarded[-proxies].strip()
    try:
        parsed = ip_address(address)
    except ValueError:
        return address
    # One home usually owns a whole IPv6 /64.
    if isinstance(parsed, IPv6Address) and not parsed.ipv4_mapped:
        return str(ip_network((parsed, 64), strict=False))
    return address


def hit(limit: Limit, value: str) -> None:
    """Counts one attempt, or raises RateLimited."""
    now = int(timezone.now().timestamp())
    start = now - now % limit.seconds
    key = f"{limit.scope}:{salted_hmac('ratelimit', value, algorithm='sha256').hexdigest()[:40]}"
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO accounts_ratelimit (key, window_start, count) VALUES (%s, %s, 1)
            ON CONFLICT (key, window_start) DO UPDATE SET count = accounts_ratelimit.count + 1
            RETURNING count
            """,
            [key, datetime.fromtimestamp(start, UTC)],
        )
        (count,) = cursor.fetchone()
    if count > limit.attempts:
        RATE_LIMITED.labels(limit.scope).inc()
        raise RateLimited(retry_after=start + limit.seconds - now)


def hit_login(request: HttpRequest, username: str) -> None:
    hit(LOGIN_BY_ADDRESS, client_address(request))
    hit(LOGIN_BY_USERNAME, username.lower())
