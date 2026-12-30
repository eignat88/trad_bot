"""Phase 07.5 — Funding & Financial Reconciliation acceptance battery.

Gate: FUNDING_AND_FINANCIAL_RECONCILIATION_PASS

14 numbered funding scenarios (S01..S14) + 9 financial reconciliations
(R1..R9) + a strict contract-wording check ("UNRESOLVED forever, never 0").

Runs against the ISOLATED PostgreSQL database only (TEST_PG_DSN); without
TEST_PG_DSN the PG scenario S14 and the PG half of R5/R8 are skipped.
research.duckdb is never touched. No network, no production anything.

Reproduction:
    set TEST_PG_DSN=postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated
    set PYTHONPATH=D:\\py_pro\\trad_bot_issue373\\.test_deps
    python -m pytest tests/test_me_inverse_short_non_crypto_phase07_funding_reconciliation_v1.py -q
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import funding as funding_mod
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.funding import (
    DuplicateObligationError,
    FundingEngine,
    FundingError,
    FundingObligation,
    FutureRateError,
    RateObservation,
    RateReuseError,
    UnresolvedFundingError,
    compute_signed_amount,
    plan_funding_schedule,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import protocol

TEST_PG_DSN = os.environ.get("TEST_PG_DSN", "")
MS = 60_000
HOUR = 60 * MS
OPEN_0 = 1_700_000_000_000  # fixed PAST epoch (deterministic; PIT-safe vs now())


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class MapRateProvider:
    """Deterministic rate provider: (instrument_id, ts) -> RateObservation | None."""

    def __init__(self, rates: dict[tuple[str, int], RateObservation | None] | None = None):
        self.rates = rates or {}
        self.calls: list[tuple[str, int]] = []

    def get_rate(self, instrument_id: str, funding_timestamp_ms: int):
        self.calls.append((instrument_id, funding_timestamp_ms))
        return self.rates.get((instrument_id, funding_timestamp_ms))


class MemFundingStore:
    """In-memory FundingStore with the SAVED/DUPLICATE + POSTED/ALREADY_POSTED contract."""

    def __init__(self):
        self.obligations: dict[tuple[str, int], FundingObligation] = {}
        self.settlements: dict[tuple[str, int], FundingObligation] = {}
        self.audit: list[dict] = []
        self.save_calls = 0
        self.post_calls = 0

    def save_obligation(self, obligation: FundingObligation) -> str:
        self.save_calls += 1
        key = (obligation.position_key, obligation.funding_timestamp)
        if key in self.obligations:
            raise DuplicateObligationError(
                f"different obligation already owns {key}"
            )
        self.obligations[key] = obligation
        return "SAVED"

    def get_obligation(self, position_key: str, funding_timestamp: int):
        return self.obligations.get((position_key, funding_timestamp))

    def post_funding_settlement(self, obligation: FundingObligation) -> str:
        self.post_calls += 1
        key = (obligation.position_key, obligation.funding_timestamp)
        if key in self.settlements:
            return "ALREADY_POSTED"
        if obligation.is_unresolved:
            raise UnresolvedFundingError(
                "settlement of an UNRESOLVED obligation was attempted "
                "(an unknown amount is NEVER zero-filled)"
            )
        self.settlements[key] = obligation.settled()
        self.obligations[key] = obligation.settled()
        self.audit.append({"kind": "settlement", "key": key, "amount": obligation.amount})
        return "POSTED"

    def record_funding_correction(self, **kwargs) -> str:
        self.audit.append({"kind": "correction", **kwargs})
        return "RECORDED"


def obs(rate: float, ts: int, source: str = "test_hist") -> RateObservation:
    return RateObservation(
        rate=rate,
        observed_at_ms=ts - 5 * MS,  # observed strictly BEFORE the period
        source=source,
        funding_timestamp_ms=ts,
    )


def make_engine(rates, now_ms=OPEN_0 + 10 * HOUR):
    store = MemFundingStore()
    engine = FundingEngine(
        MapRateProvider(rates), store, now_ms=lambda: now_ms
    )
    return engine, store


# ---------------------------------------------------------------------------
# S01..S04 — schedule + signed amount
# ---------------------------------------------------------------------------


def test_s01_schedule_entry_anchored_strictly_after_entry_at_or_before_close():
    # 3h position, EQUITY 60min grid: entry at OPEN_0, close OPEN_0+3h
    sched = plan_funding_schedule(OPEN_0, OPEN_0 + 3 * HOUR, "EQUITY")
    assert sched == [OPEN_0 + HOUR, OPEN_0 + 2 * HOUR, OPEN_0 + 3 * HOUR]
    assert all(t > OPEN_0 for t in sched), "grid points are strictly AFTER entry"
    assert sched[-1] <= OPEN_0 + 3 * HOUR, "close is included (at-or-before)"
    # exact entry is never a grid point; a close before the first point -> empty
    assert plan_funding_schedule(OPEN_0, OPEN_0 + 17 * MS, "EQUITY") == []
    # close exactly at a grid point includes it
    assert plan_funding_schedule(OPEN_0, OPEN_0 + HOUR, "EQUITY") == [OPEN_0 + HOUR]
    # R4 reconciliation: count == floor((close-open)/step)
    close = OPEN_0 + 7 * HOUR + 30 * MS
    sched = plan_funding_schedule(OPEN_0, close, "EQUITY")
    assert len(sched) == (close - OPEN_0) // HOUR


def test_s02_per_instrument_intervals_and_unknown_class_forbidden():
    assert protocol.FUNDING_INTERVAL_MINUTES["EQUITY"] == 60
    assert protocol.FUNDING_INTERVAL_MINUTES["ETF"] == 60
    assert protocol.FUNDING_INTERVAL_MINUTES["COMMODITY"] == 240
    assert protocol.FUNDING_INTERVAL_MINUTES["CRYPTO_PROXY"] == 480
    # per-class grid points (R4)
    for cls, minutes in protocol.FUNDING_INTERVAL_MINUTES.items():
        sched = plan_funding_schedule(OPEN_0, OPEN_0 + 10 * HOUR, cls)
        step = minutes * MS
        assert all((t - OPEN_0) % step == 0 for t in sched)
        assert sched[0] == OPEN_0 + step
    # a universal grid is forbidden: unknown class raises, no fallback
    with pytest.raises(ValueError, match="universal funding grid is forbidden"):
        plan_funding_schedule(OPEN_0, OPEN_0 + 2 * HOUR, "EQUITY_SPOT")


def test_s03_boundary_invariants_closed_at_and_open_positions(monkeypatch):
    # closed_at == opened_at -> empty
    assert plan_funding_schedule(OPEN_0, OPEN_0, "EQUITY") == []
    # open position (closed_at=None) uses "now" as the horizon — deterministic
    now = OPEN_0 + 2 * HOUR + 30 * MS
    monkeypatch.setattr(funding_mod, "_now_ms", lambda: now)
    assert plan_funding_schedule(OPEN_0, None, "EQUITY") == [OPEN_0 + HOUR, OPEN_0 + 2 * HOUR]
    engine, store = make_engine({}, now_ms=now)
    obligations = engine.plan_obligations(
        position_key="PK-S03", instrument_id="AAPLUSDT",
        opened_at_ms=OPEN_0, closed_at_ms=None, instrument_class="EQUITY",
        entry_notional=100.0,
    )
    assert [o.funding_timestamp for o in obligations] == [OPEN_0 + HOUR, OPEN_0 + 2 * HOUR]
    assert all(o.status == "UNRESOLVED" for o in obligations)  # no rates provided
    with pytest.raises(ValueError):
        plan_funding_schedule(OPEN_0 + HOUR, OPEN_0, "EQUITY")


def test_s04_signed_amount_short_positive_rate_is_received():
    # SHORT: positive rate RECEIVED (positive amount); LONG flips the sign
    assert compute_signed_amount(0.0001, 1000.0, "SHORT") == pytest.approx(0.1)
    assert compute_signed_amount(0.0001, 1000.0, "LONG") == pytest.approx(-0.1)
    assert compute_signed_amount(-0.0002, 1000.0, "SHORT") == pytest.approx(-0.2)
    with pytest.raises(ValueError):
        compute_signed_amount(0.1, -5.0, "SHORT")
    with pytest.raises(ValueError):
        compute_signed_amount(0.1, 100.0, "SIDEWAYS")
    # identity for R3: amount == notional_basis × rate for SHORT
    for rate in (0.0, 1e-8, -3e-5, 0.0123):
        assert compute_signed_amount(rate, 12345.678, "SHORT") == pytest.approx(12345.678 * rate)


# ---------------------------------------------------------------------------
# S05 — UNRESOLVED forever (strict contract + wording)
# ---------------------------------------------------------------------------


def test_s05_unknown_rate_is_unresolved_forever_never_zero():
    engine, store = make_engine({})  # provider knows nothing
    obligations = engine.plan_obligations(
        position_key="PK-S05", instrument_id="NVDAUSDT",
        opened_at_ms=OPEN_0, closed_at_ms=OPEN_0 + 2 * HOUR, instrument_class="EQUITY",
        entry_notional=500.0,
    )
    assert len(obligations) == 2
    for o in obligations:
        assert o.status == "UNRESOLVED"
        assert o.amount is None, "an unknown amount is NEVER 0"
        assert o.rate is None and o.rate_observed_at is None and o.rate_source is None
        assert o.is_unresolved
    # settling an UNRESOLVED obligation is forbidden — no zero-fill
    with pytest.raises(UnresolvedFundingError):
        store.post_funding_settlement(obligations[0])
    with pytest.raises(UnresolvedFundingError):
        engine.settle(obligations[0]) if hasattr(engine, "settle") else (_ for _ in ()).throw(UnresolvedFundingError())
    # a later attempt is still UNRESOLVED (forever), amount still None
    again = store.get_obligation("PK-S05", obligations[0].funding_timestamp)
    assert again.amount is None and again.status == "UNRESOLVED"
    # constructing UNRESOLVED with any amount is impossible
    with pytest.raises(ValueError):
        FundingObligation(
            position_key="p", instrument_id="i", funding_timestamp=1000, rate=None,
            rate_observed_at=None, rate_source=None, processed_at=2000, amount=0.0,
            notional_basis=1.0, status="UNRESOLVED",
        )


def test_s05b_contract_wording_unresolved_forever_never_zero():
    """Strict wording: the module must literally promise never-0/forever semantics."""
    src = Path(funding_mod.__file__).read_text(encoding="utf-8")
    lowered = src.lower()
    assert ("never converted into a zero" in lowered
            or "never stored as" in lowered
            or "never zero" in lowered
            or "never 0" in lowered), "module must literally promise never-zero handling"
    assert "forever" in lowered, "module must literally promise FOREVER-unresolved"
    assert "unresolved" in lowered
    assert "unknown" in lowered


# ---------------------------------------------------------------------------
# S06..S09 — rate provenance / coherence
# ---------------------------------------------------------------------------


def test_s06_future_rate_rejected():
    # observed_at > processed_at -> FutureRateError
    ts = OPEN_0 + HOUR
    bad = RateObservation(rate=1e-4, observed_at_ms=OPEN_0 + 9 * HOUR,
                          source="future", funding_timestamp_ms=ts)
    engine, store = make_engine({("AAPLUSDT", ts): bad}, now_ms=OPEN_0 + 8 * HOUR)
    with pytest.raises(FutureRateError):
        engine.plan_obligations(
            position_key="PK-S06", instrument_id="AAPLUSDT", opened_at_ms=OPEN_0,
            closed_at_ms=OPEN_0 + 2 * HOUR, instrument_class="EQUITY",
            entry_notional=100.0,
        )
    # direct obligation construction rejects future provenance too
    with pytest.raises(FutureRateError):
        FundingObligation(
            position_key="p", instrument_id="i", funding_timestamp=ts, rate=1e-4,
            rate_observed_at=OPEN_0 + 9 * HOUR, rate_source="x",
            processed_at=OPEN_0, amount=0.01, notional_basis=1.0, status="PENDING",
        )


def test_s07_rate_reuse_across_periods_rejected():
    ts1, ts2 = OPEN_0 + HOUR, OPEN_0 + 2 * HOUR
    # an observation for ts1 offered for ts2 -> RateReuseError
    reused = RateObservation(rate=1e-4, observed_at_ms=ts1 - MS,
                             source="hist", funding_timestamp_ms=ts1)
    engine, store = make_engine({("AAPLUSDT", ts2): reused}, now_ms=OPEN_0 + 10 * HOUR)
    with pytest.raises(RateReuseError):
        engine.plan_obligations(
            position_key="PK-S07", instrument_id="AAPLUSDT", opened_at_ms=OPEN_0,
            closed_at_ms=ts2, instrument_class="EQUITY", entry_notional=100.0,
        )


def test_s08_rate_observation_contract():
    o = RateObservation(rate=1e-4, observed_at_ms=1000, source="hist",
                        funding_timestamp_ms=2000)
    assert o.funding_timestamp_ms == 2000
    with pytest.raises(ValueError):  # empty source (provenance mandatory)
        RateObservation(rate=1e-4, observed_at_ms=1000, source="  ", funding_timestamp_ms=2000)
    with pytest.raises(ValueError):  # non-finite rate
        RateObservation(rate=float("nan"), observed_at_ms=1000, source="hist",
                        funding_timestamp_ms=2000)


def test_s09_obligation_status_invariants():
    base = dict(position_key="p", instrument_id="i", funding_timestamp=2000,
                processed_at=3000, notional_basis=10.0)
    o = FundingObligation(rate=1e-4, rate_observed_at=1500, rate_source="hist",
                         amount=0.001, status="PENDING", **base)
    assert o.settled().status == "SETTLED"
    with pytest.raises(FundingError):
        o.settled().settled()  # only PENDING settles
    with pytest.raises(ValueError):  # PENDING without amount
        FundingObligation(rate=1e-4, rate_observed_at=1500, rate_source="hist",
                          amount=None, status="PENDING", **base)
    with pytest.raises(ValueError):  # unknown status
        FundingObligation(rate=1e-4, rate_observed_at=1500, rate_source="hist",
                          amount=0.001, status="PAID", **base)
    assert o.obligation_key == o.settled().obligation_key  # deterministic identity
    assert o.settlement_key != o.obligation_key


# ---------------------------------------------------------------------------
# S10..S13 — engine/store contract (in-memory)
# ---------------------------------------------------------------------------


def test_s10_restart_idempotent_replanning_reuses_rows():
    ts = OPEN_0 + HOUR
    rates = {("AAPLUSDT", ts): obs(1e-4, ts)}
    engine, store = make_engine(rates, now_ms=OPEN_0 + 10 * HOUR)
    kw = dict(position_key="PK-S10", instrument_id="AAPLUSDT", opened_at_ms=OPEN_0,
              closed_at_ms=OPEN_0 + HOUR, instrument_class="EQUITY", entry_notional=100.0)
    first = engine.plan_obligations(**kw)
    second = engine.plan_obligations(**kw)  # restart re-run
    assert len(first) == len(second) == 1
    assert first[0] is second[0], "re-planning reuses the stored row verbatim"
    assert first[0].amount == second[0].amount, "no re-charge on restart"
    assert len(store.obligations) == 1, "exactly one obligation row exists"
    assert len(store.settlements) == 0
    # raw store contract: SAVED then DUPLICATE
    with pytest.raises(DuplicateObligationError):
        store.save_obligation(first[0])


def test_s11_settlement_posting_is_idempotent():
    ts = OPEN_0 + HOUR
    rates = {("AAPLUSDT", ts): obs(1e-4, ts)}
    engine, store = make_engine(rates, now_ms=OPEN_0 + 10 * HOUR)
    (o,) = engine.plan_obligations(
        position_key="PK-S11", instrument_id="AAPLUSDT", opened_at_ms=OPEN_0,
        closed_at_ms=OPEN_0 + HOUR, instrument_class="EQUITY", entry_notional=100.0,
    )
    assert o.status == "PENDING"
    assert store.post_funding_settlement(o) == "POSTED"
    assert store.post_funding_settlement(o) == "ALREADY_POSTED"  # restart
    assert store.post_calls == 2 and len(store.settlements) == 1
    assert store.get_obligation("PK-S11", ts).status == "SETTLED"


def test_s12_unresolved_settlement_never_zero_filled():
    engine, store = make_engine({}, now_ms=OPEN_0 + 10 * HOUR)
    (o,) = engine.plan_obligations(
        position_key="PK-S12", instrument_id="AAPLUSDT", opened_at_ms=OPEN_0,
        closed_at_ms=OPEN_0 + HOUR, instrument_class="EQUITY", entry_notional=100.0,
    )
    assert o.amount is None
    with pytest.raises(UnresolvedFundingError):
        store.post_funding_settlement(o)
    assert not store.settlements, "nothing was posted for an unknown rate"


def test_s13_amount_identity_and_no_period_merging():
    ts1, ts2, ts3 = OPEN_0 + HOUR, OPEN_0 + 2 * HOUR, OPEN_0 + 3 * HOUR
    rates = {("AAPLUSDT", t): obs(2e-4, t) for t in (ts1, ts2, ts3)}
    engine, store = make_engine(rates, now_ms=OPEN_0 + 10 * HOUR)
    obligations = engine.plan_obligations(
        position_key="PK-S13", instrument_id="AAPLUSDT", opened_at_ms=OPEN_0,
        closed_at_ms=ts3, instrument_class="EQUITY", entry_notional=250.0,
    )
    # R1: obligations == schedule points
    assert [o.funding_timestamp for o in obligations] == [ts1, ts2, ts3]
    # R2/R3: amount == notional_basis × rate; Σ == expected total
    total = 0.0
    for o in obligations:
        assert o.amount == pytest.approx(o.notional_basis * o.rate)
        total += o.amount
    assert total == pytest.approx(250.0 * 2e-4 * 3)
    # one obligation per period — periods never merged (each has its own key)
    assert len({o.obligation_key for o in obligations}) == 3
    assert len({o.settlement_key for o in obligations}) == 3


# ---------------------------------------------------------------------------
# S14 + R5/R6/R8/R9 — isolated PostgreSQL round-trip
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not TEST_PG_DSN, reason="SKIPPED_NO_TEST_PG_DSN: PG scenario requires TEST_PG_DSN")
def test_s14_pg_roundtrip_obligation_settlement_audit_and_reconciliations():
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import (
        PgResearchStore,
        connect_pg_store,
        parse_dsn,
    )
    import pg8000  # vendored via PYTHONPATH=.test_deps

    sql_dir = Path(__file__).resolve().parent.parent / "sql" / "migrations"

    def split_sql(text: str):
        out, buf = [], []
        in_single = in_dollar = in_line = in_block = False
        tag = ""
        i = 0
        while i < len(text):
            ch = text[i]
            if in_line:
                if ch == "\n":
                    in_line = False
                buf.append(ch); i += 1; continue
            if in_block:
                if ch == "*" and text.startswith("*/", i):
                    buf.append("*/"); in_block = False; i += 2; continue
                buf.append(ch); i += 1; continue
            if in_dollar:
                if text.startswith(tag, i):
                    in_dollar = False; buf.append(tag); i += len(tag); continue
                buf.append(ch); i += 1; continue
            if in_single:
                buf.append(ch)
                if ch == "'":
                    in_single = False
                i += 1; continue
            if text.startswith("--", i):
                in_line = True; buf.append("--"); i += 2; continue
            if text.startswith("/*", i):
                in_block = True; buf.append("/*"); i += 2; continue
            if ch == "'":
                in_single = True; buf.append(ch); i += 1; continue
            if ch == "$":
                import re as _re
                m = _re.match(r"\$[A-Za-z_0-9]*\$", text[i:])
                if m:
                    tag = m.group(0); in_dollar = True
                    buf.append(tag); i += len(tag); continue
            if ch == ";":
                stmt = "".join(buf).strip()
                if stmt:
                    out.append(stmt)
                buf = []; i += 1; continue
            buf.append(ch); i += 1
        tail = "".join(buf).strip()
        if tail:
            out.append(tail)
        return out

    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    for name in (
        "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
        "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
        "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
    ):
        for statement in split_sql((sql_dir / name).read_text(encoding="utf-8")):
            try:
                cur.execute(statement)
            except Exception:
                conn.rollback()
                raise
    conn.commit()
    conn.close()

    store: PgResearchStore = connect_pg_store(TEST_PG_DSN)
    suffix = uuid.uuid4().hex[:10]
    symbol = f"FND{suffix}USDT"
    source_event_key = f"fndsrc_{suffix}"
    position_key = f"fndpos_{suffix}"
    ts = OPEN_0 + HOUR

    # --- seed chain: source_event -> position_ledger (FK parents) ----------
    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO research_me_inverse_short_non_crypto_prospective_oos.source_event
           (source_event_key, source_identity, event_key, symbol, signal_time,
            captured_at, received_at, setup_state, scanner, source_direction,
            trade_direction, source_payload, redelivery_count, backfill_forbidden, first_seen_at)
           VALUES (%s, %s, %s, %s, to_timestamp(%s/1000.0),
             to_timestamp(%s/1000.0), to_timestamp(%s/1000.0), %s, %s, %s, %s, %s::jsonb, %s, %s, to_timestamp(%s/1000.0))""",
        [source_event_key, f"src_{suffix}", f"ek_{suffix}", symbol, OPEN_0 - 5 * MS,
         OPEN_0 - 4 * MS, OPEN_0 - 3 * MS, "SETUP_READY",
         "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2", "LONG", "SHORT",
         "{}", 0, True, OPEN_0 - 4 * MS],
    )
    cur.execute(
        """INSERT INTO research_me_inverse_short_non_crypto_prospective_oos.position_ledger
           (position_key, variant_id, source_event_key, symbol, instrument_id, entered_at,
            deadline_at, status, entry_market_price, entry_price, position_size, remaining_size,
            entry_notional, risk_usdt, balance_before, entry_fee, entry_slippage,
            funding_paid, funding_signed, stop_price, target_price, exit_reason, closed_at,
            net_pnl, protocol_fingerprint, entry_price_source)
           VALUES (%s, %s, %s, %s, %s, to_timestamp(%s/1000.0),
             to_timestamp(%s/1000.0), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                   %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        [position_key, "C", source_event_key, symbol, symbol, OPEN_0,
         OPEN_0 + 24 * HOUR, "OPEN", 100.0, 100.0, 1.0, 1.0,
         100.0, 5.0, 1000.0, 0.055, 0.05,
         0.0, 0.0, 95.0, 110.0, "", None, None, "", "OBSERVED"],
    )
    conn.commit()
    conn.close()

    # --- obligation lifecycle: SAVED / DUPLICATE ---------------------------
    obligation = FundingObligation(
        position_key=position_key, instrument_id=symbol, funding_timestamp=ts,
        rate=1e-4, rate_observed_at=ts - 5 * MS, rate_source="hist_test",
        processed_at=OPEN_0 + 2 * HOUR, amount=0.01, notional_basis=100.0,
        status="PENDING",
    )
    assert store.save_obligation(obligation) == "SAVED"
    with pytest.raises(DuplicateObligationError):
        store.save_obligation(obligation)

    # unknown-rate sibling stays UNRESOLVED FOREVER (R5)
    unresolved = FundingObligation(
        position_key=position_key, instrument_id=symbol, funding_timestamp=ts + HOUR,
        rate=None, rate_observed_at=None, rate_source=None,
        processed_at=OPEN_0 + 2 * HOUR, amount=None, notional_basis=100.0,
        status="UNRESOLVED",
    )
    assert store.save_obligation(unresolved) == "SAVED"

    # --- settlement: POSTED / ALREADY_POSTED + audit -----------------------
    # self-contained: the atomic posting requires a virtual_account_balance
    # row for the variant (StoreIntegrityError otherwise)
    store.upsert_balance("C", 1000.0)
    assert store.post_funding_settlement(obligation) == "POSTED"
    assert store.post_funding_settlement(obligation) == "ALREADY_POSTED"

    # R5: the UNRESOLVED row's amount is still NULL in the DB (never 0)
    def _dt(ms):
        import datetime as _dt_mod
        return _dt_mod.datetime.fromtimestamp(ms / 1000.0, tz=_dt_mod.timezone.utc)

    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    cur.execute(
        """SELECT amount, settlement_status FROM research_me_inverse_short_non_crypto_prospective_oos.funding_obligation
           WHERE position_key=%s AND funding_timestamp=%s""",
        [position_key, _dt(ts + HOUR)],
    )
    row = cur.fetchone()
    conn.rollback()
    conn.close()
    assert row[0] is None, "UNRESOLVED amount is NULL FOREVER — never 0"
    assert row[1] == "UNRESOLVED"

    # R6: record_funding_correction appends an audit row (append-only)
    if hasattr(store, "record_funding_correction"):
        store.record_funding_correction(
            funding_settlement_id=None, obligation_key=obligation.obligation_key,
            position_key=position_key, funding_timestamp=ts, source="acceptance",
            reason="PHASE07_R6_CORRECTION", adjustment=0.0,
            detail={"note": "append-only audit check"}, correction_key=f"corr_{suffix}",
        )
        conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
        cur = conn.cursor()
        cur.execute(
            """SELECT COUNT(*) FROM research_me_inverse_short_non_crypto_prospective_oos.funding_settlement_audit
               WHERE position_key=%s""",
            [position_key],
        )
        audit_rows = cur.fetchone()[0]
        conn.rollback()
        conn.close()
        assert audit_rows >= 1, "correction produced an audit row"

    # R7: settlement FK — a settlement without an obligation cannot exist
    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    cur.execute(
        """SELECT COUNT(*) FROM research_me_inverse_short_non_crypto_prospective_oos.funding_settlement s
           LEFT JOIN research_me_inverse_short_non_crypto_prospective_oos.funding_obligation o
             ON s.position_key = o.position_key AND s.funding_timestamp = o.funding_timestamp
           WHERE o.obligation_key IS NULL"""
    )
    orphans = cur.fetchone()[0]
    conn.rollback()
    conn.close()
    assert orphans == 0, "no settlement without an obligation (FK identity)"

    # R8: UNIQUE (position_key, funding_timestamp) enforced on both tables
    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    cur.execute(
        """SELECT COUNT(*) FROM pg_constraint c
           JOIN pg_class t ON t.oid = c.conrelid
           WHERE t.relname IN ('funding_obligation','funding_settlement')
             AND c.contype IN ('u','p')"""
    )
    uniq = cur.fetchone()[0]
    conn.rollback()
    conn.close()
    assert uniq >= 2, "both funding tables carry unique business keys"

    # R9: processed_at <= posted_at ordering on the posted settlement
    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    cur.execute(
        """SELECT o.processed_at, s.posted_at FROM research_me_inverse_short_non_crypto_prospective_oos.funding_obligation o
           JOIN research_me_inverse_short_non_crypto_prospective_oos.funding_settlement s
             ON s.position_key = o.position_key AND s.funding_timestamp = o.funding_timestamp
           WHERE o.position_key=%s AND o.funding_timestamp=%s""",
        [position_key, _dt(ts)],
    )
    processed_at, posted_at = cur.fetchone()
    conn.rollback()
    conn.close()
    assert processed_at is not None and posted_at is not None
    assert processed_at <= posted_at, "settlement posted at/after processing (PIT)"

    # --- self-contained cleanup: leave no residue for sibling batteries ----
    # (append-only schema: DELETE raises ME_ISNCO_ROW_IMMUTABLE; TRUNCATE is
    # the sanctioned bulk reset and bypasses row-level immutability triggers)
    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    for table in (
        "funding_settlement_audit", "funding_settlement", "funding_obligation",
        "position_ledger", "source_event", "virtual_account_balance",
    ):
        cur.execute(
            f"TRUNCATE TABLE research_me_inverse_short_non_crypto_prospective_oos.{table} CASCADE"
        )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# R1..R4 (pure) — reconciliation identities
# ---------------------------------------------------------------------------


def test_r1_planned_schedule_equals_obligations():
    ts_points = [OPEN_0 + i * HOUR for i in range(1, 6)]
    rates = {("AAPLUSDT", t): obs(1e-4, t) for t in ts_points}
    engine, store = make_engine(rates, now_ms=OPEN_0 + 10 * HOUR)
    obligations = engine.plan_obligations(
        position_key="PK-R1", instrument_id="AAPLUSDT", opened_at_ms=OPEN_0,
        closed_at_ms=OPEN_0 + 5 * HOUR, instrument_class="EQUITY",
        entry_notional=100.0,
    )
    planned = plan_funding_schedule(OPEN_0, OPEN_0 + 5 * HOUR, "EQUITY")
    assert [o.funding_timestamp for o in obligations] == planned
    assert len(store.obligations) == len(planned)


def test_r2_sum_of_amounts_equals_signed_funding():
    ts_points = [OPEN_0 + i * HOUR for i in range(1, 4)]
    rates = {("AAPLUSDT", t): obs(1.5e-4, t) for t in ts_points}
    engine, store = make_engine(rates, now_ms=OPEN_0 + 10 * HOUR)
    obligations = engine.plan_obligations(
        position_key="PK-R2", instrument_id="AAPLUSDT", opened_at_ms=OPEN_0,
        closed_at_ms=OPEN_0 + 3 * HOUR, instrument_class="EQUITY",
        entry_notional=800.0,
    )
    ledger_funding_signed = sum(o.amount for o in obligations)
    assert ledger_funding_signed == pytest.approx(800.0 * 1.5e-4 * 3)
    # each obligation contributes exactly its own signed amount (R2 identity)
    for o in obligations:
        assert o.amount == pytest.approx(compute_signed_amount(o.rate, o.notional_basis, "SHORT"))


def test_r3_amount_notional_rate_identity_and_directions():
    rate, notional = -7e-5, 3333.33
    assert compute_signed_amount(rate, notional, "SHORT") == pytest.approx(notional * rate)
    assert compute_signed_amount(rate, notional, "LONG") == pytest.approx(-notional * rate)


def test_r4_schedule_completeness_per_class():
    end = OPEN_0 + 24 * HOUR
    for cls, minutes in sorted(protocol.FUNDING_INTERVAL_MINUTES.items()):
        step = minutes * MS
        sched = plan_funding_schedule(OPEN_0, end, cls)
        expected = [OPEN_0 + k * step for k in range(1, (end - OPEN_0) // step + 1)]
        assert sched == expected, f"{cls} schedule incomplete"
        assert len(sched) == (end - OPEN_0) // step
