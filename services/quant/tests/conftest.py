from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from helpers import make_settings  # noqa: E402
from app.state import build_state  # noqa: E402


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def state(settings):
    st = build_state(settings)
    yield st
    st.db.close()


@pytest.fixture
def app_client(tmp_path):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from helpers import make_settings as ms
    s = ms(tmp_path)
    app = create_app(s)
    with TestClient(app) as client:
        client.headers.update({"X-API-Token": s.api_token})
        yield client, app, s