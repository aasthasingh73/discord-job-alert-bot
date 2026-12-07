import pytest

from conftest import run
from jobbot import http as http_module
from jobbot.http import BlockedError, HttpClient


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(http_module.asyncio, "sleep", instant)


def make_client(outcomes):
    client = HttpClient(min_delay=0)
    calls = []

    async def fake_request(url, params, headers):
        calls.append(url)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client._request = fake_request  # type: ignore[method-assign]
    return client, calls


def test_random_429_is_retried_when_asked():
    client, calls = make_client([BlockedError("u", 429, "HTTP 429"), b"ok"])
    assert run(client.get_bytes("https://x.test/a", block_retries=3)) == b"ok"
    assert len(calls) == 2


def test_429_without_retries_trips_the_cooldown():
    client, calls = make_client([BlockedError("u", 429, "HTTP 429")])
    with pytest.raises(BlockedError):
        run(client.get_bytes("https://x.test/a"))
    with pytest.raises(BlockedError):  # now cooling down: no new request is made
        run(client.get_bytes("https://x.test/a"))
    assert len(calls) == 1


def test_cooldown_starts_only_after_retries_run_out():
    client, calls = make_client([BlockedError("u", 429, "HTTP 429")] * 3)
    with pytest.raises(BlockedError):
        run(client.get_bytes("https://x.test/a", block_retries=2))
    assert len(calls) == 3
    with pytest.raises(BlockedError):
        run(client.get_bytes("https://x.test/a", block_retries=2))
    assert len(calls) == 3


def test_per_request_response_budget_fails_without_retry():
    from jobbot.http import ResponseBudgetError
    class Content:
        async def iter_chunked(self,size):yield b'12345'
    class Response:
        status=200;headers={};content=Content()
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
    class Session:
        closed=False
        def __init__(self):self.calls=0
        def get(self,*args,**kwargs):self.calls+=1;return Response()
    async def check():
        client=HttpClient(min_delay=0);session=Session();client._session=session
        with pytest.raises(ResponseBudgetError):await client.get_bytes('https://example.test/feed',max_bytes=4,retries=2)
        assert session.calls==1
    run(check())
