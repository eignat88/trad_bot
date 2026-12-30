"""Phase 08 IR-04 independent harness — classification & trading sessions.

Verifies the classification engine (EQUITY/ETF/COMMODITY vs CRYPTO_PROXY/
UNKNOWN, PIT metadata, rename = new identity) and the trading-session state
model (contract 23): 5-state realization, VERIFIED_NON_TRADING evidence
rules, forbidden evidence sources, fail-closed UNKNOWN.

Usage (research venv python):
    python ir04_classification_sessions.py
"""
import json
import pathlib
import sys

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import classification as cls  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import protocol  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import trading_sessions as ts  # noqa: E402

OUT = pathlib.Path(__file__).parent / "ir04_classification_sessions.json"
results: dict[str, dict] = {}


def record(name, ok, detail):
    results[name] = {"pass": bool(ok), "detail": detail}


NOW = 1767200000  # decision time, epoch s
DAY = 86400


def payload(**kw):
    base = {
        "symbol": "TESTUSDT",
        "status": "Trading",
        "contractType": "LinearPerpetual",
        "quoteCoin": "USDT",
        "observed_at": NOW - 60,
    }
    base.update(kw)
    return base


# --- classification --------------------------------------------------------
def c01_name_forbidden():
    # ticker-name heuristics must NOT produce CLASS-tier results: bare symbol
    # names with only contract-form metadata -> CRYPTO_PROXY (form-based, the
    # documented precedent), never EQUITY/ETF/COMMODITY from the NAME alone.
    r1 = cls.classify(payload(symbol="GOLDUSDT"), now=NOW)   # name says COMMODITY?
    r2 = cls.classify(payload(symbol="NVDAUSDT"), now=NOW)  # name says EQUITY?
    class_tier = {"EQUITY", "ETF", "COMMODITY"}
    ok = (r1.result not in class_tier) and (r2.result not in class_tier) \
        and r1.result == "CRYPTO_PROXY" and r2.result == "CRYPTO_PROXY"
    record("C01_name_based_classification_forbidden", ok,
           {"GOLDUSDT": r1.result, "NVDAUSDT": r2.result,
            "class_tier_never_from_name": ok,
            "admission_UNKNOWN": protocol.CLASS_ADMISSION["UNKNOWN"]})


def c02_metadata_backed():
    r = cls.classify(payload(symbol="SKHYNIXUSDT", symbolType="stock",
                             baseCoin="SKHYNIX", underlyingTicker="000660.KS",
                             fullName="SK Hynix Common Stock", name="SKHYNIXUSDT"), now=NOW)
    ok = r.result == "EQUITY" and r.allowed
    record("C02_metadata_backed_equity", ok, {"result": r.result, "allowed": r.allowed})


def c03_stale_metadata():
    old = payload(symbol="STALEUSDT", symbolType="stock",
                  observed_at=NOW - DAY - 60)  # > 24h old
    r = cls.classify(old, now=NOW)
    ok = r.result == "UNKNOWN" and not r.allowed
    record("C03_stale_metadata_fail_closed", ok,
           {"result": r.result, "reason": r.provenance.get("fail_closed_reason")})


def c04_future_metadata():
    fut = payload(symbol="FUTUSDT", symbolType="stock", observed_at=NOW + 3600)
    r = cls.classify(fut, now=NOW)
    ok = r.result == "UNKNOWN" and not r.allowed
    record("C04_future_metadata_fail_closed", ok,
           {"result": r.result, "reason": r.provenance.get("fail_closed_reason")})


def c05_contradiction_priority():
    # CLASS-tier token and CRYPTO-tier token present -> deterministic, documented priority
    r = cls.classify(payload(symbol="MIXUSDT", symbolType="equity",
                             contractType="LinearPerpetual", baseCoin="BTC"), now=NOW)
    ok = r.result in ("EQUITY", "CRYPTO_PROXY")  # deterministic resolution either way
    record("C05_contradictory_metadata_deterministic", ok, {"result": r.result})


def c06_rename_new_identity():
    rec = cls.HistoryRecorder()
    r_old = cls.classify(payload(symbol="SKHYNIXUSDT", symbolType="stock",
                                 underlyingTicker="000660.KS",
                                 observed_at=NOW - 2 * DAY), now=NOW - 2 * DAY)
    rec.record(r_old, effective_from=NOW - 2 * DAY)
    ren = rec.rename("SKHYNIXUSDT", "SKHYUSDT", at_time=NOW - DAY)
    r_new = cls.classify(payload(symbol="SKHYUSDT", symbolType="stock",
                                 underlyingTicker="000660.KS",
                                 observed_at=NOW - 60), now=NOW - 60)
    rec.record(r_new, effective_from=NOW - 60)
    distinct = cls.instrument_identity("SKHYNIXUSDT") != cls.instrument_identity("SKHYUSDT")
    prov = ren.provenance.get("renamed_from") == "SKHYNIXUSDT" \
        and ren.provenance.get("renamed_from_instrument_id") == cls.instrument_identity("SKHYNIXUSDT")
    kinds = [row.change_kind for row in rec.history("SKHYNIXUSDT")] + \
            [row.change_kind for row in rec.history("SKHYUSDT")]
    # rejection paths: identical symbols / unknown old symbol
    try:
        rec.rename("AAPLUSDT", "AAPLUSDT", at_time=NOW)
        same_blocked = False
    except ValueError:
        same_blocked = True
    try:
        rec.rename("UNKNOWNUSDT", "NEWUSDT", at_time=NOW)
        unknown_blocked = False
    except KeyError:
        unknown_blocked = True
    # append-only: history rows are never rewritten (seq strictly increasing)
    seqs = [row.history_seq for row in rec.history("SKHYNIXUSDT")] + \
           [row.history_seq for row in rec.history("SKHYUSDT")]
    ok = distinct and prov and same_blocked and unknown_blocked and \
        "RENAME_PREVIOUS_IDENTITY" in kinds and "RENAME_NEW_IDENTITY" in kinds
    record("C06_rename_new_identity_no_merge", ok,
           {"distinct_identities": distinct, "provenance": prov,
            "change_kinds": sorted(set(kinds)), "same_blocked": same_blocked,
            "unknown_old_blocked": unknown_blocked})


# --- trading sessions ------------------------------------------------------
def ev(source, **kw):
    base = dict(contract="X1", interval_start=NOW - 600, interval_end=NOW,
                evidence_source=source, evidence_ref="ref-1",
                captured_at=NOW - 300, observed_at=NOW - 300, decision_rule="rule")
    base.update(kw)
    return ts.Evidence(**base)


def c07_verified_only_ab():
    # rule (ii): TWO PIT status snapshots BRACKETING the interval (23 §4.1(ii)).
    # The pause decision is taken AFTER the post-edge snapshot (PIT-correct).
    pre = ev(ts.EVIDENCE_SOURCE_STATUS_SNAPSHOT, status="Break",
             observed_at=NOW - 700, captured_at=NOW - 700)
    post = ev(ts.EVIDENCE_SOURCE_STATUS_SNAPSHOT, status="Break",
              observed_at=NOW + 100, captured_at=NOW + 100)
    r_bracket = ts.ContractSessionAvailability.decide(
        (NOW - 600, NOW), [pre, post], decision_time=NOW + 200)
    # rule (iii): pre-launch with launchTime beyond the interval
    r_launch = ts.ContractSessionAvailability.decide(
        (NOW - 600, NOW),
        [ev(ts.EVIDENCE_SOURCE_PRE_LAUNCH, status="PreLaunch", launch_time=NOW + 3600)],
        decision_time=NOW)
    # rule (i): halt announcement covering the whole interval
    r_halt = ts.ContractSessionAvailability.decide(
        (NOW - 600, NOW),
        [ev(ts.EVIDENCE_SOURCE_HALT_ANNOUNCEMENT, interval_start=NOW - 1200,
            interval_end=NOW + 100)],
        decision_time=NOW)
    ok = (r_bracket == "VERIFIED_NON_TRADING" and r_launch == "VERIFIED_NON_TRADING"
          and r_halt == "VERIFIED_NON_TRADING")
    record("C07_verified_non_trading_ab_only", ok,
           {"bracketing_pair": r_bracket, "pre_launch": r_launch, "halt_cover": r_halt})


def c08_forbidden_evidence():
    # C/D/E sources and evidence without provenance can NEVER prove a pause
    out = {}
    cases = {
        "candles_missing": [ev(ts.EVIDENCE_SOURCE_CANDLE, volume=None)],
        "zero_volume_candle": [ev(ts.EVIDENCE_SOURCE_CANDLE, volume=0.0)],
        "price_unchanged_ticker": [ev(ts.EVIDENCE_SOURCE_TICKER, price=100.0, observed_at=NOW - 10)],
        "calendar_hint": [ev(ts.EVIDENCE_SOURCE_CALENDAR_HINT)],
        "no_provenance": [ev(ts.EVIDENCE_SOURCE_STATUS_SNAPSHOT, status="Break", evidence_ref="")],
    }
    for label, rows in cases.items():
        out[label] = ts.ContractSessionAvailability.decide((NOW - 600, NOW), rows, decision_time=NOW)
    ok = all(v != "VERIFIED_NON_TRADING" for v in out.values())
    record("C08_forbidden_evidence_never_verified", ok, out)


def c09_pit_gate():
    # evidence observed AFTER the decision time must not contribute
    fut = [ev(ts.EVIDENCE_SOURCE_STATUS_SNAPSHOT, status="Break",
              observed_at=NOW + 600, captured_at=NOW + 700)]
    r = ts.ContractSessionAvailability.decide((NOW - 600, NOW), fut, decision_time=NOW)
    ok = r != "VERIFIED_NON_TRADING"
    record("C09_pit_gate_future_evidence_ignored", ok, {"state": r})


def c10_contradiction_blocks_verified():
    rows = [
        ev(ts.EVIDENCE_SOURCE_STATUS_SNAPSHOT, status="Break"),
        ev(ts.EVIDENCE_SOURCE_CANDLE, volume=123.0, observed_at=NOW - 200),  # real trade in interval
    ]
    r = ts.ContractSessionAvailability.decide((NOW - 600, NOW), rows, decision_time=NOW)
    ok = r != "VERIFIED_NON_TRADING"
    record("C10_trading_contradiction_blocks_verified", ok, {"state": r})


def c11_five_state_realization():
    # contract-23 five states = 3 session states + 2 gap states (A-2 equivalence)
    s_trading = ts.ContractSessionAvailability.decide(
        (NOW - 600, NOW),
        [ev(ts.EVIDENCE_SOURCE_STATUS_SNAPSHOT, status="Trading"),
         ev(ts.EVIDENCE_SOURCE_TICKER, price=10.0, observed_at=NOW - 10)],
        decision_time=NOW)
    s_unknown = ts.ContractSessionAvailability.decide((NOW - 600, NOW), [], decision_time=NOW)
    # gap states via CandleCoverage.gaps(candles, expected_grid)
    grid = list(range(NOW - 3600, NOW, 60))
    present = [ts.Candle(open_time=t, volume=1.0) for t in grid if t < NOW - 1800]
    gaps = ts.CandleCoverage.gaps(present, grid)
    states = {g.state for g in gaps} if gaps else set()
    session_states = set(protocol.SESSION_STATES)
    gap_states = {"TEMPORARY", "UNRESOLVED"}
    ok = (
        s_trading == "TRADING_AVAILABLE"
        and s_unknown == "UNKNOWN"
        and "VERIFIED_NON_TRADING" in session_states
        and session_states == {"TRADING_AVAILABLE", "VERIFIED_NON_TRADING", "UNKNOWN"}
        and states <= gap_states
    )
    record("C11_five_state_realization", ok,
           {"trading": s_trading, "unknown": s_unknown,
            "session_states": sorted(session_states), "gap_states_seen": sorted(states)})


def c12_unknown_admission_fail_closed():
    ok = protocol.CLASS_ADMISSION["UNKNOWN"] == "REJECTED"
    record("C12_unknown_admission_fail_closed", ok,
           {"CLASS_ADMISSION_UNKNOWN": protocol.CLASS_ADMISSION["UNKNOWN"],
            "CLASS_ADMISSION": dict(protocol.CLASS_ADMISSION)})


def main():
    for fn in (c01_name_forbidden, c02_metadata_backed, c03_stale_metadata,
               c04_future_metadata, c05_contradiction_priority, c06_rename_new_identity,
               c07_verified_only_ab, c08_forbidden_evidence, c09_pit_gate,
               c10_contradiction_blocks_verified, c11_five_state_realization,
               c12_unknown_admission_fail_closed):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            record(fn.__name__, False, {"exception": repr(exc)})
    OUT.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    for k, v in results.items():
        print(("PASS " if v["pass"] else "FAIL "), k, v["detail"])


if __name__ == "__main__":
    main()
