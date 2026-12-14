"""End-to-end tests: real WebSocket server, simulator and admin API in-process."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

import pytest
from aiohttp.test_utils import TestClient, TestServer
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from ocpp_csms.api import create_app
from ocpp_csms.central_system import CentralSystem
from ocpp_csms.repository import InMemoryRepository
from simulator.charge_point import SimulatedChargePoint


@pytest.fixture
async def central() -> CentralSystem:
    return CentralSystem(InMemoryRepository({"DEMO1"}), call_timeout=2.0)


@pytest.fixture
async def ws_url(central: CentralSystem) -> AsyncIterator[str]:
    async with central.serve("127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield f"ws://127.0.0.1:{port}/ocpp"


@pytest.fixture
async def api(central: CentralSystem) -> AsyncIterator[TestClient]:
    async with TestClient(TestServer(create_app(central))) as client:
        yield client


async def eventually(predicate: Callable[[], bool], within: float = 2.0) -> None:
    async with asyncio.timeout(within):
        while not predicate():  # noqa: ASYNC110 - state is owned by the server task
            await asyncio.sleep(0.01)


async def test_scripted_charging_session(
    central: CentralSystem, ws_url: str, api: TestClient
) -> None:
    async with SimulatedChargePoint(ws_url, "CP-001") as cp:
        await cp.run_session("DEMO1", samples=3, delta_wh=400, interval=0)

        resp = await api.get("/api/charge-points/CP-001")
        body = await resp.json()
        assert body["connected"] is True
        assert body["vendor"] == "OpenCharge"
        assert body["connectors"][0]["status"] == "Available"

    resp = await api.get("/api/transactions", params={"chargePointId": "CP-001"})
    (tx,) = await resp.json()
    assert tx["energyWh"] == 1200
    assert tx["active"] is False

    await eventually(lambda: not central.connected_ids)
    resp = await api.get("/api/charge-points")
    assert (await resp.json())[0]["connected"] is False


async def test_remote_start_and_stop_via_api(
    central: CentralSystem, ws_url: str, api: TestClient
) -> None:
    async with SimulatedChargePoint(ws_url, "CP-002") as cp:
        await cp.boot()

        resp = await api.post(
            "/api/charge-points/CP-002/remote-start", json={"idTag": "DEMO1", "connectorId": 1}
        )
        assert resp.status == 200
        assert await resp.json() == {"status": "Accepted"}
        await asyncio.wait_for(cp.transaction_started.wait(), 2)
        await cp.send_meter_value(500)

        tx_id = cp.transaction_id
        resp = await api.post(
            "/api/charge-points/CP-002/remote-stop", json={"transactionId": tx_id}
        )
        assert await resp.json() == {"status": "Accepted"}
        await asyncio.wait_for(cp.transaction_stopped.wait(), 2)

    tx = central.repository.get_transaction(tx_id)  # type: ignore[arg-type]
    assert tx is not None
    assert tx.stop_reason == "Remote"
    assert tx.energy_wh == 500


async def test_remote_start_on_offline_charge_point(api: TestClient) -> None:
    resp = await api.post("/api/charge-points/NOPE/remote-start", json={"idTag": "DEMO1"})
    assert resp.status == 409


async def test_remote_start_validates_body(api: TestClient) -> None:
    resp = await api.post("/api/charge-points/CP/remote-start", json={"connectorId": 1})
    assert resp.status == 400


async def test_unknown_path_is_rejected(ws_url: str) -> None:
    bad_url = ws_url.replace("/ocpp", "/other/CP-1")
    with pytest.raises(InvalidStatus):
        async with connect(bad_url, subprotocols=["ocpp1.6"]):  # type: ignore[list-item]
            pass


async def test_missing_subprotocol_is_rejected(ws_url: str) -> None:
    with pytest.raises(InvalidStatus) as exc_info:
        async with connect(f"{ws_url}/CP-9"):
            pass
    assert exc_info.value.response.status_code == 400
