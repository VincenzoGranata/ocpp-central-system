from __future__ import annotations

from typing import Any

import pytest

from ocpp_csms.dispatcher import Dispatcher, HandlerContext
from ocpp_csms.framing import Call, CallError, CallResult
from ocpp_csms.handlers import build_dispatcher
from ocpp_csms.models import ConnectorStatus
from ocpp_csms.repository import InMemoryRepository

TS = "2025-03-01T10:00:00Z"


@pytest.fixture
def dispatcher() -> Dispatcher:
    return build_dispatcher()


async def call(
    dispatcher: Dispatcher, ctx: HandlerContext, action: str, payload: dict[str, Any]
) -> dict[str, Any]:
    response = await dispatcher.dispatch(ctx, Call(action, payload))
    assert isinstance(response, CallResult), response
    return response.payload


async def call_error(
    dispatcher: Dispatcher, ctx: HandlerContext, action: str, payload: dict[str, Any]
) -> CallError:
    response = await dispatcher.dispatch(ctx, Call(action, payload))
    assert isinstance(response, CallError), response
    return response


def test_all_core_actions_registered(dispatcher: Dispatcher) -> None:
    assert dispatcher.actions == {
        "BootNotification",
        "Heartbeat",
        "StatusNotification",
        "Authorize",
        "StartTransaction",
        "StopTransaction",
        "MeterValues",
    }


def test_duplicate_registration_rejected(dispatcher: Dispatcher) -> None:
    with pytest.raises(ValueError):
        dispatcher.register("Heartbeat")(lambda ctx, p: None)  # type: ignore[arg-type,return-value]


async def test_boot_notification_registers_charge_point(
    dispatcher: Dispatcher, ctx: HandlerContext, repo: InMemoryRepository
) -> None:
    result = await call(
        dispatcher,
        ctx,
        "BootNotification",
        {"chargePointVendor": "Acme", "chargePointModel": "X1", "firmwareVersion": "1.2"},
    )
    assert result["status"] == "Accepted"
    assert result["interval"] > 0
    cp = repo.get_charge_point("CP-TEST")
    assert cp is not None
    assert (cp.vendor, cp.model, cp.firmware_version) == ("Acme", "X1", "1.2")


async def test_boot_notification_missing_field(dispatcher: Dispatcher, ctx: HandlerContext) -> None:
    error = await call_error(dispatcher, ctx, "BootNotification", {"chargePointVendor": "Acme"})
    assert error.error_code == "OccurenceConstraintViolation"


async def test_heartbeat_updates_timestamp(
    dispatcher: Dispatcher, ctx: HandlerContext, repo: InMemoryRepository
) -> None:
    result = await call(dispatcher, ctx, "Heartbeat", {})
    assert result["currentTime"].endswith("Z")
    assert repo.get_or_create_charge_point("CP-TEST").last_heartbeat is not None


async def test_status_notification(
    dispatcher: Dispatcher, ctx: HandlerContext, repo: InMemoryRepository
) -> None:
    await call(
        dispatcher,
        ctx,
        "StatusNotification",
        {"connectorId": 1, "errorCode": "NoError", "status": "Charging"},
    )
    cp = repo.get_or_create_charge_point("CP-TEST")
    assert cp.connectors[1].status is ConnectorStatus.CHARGING


async def test_status_notification_rejects_unknown_status(
    dispatcher: Dispatcher, ctx: HandlerContext
) -> None:
    error = await call_error(
        dispatcher,
        ctx,
        "StatusNotification",
        {"connectorId": 1, "errorCode": "NoError", "status": "Flying"},
    )
    assert error.error_code == "PropertyConstraintViolation"


@pytest.mark.parametrize(("tag", "expected"), [("TAG-OK", "Accepted"), ("TAG-NO", "Invalid")])
async def test_authorize(
    dispatcher: Dispatcher, ctx: HandlerContext, tag: str, expected: str
) -> None:
    result = await call(dispatcher, ctx, "Authorize", {"idTag": tag})
    assert result == {"idTagInfo": {"status": expected}}


async def test_full_transaction_lifecycle(
    dispatcher: Dispatcher, ctx: HandlerContext, repo: InMemoryRepository
) -> None:
    started = await call(
        dispatcher,
        ctx,
        "StartTransaction",
        {"connectorId": 1, "idTag": "TAG-OK", "meterStart": 1000, "timestamp": TS},
    )
    assert started["idTagInfo"]["status"] == "Accepted"
    tx_id = started["transactionId"]

    await call(
        dispatcher,
        ctx,
        "MeterValues",
        {
            "connectorId": 1,
            "transactionId": tx_id,
            "meterValue": [{"timestamp": TS, "sampledValue": [{"value": "1.75", "unit": "kWh"}]}],
        },
    )
    tx = repo.get_transaction(tx_id)
    assert tx is not None
    assert tx.energy_wh == 750

    await call(
        dispatcher,
        ctx,
        "StopTransaction",
        {"transactionId": tx_id, "meterStop": 2000, "timestamp": TS, "reason": "EVDisconnected"},
    )
    assert not tx.active
    assert tx.energy_wh == 1000
    assert tx.stop_reason == "EVDisconnected"


async def test_meter_values_ignore_other_measurands(
    dispatcher: Dispatcher, ctx: HandlerContext, repo: InMemoryRepository
) -> None:
    tx = repo.start_transaction("CP-TEST", 1, "TAG-OK", 0)
    await call(
        dispatcher,
        ctx,
        "MeterValues",
        {
            "connectorId": 1,
            "transactionId": tx.id,
            "meterValue": [
                {
                    "timestamp": TS,
                    "sampledValue": [{"value": "16", "measurand": "Current.Import", "unit": "A"}],
                }
            ],
        },
    )
    assert tx.energy_wh == 0


async def test_start_transaction_with_unknown_tag(
    dispatcher: Dispatcher, ctx: HandlerContext, repo: InMemoryRepository
) -> None:
    result = await call(
        dispatcher,
        ctx,
        "StartTransaction",
        {"connectorId": 1, "idTag": "TAG-NO", "meterStart": 0, "timestamp": TS},
    )
    assert result["idTagInfo"]["status"] == "Invalid"
    assert repo.active_transaction("CP-TEST", 1) is None


async def test_concurrent_transaction_rejected(dispatcher: Dispatcher, ctx: HandlerContext) -> None:
    payload = {"connectorId": 1, "idTag": "TAG-OK", "meterStart": 0, "timestamp": TS}
    await call(dispatcher, ctx, "StartTransaction", payload)
    second = await call(dispatcher, ctx, "StartTransaction", payload)
    assert second["idTagInfo"]["status"] == "ConcurrentTx"


async def test_stop_unknown_transaction(dispatcher: Dispatcher, ctx: HandlerContext) -> None:
    error = await call_error(
        dispatcher, ctx, "StopTransaction", {"transactionId": 99, "meterStop": 0, "timestamp": TS}
    )
    assert error.error_code == "PropertyConstraintViolation"


async def test_unknown_action_not_implemented(dispatcher: Dispatcher, ctx: HandlerContext) -> None:
    error = await call_error(dispatcher, ctx, "DataTransfer", {})
    assert error.error_code == "NotImplemented"


async def test_bad_timestamp(dispatcher: Dispatcher, ctx: HandlerContext) -> None:
    error = await call_error(
        dispatcher,
        ctx,
        "StartTransaction",
        {"connectorId": 1, "idTag": "TAG-OK", "meterStart": 0, "timestamp": "yesterday"},
    )
    assert error.error_code == "TypeConstraintViolation"
