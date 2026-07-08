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
