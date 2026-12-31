import httpx
import pytest

from aky_job_engine.adapters.bridge import check

OURS = {"x-schema-version": "3.0"}


@pytest.mark.parametrize(
    ("status", "headers", "said"),
    [
        (401, OURS, "READY"),
        (503, OURS, "NO_DATABASE"),
        (404, {}, "NOT_DEPLOYED"),
        (401, {}, "VERIFY_JWT_IS_ON"),
        (200, OURS, "HTTP_200"),
    ],
)
def test_the_answer_says_what_is_missing(status, headers, said):
    seen = []

    def answer(r: httpx.Request) -> httpx.Response:
        seen.append(str(r.url))
        return httpx.Response(status, headers=headers)

    assert check("https://p.example/", httpx.Client(transport=httpx.MockTransport(answer))) == said
    assert seen == ["https://p.example/functions/v1/bridge/v3/doctor"]
