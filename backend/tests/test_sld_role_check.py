"""SLD-ROLE-CHECK: a membership is stored only with a known role and well-formed fields."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import session as db_sess
from app.db.models import Membership

HEADERS = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin"}


def _membership(user_id: str) -> Membership | None:
    with db_sess.SessionLocal() as db:
        return db.execute(select(Membership).where(Membership.user_id == user_id)).scalar_one_or_none()


@pytest.mark.parametrize(
    "payload",
    [
        {"userId": "usr_new", "role": "owner"},
        {"userId": "usr_new", "role": ""},
        {"userId": "usr_new", "role": None},
        {"userId": "usr_new"},
        {"userId": "", "role": "reader"},
        {"userId": "   ", "role": "reader"},
        {"role": "reader"},
        {"userId": "usr_new", "role": ["admin"]},
        {"userId": "usr_new", "role": "reader", "canExport": "false"},
        {"userId": "usr_new", "role": "reader", "canRemoteAssist": "no"},
    ],
)
def test_bad_membership_is_refused_without_a_write(client_ctx, payload: dict) -> None:
    client, _ = client_ctx
    res = client.post("/v1/memberships", headers=HEADERS, json=payload)
    assert res.status_code == 422, res.text
    assert res.json()["code"] == "INVALID_SCHEMA"
    assert _membership("usr_new") is None


def test_known_role_is_stored(client_ctx) -> None:
    client, _ = client_ctx
    res = client.post("/v1/memberships", headers=HEADERS, json={"userId": "usr_new", "role": "reviewer", "canExport": True})
    assert res.status_code == 201, res.text
    stored = _membership("usr_new")
    assert stored is not None and (stored.role, stored.can_export) == ("reviewer", True)
