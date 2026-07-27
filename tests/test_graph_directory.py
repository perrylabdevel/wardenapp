from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.azure.graph_client import GraphDirectoryClient, _escape_odata


def test_escape_odata_doubles_single_quotes() -> None:
    assert _escape_odata("o'brien@mvsu.edu") == "o''brien@mvsu.edu"


@patch("app.azure.graph_client.httpx.Client")
@patch.object(GraphDirectoryClient, "_access_token", return_value="token")
def test_get_user_by_identity_uses_filter(mock_token, mock_client_cls) -> None:
    client = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = client
    client.get.return_value = MagicMock(
        status_code=200,
        json=lambda: {
            "value": [
                {
                    "id": "abc",
                    "userPrincipalName": "adriana.gates@mvsu.edu",
                    "mail": "adriana.gates@mvsu.edu",
                    "proxyAddresses": ["SMTP:adriana.gates@mvsu.edu"],
                }
            ]
        },
    )
    graph = GraphDirectoryClient("tenant", "client", "secret")
    user = graph.get_user_by_identity(upn="adriana.gates@mvsu.edu")
    assert user is not None
    assert user["id"] == "abc"
    params = client.get.call_args.kwargs["params"]
    assert "userPrincipalName eq" in params["$filter"]


@patch("app.azure.graph_client.httpx.Client")
@patch.object(GraphDirectoryClient, "_access_token", return_value="token")
def test_iter_all_users_reuses_one_http_client(mock_token, mock_client_cls) -> None:
    client = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = client
    client.get.side_effect = [
        MagicMock(
            status_code=200,
            json=lambda: {
                "value": [{"id": "1", "userPrincipalName": "a@mvsu.edu"}],
                "@odata.nextLink": "https://graph.microsoft.com/v1.0/users?$skiptoken=page2",
            },
        ),
        MagicMock(
            status_code=200,
            json=lambda: {
                "value": [{"id": "2", "userPrincipalName": "b@mvsu.edu"}],
            },
        ),
    ]
    graph = GraphDirectoryClient("tenant", "client", "secret")
    users = graph.iter_all_users()
    assert [user["id"] for user in users] == ["1", "2"]
    # One client for the whole scan, but a fresh token per page so a long scan
    # cannot expire mid-pagination.
    assert mock_token.call_count == 2
    mock_client_cls.assert_called_once()
    assert client.get.call_count == 2
    assert client.get.call_args_list[1].kwargs["params"] is None


@patch("app.azure.graph_client.httpx.Client")
@patch.object(GraphDirectoryClient, "_access_token", return_value="token")
def test_delete_user_soft_deletes(mock_token, mock_client_cls) -> None:
    client = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = client
    client.request.return_value = MagicMock(status_code=204, content=b"")
    graph = GraphDirectoryClient("tenant", "client", "secret")
    graph.delete_user("user-123")
    client.request.assert_called_once()
    assert client.request.call_args.args[0] == "DELETE"
    assert client.request.call_args.args[1].endswith("/users/user-123")
