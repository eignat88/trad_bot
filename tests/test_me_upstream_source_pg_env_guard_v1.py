"""Issue #360 — environment-isolation guards for the PG integration suite.

The real-PostgreSQL suite (``test_me_upstream_source_pg_idle_tx_v1``)
refuses to run unless the target is an EXPLICITLY DESIGNATED local test
PostgreSQL.  These tests pin that refusal logic — they need NO server:

* ``_resolve_test_host``  — external / unknown HOST resolves to None;
* ``_safe_scratch_name``  — only ``me_ups360_it_<hex>`` may be created
  or dropped (injection shapes and production names refused);
* ``_owns_scratch``       — a DROP must belong to the CURRENT run;
* ``_is_designated_test_instance`` — the positive instance marker runs
  BEFORE any CREATE/DROP DATABASE;
* ``_admin_connect``      — refuses every database outside
  {``postgres``} ∪ this run's scratch names;
* ``_server_ok``          — opt-in flag + loopback + marker, else the
  whole integration module skips in SAFE MODE.

Review hardening: loopback alone is never sufficient (an SSH tunnel to
another instance — including Production — is loopback too); the marker
database must be present on the instance itself.
"""
from __future__ import annotations

import pytest

from tests import test_me_upstream_source_pg_idle_tx_v1 as itmod

itmod_pg8000 = itmod.pg8000_dbapi


# ─── HOST resolution ─────────────────────────────────────────────────────


def test_default_host_is_loopback():
    import os

    if "ME_UPS360_PG_IT_HOST" in os.environ:
        pytest.skip("ME_UPS360_PG_IT_HOST explicitly set in this shell")
    assert itmod._resolve_test_host() == "127.0.0.1"


@pytest.mark.parametrize("value", ["localhost", "127.0.0.1", "::1", "[::1]"])
def test_loopback_hosts_are_accepted(monkeypatch, value):
    monkeypatch.setenv("ME_UPS360_PG_IT_HOST", value)
    assert itmod._resolve_test_host() == value.strip().lower()


@pytest.mark.parametrize(
    "value",
    ["8.8.8.8", "db.example.com", "prod-db.internal", "", "  ",
     "127.0.0.1.evil.example", "localhost.evil", "10.0.0.5"],
)
def test_external_hosts_are_refused(monkeypatch, value):
    monkeypatch.setenv("ME_UPS360_PG_IT_HOST", value)
    assert itmod._resolve_test_host() is None


def test_host_env_cannot_bypass_when_unset_defaults_to_loopback(
    monkeypatch,
):
    monkeypatch.delenv("ME_UPS360_PG_IT_HOST", raising=False)
    assert itmod._resolve_test_host() == "127.0.0.1"


# ─── scratch-name and ownership gates ────────────────────────────────────


def test_generated_scratch_name_is_accepted():
    from uuid import uuid4

    name = itmod.SCRATCH_PREFIX + uuid4().hex[:10]
    assert itmod._safe_scratch_name(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "trad_bot",
        "postgres",
        "trad_bot_migration_test",
        "me_ups360_it_",            # empty suffix
        "me_ups360_it_abc",         # too short
        "me_ups360_it_short",       # non-hex characters
        'me_ups360_it_x"; DROP DATABASE trad_bot; --',  # injection shape
        "ME_UPS360_IT_0123456789",  # wrong case / prefix
        "../me_ups360_it_0123456789",
    ],
)
def test_foreign_and_injection_names_are_refused(name):
    assert itmod._safe_scratch_name(name) is False


def test_ownership_requires_current_run_membership():
    name = itmod.SCRATCH_PREFIX + "0123456789"
    assert name not in itmod._CREATED_SCRATCH
    assert itmod._owns_scratch(name) is False

    itmod._CREATED_SCRATCH.add(name)
    try:
        assert itmod._owns_scratch(name) is True
        # Belt and braces: an unsafe name is refused even if somehow
        # present in the run's set.
        itmod._CREATED_SCRATCH.add("trad_bot")
        assert itmod._owns_scratch("trad_bot") is False
    finally:
        itmod._CREATED_SCRATCH.discard(name)
        itmod._CREATED_SCRATCH.discard("trad_bot")
    assert itmod._owns_scratch(name) is False


# ─── designated-instance marker + identity token ─────────────────────────


class _FakeCursor:
    """Routes the three identity queries by SQL substring."""

    def __init__(self, conn: "_FakeConn") -> None:
        self._conn = conn
        self._row = None
        self.executed: list[tuple] = []
        self.closed = False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if "pg_database" in sql:
            self._row = self._conn.marker_row
        elif "pg_control_system" in sql:
            self._row = (self._conn.system_id,)
        elif "server_version" in sql:
            self._row = ("17.2",)
        else:
            self._row = None

    def fetchone(self):
        return self._row

    def close(self):
        self.closed = True


class _FakeConn:
    def __init__(self, marker_row, system_id: str = "7655365611526876052"):
        self.marker_row = marker_row
        self.system_id = system_id
        self.cur = _FakeCursor(self)
        self.closed = False

    def cursor(self):
        return self.cur

    def close(self):
        self.closed = True


def test_marker_query_targets_the_designated_database():
    conn = _FakeConn((1,))
    assert itmod._is_designated_test_instance(conn) is True
    sql, params = conn.cur.executed[0]
    assert "pg_database" in sql
    assert params == (itmod.MARKER_DATABASE,)
    assert conn.cur.closed is True, "marker cursor must be released"


def test_marker_absent_means_not_designated():
    conn = _FakeConn(None)
    assert itmod._is_designated_test_instance(conn) is False
    assert conn.cur.closed is True


def test_marker_database_is_the_repo_designated_test_db():
    assert itmod.MARKER_DATABASE == "trad_bot_migration_test"


def test_instance_token_requires_marker(monkeypatch):
    monkeypatch.setattr(itmod, "HOST", "127.0.0.1")
    monkeypatch.setattr(itmod_pg8000, "connect", lambda **kw: _FakeConn(None))
    assert itmod._instance_token() is None, "marker absent -> no identity"


def test_instance_token_encodes_version_and_system_identifier(monkeypatch):
    monkeypatch.setattr(itmod, "HOST", "127.0.0.1")
    monkeypatch.setattr(
        itmod_pg8000, "connect",
        lambda **kw: _FakeConn((1,), system_id="111"),
    )
    assert (
        itmod._instance_token()
        == f"{itmod.MARKER_DATABASE}|17.2|111"
    )


def test_instance_token_none_when_unreachable(monkeypatch):
    monkeypatch.setattr(itmod, "HOST", "127.0.0.1")

    def _refuse(**kwargs):
        raise ConnectionRefusedError("no server")

    monkeypatch.setattr(itmod_pg8000, "connect", _refuse)
    assert itmod._instance_token() is None


def test_instance_token_none_for_external_host(monkeypatch):
    monkeypatch.setattr(itmod, "HOST", None)

    def _boom(**kwargs):  # pragma: no cover
        raise AssertionError("no connection to a non-loopback host")

    monkeypatch.setattr(itmod_pg8000, "connect", _boom)
    assert itmod._instance_token() is None


def test_admin_ops_reverify_instance_identity(monkeypatch):
    """Pre-merge gate §2: identity is re-checked IMMEDIATELY before each
    admin operation — a marker-only match is not enough; the system
    identifier must be the SAME instance captured at the module gate."""
    monkeypatch.setattr(itmod, "HOST", "127.0.0.1")
    monkeypatch.setattr(
        itmod, "_INSTANCE_TOKEN",
        f"{itmod.MARKER_DATABASE}|17.2|111",
    )

    # Same instance -> admin operation allowed.
    monkeypatch.setattr(
        itmod_pg8000, "connect",
        lambda **kw: _FakeConn((1,), system_id="111"),
    )
    assert itmod._require_designated_instance() is True

    # A DIFFERENT instance behind the same loopback (e.g. a tunnel that
    # appeared mid-run) -> refused.
    monkeypatch.setattr(
        itmod_pg8000, "connect",
        lambda **kw: _FakeConn((1,), system_id="222"),
    )
    assert itmod._require_designated_instance() is False

    # Marker disappeared -> refused.
    monkeypatch.setattr(itmod_pg8000, "connect", lambda **kw: _FakeConn(None))
    assert itmod._require_designated_instance() is False

    # No gate token at all -> refused.
    monkeypatch.setattr(itmod, "_INSTANCE_TOKEN", None)
    assert itmod._require_designated_instance() is False


# ─── admin-connect refusal + safe-mode gate ──────────────────────────────


def test_admin_connect_refuses_foreign_database(monkeypatch):
    def _boom(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("a connection must NOT be opened")

    monkeypatch.setattr(itmod_pg8000, "connect", _boom)
    with pytest.raises(RuntimeError, match="refusing to open"):
        itmod._admin_connect("trad_bot")
    with pytest.raises(RuntimeError, match="refusing to open"):
        itmod._admin_connect("crypto_trading")
    with pytest.raises(RuntimeError, match="refusing to open"):
        itmod._admin_connect('me_ups360_it_x"; DROP DATABASE trad_bot; --')


def test_admin_connect_refuses_valid_format_foreign_scratch(monkeypatch):
    """Pre-merge gate §2: a name that is PERFECTLY valid by format but
    not owned by the current run must still be refused — ownership, not
    format, is the gate."""
    def _boom(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("a connection must NOT be opened")

    monkeypatch.setattr(itmod_pg8000, "connect", _boom)
    foreign = itmod.SCRATCH_PREFIX + "fedcba9876"
    assert itmod._safe_scratch_name(foreign) is True  # valid BY FORMAT
    assert foreign not in itmod._CREATED_SCRATCH      # but NOT ours
    with pytest.raises(RuntimeError, match="not owned by the current"):
        itmod._admin_connect(foreign)


def test_admin_connect_allows_postgres_and_owned_scratch(monkeypatch):
    sentinel = object()
    seen: list[tuple] = []

    def _fake_connect(**kwargs):
        seen.append(kwargs)
        return sentinel

    monkeypatch.setattr(itmod_pg8000, "connect", _fake_connect)
    assert itmod._admin_connect("postgres") is sentinel
    owned = itmod.SCRATCH_PREFIX + "0123456789"
    itmod._CREATED_SCRATCH.add(owned)   # created by THIS run
    try:
        assert itmod._admin_connect(owned) is sentinel
    finally:
        itmod._CREATED_SCRATCH.discard(owned)
    assert [k["database"] for k in seen] == ["postgres", owned]


def test_server_ok_false_without_opt_in_flag(monkeypatch):
    monkeypatch.delenv("ME_UPS360_PG_IT", raising=False)
    monkeypatch.setattr(itmod, "_INSTANCE_TOKEN", None)

    def _boom(*args, **kwargs):  # pragma: no cover
        raise AssertionError("no connection without the opt-in flag")

    monkeypatch.setattr(itmod_pg8000, "connect", _boom)
    assert itmod._server_ok() is False


def test_server_ok_false_for_non_loopback_host(monkeypatch):
    monkeypatch.setenv("ME_UPS360_PG_IT", "1")
    monkeypatch.setattr(itmod, "HOST", None)  # external host resolution
    monkeypatch.setattr(itmod, "_INSTANCE_TOKEN", None)

    def _boom(*args, **kwargs):  # pragma: no cover
        raise AssertionError("no connection to a non-loopback host")

    monkeypatch.setattr(itmod_pg8000, "connect", _boom)
    assert itmod._server_ok() is False


def test_server_ok_requires_the_designated_instance_marker(monkeypatch):
    monkeypatch.setenv("ME_UPS360_PG_IT", "1")
    monkeypatch.setattr(itmod, "HOST", "127.0.0.1")
    monkeypatch.setattr(itmod, "_INSTANCE_TOKEN", None)

    # Loopback reachable, but the marker is ABSENT -> safe mode.
    absent = _FakeConn(None)
    monkeypatch.setattr(itmod_pg8000, "connect", lambda **kw: absent)
    assert itmod._server_ok() is False
    assert absent.closed is True, "probe connection must always close"

    # Marker present + identity captured -> designated test instance.
    present = _FakeConn((1,), system_id="111")
    monkeypatch.setattr(itmod_pg8000, "connect", lambda **kw: present)
    assert itmod._server_ok() is True
    assert present.closed is True, "probe connection must always close"
    assert itmod._INSTANCE_TOKEN == f"{itmod.MARKER_DATABASE}|17.2|111"


def test_unreachable_server_fails_closed(monkeypatch):
    monkeypatch.setenv("ME_UPS360_PG_IT", "1")
    monkeypatch.setattr(itmod, "HOST", "127.0.0.1")
    monkeypatch.setattr(itmod, "_INSTANCE_TOKEN", None)

    def _refuse(**kwargs):
        raise ConnectionRefusedError("no server")

    monkeypatch.setattr(itmod_pg8000, "connect", _refuse)
    assert itmod._server_ok() is False
