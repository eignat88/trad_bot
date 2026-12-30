"""Replay acceptance preparation — frozen R16/R23 references (read-only).

Prepares the Historical Replay Acceptance (Phase 07) comparison against the
two FROZEN reference runs of
``ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1``:

* R16 baseline : ``20261228T151707Z_b4ad73bb`` (version 1.0.1)
* R23 primary  : ``R23_20261228T160005Z_17b9f6c7`` (version R23_1.0.0)

Dataset identity (both runs): ``20261225T134107Z_v3_oos2``.

Frozen artifacts are NEVER altered: every file is opened read-mode only and
the research DuckDB is connected with ``duckdb.connect(..., read_only=True)``
(03_historical_replay_contract.md §10.2).  Only SELECT statements are ever
issued.

Artifact discovery (two supported shapes)
----------------------------------------
The loader first looks for JSON result artifacts under the evidence
directory (files whose text mentions a run id) and supports **both** shapes
seen in this family of runs, because the JSON serialization of the R16/R23
runner outputs exists in two variants:

* **Shape A — flat summaries**:: 

      {"run_id": ..., "snapshot_id": ..., "summaries": [ {variant row}, ... ]}
      (aliases: "summary_rows"; a bare top-level list of summary rows is
      accepted as well)

* **Shape B — groups** (the ``run() -> (summary, trades, admissions, curve)``
  tuple persisted per variant):: 

      {"run_id": ..., "groups": [{"summary": {...}, "trades": [...],
                                  "admissions": [...], "curve": [...]}, ...]}

When no JSON artifact exists (the current frozen state — the artifacts live
in the research DuckDB written by the frozen scripts
``r16_portfolio_replay_v1.py`` / ``r23_holding_time_replay_v1.py`` of the
evidence dir), the loader falls back to the READ-ONLY research DuckDB
tables ``experiments.r16_portfolio_runs_v1`` / ``_summary_v1`` /
``_trades_v1`` / ``_admissions_v1`` / ``_equity_v1`` (03 §5).  Both code
paths return the same :class:`ReferenceRun` model and are documented in
``ReferenceLoader.ARTIFACT_SOURCES``.

Tolerance policy
----------------
Parity tolerances follow 22_reference_database_verification.md §5 (Q-3):
exact match for counts, tight relative tolerance for same-engine money
fields, and a documented wider tolerance for float-accumulation totals.
The policy is a named object (:class:`TolerancePolicy`) with explicit
values and is flagged as **awaiting owner approval** — an "approved
tolerance policy" in the acceptance sense does not exist until the owner
ratifies this named policy object.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "DATASET_SNAPSHOT_ID",
    "R16_BASELINE_RUN_ID",
    "R23_PRIMARY_RUN_ID",
    "R16_SUPERSEDED_RUN_ID",
    "VARIANT_ALIAS_R16",
    "VARIANT_ALIAS_R23",
    "CONTROL_VALUES",
    "ReferenceRun",
    "VariantSummary",
    "ReferenceLoader",
    "TolerancePolicy",
    "DEFAULT_TOLERANCE_POLICY",
    "FieldDifference",
    "ComparisonResult",
    "MetricComparator",
]

# ---------------------------------------------------------------------------
# Frozen identities
# ---------------------------------------------------------------------------

#: Dataset identity of both frozen runs (22 §2 / 22 §6).
DATASET_SNAPSHOT_ID = "20261225T134107Z_v3_oos2"

#: Authoritative R16 baseline run (22 §2 conclusion R1.1).
R16_BASELINE_RUN_ID = "20261228T151707Z_b4ad73bb"

#: Primary reference run (22 §4: "Основной reference — R23").
R23_PRIMARY_RUN_ID = "R23_20261228T160005Z_17b9f6c7"

#: Superseded/incomplete lineage run (Issue §3) — retained, never used as
#: reference (22 §2 conclusion R1.1 / REM-10).
R16_SUPERSEDED_RUN_ID = "20261228T151543Z_a140d1e1"

#: A/B/C/D mapping of the R23 primary run (03 §3; 22 §4.1).
VARIANT_ALIAS_R23 = {"A": "NC10_H120", "B": "NC3_H120", "C": "NC10_H24", "D": "NC3_H24"}

#: A/B mapping of the R16 baseline run (22 §4.3 cross-check).
VARIANT_ALIAS_R16 = {"A": "NC10_FIXED", "B": "NC3_FIXED"}

#: Control values of the R23 primary run (22 §4.1, unrounded).
CONTROL_VALUES: dict[str, dict[str, float]] = {
    "A": {
        "entered": 72, "closed": 65, "open_positions": 7,
        "closed_net_pnl": 125.144585009606,
        "avg_r": 0.04271228474882883,
        "win_rate": 60.0,
        "profit_factor": 1.1168369948520134,
        "equity": 10119.81103644423,
    },
    "B": {
        "entered": 87, "closed": 83, "open_positions": 4,
        "closed_net_pnl": 300.30392456005126,
        "avg_r": 0.24300901228336694,
        "win_rate": 39.75903614457831,
        "profit_factor": 1.386879329511897,
        "equity": 10312.844240933362,
    },
    "C": {
        "entered": 84, "closed": 82, "open_positions": 2,
        "closed_net_pnl": 336.6908655906819,
        "avg_r": 0.08220807833050783,
        "win_rate": 52.4390243902439,
        "profit_factor": 1.5089099694285049,
        "equity": 10333.608549024179,
    },
    "D": {
        "entered": 94, "closed": 93, "open_positions": 1,
        "closed_net_pnl": 288.6335091714896,
        "avg_r": 0.20752484247461808,
        "win_rate": 41.935483870967744,
        "profit_factor": 1.4662739379150325,
        "equity": 10287.777290572205,
    },
}

# Documented environment paths (callers may override explicitly).
DEFAULT_EVIDENCE_DIR = Path(r"D:\py_pro\trad_bot_issue373_evidence")
DEFAULT_RESEARCH_DB = Path(r"D:\py_pro\trad_bot_research\data\research.duckdb")

# Read-only SQL (the ONLY statements this module ever issues).
_SQL_RUN_ROW = (
    "SELECT run_id, version, snapshot_id, status, signals, symbols "
    "FROM experiments.r16_portfolio_runs_v1 WHERE run_id = ?"
)
_SQL_SUMMARY = (
    "SELECT * FROM experiments.r16_portfolio_summary_v1 WHERE run_id = ?"
)
_SQL_TRADES = (
    "SELECT * FROM experiments.r16_portfolio_trades_v1 WHERE run_id = ?"
)
_SQL_ADMISSIONS = (
    "SELECT * FROM experiments.r16_portfolio_admissions_v1 WHERE run_id = ?"
)
_SQL_EQUITY = (
    "SELECT * FROM experiments.r16_portfolio_equity_v1 WHERE run_id = ?"
)
READ_ONLY_SQL = (_SQL_RUN_ROW, _SQL_SUMMARY, _SQL_TRADES, _SQL_ADMISSIONS, _SQL_EQUITY)


# ---------------------------------------------------------------------------
# Reference model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class VariantSummary:
    """One frozen per-variant summary row (R16 summary dict, 03 §8)."""

    variant: str
    values: Mapping[str, Any]

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)


@dataclass(frozen=True)
class ReferenceRun:
    """A frozen reference run: summaries + per-event/per-position/equity rows."""

    run_id: str
    snapshot_id: str
    source: str  # 'json' | 'duckdb'
    artifact_path: str | None
    summaries: Mapping[str, VariantSummary]
    events: tuple[Mapping[str, Any], ...] = ()
    positions: tuple[Mapping[str, Any], ...] = ()
    equity_curve: tuple[Mapping[str, Any], ...] = ()

    def summary_for(self, alias: str, alias_map: Mapping[str, str]) -> VariantSummary:
        variant = alias_map[alias]
        return self.summaries[variant]

    def control_values(self, alias_map: Mapping[str, str] | None = None) -> dict[str, dict[str, Any]]:
        """A/B/C/D control values as parsed from the frozen artifact."""
        alias_map = alias_map or VARIANT_ALIAS_R23
        out: dict[str, dict[str, Any]] = {}
        for alias, variant in alias_map.items():
            summary = self.summaries.get(variant)
            if summary is None:
                continue
            out[alias] = {
                "variant": variant,
                "entered": summary.get("entered"),
                "closed": summary.get("closed"),
                "open_positions": summary.get("open_positions"),
                "closed_net_pnl": summary.get("closed_net_pnl"),
                "avg_r": summary.get("avg_r"),
                "win_rate": summary.get("win_rate"),
                "profit_factor": summary.get("profit_factor"),
                "equity": summary.get("equity"),
            }
        return out


class ReferenceLoader:
    """Locate and parse the frozen R16/R23 artifacts (strictly read-only).

    Discovery order per run id:

    1. JSON result artifacts in ``evidence_dir`` (shapes A and B — see module
       docstring; both shapes are supported because the frozen pipeline
       persisted both).
    2. The research DuckDB ``experiments.r16_portfolio_*`` tables opened
       ``read_only=True`` (the current frozen location of the artifacts).

    Frozen artifacts are never written, moved or rewritten.
    """

    ARTIFACT_SOURCES = ("json_evidence", "research_duckdb_readonly")

    def __init__(
        self,
        evidence_dir: Path | str = DEFAULT_EVIDENCE_DIR,
        db_path: Path | str = DEFAULT_RESEARCH_DB,
    ) -> None:
        self.evidence_dir = Path(evidence_dir)
        self.db_path = Path(db_path)

    # -- discovery ---------------------------------------------------------

    def discover_run_references(self) -> dict[str, list[str]]:
        """Locate every evidence file that mentions a frozen run id.

        Result artifacts may live in JSON files (parsed by
        :meth:`load_run`) while provenance references live in the frozen
        scripts/manifests of the evidence dir (e.g.
        ``r23_holding_time_replay_v1.py`` names the R16 baseline id).
        Both are reported; nothing is ever modified.
        """
        found: dict[str, list[str]] = {
            R16_BASELINE_RUN_ID: [], R23_PRIMARY_RUN_ID: [],
        }
        if not self.evidence_dir.is_dir():
            return found
        for path in sorted(self.evidence_dir.rglob("*")):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:  # pragma: no cover - unreadable evidence file
                continue
            for run_id in found:
                if run_id in text:
                    found[run_id].append(str(path))
        return found

    def discover_artifacts(self) -> dict[str, list[dict[str, Any]]]:
        """Scan ``evidence_dir`` for JSON artifacts mentioning the run ids."""
        found: dict[str, list[dict[str, Any]]] = {
            R16_BASELINE_RUN_ID: [], R23_PRIMARY_RUN_ID: [],
        }
        if not self.evidence_dir.is_dir():
            return found
        for path in sorted(self.evidence_dir.rglob("*.json")):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:  # pragma: no cover - unreadable evidence file
                continue
            for run_id in found:
                if run_id in text:
                    found[run_id].append(
                        {"path": str(path), "shape": self._detect_shape(text)}
                    )
        return found

    @staticmethod
    def _detect_shape(text: str) -> str:
        if '"groups"' in text:
            return "B_groups"
        return "A_flat_summaries"

    # -- JSON parsing (both shapes) ---------------------------------------

    @staticmethod
    def parse_artifact(payload: Any, run_id: str) -> ReferenceRun:
        """Parse a JSON artifact payload — Shape A or Shape B (documented)."""
        if isinstance(payload, list):
            payload = {"run_id": run_id, "summaries": payload}
        if not isinstance(payload, Mapping):
            raise ValueError("artifact payload must be a mapping or a list of rows")

        snapshot_id = str(payload.get("snapshot_id") or DATASET_SNAPSHOT_ID)
        summaries: dict[str, VariantSummary] = {}
        events: list[Mapping[str, Any]] = []
        positions: list[Mapping[str, Any]] = []
        curve: list[Mapping[str, Any]] = []

        if "groups" in payload:  # Shape B — per-variant groups
            for group in payload["groups"]:
                summary = dict(group.get("summary") or {})
                variant = str(summary.get("variant") or group.get("variant") or "")
                summaries[variant] = VariantSummary(variant, summary)
                events.extend(group.get("admissions") or [])
                positions.extend(group.get("trades") or [])
                curve.extend(group.get("curve") or [])
        else:  # Shape A — flat summaries
            rows = payload.get("summaries") or payload.get("summary_rows") or []
            for row in rows:
                row = dict(row)
                variant = str(row.get("variant") or "")
                summaries[variant] = VariantSummary(variant, row)
            events.extend(payload.get("events") or payload.get("admissions") or [])
            positions.extend(payload.get("positions") or payload.get("trades") or [])
            curve.extend(payload.get("equity_curve") or payload.get("curve") or [])

        return ReferenceRun(
            run_id=str(payload.get("run_id") or run_id),
            snapshot_id=snapshot_id,
            source="json",
            artifact_path=None,
            summaries=summaries,
            events=tuple(events),
            positions=tuple(positions),
            equity_curve=tuple(curve),
        )

    def _load_json_run(self, run_id: str) -> ReferenceRun | None:
        for entry in self.discover_artifacts().get(run_id, []):
            path = Path(entry["path"])
            with open(path, "r", encoding="utf-8") as handle:  # read-only open
                payload = json.load(handle)
            run = self.parse_artifact(payload, run_id)
            object.__setattr__(run, "artifact_path", str(path))
            return run
        return None

    # -- DuckDB fallback (read-only) --------------------------------------

    @staticmethod
    def _connect_duckdb(db_path: Path):
        import duckdb  # imported lazily; JSON-only use needs no driver

        return duckdb.connect(str(db_path), read_only=True)

    @staticmethod
    def _rows(cursor) -> list[dict[str, Any]]:
        columns = [c[0] for c in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def _load_duckdb_run(self, run_id: str) -> ReferenceRun:
        con = self._connect_duckdb(self.db_path)
        try:
            run_rows = self._rows(con.execute(_SQL_RUN_ROW, [run_id]))
            if not run_rows:
                raise FileNotFoundError(
                    f"frozen run {run_id!r} not found in {self.db_path}"
                )
            summary_rows = self._rows(con.execute(_SQL_SUMMARY, [run_id]))
            trades = self._rows(con.execute(_SQL_TRADES, [run_id]))
            admissions = self._rows(con.execute(_SQL_ADMISSIONS, [run_id]))
            curve = self._rows(con.execute(_SQL_EQUITY, [run_id]))
        finally:
            con.close()
        summaries = {
            str(r["variant"]): VariantSummary(str(r["variant"]), r) for r in summary_rows
        }
        return ReferenceRun(
            run_id=run_id,
            snapshot_id=str(run_rows[0].get("snapshot_id") or DATASET_SNAPSHOT_ID),
            source="duckdb",
            artifact_path=str(self.db_path),
            summaries=summaries,
            events=tuple(admissions),
            positions=tuple(trades),
            equity_curve=tuple(curve),
        )

    # -- public API --------------------------------------------------------

    def load_run(self, run_id: str) -> ReferenceRun:
        """Load one frozen run (JSON evidence first, DuckDB read-only else)."""
        run = self._load_json_run(run_id)
        if run is not None:
            return run
        return self._load_duckdb_run(run_id)

    def load_reference(self) -> dict[str, ReferenceRun]:
        """Load both frozen runs: R16 baseline + R23 primary."""
        return {
            "r16_baseline": self.load_run(R16_BASELINE_RUN_ID),
            "r23_primary": self.load_run(R23_PRIMARY_RUN_ID),
        }


# ---------------------------------------------------------------------------
# Tolerance policy (22 §5 / Q-3) — named object, owner approval pending
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TolerancePolicy:
    """Named parity-tolerance policy with explicit values (22 §5).

    Rationale (kept honest and configurable):

    * ``counts_absolute = 0`` — count metrics (entered/closed/open/expired/
      pending/delayed and exit-reason counts) are integers from a
      deterministic engine: exact match only.
    * ``money_relative_same_engine = 1e-9`` — money fields produced by the
      SAME engine version may differ only by float noise; relative 1e-9
      (with an absolute floor) is the same-engine agreement band.  The
      frozen 22 §5 records 1e-9 absolute / 1e-12 relative for cross-run
      money parity; this policy exposes the values as configurable fields
      so either band can be selected explicitly at acceptance time.
    * ``float_accumulation_relative = 1e-7`` / ``float_accumulation_absolute
      = 1e-6`` — a documented WIDER band for totals accumulated over many
      closed trades (summation-order noise grows with accumulation length;
      R16 cross-run parity observed ≤ 1 ULP on money totals).  Applied only
      to accumulation totals, never to per-trade values.

    This object is the "approved tolerance policy" candidate: it is named
    (``name``) with explicit values, but it is flagged
    ``owner_approved=False`` / ``approval_status="AWAITING_OWNER_APPROVAL"``
    — parity acceptance must not treat it as ratified until the owner does.
    """

    name: str = "R16_R23_PARITY_TOLERANCE_V1"
    counts_absolute: float = 0.0
    money_relative_same_engine: float = 1e-9
    money_absolute_floor: float = 1e-9
    derived_relative: float = 1e-9
    derived_absolute_floor: float = 1e-9
    float_accumulation_relative: float = 1e-7
    float_accumulation_absolute: float = 1e-6
    exit_times_exact: bool = True
    owner_approved: bool = False
    approval_status: str = "AWAITING_OWNER_APPROVAL"
    rationale: str = (
        "counts exact (deterministic integer engine); money relative 1e-9 "
        "same-engine with absolute floor; float-accumulation totals get a "
        "documented wider band (1e-7 relative / 1e-6 absolute) because "
        "summation order over 65+ closed trades shifts low-order bits; "
        "exit times exact at serialized precision (22 §5)."
    )


DEFAULT_TOLERANCE_POLICY = TolerancePolicy()

# Field classification for the comparator (R16 row schema, 03 §8).
COUNT_FIELDS = frozenset({
    "signals", "entered", "closed", "open_positions", "expired",
    "pending_at_cutoff", "delayed_timeouts", "max_open", "funding_count",
})
MONEY_FIELDS = frozenset({
    "closed_net_pnl", "net_pnl", "gross_pnl", "balance", "equity",
    "funding_signed", "entry_fee", "exit_fee", "entry_price", "exit_price",
    "entry_notional", "risk_usdt", "quantity", "unrealized_pnl",
    "gross_exposure", "entry_reference", "exit_reference", "mark_price",
})
DERIVED_FIELDS = frozenset({
    "avg_r", "win_rate", "profit_factor", "max_equity_dd_pct",
    "max_balance_dd_pct", "max_gross_exposure_pct", "r_multiple",
    "drawdown_pct",
})
#: Money totals accumulated over many rows — wider float-accumulation band.
ACCUMULATION_FIELDS = frozenset({
    "closed_net_pnl", "funding_signed", "balance", "equity", "gross_exposure",
})
TIME_FIELDS = frozenset({
    "entered_ms", "close_ms", "decision_ms", "time_ms", "signal_us",
    "available_us", "deadline_ms", "funding_timestamp_ms",
})


@dataclass(frozen=True)
class FieldDifference:
    """One structured field-level diff of a compared row."""

    key: tuple[Any, ...]
    field: str
    reference_value: Any
    candidate_value: Any
    classification: str
    delta: float | None
    relative_delta: float | None
    tolerance: float | None
    within_tolerance: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": list(self.key),
            "field": self.field,
            "reference_value": self.reference_value,
            "candidate_value": self.candidate_value,
            "classification": self.classification,
            "delta": self.delta,
            "relative_delta": self.relative_delta,
            "tolerance": self.tolerance,
            "within_tolerance": self.within_tolerance,
        }


@dataclass(frozen=True)
class ComparisonResult:
    """Structured diff report of one comparison function."""

    kind: str
    policy_name: str
    reference_rows: int
    candidate_rows: int
    matched_keys: int
    missing_keys: tuple[tuple[Any, ...], ...]
    extra_keys: tuple[tuple[Any, ...], ...]
    differences: tuple[FieldDifference, ...]
    within_tolerance: bool

    @property
    def out_of_tolerance(self) -> tuple[FieldDifference, ...]:
        return tuple(d for d in self.differences if not d.within_tolerance)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "policy_name": self.policy_name,
            "reference_rows": self.reference_rows,
            "candidate_rows": self.candidate_rows,
            "matched_keys": self.matched_keys,
            "missing_keys": [list(k) for k in self.missing_keys],
            "extra_keys": [list(k) for k in self.extra_keys],
            "differences": [d.as_dict() for d in self.differences],
            "out_of_tolerance": [d.as_dict() for d in self.out_of_tolerance],
            "within_tolerance": self.within_tolerance,
        }


class MetricComparator:
    """Per-event / per-position / equity-curve parity comparator.

    Every comparison returns a structured diff (:class:`ComparisonResult`);
    discrepancies beyond the tolerance policy are reported, never "fixed"
    (03 §10.5: расхождения документируются, не устраняются подгонкой).
    """

    def __init__(self, policy: TolerancePolicy = DEFAULT_TOLERANCE_POLICY) -> None:
        self.policy = policy

    # -- tolerance resolution ---------------------------------------------

    def _tolerance(self, field: str, value: Any) -> tuple[str, float | None, float | None]:
        """Return (classification, abs_tol, rel_tol) for one field."""
        if field in TIME_FIELDS:
            return ("TIME_EXACT", 0.0, None)
        if field in COUNT_FIELDS or isinstance(value, bool):
            return ("COUNT_EXACT", self.policy.counts_absolute, None)
        if field in ACCUMULATION_FIELDS:
            return (
                "MONEY_ACCUMULATION",
                self.policy.float_accumulation_absolute,
                self.policy.float_accumulation_relative,
            )
        if field in MONEY_FIELDS:
            return (
                "MONEY_SAME_ENGINE",
                self.policy.money_absolute_floor,
                self.policy.money_relative_same_engine,
            )
        if field in DERIVED_FIELDS:
            return (
                "DERIVED",
                self.policy.derived_absolute_floor,
                self.policy.derived_relative,
            )
        return ("EXACT", 0.0, None)

    def _diff_field(
        self, key: tuple[Any, ...], field: str, ref: Any, cand: Any
    ) -> FieldDifference | None:
        if ref == cand:
            return None
        classification, abs_tol, rel_tol = self._tolerance(field, ref)
        delta: float | None = None
        rel_delta: float | None = None
        tolerance: float | None = abs_tol
        within = False
        if isinstance(ref, (int, float)) and isinstance(cand, (int, float)) and not isinstance(ref, bool):
            delta = float(cand) - float(ref)
            if ref:
                rel_delta = abs(delta) / abs(float(ref))
            allowed = abs_tol if abs_tol is not None else 0.0
            if rel_tol is not None and ref:
                allowed = max(allowed, rel_tol * abs(float(ref)))
            within = abs(delta) <= allowed
            tolerance = allowed
        return FieldDifference(
            key=key, field=field, reference_value=ref, candidate_value=cand,
            classification=classification, delta=delta, relative_delta=rel_delta,
            tolerance=tolerance, within_tolerance=within,
        )

    # -- generic row comparison -------------------------------------------

    def _compare_rows(
        self,
        kind: str,
        reference: Sequence[Mapping[str, Any]],
        candidate: Sequence[Mapping[str, Any]],
        key_fields: tuple[str, ...],
        compare_fields: Iterable[str],
    ) -> ComparisonResult:
        def index(rows: Sequence[Mapping[str, Any]]) -> dict[tuple[Any, ...], Mapping[str, Any]]:
            out: dict[tuple[Any, ...], Mapping[str, Any]] = {}
            for row in rows:
                out[tuple(row.get(f) for f in key_fields)] = row
            return out

        ref_idx = index(reference)
        cand_idx = index(candidate)
        missing = tuple(sorted(set(ref_idx) - set(cand_idx), key=repr))
        extra = tuple(sorted(set(cand_idx) - set(ref_idx), key=repr))
        differences: list[FieldDifference] = []
        matched = 0
        for key in sorted(set(ref_idx) & set(cand_idx), key=repr):
            matched += 1
            ref_row = ref_idx[key]
            cand_row = cand_idx[key]
            for fld in compare_fields:
                if fld in key_fields:
                    continue
                if fld not in ref_row and fld not in cand_row:
                    continue
                diff = self._diff_field(key, fld, ref_row.get(fld), cand_row.get(fld))
                if diff is not None:
                    differences.append(diff)
        within = not missing and not extra and all(d.within_tolerance for d in differences)
        return ComparisonResult(
            kind=kind,
            policy_name=self.policy.name,
            reference_rows=len(reference),
            candidate_rows=len(candidate),
            matched_keys=matched,
            missing_keys=missing,
            extra_keys=extra,
            differences=tuple(differences),
            within_tolerance=within,
        )

    # -- public comparison functions --------------------------------------

    def compare_events(
        self,
        reference_events: Sequence[Mapping[str, Any]],
        candidate_events: Sequence[Mapping[str, Any]],
    ) -> ComparisonResult:
        """Per-event comparison (admission outcomes, 03 §6)."""
        fields = ("symbol", "status", "reason", "decision_ms", "signal_us", "available_us")
        return self._compare_rows(
            "events", reference_events, candidate_events,
            ("variant", "event_key"), fields,
        )

    def compare_positions(
        self,
        reference_positions: Sequence[Mapping[str, Any]],
        candidate_positions: Sequence[Mapping[str, Any]],
    ) -> ComparisonResult:
        """Per-position comparison (parity obligation, 03 §9)."""
        fields = (
            "status", "exit_reason", "entered_ms", "close_ms",
            "entry_reference", "entry_price", "exit_reference", "exit_price",
            "quantity", "entry_notional", "entry_fee", "exit_fee",
            "funding_signed", "gross_pnl", "net_pnl", "r_multiple",
            "unrealized_pnl", "risk_usdt",
        )
        return self._compare_rows(
            "positions", reference_positions, candidate_positions,
            ("variant", "event_key"), fields,
        )

    def compare_equity_curves(
        self,
        reference_curve: Sequence[Mapping[str, Any]],
        candidate_curve: Sequence[Mapping[str, Any]],
    ) -> ComparisonResult:
        """Equity-curve comparison (balance/equity/drawdown series)."""
        fields = ("balance", "equity", "open_positions", "gross_exposure", "drawdown_pct")
        return self._compare_rows(
            "equity_curve", reference_curve, candidate_curve,
            ("variant", "time_ms"), fields,
        )

    def compare_summaries(
        self,
        reference_summaries: Mapping[str, Mapping[str, Any]],
        candidate_summaries: Mapping[str, Mapping[str, Any]],
    ) -> ComparisonResult:
        """Per-variant summary comparison (R16 summary dict, 03 §8)."""
        ref_rows = [dict(v, variant=k) for k, v in reference_summaries.items()]
        cand_rows = [dict(v, variant=k) for k, v in candidate_summaries.items()]
        fields = (
            "signals", "entered", "closed", "open_positions", "expired",
            "pending_at_cutoff", "delayed_timeouts", "closed_net_pnl",
            "avg_r", "win_rate", "profit_factor", "balance", "equity",
            "funding_signed", "max_equity_dd_pct", "max_balance_dd_pct",
            "max_open", "max_gross_exposure_pct",
        )
        return self._compare_rows("summaries", ref_rows, cand_rows, ("variant",), fields)
