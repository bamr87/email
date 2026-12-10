from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Run from a checkout without installing: `pytest` finds src/ either way.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fleetmail.config import Settings  # noqa: E402
from fleetmail.service import MailService  # noqa: E402
from fleetmail.store import Store  # noqa: E402


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # Port 0: the system picks free ports, so tests never collide with a
    # running server or with each other.
    return Settings(data_dir=tmp_path, smtp_port=0, http_port=0)


@pytest.fixture
def service(settings: Settings) -> MailService:
    store = Store(settings.db_path)
    yield MailService(settings, store)
    store.close()
