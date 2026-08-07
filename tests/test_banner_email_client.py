import json

import httpx

from app.banner.client import BannerEmailApiClient, BannerEmailApiConfig


def test_client_obtains_token_and_posts_update():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/oauth/token"):
            assert request.headers["authorization"].startswith("Basic ")
            return httpx.Response(
                200,
                json={"access_token": "token-123", "token_type": "bearer", "expires_in": 3600},
            )

        assert request.headers["authorization"] == "Bearer token-123"
        assert request.headers["idempotency-key"] == "req-1"
        payload = json.loads(request.content)
        assert payload["student_id"] == "V00123456"
        assert payload["email_address"] == "jsmith1@students.mvsu.edu"
        assert payload["email_type"] == "CAMP"
        assert payload["dry_run"] is True
        return httpx.Response(
            200,
            json={
                "status": "DRY_RUN",
                "changed": True,
                "old_email": "jsmith@mvsu.edu",
                "new_email": "jsmith1@students.mvsu.edu",
            },
        )

    client = BannerEmailApiClient(
        BannerEmailApiConfig(
            endpoint_url="https://banner.example.edu/ords/mvsu/banner/student-email",
            token_url="https://banner.example.edu/ords/mvsu/oauth/token",
            client_id="client-id",
            client_secret="client-secret",
            email_type_code="CAMP",
        ),
        transport=httpx.MockTransport(handler),
    )

    result = client.update_student_email(
        student_id="V00123456",
        email_address="jsmith1@students.mvsu.edu",
        dry_run=True,
        requested_by="operator@mvsu.edu",
        request_id="req-1",
    )

    assert result["status"] == "DRY_RUN"
    assert len(requests) == 2
