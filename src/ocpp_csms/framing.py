"""OCPP-J message framing (OCPP 1.6 JSON over WebSocket, section 4).

Every frame is a JSON array whose first element identifies the message type:

* ``[2, uniqueId, action, payload]``                       -> CALL
* ``[3, uniqueId, payload]``                               -> CALLRESULT
* ``[4, uniqueId, errorCode, errorDescription, details]``  -> CALLERROR
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Any


class MessageType(IntEnum):
    CALL = 2
    CALL_RESULT = 3
    CALL_ERROR = 4


class ErrorCode(StrEnum):
    """CALLERROR codes defined by OCPP-J 1.6."""

    NOT_IMPLEMENTED = "NotImplemented"
    NOT_SUPPORTED = "NotSupported"
    INTERNAL_ERROR = "InternalError"
    PROTOCOL_ERROR = "ProtocolError"
    SECURITY_ERROR = "SecurityError"
    FORMATION_VIOLATION = "FormationViolation"
    PROPERTY_CONSTRAINT_VIOLATION = "PropertyConstraintViolation"
    OCCURRENCE_CONSTRAINT_VIOLATION = "OccurenceConstraintViolation"
    TYPE_CONSTRAINT_VIOLATION = "TypeConstraintViolation"
    GENERIC_ERROR = "GenericError"


class OCPPError(Exception):
    """Raised by handlers to produce a CALLERROR response."""

    def __init__(
        self,
        code: ErrorCode,
        description: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(f"{code}: {description}")
        self.code = code
        self.description = description
        self.details = details or {}


class FramingError(OCPPError):
    """Raised when an incoming frame cannot be parsed."""

    def __init__(self, description: str, unique_id: str | None = None) -> None:
        super().__init__(ErrorCode.FORMATION_VIOLATION, description)
        self.unique_id = unique_id


def new_unique_id() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True, slots=True)
class Call:
    action: str
    payload: dict[str, Any] = field(default_factory=dict)
    unique_id: str = field(default_factory=new_unique_id)

    def to_json(self) -> str:
        return json.dumps([MessageType.CALL, self.unique_id, self.action, self.payload])


@dataclass(frozen=True, slots=True)
class CallResult:
    unique_id: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps([MessageType.CALL_RESULT, self.unique_id, self.payload])


@dataclass(frozen=True, slots=True)
class CallError:
    unique_id: str
    error_code: ErrorCode | str
    error_description: str = ""
    error_details: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_exception(cls, unique_id: str, exc: OCPPError) -> CallError:
        return cls(unique_id, exc.code, exc.description, exc.details)

    def to_json(self) -> str:
        return json.dumps(
            [
                MessageType.CALL_ERROR,
                self.unique_id,
                str(self.error_code),
                self.error_description,
                self.error_details,
            ]
        )


Message = Call | CallResult | CallError


def parse(raw: str | bytes) -> Message:
    """Decode a raw WebSocket frame into a typed message.

    Raises :class:`FramingError` when the frame is not a valid OCPP-J message.
    """
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise FramingError(f"Invalid JSON: {exc}") from exc

    if not isinstance(data, list) or len(data) < 3:
        raise FramingError("Frame must be a JSON array with at least 3 elements")

    msg_type, unique_id = data[0], data[1]
    if not isinstance(unique_id, str) or not unique_id or len(unique_id) > 36:
        raise FramingError("uniqueId must be a non-empty string of max 36 characters")

    match msg_type:
        case MessageType.CALL:
            if len(data) != 4 or not isinstance(data[2], str) or not isinstance(data[3], dict):
                raise FramingError("Malformed CALL frame", unique_id)
            return Call(action=data[2], payload=data[3], unique_id=unique_id)
        case MessageType.CALL_RESULT:
            if len(data) != 3 or not isinstance(data[2], dict):
                raise FramingError("Malformed CALLRESULT frame", unique_id)
            return CallResult(unique_id=unique_id, payload=data[2])
        case MessageType.CALL_ERROR:
            if len(data) != 5 or not isinstance(data[2], str):
                raise FramingError("Malformed CALLERROR frame", unique_id)
            details = data[4] if isinstance(data[4], dict) else {}
            return CallError(unique_id, data[2], str(data[3]), details)
        case _:
            raise FramingError(f"Unknown message type: {msg_type!r}", unique_id)
