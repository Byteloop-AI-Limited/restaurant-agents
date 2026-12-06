"""S0.1 characterization: thread keys and SQL the ORDELO_WA peer must not reuse.

ORDELO_WA is a peer app (plans/ordelo-whatsapp-aggregator in OrdeloAgent),
not a restaurant. These tests pin today's restaurant thread behaviour; the
docstrings name the hazards the S1 peer allocator must avoid. Nothing here
changes runtime code.
"""

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from restaurant_agent_runtime.services.thread_management import graph_config
from restaurant_agent_runtime.services.thread_management.thread_handler import (
    ThreadHandler,
)
from restaurant_agent_runtime.watomation.routers.thread_hooks import _thread_rest_ref

PEER_UUID = uuid.UUID("0b5d6f0e-3c1a-4b8e-9f2d-7a6c5e4d3b21")
PEER_THREAD = f"ORDELO_WA-{PEER_UUID}"
SAME_PHONE = "447400000000"

_SQL_DIR = (
    Path(__file__).resolve().parents[3]
    / "packages/restaurant-agent-runtime/src/restaurant_agent_runtime/services/thread_management"
)
_SQL_COPIES = ("thread_mgmnt.sql", "thread_mgmnt_ddl.sql")


class _RecordingPool:
    """Minimal async pool: records (sql, params) and returns scripted rows."""

    def __init__(self, row=None):
        self.executes = []
        self.row = row

    def connection(self):
        pool = self

        class _Conn:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            def cursor(self, row_factory=None):
                class _Cur:
                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *exc):
                        return None

                    async def execute(self, sql, params=None):
                        pool.executes.append((sql, params))

                    async def fetchone(self):
                        return pool.row

                return _Cur()

        return _Conn()


def test_restaurant_handler_strips_and_uppercases_the_agent():
    assert ThreadHandler(object(), agent=" ordelo_wa ").agent == "ORDELO_WA"
    assert ThreadHandler(object(), agent="sfcs").agent == "SFCS"


@pytest.mark.parametrize("agent", ["", "   ", None])
def test_restaurant_handler_refuses_a_missing_agent(agent):
    with pytest.raises(ValueError):
        ThreadHandler(object(), agent=agent)


async def test_restaurant_handler_passes_agent_and_recipient_to_sql():
    pool = _RecordingPool(row={"thread_id": PEER_THREAD, "was_created": True})
    handler = ThreadHandler(pool, agent="ordelo_wa")
    assert await handler.get_or_create_thread(SAME_PHONE) == (PEER_THREAD, True)
    assert pool.executes[-1][1] == ("ORDELO_WA", SAME_PHONE)


def test_route_prefix_split_keeps_the_underscore():
    # partition('-') takes the first hyphen only, so the app key survives.
    assert _thread_rest_ref(PEER_THREAD) == "ORDELO_WA"
    assert _thread_rest_ref(f"ordelo_wa-{PEER_UUID}") == "ORDELO_WA"  # case-folded
    assert _thread_rest_ref(f"SFCS-{PEER_UUID}") == "SFCS"
    # Bare-uuid ids (registry create_thread variant) yield a hex fragment, not a restaurant.
    assert _thread_rest_ref(str(PEER_UUID)) == "0B5D6F0E"


def test_peer_thread_id_fits_the_text_primary_key_but_not_recipient_width():
    assert len(PEER_THREAD) == 46  # thread.thread_id is text
    assert len("ORDELO_WA") > 4  # restaurant_master.rest_ref is varchar(4)


@pytest.mark.parametrize("sql_file", _SQL_COPIES)
def test_thread_sql_adopts_null_agent_rows(sql_file):
    """HAZARD: every recipient-scoped RPC matches `agent = p_agent OR agent IS NULL`.

    A legacy NULL-agent row for the same phone would be adopted, touched or
    closed by any app, so the peer must use its own exact-agent allocator.
    """
    sql = (_SQL_DIR / sql_file).read_text()
    for function in ("get_active_thread", "make_threads_inactive", "retain_thread"):
        body = sql.split(f"FUNCTION {function}(", 1)[1].split("$$;", 1)[0]
        assert "agent IS NULL" in body, function


def test_the_two_thread_sql_copies_disagree_on_the_thread_id_shape():
    """HAZARD: one copy mints `<agent>-<uuid>`, the other a bare uuid."""
    prefixed = (_SQL_DIR / "thread_mgmnt.sql").read_text()
    bare = (_SQL_DIR / "thread_mgmnt_ddl.sql").read_text()
    assert "v_thread_id := p_agent || '-' || gen_random_uuid()::text;" in prefixed
    assert "v_thread_id := gen_random_uuid()::text;" in bare


class _ScopedThreads:
    """In-memory stand-in keyed by (agent, recipient), the scoping the Python layer passes."""

    def __init__(self):
        self.active = {}
        self.closed = []

    def handler(self, pool, agent):
        store = self

        class _Handler:
            def __init__(self):
                self.agent = agent.strip().upper()

            async def make_threads_inactive(self, recipient):
                store.closed.append((self.agent, recipient))
                store.active.pop((self.agent, recipient), None)

            async def get_or_create_thread(self, recipient):
                key = (self.agent, recipient)
                if key in store.active:
                    return store.active[key], False
                store.active[key] = f"{self.agent}-{uuid.uuid4()}"
                return store.active[key], True

        return _Handler()


async def test_same_phone_on_two_apps_gets_two_threads_and_a_reset_stays_in_its_app(monkeypatch):
    threads = _ScopedThreads()
    monkeypatch.setattr(graph_config, "ThreadHandler", threads.handler)
    pool = SimpleNamespace()

    sfcs, _ = await graph_config.get_config_for_recipient(SAME_PHONE, pool, agent="SFCS")
    peer, _ = await graph_config.get_config_for_recipient(SAME_PHONE, pool, agent="ORDELO_WA")
    assert sfcs["configurable"]["thread_id"] != peer["configurable"]["thread_id"]

    await graph_config.get_config_for_recipient(SAME_PHONE, pool, agent="SFCS", force_new_thread=True)
    assert threads.closed == [("SFCS", SAME_PHONE)]
    assert threads.active[("ORDELO_WA", SAME_PHONE)] == peer["configurable"]["thread_id"]
