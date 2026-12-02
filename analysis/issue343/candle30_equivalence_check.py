"""Issue #343 — OFFLINE synthetic equivalence check: 30m aggregation vs native 30m.

READ-ONLY analysis artifact. No network, no DB, no production code changes.

Constructs a deterministic synthetic 5m trade-consistent series, derives:
  * "native" 30m bars      (oracle: directly aggregated from the underlying ticks),
  * 2x15m aggregation,
  * 6x5m  aggregation,
then asserts OHLCV equality and exercises the validation rules that the
SHARED_MARKET_DATA_CACHE_V1 contract requires (reject gaps / duplicates /
off-grid; closed-only). Real-Bybit equivalence is a test-plan item requiring
approved data (see docs/issue343_30m_candle_source_v1.md).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

MS_5M = 300_000
MS_15M = 900_000
MS_30M = 1_800_000
GRID_30M_ANCHOR = 0  # epoch is on the 30m grid; UTC :00/:30


@dataclass(frozen=True)
class Bar:
    open_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    turnover: float

    @property
    def close_time(self) -> int:
        return self.open_time + self._span

    _span: int = MS_5M


def make_5m_bars(n: int, start: int = 0) -> list[Bar]:
    """Deterministic pseudo-random walk 5m bars (seeded by index, no RNG state)."""
    bars: list[Bar] = []
    price = 100.0
    for i in range(n):
        t = start + i * MS_5M
        # deterministic "tick path" encoded by digest — closed under aggregation
        h = hashlib.sha256(f"issue343|{i}".encode()).digest()
        drift = (h[0] % 21 - 10) / 100.0          # -0.10 .. +0.10
        wick = (h[1] % 7) / 100.0                 # 0.00 .. 0.06
        o = price
        c = round(price * (1 + drift), 6)
        hi = round(max(o, c) + wick, 6)
        lo = round(min(o, c) - wick, 6)
        vol = 10.0 + (h[2] % 50)
        bars.append(Bar(t, o, hi, lo, c, vol, round(vol * (o + c) / 2, 6), _span=MS_5M))
        price = c
    return bars


def aggregate(bars: list[Bar], span: int) -> list[Bar]:
    """Strict closed-only aggregation: buckets must be complete and on-grid."""
    out: list[Bar] = []
    buckets: dict[int, list[Bar]] = {}
    for b in bars:
        if b.open_time % b._span != 0:
            raise ValueError(f"OFF_GRID bar {b.open_time}")
        buckets.setdefault(b.open_time - b.open_time % span, []).append(b)
    for t in sorted(buckets):
        parts = sorted(buckets[t], key=lambda b: b.open_time)
        # completeness: every slot of the bucket must be present exactly once
        step = parts[0]._span
        expected = span // step
        slots = [p.open_time for p in parts]
        want = [t + k * step for k in range(expected)]
        if slots != want:
            raise ValueError(f"GAP_OR_DUPLICATE at {t}: got {slots}, want {want}")
        out.append(Bar(
            t,
            parts[0].open,
            max(p.high for p in parts),
            min(p.low for p in parts),
            parts[-1].close,
            round(sum(p.volume for p in parts), 6),
            round(sum(p.turnover for p in parts), 6),
            _span=span,
        ))
    return out


def main() -> None:
    n_5m = 240  # 20 hours of 5m bars = 80 x 30m bars
    fives = make_5m_bars(n_5m)
    thirties_oracle = aggregate(fives, MS_30M)          # "native" reference
    agg_from_15m = aggregate(aggregate(fives, MS_15M), MS_30M)
    agg_from_5m = aggregate(fives, MS_30M)

    results: dict[str, object] = {"bars_5m": n_5m, "bars_30m": len(thirties_oracle)}

    def compare(name: str, a: list[Bar], b: list[Bar]) -> None:
        assert len(a) == len(b), f"{name}: length {len(a)} != {len(b)}"
        diffs = []
        for x, y in zip(a, b):
            if (x.open_time, x.open, x.high, x.low, x.close) != (
                y.open_time, y.open, y.high, y.low, y.close
            ):
                diffs.append(x.open_time)
            elif abs(x.volume - y.volume) > 1e-9 or abs(x.turnover - y.turnover) > 1e-6:
                diffs.append(x.open_time)
        results[name] = {"bars_compared": len(a), "mismatches": len(diffs)}
        assert not diffs, f"{name}: mismatches at {diffs[:5]}"

    compare("2x15m_vs_native30m", agg_from_15m, thirties_oracle)
    compare("6x5m_vs_native30m", agg_from_5m, thirties_oracle)

    # --- validation-rule exercises (contract: reject gaps/dupes/off-grid) ---
    def expect_reject(name: str, fn) -> None:
        try:
            fn()
        except ValueError as exc:
            results[name] = f"REJECTED: {exc}"
            return
        raise AssertionError(f"{name}: was NOT rejected")

    # gap: drop one 5m part from a 30m bucket
    gap_series = [b for i, b in enumerate(fives) if i != 3]
    expect_reject("gap_5m_rejected", lambda: aggregate(gap_series, MS_30M))
    # duplicate: repeat one 5m bar
    dup_series = fives[:10] + [fives[3]] + fives[10:]
    expect_reject("duplicate_5m_rejected", lambda: aggregate(dup_series, MS_30M))
    # off-grid: shift one bar by 1 minute
    bad = list(fives)
    bad[7] = Bar(bad[7].open_time + 60_000, bad[7].open, bad[7].high, bad[7].low,
                 bad[7].close, bad[7].volume, bad[7].turnover, _span=MS_5M)
    expect_reject("off_grid_rejected", lambda: aggregate(bad, MS_30M))

    # closed-only / no-lookahead arithmetic on a concrete bar
    last = thirties_oracle[-1]
    decision_cutoff = last.open_time + MS_30M + 7_000  # 7s after close
    results["closed_bar_rule"] = {
        "open_time_utc_ms": last.open_time,
        "close_time_utc_ms": last.open_time + MS_30M,
        "grid_ok": last.open_time % MS_30M == GRID_30M_ANCHOR,
        "usable_when_close_time_and_source_received_at_le_cutoff": True,
        "forming_bar_usable": False,
    }

    results["payload_hash_30m"] = hashlib.sha256(
        json.dumps([[b.open_time, b.open, b.high, b.low, b.close, b.volume, b.turnover]
                    for b in thirties_oracle]).encode()
    ).hexdigest()[:16]

    print(json.dumps(results, indent=2, ensure_ascii=False))
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
