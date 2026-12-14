"""Handlers for charge-point-initiated OCPP 1.6 operations."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .dispatcher import Dispatcher, HandlerContext, Payload
from .framing import ErrorCode, OCPPError
from .models import AuthorizationStatus, ConnectorStatus, utcnow

HEARTBEAT_INTERVAL_S = 300
ENERGY_MEASURAND = "Energy.Active.Import.Register"


def _now_iso() -> str:
    return utcnow().isoformat().replace("+00:00", "Z")


def _parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise OCPPError(ErrorCode.TYPE_CONSTRAINT_VIOLATION, "timestamp must be a string")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise OCPPError(ErrorCode.TYPE_CONSTRAINT_VIOLATION, f"Bad timestamp {value!r}") from exc


def _require(payload: Payload, key: str, kind: type) -> Any:
    if key not in payload:
        raise OCPPError(ErrorCode.OCCURRENCE_CONSTRAINT_VIOLATION, f"Missing field {key!r}")
    value = payload[key]
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise OCPPError(ErrorCode.TYPE_CONSTRAINT_VIOLATION, f"Field {key!r} has wrong type")
    return value


def _energy_wh(sampled: dict[str, Any]) -> int | None:
    """Extract an energy register reading in Wh from a sampledValue entry."""
    if sampled.get("measurand", ENERGY_MEASURAND) != ENERGY_MEASURAND:
        return None
    value = float(sampled["value"])
    if sampled.get("unit", "Wh") == "kWh":
        value *= 1000
    return round(value)


def build_dispatcher() -> Dispatcher:
    dispatcher = Dispatcher()

    @dispatcher.register("BootNotification")
    async def boot_notification(ctx: HandlerContext, payload: Payload) -> Payload:
        cp = ctx.repository.get_or_create_charge_point(ctx.charge_point_id)
        cp.vendor = _require(payload, "chargePointVendor", str)
        cp.model = _require(payload, "chargePointModel", str)
        cp.serial_number = payload.get("chargePointSerialNumber")
        cp.firmware_version = payload.get("firmwareVersion")
        cp.registered_at = utcnow()
        return {"status": "Accepted", "currentTime": _now_iso(), "interval": HEARTBEAT_INTERVAL_S}

    @dispatcher.register("Heartbeat")
    async def heartbeat(ctx: HandlerContext, payload: Payload) -> Payload:
        cp = ctx.repository.get_or_create_charge_point(ctx.charge_point_id)
        cp.last_heartbeat = utcnow()
        return {"currentTime": _now_iso()}

    @dispatcher.register("StatusNotification")
    async def status_notification(ctx: HandlerContext, payload: Payload) -> Payload:
        connector_id = _require(payload, "connectorId", int)
        try:
            status = ConnectorStatus(_require(payload, "status", str))
        except ValueError as exc:
            raise OCPPError(ErrorCode.PROPERTY_CONSTRAINT_VIOLATION, "Unknown status") from exc
        cp = ctx.repository.get_or_create_charge_point(ctx.charge_point_id)
        connector = cp.connector(connector_id)
        connector.status = status
        connector.error_code = payload.get("errorCode", "NoError")
        connector.updated_at = utcnow()
        return {}

    @dispatcher.register("Authorize")
    async def authorize(ctx: HandlerContext, payload: Payload) -> Payload:
        status = ctx.repository.authorize(_require(payload, "idTag", str))
        return {"idTagInfo": {"status": status.value}}

    @dispatcher.register("StartTransaction")
    async def start_transaction(ctx: HandlerContext, payload: Payload) -> Payload:
        connector_id = _require(payload, "connectorId", int)
        id_tag = _require(payload, "idTag", str)
        meter_start = _require(payload, "meterStart", int)
        timestamp = _parse_timestamp(payload.get("timestamp"))

        repo = ctx.repository
        status = repo.authorize(id_tag)
        if status is AuthorizationStatus.ACCEPTED and repo.active_transaction(
            ctx.charge_point_id, connector_id
        ):
            status = AuthorizationStatus.CONCURRENT_TX

        # OCPP requires a transactionId even when the idTag is rejected.
        tx = repo.start_transaction(
            ctx.charge_point_id, connector_id, id_tag, meter_start, timestamp
        )
        if status is not AuthorizationStatus.ACCEPTED:
            tx.meter_stop, tx.stopped_at, tx.stop_reason = meter_start, timestamp, "DeAuthorized"
        return {"transactionId": tx.id, "idTagInfo": {"status": status.value}}

    @dispatcher.register("StopTransaction")
    async def stop_transaction(ctx: HandlerContext, payload: Payload) -> Payload:
        tx_id = _require(payload, "transactionId", int)
        tx = ctx.repository.get_transaction(tx_id)
        if tx is None or tx.charge_point_id != ctx.charge_point_id:
            raise OCPPError(ErrorCode.PROPERTY_CONSTRAINT_VIOLATION, f"Unknown transaction {tx_id}")
        if tx.active:
            tx.meter_stop = _require(payload, "meterStop", int)
            tx.stopped_at = _parse_timestamp(payload.get("timestamp"))
            tx.stop_reason = payload.get("reason", "Local")
        response: Payload = {}
        if id_tag := payload.get("idTag"):
            response["idTagInfo"] = {"status": ctx.repository.authorize(id_tag).value}
        return response

    @dispatcher.register("MeterValues")
    async def meter_values(ctx: HandlerContext, payload: Payload) -> Payload:
        _require(payload, "connectorId", int)
        tx_id = payload.get("transactionId")
        tx = ctx.repository.get_transaction(tx_id) if isinstance(tx_id, int) else None
        if tx is None or not tx.active:
            return {}
        for meter_value in _require(payload, "meterValue", list):
            for sampled in meter_value.get("sampledValue", []):
                reading = _energy_wh(sampled)
                if reading is not None and reading >= tx.meter_start:
                    tx.last_meter_value = reading
        return {}

    return dispatcher
