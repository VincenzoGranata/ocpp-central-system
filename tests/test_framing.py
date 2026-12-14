from __future__ import annotations

import json

import pytest

from ocpp_csms.framing import (
    Call,
    CallError,
    CallResult,
    ErrorCode,
    FramingError,
    MessageType,
    parse,
)


def test_call_roundtrip() -> None:
    call = Call("Heartbeat", {}, unique_id="abc")
    assert json.loads(call.to_json()) == [2, "abc", "Heartbeat", {}]
    assert parse(call.to_json()) == call


def test_call_result_roundtrip() -> None:
    result = CallResult("abc", {"currentTime": "2025-01-01T00:00:00Z"})
    assert parse(result.to_json()) == result


def test_call_error_roundtrip() -> None:
    error = CallError("abc", ErrorCode.NOT_IMPLEMENTED, "nope", {"hint": 1})
    decoded = parse(error.to_json())
    assert isinstance(decoded, CallError)
    assert decoded.error_code == "NotImplemented"
    assert decoded.error_details == {"hint": 1}


def test_unique_ids_are_generated() -> None:
    assert Call("Heartbeat").unique_id != Call("Heartbeat").unique_id


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "{}",
        "[2]",
        '[2, "", "Heartbeat", {}]',
        '[2, "id", "Heartbeat"]',
        '[2, "id", 5, {}]',
        '[3, "id", []]',
        '[4, "id", "GenericError"]',
        '[9, "id", {}]',
        json.dumps([MessageType.CALL, "x" * 37, "Heartbeat", {}]),
    ],
)
def test_invalid_frames_raise(raw: str) -> None:
    with pytest.raises(FramingError) as exc_info:
        parse(raw)
    assert exc_info.value.code is ErrorCode.FORMATION_VIOLATION


def test_framing_error_keeps_unique_id_when_known() -> None:
    with pytest.raises(FramingError) as exc_info:
        parse('[2, "id-1", "Heartbeat"]')
    assert exc_info.value.unique_id == "id-1"
