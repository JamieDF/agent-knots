"""Shared test fixtures for storage isolation."""

import pytest


@pytest.fixture(autouse=True)
def _isolate_agent_knots_home(tmp_path_factory, monkeypatch):
    """Every test gets its own AGENT_KNOTS_HOME unless it sets one itself.

    Without this, any test that touched a store without its own fixture
    wrote into the real ~/.agent-knots (state.db, wastebin, workdirs).
    Session persistence makes that far more common, so isolate by default.
    """
    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path_factory.mktemp("akhome")))
    from agent_knots.storage import reset_stores

    reset_stores()
    yield


@pytest.fixture(autouse=True)
def _reset_storage_between_tests(monkeypatch):
    """Close SQLite connections and drop cached stores after each test.

    Tests that set AGENT_KNOTS_HOME call reset_stores() in their own
    fixture setup too; this autouse hook catches everything else so a
    prior test's module-level connection never leaks into the next one.
    """
    yield
    from agent_knots.storage import reset_stores

    reset_stores()
