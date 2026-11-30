"""The Graph client's HTTP behaviour, against a fake Graph (httpx.MockTransport).

Covers what a production tenant does that a happy-path test does not: 404 on a
write, 429 with Retry-After, the odd 503, a timeout on a request that may
already have happened, and a scan that is throttled half-way through.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from app.azure.graph_client import GraphDirectoryClient, GraphNotFound, GraphRequestError, _escape_odata


def test_escape_odata_doubles_single_quotes() -> None:
    assert _escape_odata("o'brien@mvsu.edu") == "o''brien@mvsu.edu"


class FakeGraph:
    """Answers from a queue per (method, path); records every request."""

    def __init__(self) -> None:
        self.answers: dict[tuple[str, str], list] = {}
        self.requests: list[httpx.Request] = []

    def on(self, method: str, path: str, *answers) -> "FakeGraph":
        self.answers.setdefault((method, path), []).extend(answers)
        return self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, request.url.path.replace("/v1.0", ""))
        queue = self.answers.get(key)
        if not queue:
            return httpx.Response(500, json={"error": {"code": "Unexpected", "message": str(key)}})
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _client(graph: FakeGraph, sleeps: list | None = None) -> GraphDirectoryClient:
    client = GraphDirectoryClient(
        "tenant",
        "client",
        "secret",
        transport=httpx.MockTransport(graph),
        sleep=(sleeps.append if sleeps is not None else (lambda _s: None)),
    )
    client._access_token = MagicMock(return_value="token")  # type: ignore[method-assign]
    return client


def ok(payload=None, status=200, headers=None) -> httpx.Response:
    return httpx.Response(status, json=payload if payload is not None else {}, headers=headers or {})


def not_found() -> httpx.Response:
    return httpx.Response(404, json={"error": {"code": "Request_ResourceNotFound", "message": "Resource 'x' does not exist"}})


def throttled(seconds: str = "7") -> httpx.Response:
    return httpx.Response(429, json={"error": {"code": "TooManyRequests"}}, headers={"Retry-After": seconds})


# ---------- reads ----------


def test_get_user_by_identity_uses_filter() -> None:
    graph = FakeGraph().on("GET", "/users", ok({"value": [{"id": "abc", "userPrincipalName": "a@mvsu.edu"}]}))
    user = _client(graph).get_user_by_identity(upn="a@mvsu.edu")
    assert user["id"] == "abc"
    assert "userPrincipalName eq 'a@mvsu.edu'" in graph.requests[0].url.params["$filter"]


def test_a_get_that_finds_nothing_is_an_answer_not_an_error() -> None:
    graph = FakeGraph().on("GET", "/users/gone", not_found())
    assert _client(graph).get_user_by_id("gone") is None


def test_a_scan_reuses_one_connection_and_takes_a_token_per_page() -> None:
    graph = FakeGraph().on(
        "GET",
        "/users",
        ok({"value": [{"id": "1"}], "@odata.nextLink": "https://graph.microsoft.com/v1.0/users?$skiptoken=p2"}),
        ok({"value": [{"id": "2"}]}),
    )
    client = _client(graph)
    assert [u["id"] for u in client.iter_all_users()] == ["1", "2"]
    assert client._access_token.call_count == 2
    # Page two follows nextLink as given, without re-sending the first page's params.
    assert graph.requests[1].url.params.get("$skiptoken") == "p2"
    assert "$select" not in graph.requests[1].url.params


def test_a_page_throttled_half_way_through_a_scan_is_retried_not_fatal() -> None:
    graph = FakeGraph().on(
        "GET",
        "/users",
        ok({"value": [{"id": "1"}], "@odata.nextLink": "https://graph.microsoft.com/v1.0/users?$skiptoken=p2"}),
        throttled("3"),
        ok({"value": [{"id": "2"}]}),
    )
    sleeps: list = []
    assert [u["id"] for u in _client(graph, sleeps).iter_all_users()] == ["1", "2"]
    assert sleeps == [3.0], "Retry-After was not honoured"


def test_a_scan_that_stays_throttled_fails_with_graphs_reason() -> None:
    graph = FakeGraph().on("GET", "/users", throttled("1"))
    with pytest.raises(GraphRequestError, match="TooManyRequests") as raised:
        _client(graph).iter_all_users()
    assert raised.value.status_code == 429
    assert len(graph.requests) == 5


def test_a_read_retries_a_503() -> None:
    graph = FakeGraph().on("GET", "/subscribedSkus", httpx.Response(503), ok({"value": [{"skuId": "s"}]}))
    assert _client(graph).list_subscribed_skus() == [{"skuId": "s"}]


def test_errors_carry_graphs_own_code_and_message() -> None:
    graph = FakeGraph().on(
        "GET",
        "/users",
        httpx.Response(403, json={"error": {"code": "Authorization_RequestDenied", "message": "Insufficient privileges"}}),
    )
    with pytest.raises(GraphRequestError, match="Authorization_RequestDenied: Insufficient privileges"):
        _client(graph).get_user_by_identity(upn="a@mvsu.edu")


def test_directory_roles_read_every_page() -> None:
    graph = FakeGraph().on(
        "GET",
        "/users/u1/transitiveMemberOf",
        ok({
            "value": [{"@odata.type": "#microsoft.graph.group", "displayName": "All Staff"}],
            "@odata.nextLink": "https://graph.microsoft.com/v1.0/users/u1/transitiveMemberOf?$skiptoken=p2",
        }),
        ok({"value": [{"@odata.type": "#microsoft.graph.directoryRole", "displayName": "User Administrator"}]}),
    )
    assert _client(graph).directory_roles_for("u1") == ["User Administrator"]


# ---------- writes: a 404 is never success ----------


@pytest.mark.parametrize(
    "call, method, path",
    [
        (lambda c: c.restore_deleted_user("gone"), "POST", "/directory/deletedItems/gone/restore"),
        (lambda c: c.set_account_enabled("gone", enabled=True), "PATCH", "/users/gone"),
        (lambda c: c.assign_license("gone", add_sku_ids=["sku"]), "POST", "/users/gone/assignLicense"),
        (lambda c: c.set_usage_location("gone", "US"), "PATCH", "/users/gone"),
        (lambda c: c.delete_user("gone"), "DELETE", "/users/gone"),
        (lambda c: c.set_on_premises_immutable_id("gone", "abc="), "PATCH", "/users/gone"),
    ],
)
def test_a_write_to_an_object_that_is_not_there_raises(call, method, path) -> None:
    graph = FakeGraph().on(method, path, not_found())
    with pytest.raises(GraphNotFound, match="Request_ResourceNotFound"):
        call(_client(graph))


def test_delete_user_soft_deletes() -> None:
    graph = FakeGraph().on("DELETE", "/users/user-123", httpx.Response(204))
    _client(graph).delete_user("user-123")
    assert graph.requests[0].method == "DELETE"


# ---------- writes: what is and is not retried ----------


def test_a_throttled_write_is_retried_because_it_was_not_processed() -> None:
    graph = FakeGraph().on("POST", "/directory/deletedItems/u1/restore", throttled("2"), ok({"id": "u1"}))
    sleeps: list = []
    assert _client(graph, sleeps).restore_deleted_user("u1") == {"id": "u1"}
    assert sleeps == [2.0]


def test_a_503_on_a_restore_is_not_repeated() -> None:
    # The restore may have happened; a second POST would fail confusingly or,
    # worse for a create, do it twice.
    graph = FakeGraph().on("POST", "/directory/deletedItems/u1/restore", httpx.Response(503))
    with pytest.raises(GraphRequestError):
        _client(graph).restore_deleted_user("u1")
    assert len(graph.requests) == 1


def test_a_timed_out_restore_says_it_may_have_happened() -> None:
    graph = FakeGraph().on(
        "POST", "/directory/deletedItems/u1/restore", httpx.ReadTimeout("slow"), ok({"id": "u1"})
    )
    with pytest.raises(GraphRequestError, match="may have been carried out"):
        _client(graph).restore_deleted_user("u1")
    assert len(graph.requests) == 1


def test_a_timed_out_licence_assignment_is_retried_because_repeating_it_is_harmless() -> None:
    graph = FakeGraph().on("POST", "/users/u1/assignLicense", httpx.ReadTimeout("slow"), ok({"id": "u1"}))
    assert _client(graph).assign_license("u1", add_sku_ids=["sku"]) == {"id": "u1"}
    assert len(graph.requests) == 2


def test_a_connection_that_never_opened_is_retried_for_any_method() -> None:
    graph = FakeGraph().on(
        "POST", "/directory/deletedItems/u1/restore", httpx.ConnectError("refused"), ok({"id": "u1"})
    )
    assert _client(graph).restore_deleted_user("u1") == {"id": "u1"}


def test_a_patch_retries_a_503() -> None:
    graph = FakeGraph().on("PATCH", "/users/u1", httpx.Response(503), httpx.Response(204))
    _client(graph).set_account_enabled("u1", enabled=True)
    assert len(graph.requests) == 2
