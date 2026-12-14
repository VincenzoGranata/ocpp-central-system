"""Minimal REST/JSON admin API built on aiohttp."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from aiohttp import web

from .central_system import CentralSystem, ChargePointNotConnected
from .framing import OCPPError
from .models import ChargePoint, Transaction

CENTRAL_KEY = web.AppKey("central_system", CentralSystem)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def serialize_charge_point(cp: ChargePoint) -> dict[str, Any]:
    return {
        "id": cp.id,
        "vendor": cp.vendor,
        "model": cp.model,
        "serialNumber": cp.serial_number,
        "firmwareVersion": cp.firmware_version,
        "connected": cp.connected,
        "registeredAt": _iso(cp.registered_at),
        "lastHeartbeat": _iso(cp.last_heartbeat),
        "connectors": [
            {
                "connectorId": c.connector_id,
                "status": c.status.value,
                "errorCode": c.error_code,
                "updatedAt": _iso(c.updated_at),
            }
            for c in sorted(cp.connectors.values(), key=lambda c: c.connector_id)
        ],
    }


def serialize_transaction(tx: Transaction) -> dict[str, Any]:
    return {
        "id": tx.id,
        "chargePointId": tx.charge_point_id,
        "connectorId": tx.connector_id,
        "idTag": tx.id_tag,
        "meterStart": tx.meter_start,
        "meterStop": tx.meter_stop,
        "startedAt": _iso(tx.started_at),
        "stoppedAt": _iso(tx.stopped_at),
        "stopReason": tx.stop_reason,
        "energyWh": tx.energy_wh,
        "active": tx.active,
    }


async def _json_body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="Body must be valid JSON") from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="Body must be a JSON object")
    return body


async def _run_command(coro: Any) -> web.Response:
    try:
        status = await coro
    except ChargePointNotConnected as exc:
        return web.json_response({"error": f"Charge point {exc} is not connected"}, status=409)
    except TimeoutError:
        return web.json_response({"error": "Charge point did not respond in time"}, status=504)
    except OCPPError as exc:
        return web.json_response({"error": str(exc)}, status=502)
    return web.json_response({"status": status})


async def health(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def list_charge_points(request: web.Request) -> web.Response:
    central = request.app[CENTRAL_KEY]
    return web.json_response(
        [serialize_charge_point(cp) for cp in central.repository.list_charge_points()]
    )


async def get_charge_point(request: web.Request) -> web.Response:
    central = request.app[CENTRAL_KEY]
    cp = central.repository.get_charge_point(request.match_info["cp_id"])
    if cp is None:
        raise web.HTTPNotFound(text="Unknown charge point")
    return web.json_response(serialize_charge_point(cp))


async def list_transactions(request: web.Request) -> web.Response:
    central = request.app[CENTRAL_KEY]
    txs = central.repository.list_transactions(request.query.get("chargePointId"))
    if request.query.get("active") == "true":
        txs = [tx for tx in txs if tx.active]
    return web.json_response([serialize_transaction(tx) for tx in txs])


async def remote_start(request: web.Request) -> web.Response:
    body = await _json_body(request)
    id_tag = body.get("idTag")
    connector_id = body.get("connectorId")
    if not isinstance(id_tag, str) or not id_tag:
        raise web.HTTPBadRequest(text="'idTag' is required")
    if connector_id is not None and not isinstance(connector_id, int):
        raise web.HTTPBadRequest(text="'connectorId' must be an integer")
    central = request.app[CENTRAL_KEY]
    return await _run_command(
        central.remote_start(request.match_info["cp_id"], id_tag, connector_id)
    )


async def remote_stop(request: web.Request) -> web.Response:
    body = await _json_body(request)
    tx_id = body.get("transactionId")
    if not isinstance(tx_id, int):
        raise web.HTTPBadRequest(text="'transactionId' must be an integer")
    central = request.app[CENTRAL_KEY]
    return await _run_command(central.remote_stop(request.match_info["cp_id"], tx_id))


def create_app(central: CentralSystem) -> web.Application:
    app = web.Application()
    app[CENTRAL_KEY] = central
    app.add_routes(
        [
            web.get("/api/health", health),
            web.get("/api/charge-points", list_charge_points),
            web.get("/api/charge-points/{cp_id}", get_charge_point),
            web.post("/api/charge-points/{cp_id}/remote-start", remote_start),
            web.post("/api/charge-points/{cp_id}/remote-stop", remote_stop),
            web.get("/api/transactions", list_transactions),
        ]
    )
    return app
