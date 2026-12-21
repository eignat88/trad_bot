#!/usr/bin/env python
"""Issue #359 — incident source-capture gap audit (READ-ONLY).

``ME_INVERSE_SHORT_ENTRY_QUALITY_SOURCE_CAPTURE_GAP_AUDIT_V1``

Answers, for EVERY upstream ``PRE_FILTER_SOURCE`` event after the activation
freeze: was it captured, and if not — why (event key, symbol, signal time,
captured at, source lineage, reason, age, recovery eligibility, disposition)?

Mandate (Issue #359 §5):

* read-only on BOTH sides — no INSERT/UPDATE/DELETE anywhere, one
  ``READ ONLY`` transaction, no backfill, no cursor writes;
* NO retrospective positions, NO reconstructed trades, NO synthetic outcomes
  in the prospective OOS: this tool only READS and REPORTS;
* an event can only ever be processed again under the ORIGINAL TTL / PIT /
  frozen guards (the runtime enforces them — the audit merely reports which
  of them still pass);
* events before the freeze are counted SEPARATELY in the coverage audit —
  they are outside the prospective window by construction;
* a gap row is emitted for every in-window event that has neither a
  ``source_event`` row nor a ``source_disposition`` row — the exact silent
  hole the incident left behind.

Usage
-----
    python tools/research/me_pqo_source_capture_gap_audit_v1.py \\
        --dsn "$ME_PQO_DSN" \\
        --out reports/me_inverse_short_entry_quality_source_capture_recovery_v1

Outputs ``02_gap_audit_rows.csv`` and ``03_gap_audit_summary.md``.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import sys
from typing import Any, Iterable, Mapping, Sequence

sys.path.insert(0, os.getcwd())

# ---------------------------------------------------------------------------
# Frozen identity (never read from anywhere mutable)
# ---------------------------------------------------------------------------
EXPERIMENT_ID = "ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1"
SCHEMA = "research_me_entry_quality_prospective_oos"
UPSTREAM_TABLE = "dds.me_long_v2_inverse_short_oos2_v2_event"
#: The activation freeze of the experiment (098 guard cross-checked at run).
FREEZE_TS = dt.datetime(2026, 12, 11, 9, 49, 58, 741648, tzinfo=dt.timezone.utc)
#: Frozen entry TTL per variant (minutes) — the ORIGINAL guard, never changed.
ENTRY_TTL_MINUTES = {"A": 120, "C": 120, "J": 120, "K": 15}
VARIANT_IDS = ("A", "C", "J", "K")

GAP_COLUMNS = (
    "event_key", "symbol", "signal_time", "captured_at", "source_lineage",
    "capture_state", "reason", "age_seconds", "in_window",
    "recovery_eligibility", "recoverable_for_variants", "disposition",
)


def _iso(value: dt.datetime | None) -> str:
    return value.isoformat() if value is not None else ""


def _as_utc(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def gap_row_for(upstream: Mapping[str, Any], *,
                source_row: Mapping[str, Any] | None,
                disposition: Mapping[str, Any] | None,
                freeze_ts: dt.datetime,
                now: dt.datetime) -> dict[str, Any]:
    """Classify ONE upstream event into one audit row (pure)."""
    event_key = str(upstream.get("event_key") or "")
    signal_time = _as_utc(upstream.get("signal_time"))
    captured_at = _as_utc(upstream.get("captured_at"))
    lineage = upstream.get("lineage") or {}
    age_seconds = ((now - captured_at).total_seconds()
                   if captured_at is not None else None)

    in_window = bool(signal_time is not None and signal_time > freeze_ts
                     and (captured_at is None or captured_at >= freeze_ts))
    persistable = bool(signal_time is not None and signal_time > freeze_ts)

    # recovery eligibility: ONLY the original frozen guards decide
    recoverable_for: list[str] = []
    if in_window and signal_time is not None:
        age_minutes = (now - signal_time).total_seconds() / 60.0
        recoverable_for = [v for v in VARIANT_IDS
                           if age_minutes < ENTRY_TTL_MINUTES[v]]
    if not persistable:
        eligibility = "PRE_FREEZE_OUT_OF_SCOPE"
    elif not in_window:
        # signal is in-window but capture predates the freeze: the 098
        # guard refuses the row, so it can never be persisted legally.
        eligibility = "NOT_PERSISTABLE_CAPTURE_BEFORE_FREEZE"
    elif recoverable_for:
        eligibility = "REPROCESS_UNDER_FROZEN_GUARDS"
    else:
        eligibility = "EXPIRED_TTL_NO_REPROCESS"

    if source_row is not None:
        capture_state = "CAPTURED"
        reason = "persisted as source_event and distributed to A/C/J/K"
        final_disposition = "CAPTURED_SOURCE_EVENT"
    elif disposition is not None:
        capture_state = "REFUSED_OR_FAILED"
        reason = str(disposition.get("reason") or "")
        final_disposition = str(disposition.get("disposition") or "UNKNOWN")
    else:
        capture_state = "MISSED"
        reason = ("no source_event row AND no source_disposition row — "
                  "the Issue #359 silent-capture gap")
        final_disposition = "MISSED_NO_RECORD"

    return {
        "event_key": event_key,
        "symbol": str(upstream.get("symbol") or ""),
        "signal_time": _iso(signal_time),
        "captured_at": _iso(captured_at),
        "source_lineage": json.dumps(
            lineage, sort_keys=True, default=str, ensure_ascii=True),
        "capture_state": capture_state,
        "reason": reason,
        "age_seconds": (None if age_seconds is None else round(age_seconds, 3)),
        "in_window": in_window,
        "recovery_eligibility": eligibility,
        "recoverable_for_variants": ",".join(recoverable_for),
        "disposition": final_disposition,
    }


def build_gap_rows(upstream_rows: Sequence[Mapping[str, Any]],
                   source_rows: Iterable[Mapping[str, Any]],
                   disposition_rows: Iterable[Mapping[str, Any]], *,
                   freeze_ts: dt.datetime = FREEZE_TS,
                   now: dt.datetime) -> list[dict[str, Any]]:
    """Classify the whole upstream stream against both research ledgers."""
    source_by_identity = {
        str(r.get("source_identity") or r.get("event_key") or ""): r
        for r in source_rows
    }
    dispositions_by_key: dict[str, Mapping[str, Any]] = {}
    for r in disposition_rows:
        dispositions_by_key.setdefault(str(r.get("event_key") or ""), r)

    rows = [
        gap_row_for(
            up,
            source_row=source_by_identity.get(str(up.get("event_key") or "")),
            disposition=dispositions_by_key.get(str(up.get("event_key") or "")),
            freeze_ts=freeze_ts, now=now)
        for up in upstream_rows
    ]
    rows.sort(key=lambda r: (r["captured_at"], r["event_key"]))
    return rows


def summarise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Coverage summary — pre-freeze rows counted SEPARATELY."""
    in_window = [r for r in rows if r["in_window"]]
    pre_freeze = [r for r in rows if not r["in_window"]]
    missed = [r for r in in_window if r["capture_state"] != "CAPTURED"]
    captured = [r for r in in_window if r["capture_state"] == "CAPTURED"]
    by_disposition: dict[str, int] = {}
    for r in missed:
        key = str(r["disposition"])
        by_disposition[key] = by_disposition.get(key, 0) + 1
    return {
        "upstream_rows_total": len(rows),
        "in_window_total": len(in_window),
        "pre_freeze_total": len(pre_freeze),      # separate, out of scope
        "captured_in_window": len(captured),
        "missed_in_window": len(missed),
        "source_capture_coverage": (
            round(len(captured) / len(in_window), 6) if in_window else None),
        "missed_by_disposition": dict(sorted(by_disposition.items())),
        "reprocessable_now": sum(
            1 for r in missed
            if r["recovery_eligibility"] == "REPROCESS_UNDER_FROZEN_GUARDS"),
        "expired_no_reprocess": sum(
            1 for r in missed
            if r["recovery_eligibility"] == "EXPIRED_TTL_NO_REPROCESS"),
    }


def rows_to_csv(rows: Sequence[Mapping[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(GAP_COLUMNS))
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, "") for k in GAP_COLUMNS})
    return buf.getvalue()


def render_markdown(rows: Sequence[Mapping[str, Any]],
                    summary: Mapping[str, Any],
                    meta: Mapping[str, Any]) -> str:
    lines = [
        "# Issue #359 — source-capture gap audit (incident window)",
        "",
        f"- experiment: ``{EXPERIMENT_ID}``",
        f"- activation ``freeze_ts``: ``{_iso(FREEZE_TS)}``",
        f"- audit generated at: ``{meta.get('generated_at', '')}``",
        f"- upstream stream: ``{UPSTREAM_TABLE}`` (READ-ONLY)",
        f"- research schema: ``{SCHEMA}`` (READ-ONLY)",
        "- posture: **no writes, no backfill, no positions, no outcomes** — "
        "recovery is only ever possible under the ORIGINAL TTL / PIT / "
        "frozen guards, enforced by the runtime itself.",
        "",
        "## Coverage",
        "",
        "| metric | value |",
        "| --- | --- |",
    ]
    for key in ("upstream_rows_total", "in_window_total", "pre_freeze_total",
                "captured_in_window", "missed_in_window",
                "source_capture_coverage", "reprocessable_now",
                "expired_no_reprocess"):
        lines.append(f"| {key} | {summary.get(key)} |")
    lines += ["", "### Missed in-window events by disposition", "",
              "| disposition | count |", "| --- | --- |"]
    for key, value in (summary.get("missed_by_disposition") or {}).items():
        lines.append(f"| {key} | {value} |")
    lines += [
        "",
        "Pre-freeze rows are counted SEPARATELY (``pre_freeze_total``): they "
        "are outside the prospective window by construction and can never "
        "become positions or outcomes of this experiment.",
        "",
        "## Missed / refused events (per-event detail)",
        "",
        "| event_key | symbol | signal_time | captured_at | state | "
        "disposition | reason | age_s | recovery | for |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    detail = [r for r in rows if r["capture_state"] != "CAPTURED"]
    for r in detail:
        reason = str(r["reason"]).replace("|", "\\|")[:120]
        lines.append(
            f"| {r['event_key']} | {r['symbol']} | {r['signal_time']} | "
            f"{r['captured_at']} | {r['capture_state']} | {r['disposition']} | "
            f"{reason} | {r['age_seconds']} | {r['recovery_eligibility']} | "
            f"{r['recoverable_for_variants']} |")
    if not detail:
        lines.append("| — | — | — | — | — | — | no missed/refused events | — | — | — |")
    lines += [
        "",
        "The full per-event table (including captured events and the source "
        "lineage JSON) is in ``02_gap_audit_rows.csv``.",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# READ-ONLY database access
# ---------------------------------------------------------------------------
_READ_UPSTREAM = (
    f"SELECT event_key, symbol, signal_time, captured_at, lineage "
    f"FROM {UPSTREAM_TABLE} ORDER BY captured_at, event_key"
)
_READ_SOURCE = (
    f"SELECT event_key, source_identity, symbol, signal_time, captured_at "
    f"FROM {SCHEMA}.source_event ORDER BY captured_at, source_identity"
)
_READ_ACTIVATION = (
    f"SELECT status, freeze_ts FROM {SCHEMA}.activation LIMIT 1"
)
#: The accounting ledgers ship with the Issue #359 fix (migration 100); while
#: it is not deployed the tables do not exist yet — that is exactly the
#: incident state (nothing recorded), not an error.
_READ_DISPOSITIONS_GUARDED = (
    f"SELECT event_key, disposition, reason, signal_time, captured_at, "
    f"retryable, attempts FROM {SCHEMA}.source_disposition "
    f"ORDER BY recorded_at, disposition_key"
)


def collect_rows(dsn: str, *, now: dt.datetime,
                 freeze_ts: dt.datetime = FREEZE_TS):
    """Fetch both ledgers + the upstream stream in ONE read-only transaction."""
    import psycopg2
    conn = psycopg2.connect(dsn)
    try:
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '120s'")
            cur.execute(_READ_ACTIVATION)
            activation = cur.fetchone()
            if activation is not None and activation[1] is not None:
                db_freeze = activation[1]
                if db_freeze.tzinfo is None:
                    db_freeze = db_freeze.replace(tzinfo=dt.timezone.utc)
                if db_freeze.astimezone(dt.timezone.utc) != freeze_ts:
                    raise SystemExit(
                        "REFUSED: activation freeze_ts in the database "
                        f"({db_freeze.isoformat()}) does not match the frozen "
                        f"audit constant ({freeze_ts.isoformat()})")
            cur.execute(_READ_UPSTREAM)
            upstream = [dict(zip(("event_key", "symbol", "signal_time",
                                  "captured_at", "lineage"), r))
                        for r in cur.fetchall()]
            cur.execute(_READ_SOURCE)
            source = [dict(zip(("event_key", "source_identity", "symbol",
                                "signal_time", "captured_at"), r))
                      for r in cur.fetchall()]
            cur.execute(
                f"SELECT to_regclass('{SCHEMA}.source_disposition') IS NOT NULL")
            has_dispositions = bool(cur.fetchone()[0])
            dispositions: list[dict[str, Any]] = []
            if has_dispositions:
                cur.execute(_READ_DISPOSITIONS_GUARDED)
                dispositions = [dict(zip(("event_key", "disposition", "reason",
                                          "signal_time", "captured_at",
                                          "retryable", "attempts"), r))
                                for r in cur.fetchall()]
        conn.rollback()          # READ ONLY — nothing to commit, ever
    finally:
        conn.close()
    rows = build_gap_rows(upstream, source, dispositions,
                          freeze_ts=freeze_ts, now=now)
    return rows, summarise(rows)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=os.environ.get("ME_PQO_DSN", ""))
    parser.add_argument("--out", default=(
        "reports/me_inverse_short_entry_quality_source_capture_recovery_v1"))
    parser.add_argument("--now", default=None,
                        help="ISO-8601 audit instant (default: now, UTC)")
    args = parser.parse_args(argv)
    if not args.dsn:
        print("ERROR: --dsn or ME_PQO_DSN is required", file=sys.stderr)
        return 2
    now = (dt.datetime.fromisoformat(args.now.replace("Z", "+00:00"))
           if args.now else dt.datetime.now(dt.timezone.utc))
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)

    rows, summary = collect_rows(args.dsn, now=now)
    os.makedirs(args.out, exist_ok=True)
    csv_path = os.path.join(args.out, "02_gap_audit_rows.csv")
    md_path = os.path.join(args.out, "03_gap_audit_summary.md")
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        fh.write(rows_to_csv(rows))
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(render_markdown(rows, summary, {
            "generated_at": now.astimezone(dt.timezone.utc).isoformat()}))
    print(json.dumps(summary, indent=2, default=str))
    print(f"wrote {csv_path}")
    print(f"wrote {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
