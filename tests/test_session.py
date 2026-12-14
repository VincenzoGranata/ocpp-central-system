from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest

from ocpp_csms.framing import OCPPError
from ocpp_csms.handlers import build_dispatcher
from ocpp_csms.repository import InMemoryRepository
from ocpp_csms.session import ChargePointSession


class FakeConnection:
    """In-memory stand-in for a WebSocket connection."""

    def __init__(self) -> None:
        self.inbound: asyncio.Queue[str | None] = asyncio.Queue()
        self.sent: asyncio.Queue[str] = asyncio.Queue()

    async def send(self, message: str) -> None:
        await self.sent.put(message)

    async def __aiter__(self) -> AsyncIterator[str]:
        while (item := await self.inbound.get()) is not None:
            yield item


@pytest.fixture
async def session_and_conn() -> AsyncIterator[tuple[ChargePointSession, FakeConnection]]:
    conn = FakeConnection()
    session = ChargePointSession(
        "CP-1", conn, build_dispatcher(), InMemoryRepository(), call_timeout=0.2
    )
    task = asyncio.create_task(session.run())
    yield session, conn
    await conn.inbound.put(None)
    await task


async def test_inbound_call_gets_response(session_and_conn) -> None:
    _, conn = session_and_conn
    await conn.inbound.put(json.dumps([2, "m1", "Heartbeat", {}]))
    reply = json.loads(await conn.sent.get())
    assert reply[0] == 3 and reply[1] == "m1"


async def test_malformed_call_returns_formation_violation(session_and_conn) -> None:
    _, conn = session_and_conn
    await conn.inbound.put(json.dumps([2, "m2", "Heartbeat"]))
    reply = json.loads(await conn.sent.get())
    assert reply[:3] == [4, "m2", "FormationViolation"]


async def test_outbound_call_correlates_result(session_and_conn) -> None:
    session, conn = session_and_conn
    pending = asyncio.create_task(session.call("RemoteStartTransaction", {"idTag": "T"}))
    sent = json.loads(await conn.sent.get())
    assert sent[2] == "RemoteStartTransaction"
    await conn.inbound.put(json.dumps([3, sent[1], {"status": "Accepted"}]))
    assert await pending == {"status": "Accepted"}


async def test_outbound_call_error_raises(session_and_conn) -> None:
    session, conn = session_and_conn
    pending = asyncio.create_task(session.call("RemoteStopTransaction", {"transactionId": 1}))
    sent = json.loads(await conn.sent.get())
    await conn.inbound.put(json.dumps([4, sent[1], "NotSupported", "no", {}]))
    with pytest.raises(OCPPError) as exc_info:
        await pending
    assert exc_info.value.code == "NotSupported"


async def test_outbound_call_times_out(session_and_conn) -> None:
    session, _ = session_and_conn
    with pytest.raises(TimeoutError):
        await session.call("RemoteStartTransaction", {"idTag": "T"})


async def test_pending_calls_fail_on_disconnect() -> None:
    conn = FakeConnection()
    session = ChargePointSession("CP-1", conn, build_dispatcher(), InMemoryRepository())
    task = asyncio.create_task(session.run())
    pending = asyncio.create_task(session.call("RemoteStartTransaction", {"idTag": "T"}))
    await conn.sent.get()
    await conn.inbound.put(None)
    await task
    with pytest.raises(ConnectionError):
        await pending
