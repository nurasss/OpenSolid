"""SLD-RATE: in server mode client headers do not choose the rate limit bucket, and memory is bounded."""

from __future__ import annotations

import pytest

from app.core.ratelimit import SlidingWindowRateLimiter, rate_limiter
from app.core.security import make_signed_session_token

URL = "/v1/artifacts/part_plate_01"


@pytest.fixture()
def server(client_ctx, monkeypatch):
    client, _ = client_ctx
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "false")
    monkeypatch.setenv("OPENSOLID_SESSION_SECRET", "synthetic-test-secret-0001")
    monkeypatch.setattr(rate_limiter, "max_requests", 3)
    return client


def _codes(client, headers_of, count: int = 5) -> list[int]:
    return [client.get(URL, headers=headers_of(i)).status_code for i in range(count)]


def test_rotating_headers_do_not_escape_the_limit(server) -> None:
    codes = _codes(server, lambda i: {"X-Org-Id": f"org{i}", "X-User-Id": f"user{i}"})
    assert codes == [401, 401, 401, 429, 429]


def test_forged_token_counts_against_the_address(server) -> None:
    codes = _codes(server, lambda i: {"X-Session-Token": f"org_alpha:user{i}:admin:9999999999:bad", "X-User-Id": f"u{i}"})
    assert codes == [403, 403, 403, 429, 429]


def test_verified_session_has_its_own_bucket(server) -> None:
    token = make_signed_session_token("org_alpha", "usr_admin", "admin")
    codes = _codes(server, lambda i: {"X-Session-Token": token, "X-User-Id": f"user{i}"})
    assert codes == [200, 200, 200, 429, 429]
    assert server.get(URL).status_code == 401  # the anonymous bucket of this address is untouched


def test_nobody_else_can_fill_the_bucket_of_a_session(server) -> None:
    _codes(server, lambda i: {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin"})
    token = make_signed_session_token("org_alpha", "usr_admin", "admin")
    assert server.get(URL, headers={"X-Session-Token": token}).status_code == 200


def test_bucket_memory_is_bounded() -> None:
    limiter = SlidingWindowRateLimiter()
    for i in range(25_000):
        limiter.check(f"key-{i}", "tr")
    assert len(limiter._buckets) <= 10_000
