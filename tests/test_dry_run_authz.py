"""The commit gate: who is allowed to stop previewing.

Route permission answers "may you call this endpoint". For seventeen endpoints
that is the wrong question — the preview and the live write are the same
endpoint, told apart by a `dry_run` field the client picks — so the permission
that lets someone preview a disable is the permission that performs it. The
`write.execute` permission and the `DryRunnable` base model close that, and the
structural test at the bottom of this file is the part that keeps it closed:
without it, endpoint number eighteen ships with its own `dry_run: bool = True`
and quietly re-opens the hole.
"""

from __future__ import annotations

import importlib
import pkgutil
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

import app as app_package
from app.main import app
from app.security.dry_run import COMMIT_DENIED_DETAIL, DryRunnable
from app.security.identity import Operator, reset_operator, set_operator
from app.security.permissions import (
    ALL_PERMISSIONS,
    COMMITTING_ROUTES,
    DEFAULT_ROLE_PERMISSIONS,
    ROLE_ADMIN,
    ROLE_OBSERVER,
    ROLE_OPERATOR,
    ROLE_READER,
    ROUTE_PERMISSIONS,
    WRITE_EXECUTE,
)
from tests.conftest_security import configure_auth, disable_auth, sign_in

# Every endpoint whose live mode is a real write, with a body minimal enough to
# parse. The body never reaches a handler in the denial tests — the model
# validator refuses first — so the values only have to satisfy the schema.
#
# `confirm` mirrors DESTRUCTIVE_ROUTES: the typed phrase is checked by the
# middleware, before the body is parsed, so a request without it is denied for
# the wrong reason and would make these tests pass vacuously.
DRY_RUNNABLE_ENDPOINTS: list[tuple[str, str, dict[str, Any], str]] = [
    ("PUT", "/api/ad/users/edit", {"distinguished_name": "CN=a,DC=x", "updates": {}}, ""),
    ("POST", "/api/ad/users/heal-proxies", {"distinguished_name": "CN=a,DC=x"}, ""),
    ("POST", "/api/ad/users/bulk-heal-proxies", {"distinguished_names": []}, ""),
    ("POST", "/api/ad/users/fix-cloud-alias", {"distinguished_name": "CN=a,DC=x"}, ""),
    ("POST", "/api/ad/users/migrate-student-pilot", {"distinguished_name": "CN=a,DC=x"}, ""),
    ("POST", "/api/ad/users/auth-phone", {"phone_number": "+1 555 0100"}, ""),
    (
        "POST",
        "/api/ad/users/rename",
        {"distinguished_name": "CN=a,DC=x", "given_name": "A", "surname": "B"},
        "",
    ),
    ("POST", "/api/ad/users/link-sync-anchor", {"distinguished_name": "CN=a,DC=x"}, ""),
    ("POST", "/api/ad/users/remove-deleted-object", {"object_id": "oid-1"}, "PURGE"),
    ("POST", "/api/ad/users/create", {"planned_row": {}}, ""),
    ("POST", "/api/import", {"planned_rows": []}, ""),
    ("POST", "/api/ad/remediate", {"actions": []}, ""),
    ("POST", "/api/ad/users/enable", {"accounts": []}, ""),
    ("POST", "/api/ad/users/enable-cloud", {"actions": []}, ""),
    ("POST", "/api/ad/remediate/cloud-alias", {"rows": []}, ""),
    ("POST", "/api/ad/remediate/cloud", {"actions": []}, "CONFIRM"),
    ("POST", "/api/notifications/sso-document", {"accounts": []}, "SEND"),
    # Not in the pilot plan's table because no role short of Admin can reach it,
    # but it carries a dry run and so it carries the gate.
    ("POST", "/api/ad/users/delete", {"accounts": []}, "DELETE"),
    # Banner (SIS) writes. These arrived after the gate was built — the first
    # real test of whether a new dry-runnable endpoint picks it up rather than
    # shipping its own `dry_run` field and quietly opting out. They write to the
    # system of record, which AD is downstream of, so they matter more than most.
    (
        "POST",
        "/api/banner/student-email",
        {"student_id": "900123456", "email_address": "a@mvsu.edu"},
        "",
    ),
    (
        "POST",
        "/api/banner/student-email/batch",
        {"rows": [{"student_id": "900123456", "email_address": "a@mvsu.edu"}]},
        "CONFIRM",
    ),
]

#: A role that may reach every one of those routes and still may not commit.
#:
#: Warden.Observer as shipped cannot reach the admin-tier rows above, so testing
#: with it would prove only that the *route* table denied them — the middleware
#: would answer before the body was ever parsed, and the commit gate would go
#: untested on exactly the endpoints that matter most. Overriding the role to
#: "everything except write.execute" removes the route table from the picture,
#: leaving DryRunnable as the only thing that can say no.
PREVIEW_EVERYTHING = sorted(ALL_PERMISSIONS - {WRITE_EXECUTE})


def _headers(csrf: str, confirm: str) -> dict[str, str]:
    headers = {"X-CSRF-Token": csrf}
    if confirm:
        headers["X-Warden-Confirm"] = confirm
    return headers


@pytest.fixture()
def preview_client():
    """Signed in as a role holding every permission but the one to commit."""
    with TestClient(app) as client:
        configure_auth(auth={"role_permissions": {"observer": PREVIEW_EVERYTHING}})
        yield client
    disable_auth()


@pytest.fixture()
def commit_client():
    with TestClient(app) as client:
        configure_auth()
        yield client
    disable_auth()


# ---------------------------------------------------------------------------
# the gate itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path,body,confirm",
    DRY_RUNNABLE_ENDPOINTS,
    ids=[f"{m} {p}" for m, p, _, _ in DRY_RUNNABLE_ENDPOINTS],
)
def test_live_mode_is_refused_without_the_commit_permission(
    preview_client: TestClient, method: str, path: str, body: dict[str, Any], confirm: str
) -> None:
    csrf = sign_in(preview_client, ROLE_OBSERVER)
    response = preview_client.request(
        method, path, json={**body, "dry_run": False}, headers=_headers(csrf, confirm)
    )
    assert response.status_code == 403, response.text
    # Denied by the commit gate, not by the route table or a missing phrase —
    # otherwise this test would pass while the gate did nothing.
    assert response.json()["detail"] == COMMIT_DENIED_DETAIL


@pytest.mark.parametrize(
    "method,path,body,confirm",
    DRY_RUNNABLE_ENDPOINTS,
    ids=[f"{m} {p}" for m, p, _, _ in DRY_RUNNABLE_ENDPOINTS],
)
def test_dry_mode_is_never_refused_by_the_commit_gate(
    preview_client: TestClient, method: str, path: str, body: dict[str, Any], confirm: str
) -> None:
    """The point of the role: the previews stay open.

    The handler behind each of these reaches for a directory that is not there
    in a test process, so the response is whatever that failure produces. The
    assertion is only that it is not *this* denial.
    """
    csrf = sign_in(preview_client, ROLE_OBSERVER)
    response = preview_client.request(
        method, path, json={**body, "dry_run": True}, headers=_headers(csrf, confirm)
    )
    assert response.status_code != 403 or response.json().get("detail") != COMMIT_DENIED_DETAIL


@pytest.mark.parametrize(
    "method,path,body,confirm",
    DRY_RUNNABLE_ENDPOINTS,
    ids=[f"{m} {p}" for m, p, _, _ in DRY_RUNNABLE_ENDPOINTS],
)
def test_an_admin_reaches_live_mode(
    commit_client: TestClient, method: str, path: str, body: dict[str, Any], confirm: str
) -> None:
    """The gate is additive: it must not have taken anything from anyone."""
    csrf = sign_in(commit_client, ROLE_ADMIN)
    response = commit_client.request(
        method, path, json={**body, "dry_run": False}, headers=_headers(csrf, confirm)
    )
    assert response.status_code != 403 or response.json().get("detail") != COMMIT_DENIED_DETAIL


def test_denial_is_a_403_and_not_a_422(preview_client: TestClient) -> None:
    """Pins the Pydantic behaviour the whole design rests on.

    Pydantic v2 folds ValueError and AssertionError raised in a validator into a
    ValidationError, which FastAPI answers as 422. HTTPException is neither, so
    it propagates — but that is a property of the library, not a promise, and if
    an upgrade changes it every denial in this file silently becomes a
    validation error that a client would reasonably retry.
    """
    csrf = sign_in(preview_client, ROLE_OBSERVER)
    response = preview_client.post(
        "/api/ad/remediate", json={"actions": [], "dry_run": False}, headers={"X-CSRF-Token": csrf}
    )
    assert response.status_code == 403
    assert response.status_code != 422


def test_a_missing_dry_run_field_previews(preview_client: TestClient) -> None:
    """A client that forgets the field gets the harmless behaviour."""
    csrf = sign_in(preview_client, ROLE_OBSERVER)
    response = preview_client.post(
        "/api/ad/remediate", json={"actions": []}, headers={"X-CSRF-Token": csrf}
    )
    assert response.status_code != 403


def test_the_gate_is_silent_outside_a_request() -> None:
    """Services and tests construct these models directly, with no operator.

    Authorization is a request-time decision that the middleware has already
    made by the time a body is parsed. A model built in a background thread with
    no operator on the context variable must not be second-guessed here, or
    every service that builds its own request object starts failing.
    """
    from app.api.routes import RemediationRequest

    assert RemediationRequest(actions=[], dry_run=False).dry_run is False


def test_the_gate_reads_the_operator_on_the_context_variable() -> None:
    observer = Operator(
        object_id="oid",
        user_principal_name="observer@mvsu.edu",
        permissions=frozenset(PREVIEW_EVERYTHING),
    )
    token = set_operator(observer)
    try:
        from app.api.routes import RemediationRequest

        with pytest.raises(Exception) as excinfo:
            RemediationRequest(actions=[], dry_run=False)
        assert getattr(excinfo.value, "status_code", None) == 403
        assert RemediationRequest(actions=[], dry_run=True).dry_run is True
    finally:
        reset_operator(token)


# ---------------------------------------------------------------------------
# the structural test — the actual deliverable
# ---------------------------------------------------------------------------


def _pydantic_models() -> list[type[BaseModel]]:
    """Every Pydantic model reachable from the app package."""
    models: dict[str, type[BaseModel]] = {}
    for info in pkgutil.walk_packages(app_package.__path__, prefix="app."):
        try:
            module = importlib.import_module(info.name)
        except Exception:  # pragma: no cover - an unimportable module is its own bug
            continue
        for value in vars(module).values():
            if isinstance(value, type) and issubclass(value, BaseModel) and value is not BaseModel:
                models[f"{value.__module__}.{value.__qualname__}"] = value
    return list(models.values())


def test_every_dry_run_model_enforces_the_commit_permission() -> None:
    """A new request model with a dry_run field must inherit DryRunnable.

    This is the test that matters. The seventeen endpoints in the plan were
    found by reading every model once; nobody will read them all again before
    adding the eighteenth. A model that declares its own `dry_run` field has
    opted out of the gate without saying so, and the failure is invisible —
    the endpoint works, it just also lets a preview-only account write.
    """
    offenders = [
        f"{model.__module__}.{model.__qualname__}"
        for model in _pydantic_models()
        if "dry_run" in model.model_fields and not issubclass(model, DryRunnable)
    ]
    assert offenders == [], (
        "These request models carry a dry_run field without inheriting "
        "DryRunnable, so live mode is ungated on their endpoints: "
        + ", ".join(sorted(offenders))
    )


def test_dry_runnable_subclasses_do_not_redeclare_the_field() -> None:
    """Inheriting and then overriding `dry_run` would keep the field and lose nothing —
    the validator still runs — but it is the shape the structural test cannot see,
    so it stays out of the codebase by assertion rather than by convention."""
    offenders = [
        f"{model.__module__}.{model.__qualname__}"
        for model in _pydantic_models()
        if issubclass(model, DryRunnable)
        and model is not DryRunnable
        and "dry_run" in vars(model).get("__annotations__", {})
    ]
    assert offenders == []


# ---------------------------------------------------------------------------
# the role
# ---------------------------------------------------------------------------


def test_role_permissions_stay_strictly_nested_with_the_observer() -> None:
    reader = DEFAULT_ROLE_PERMISSIONS[ROLE_READER]
    observer = DEFAULT_ROLE_PERMISSIONS[ROLE_OBSERVER]
    operator = DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    admin = DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]
    assert reader < observer < operator < admin


def test_the_observer_is_the_only_role_that_cannot_commit() -> None:
    """The permission is additive — it takes nothing from anyone who has an
    account today. A Reader holds none of the dry-runnable endpoints' permissions
    and so cannot reach one in either mode, which is why it does not need
    `write.execute` and why leaving it out is what keeps the nesting strict."""
    assert WRITE_EXECUTE not in DEFAULT_ROLE_PERMISSIONS[ROLE_OBSERVER]
    assert WRITE_EXECUTE not in DEFAULT_ROLE_PERMISSIONS[ROLE_READER]
    assert WRITE_EXECUTE in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
    assert WRITE_EXECUTE in DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]


def test_the_observer_holds_no_permission_that_gates_an_unpreviewable_write() -> None:
    """The other half of the role, and the half a new endpoint can break.

    `write.execute` protects an endpoint by catching `dry_run: false`. An
    endpoint with no dry run at all offers nothing to catch, so the only thing
    keeping an Observer out of it is not holding the permission on its route.
    Adding one and classifying it under a permission the Observer already has
    would hand a preview-only account a live write, with every existing test
    still passing.
    """
    observer = DEFAULT_ROLE_PERMISSIONS[ROLE_OBSERVER]
    reachable = {
        f"{method} {path} ({ROUTE_PERMISSIONS[(method, path)]}): {why}"
        for (method, path), why in COMMITTING_ROUTES.items()
        if ROUTE_PERMISSIONS.get((method, path)) in observer
    }
    assert reachable == set()


def test_committing_routes_name_real_classified_routes() -> None:
    """A typo in COMMITTING_ROUTES would make the test above pass by matching nothing."""
    for key in COMMITTING_ROUTES:
        assert key in ROUTE_PERMISSIONS, f"{key} is not a classified route"


def test_sso_packets_are_not_downloadable_by_a_preview_account() -> None:
    """Stated separately because it is the one that would be quiet.

    The artifact download used to ride on `import.execute`, which an Observer
    holds so it can dry-run a create. Student SSO packets carry initial
    passwords, so it moved to its own permission — and moving it onto
    `write.execute` instead would have been the easy mistake: a download is not
    a write, and conflating them means the next read-but-sensitive endpoint has
    nowhere honest to go.
    """
    route = ("GET", "/api/jobs/{job_id}/artifacts/{artifact_id}")
    requirement = ROUTE_PERMISSIONS[route]
    assert requirement != WRITE_EXECUTE
    assert requirement not in DEFAULT_ROLE_PERMISSIONS[ROLE_OBSERVER]
    assert requirement in DEFAULT_ROLE_PERMISSIONS[ROLE_OPERATOR]
