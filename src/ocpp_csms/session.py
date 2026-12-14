"""A single charge point connection: inbound dispatch and outbound calls."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any, Protocol

from .dispatcher import Dispatcher, HandlerContext
from .framing import Call, CallError, CallResult, FramingError, OCPPError, parse
from .repository import Repository

logger = logging.getLogger(__name__)


class Connection(Protocol):
    """Subset of a WebSocket connection used by a session."""

    async def send(self, message: str) -> None: ...
    def __aiter__(self) -> AsyncIterator[str | bytes]: ...


class ChargePointSession:
    def __init__(
        self,
        charge_point_id: str,
        connection: Connection,
        dispatcher: Dispatcher,
        repository: Repository,
        call_timeout: float = 30.0,
    ) -> None:
        self.charge_point_id = charge_point_id
        self._connection = connection
        self._dispatcher = dispatcher
        self._ctx = HandlerContext(charge_point_id, repository)
        self._call_timeout = call_timeout
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # OCPP-J allows only one outstanding CALL per direction.
        self._call_lock = asyncio.Lock()

    async def run(self) -> None:
        """Process incoming frames until the connection closes."""
        try:
            async for raw in self._connection:
                await self._on_frame(raw)
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("Charge point disconnected"))
            self._pending.clear()

    async def _on_frame(self, raw: str | bytes) -> None:
        try:
            message = parse(raw)
        except FramingError as exc:
            logger.warning("[%s] invalid frame: %s", self.charge_point_id, exc.description)
            if exc.unique_id:
                await self._connection.send(CallError.from_exception(exc.unique_id, exc).to_json())
            return

        if isinstance(message, Call):
            logger.debug("[%s] <- %s", self.charge_point_id, message.action)
            response = await self._dispatcher.dispatch(self._ctx, message)
            await self._connection.send(response.to_json())
            return

        future = self._pending.pop(message.unique_id, None)
        if future is None or future.done():
            logger.warning("[%s] unexpected response %s", self.charge_point_id, message.unique_id)
        elif isinstance(message, CallResult):
            future.set_result(message.payload)
        else:
            future.set_exception(
                OCPPError(message.error_code, message.error_description, message.error_details)  # type: ignore[arg-type]
            )

    async def call(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Send a CALL to the charge point and wait for its CALLRESULT payload.

        Raises :class:`OCPPError` on CALLERROR and :class:`TimeoutError` on timeout.
        """
        async with self._call_lock:
            call = Call(action, payload)
            future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self._pending[call.unique_id] = future
            try:
                await self._connection.send(call.to_json())
                return await asyncio.wait_for(future, self._call_timeout)
            finally:
                self._pending.pop(call.unique_id, None)
