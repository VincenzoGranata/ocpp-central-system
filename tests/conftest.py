from __future__ import annotations

import pytest

from ocpp_csms.dispatcher import HandlerContext
from ocpp_csms.repository import InMemoryRepository


@pytest.fixture
def repo() -> InMemoryRepository:
    return InMemoryRepository(allowed_id_tags={"TAG-OK"})


@pytest.fixture
def ctx(repo: InMemoryRepository) -> HandlerContext:
    return HandlerContext("CP-TEST", repo)
