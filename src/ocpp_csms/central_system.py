"""WebSocket server that accepts charge points and exposes remote commands."""

from __future__ import annotations

import logging
import re
from http import HTTPStatus
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from .dispatcher import Dispatcher
from .handlers import build_dispatcher
from .repository import InMemoryRepository, Repository
from .session import ChargePointSession

logger = logging.getLogger(__name__)

SUBPROTOCOL = "ocpp1.6"
_PATH_RE = re.compile(r"^/ocpp/(?P<cp_id>[A-Za-z0-9._:-]{1,48})/?$")


class ChargePointNotConnected(LookupError):
    pass


class CentralSystem:
    def __init__(
        self,
        repository: Repository | None = None,
        dispatcher: Dispatcher | None = None,
        call_timeout: float = 30.0,
    ) -> None:
        self.repository: Repository = repository or InMemoryRepository()
        self.dispatcher = dispatcher or build_dispatcher()
        self.call_timeout = call_timeout
        self._sessions: dict[str, ChargePointSession] = {}

    # -- connection lifecycle -----------------------------------------
    @staticmethod
    def _charge_point_id(path: str) -> str | None:
        match = _PATH_RE.match(path.split("?", 1)[0])
        return match["cp_id"] if match else None

    def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        if self._charge_point_id(request.path) is None:
            return connection.respond(HTTPStatus.NOT_FOUND, "Expected /ocpp/{chargePointId}\n")
        return None

    async def _handle(self, connection: ServerConnection) -> None:
        cp_id = self._charge_point_id(connection.request.path)  # type: ignore[union-attr]
        if cp_id is None or connection.subprotocol != SUBPROTOCOL:
            await connection.close(1002, f"Subprotocol {SUBPROTOCOL} required")
            return
        if cp_id in self._sessions:
            logger.info("[%s] new connection supersedes the previous one", cp_id)

        session = ChargePointSession(
            cp_id, connection, self.dispatcher, self.repository, self.call_timeout
        )
        self._sessions[cp_id] = session
        cp = self.repository.get_or_create_charge_point(cp_id)
        cp.connected = True
        logger.info("[%s] connected from %s", cp_id, connection.remote_address)
        try:
            await session.run()
        finally:
            if self._sessions.get(cp_id) is session:
                del self._sessions[cp_id]
                cp.connected = False
            logger.info("[%s] disconnected", cp_id)

    def serve(self, host: str = "0.0.0.0", port: int = 9000) -> Any:
        """Return an async context manager running the WebSocket server."""
        return serve(
            self._handle,
            host,
            port,
            subprotocols=[SUBPROTOCOL],  # type: ignore[list-item]
            process_request=self._process_request,
        )

    # -- remote commands ----------------------------------------------
    def session(self, cp_id: str) -> ChargePointSession:
        try:
            return self._sessions[cp_id]
        except KeyError:
            raise ChargePointNotConnected(cp_id) from None

    @property
    def connected_ids(self) -> list[str]:
        return sorted(self._sessions)

    async def remote_start(self, cp_id: str, id_tag: str, connector_id: int | None = None) -> str:
        payload: dict[str, Any] = {"idTag": id_tag}
        if connector_id is not None:
            payload["connectorId"] = connector_id
        response = await self.session(cp_id).call("RemoteStartTransaction", payload)
        return str(response.get("status", "Rejected"))

    async def remote_stop(self, cp_id: str, transaction_id: int) -> str:
        response = await self.session(cp_id).call(
            "RemoteStopTransaction", {"transactionId": transaction_id}
        )
        return str(response.get("status", "Rejected"))


__all__ = ["SUBPROTOCOL", "CentralSystem", "ChargePointNotConnected"]
