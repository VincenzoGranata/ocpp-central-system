"""A scripted OCPP 1.6-J charge point for demos and integration tests.

Usage::

    python -m simulator.charge_point --url ws://localhost:9000/ocpp --id CP-001 --id-tag DEMO1
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from typing import Any

from websockets.asyncio.client import ClientConnection, connect

from ocpp_csms.framing import Call, CallError, CallResult, OCPPError, parse

logger = logging.getLogger("simulator")


def now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class SimulatedChargePoint:
    """Single-connector charge point that answers remote commands."""

    def __init__(
        self,
        base_url: str,
        charge_point_id: str,
        *,
        vendor: str = "OpenCharge",
        model: str = "SimBox 22",
        meter_wh: int = 0,
        timeout: float = 10.0,
    ) -> None:
        self.url = f"{base_url.rstrip('/')}/{charge_point_id}"
        self.charge_point_id = charge_point_id
        self.vendor = vendor
        self.model = model
        self.meter_wh = meter_wh
        self.timeout = timeout
        self.transaction_id: int | None = None
        self._ws: ClientConnection | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._reader: asyncio.Task[None] | None = None
        self._background: set[asyncio.Task[Any]] = set()
        self.transaction_started = asyncio.Event()
        self.transaction_stopped = asyncio.Event()

    # -- connection ----------------------------------------------------
    async def __aenter__(self) -> SimulatedChargePoint:
        self._ws = await connect(self.url, subprotocols=["ocpp1.6"])  # type: ignore[list-item]
        self._reader = asyncio.create_task(self._read_loop())
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._reader:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
        for task in self._background:
            task.cancel()
        if self._ws:
            await self._ws.close()

    async def _read_loop(self) -> None:
        assert self._ws is not None
        async for raw in self._ws:
            message = parse(raw)
            if isinstance(message, Call):
                response = await self._on_call(message)
                await self._ws.send(response.to_json())
                continue
            future = self._pending.pop(message.unique_id, None)
            if future is None or future.done():
                continue
            if isinstance(message, CallResult):
                future.set_result(message.payload)
            else:
                future.set_exception(
                    OCPPError(message.error_code, message.error_description)  # type: ignore[arg-type]
                )

    async def call(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert self._ws is not None, "not connected"
        call = Call(action, payload)
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[call.unique_id] = future
        await self._ws.send(call.to_json())
        logger.info("[%s] -> %s %s", self.charge_point_id, action, payload)
        result = await asyncio.wait_for(future, self.timeout)
        logger.info("[%s] <- %s", self.charge_point_id, result)
        return result

    # -- remote commands -----------------------------------------------
    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _on_call(self, call: Call) -> CallResult | CallError:
        logger.info("[%s] <- remote %s %s", self.charge_point_id, call.action, call.payload)
        if call.action == "RemoteStartTransaction":
            if self.transaction_id is not None:
                return CallResult(call.unique_id, {"status": "Rejected"})
            self._spawn(self.start_transaction(call.payload["idTag"]))
            return CallResult(call.unique_id, {"status": "Accepted"})
        if call.action == "RemoteStopTransaction":
            if call.payload.get("transactionId") != self.transaction_id:
                return CallResult(call.unique_id, {"status": "Rejected"})
            self._spawn(self.stop_transaction(reason="Remote"))
            return CallResult(call.unique_id, {"status": "Accepted"})
        return CallError(call.unique_id, "NotImplemented", f"{call.action} not supported")

    # -- charge point operations ---------------------------------------
    async def boot(self) -> dict[str, Any]:
        result = await self.call(
            "BootNotification", {"chargePointVendor": self.vendor, "chargePointModel": self.model}
        )
        await self.status("Available")
        return result

    async def heartbeat(self) -> dict[str, Any]:
        return await self.call("Heartbeat", {})

    async def status(self, status: str, connector_id: int = 1) -> None:
        await self.call(
            "StatusNotification",
            {"connectorId": connector_id, "errorCode": "NoError", "status": status},
        )

    async def authorize(self, id_tag: str) -> str:
        result = await self.call("Authorize", {"idTag": id_tag})
        return str(result["idTagInfo"]["status"])

    async def start_transaction(self, id_tag: str, connector_id: int = 1) -> int | None:
        await self.status("Preparing", connector_id)
        result = await self.call(
            "StartTransaction",
            {
                "connectorId": connector_id,
                "idTag": id_tag,
                "meterStart": self.meter_wh,
                "timestamp": now_iso(),
            },
        )
        if result["idTagInfo"]["status"] != "Accepted":
            await self.status("Available", connector_id)
            return None
        self.transaction_id = int(result["transactionId"])
        await self.status("Charging", connector_id)
        self.transaction_started.set()
        return self.transaction_id

    async def send_meter_value(self, delta_wh: int, connector_id: int = 1) -> None:
        self.meter_wh += delta_wh
        await self.call(
            "MeterValues",
            {
                "connectorId": connector_id,
                "transactionId": self.transaction_id,
                "meterValue": [
                    {
                        "timestamp": now_iso(),
                        "sampledValue": [
                            {
                                "value": str(self.meter_wh),
                                "measurand": "Energy.Active.Import.Register",
                                "unit": "Wh",
                            }
                        ],
                    }
                ],
            },
        )

    async def stop_transaction(self, reason: str = "Local", connector_id: int = 1) -> None:
        if self.transaction_id is None:
            return
        await self.status("Finishing", connector_id)
        await self.call(
            "StopTransaction",
            {
                "transactionId": self.transaction_id,
                "meterStop": self.meter_wh,
                "timestamp": now_iso(),
                "reason": reason,
            },
        )
        self.transaction_id = None
        await self.status("Available", connector_id)
        self.transaction_stopped.set()

    async def run_session(
        self, id_tag: str, samples: int = 5, delta_wh: int = 250, interval: float = 1.0
    ) -> None:
        """Boot, authorize, charge for a few meter samples, then stop."""
        await self.boot()
        if await self.authorize(id_tag) != "Accepted":
            logger.warning("[%s] idTag %s rejected", self.charge_point_id, id_tag)
            return
        if await self.start_transaction(id_tag) is None:
            return
        for _ in range(samples):
            await asyncio.sleep(interval)
            await self.send_meter_value(delta_wh)
        await self.stop_transaction()


async def _main() -> None:
    parser = argparse.ArgumentParser(description="OCPP 1.6-J charge point simulator")
    parser.add_argument("--url", default="ws://localhost:9000/ocpp")
    parser.add_argument("--id", default="CP-001", dest="cp_id")
    parser.add_argument("--id-tag", default="DEMO1")
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument(
        "--wait-remote",
        action="store_true",
        help="Boot and wait for RemoteStart/RemoteStop instead of a scripted session",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    async with SimulatedChargePoint(args.url, args.cp_id) as cp:
        if not args.wait_remote:
            await cp.run_session(args.id_tag, samples=args.samples, interval=args.interval)
            return
        await cp.boot()
        while True:
            await asyncio.sleep(args.interval)
            if cp.transaction_id is not None:
                await cp.send_meter_value(250)
            else:
                await cp.heartbeat()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main())
