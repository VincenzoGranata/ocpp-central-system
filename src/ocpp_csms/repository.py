"""In-memory persistence for charge points, transactions and authorization."""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from datetime import datetime
from typing import Protocol

from .models import AuthorizationStatus, ChargePoint, Transaction, utcnow


class Repository(Protocol):
    """Storage port used by handlers; swap for a database-backed adapter."""

    def get_or_create_charge_point(self, cp_id: str) -> ChargePoint: ...
    def get_charge_point(self, cp_id: str) -> ChargePoint | None: ...
    def list_charge_points(self) -> list[ChargePoint]: ...
    def authorize(self, id_tag: str) -> AuthorizationStatus: ...
    def start_transaction(
        self, cp_id: str, connector_id: int, id_tag: str, meter_start: int, timestamp: datetime
    ) -> Transaction: ...
    def get_transaction(self, tx_id: int) -> Transaction | None: ...
    def active_transaction(self, cp_id: str, connector_id: int) -> Transaction | None: ...
    def list_transactions(self, cp_id: str | None = None) -> list[Transaction]: ...


class InMemoryRepository:
    def __init__(self, allowed_id_tags: Iterable[str] = ()) -> None:
        self._charge_points: dict[str, ChargePoint] = {}
        self._transactions: dict[int, Transaction] = {}
        self._allowed_id_tags: set[str] = set(allowed_id_tags)
        self._tx_ids = itertools.count(1)

    # -- charge points -------------------------------------------------
    def get_or_create_charge_point(self, cp_id: str) -> ChargePoint:
        return self._charge_points.setdefault(cp_id, ChargePoint(id=cp_id))

    def get_charge_point(self, cp_id: str) -> ChargePoint | None:
        return self._charge_points.get(cp_id)

    def list_charge_points(self) -> list[ChargePoint]:
        return sorted(self._charge_points.values(), key=lambda cp: cp.id)

    # -- authorization -------------------------------------------------
    def allow_id_tag(self, id_tag: str) -> None:
        self._allowed_id_tags.add(id_tag)

    def authorize(self, id_tag: str) -> AuthorizationStatus:
        if id_tag in self._allowed_id_tags:
            return AuthorizationStatus.ACCEPTED
        return AuthorizationStatus.INVALID

    # -- transactions --------------------------------------------------
    def start_transaction(
        self,
        cp_id: str,
        connector_id: int,
        id_tag: str,
        meter_start: int,
        timestamp: datetime | None = None,
    ) -> Transaction:
        tx = Transaction(
            id=next(self._tx_ids),
            charge_point_id=cp_id,
            connector_id=connector_id,
            id_tag=id_tag,
            meter_start=meter_start,
            started_at=timestamp or utcnow(),
        )
        self._transactions[tx.id] = tx
        return tx

    def get_transaction(self, tx_id: int) -> Transaction | None:
        return self._transactions.get(tx_id)

    def active_transaction(self, cp_id: str, connector_id: int) -> Transaction | None:
        return next(
            (
                tx
                for tx in self._transactions.values()
                if tx.active and tx.charge_point_id == cp_id and tx.connector_id == connector_id
            ),
            None,
        )

    def list_transactions(self, cp_id: str | None = None) -> list[Transaction]:
        return [
            tx
            for tx in self._transactions.values()
            if cp_id is None or tx.charge_point_id == cp_id
        ]
