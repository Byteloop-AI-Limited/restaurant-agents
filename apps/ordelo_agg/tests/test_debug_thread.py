from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.messages import HumanMessage

from test_app import PHONE, build, runner


PATH = "/thread-hooks/debug-state-by-thread"
THREAD_ID = "ORDELO_WA-070a4304-8d61-406e-8f17-177d02fac83d"
LOCAL_URL = "http://localhost:3101"


@pytest.mark.parametrize("is_active", [True, False])
async def test_swagger_debug_reads_a_saved_thread_without_running_it(is_active):
    app, wa = build()
    graph_runner = runner(app)
    thread_id = (await graph_runner.threads.allocate(PHONE, touch=False))["thread_id"]
    graph_runner.threads.owned_thread_status = AsyncMock(return_value=is_active)
    graph, config = await graph_runner.session(thread_id)
    await graph.aupdate_state(config, {"messages": [HumanMessage(content="Saved message")]}, as_node="record")
    if not is_active:
        await graph_runner.threads.close(thread_id)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=LOCAL_URL) as client:
        schema = (await client.get("/openapi.json")).json()
        assert "security" not in schema["paths"][PATH]["get"]
        result = await client.get(PATH, params={"thread_id": thread_id})

    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    body = result.json()
    assert body["thread_id"] == thread_id
    assert body["is_active"] is is_active
    assert body["state"]["messages"][0]["content"] == "Saved message"
    assert (await graph_runner.threads.current(PHONE)) == (thread_id if is_active else None)
    graph_runner.threads.owned_thread_status.assert_awaited_once_with(thread_id)
    assert wa.sent == []


@pytest.mark.parametrize(
    "client_host,base_url,headers,thread_id,ownership_checked",
    [
        ("203.0.113.1", LOCAL_URL, {}, THREAD_ID, False),
        ("127.0.0.1", "https://rest-agent-test.ordelo.app", {}, THREAD_ID, False),
        ("127.0.0.1", LOCAL_URL, {"CF-Ray": "test"}, THREAD_ID, False),
        ("127.0.0.1", LOCAL_URL, {"X-Forwarded-For": "127.0.0.1"}, THREAD_ID, False),
        ("127.0.0.1", LOCAL_URL, {}, "SFCS-070a4304-8d61-406e-8f17-177d02fac83d", False),
        ("127.0.0.1", LOCAL_URL, {}, "ORDELO_WA-malformed", False),
        ("127.0.0.1", LOCAL_URL, {}, THREAD_ID, True),
    ],
)
async def test_debug_refuses_to_read_remote_proxied_or_unowned_threads(
    client_host, base_url, headers, thread_id, ownership_checked,
):
    app, _ = build()
    graph_runner = runner(app)
    graph_runner.threads.owned_thread_status = AsyncMock(return_value=None)
    graph_runner.snapshot = AsyncMock()

    transport = httpx.ASGITransport(app=app, client=(client_host, 54321))
    async with httpx.AsyncClient(transport=transport, base_url=base_url) as client:
        result = await client.get(PATH, params={"thread_id": thread_id}, headers=headers)

    assert result.status_code == 404
    if ownership_checked:
        graph_runner.threads.owned_thread_status.assert_awaited_once_with(thread_id)
    else:
        graph_runner.threads.owned_thread_status.assert_not_awaited()
    graph_runner.snapshot.assert_not_awaited()
