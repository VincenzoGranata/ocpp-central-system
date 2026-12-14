"""Domain model for the central system."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum


def utcnow() -> datetime:
    return datetime.now(UTC)


class ConnectorStatus(StrEnum):
    AVAILABLE = "Available"
    PREPARING = "Preparing"
    CHARGING = "Charging"
    SUSPENDED_EVSE = "SuspendedEVSE"
    SUSPENDED_EV = "SuspendedEV"
    FINISHING = "Finishing"
    RESERVED = "Reserved"
    UNAVAILABLE = "Unavailable"
    FAULTED = "Faulted"


class AuthorizationStatus(StrEnum):
    ACCEPTED = "Accepted"
    BLOCKED = "Blocked"
    EXPIRED = "Expired"
    INVALID = "Invalid"
    CONCURRENT_TX = "ConcurrentTx"


@dataclass(slots=True)
class Connector:
    connector_id: int
    status: ConnectorStatus = ConnectorStatus.UNAVAILABLE
    error_code: str = "NoError"
    updated_at: datetime = field(default_factory=utcnow)


@dataclass(slots=True)
class ChargePoint:
    id: str
    vendor: str = ""
    model: str = ""
    serial_number: str | None = None
    firmware_version: str | None = None
    connected: bool = False
    registered_at: datetime | None = None
    last_heartbeat: datetime | None = None
    connectors: dict[int, Connector] = field(default_factory=dict)

    def connector(self, connector_id: int) -> Connector:
        return self.connectors.setdefault(connector_id, Connector(connector_id))


@dataclass(slots=True)
class Transaction:
    id: int
    charge_point_id: str
    connector_id: int
    id_tag: str
    meter_start: int
    started_at: datetime
    meter_stop: int | None = None
    stopped_at: datetime | None = None
    stop_reason: str | None = None
    last_meter_value: int | None = None

    @property
    def active(self) -> bool:
        return self.stopped_at is None

    @property
    def energy_wh(self) -> int:
        """Energy delivered so far, in Wh."""
        end = self.meter_stop if self.meter_stop is not None else self.last_meter_value
        return max(0, (end if end is not None else self.meter_start) - self.meter_start)
