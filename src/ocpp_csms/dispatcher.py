"""Action dispatcher: maps incoming CALL actions to handler coroutines."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .framing import Call, CallError, CallResult, ErrorCode, OCPPError
from .repository import Repository

logger = logging.getLogger(__name__)

Payload = dict[str, Any]


@dataclass(frozen=True, slots=True)
class HandlerContext:
    """Everything a handler needs to know about the calling charge point."""

    charge_point_id: str
    repository: Repository


Handler = Callable[[HandlerContext, Payload], Awaitable[Payload]]


class Dispatcher:
    """Registry of action handlers (command pattern)."""

    def __init__(self) -> None:
        self._handlers: dict[str, Handler] = {}

    def register(self, action: str) -> Callable[[Handler], Handler]:
        def decorator(func: Handler) -> Handler:
            if action in self._handlers:
                raise ValueError(f"Handler already registered for {action!r}")
            self._handlers[action] = func
            return func

        return decorator

    @property
    def actions(self) -> frozenset[str]:
        return frozenset(self._handlers)

    async def dispatch(self, ctx: HandlerContext, call: Call) -> CallResult | CallError:
        handler = self._handlers.get(call.action)
        if handler is None:
            return CallError(
                call.unique_id, ErrorCode.NOT_IMPLEMENTED, f"Unsupported action {call.action!r}"
            )
        try:
            payload = await handler(ctx, call.payload)
        except OCPPError as exc:
            return CallError.from_exception(call.unique_id, exc)
        except (KeyError, TypeError, ValueError) as exc:
            return CallError(
                call.unique_id, ErrorCode.FORMATION_VIOLATION, f"Invalid payload: {exc}"
            )
        except Exception:
            logger.exception("Handler for %s failed", call.action)
            return CallError(call.unique_id, ErrorCode.INTERNAL_ERROR, "Internal error")
        return CallResult(call.unique_id, payload)
