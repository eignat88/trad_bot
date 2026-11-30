"""Issue #341 — ME_RUNTIME_FUNDING_REQUEST_OPTIMIZATION_V1: provider tests.

Exercises the period-aware funding feed of BOTH runtime packages
(``me_long_v2_inverse_short_oos2_v2`` and ``me_long_v2_inverse_short_v3``,
byte-identical implementations) against a scripted Bybit raw-layer double
that honours the observed ``/v5/market/funding/history`` contract:

* genuine ``0.0`` is a real value (never confused with absence);
* an empty history is MISSING — never a fabricated zero;
* malformed rows are INVALID — never a guessed value;
* a raised request is API_ERROR — never a substituted rate;
* a late publication is retried with a BOUNDED budget;
* the confirmed rate is reused ONLY for its own
  ``(exchange, category, symbol, funding timestamp)`` cache key — the
  previous period's rate is NEVER applied to a new period, not at a
  boundary, not after an API error, not after a restart;
* missed periods are matched to their own history rows exactly;
* an interval change is detected and re-anchored;
* hit/miss, fetch reason, age, publication lag, unresolved obligations and
  calls/hour are all observable in telemetry.

Units: ``ScriptedFundingSource.rows`` holds raw API FRACTIONS; the provider
converts to PERCENT exactly once; assertions below are in PERCENT.

No PostgreSQL and no network in this suite.
"""
from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone

import pytest

try:
    from tests._funding_replay_harness_v1 import (
        LegacyFundingFeed,
        ScriptedFundingSource,
    )
except ImportError:  # pragma: no cover - direct-run fallback
    from _funding_replay_harness_v1 import LegacyFundingFeed, ScriptedFundingSource

PACKAGES = ("oos2_v2", "v3")
SYM = "BTCUSDT"


def _frac(percent: float) -> float:
    """The API fraction that corresponds to ``percent`` PERCENT."""
    return percent / 100.0


# Bybit's observed day-aligned 480-minute grid for BTCUSDT (2026-06-01/02).
T8 = int(datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc).timestamp() * 1000)
T12 = int(datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
T16 = int(datetime(2026, 6, 1, 16, 0, tzinfo=timezone.utc).timestamp() * 1000)
T24 = int(datetime(2026, 6, 2, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
T32 = int(datetime(2026, 6, 2, 8, 0, tzinfo=timezone.utc).timestamp() * 1000)


def _md(package: str):
    return importlib.import_module(
        f"app.paper.me_long_v2_inverse_short_{package}.market_data"
    )


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)


def _config(md, **overrides):
    base = dict(
        price_max_age_s=30.0,
        bar_max_age_s=600.0,
        funding_max_age_s=3600.0,
        funding_publication_grace_s=300.0,
        funding_retry_interval_s=30.0,
        funding_retry_max=8,
        funding_instrument_ttl_s=86400.0,
    )
    base.update(overrides)
    return md.MarketDataConfig(**base)


def _provider(md, source, clock, **cfg):
    return md.MarketDataProvider(source, clock=clock, config=_config(md, **cfg))


def _hms(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


# ======================================================================
# Genuine zero / missing / invalid / API error (tri-state, no guessing)
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
class TestTriState:
    def test_genuine_zero_rate_is_served_and_reused(self, package):
        """A real ``0.0`` row is a VALUE: served as 0.0%, reused per period."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: 0.0}},
        )
        provider = _provider(md, src, clock)

        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: 0.0}
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_OK
        calls_after_first = src.history_calls

        clock.advance(seconds=30)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: 0.0}
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_DELAYED
        assert src.history_calls == calls_after_first  # reuse: zero calls

    def test_empty_history_is_missing_never_zero(self, package):
        """No published row yet is MISSING — UNKNOWN, never a fabricated 0."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {}},
        )
        provider = _provider(md, src, clock)

        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_MISSING

    def test_malformed_rate_row_is_invalid_and_never_zero(self, package):
        """A non-numeric rate is INVALID — never guessed, never zeroed."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}

        # The next period's row is malformed.
        src.rows[SYM][T16] = float("nan")
        clock.now = _hms("2026-06-01T16:00:30+00:00")
        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent       # never 0, never old
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_INVALID

    def test_malformed_timestamp_row_is_invalid(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})

        src.raw_rows = [{
            "symbol": SYM,
            "fundingRate": repr(_frac(2.0)),
            "fundingRateTimestamp": f"{T16}.5",      # non-integral ms
        }]
        clock.now = _hms("2026-06-01T16:00:30+00:00")
        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_INVALID

    def test_future_dated_row_is_rejected(self, package):
        """Fail-closed on future provenance (beyond the 60s clock slack)."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})

        src.raw_rows = [{
            "symbol": SYM,
            "fundingRate": repr(_frac(2.0)),
            "fundingRateTimestamp": str(T16 + 600_000),   # 10 minutes future
        }]
        clock.now = _hms("2026-06-01T16:00:30+00:00")
        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_INVALID


# ======================================================================
# Anti-substitution: the previous period's rate is NEVER the new period's
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
class TestNoSubstitution:
    def test_unpublished_new_period_never_gets_the_previous_rate(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)

        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}

        # The 16:00 period is DUE but its row is not published yet: the
        # legacy provider would have served 1.0% (its cache) for it.
        clock.now = _hms("2026-06-01T16:00:30+00:00")
        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_MISSING
        # ... and the request was the targeted exact-period query.
        endpoint, params = src.calls[-1]
        assert endpoint.endswith("/v5/market/funding/history")
        assert dict(params)["startTime"] == T16
        assert dict(params)["endTime"] == T16

        # Once published, the EXACT period's own rate is served.
        src.rows[SYM][T16] = _frac(2.0)
        clock.advance(seconds=30)   # bounded-retry spacing allows it
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(2.0)}

    def test_api_error_never_substitutes_the_previous_rate(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: 480},
            rows={SYM: {T8: _frac(1.0), T16: _frac(2.0)}},
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})

        src.raise_once = ConnectionError("history down")
        clock.now = _hms("2026-06-01T16:00:30+00:00")
        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_API_ERROR
        assert snap.api_errors == 1

        # Recovery on the bounded-retry cadence serves the right period.
        clock.advance(seconds=30)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(2.0)}

    def test_stale_same_period_observation_on_refresh_failure(self, package):
        """Aged SAME-period cache + failed refresh -> STALE (frozen triage),
        api_errors counted on the fetch failure itself, no value served."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})

        clock.advance(seconds=3601)          # observation aged out
        src.fail_history = True
        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_STALE
        assert snap.api_errors == 1
        stats = snap.funding_stats
        assert stats["fetch_reasons"].get("TTL_REFRESH", 0) >= 1

    def test_restart_with_due_unpublished_period_serves_nothing(self, package):
        """Cold start proves the grid, then the DUE (unpublished) period is
        honestly UNKNOWN — a restart never smuggles the previous rate in."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T16:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)     # process restart

        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_MISSING

    def test_restart_serves_the_exact_due_period(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T16:30:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: 480},
            rows={SYM: {T8: _frac(1.0), T16: _frac(2.0)}},
        )
        provider = _provider(md, src, clock)     # process restart

        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(2.0)}
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_OK


# ======================================================================
# Late publication: bounded retry (grace + budget + slow fallback)
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
class TestPublicationDelay:
    def test_late_publication_bounded_retry_then_exact_rate(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T15:59:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: 480},
            rows={SYM: {T8: _frac(1.0), T16: _frac(2.0)}},
            publish_lag_s=120.0,     # the T16 row is visible only from 16:02
        )
        provider = _provider(md, src, clock)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}
        base_calls = src.history_calls

        clock.now = _hms("2026-06-01T16:00:05+00:00")   # due, not published
        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent
        assert src.history_calls == base_calls + 1      # attempt 1

        clock.advance(seconds=10)    # within retry spacing -> NO call
        snap = provider.snapshot(funding_symbols={SYM})
        assert SYM not in snap.funding_rates_percent
        assert src.history_calls == base_calls + 1
        assert snap.funding_stats["retry_gated"] >= 1

        clock.advance(seconds=25)    # spacing (30s) elapsed -> attempt 2
        snap = provider.snapshot(funding_symbols={SYM})
        assert src.history_calls == base_calls + 2

        clock.now = _hms("2026-06-01T16:02:30+00:00")   # row now published
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(2.0)}
        assert snap.status(SYM, md.FUNDING_STREAM) == md.STATUS_OK
        # Attempts for the unresolved instant were BOUNDED (3 here).
        assert src.history_calls <= base_calls + 3

    def test_retry_budget_exhausts_to_slow_cadence(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T15:59:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: 480},
            rows={SYM: {T8: _frac(1.0), T16: _frac(2.0)}},
            publish_lag_s=3600.0,     # T16 stays unpublished for an hour
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})
        base_calls = src.history_calls

        clock.now = _hms("2026-06-01T16:00:05+00:00")
        # Fast attempts inside the publication grace (<= retry_max, 30s apart).
        for _ in range(10):
            snap = provider.snapshot(funding_symbols={SYM})
            assert SYM not in snap.funding_rates_percent
            clock.advance(seconds=30)
        fast_calls = src.history_calls - base_calls
        assert 1 <= fast_calls <= 9   # bounded by the retry budget

        # Beyond the grace + budget: only the slow freshness cadence probes.
        before = src.history_calls
        for _ in range(60):              # 30 minutes of 30s cycles
            clock.advance(seconds=30)
            provider.snapshot(funding_symbols={SYM})
        assert src.history_calls - before == 0   # nothing hammers the API

        # The obligation survives: the slow probe past the 1h cadence finds
        # the row and serves the EXACT period rate.
        clock.advance(minutes=32)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(2.0)}


# ======================================================================
# Catch-up: every missed period matched to its own history row
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
class TestCatchUp:
    def test_multiple_missed_periods_one_window_exact_rows(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: 480},
            rows={SYM: {
                T8: _frac(1.0), T16: _frac(2.0),
                T24: _frac(-3.0), T32: 0.0,
            }},
        )
        provider = _provider(md, src, clock)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}

        # Outage window: 3 periods pass before the next snapshot.
        clock.now = _hms("2026-06-02T12:00:00+00:00")
        snap = provider.snapshot(funding_symbols={SYM})

        # The DUE period's own rate is served (genuine zero included).
        assert snap.funding_rates_percent == {SYM: 0.0}
        # ONE window request covering the gap, each row on its own key.
        endpoint, params = src.calls[-1]
        p = dict(params)
        assert p["startTime"] == T8
        assert p["endTime"] == T32
        assert p["limit"] == 5          # missed(3) + 2, capped at 200
        expected_rows = {T8: 1.0, T16: 2.0, T24: -3.0, T32: 0.0}
        for ts, percent in expected_rows.items():
            obs = provider._funding_by_event[
                (md.FUNDING_EXCHANGE, md.FUNDING_CATEGORY, SYM, ts)
            ]
            assert obs.rate_percent == pytest.approx(percent)
            assert obs.funding_ts_ms == ts
            assert obs.observed_at == clock()      # source ts kept separately
        assert snap.funding_stats["unresolved_obligations"] == 0

    def test_unresolved_obligation_ledger_and_slow_probe(self, package):
        """A row missing from a catch-up window stays an UNRESOLVED
        obligation and is later matched ONLY by its own timestamp row."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: 480},
            rows={SYM: {T8: _frac(1.0), T24: _frac(-3.0)}},   # T16 absent
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})

        clock.now = _hms("2026-06-02T00:30:00+00:00")
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(-3.0)}
        stats = snap.funding_stats
        assert stats["unresolved_obligations"] == 1          # T16 outstanding
        assert stats["unresolved_by_symbol"][SYM] == [T16]
        assert stats["fetch_reasons"].get("OBLIGATION_PROBE", 0) >= 1

        # The missing row appears later; only its own timestamp resolves it.
        src.rows[SYM][T16] = _frac(1.5)
        clock.advance(seconds=3601)
        snap = provider.snapshot(funding_symbols={SYM})
        stats = snap.funding_stats
        assert stats["unresolved_obligations"] == 0
        obs = provider._funding_by_event[
            (md.FUNDING_EXCHANGE, md.FUNDING_CATEGORY, SYM, T16)
        ]
        assert obs.rate_percent == pytest.approx(1.5)   # its OWN row's rate
        assert snap.funding_rates_percent == {SYM: pytest.approx(-3.0)}


# ======================================================================
# Interval change: detection + re-anchoring (no fixed 8h assumption)
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
class TestIntervalChange:
    def test_interval_change_via_instruments_info(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}

        # The exchange shortens the period 480 -> 240 minutes at 12:00.
        src.intervals[SYM] = 240
        src.rows[SYM][T12] = _frac(3.0)

        clock.now = _hms("2026-06-01T12:30:00+00:00")
        snap = provider.snapshot(funding_symbols={SYM})
        # The NEW period's own rate is served — not the old grid's 1.0.
        assert snap.funding_rates_percent == {SYM: pytest.approx(3.0)}
        stats = snap.funding_stats
        assert stats["interval_changes"] >= 1
        state = provider._funding_state[SYM]
        assert state.interval_s == pytest.approx(240 * 60)

    def test_interval_change_via_next_funding_time_tick(self, package):
        """The tickers payload already carries ``nextFundingTime``: the
        grid is reconciled EVERY cycle at zero extra cost, so a changed
        period is honoured on the very next cycle (no TTL window)."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: 480},
            rows={SYM: {T8: _frac(1.0), T16: _frac(2.0)}},
        )
        provider = _provider(md, src, clock)
        snap = provider.snapshot(price_symbols={SYM}, funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}

        # The exchange moves to 4h funding: next funding instant is 12:00.
        src.intervals[SYM] = 240
        src.rows[SYM][T12] = _frac(3.0)
        src.tickers = [{
            "symbol": SYM, "lastPrice": "100.0", "nextFundingTime": str(T12),
        }]

        clock.now = _hms("2026-06-01T12:00:30+00:00")
        snap = provider.snapshot(price_symbols={SYM}, funding_symbols={SYM})
        # The 12:00 period's own rate — the old grid's 1.0 would be wrong.
        assert snap.funding_rates_percent == {SYM: pytest.approx(3.0)}
        assert snap.funding_stats["interval_changes"] >= 1

    def test_interval_change_adopted_from_history_when_authority_down(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})

        src.fail_instruments = True          # the authority is unavailable
        src.rows[SYM][T12] = _frac(3.0)      # proven-adjacent spacing = 4h

        clock.now = _hms("2026-06-01T12:30:00+00:00")
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(3.0)}
        state = provider._funding_state[SYM]
        assert state.interval_s == pytest.approx(240 * 60)
        assert state.interval_source == "history"
        assert snap.funding_stats["interval_changes"] >= 1


# ======================================================================
# Provenance: cache key, age, TTL refresh, telemetry
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
class TestProvenance:
    def test_cache_key_includes_funding_timestamp(self, package):
        """Two periods -> two distinct keys; the first is never re-served."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: 480},
            rows={SYM: {T8: _frac(1.0), T16: _frac(2.0)}},
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})
        clock.now = _hms("2026-06-01T16:30:00+00:00")
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(2.0)}
        keys = [k for k in provider._funding_by_event if k[2] == SYM]
        assert {(k[0], k[1], k[3]) for k in keys} == {
            ("bybit", "linear", T8), ("bybit", "linear", T16),
        }

    def test_cache_hit_does_not_refresh_observed_age(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})
        obs_key = (md.FUNDING_EXCHANGE, md.FUNDING_CATEGORY, SYM, T8)
        first_observed = provider._funding_by_event[obs_key].observed_at

        clock.advance(seconds=120)
        snap = provider.snapshot(funding_symbols={SYM})
        # The observation is served but its age keeps running from the real
        # observation instant: a cache hit never freshens it.
        assert provider._funding_by_event[obs_key].observed_at == first_observed
        assert snap.funding_stats["served_age_ms_last"] == pytest.approx(120_000)

    def test_ttl_refresh_reconfirms_and_is_counted(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})
        obs_key = (md.FUNDING_EXCHANGE, md.FUNDING_CATEGORY, SYM, T8)
        base_calls = src.history_calls

        clock.advance(seconds=3601)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}
        assert src.history_calls == base_calls + 1
        # A real re-observation refreshes the observation stamp ...
        assert provider._funding_by_event[obs_key].observed_at == clock()
        # ... while the SOURCE identity keeps the funding timestamp.
        assert provider._funding_by_event[obs_key].funding_ts_ms == T8
        stats = snap.funding_stats
        assert stats["fetch_reasons"].get("TTL_REFRESH", 0) >= 1
        assert stats["history_calls"] == src.history_calls

    def test_telemetry_surface(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        snap = provider.snapshot(funding_symbols={SYM})
        stats = snap.funding_stats
        for key in (
            "hits", "misses", "fetch_reasons", "history_calls",
            "instrument_calls", "instrument_errors", "cold_start_failures",
            "retry_gated", "calls_last_hour", "confirmed_rows", "invalid_rows",
            "interval_changes", "publication_lag_ms_last",
            "publication_lag_ms_max", "served_age_ms_last",
            "source_age_ms_last", "unresolved_obligations",
            "unresolved_by_symbol", "interval_unknown_symbols",
        ):
            assert key in stats, key
        assert stats["confirmed_rows"] >= 1
        assert stats["calls_last_hour"] >= 1
        assert stats["publication_lag_ms_last"] is not None

    def test_snapshot_embeds_funding_stats(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        provider = _provider(md, src, clock)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_stats["history_calls"] == 1
        assert provider.funding_telemetry(symbols={SYM}, now=clock())[
            "history_calls"
        ] == 1


# ======================================================================
# Coverage before call reduction: exited symbol, degraded mode
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
class TestCoverageFirst:
    def test_exited_symbol_makes_no_funding_calls(self, package):
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: 480, "ETHUSDT": 480},
            rows={SYM: {T8: _frac(1.0)}, "ETHUSDT": {T8: _frac(-1.0)}},
        )
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM, "ETHUSDT"})
        calls_after_entry = src.history_calls

        # ETHUSDT's position closed: only BTCUSDT is funded anymore.
        clock.advance(seconds=10)
        snap = provider.snapshot(funding_symbols={SYM})
        assert set(snap.funding_rates_percent) == {SYM}
        assert src.history_calls == calls_after_entry       # reuse, no calls
        # Nothing at all is asked without open symbols.
        snap = provider.snapshot(funding_symbols=set())
        assert src.history_calls == calls_after_entry
        assert snap.funding_stats["history_calls"] == calls_after_entry

    def test_degraded_when_no_provable_period_keeps_legacy_cadence(self, package):
        """No provable period (instruments-info down, no adjacent pair) ->
        the OLD polling cadence is kept: coverage is never traded for calls."""
        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock,
            intervals={SYM: None},
            rows={SYM: {T8: _frac(1.0), T16: _frac(2.0)}},
        )
        src.fail_instruments = True
        provider = _provider(md, src, clock)

        for _ in range(5):
            snap = provider.snapshot(funding_symbols={SYM})
            assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}
            clock.advance(seconds=10)
        # Every cycle polled (the legacy cadence) and the gap is visible.
        assert src.history_calls >= 5
        stats = snap.funding_stats
        assert SYM in stats["interval_unknown_symbols"]


# ======================================================================
# The measured call reduction (>= 90% target) with per-cycle correctness
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
class TestCallReduction:
    def test_one_day_twelve_symbols_reduction_and_exact_rates(self, package):
        """24h of 10s cycles over 12 open symbols: the new feed must serve
        the EXACT rate of the due period on every cycle AND cut funding
        calls by >= 90% vs the legacy per-cycle poll (the documented
        target, measured and recorded in the issue report)."""
        md = _md(package)
        symbols = [f"SYM{i}USDT" for i in range(12)]
        start = _hms("2026-06-01T00:05:00+00:00")
        events = {
            int(datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000): 0.0001,
            T8: 0.0002,
            T16: 0.0003,
            T24: -0.0004,
        }
        rows = {sym: dict(events) for sym in symbols}
        intervals = {sym: 480 for sym in symbols}
        cycles = 24 * 60 * 6           # 24h at 10s

        # -- legacy arm: one poll per symbol per cycle --------------------
        legacy_clock = _Clock(start)
        legacy_src = ScriptedFundingSource(
            legacy_clock, intervals=intervals, rows=rows,
        )
        legacy = LegacyFundingFeed(legacy_src, legacy_clock)
        legacy_rates_per_cycle = []
        for _ in range(cycles):
            legacy_rates_per_cycle.append(legacy.rates(symbols))
            legacy_clock.advance(seconds=10)
        legacy_calls = legacy_src.history_calls

        # -- new arm: period-aware feed -----------------------------------
        clock = _Clock(start)
        src = ScriptedFundingSource(
            clock, intervals=intervals, rows=rows,
        )
        provider = _provider(md, src, clock)
        for cycle in range(cycles):
            snap = provider.snapshot(funding_symbols=set(symbols))
            now_ms = int(clock().timestamp() * 1000)
            due_ts = max(ts for ts in events if ts <= now_ms)
            for sym in symbols:
                got = snap.funding_rates_percent.get(sym)
                want = events[due_ts] * 100.0
                assert got == pytest.approx(want), (
                    f"cycle {cycle} {sym}: served {got}, due period "
                    f"{due_ts} wants {want}"
                )
                # The legacy arm served the very same rate stream.
                assert legacy_rates_per_cycle[cycle][sym] == pytest.approx(want)
            clock.advance(seconds=10)
        new_calls = src.history_calls + src.instrument_calls

        reduction = 1.0 - (new_calls / float(legacy_calls))
        # Recorded for the issue report (run with -s to read it):
        print(
            f"\n[issue341/{package}] 24h x 12 symbols @10s: "
            f"legacy={legacy_calls} calls, new={new_calls} calls, "
            f"reduction={reduction * 100:.2f}%"
        )
        assert reduction >= 0.90, (legacy_calls, new_calls, reduction)


# ======================================================================
# Config surface: env overrides + fail-closed validation
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
class TestConfigSurface:
    def test_from_env_reads_the_new_funding_overrides(self, package):
        md = _md(package)
        cfg = md.MarketDataConfig.from_env({
            md.ENV_FUNDING_PUBLICATION_GRACE: "120.5",
            md.ENV_FUNDING_RETRY_INTERVAL: "15",
            md.ENV_FUNDING_RETRY_MAX: "3",
            md.ENV_FUNDING_INSTRUMENT_TTL: "7200",
        })
        assert cfg.funding_publication_grace_s == 120.5
        assert cfg.funding_retry_interval_s == 15.0
        assert cfg.funding_retry_max == 3
        assert cfg.funding_instrument_ttl_s == 7200.0

    def test_invalid_values_fail_closed(self, package):
        md = _md(package)
        float_envs = (
            md.ENV_FUNDING_PUBLICATION_GRACE,
            md.ENV_FUNDING_RETRY_INTERVAL,
            md.ENV_FUNDING_INSTRUMENT_TTL,
        )
        for env_name in float_envs:
            for bad in ("0", "-1", "abc"):
                with pytest.raises(ValueError):
                    md.MarketDataConfig.from_env({env_name: bad})
        for bad in ("0", "-1", "abc", "2.5"):
            with pytest.raises(ValueError):
                md.MarketDataConfig.from_env({md.ENV_FUNDING_RETRY_MAX: bad})


# ======================================================================
# Issue #340 compatibility + production call-path guarantees
# ======================================================================


class _OkResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class _FundingSession:
    """Minimal requests-Session double for the REAL ``BybitClient``."""

    def __init__(self, rows: list[dict], interval_minutes: int = 480) -> None:
        self.rows = rows
        self.interval_minutes = interval_minutes
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append((url, dict(params or {})))
        if url.endswith("/v5/market/instruments-info"):
            return _OkResponse({"retCode": 0, "retMsg": "OK", "result": {
                "list": [{"symbol": SYM, "fundingInterval": self.interval_minutes}],
            }})
        if url.endswith("/v5/market/funding/history"):
            return _OkResponse({"retCode": 0, "retMsg": "OK",
                                "result": {"list": list(self.rows)}})
        return _OkResponse({"retCode": 0, "retMsg": "OK", "result": {"list": []}})


@pytest.mark.parametrize("package", PACKAGES)
class TestIssue340Compat:
    def test_funding_requests_keep_the_shared_limiter_priority_contract(self, package):
        """#340 contract: funding feed rides P2 and NEVER overrides the
        class or the deadline envelope — open-position monitoring
        (P0 position/orders, P1 marks+bars) keeps strict precedence."""
        from app.exchange import retry_budget

        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        src = ScriptedFundingSource(
            clock, intervals={SYM: 480}, rows={SYM: {T8: _frac(1.0)}},
        )
        captured: list[dict] = []
        raw_get = src._public_get

        def spy(endpoint, **params):
            captured.append(dict(params))
            return raw_get(endpoint, **params)

        src._public_get = spy
        provider = _provider(md, src, clock)
        provider.snapshot(funding_symbols={SYM})
        assert captured, "no funding-layer request captured"
        for params in captured:
            assert "retry_priority" not in params   # no class hijack
            assert "deadline_s" not in params       # no envelope override
            assert "caller_deadline_at" not in params

        # The class table of #340 itself is untouched:
        assert retry_budget.resolve_priority(
            None, "/v5/market/funding/history") == retry_budget.PRIORITY_P2
        assert retry_budget.resolve_priority(
            None, "/v5/market/instruments-info") == retry_budget.PRIORITY_P2
        assert retry_budget.resolve_priority(
            None, "/v5/position/list") == retry_budget.PRIORITY_P0
        assert retry_budget.resolve_priority(
            None, "/v5/market/tickers") == retry_budget.PRIORITY_P1

    def test_production_bybit_client_never_takes_the_legacy_path(self, package):
        """The production feed is period-aware BY CONSTRUCTION: the client
        is always ``BybitClient`` (built by ``production_runtime``), which
        exposes ``_public_get`` — the legacy helper path is reachable only
        for duck-typed scripted doubles and is never taken here."""
        from app.config import Settings
        from app.exchange.bybit_client import BybitClient

        md = _md(package)
        clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
        session = _FundingSession([{
            "symbol": SYM,
            "fundingRate": repr(_frac(1.0)),
            "fundingRateTimestamp": str(T8),
        }])
        client = BybitClient(Settings(bybit_timeout=5), session=session)
        assert callable(getattr(client, "_public_get", None))

        def _no_legacy(symbol):
            raise AssertionError(
                "legacy get_funding_rate reached from the production path"
            )

        client.get_funding_rate = _no_legacy
        provider = _provider(md, client, clock)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}
        # period-aware provenance was recorded (the raw layer was used):
        assert (md.FUNDING_EXCHANGE, md.FUNDING_CATEGORY, SYM, T8) in (
            provider._funding_by_event
        )

        # Steady state: the confirmed period is reused — ZERO funding calls.
        calls_before = len(session.calls)
        clock.advance(seconds=30)
        snap = provider.snapshot(funding_symbols={SYM})
        assert snap.funding_rates_percent == {SYM: pytest.approx(1.0)}
        assert len(session.calls) == calls_before

        # production_runtime constructs exactly this client class:
        import inspect
        import app.paper.me_long_v2_inverse_short_oos2_v2.production_runtime as _pr_oos
        import app.paper.me_long_v2_inverse_short_v3.production_runtime as _pr_v3
        for module in (_pr_oos, _pr_v3):
            source = inspect.getsource(module)
            assert "MarketDataProvider(BybitClient(settings)" in source


# ======================================================================
# Frozen legacy path for scripted doubles (no raw layer): UNCHANGED
# ======================================================================


class _LegacyDouble:
    """Pre-#341 scripted double (``get_funding_rate`` only, percent)."""

    def __init__(self, rows: dict[int, float], clock: _Clock) -> None:
        self.rows = rows
        self._clock = clock
        self.calls = 0

    def get_funding_rate(self, symbol: str) -> float:
        self.calls += 1
        now_ms = int(self._clock().timestamp() * 1000)
        visible = [ts for ts in self.rows if ts <= now_ms]
        if not visible:
            raise LookupError("MISSING")   # old FakeBybitClient convention
        return self.rows[max(visible)]


@pytest.mark.parametrize("package", PACKAGES)
def test_scripted_double_without_raw_layer_keeps_legacy_behaviour(package):
    """Test doubles without ``_public_get`` keep the EXACT pre-#341 feed
    (one ``get_funding_rate`` call per cycle + the age cache fallback) so
    the existing scripted-double suites stay untouched."""
    md = _md(package)
    clock = _Clock(_hms("2026-06-01T08:30:00+00:00"))
    client = _LegacyDouble({T8: 0.01}, clock)
    provider = md.MarketDataProvider(client, clock=clock, config=_config(md))

    snap = provider.snapshot(funding_symbols={SYM})
    assert snap.funding_rates_percent == {SYM: pytest.approx(0.01)}
    assert client.calls == 1

    clock.advance(seconds=30)
    snap = provider.snapshot(funding_symbols={SYM})
    assert snap.funding_rates_percent == {SYM: pytest.approx(0.01)}
    assert client.calls == 2        # legacy polls every cycle — unchanged
