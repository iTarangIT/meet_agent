import aiohttp
import pytest

from meetingops_agent.fireflies import FirefliesClient, FirefliesRateLimitError


class FakeResp:
    def __init__(self, status, text="", headers=None, json_body=None):
        self.status = status
        self._text = text
        self.headers = headers or {}
        self._json = json_body if json_body is not None else {"data": {"transcripts": []}}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def text(self):
        return self._text

    async def json(self):
        return self._json


class FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def post(self, *args, **kwargs):
        self.calls += 1
        resp = self._responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


async def _no_sleep(_seconds):
    return None


async def test_retries_520_then_succeeds():
    session = FakeSession([FakeResp(520, "bad gateway"), FakeResp(200, json_body={"data": {"ok": 1}})])
    client = FirefliesClient("key", session, max_retries=3, retry_base_seconds=0.0, sleep=_no_sleep)
    data = await client._graphql("query { ok }")
    assert data == {"ok": 1}
    assert session.calls == 2


async def test_429_raises_immediately_without_retry():
    session = FakeSession([FakeResp(429, "rate limited")])
    client = FirefliesClient("key", session, max_retries=3, retry_base_seconds=0.0, sleep=_no_sleep)
    with pytest.raises(FirefliesRateLimitError):
        await client._graphql("query { ok }")
    assert session.calls == 1


async def test_exhausts_retries_then_raises_runtimeerror():
    session = FakeSession([FakeResp(500), FakeResp(500), FakeResp(500), FakeResp(500)])
    client = FirefliesClient("key", session, max_retries=3, retry_base_seconds=0.0, sleep=_no_sleep)
    with pytest.raises(RuntimeError):
        await client._graphql("query { ok }")
    assert session.calls == 4  # 1 initial + 3 retries
