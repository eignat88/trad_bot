"""Isolated SHORT paper engine for ME_LONG_V2_INVERSE_SHORT_OOS2_V2.

Design constraints (all enforced, all testable):

* **Isolation** — the contour keeps its own ``open_positions`` map keyed by
  the NAMESPACED ``position_key`` (``<strategy>:<event_key>``).  It never
  touches the production ``PaperTradingEngine.open_trades[symbol]`` map, the
  production balance, or any production risk gate.  Several contour positions
  on the SAME symbol are allowed (different source events); the production
  engine still allows only one trade per symbol — and vice versa.
* **Frozen OOS-2 LOCAL capacity** — at most ``MAX_OPEN_POSITIONS`` (12)
  concurrent OPEN positions, counted from THIS contour's own map; the global
  ``Settings.max_open_positions`` is never consulted (V1/V2/global capacity
  untouched, Issue #276).
* **Frozen geometry — three-stage PARTIAL TP ladder (Issue #276)** —
  ``stop = entry * 1.10`` (all remaining), ``tp1 = entry * 0.95`` (close 50%
  of the ORIGINAL quantity), ``tp2 = entry * 0.93`` (close 75% of the
  THEN-REMAINING quantity), ``tp3 = entry * 0.90`` (close ALL remaining);
  timeout is exactly ``entered_at + 7200 minutes`` computed ONCE at entry.
  Each stage fires at most ONCE (durable ``(position_key, leg_seq)`` leg
  identity), a partial leg NEVER flips the position CLOSED and NEVER frees
  its capacity slot, and ``STOP_FIRST`` wins an ambiguous bar.
* **Immutability** — ``entered_at``, ``deadline_at`` and the ORIGINAL
  ``position_size`` are written at entry and never recomputed: restart
  recovery restores them verbatim from the store (the store refuses to
  update them).  ``remaining_size`` is the only quantity that changes.
* **OOS2 signal-age TTL (frozen spec ``entry_max_age_minutes``)** — a source
  event may open a NEW position only while ``age < 120 minutes`` from
  ``signal_time``; at or past the TTL it is terminally disposed exactly once
  as ``EXPIRED`` (reason ``ENTRY_TTL``) or ``CAPACITY_REJECTED`` (reason
  ``ENTRY_CAP`` when the book was full), with reason + ``status_at``
  persisted.  The check runs as a sweep BEFORE the capacity early-return
  (backlogs age out even while the book is full) and again per event after
  the adoption branch (an already-committed row is ALWAYS adopted —
  protective exits attach regardless of age).
* **Realistic execution model** — taker fees on both sides, configured
  adverse slippage on both fills, funding settled per whole funding interval
  with the SHORT sign convention.
* **Fail-closed entries, fail-safe exits** — entries require a valid
  activation identity; exits (STOP / TP / TIMEOUT) always run so an open
  position can never be stranded.
* **Durability-first closes (P1)** — the exact terminal snapshot is staged
  into the durable outbox BEFORE the status flip; when staging fails it is
  retried BEFORE the terminal UPDATE on every later cycle, the unresolved
  risk is reported each cycle and new entries fail closed.  Recovery is
  only ever claimed for snapshots PostgreSQL actually accepted.
* **Deterministic accounting reconciliation (P2)** — the memory ledger is
  always ``confirmed store balance + Σ per-position uncommitted deltas``:
  a resync never overwrites realized PnL owned by other pending closes and
  never books funding, exit fees or realized PnL twice; entries are
  refused while the contour balance is not trustworthy.
"""
from __future__ import annotations

import dataclasses
import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from app.config import Settings

from .activation import (
    PERMISSION_NEW_ENTRIES,
    ActivationIdentity,
    is_post_freeze,
)
from .identity import position_key as build_position_key
from .journal import (
    JOURNAL_READ_FAILED,
    JOURNAL_SNAPSHOT_RESTORE_FAILED,
    PendingProtectiveClose,
    ProtectiveCloseJournal,
)
from .models import (
    EVENT_STATUS_CAPTURED,
    EVENT_STATUS_CAPACITY_REJECTED,
    EVENT_STATUS_EXPIRED,
    FUNDING_OBLIGATION_OPEN,
    InverseShortCloseLeg,
    InverseShortEvent,
    InverseShortFundingObligation,
    InverseShortPosition,
    LEG_SEQ_TAKE_PROFIT_1,
    LEG_SEQ_TAKE_PROFIT_2,
    LEG_SEQ_TERMINAL,
    POSITION_STATUS_CLOSED,
    POSITION_STATUS_OPEN,
    leg_seq_for,
)
from .protocol import (
    ENTRY_MAX_AGE_MINUTES,
    EXIT_REASONS,
    MAX_OPEN_POSITIONS,
    QTY_DECIMALS,
    REFUSAL_ENTRY_CAP,
    REFUSAL_SYMBOL_ALREADY_OPEN,
    REFUSAL_SYMBOL_COOLDOWN,
    SYMBOL_ENTRY_COOLDOWN_HOURS,
    TRADE_DIRECTION,
    close_quantity,
    deadline_for,
    short_geometry,
)
from .store import (
    ADMIT_ADOPT,
    ADMIT_DEFERRED,
    ADMIT_INSERTED,
    ADMIT_NOT_ADMISSIBLE,
    ADMIT_REFUSED_TERMINAL,
    AdmissionDecision,
    InverseShortStore,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Round 8 (P1, Codex r4587604965): three-state classification of the
# position read performed during local-journal replay.  "cannot read" and
# "does not exist" are DIFFERENT states and are never conflated.
# ---------------------------------------------------------------------------
#: The durable row exists and was read back — the record may be replayed.
JOURNAL_READ_FOUND = "FOUND"
#: A SUCCESSFUL read chain proved there is no position row AND no outbox
#: row, no close leg and no funding obligation for this key — the ONLY
#: state in which the journal record may be retired.
JOURNAL_READ_CONFIRMED_ABSENT = "CONFIRMED_ABSENT"
#: The outcome is unknown: the read raised, or it answered "absent" while
#: durable obligations for the key still exist.  Never treated as absence.
JOURNAL_READ_UNAVAILABLE = "READ_UNAVAILABLE"


class JournalRestoreError(RuntimeError):
    """Round 12 (P2, Codex r4598420146): a record could not be prepared.

    Raised by the PREPARE phase of a journal replay — before a single byte
    of engine state or PostgreSQL is touched — whenever the record's nested
    recovery facts (frozen snapshot, terminal leg, owed partial legs, the
    observed funding obligation) cannot be parsed or contradict the outer
    record.  The diagnostic names the record, the failing stage and the
    exception type, and never the journal content.
    """

    def __init__(
        self,
        key: str,
        stage: str,
        cause: BaseException,
        code: str | None = None,
    ) -> None:
        self.key = key
        self.stage = stage
        self.cause = cause
        # Round 13 (P2, Codex r4599970100): a REQUIRED-financial-field
        # failure carries its stable ``JOURNAL_FINANCIAL_FIELD_*`` code;
        # every other failure keeps the Round 12 contract (the exception
        # type name — never journal content).
        super().__init__(
            f"{key[:48]}: {JOURNAL_SNAPSHOT_RESTORE_FAILED} "
            f"(stage={stage}, error={code or type(cause).__name__})",
        )

    @property
    def diagnostic(self) -> str:
        """The fail-closed reason kept in ``journal_read_failure``."""
        return str(self)


class JournalRetirementUnconfirmed(RuntimeError):
    """Round 14 (P2, Codex r4601316564): Phase B refused a retirement.

    Raised by the CLOSED branch of ``_restore_protective_close`` when the
    durable retirement proof does NOT confirm this record's obligations.
    The rollback inside Phase B restores the pre-attempt in-memory state,
    ``_journal_restore_failed`` / ``_journal_unresolved`` stay set and the
    caller turns the failure into the explicit unresolved recovery
    obligation it is — the whole contour stays fail-closed
    (``journal_read_blocked``) and the record on disk is never deleted.
    Carries only its own constant message, never journal content.
    """


class SnapshotFinancialFieldError(ValueError):
    """Round 13 (P2, Codex r4599970100): a REQUIRED financial field of the
    frozen recovery snapshot (or of a frozen close leg) is missing or
    unusable.

    Carries only the stable, content-free diagnostic code required by the
    review — ``JOURNAL_FINANCIAL_FIELD_MISSING:<field>`` or
    ``JOURNAL_FINANCIAL_FIELD_INVALID:<field>`` — never the payload.
    """

    def __init__(self, field: str, kind: str) -> None:
        self.field = field
        self.kind = kind
        super().__init__(f"JOURNAL_FINANCIAL_FIELD_{kind}:{field}")


# ---------------------------------------------------------------------------
# Round 13: the FROZEN financial contract of a recovery record.
#
# ``InverseShortPosition.from_dict()`` and ``InverseShortCloseLeg.from_dict``
# PERMISSIVELY default every one of these fields (``row.get(...) or 0.0``).
# That is correct for the ordinary PostgreSQL read path, where the column
# always exists and a default never fires — and silent corruption for a
# damaged journal record, where a dropped ``net_pnl`` would recover the
# close as 0.0, retire the only durable copy of the real result and report
# ``accounting_consistent=True`` (Codex reproduced exactly that: recovered
# ``net_pnl=0.0`` vs terminal leg ≈ -50.85265, journal deleted).
#
# These fields are REQUIRED for recovery because they ARE the frozen
# financial outcome of the close (presence + type + non-null + finite, and
# for counts an integral non-negative integer):
_SNAPSHOT_FINANCIAL_FIELDS: tuple[tuple[str, str], ...] = (
    ("net_pnl", "FLOAT"),
    ("gross_pnl", "FLOAT"),
    ("exit_fee", "FLOAT"),
    ("slippage", "FLOAT"),                 # Σ exit slippage + entry slippage
    ("funding_paid", "FLOAT"),
    ("funding_periods", "INT"),
    ("realized_legs_net", "FLOAT"),
    ("entry_cost_allocated", "FLOAT"),
    ("entry_slippage", "FLOAT"),           # entry-cost half of the ledger
    ("entry_fee", "FLOAT"),
    ("balance_before", "FLOAT"),
    ("remaining_size", "FLOAT"),
    ("entry_price", "POSITIVE"),
    ("position_size", "POSITIVE"),
    ("exit_price", "POSITIVE"),            # a CLOSED snapshot always has one
)
# The frozen leg halves of the same contract (identity fields such as
# position_key/exit_reason are already mandatory in from_dict()).
_LEG_FINANCIAL_FIELDS: tuple[tuple[str, str], ...] = (
    ("quantity", "POSITIVE"),
    ("fill_price", "POSITIVE"),
    ("gross_pnl", "FLOAT"),
    ("exit_fee", "FLOAT"),
    ("exit_slippage", "FLOAT"),
    ("entry_cost_share", "FLOAT"),
    ("funding_paid_to_date", "FLOAT"),
    ("net_pnl", "FLOAT"),
    ("cumulative_realized_net", "FLOAT"),
)
# Deliberately NOT required (their documented defaults stay untouched):
# mfe/mae, highest/lowest_since_entry, last_mark_price, duration_sec,
# tp2/tp3_price, source/market metadata and the ladder flags — analytics
# and identity that recovery never books, and (for the ladder flags) state
# reconstructed from the durable leg rows, not from this snapshot.
#
# Numeric tolerance of every frozen-fact comparison: strict enough that a
# zeroed or shifted amount can never pass, loose enough for the engine's
# own float accumulation order.
_FROZEN_FINANCIAL_TOL = 1e-6


def _isclose(a: Any, b: Any) -> bool:
    """Tight agreement for frozen financial amounts (Round 13)."""
    try:
        return math.isclose(
            float(a), float(b), rel_tol=1e-9, abs_tol=_FROZEN_FINANCIAL_TOL,
        )
    except (TypeError, ValueError):
        return False


def require_frozen_financial_fields(
    payload: Any,
    fields: tuple[tuple[str, str], ...],
    prefix: str = "",
) -> dict[str, Any]:
    """Round 13 §3.1/§3.2 strict PRE-deserialization validation.

    Every required field must be PRESENT with an allowed type — never
    ``null``, never a bool where a number is meant, never NaN/±Infinity,
    never a non-integral count — and a ``POSITIVE`` field must be > 0.
    A defect raises :class:`SnapshotFinancialFieldError` carrying only the
    field code (``MISSING``/``INVALID``), never the payload.

    Returns the validated raw values, so no caller ever re-reads the
    payload through a permissive ``get(field, 0.0)`` substitution.
    """
    facts: dict[str, Any] = {}
    for field, kind in fields:
        name = f"{prefix}{field}"
        if not isinstance(payload, dict) or field not in payload:
            raise SnapshotFinancialFieldError(name, "MISSING")
        value = payload[field]
        if value is None or isinstance(value, bool):
            raise SnapshotFinancialFieldError(name, "INVALID")
        if kind == "INT":
            if not isinstance(value, int) or int(value) < 0:
                raise SnapshotFinancialFieldError(name, "INVALID")
            facts[name] = int(value)
            continue
        if not isinstance(value, (int, float)):
            raise SnapshotFinancialFieldError(name, "INVALID")
        number = float(value)
        if not math.isfinite(number):
            raise SnapshotFinancialFieldError(name, "INVALID")
        if kind == "POSITIVE" and number <= 0.0:
            raise SnapshotFinancialFieldError(name, "INVALID")
        facts[name] = number
    return facts


# Allowed exit reasons of this contour (CHECK constraint, migration 088).
CONTOUR_EXIT_REASONS = frozenset(EXIT_REASONS)

# ---------------------------------------------------------------------------
# Round 9 (P1, Codex r4590138816): PROTECTIVE exits.  Their trigger is a
# frozen market event that later market data can never reproduce — after a
# restart a price that no longer satisfies the STOP (or a clock that has
# moved past the deadline in a way the replay cannot re-derive) would leave
# the position OPEN and the protective exit LOST.  Every close with one of
# these reasons therefore gets a durable recovery record whenever PostgreSQL
# cannot confirm it — WITH or WITHOUT a pending funding obligation: the
# absence of an obligation only means there is nothing to recover
# financially, never that the protective exit itself may be dropped.
# ---------------------------------------------------------------------------
PROTECTIVE_CLOSE_REASONS = frozenset({"STOP_LOSS", "STOP_LOSS_GAP", "TIMEOUT"})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class InverseShortPaperEngine:
    """Independent prospective SHORT paper engine (paper-only)."""

    def __init__(
        self,
        settings: Settings,
        store: InverseShortStore,
        *,
        clock: Callable[[], datetime] | None = None,
        activation: ActivationIdentity | None = None,
        require_activation: bool = True,
        journal_dir: str | Path | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self._clock = clock or _utc_now
        self.activation = activation
        self.require_activation = require_activation

        # ISOLATION: never shared with PaperTradingEngine.
        self.open_positions: dict[str, InverseShortPosition] = {}
        # ME_RUNTIME_TELEMETRY_EXTENSION_V1: authoritative per-cycle exit
        # evaluation accounting (see check_exits / _publish_exit_evaluation).
        # Every expected key gets EXACTLY ONE category: evaluated, deferred,
        # failed or not reached — the four counts always close.
        self._last_exit_evaluation: dict[str, int] = {}
        self._exit_eval_expected: list[str] = []
        self._exit_eval_evaluated: set[str] = set()
        self._exit_eval_deferred: set[str] = set()
        self._exit_eval_failed: set[str] = set()
        self._exit_eval_failures = 0
        self._exit_eval_current: str | None = None
        # Durable close protocol (P1-3): terminal snapshots whose status flip
        # is not confirmed yet.  Retried with IDENTICAL facts, never
        # re-evaluated by STOP/TP/TIMEOUT; a symbol with an unfinished close
        # refuses new entries until the close is persisted.  MULTIPLE
        # simultaneous pending closes are fully supported (one exact
        # snapshot per position_key).
        self.pending_closes: dict[str, InverseShortPosition] = {}
        # Balance-recovery markers (P2): keys resumed from the durable outbox
        # whose realized PnL is not in the memory ledger yet.  A marker is
        # discarded ONLY after a balance reconciliation succeeds — a failed
        # ``balance_components()`` read keeps the marker and retries on the
        # next cycle, and new entries stay refused meanwhile.
        self._pending_from_store: set[str] = set()
        # Unresolved close durability risk (P1): terminal snapshots that are
        # NOT durable anywhere yet (outbox staging failed and the row is
        # still OPEN).  While non-empty the engine fails closed — no new
        # entries — and reports the risk every cycle; recovery is never
        # claimed for a snapshot PostgreSQL never accepted.
        self._unstaged_closes: set[str] = set()
        # Outbox table absent (migration 088 not applied): staging can never
        # succeed for these keys, so staging retries are skipped and the
        # terminal row UPDATE is the only remaining durability (documented
        # degraded rollout mode).  The risk stays reported until the row
        # flip commits.
        self._staging_unavailable: set[str] = set()
        # Round 14 (P2, Codex r4601316586): keys whose staging was proven
        # DEGRADED (``stage_close()`` answered False — migration 088
        # absent) at least once in THIS process.  Unlike
        # ``_staging_unavailable`` it is never discarded on commit: the leg
        # half of those closes can never exist, so the retirement proof
        # skips it for the whole process lifetime.  A fresh process proves
        # the mode through the store's ``to_regclass`` probe
        # (``close_leg_ledger_available()``) — an absent leg row with an
        # AVAILABLE ledger is data loss, never degraded mode.
        self._staging_degraded: set[str] = set()
        # Deterministic accounting reconciliation (P2): the CONFIRMED ledger
        # balance (last successful store read) is kept strictly separate
        # from the LOCAL UNCOMMITTED deltas — per-position accounting booked
        # in memory but not yet committed to the store ledger.
        #   balance == confirmed_balance + Σ uncommitted deltas
        # so a resync can never overwrite realized PnL that belongs to other
        # pending positions and never books any PnL twice.
        self._uncommitted_deltas: dict[str, float] = {}
        # Issue #287 admission telemetry (observability only — the admission
        # transaction is the only authority).
        self.admission_stats: dict[str, int] = {
            "admitted": 0,
            "adopted": 0,
            "refused_symbol_open": 0,
            "refused_cooldown": 0,
            "deferred_cap": 0,
            "deferred_legacy": 0,
            "not_admissible": 0,
        }
        self._balance_trusted: bool = True
        # AMBIGUOUS write outcomes (round 6, Codex P1): keys whose LAST
        # financial write (terminal close / funding accrual / partial leg)
        # raised while the durable read-back could NOT classify it —
        # PostgreSQL may have APPLIED it with a lost acknowledgement.
        # Three states are distinguished per rule:
        #   CONFIRMED    -> resolved by read-back, markers retired;
        #   PROVEN_ABSENT-> the delta in ``_uncommitted_deltas`` is SAFE to
        #                  add (durable provably lacks it) and the key stays
        #                  a recovery obligation;
        #   AMBIGUOUS    -> the whole key's delta is QUARANTINED: reconcile
        #                  NEVER adds it (a confirmed COMMIT must not be
        #                  counted twice), ``accounting_consistent`` stays
        #                  False and new entries are refused until a durable
        #                  read-back classifies the outcome.
        # An AMBIGUOUS key is NEVER treated as PROVEN_ABSENT.
        self._ambiguous_keys: set[str] = set()
        # Durable funding obligations tracked in-process for this cycle
        # (round 6, P2-funding): the durable copy lives in the obligation
        # table; this set only remembers DEGRADED keys (table absent) whose
        # observed rate exists nowhere else — reported loudly every cycle.
        self._funding_obligation_degraded: set[str] = set()
        # Funding rate UNKNOWN (review P2-1): keys with due-but-unsettled
        # intervals while no rate was observed.  Tracked only for honest
        # one-shot warning logs; the durable unsettled state itself lives on
        # the position row (funding_periods_charged behind due_periods).
        self._funding_unknown: set[str] = set()
        # DIRTY funding snapshots (review P2): an update_position() that
        # failed after a funding accrual leaves the EXACT snapshot (funding_paid
        # and funding_periods_charged frozen at failure time) in memory, keyed
        # by position.  Every subsequent cycle retries writing it — even before
        # another funding interval becomes due — and a retry NEVER re-accrues.
        # In-memory only: a restart restores strictly the confirmed store rows
        # and never claims durability for a write the database never accepted.
        self._dirty_funding: dict[str, InverseShortPosition] = {}
        # DIRTY partial-TP legs (Issue #276): a commit_partial_exit() that
        # failed after the leg was applied in memory.  The exact leg rows are
        # retained per position (TP1 then TP2) and replayed — identical facts,
        # same (position_key, leg_seq) identity — on every later cycle until
        # PostgreSQL accepts them; a retry NEVER books a leg twice.  While
        # non-empty the engine refuses new entries (fail closed) and reports
        # the risk; like dirty funding this state is in-memory only and is
        # NEVER claimed durable across a restart (the store rows — position
        # state AND legs — stay strictly the committed truth).
        self._dirty_legs: dict[str, list[InverseShortCloseLeg]] = {}
        # Per-key uncommitted accounting owed SPECIFICALLY by dirty legs
        # (the aggregate _uncommitted_deltas keeps the V2 contract
        # balance == confirmed + Σ deltas; this split lets a confirmed
        # funding write settle only the funding component while dirty legs
        # are still outstanding).
        self._leg_deltas: dict[str, float] = {}
        # Terminal leg rows staged together with their outbox snapshot —
        # retained until the terminal UPDATE is confirmed, so a flush retry
        # re-stages both halves as one idempotent unit.
        self._terminal_legs: dict[str, InverseShortCloseLeg] = {}
        # Open-position keys whose last_mark_price changed this cycle and
        # still need a durable UPDATE (dashboard unrealized PnL, #276).
        self._marks_dirty: set[str] = set()

        # -- Round 7 (P1, Codex r4584484945): retained protective closes ---
        # An OBSERVED funding rate whose obligation write failed.  The rate
        # is never dropped and never re-derived: it is retried against the
        # store every cycle from here, and it is mirrored into the local
        # durable journal so a crash before PostgreSQL accepts it still
        # recovers it (mandatory test D: "restart before PostgreSQL
        # recovery").  Entries stay refused while this set is non-empty.
        self._pending_obligations: dict[str, InverseShortFundingObligation] = {}
        #: Working copy of the durable journal records (disk wins at boot).
        self._journal_records: dict[str, PendingProtectiveClose] = {}
        #: Keys whose observed rate exists ONLY in process memory because
        #: the journal write itself failed — an honestly-reported impossible
        #: guarantee: ``durability_risk`` stays True and entries stay shut.
        self._journal_failed: set[str] = set()
        #: Round 8 (P1, Codex r4587604965): keys whose journal replay could
        #: NOT classify the durable row — the read raised, or it answered
        #: "absent" while durable obligations for the key still exist.  An
        #: unknown outcome is NEVER treated as proof of absence: the record
        #: is kept, the frozen close and the observed rate are restored
        #: conservatively, new entries stay refused and the read is retried
        #: every cycle until PostgreSQL answers.
        self._journal_unresolved: set[str] = set()
        #: Round 12 (P2, Codex r4598420146): ATOMIC REPLAY bookkeeping.
        #:
        #: ``_journal_restore_ok`` — keys whose record passed the FULL
        #: prepare phase and was applied to engine state (or were retained
        #: in-process with a fully parsed snapshot).  A record that is not
        #: in this set has never been shown to be restorable, so it may
        #: NEVER be retired from disk.
        self._journal_restore_ok: set[str] = set()
        #: Keys whose record FAILED prepare/apply in this process.  They are
        #: retried every cycle and are never retired while they fail: the
        #: only durable copy of the frozen STOP stays on disk.
        self._journal_restore_failed: set[str] = set()
        #: The parsed frozen snapshot of every restore-ok record — the
        #: positive durable read-back (``_confirmed_close``) a retirement
        #: has to pass runs against it.
        self._journal_snapshots: dict[str, InverseShortPosition] = {}
        #: Records whose retirement already carries its own durable proof
        #: (confirmed-absent read chain, or a proven supersession).
        self._journal_retirement_proven: set[str] = set()
        #: OOS-2-only local durable journal (atomic write / replay / dedup).
        self.journal = ProtectiveCloseJournal(journal_dir)
        #: Round 10 (P1, Codex r4597065733): the whole-contour RECOVERY
        #: GATE.  True while the local recovery journal could NOT be read
        #: (directory listing, file read, JSON, schema or integrity check
        #: failed) or while a record that DID load failed to replay.
        #:
        #: The journal holding a record and the journal being readable are
        #: different states: an unreadable journal is the ONLY durable copy
        #: of a protective STOP/TIMEOUT, so it is never assumed empty, the
        #: records on disk are never deleted, ``durability_risk`` reports
        #: True, ``accounting_consistent`` reports False, new entries are
        #: refused and exit evaluation is suspended (a frozen STOP must not
        #: be re-derived from fresh market data while its facts are
        #: unread).  The read is retried once per cycle from
        #: ``flush_pending_closes()``; the gate opens only after a CLEAN
        #: read and a complete replay.
        self._journal_read_blocked: bool = False
        #: Diagnostic reason kept for as long as the gate is shut.
        self._journal_read_failure: str | None = None

        components = store.balance_components()
        self.confirmed_balance = float(
            components.get("balance", settings.initial_balance)
        )
        self.balance = self.confirmed_balance
        self.initial_balance = float(
            components.get("initial_balance", settings.initial_balance)
        )
        self._load_open_positions()
        self._replay_journal()

    # ------------------------------------------------------------------
    # Restart recovery
    # ------------------------------------------------------------------
    def _load_open_positions(self) -> None:
        """Restore OPEN positions; ``entered_at``/``deadline_at`` verbatim.

        Durable unfinished closes are resumed FIRST: their terminal snapshot
        is exact, so those keys are excluded from the open-position algorithm
        below — a recovered close is replayed as-is, never recomputed by
        STOP/TP/TIMEOUT.
        """
        for snapshot in self.store.list_pending_closes():
            if (
                snapshot.direction != TRADE_DIRECTION
                or snapshot.status != POSITION_STATUS_CLOSED
                or snapshot.exit_reason not in CONTOUR_EXIT_REASONS
                or snapshot.closed_at is None
                or snapshot.deadline_at <= snapshot.entered_at
            ):
                logger.error(
                    "me inverse short oos2 v2 recovery refused invalid pending close: key=%s",
                    str(snapshot.position_key)[:48],
                )
                continue
            # Round 7 (P2, Codex r4584484952): an outbox snapshot staged
            # BEFORE a funding settlement is SUPERSEDED by the newer
            # confirmed CLOSED row.  Recognising it here (instead of
            # replaying it forever against the monotone migration 089
            # guard) is what makes a stale close outbox recoverable.
            if self._retire_superseded_close(snapshot, source="recovery"):
                continue
            self.pending_closes[snapshot.position_key] = snapshot
            self._pending_from_store.add(snapshot.position_key)
        if self.pending_closes:
            logger.warning(
                "me inverse short oos2 v2 recovery resumed %d unfinished close(s); "
                "terminal facts replayed byte-for-byte, never recomputed",
                len(self.pending_closes),
            )

        restored = self.store.load_open_positions()
        for position in restored:
            if position.position_key in self.pending_closes:
                logger.warning(
                    "me inverse short oos2 v2 recovery: key=%s kept out of the exit "
                    "algorithm (close persistence pending)",
                    position.position_key[:48],
                )
                continue
            if position.direction != TRADE_DIRECTION:
                logger.error(
                    "me inverse short oos2 v2 recovery refused non-SHORT position: key=%s direction=%s",
                    position.position_key, position.direction,
                )
                continue
            if position.position_key in self.open_positions:
                logger.error(
                    "me inverse short oos2 v2 recovery duplicate position_key=%s (first wins)",
                    position.position_key,
                )
                continue
            if position.deadline_at <= position.entered_at:
                logger.error(
                    "me inverse short oos2 v2 recovery refused invalid deadline: key=%s "
                    "entered_at=%s deadline_at=%s",
                    position.position_key,
                    position.entered_at.isoformat(),
                    position.deadline_at.isoformat(),
                )
                continue
            if not self._ladder_state_valid(position):
                logger.error(
                    "me inverse short oos2 v2 recovery refused invalid ladder state: "
                    "key=%s size=%.12g remaining=%.12g stages=%s "
                    "(protective management NOT attached — operator "
                    "intervention required)",
                    position.position_key, position.position_size,
                    position.remaining_size, position.executed_stages,
                )
                continue
            self.open_positions[position.position_key] = position
        if restored:
            logger.info(
                "me inverse short oos2 v2 engine recovered %d open position(s); balance=$%.2f",
                len(self.open_positions), self.balance,
            )

    # ------------------------------------------------------------------
    # Entries (prospective-only, activation-gated)
    # ------------------------------------------------------------------
    def _ladder_state_valid(self, position: InverseShortPosition) -> bool:
        """Structural invariants of the OOS-2 partial ladder (Issue #276).

        * ``0 < remaining_size <= position_size`` (never negative, never
          more than the immutable original — no overclose ever);
        * stage flags are monotone (TP2 without TP1 is impossible);
        * the remaining quantity equals the exact ladder multiple of the
          original: 100% pre-TP1, 50% after TP1, 12.5% after TP2;
        * an OPEN row can never carry an executed TP3 (TP3 is terminal).
        """
        if position.position_size <= 0 or position.remaining_size <= 0:
            return False
        if position.remaining_size > position.position_size:
            return False
        if position.tp2_executed and not position.tp1_executed:
            return False
        if position.tp3_executed:
            return False  # TP3 is terminal — an OPEN row can never carry it
        expected_fraction = (
            0.125 if position.tp2_executed
            else 0.5 if position.tp1_executed
            else 1.0
        )
        expected = position.position_size * expected_fraction
        scale = max(abs(expected), 1.0)
        if abs(position.remaining_size - expected) > scale * 1e-6:
            return False
        return True

    @property
    def activated(self) -> bool:
        return (self.activation is not None) or (not self.require_activation)

    # -- accounting / durability state (P1 + P2) -------------------------
    @property
    def unstaged_close_keys(self) -> tuple[str, ...]:
        """Terminal snapshots that are not durable anywhere yet."""
        return tuple(sorted(self._unstaged_closes))

    @property
    def durability_risk(self) -> bool:
        """Unresolved durability risk: a retained terminal snapshot exists
        only in process memory (staging never committed and the status
        UPDATE has not committed either), a partial-TP leg applied in
        memory is not yet in the durable leg ledger, OR an observed funding
        rate of a retained protective close could not be written to the
        local journal either (round 7 — an honestly-reported IMPOSSIBLE
        guarantee: PostgreSQL refused the obligation AND the journal write
        failed, so only process memory still holds the rate), OR a journal
        replay could not classify the durable row because the read was
        unavailable (round 8 — an unknown outcome is never treated as
        absence, so the recovery obligation is unresolved).  While True
        the engine fails closed and reports the risk — recovery is NOT
        guaranteed if the process terminates now."""
        return (
            bool(self._unstaged_closes)
            or bool(self._dirty_legs)
            or bool(self._journal_failed)
            or bool(self._journal_unresolved)
            # Round 10 (Codex r4597065733): a recovery journal that could
            # not be READ is an unresolved durability obligation in its own
            # right — the record on disk is unverified, so recovery is NOT
            # guaranteed if the process terminates right now.
            or self._journal_read_blocked
        )

    @property
    def journal_read_blocked(self) -> bool:
        """Round 10: True while the recovery journal could not be read.

        While True the contour fails closed: ``durability_risk`` True,
        ``accounting_consistent`` False, new entries refused and exit
        evaluation suspended.  Cleared only by a clean read (and a complete
        replay) — never by the passage of time and never by a file that
        merely failed to open.
        """
        return self._journal_read_blocked

    @property
    def journal_read_failure(self) -> str | None:
        """Diagnostic reason for the closed recovery gate (``None`` if open)."""
        return self._journal_read_failure

    @property
    def pending_protective_close_keys(self) -> tuple[str, ...]:
        """Keys of retained protective closes mirrored into the local journal."""
        return tuple(sorted(self._journal_records))

    @property
    def pending_obligation_keys(self) -> tuple[str, ...]:
        """Observed funding rates NOT yet durable in the store (round 7 P1)."""
        return tuple(sorted(self._pending_obligations))

    @property
    def dirty_leg_keys(self) -> tuple[str, ...]:
        """Positions whose partial-TP leg rows are not durable yet."""
        return tuple(sorted(self._dirty_legs))

    @property
    def uncommitted_deltas(self) -> dict[str, float]:
        """Local uncommitted accounting deltas, per position_key."""
        return dict(self._uncommitted_deltas)

    @property
    def ambiguous_write_keys(self) -> tuple[str, ...]:
        """Keys whose last financial write outcome is still UNKNOWN (P1).

        While non-empty the engine reconciles ONLY confirmed + proven-absent
        deltas, keeps ``accounting_consistent`` False and refuses new
        entries: an ambiguous COMMIT is never assumed failed, never assumed
        applied, and never double-counted.
        """
        return tuple(sorted(self._ambiguous_keys))

    @property
    def funding_obligation_keys(self) -> tuple[str, ...]:
        """Durable funding obligations awaiting recovery (round 6)."""
        try:
            return tuple(
                sorted(
                    row.position_key
                    for row in self.store.list_funding_obligations(
                        FUNDING_OBLIGATION_OPEN,
                    )
                )
            )
        except Exception:  # noqa: BLE001 - reporting only, never fatal
            return tuple(sorted(self._funding_obligation_degraded))

    @property
    def accounting_consistent(self) -> bool:
        """The contour balance is trustworthy (P2).

        False while a balance-recovery marker is owed (realized PnL of a
        recovered close not yet reconciled into the memory ledger), after a
        failed reconciliation, or while ANY write outcome is still AMBIGUOUS
        (round 6, P1 rule 2: an unreadable read-back never claims
        consistency) — new entries are refused meanwhile.  Round 10
        (Codex r4597065733): also False while the recovery journal could not
        be read — an unknown journal state is never reported as a consistent
        book, whatever the balance numbers say.
        """
        return (
            self._balance_trusted
            and not self._pending_from_store
            and not self._ambiguous_keys
            and not self._journal_read_blocked
        )

    @property
    def balance_recovery_pending(self) -> tuple[str, ...]:
        """Balance-recovery markers still owed (never dropped on a failed read)."""
        return tuple(sorted(self._pending_from_store))

    @property
    def exit_only(self) -> bool:
        """True while the activation identity is EXIT_ONLY (DRAINING).

        MANAGE_EXISTING only: exits, funding reconciliation, outbox replay
        and pending-close recovery continue; NEW_ENTRIES (new capture, new
        entries, reuse of CAPTURED events) is refused.
        """
        return self.activation is not None and self.activation.exit_only

    # ------------------------------------------------------------------
    # OOS2 entry admission: the frozen signal-age TTL (entry_max_age_minutes)
    # ------------------------------------------------------------------
    def _sweep_stale_events(self, max_positions: int) -> int:
        """Dispose of CAPTURED events that reached the frozen entry TTL.

        Rule (frozen spec ``entry_max_age_minutes``): ``age >= TTL`` can
        never open a NEW position, so the event is terminally transitioned
        exactly once — ``CAPACITY_REJECTED`` (reason ``ENTRY_CAP``) when the
        book was full at decision time, otherwise ``EXPIRED`` (reason
        ``ENTRY_TTL``) — with the refusal reason and ``status_at`` persisted
        on the row.  Rows are never deleted: the full source-capture history
        and lineage survive.

        Events whose position row already exists (ambiguous COMMIT still
        pending adoption) are deliberately SKIPPED: the entry loop must
        ADOPT that committed position, never dispose of its event.

        Fail-soft by design: a store failure is logged and retried next
        cycle; protective exits are never affected, and the per-event age
        re-check inside ``_open_event()`` still refuses stale entries in
        the meantime.  Not called in EXIT_ONLY (DRAINING keeps its "no
        entry-event query at all" contract).
        """
        try:
            events = self.store.list_events(status=EVENT_STATUS_CAPTURED)
        except Exception:
            logger.warning(
                "me inverse short oos2 v2 stale sweep unavailable (store read "
                "failed; the per-event age check still refuses stale entries)",
                exc_info=True,
            )
            return 0
        if not events:
            return 0
        now = self._clock()
        ttl = timedelta(minutes=ENTRY_MAX_AGE_MINUTES)
        # Issue #287: the binding refusal is the OOS-2-FAMILY capacity (legacy
        # v1 + this contour), not this contour's local book (fail-soft: an
        # unreadable legacy view falls back to the local count — this only
        # classifies the terminal cause; admission itself is always re-checked
        # in the store transaction).
        try:
            total_open = self.store.cross_contour_state().open_total
        except Exception:
            total_open = len(self.open_positions)
        capacity_binding = total_open >= max_positions
        disposed = 0
        for event in events:
            age = now - event.signal_time
            if age < ttl:
                continue  # still admissible (fresh) — leave it CAPTURED
            position_key = build_position_key(event.event_key)
            if position_key in self.open_positions:
                # Entry committed, event mark pending: the adoption path in
                # _open_event() owns this row — never dispose of it.
                continue
            try:
                if self.store.has_position(position_key):
                    # Ambiguous COMMIT pending adoption — never dispose.
                    continue
            except Exception:
                logger.warning(
                    "me inverse short oos2 v2 stale sweep skipped an event "
                    "(position existence unknown): key=%s",
                    event.event_key[:16], exc_info=True,
                )
                continue
            status = (
                EVENT_STATUS_CAPACITY_REJECTED
                if capacity_binding else EVENT_STATUS_EXPIRED
            )
            reason = "ENTRY_CAP" if capacity_binding else "ENTRY_TTL"
            try:
                self.store.mark_event_expired(
                    event.event_key, status, reason=reason, decided_at=now,
                )
            except Exception:
                logger.warning(
                    "me inverse short oos2 v2 stale sweep write failed (event "
                    "stays CAPTURED; the per-event age check still refuses "
                    "it): key=%s age=%s",
                    event.event_key[:16], age, exc_info=True,
                )
                continue
            disposed += 1
            logger.info(
                "me inverse short oos2 v2 event %s: key=%s symbol=%s signal_time=%s "
                "age=%s reason=%s (frozen entry TTL %d min)",
                status, event.event_key[:16], event.symbol,
                event.signal_time.isoformat(), age, reason,
                int(ENTRY_MAX_AGE_MINUTES),
            )
        return disposed

    def open_entries(self, prices: dict[str, float]) -> list[InverseShortPosition]:
        """Open SHORT positions for eligible CAPTURED events (age < TTL)."""
        opened: list[InverseShortPosition] = []
        if self.require_activation and self.activation is None:
            logger.warning(
                "me inverse short oos2 v2 entries refused: contour is not activated "
                "(protocol fingerprint / freeze_ts missing)"
            )
            return opened
        if self.activation is not None and not self.activation.allows(
            PERMISSION_NEW_ENTRIES,
        ):
            # EXIT_ONLY (DRAINING): CAPTURED events are never reused to open
            # new trades — MANAGE_EXISTING only (review P2-2).  NOTE: no
            # pending-entry event query happens in this mode at all (P1).
            logger.info(
                "me inverse short oos2 v2 entries refused (EXIT_ONLY): activation is "
                "DRAINING — managing existing positions only, no new entries",
            )
            return opened

        # ---- OOS2 entry admission (frozen spec: entry_max_age_minutes) ----
        # Dispose of CAPTURED events that reached the entry TTL BEFORE any
        # other gate and BEFORE the capacity early-return below: a backlog
        # must age out even while the book is full or an accounting gate is
        # down — otherwise stale events would silently accumulate.  Fail-soft
        # bookkeeping (never blocks exits, never raises); the per-event age
        # re-check inside _open_event() keeps refusing stale entries even if
        # this sweep write failed.
        # CAPACITY: the OOS-2 LOCAL limit (protocol constant), never the
        # global Settings.max_open_positions (Issue #276).
        max_positions = MAX_OPEN_POSITIONS
        self._sweep_stale_events(max_positions)

        # Fail-closed gates (P1 + P2): never trade on an unresolved close
        # durability risk or on a balance that is not yet trustworthy.
        # An owed balance recovery is retried here first (a successful
        # resync unblocks entries within the same cycle).
        self._retry_balance_recovery()
        if self._journal_read_blocked:
            # Round 10 (P1, Codex r4597065733): the recovery journal could
            # not be read, so no one can know which protective closes are
            # still owed.  No specific position_key can be named — the whole
            # OOS-2 contour stays shut until the journal is readable again.
            # Financial state outranks PAPER_ONLY availability.
            logger.critical(
                "me inverse short oos2 v2 entries refused (fail closed): the "
                "recovery journal is UNREADABLE — durability risk unresolved, "
                "accounting NOT confirmed and exit evaluation suspended: %s",
                self._journal_read_failure,
            )
            return opened
        if self._journal_unresolved:
            # Round 8 (P1, Codex r4587604965): the durable row could not be
            # classified (read unavailable / not proof of absence) — entries
            # stay refused until a read-back resolves the recovery state.
            logger.error(
                "me inverse short oos2 v2 entries refused (fail closed): %d "
                "journal replay read(s) still unresolved — the frozen close "
                "and the observed funding obligation are retained, never "
                "reclassified as absent: keys=%s",
                len(self._journal_unresolved),
                ", ".join(sorted(self._journal_unresolved))[:200],
            )
            return opened
        if self._unstaged_closes:
            logger.error(
                "me inverse short oos2 v2 entries refused (fail closed): unresolved "
                "close durability risk — %d terminal snapshot(s) not durably "
                "staged; recovery is NOT guaranteed if the process terminates "
                "before a durable write succeeds: keys=%s",
                len(self._unstaged_closes), self.unstaged_close_keys,
            )
            return opened
        if self.pending_closes:
            # Round 6 (Codex P1 rule 3): an unresolved FINANCIAL write — a
            # terminal snapshot whose status flip PostgreSQL has not
            # confirmed — blocks new entries even when a reconciliation
            # proves the numeric balance consistent: a correct balance does
            # not make the write resolved.  The flush retry runs before this
            # gate every cycle, so a healthy store clears this within one
            # cycle; a failing store keeps entries refused (fail closed).
            logger.warning(
                "me inverse short oos2 v2 entries refused (fail closed): %d "
                "unresolved terminal close write(s) still owed to PostgreSQL: "
                "keys=%s",
                len(self.pending_closes),
                ", ".join(sorted(self.pending_closes))[:200],
            )
            return opened
        if self._pending_obligations:
            # Round 7 (P1, Codex r4584484945): an OBSERVED funding rate that
            # PostgreSQL has not accepted yet — whether its protective close
            # is still pending or already committed — blocks new entries.
            # A known rate may never live only in process memory/the local
            # journal while the book keeps trading (the retry runs before
            # this gate every cycle, so a healthy store clears it within one
            # cycle).
            logger.error(
                "me inverse short oos2 v2 entries refused (fail closed): %d "
                "OBSERVED funding obligation(s) not yet durable in "
                "PostgreSQL: keys=%s",
                len(self._pending_obligations),
                ", ".join(sorted(self._pending_obligations))[:200],
            )
            return opened
        if self._ambiguous_keys:
            # Round 6 (Codex P1 rule 1/2): a lost acknowledgement whose
            # durable read-back could not classify the outcome — entries
            # stay refused until CONFIRMED or PROVEN_ABSENT (defence in
            # depth: accounting_consistent already reflects this set).
            logger.error(
                "me inverse short oos2 v2 entries refused (fail closed): %d "
                "write(s) with an AMBIGUOUS durable outcome awaiting read-back "
                "classification: keys=%s",
                len(self._ambiguous_keys),
                ", ".join(sorted(self._ambiguous_keys))[:200],
            )
            return opened
        if not self.accounting_consistent:
            logger.warning(
                "me inverse short oos2 v2 entries refused (fail closed): contour "
                "balance is not trustworthy (balance recovery pending or last "
                "reconciliation failed)"
            )
            return opened
        if self._dirty_funding:
            # Fail-closed (review P2): until every retained funding write is
            # actually confirmed by PostgreSQL, memory and the persisted
            # ledger may still differ — no new entries until consistency is
            # restored (the dirty retry runs before this gate each cycle).
            logger.warning(
                "me inverse short oos2 v2 entries refused (fail closed): %d funding "
                "write(s) not yet confirmed by PostgreSQL — waiting for "
                "accounting consistency to be restored: keys=%s",
                len(self._dirty_funding),
                ", ".join(sorted(self._dirty_funding))[:200],
            )
            return opened
        if self._dirty_legs:
            # Fail-closed (Issue #276): a partial-TP leg applied in memory
            # but not yet accepted by PostgreSQL — no new entries until the
            # leg commit confirms (protective exits keep running; the retry
            # runs before exit evaluation each cycle).
            logger.error(
                "me inverse short oos2 v2 entries refused (fail closed): %d partial "
                "TP leg(s) not yet confirmed by PostgreSQL — durability risk "
                "reported every cycle, entries resume after the leg commit: "
                "keys=%s",
                len(self._dirty_legs),
                ", ".join(sorted(self._dirty_legs))[:200],
            )
            return opened

        # Issue #287 OOS-2-family entry guards (fast-path gates only — the
        # admission transaction re-checks EVERYTHING and is the only
        # authority): the legacy OOS-2 v1 ledger must be readable and the
        # legacy contour must admit nothing (DRAINING / CANCELLED) — FAIL
        # CLOSED for new entries otherwise; exits are never affected.
        # NOTE: deliberately NO capacity early-return/break below —
        # symbol/cooldown refusals must still dispose their events TERMINALLY
        # even while the book is full, and a cap-bound event keeps the frozen
        # pending -> TTL contract (DEFERRED, never prematurely disposed).
        try:
            guard_state = self.store.cross_contour_state()
        except Exception:
            guard_state = None
        if guard_state is None or not guard_state.available:
            logger.warning(
                "me inverse short oos2 v2 entries refused (fail closed): the "
                "legacy OOS-2 v1 peer ledger is unreadable — the OOS-2-family "
                "capacity/symbol/cooldown guards cannot be judged; exits are "
                "unaffected",
            )
            return opened
        if not guard_state.legacy_no_new_admissions:
            logger.warning(
                "me inverse short oos2 v2 entries refused (fail closed): the "
                "legacy OOS-2 v1 contour is still admitting (status=%s) — "
                "cutover precondition not met; exits are unaffected",
                guard_state.legacy_status,
            )
            return opened

        # Review P1: a pending-events/store failure must NEVER propagate out
        # of open_entries — entries simply fail closed for this cycle while
        # the protective exits (already executed before this method in
        # run_cycle) stay fully functional.
        try:
            events = self.store.list_events(status=EVENT_STATUS_CAPTURED)
            for index, event in enumerate(events):
                # Review P2 (Codex): an earlier entry of THIS cycle may have
                # adopted a committed position whose fresh reconciliation
                # failed and cleared _balance_trusted — re-check accounting
                # consistency before the NEXT entry so an untrustworthy
                # balance never opens another position in the same cycle.
                # The already-restored position keeps its protective STOP/TP/
                # TIMEOUT management (exits ran before this method) and its
                # entry costs are still folded in exactly once later; the
                # deferred events stay CAPTURED for the next cycle.
                if not self.accounting_consistent:
                    logger.warning(
                        "me inverse short oos2 v2 entry processing halted (fail "
                        "closed): accounting consistency lost during this "
                        "cycle (balance reconciliation failed) — remaining "
                        "%d candidate(s) deferred until a reconciliation "
                        "succeeds",
                        len(events) - index,
                    )
                    break
                position = self._open_event(event, prices)
                if position is not None:
                    opened.append(position)
        except Exception:
            logger.error(
                "me inverse short oos2 v2 entries refused (fail closed): prospective "
                "entry events unavailable (store read/write failed) — no "
                "entry attempted this cycle; protective exits were evaluated "
                "before this point and are unaffected",
                exc_info=True,
            )
        return opened

    def _open_event(
        self,
        event: InverseShortEvent,
        prices: dict[str, float],
    ) -> InverseShortPosition | None:
        if event.direction != TRADE_DIRECTION:
            logger.error(
                "me inverse short oos2 v2 entry refused non-SHORT event: key=%s direction=%s",
                event.event_key[:16], event.direction,
            )
            return None

        position_key = build_position_key(event.event_key)
        if position_key in self.open_positions:
            return None  # duplicate delivery of the same source event
        for pending in self.pending_closes.values():
            if pending.symbol == event.symbol:
                # Close-persistence guard: while the previous position of this
                # symbol has an unfinished close, no new position may open.
                logger.warning(
                    "me inverse short oos2 v2 entry refused: unfinished close for "
                    "symbol=%s (event=%s)",
                    event.symbol, event.event_key[:16],
                )
                return None
        if self.store.has_position(position_key):
            # Ambiguous COMMIT (review P1): the row EXISTS but this process
            # never opened it in memory — an INSERT PostgreSQL COMMITTED
            # while the acknowledgement was lost, or a duplicate delivery of
            # an already-committed entry.  Never treat this as an automatic
            # duplicate: verify and ADOPT the stored row instead (original
            # entry facts verbatim, no second INSERT).
            return self._adopt_stored_position(event, position_key)

        if self.require_activation and self.activation is not None:
            if not is_post_freeze(event.signal_time, self.activation.freeze_ts):
                logger.warning(
                    "me inverse short oos2 v2 entry refused pre-freeze event: key=%s signal_time=%s",
                    event.event_key[:16], event.signal_time.isoformat(),
                )
                return None

        # OOS2 entry admission (frozen spec: entry_max_age_minutes): a signal
        # at or past its TTL can NEVER open a NEW position — even at the
        # instant a capacity slot frees.  Deliberately placed AFTER the
        # adoption branch above: an already-COMMITTED position row is always
        # adopted (its protective STOP/TP/TIMEOUT must attach) regardless of
        # how old the source event is; only a genuinely new entry is
        # age-gated.  Status transitions belong to the sweep in open_entries.
        entry_age = self._clock() - event.signal_time
        if entry_age >= timedelta(minutes=ENTRY_MAX_AGE_MINUTES):
            logger.warning(
                "me inverse short oos2 v2 entry refused stale event: key=%s "
                "signal_time=%s age=%s (frozen entry TTL %d min)",
                event.event_key[:16], event.signal_time.isoformat(), entry_age,
                int(ENTRY_MAX_AGE_MINUTES),
            )
            return None

        market_price = prices.get(event.symbol)
        if market_price is None or market_price <= 0:
            # Missing market data: skip entry, never guess a fill.
            return None

        position = self._build_position(event, position_key, float(market_price))
        if position is None:
            return None

        # Issue #287: the store's serialized admission transaction is the
        # ONLY authority (event/identity/freeze/TTL + OOS-2-family symbol /
        # cooldown / capacity guards, all re-checked at DB decision time).
        decision = self.store.admit_position(position)
        self._count_admission(decision)
        if decision.outcome == ADMIT_ADOPT or decision.adopt:
            # Ambiguous COMMIT (review P1): the row EXISTS but this process
            # never opened it in memory.  Never treat this as an automatic
            # duplicate: verify and ADOPT the stored row instead (original
            # entry facts verbatim, no second INSERT, no second fee).
            adopted = self._adopt_stored_position(event, position_key)
            if adopted is not None:
                return adopted
            logger.info(
                "me inverse short oos2 v2 duplicate position suppressed: key=%s symbol=%s",
                position_key[:48], position.symbol,
            )
            return None
        if decision.outcome == ADMIT_REFUSED_TERMINAL:
            # SYMBOL_ALREADY_OPEN / SYMBOL_COOLDOWN_12H: the event was
            # disposed TERMINALLY inside the admission transaction — it is
            # never left CAPTURED for a later replay (Issue #287).
            logger.info(
                "me inverse short oos2 v2 entry refused (%s): key=%s symbol=%s",
                decision.reason, event.event_key[:16], event.symbol,
            )
            return None
        if decision.outcome == ADMIT_DEFERRED:
            # ENTRY_CAP / legacy-guard state: the frozen pending -> TTL
            # contract (the event stays CAPTURED and ages out under the
            # sweep) — nothing opened, nothing disposed.
            logger.info(
                "me inverse short oos2 v2 entry deferred (%s): key=%s symbol=%s",
                decision.reason, event.event_key[:16], event.symbol,
            )
            return None
        if decision.outcome != ADMIT_INSERTED:
            # NOT_ADMISSIBLE: event state / identity / activation / freeze /
            # TTL — fail closed; the sweep owns the terminal disposition.
            logger.warning(
                "me inverse short oos2 v2 entry refused (%s): key=%s symbol=%s",
                decision.reason, event.event_key[:16], event.symbol,
            )
            return None

        try:
            self.store.mark_event_entered(event.event_key, position_key)
        except Exception:
            # Fail-open: has_position() keeps delivery idempotent next cycle.
            logger.warning(
                "me inverse short oos2 v2 event mark-entered failed (idempotent guard active)",
                exc_info=True,
            )

        self.balance -= position.entry_fee + position.entry_slippage_cost
        self.open_positions[position_key] = position
        logger.info(
            "me inverse short oos2 v2 entry: symbol=%s side=SHORT entry=%.6f stop=%.6f "
            "target=%.6f size=%.6f deadline=%s event_key=%s",
            position.symbol, position.entry_price, position.stop_price,
            position.target_price, position.position_size,
            position.deadline_at.isoformat(), event.event_key[:16],
        )
        return position

    def _count_admission(self, decision: AdmissionDecision) -> None:
        if decision.outcome == ADMIT_INSERTED:
            self.admission_stats["admitted"] += 1
        elif decision.outcome == ADMIT_ADOPT:
            self.admission_stats["adopted"] += 1
        elif decision.outcome == ADMIT_REFUSED_TERMINAL:
            if decision.reason == REFUSAL_SYMBOL_ALREADY_OPEN:
                self.admission_stats["refused_symbol_open"] += 1
            elif decision.reason == REFUSAL_SYMBOL_COOLDOWN:
                self.admission_stats["refused_cooldown"] += 1
        elif decision.outcome == ADMIT_DEFERRED:
            if decision.reason == REFUSAL_ENTRY_CAP:
                self.admission_stats["deferred_cap"] += 1
            else:
                self.admission_stats["deferred_legacy"] += 1
        elif decision.outcome == ADMIT_NOT_ADMISSIBLE:
            self.admission_stats["not_admissible"] += 1

    def _recover_committed_entries(
        self,
        prices: dict[str, float],
    ) -> list[InverseShortPosition]:
        """Codex P1 (Issue #286 review): adopt already-COMMITTED rows
        regardless of capacity.

        A lost COMMIT acknowledgement leaves a durable OPEN row that this
        process never added to ``open_positions``.  Every such row must be
        brought under STOP/TP/TP2/TP3/TIMEOUT management immediately —
        completely independent of the OOS-2-family capacity (the row already
        occupies its slot) and of every NEW-entry gate (legacy guard state,
        accounting trust, close-durability risk, EXIT_ONLY mode).  Called
        from the MANAGEMENT contour (``check_exits``) so recovery runs even
        while new entries are forbidden.  The adoption branch of
        ``_open_event`` keeps the original entry facts verbatim and books
        nothing by hand: entry costs land exactly once via the confirmed
        ledger, so no fee is ever charged twice and accounting reconciliation
        stays intact.  Fail-soft throughout — a failed probe is retried on
        the next cycle.
        """
        recovered: list[InverseShortPosition] = []
        seen: set[str] = set()
        try:
            events = self.store.list_events(status=EVENT_STATUS_CAPTURED)
        except Exception:
            logger.debug(
                "me inverse short oos2 v2 committed-position recovery scan "
                "failed (retried next cycle)",
                exc_info=True,
            )
            return recovered
        for event in events:
            position_key = build_position_key(event.event_key)
            if position_key in self.open_positions or position_key in seen:
                continue
            try:
                committed = self.store.has_position(position_key)
            except Exception:
                logger.debug(
                    "me inverse short oos2 v2 committed-position recovery probe "
                    "failed (retried next cycle)",
                    exc_info=True,
                )
                continue
            if not committed:
                continue
            # Per-event isolation (review P1): a PostgreSQL error while
            # re-probing / reading / verifying ONE row must never interrupt
            # the management of the remaining book.  The failed row is NOT
            # considered recovered and NOTHING is booked — entry costs only
            # ever land via the idempotent confirmed-ledger reconciliation of
            # a SUCCESSFUL adoption — so the recovery is retried on the next
            # cycle with exactly-once fee semantics.
            try:
                position = self._open_event(event, prices)
            except Exception:
                logger.error(
                    "me inverse short oos2 v2 committed-position recovery FAILED "
                    "for one row (isolated: the rest of the book stays under "
                    "STOP/TP/TIMEOUT management; the row is NOT considered "
                    "recovered and NO fee is booked — retried next cycle): "
                    "key=%s symbol=%s",
                    position_key[:48], event.symbol,
                    exc_info=True,
                )
                continue
            if position is not None:
                seen.add(position_key)
                recovered.append(position)
        return recovered

    def _entry_facts_match(
        self, event: InverseShortEvent, stored: InverseShortPosition,
    ) -> bool:
        """Verify a committed row corresponds to THIS source event (P1).

        The identity fields must match the source event exactly, and the
        stored entry facts must be structurally the contour's own ORIGINAL
        ones: valid SHORT geometry derived from the stored entry price and
        the immutable ``deadline = entered_at + MAX_HOLD``.  Time- and
        price-dependent fields are never re-derived here — the committed
        row is authoritative.
        """
        if stored.event_key != event.event_key:
            return False
        if stored.direction != event.direction:
            return False
        if stored.direction != TRADE_DIRECTION:
            return False
        if stored.symbol != event.symbol:
            return False
        if stored.source_scanner != event.source_scanner:
            return False
        if stored.source_setup_id != event.source_setup_id:
            return False
        if not (stored.entry_price and stored.entry_price > 0):
            return False
        if not (stored.position_size and stored.position_size > 0):
            return False
        if stored.entered_at is None or stored.deadline_at is None:
            return False
        if stored.deadline_at != deadline_for(stored.entered_at):
            return False
        stop, tp1, tp2, tp3 = short_geometry(stored.entry_price)
        if (
            stored.stop_price != stop
            or stored.target_price != tp1
            or stored.tp2_price != tp2
            or stored.tp3_price != tp3
        ):
            return False
        # Partial-ladder state must be structurally coherent (an already
        # partially-realized position is adopted WITH its leg history).
        if not self._ladder_state_valid(stored):
            return False
        return True

    def _adopt_stored_position(
        self, event: InverseShortEvent, position_key: str,
    ) -> InverseShortPosition | None:
        """Adopt an already-COMMITTED position row (review P1).

        Reached when the store reports the row but this process never
        opened it in memory — the signature of an ambiguous COMMIT: an
        INSERT PostgreSQL applied while the acknowledgement was lost, or a
        duplicate delivery of an already-committed entry.

        The STORED row is the committed truth and is adopted VERBATIM:
        original ``entered_at`` / ``deadline_at`` / entry price / STOP / TP
        are never recomputed, no second INSERT is issued, and the position
        enters ``open_positions`` immediately — so protective
        STOP/TP/TIMEOUT applies from the very next cycle EVEN when the
        accounting reconciliation read is unavailable (review P1).  Entry
        costs are never subtracted by hand (review P2-2): they are folded
        in exactly once by a successful ``reconcile_balance()`` — either
        here, or later, while the accounting-consistent gate keeps new
        entries blocked until that confirmation succeeds.  Every other
        failure path stays fail-closed: nothing is opened, booked or
        marked unless the committed row fully verifies.
        """
        if position_key in self.open_positions:
            # Already adopted in this process — never book the fees twice.
            return self.open_positions[position_key]
        try:
            stored = self.store.get_position(position_key)
        except Exception:
            logger.error(
                "me inverse short oos2 v2 adoption read failed (entry stays "
                "fail-closed: nothing opened, nothing re-booked)",
                exc_info=True,
            )
            return None
        if stored is None:
            return None  # row genuinely absent: nothing to adopt
        if stored.status != POSITION_STATUS_OPEN:
            logger.info(
                "me inverse short oos2 v2 duplicate position suppressed (already "
                "closed): key=%s symbol=%s status=%s",
                position_key[:48], stored.symbol, stored.status,
            )
            return None
        if not self._entry_facts_match(event, stored):
            logger.error(
                "me inverse short oos2 v2 adoption REFUSED: committed row does not "
                "correspond to the source event (fail closed, nothing "
                "opened): key=%s event_key=%s direction=%s symbol=%s",
                position_key[:48], stored.event_key[:16], stored.direction,
                stored.symbol,
            )
            return None
        # Review P2-2 + Review P1: the committed row is ALWAYS adopted
        # once it verifies — protective STOP/TP/TIMEOUT must never be
        # held hostage by an unavailable accounting read.  Entry costs
        # are NEVER subtracted by hand; a fresh balance_components()
        # read already carries them (OPEN rows contribute entry_fee +
        # entry_slippage), so reconcile_balance() folds them into the
        # memory ledger exactly once and re-establishes
        #     memory_balance == confirmed_balance + Σ uncommitted_deltas.
        # If that read FAILS, the position is still opened for protective
        # management — but nothing is booked: _balance_trusted stays
        # False, the accounting-consistent gate keeps NEW entries blocked,
        # and the entry costs land exactly once at the next successful
        # reconciliation (which reads them from the confirmed ledger).
        accounting_confirmed = self.reconcile_balance()
        if not accounting_confirmed:
            logger.warning(
                "me inverse short oos2 v2 adoption accounting UNCONFIRMED: "
                "confirmed balance unreadable — position opened for "
                "protective STOP/TP/TIMEOUT management only, entry costs "
                "NOT booked (they land exactly once at the next successful "
                "reconciliation), new entries blocked until then: "
                "key=%s symbol=%s",
                position_key[:48], stored.symbol,
            )
        try:
            self.store.mark_event_entered(event.event_key, position_key)
        except Exception:
            # Fail-open: has_position() keeps delivery idempotent next cycle.
            logger.warning(
                "me inverse short oos2 v2 event mark-entered failed after adoption "
                "(idempotent guard active)",
                exc_info=True,
            )
        # NO manual fee subtraction (review P2-2): the confirmed ledger
        # carries the entry costs — either folded in just now (confirmed)
        # or folded in by the next successful reconciliation (unconfirmed,
        # review P1).  Booked never twice, protective exits always active.
        self.open_positions[position_key] = stored
        if accounting_confirmed:
            logger.warning(
                "me inverse short oos2 v2 ADOPTED committed position after an "
                "ambiguous INSERT (no re-open, original entry facts kept, "
                "entry costs taken from the confirmed ledger exactly once): "
                "key=%s symbol=%s entered_at=%s stop=%.6f target=%.6f",
                position_key[:48], stored.symbol,
                stored.entered_at.isoformat() if stored.entered_at else "?",
                stored.stop_price, stored.target_price,
            )
        else:
            logger.warning(
                "me inverse short oos2 v2 ADOPTED committed position after an "
                "ambiguous INSERT (accounting UNCONFIRMED — protective "
                "exits active, booking deferred to the next successful "
                "reconciliation, original entry facts kept): "
                "key=%s symbol=%s entered_at=%s stop=%.6f target=%.6f",
                position_key[:48], stored.symbol,
                stored.entered_at.isoformat() if stored.entered_at else "?",
                stored.stop_price, stored.target_price,
            )
        return stored

    def _build_position(
        self,
        event: InverseShortEvent,
        position_key: str,
        market_price: float,
    ) -> InverseShortPosition | None:
        slip = float(self.settings.slippage_percent)
        entry_market = market_price
        entry_price = entry_market * (1.0 - slip)  # SHORT sell: adverse = lower
        stop_price, tp1_price, tp2_price, tp3_price = short_geometry(entry_price)
        distance = stop_price - entry_price  # = STOP_LOSS_PCT * entry_price

        balance = self.balance
        risk_budget = balance * float(self.settings.risk_per_trade)
        qty = risk_budget / distance
        max_qty_by_exposure = (
            balance * float(self.settings.max_symbol_exposure) / entry_price
        )
        qty = min(qty, max_qty_by_exposure)
        if qty <= 0 or distance <= 0:
            logger.warning(
                "me inverse short oos2 v2 entry sizing failed: symbol=%s balance=%.2f",
                event.symbol, balance,
            )
            return None

        entry_fee = entry_price * qty * float(self.settings.taker_fee)
        entry_slippage_cost = (entry_market - entry_price) * qty
        if balance - entry_fee - entry_slippage_cost <= 0:
            logger.warning(
                "me inverse short oos2 v2 entry rejected: costs exceed balance: symbol=%s",
                event.symbol,
            )
            return None

        entered_at = self._clock()
        deadline_at = deadline_for(entered_at)  # immutable, computed ONCE

        return InverseShortPosition(
            position_key=position_key,
            event_key=event.event_key,
            symbol=event.symbol,
            direction=TRADE_DIRECTION,
            entered_at=entered_at,
            deadline_at=deadline_at,
            entry_market_price=entry_market,
            entry_price=entry_price,
            entry_fee=entry_fee,
            entry_slippage_cost=entry_slippage_cost,
            stop_price=stop_price,
            target_price=tp1_price,
            tp2_price=tp2_price,
            tp3_price=tp3_price,
            position_size=qty,
            remaining_size=qty,
            risk_usdt=distance * qty,
            balance_before=balance,
            source_scanner=event.source_scanner,
            source_setup_id=event.source_setup_id,
            market_regime=event.market_regime,
            source_score=event.source_score,
        )

    # ------------------------------------------------------------------
    # Exits: STOP → (TP1 → TP2 → TP3 ladder) → TIMEOUT (STOP_FIRST)
    # ------------------------------------------------------------------
    def check_exits(
        self,
        prices: dict[str, float],
        funding_rates_percent: dict[str, float | None] | None = None,
        bars: dict[str, dict[str, float]] | None = None,
    ) -> list[InverseShortPosition]:
        """Evaluate every open position; return positions TERMINALLY closed.

        Funding (review P2-1): a MISSING rate is UNKNOWN, not a confirmed
        zero — the per-symbol mapping simply has no entry (or an explicit
        ``None``) for it and ``_apply_funding`` leaves those intervals
        unsettled.  An UNKNOWN rate never blocks STOP/TP/TIMEOUT.

        OOS-2 partial ladder (Issue #276):
          * STOP is evaluated FIRST for the WHOLE bar — ``STOP_FIRST`` means
            a stop touch closes the entire REMAINING quantity at the stop
            and no TP stage of that bar fires;
          * otherwise TP1 then TP2 fire as PARTIAL legs (each at most once,
            each at its own level price, in falling-price order — a single
            bar may fire several stages when it skips levels);
          * TP3 closes the remaining quantity (terminal, position CLOSED);
          * TIMEOUT closes the remaining quantity at the observed price and
            PRESERVES every realized TP leg;
          * a position only leaves ``open_positions`` on a TERMINAL close —
            a partial leg keeps the row OPEN and keeps its capacity slot.
        """
        # ME_RUNTIME_TELEMETRY_EXTENSION_V1: provisional accounting from
        # the CURRENT open set — if any of the recovery/retry calls below
        # aborts, the record still reflects the positions that were about
        # to be checked (0 evaluated) and can never replay a stale cycle.
        self._begin_exit_evaluation(list(self.open_positions.keys()))
        # Codex P1 (Issue #286 review): FIRST bring any already-COMMITTED row
        # under protective management — completely independent of the entry
        # guards/capacity (the row already occupies its slot) and of EXIT_ONLY
        # mode, so a lost COMMIT acknowledgement can never leave an OPEN row
        # unmanaged.  Fail-soft; isolated per row.
        self._recover_committed_entries(prices)
        # First finish any unfinished close (P1-3): its terminal snapshot is
        # replayed byte-for-byte and never re-evaluated below.
        self.flush_pending_closes()
        # Then retry any DIRTY funding snapshot (P2): persisted even when no
        # new funding interval has become due; a retry never re-accrues and
        # is skipped while this key still owes leg rows (never writes the
        # position row ahead of its leg ledger).  Funding goes BEFORE the
        # leg retry and the exit ladder — the unified funding-before-exit
        # order shared by every other path (the in-loop evaluation below
        # settles funding first, then evaluates exits), so a settlement
        # can never observe a leg whose accrual it should have preceded.
        self._retry_dirty_funding()
        # Then retry DIRTY partial-TP legs (Issue #276 / P1-2): identical
        # facts, same (position_key, leg_seq) identity — a retry never books
        # a leg twice and never claims durability the database never
        # accepted.  A leg confirmed here carries the full current position
        # state (funding included) and settles every local delta for the
        # key at once, so the ladder below only ever advances over rows the
        # leg ledger already holds.
        self._retry_dirty_legs()
        # Then settle DURABLE funding obligations (round 6, P2): the
        # observed rate persisted at a close whose leg history was
        # unreadable is booked exactly once here, from the durable leg
        # ledger, guarded by the obligation status + funding_periods —
        # never re-accrued, never lost to a restart.  Runs AFTER the dirty
        # retries so a key whose own write is still owed keeps owning its
        # accounting until that write confirms.
        self._retry_funding_obligations()

        if self._journal_read_blocked:
            # Round 10 (P1, Codex r4597065733): the recovery journal could
            # not be read.  Every retry above already ran — and the journal
            # read itself is retried inside flush_pending_closes() at the
            # top of this method — so if the gate is still shut, the frozen
            # terminal facts are still unreadable and NO position may be
            # re-evaluated: the row restored from PostgreSQL is the untouched
            # pre-close OPEN state, and evaluating the STOP against today's
            # bars would either re-trigger it at a different price or leave a
            # protective exit that only ever existed on disk.  Exits resume
            # in the same cycle in which a clean read restores the records.
            logger.critical(
                "me inverse short oos2 v2 exit evaluation SUSPENDED (fail "
                "closed): recovery journal unreadable — %d position(s) left "
                "untouched rather than re-evaluated on fresh market data: %s",
                len(self.open_positions), self._journal_read_failure,
            )
            # ME_RUNTIME_TELEMETRY_EXTENSION_V1: exits were SUSPENDED this
            # cycle (fail-soft hold) — never counted as evaluated: every
            # open position is DEFERRED and coverage reflects it honestly.
            self._begin_exit_evaluation(list(self.open_positions.keys()))
            self._exit_eval_deferred = set(self.open_positions)
            self._publish_exit_evaluation()
            return []

        closed: list[InverseShortPosition] = []

        # ME_RUNTIME_TELEMETRY_EXTENSION_V1: the EXPECTED set is fixed
        # IMMEDIATELY before the evaluation loop — a close or open inside
        # this cycle can never distort the denominator; each unique
        # position_key counts at most once per cycle (EVALUATED = every
        # applicable condition tested, HOLD included; DEFERRED = an
        # applicable condition was not tested this cycle; FAILED = the
        # evaluation raised).  Observational only — every trading branch
        # below is untouched and exceptions still propagate.
        self._begin_exit_evaluation(list(self.open_positions.keys()))
        for position_key, position in list(self.open_positions.items()):
            # the IN-FLIGHT key: an exception escaping this loop is charged
            # to it (FAILED) and every later key stays NOT REACHED
            self._exit_eval_current = position_key
            price = prices.get(position.symbol)
            if price is None or price <= 0:
                # Missing market data: hold, never guess an exit fill.
                self._defer_exit_evaluation(position_key)
                continue

            funding_rate = (funding_rates_percent or {}).get(position.symbol)
            self._apply_funding(position, funding_rate)

            price = float(price)
            position.highest_since_entry = max(position.highest_since_entry, price)
            position.lowest_since_entry = min(position.lowest_since_entry, price)
            # MFE/MAE measured on the market mid (the gross-PnL reference).
            position.mfe = max(
                position.mfe, position.entry_market_price - position.lowest_since_entry,
            )
            position.mae = max(
                position.mae, position.highest_since_entry - position.entry_market_price,
            )

            bar = (bars or {}).get(position.symbol) or {}
            high = float(bar.get("high", price))
            low = float(bar.get("low", price))

            stop_touched = high >= position.stop_price
            terminal: InverseShortPosition | None = None

            if stop_touched:
                # STOP_FIRST: a protective stop wins over EVERY TP stage and
                # TIMEOUT on an ambiguous bar — the whole REMAINING quantity
                # closes at the stop (realized TP legs are preserved).
                gap = price > position.stop_price
                reason = "STOP_LOSS_GAP" if gap else "STOP_LOSS"
                terminal = self._close(
                    position, position.stop_price, reason,
                    funding_rate_percent=funding_rate,
                )
            else:
                # P1-2 (Codex): the ladder may NEVER advance over an
                # unconfirmed partial leg.  While this key still owns DIRTY
                # leg rows (a commit_partial_exit() that did not confirm),
                # TP1/TP2/TP3 evaluation is deferred until the dirty-leg
                # retry at the start of the next cycle confirms the owed
                # leg — so a later stage can never fire on top of a leg
                # whose expected remainder the durable row has not reached,
                # and its replay can never dead-end in
                # PARTIAL_EXIT_STATE_MISMATCH.  Protective exits (STOP
                # above, TIMEOUT below) are NEVER gated: an open position
                # keeps being protected while the ledger is unconfirmed.
                ladder_blocked = position.position_key in self._dirty_legs
                if ladder_blocked:
                    logger.warning(
                        "me inverse short oos2 v2 ladder HELD (P1-2): a partial "
                        "leg of this position is not yet durable, so no TP "
                        "stage may advance over it this cycle "
                        "(protective STOP/TIMEOUT still evaluated): key=%s "
                        "owed_legs=%s",
                        position.position_key[:48],
                        [l.exit_reason for l in
                         self._dirty_legs.get(position.position_key, ())],
                    )
                # Partial ladder: TP1 -> TP2 in falling-price order.  A bar
                # that skips several levels fires every skipped stage in
                # order, each exactly once at its own level price.  The
                # dirty set is re-read EVERY iteration: a TP1 whose commit
                # just failed inside this very bar must block TP2 of the
                # same bar immediately.
                for stage, level_attr, flag_attr in (
                    ("TAKE_PROFIT_1", "target_price", "tp1_executed"),
                    ("TAKE_PROFIT_2", "tp2_price", "tp2_executed"),
                ):
                    if position.position_key in self._dirty_legs:
                        break  # never advance the ladder over an unconfirmed leg
                    if getattr(position, flag_attr):
                        continue  # each stage fires at most ONCE
                    level = float(getattr(position, level_attr))
                    if low > level:
                        continue  # level not touched by this bar
                    if self._partial_close(position, stage, level) == "TERMINAL":
                        # Defensive (only reachable from a corrupted state):
                        # the leg would absorb the whole remainder — finish
                        # it as a TERMINAL close of that stage instead.
                        terminal = self._close(
                            position, level, stage,
                            funding_rate_percent=funding_rate,
                        )
                        break
                if terminal is None:
                    if (
                        position.position_key not in self._dirty_legs
                        and low <= position.tp3_price
                    ):
                        # TP3 closes ALL remaining -> terminal (held while
                        # an earlier partial leg is still unconfirmed).
                        terminal = self._close(
                            position, position.tp3_price, "TAKE_PROFIT_3",
                            funding_rate_percent=funding_rate,
                        )
                    elif self._clock() >= position.deadline_at:
                        # TIMEOUT closes the remaining quantity and keeps
                        # every realized TP leg's PnL — protective, never
                        # gated by an unconfirmed leg (the close flushes
                        # the owed leg rows first, staging them with its
                        # own snapshot when possible).
                        terminal = self._close(
                            position, price, "TIMEOUT",
                            funding_rate_percent=funding_rate,
                        )


            if terminal is not None:
                self.open_positions.pop(position_key, None)
                closed.append(terminal)

            if terminal is None and position.position_key in self._dirty_legs:
                # Ladder HELD over an unconfirmed partial leg: the applicable
                # TP conditions were NOT tested this cycle -> DEFERRED
                # (protective STOP/TIMEOUT ran and a terminal close would
                # have counted the position as evaluated).
                self._defer_exit_evaluation(position_key)
            else:
                self._evaluate_exit_position(position_key)

        self._publish_exit_evaluation()
        return closed

    # ------------------------------------------------------------------
    # ME_RUNTIME_TELEMETRY_EXTENSION_V1: exit evaluation accounting
    # ------------------------------------------------------------------
    def _begin_exit_evaluation(self, expected_keys: list[str]) -> None:
        self._exit_eval_expected = list(expected_keys)
        self._exit_eval_evaluated = set()
        self._exit_eval_deferred = set()
        self._exit_eval_failed = set()
        self._exit_eval_failures = 0
        self._exit_eval_current = None
        self._publish_exit_evaluation()

    def _evaluate_exit_position(self, position_key: str) -> None:
        """One UNIQUE position fully evaluated this cycle (HOLD included)."""
        self._exit_eval_evaluated.add(position_key)
        self._exit_eval_current = None

    def _defer_exit_evaluation(self, position_key: str) -> None:
        """An applicable condition was not tested this cycle for one position."""
        self._exit_eval_deferred.add(position_key)
        self._exit_eval_current = None

    def note_exit_evaluation_failure(self) -> None:
        """Record the IN-FLIGHT position as FAILED (called by the runner on
        an exception escaping check_exits, before re-raising)."""
        self._exit_eval_failures += 1
        if self._exit_eval_current is not None:
            self._exit_eval_failed.add(self._exit_eval_current)
            self._exit_eval_current = None
        self._publish_exit_evaluation()

    def _publish_exit_evaluation(self) -> None:
        """Publish the cycle's accounting — observational only (never raises).

        Every expected ``position_key`` has EXACTLY ONE category and the
        four counts always close: ``evaluated + deferred + failed + not
        reached == expected``.  ``exit_evaluation_failures`` counts failure
        EVENTS (an exception before/around the loop fails zero keys while
        still being an error).
        """
        expected = set(self._exit_eval_expected)
        not_reached = (
            expected - self._exit_eval_evaluated
            - self._exit_eval_deferred - self._exit_eval_failed)
        self._last_exit_evaluation = {
            "exit_expected_positions": len(expected),
            "exit_evaluated_positions": len(self._exit_eval_evaluated),
            "exit_evaluation_failures": self._exit_eval_failures,
            "exit_evaluation_failed_positions": len(self._exit_eval_failed),
            "exit_evaluation_deferred_positions": len(self._exit_eval_deferred),
            "exit_evaluation_not_reached_positions": len(not_reached),
        }

    @property
    def last_exit_evaluation(self) -> dict[str, int]:
        """Per-cycle exit-evaluation accounting of the last ``check_exits``."""
        return dict(self._last_exit_evaluation)

    def _apply_funding(
        self,
        position: InverseShortPosition,
        funding_rate_percent: float | None,
    ) -> None:
        """Settle whole elapsed funding intervals (SHORT sign convention).

        Funding rate is a strict TRI-STATE (review P2-1):

          * ``None`` == **UNKNOWN** — no rate was observed for this symbol.
            NO period is advanced, NO accrual happens and NO zero is
            fabricated: the ``due - charged`` gap stays recorded on the
            position row (``funding_periods_charged`` behind ``due``) and
            survives restart until an actual rate is observed.
          * ``0.0``   == a **confirmed zero** — the due periods settle as
            an explicit zero exactly once (counter advances, balance is
            unchanged).
          * a finite number == an **observed rate** — the whole unsettled
            backlog (``due - charged``) settles at that observed rate
            EXACTLY ONCE (the counter advances atomically with the
            accrual, so replay/restart can never double-book).

        Settlement policy (EXPLICITLY FIXED — review P2-1 #4):
          * a rate is only ever used for settlement when the feed actually
            delivered it for the symbol; while the feed is down nothing is
            booked and the obligation stays open (never a confirmed zero);
          * a missing HISTORICAL rate is never silently invented or
            fabricated: settlement happens only on the first rate actually
            observed after recovery, for the entire backlog, once, and the
            settlement log records rate + backlog;
          * non-finite feed values (NaN/inf) are treated as UNKNOWN;
          * a position that CLOSES during an outage keeps its exit facts
            frozen: the unsettled gap (``due(closed_at) - charged``) stays
            recorded on the closed row and is reported as an outstanding
            obligation — it is NEVER retroactively booked (that would
            rewrite realized PnL, review P2-1 #7).

        Historical quantities (P2, Codex): each backlog period settles on
        the quantity actually OUTSTANDING at that period's funding
        instant — reconstructed from the DURABLE close-leg history
        (``executed_at <= period boundary``), NOT from the live
        ``remaining_size``.  A backlog spanning a partial exit therefore
        charges the pre-exit periods on the pre-exit quantity and only the
        post-exit periods on the reduced quantity.  When the history
        cannot be read or does not prove the executed stages, the
        calculation is NOT finalized (obligation stays open, counter does
        not advance) — an unprovable quantity is never booked as valid.
        """
        interval_seconds = float(self.settings.paper_funding_interval_hours) * 3600
        if interval_seconds <= 0:
            return
        elapsed = (self._clock() - position.entered_at).total_seconds()
        if elapsed <= 0:
            return
        due_periods = max(0, int(elapsed // interval_seconds))
        new_periods = due_periods - position.funding_periods_charged
        if new_periods <= 0:
            self._funding_unknown.discard(position.position_key)
            return

        # --- P1-2: never settle (and therefore never PERSIST) funding for a
        # key whose partial-leg rows are still owed.  The settlement write
        # is a FULL-object position update: while a leg is unconfirmed it
        # would durably advance the row past its ledger (the same defect
        # class as P1-1 through another door).  The obligation simply stays
        # open and settles with the confirmed leg commit or on a later
        # cycle — never lost, never double-booked.
        if position.position_key in self._dirty_legs:
            logger.debug(
                "me inverse short oos2 v2 funding settlement deferred (partial "
                "leg rows still owed; obligation stays open): symbol=%s "
                "due=%d charged=%d",
                position.symbol, due_periods, position.funding_periods_charged,
            )
            return

        # --- rate tri-state: UNKNOWN never advances the counter ------------
        rate: float | None
        try:
            rate = float(funding_rate_percent) if funding_rate_percent is not None else None
        except (TypeError, ValueError):
            rate = None
        if rate is not None and not math.isfinite(rate):
            rate = None  # unusable feed value == UNKNOWN, never booked
        if rate is None:
            if position.position_key not in self._funding_unknown:
                self._funding_unknown.add(position.position_key)
                logger.warning(
                    "me inverse short oos2 v2 funding rate UNKNOWN; %d period(s) left "
                    "unsettled (obligation preserved, NOTHING booked, no zero "
                    "fabricated): symbol=%s due=%d charged=%d",
                    new_periods, position.symbol, due_periods,
                    position.funding_periods_charged,
                )
            else:
                logger.debug(
                    "me inverse short oos2 v2 funding still UNKNOWN: symbol=%s "
                    "unsettled=%d due=%d",
                    position.symbol, new_periods, due_periods,
                )
            return

        # --- observed rate (0.0 included): settle the backlog exactly once -
        # P2 (Codex): funding accrues PER PERIOD on the quantity that was
        # outstanding AT THAT PERIOD'S FUNDING INSTANT — reconstructed from
        # the DURABLE close-leg history, never from the live remainder.
        # Frozen substitution policy unchanged: still the first observed
        # rate after recovery, applied to every unsettled period, exactly
        # once (the counter advances atomically with the accrual).
        try:
            legs = self.store.list_close_legs(position.position_key)
        except Exception:
            logger.warning(
                "me inverse short oos2 v2 funding settlement DEFERRED (close-leg "
                "history unreadable — historical quantity cannot be proven; "
                "obligation stays open, NOTHING booked): symbol=%s due=%d "
                "charged=%d",
                position.symbol, due_periods, position.funding_periods_charged,
                exc_info=True,
            )
            return
        computed = self._funding_backlog(position, rate, legs, due_periods)
        if computed is None:
            return  # UNPROVABLE — the reason is logged inside the helper
        cost, per_period = computed

        position.funding_paid += cost
        position.funding_periods_charged = due_periods
        self.balance -= cost
        self._funding_unknown.discard(position.position_key)
        for period, boundary, qty, period_cost in per_period:
            # P2 audit trail: every settled period records WHICH quantity
            # it was charged on and at which boundary — reproducible against
            # the durable close-leg history after a restart.
            logger.info(
                "me inverse short oos2 v2 funding period settled: symbol=%s "
                "period=%d boundary=%s outstanding_qty=%.12g cost=$%.6f "
                "rate=%.6f%%",
                position.symbol, period, boundary.isoformat(),
                qty, period_cost, rate,
            )
        if new_periods > 1:
            # Backlog settlement after an outage — logged with the EXACT
            # policy so the substitution is explicit, never silent.
            logger.info(
                "me inverse short oos2 v2 funding backlog settled at the first "
                "observed rate after recovery (policy: entire unsettled "
                "backlog, exactly once): symbol=%s backlog=%d rate=%.6f%% "
                "cost=$%.4f",
                position.symbol, new_periods, rate, cost,
            )
        try:
            self.store.update_position(position)
        except Exception:
            # Ambiguous COMMIT (review P2): PostgreSQL may have APPLIED this
            # UPDATE with a lost acknowledgement.  Never assume the write
            # failed — verify the CONFIRMED row first; only a REAL
            # discrepancy with the store counts as not-applied.
            confirmed = self._confirmed_funding(position)
            if confirmed is not None and (
                confirmed[0] == position.funding_paid
                and confirmed[1] == position.funding_periods_charged
            ):
                # Confirmed APPLIED: the persisted ledger already carries
                # this accrual.  The local delta would DOUBLE-subtract on
                # the next reconciliation, so it is settled NOW — the state
                # IS confirmed.  (The write carries the full current
                # position state; the P1-2 gate above guarantees NO dirty
                # leg rows exist for this key here, so this write can never
                # push the row past its leg ledger.)  No DIRTY funding
                # snapshot is retained, and no reconciliation marker
                # survives an unconfirmed state — because this state is no
                # longer unconfirmed.
                self._uncommitted_deltas.pop(position.position_key, None)
                self._leg_deltas.pop(position.position_key, None)
                self._dirty_funding.pop(position.position_key, None)
                self._ambiguous_keys.discard(position.position_key)
                logger.warning(
                    "me inverse short oos2 v2 funding write CONFIRMED applied "
                    "despite a lost acknowledgement (verified against "
                    "PostgreSQL; delta settled, no dirty state retained, "
                    "no double booking): key=%s funding_paid=%.6f periods=%d",
                    position.position_key[:48], position.funding_paid,
                    position.funding_periods_charged,
                    exc_info=True,
                )
            elif confirmed is not None:
                # PROVEN ABSENT (round 6, P1): the read-back succeeded and
                # the row differs — the write did NOT apply, so the local
                # delta is SAFE to add on reconciliation and the exact
                # snapshot stays DIRTY for retry (a recovery obligation,
                # never dropped).
                self._uncommitted_deltas[position.position_key] = (
                    self._uncommitted_deltas.get(position.position_key, 0.0)
                    - cost
                )
                self._dirty_funding[position.position_key] = (
                    dataclasses.replace(position)
                )
                self._ambiguous_keys.discard(position.position_key)
                logger.warning(
                    "me inverse short oos2 v2 funding persistence failed (write "
                    "PROVEN not applied by read-back; exact funding snapshot "
                    "retained in memory as DIRTY for retry; delta safe to "
                    "reconcile): key=%s funding_paid=%.6f periods=%d",
                    position.position_key[:48], position.funding_paid,
                    position.funding_periods_charged,
                    exc_info=True,
                )
            else:
                # AMBIGUOUS (round 6, P1): the read-back itself was
                # unavailable — the write MAY have committed with a lost
                # acknowledgement.  The delta is booked for completeness but
                # the WHOLE key is quarantined: reconcile never adds it
                # (rule 5: a confirmed COMMIT is never counted twice),
                # accounting_consistent stays False (rule 2) and entries
                # stay refused (rule 3) until a durable read-back classifies
                # the outcome.  An ambiguous outcome is NEVER treated as
                # proven absent (rule: AMBIGUOUS != PROVEN_ABSENT).
                self._uncommitted_deltas[position.position_key] = (
                    self._uncommitted_deltas.get(position.position_key, 0.0)
                    - cost
                )
                self._dirty_funding[position.position_key] = (
                    dataclasses.replace(position)
                )
                self._ambiguous_keys.add(position.position_key)
                self._balance_trusted = False
                logger.warning(
                    "me inverse short oos2 v2 funding persistence AMBIGUOUS "
                    "(write outcome UNKNOWN — read-back unavailable; delta "
                    "QUARANTINED, accounting untrusted, entries refused "
                    "until a durable read-back classifies it): key=%s "
                    "funding_paid=%.6f periods=%d",
                    position.position_key[:48], position.funding_paid,
                    position.funding_periods_charged,
                    exc_info=True,
                )
        else:
            # The row now carries the cumulative funding AND the full
            # current position state — local and store accounting for this
            # key agree again (the P1-2 gate above guarantees no dirty leg
            # rows exist for this key, so the row never moved ahead of its
            # leg ledger).
            self._uncommitted_deltas.pop(position.position_key, None)
            self._leg_deltas.pop(position.position_key, None)
            self._dirty_funding.pop(position.position_key, None)
            # A successful write also resolves any earlier AMBIGUOUS outcome
            # for this key: the durable row is now provably current.
            self._ambiguous_keys.discard(position.position_key)
        logger.info(
            "me inverse short oos2 v2 funding: %s periods=%d rate=%.6f%% cost=$%.4f",
            position.symbol, new_periods, rate, cost,
        )

    # ------------------------------------------------------------------
    # Shared funding-backlog computation + the terminal-close fold
    # (P2, Codex r4552612002)
    # ------------------------------------------------------------------
    def _funding_backlog(
        self,
        position: InverseShortPosition,
        rate: float,
        legs: list[InverseShortCloseLeg],
        due_periods: int,
    ) -> tuple[float, list[tuple[int, datetime, float, float]]] | None:
        """Compute the UNSETTLED funding backlog for ``position``.

        Shared by the in-cycle settlement (``_apply_funding`` — durable
        legs only) and the terminal-close fold
        (``_settle_funding_for_close`` — durable legs PLUS the owed dirty
        legs the close stages in the SAME transaction).  Returns
        ``(cost, per_period)`` or ``None`` when the historical quantity
        cannot be PROVEN from ``legs``: a stage flag without its leg row
        means the executed history is unprovable, and an unprovable
        quantity is never finalized (the obligation stays open on the row).

        Frozen calculation rules (unchanged):
          * per-period historical outstanding quantity from the leg
            history with ``executed_at < boundary`` — a TP EXACTLY on the
            boundary is accounted AFTER that boundary's accrual
            (funding-before-exit);
          * the first observed rate substitutes for the whole backlog,
            exactly once, with the counter advancing atomically with the
            accrual;
          * an UNKNOWN/unusable rate never reaches this helper — callers
            keep the obligation open (never a fabricated zero).
        """
        reasons = {leg.exit_reason for leg in legs}
        if (
            (position.tp1_executed and "TAKE_PROFIT_1" not in reasons)
            or (position.tp2_executed and "TAKE_PROFIT_2" not in reasons)
        ):
            # A stage flag without its leg row means the executed history
            # cannot be reconstructed — never finalize a quantity we
            # cannot prove (the obligation stays open on the row).
            logger.error(
                "me inverse short oos2 v2 funding settlement DEFERRED (stage "
                "flag without a close leg — historical quantity "
                "UNPROVABLE; obligation stays open, NOTHING booked): "
                "symbol=%s flags=(tp1=%s tp2=%s) legs=%s",
                position.symbol, bool(position.tp1_executed),
                bool(position.tp2_executed), sorted(reasons),
            )
            return None

        signed_rate = rate / 100.0
        interval = timedelta(
            seconds=float(self.settings.paper_funding_interval_hours) * 3600,
        )
        cost = 0.0
        per_period: list[tuple[int, datetime, float, float]] = []
        for period in range(
            position.funding_periods_charged + 1, due_periods + 1,
        ):
            boundary = position.entered_at + interval * period
            # P2 (Codex round 2): the unified funding-before-exit order —
            # a leg executed EXACTLY at the period boundary is accounted
            # AFTER this boundary's accrual (the accrual sees the pre-TP
            # quantity; the leg only reduces the quantity from the NEXT
            # boundary on).  Only legs STRICTLY before the boundary were
            # already reflected at the accrual instant, so a settlement
            # reconstructed from the ledger always equals the in-cycle
            # funding-before-exit calculation — including a TP whose
            # timestamp coincides with the boundary to the tick.
            closed_before = sum(
                leg.quantity for leg in legs if leg.executed_at < boundary
            )
            qty = round(position.position_size - closed_before, QTY_DECIMALS)
            if qty < 0:
                # Over-closure is impossible (legs are clamped to the
                # remainder); guard against a corrupt ledger instead of
                # ever booking a negative quantity.
                qty = 0.0
            period_cost = position.entry_price * qty * signed_rate
            if position.direction == "SHORT":
                period_cost = -period_cost
            cost += period_cost
            per_period.append((period, boundary, qty, period_cost))
        return cost, per_period

    def _settle_funding_for_close(
        self,
        position: InverseShortPosition,
        funding_rate_percent: float | None,
    ) -> float | None:
        """Fold OBSERVED funding into a terminal close snapshot (P2).

        A protective STOP/TIMEOUT may fire in the very cycle in which a
        partial-leg commit is still unconfirmed (``_dirty_legs``): the
        P1-2 guard in ``_apply_funding`` must keep deferring the
        settlement there (a full-object write would persist the
        unconfirmed TP), but the TERMINAL snapshot is only ever written
        AFTER staging confirmed the owed leg rows and the outbox — so the
        same known backlog is computed HERE and frozen into that snapshot
        instead of being permanently lost at the close.

        Rules preserved exactly:
          * per-period historical quantity from the leg history — durable
            legs PLUS the owed dirty legs (those rows become durable in
            the SAME staging transaction as this snapshot), strict
            ``executed_at < boundary`` (funding-before-exit);
          * the first observed rate substitutes for the whole backlog,
            exactly once, atomically with the counter;
          * UNKNOWN/unusable rate → NOTHING booked: the obligation stays
            open on the CLOSED row (reported, never a fabricated zero);
          * HISTORY_UNAVAILABLE with a KNOWN rate (round 6, P2): the rate
            is persisted as a DURABLE funding obligation BEFORE the
            protective close commits — never kept in process memory only —
            and a recovery pass settles it exactly once when the leg
            history is readable again.  An approximate (quantity-unproven)
            funding amount is NEVER written.

        Returns the cost folded into the snapshot (0.0 when nothing was
        settled — including a persisted obligation) or ``None`` when the
        observed rate could NOT be persisted (the obligation write itself
        failed).  On ``None`` the caller must RETAIN the protective close
        (round 7, Codex r4584484945): freeze the terminal facts, take the
        position out of the exit algorithm, block new entries and retry the
        identical observation every cycle — never finalize it (that would
        lose the known funding) and never drop it (that would lose the
        original STOP/TIMEOUT trigger).
        """
        due_periods = self._due_funding_periods(position)
        if due_periods <= position.funding_periods_charged:
            return 0.0

        rate: float | None
        try:
            rate = (
                float(funding_rate_percent)
                if funding_rate_percent is not None else None
            )
        except (TypeError, ValueError):
            rate = None
        if rate is not None and not math.isfinite(rate):
            rate = None  # unusable feed value == UNKNOWN, never booked
        if rate is None:
            # Known-but-blocked vs genuinely UNKNOWN is exactly what this
            # call distinguishes: _apply_funding deferred BEFORE its rate
            # check (dirty leg), so the UNKNOWN marker is owned here.
            if position.position_key not in self._funding_unknown:
                self._funding_unknown.add(position.position_key)
                logger.warning(
                    "me inverse short oos2 v2 funding rate UNKNOWN at terminal "
                    "close; %d period(s) stay UNSETTLED on the CLOSED row "
                    "(obligation preserved and reported, NEVER booked as "
                    "zero): symbol=%s due=%d charged=%d",
                    due_periods - position.funding_periods_charged,
                    position.symbol, due_periods,
                    position.funding_periods_charged,
                )
            return 0.0

        try:
            legs = self.store.list_close_legs(position.position_key)
        except Exception:
            # HISTORY_UNAVAILABLE with a KNOWN rate (round 6, P2): the
            # observed rate must NOT be lost with this close — persist the
            # durable obligation first.  If even that write fails, return
            # None so the caller RETAINS the protective close (round 7,
            # Codex r4584484945): frozen terminal facts, position taken out
            # of the exit algorithm, entries blocked, the observation
            # retried every cycle AND mirrored into the local durable
            # journal — never finalized (that loses the known funding) and
            # never dropped (that loses the original trigger).
            logger.warning(
                "me inverse short oos2 v2 close funding fold DEFERRED (close-leg "
                "history unreadable — historical quantity cannot be proven; "
                "persisting the OBSERVED rate as a durable funding "
                "obligation): symbol=%s due=%d charged=%d rate=%.6f%%",
                position.symbol, due_periods,
                position.funding_periods_charged, rate, exc_info=True,
            )
            if not self._persist_funding_obligation(
                position, rate, due_periods, legs_ref_max_seq=-1,
            ):
                return None
            return 0.0
        # Durable history PLUS the owed dirty legs of this key: those rows
        # are staged in the SAME transaction as this terminal snapshot (the
        # close passes them via stage_close(partial_legs=...)), so the
        # quantity the CLOSED row freezes is exactly the quantity the leg
        # ledger holds once staging commits — the dirty TP is NEVER
        # claimed confirmed before that COMMIT, yet its known funding is
        # never dropped either.
        merged: dict[int, InverseShortCloseLeg] = {
            leg.leg_seq: leg for leg in legs
        }
        for leg in self._dirty_legs.get(position.position_key, ()):
            if leg.is_terminal:
                continue
            merged.setdefault(leg.leg_seq, leg)
        computed = self._funding_backlog(
            position, rate, list(merged.values()), due_periods,
        )
        if computed is None:
            # UNPROVABLE history with a KNOWN rate (round 6, P2): same
            # durable-obligation path — the rate survives, the quantity
            # stays unproven and is never approximated.
            legs_ref_max_seq = max(
                (leg.leg_seq for leg in merged.values()), default=-1,
            )
            if not self._persist_funding_obligation(
                position, rate, due_periods,
                legs_ref_max_seq=legs_ref_max_seq,
            ):
                return None
            return 0.0
        cost, per_period = computed

        position.funding_paid += cost
        position.funding_periods_charged = due_periods
        self.balance -= cost
        self._funding_unknown.discard(position.position_key)
        # A folded settlement SUPERSEDES any obligation persisted by an
        # earlier deferred attempt of this close: the recovery pass voids
        # it via the monotone funding_periods guard (never double-books).
        self._funding_obligation_degraded.discard(position.position_key)
        for period, boundary, qty, period_cost in per_period:
            logger.info(
                "me inverse short oos2 v2 funding period settled WITH the "
                "terminal close: symbol=%s period=%d boundary=%s "
                "outstanding_qty=%.12g cost=$%.6f rate=%.6f%%",
                position.symbol, period, boundary.isoformat(),
                qty, period_cost, rate,
            )
        logger.info(
            "me inverse short oos2 v2 close funding fold: symbol=%s periods=%d "
            "rate=%.6f%% cost=$%.4f funding_paid=%.6f (settled INTO the "
            "terminal snapshot — never a separate position write)",
            position.symbol, due_periods, rate, cost,
            position.funding_paid,
        )
        return cost

    def _persist_funding_obligation(
        self,
        position: InverseShortPosition,
        rate: float,
        due_periods: int,
        *,
        legs_ref_max_seq: int,
    ) -> bool:
        """Persist the OBSERVED rate as a durable funding obligation (P2).

        Returns True when the obligation is durable (or the obligation
        table is absent — documented degraded mode, tracked and reported
        via ``_funding_obligation_degraded``), False when the write itself
        failed.  On failure the obligation is NOT dropped: round 7 (P1)
        keeps it in ``_pending_obligations`` for a per-cycle retry AND
        mirrors it into the local durable journal together with the frozen
        terminal facts, so the caller can RETAIN the protective close
        instead of discarding it — a known funding rate may never live
        only in process memory.
        """
        obligation = InverseShortFundingObligation(
            position_key=position.position_key,
            obligation_key=InverseShortFundingObligation.make_obligation_key(
                position.position_key,
                position.entered_at,
                due_periods,
                position.funding_periods_charged,
            ),
            symbol=position.symbol,
            event_key=position.event_key,
            observed_rate_percent=float(rate),
            observed_at=self._clock(),
            entered_at=position.entered_at,
            periods_due=int(due_periods),
            periods_charged_at_observation=int(
                position.funding_periods_charged,
            ),
            legs_ref_max_seq=int(legs_ref_max_seq),
        )
        try:
            outcome = self.store.save_funding_obligation(obligation)
        except Exception:
            # Round 7 (P1): RETAIN the observation instead of losing it —
            # retried against the store every cycle and journaled with the
            # frozen close, so neither a restart nor a vanished funding
            # feed can make the observed rate disappear.
            self._pending_obligations[position.position_key] = obligation
            logger.warning(
                "me inverse short oos2 v2 funding obligation persist FAILED "
                "(observed rate RETAINED for retry + local journal, never "
                "dropped; retried next cycle): key=%s rate=%.6f%% due=%d",
                position.position_key[:48], rate, due_periods,
                exc_info=True,
            )
            return False
        if outcome == "SAVED":
            self._funding_obligation_degraded.discard(position.position_key)
            # Durable in the store now — the retained copy is redundant.
            self._pending_obligations.pop(position.position_key, None)
            logger.warning(
                "me inverse short oos2 v2 funding obligation PERSISTED "
                "(observed rate survives the close; recovery settles it "
                "exactly once when the leg history is readable): key=%s "
                "rate=%.6f%% observed_at=%s due=%d charged=%d legs_ref=%d",
                position.position_key[:48], rate,
                obligation.observed_at.isoformat(), due_periods,
                position.funding_periods_charged, legs_ref_max_seq,
            )
            return True
        # ABSENT: migration 089 not applied — documented degraded mode.
        self._funding_obligation_degraded.add(position.position_key)
        logger.error(
            "me inverse short oos2 v2 funding obligation TABLE ABSENT "
            "(migration 089 not applied): observed rate kept IN-MEMORY only "
            "and reported every cycle as degraded — install migration 089 "
            "to make it restart-safe: key=%s rate=%.6f%% due=%d",
            position.position_key[:48], rate, due_periods,
        )
        return True

    def _retry_funding_obligations(self) -> int:
        """Settle durable funding obligations EXACTLY ONCE (round 6, P2).

        Runs every cycle after the dirty retries.  For each OPEN
        obligation row (durable — survives restarts, never process-local):

        * the position row must exist and be CLOSED (an OPEN row means its
          own close path still owns the accounting — wait);
        * the backlog is recomputed from the DURABLE leg ledger at the
          FROZEN observed rate (the first-observed-rate substitution
          policy is frozen inside the row) for the FROZEN window
          ``periods_charged_at_observation + 1 .. periods_due``;
        * settlement is ONE guarded transaction: the CLOSED row only moves
          while it is still behind the window (monotone
          ``funding_periods`` guard) and the obligation flips OPEN ->
          SETTLED in the same transaction — a replayed, restarted or
          racing settlement can never double-accrue (rule: exactly once);
        * a window already charged by another path (the normal fold, an
          earlier settlement) VOIDES the obligation with cost 0 instead of
          booking anything;
        * a history read failure simply retries next cycle — the
          obligation row is durable, so the observed rate is never lost.

        The engine balance drops by the settled cost in the same step
        (the durable net_pnl drops with it), then a reconciliation
        confirms the pair.
        """
        settled = 0
        try:
            obligations = self.store.list_funding_obligations(
                FUNDING_OBLIGATION_OPEN,
            )
        except Exception:
            logger.warning(
                "me inverse short oos2 v2 funding obligation list failed "
                "(retry next cycle; obligations stay durable)",
                exc_info=True,
            )
            return 0
        for obligation in obligations:
            key = obligation.position_key
            if (
                key in self.pending_closes
                or key in self._dirty_funding
                or key in self._dirty_legs
            ):
                # This key's own write path owns its accounting — the
                # obligation is settled after that path confirms (or
                # voided by the funding_periods guard).
                continue
            try:
                stored = self.store.get_position(key)
            except Exception:
                logger.warning(
                    "me inverse short oos2 v2 funding obligation position read "
                    "failed (retry next cycle): key=%s", key[:48],
                    exc_info=True,
                )
                continue
            if stored is None:
                logger.error(
                    "me inverse short oos2 v2 funding obligation OWNS NO "
                    "POSITION ROW (manual investigation required; obligation "
                    "kept, nothing booked): key=%s",
                    key[:48],
                )
                continue
            if stored.status != POSITION_STATUS_CLOSED:
                # The close has not committed yet — its fold path owns the
                # window (a folded charge voids this obligation later via
                # the funding_periods guard).  Terminal obligations always
                # settle against a CLOSED row.
                continue
            try:
                legs = self.store.list_close_legs(key)
            except Exception:
                logger.debug(
                    "me inverse short oos2 v2 funding obligation history "
                    "unreadable (retry next cycle): key=%s",
                    key[:48], exc_info=True,
                )
                continue
            computed = self._funding_backlog(
                stored,
                obligation.observed_rate_percent,
                legs,
                obligation.periods_due,
            )
            if computed is None:
                # Quantity still unprovable — never approximate; retry when
                # the leg ledger becomes complete.
                continue
            cost, _per_period = computed
            try:
                ok = self.store.settle_funding_obligation(
                    key,
                    periods_due=obligation.periods_due,
                    funding_paid=stored.funding_paid + cost,
                    funding_periods=obligation.periods_due,
                    net_pnl=stored.net_pnl - cost,
                    settled_cost=cost,
                    settled_at=self._clock(),
                )
            except Exception:
                # Ambiguous funding COMMIT (round 6, P2): the store may or
                # may not have applied the settlement before the lost ack.
                # Force a confirming resync — reconcile rebuilds the balance
                # from the durable ledger (applied or not) so the engine can
                # never drift from it — and let the obligation row decide
                # next cycle (SETTLED -> done, still OPEN -> guarded retry,
                # never a second accrual).
                self._balance_trusted = False
                logger.warning(
                    "me inverse short oos2 v2 funding obligation settlement "
                    "failed (retry next cycle; guard prevents double "
                    "booking): key=%s cost=%.6f",
                    key[:48], cost, exc_info=True,
                )
                continue
            if not ok:
                # Superseded (window already charged) or a lost race: the
                # store voided/kept the obligation — re-read next cycle,
                # never book here.
                logger.info(
                    "me inverse short oos2 v2 funding obligation not settled "
                    "(already charged by another path or raced; nothing "
                    "booked): key=%s", key[:48],
                )
                continue
            self.balance -= cost
            self._balance_trusted = False  # force a confirming resync
            self._funding_obligation_degraded.discard(key)
            settled += 1
            logger.warning(
                "me inverse short oos2 v2 funding obligation SETTLED exactly "
                "once from the durable leg ledger: key=%s rate=%.6f%% "
                "periods=%d cost=$%.6f funding_paid=%.6f net_pnl=%.6f",
                key[:48], obligation.observed_rate_percent,
                obligation.periods_due, cost,
                stored.funding_paid + cost, stored.net_pnl - cost,
            )
        return settled

    def _confirmed_funding(
        self, position: InverseShortPosition,
    ) -> tuple[float, int] | None:
        """Read the COMMITTED funding facts for this key (review P2).

        Returns ``(funding_paid, funding_periods_charged)`` exactly as
        persisted, or ``None`` whenever the state cannot be confirmed — an
        unreadable row is NEVER treated as applied, and only an OPEN row
        confirms (on a CLOSED row any delta belongs to the terminal close,
        not to funding).
        """
        try:
            stored = self.store.get_position(position.position_key)
        except Exception:
            logger.warning(
                "me inverse short oos2 v2 funding confirmation read failed (state "
                "stays UNCONFIRMED: dirty snapshot and local delta retained)",
                exc_info=True,
            )
            return None
        if stored is None or stored.status != POSITION_STATUS_OPEN:
            return None
        return (stored.funding_paid, stored.funding_periods_charged)

    def _retry_dirty_funding(self) -> int:
        """Persist retained DIRTY funding state (review P2 + Issue #276).

        Runs EVERY cycle — including cycles where no new funding interval
        has become due.  The write carries the CURRENT in-memory position
        state (absolute values — a retry NEVER accrues anything twice and
        never touches terminal close facts).

        P1-2 (Codex) — a key whose DIRTY partial-TP leg rows are still
        owed is SKIPPED: this is a FULL-object write, so persisting it now
        would durably advance the position row (flags, remainder, realized
        PnL) past a leg the leg ledger does not have — exactly the
        "uncommitted trading state" defect of P1-1 through a second door.
        Such keys settle through the dirty-leg retry instead (a confirmed
        ``commit_partial_exit()`` carries funding and accounting in the
        SAME transaction as its leg row), and this retry resumes on the
        cycles after that confirmation.  Keys with an unfinished close are
        skipped as before, because their snapshot (funding included) is
        owned and replayed by the pending-close/outbox mechanism.
        """
        persisted = 0
        for position_key, snapshot in list(self._dirty_funding.items()):
            if position_key in self.pending_closes:
                # Terminal close owns this key; an OPEN snapshot must never
                # be written over a pending terminal snapshot.
                continue
            if position_key in self._dirty_legs:
                # P1-2: the position row must never move ahead of its leg
                # rows — funding for this key settles together with the
                # owed leg commit (retry runs again every cycle).
                logger.debug(
                    "me inverse short oos2 v2 dirty funding retry deferred "
                    "(leg rows still owed for this key): key=%s",
                    position_key[:48],
                )
                continue
            # Prefer the LIVE object: it always contains the newest
            # accounting (legs, funding), so a confirmed write settles every
            # local delta for the key in one row update.  No dirty legs can
            # exist for this key at this point (guarded above), so the write
            # never carries trading state past its ledger rows.
            live = self.open_positions.get(position_key)
            to_write = live if live is not None else snapshot
            try:
                self.store.update_position(to_write)
            except Exception:
                # Round 6 (P1): classify the outcome instead of assuming
                # failure — this retry may have COMMITTED with a lost
                # acknowledgement (the full-object write carries EVERY
                # unconfirmed component of this key, so an unknown outcome
                # quarantines the whole key).
                confirmed = self._confirmed_funding(to_write)
                if confirmed is not None and (
                    confirmed[0] == to_write.funding_paid
                    and confirmed[1] == to_write.funding_periods_charged
                ):
                    # CONFIRMED APPLIED: retire the dirty snapshot and every
                    # local delta for the key — the durable row already
                    # carries them (never counted twice).
                    self._dirty_funding.pop(position_key, None)
                    self._uncommitted_deltas.pop(position_key, None)
                    self._leg_deltas.pop(position_key, None)
                    self._ambiguous_keys.discard(position_key)
                    persisted += 1
                    logger.warning(
                        "me inverse short oos2 v2 dirty funding retry CONFIRMED "
                        "applied despite a lost acknowledgement: key=%s "
                        "funding_paid=%.6f periods=%d",
                        position_key[:48], to_write.funding_paid,
                        to_write.funding_periods_charged, exc_info=True,
                    )
                    continue
                if confirmed is not None:
                    # PROVEN ABSENT: the read-back succeeded and differs —
                    # the delta is safe to reconcile, the snapshot stays
                    # owed for the next retry (recovery obligation kept).
                    self._ambiguous_keys.discard(position_key)
                    logger.debug(
                        "me inverse short oos2 v2 dirty funding retry PROVEN not "
                        "applied (state retained): key=%s funding_paid=%.6f "
                        "periods=%d",
                        position_key[:48], to_write.funding_paid,
                        to_write.funding_periods_charged, exc_info=True,
                    )
                    continue
                # AMBIGUOUS: the read-back was unavailable — quarantine the
                # key's delta (never added while the outcome is unknown) and
                # keep everything owed; entries stay refused until a durable
                # read-back classifies it.
                self._ambiguous_keys.add(position_key)
                self._balance_trusted = False
                logger.warning(
                    "me inverse short oos2 v2 dirty funding retry AMBIGUOUS "
                    "(outcome UNKNOWN — delta QUARANTINED, accounting "
                    "untrusted): key=%s funding_paid=%.6f periods=%d",
                    position_key[:48], to_write.funding_paid,
                    to_write.funding_periods_charged, exc_info=True,
                )
                continue
            self._dirty_funding.pop(position_key, None)
            self._uncommitted_deltas.pop(position_key, None)
            self._leg_deltas.pop(position_key, None)
            # A successful write also resolves any earlier AMBIGUOUS outcome.
            self._ambiguous_keys.discard(position_key)
            persisted += 1
            logger.info(
                "me inverse short oos2 v2 dirty funding persisted on retry: "
                "key=%s funding_paid=%.6f periods=%d",
                position_key[:48], to_write.funding_paid,
                to_write.funding_periods_charged,
            )
        return persisted


    def _due_funding_periods(self, position: InverseShortPosition) -> int:
        """Whole funding intervals elapsed for this position.

        OPEN positions are measured at the current clock; CLOSED positions
        at their frozen ``closed_at`` (exit facts are never re-evaluated),
        so the due count — and with it any unsettled gap — is reproducible
        after a restart straight from the row.
        """
        interval_seconds = float(self.settings.paper_funding_interval_hours) * 3600
        if interval_seconds <= 0:
            return position.funding_periods_charged
        reference = (
            self._clock()
            if position.status == POSITION_STATUS_OPEN
            else position.closed_at
        )
        if reference is None:
            return position.funding_periods_charged
        elapsed = (reference - position.entered_at).total_seconds()
        if elapsed <= 0:
            return 0
        return max(0, int(elapsed // interval_seconds))

    def unsettled_funding_periods(self) -> int:
        """Outstanding funding obligations: due-but-unsettled intervals.

        OPEN positions are settleable — the backlog settles EXACTLY ONCE at
        the first rate observed after recovery.  CLOSED positions keep their
        exit facts frozen: the gap stays an explicitly recorded, reported
        obligation (never a confirmed zero, never retroactively booked).
        """
        total = 0
        for position in self.open_positions.values():
            total += max(
                0,
                self._due_funding_periods(position)
                - position.funding_periods_charged,
            )
        try:
            for position in self.store.list_positions(status=POSITION_STATUS_CLOSED):
                total += max(
                    0,
                    self._due_funding_periods(position)
                    - position.funding_periods_charged,
                )
        except Exception:
            logger.warning(
                "me inverse short oos2 v2 unsettled funding scan failed", exc_info=True,
            )
        return total

    def _confirmed_close(self, snapshot: InverseShortPosition) -> bool | None:
        """Verify an ambiguous terminal UPDATE outcome (review P2).

        After a terminal COMMIT whose acknowledgement was lost, read the
        stored row back by ``position_key`` and compare the first terminal
        facts:

        * ``True`` — PostgreSQL carries ``status=CLOSED`` and the EXACT
          terminal facts of this snapshot (closed_at, exit_reason,
          exit_price, fees, funding, gross/net PnL): the write was applied
          despite the lost acknowledgement;
        * ``False`` — the row is readable but differs (the write did NOT
          apply);
        * ``None`` — the outcome could not be verified at all (row missing
          or the read failed).

        Round 6 (P1 rule 9): a ``True`` verdict additionally requires the
        OTHER halves of the operation — the terminal leg row, every owed
        partial leg row and the close-outbox row — so a half-applied state
        (position flipped but a leg/outbox row missing) is never reported
        as confirmed.  The leg/outbox half is skipped ONLY in the
        documented degraded mode (migration 088 absent — nothing was ever
        staged there, the position row is the only durable half).

        An unreadable row is NEVER treated as applied: ``False`` and
        ``None`` both keep the pending close + local delta (``None`` also
        quarantines the key) and block new entries until a reconciliation
        proves consistency.
        """
        try:
            stored = self.store.get_position(snapshot.position_key)
        except Exception:
            logger.warning(
                "me inverse short oos2 v2 terminal write outcome UNVERIFIABLE "
                "(stored position could not be read): key=%s",
                snapshot.position_key[:48], exc_info=True,
            )
            return None
        if stored is None:
            logger.warning(
                "me inverse short oos2 v2 terminal write outcome UNVERIFIABLE "
                "(stored position row is absent): key=%s",
                snapshot.position_key[:48],
            )
            return None
        if stored.status != POSITION_STATUS_CLOSED:
            return False
        mismatches = [
            name for name, expected in (
                ("closed_at", snapshot.closed_at),
                ("exit_reason", snapshot.exit_reason),
                ("exit_price", snapshot.exit_price),
                ("entry_fee", snapshot.entry_fee),
                ("exit_fee", snapshot.exit_fee),
                ("slippage_cost", snapshot.slippage_cost),
                ("funding_paid", snapshot.funding_paid),
                ("funding_periods_charged", snapshot.funding_periods_charged),
                ("gross_pnl", snapshot.gross_pnl),
                ("net_pnl", snapshot.net_pnl),
                ("remaining_size", snapshot.remaining_size),
                ("realized_legs_net", snapshot.realized_legs_net),
                ("entry_cost_allocated", snapshot.entry_cost_allocated),
            )
            if getattr(stored, name) != expected
        ]
        if mismatches:
            logger.info(
                "me inverse short oos2 v2 terminal write NOT applied (stored row "
                "differs from the snapshot): key=%s fields=%s",
                snapshot.position_key[:48],
                ",".join(mismatches)[:200],
            )
            return False
        # -- Rule 9 (round 6): terminal confirmation covers EVERY half ----
        if snapshot.position_key in self._staging_unavailable:
            # Documented degraded mode (migration 088 absent): staging can
            # never succeed, so no leg/outbox rows exist or ever will — the
            # position row is the only durable half by definition.
            return True
        try:
            terminal_leg = self.store.get_close_leg(
                snapshot.position_key, LEG_SEQ_TERMINAL,
            )
            owed_partial_seqs = [
                leg.leg_seq for leg in
                self._dirty_legs.get(snapshot.position_key, ())
                if not leg.is_terminal
            ]
            partial_rows = [
                self.store.get_close_leg(snapshot.position_key, seq)
                for seq in owed_partial_seqs
            ]
            outbox_keys = {
                row.position_key
                for row in self.store.list_pending_closes()
            }
        except Exception:
            logger.warning(
                "me inverse short oos2 v2 terminal confirmation UNVERIFIABLE "
                "(leg/outbox read failed — outcome stays unknown, never "
                "treated as applied): key=%s",
                snapshot.position_key[:48], exc_info=True,
            )
            return None
        if terminal_leg is None:
            logger.error(
                "me inverse short oos2 v2 terminal confirmation INCOMPLETE: "
                "position row is CLOSED but the terminal leg row is ABSENT "
                "(outcome treated as unknown): key=%s",
                snapshot.position_key[:48],
            )
            return None
        expected_terminal = self._terminal_legs.get(snapshot.position_key)
        if expected_terminal is not None:
            facts_match = (
                terminal_leg.exit_reason == expected_terminal.exit_reason
                and terminal_leg.quantity == expected_terminal.quantity
                and terminal_leg.fill_price == expected_terminal.fill_price
                and terminal_leg.gross_pnl == expected_terminal.gross_pnl
                and terminal_leg.net_pnl == expected_terminal.net_pnl
            )
            if not facts_match:
                logger.error(
                    "me inverse short oos2 v2 terminal confirmation MISMATCH: "
                    "terminal leg row differs from the staged snapshot "
                    "(outcome treated as unknown): key=%s",
                    snapshot.position_key[:48],
                )
                return None
        for seq, row in zip(owed_partial_seqs, partial_rows):
            if row is None:
                logger.error(
                    "me inverse short oos2 v2 terminal confirmation INCOMPLETE: "
                    "owed partial leg row is ABSENT (outcome treated as "
                    "unknown): key=%s leg_seq=%s",
                    snapshot.position_key[:48], seq,
                )
                return None
        if snapshot.position_key not in outbox_keys:
            # The outbox row is ABSENT.  Two legal explanations, both
            # already proven by the checks above:
            #   * staging is ATOMIC (owed legs + terminal leg + outbox in
            #     ONE transaction), so a present terminal leg row proves
            #     the outbox row WAS staged together with it;
            #   * ``clear_pending_close`` runs ONLY after a confirmed
            #     terminal_applied cleanup — so an absent row here means
            #     the close was already confirmed and cleaned up.
            # Anything else (leg row missing too) was rejected above.
            logger.debug(
                "me inverse short oos2 v2 terminal confirmation: outbox row "
                "already cleared after a confirmed close (terminal leg row "
                "proves the staging): key=%s",
                snapshot.position_key[:48],
            )
        return True

    # ------------------------------------------------------------------
    # Partial TP legs (Issue #276) — exactly-once, atomic, fail-closed
    # ------------------------------------------------------------------
    def _partial_close(
        self,
        position: InverseShortPosition,
        stage: str,
        level: float,
    ) -> str:
        """Execute ONE partial take-profit leg; position STAYS OPEN.

        Returns ``"OK"`` when the leg was applied (in memory always, in
        PostgreSQL best effort with dirty-leg retry), ``"TERMINAL"`` when the
        computed quantity would absorb the whole remainder (the caller then
        finishes it as a terminal close of that stage) or ``"NONE"`` when the
        ladder produced no quantity (corrupted state — logged, never
        overclosed).

        Invariants:
          * quantity from :func:`close_quantity` — rounded HALF-EVEN,
            clamped to ``[0, remaining]``, never overclosing;
          * entry cost allocated pro-rata of the ORIGINAL quantity
            (deterministic; the terminal leg takes the exact remainder);
          * balance books exactly ``(gross − exit fee − exit slippage)``
            for the leg — fees and PnL count once;
          * the durable leg commit is ONE transaction (leg row + position
            update); an ambiguous COMMIT is resolved by reading both back.
        """
        qty = close_quantity(
            stage, position.position_size, position.remaining_size,
        )
        if qty <= 0:
            logger.error(
                "me inverse short oos2 v2 partial close produced NO quantity "
                "(state corrupted?): key=%s stage=%s size=%.12g remaining=%.12g",
                position.position_key[:48], stage,
                position.position_size, position.remaining_size,
            )
            return "NONE"
        if qty >= position.remaining_size:
            # Would close the whole remainder — not a partial leg; the
            # caller escalates to a terminal close of this stage.
            return "TERMINAL"

        slip = float(self.settings.slippage_percent)
        fill = level * (1.0 + slip)  # SHORT cover: adverse = higher
        gross = (position.entry_market_price - level) * qty
        exit_fee = fill * qty * float(self.settings.taker_fee)
        exit_slippage_cost = (fill - level) * qty
        leg_delta = gross - exit_fee - exit_slippage_cost

        # Deterministic entry-cost allocation: pro-rata of the ORIGINAL
        # quantity, rounded HALF-EVEN, clamped so Σ shares can never exceed
        # the total (the terminal leg books the exact remainder later).
        entry_total = position.entry_fee + position.entry_slippage_cost
        share = round(
            entry_total * (qty / position.position_size), QTY_DECIMALS,
        )
        share = min(
            share,
            round(entry_total - position.entry_cost_allocated, QTY_DECIMALS),
        )
        if share < 0:
            share = 0.0
        net_leg = leg_delta - share

        leg = InverseShortCloseLeg(
            position_key=position.position_key,
            leg_seq=leg_seq_for(stage),
            exit_reason=stage,
            is_terminal=False,
            quantity=qty,
            remaining_after=round(
                position.remaining_size - qty, QTY_DECIMALS,
            ),
            reference_price=level,
            fill_price=fill,
            gross_pnl=gross,
            exit_fee=exit_fee,
            exit_slippage=exit_slippage_cost,
            entry_cost_share=share,
            funding_paid_to_date=position.funding_paid,
            net_pnl=net_leg,
            cumulative_realized_net=position.realized_legs_net + leg_delta,
            executed_at=self._clock(),
            status_after=POSITION_STATUS_OPEN,
            event_key=position.event_key,
            symbol=position.symbol,
        )

        # ---- apply in memory first (single source of truth for retries) --
        position.remaining_size = leg.remaining_after
        if stage == "TAKE_PROFIT_1":
            position.tp1_executed = True
        elif stage == "TAKE_PROFIT_2":
            position.tp2_executed = True
        position.realized_legs_net += leg_delta
        position.entry_cost_allocated += share
        position.gross_pnl += gross
        position.exit_fee += exit_fee
        position.slippage_cost += exit_slippage_cost  # Σ partial-leg slip
        self.balance += leg_delta

        position_key = position.position_key
        try:
            self.store.commit_partial_exit(position, leg)
        except Exception:
            verdict = self._confirmed_leg(position, leg)
            if verdict is True:
                # AMBIGUOUS COMMIT: PostgreSQL applied the leg transaction
                # but the acknowledgement was lost.  Settle exactly like a
                # confirmed commit — the store already carries the leg AND
                # the position state it wrote (including any funding paid so
                # far), so NO delta and NO funding-dirty state may be
                # retained.  Other DIRTY legs of this key keep their rows
                # owed (their accounting already rode along with this write).
                self._leg_deltas.pop(position_key, None)
                self._uncommitted_deltas.pop(position_key, None)
                self._dirty_funding.pop(position_key, None)
                # The write carried the FULL current position state, so it
                # also resolves any earlier AMBIGUOUS outcome for this key.
                self._ambiguous_keys.discard(position_key)
                logger.warning(
                    "me inverse short oos2 v2 partial TP leg CONFIRMED applied "
                    "despite a lost acknowledgement (no delta booked, no dirty "
                    "state retained): key=%s stage=%s qty=%.12g",
                    position_key[:48], stage, qty,
                )
            elif verdict is False:
                # PROVEN ABSENT (round 6, P1): read-back succeeded and the
                # leg row is genuinely missing — the delta is SAFE to add on
                # reconciliation, the exact leg stays owed for replay (a
                # recovery obligation, never dropped) and new entries stay
                # refused while the leg is dirty.
                legs = self._dirty_legs.setdefault(position_key, [])
                if not any(l.leg_seq == leg.leg_seq for l in legs):
                    legs.append(leg)
                self._leg_deltas[position_key] = (
                    self._leg_deltas.get(position_key, 0.0) + leg_delta
                )
                self._uncommitted_deltas[position_key] = (
                    self._uncommitted_deltas.get(position_key, 0.0)
                    + leg_delta
                )
                logger.warning(
                    "me inverse short oos2 v2 partial TP leg persistence failed "
                    "(write PROVEN not applied by read-back; exact leg retained "
                    "in memory as DIRTY for replay; delta safe to reconcile, "
                    "new entries refused): key=%s stage=%s qty=%.12g net=%.4f",
                    position_key[:48], stage, qty, net_leg,
                    exc_info=True,
                )
            else:
                # AMBIGUOUS (round 6, P1): read-back unavailable — the leg
                # transaction MAY have committed with a lost acknowledgement.
                # The delta is booked but the WHOLE key is quarantined:
                # reconcile never adds it while unknown (a confirmed commit
                # is never counted twice), accounting stays untrusted and
                # entries stay refused until a durable read-back classifies
                # the outcome.  AMBIGUOUS is NEVER treated as proven absent.
                legs = self._dirty_legs.setdefault(position_key, [])
                if not any(l.leg_seq == leg.leg_seq for l in legs):
                    legs.append(leg)
                self._leg_deltas[position_key] = (
                    self._leg_deltas.get(position_key, 0.0) + leg_delta
                )
                self._uncommitted_deltas[position_key] = (
                    self._uncommitted_deltas.get(position_key, 0.0)
                    + leg_delta
                )
                self._ambiguous_keys.add(position_key)
                self._balance_trusted = False
                logger.warning(
                    "me inverse short oos2 v2 partial TP leg persistence AMBIGUOUS "
                    "(outcome UNKNOWN — delta QUARANTINED, accounting "
                    "untrusted, entries refused until read-back): key=%s "
                    "stage=%s qty=%.12g net=%.4f",
                    position_key[:48], stage, qty, net_leg,
                    exc_info=True,
                )
            return "OK"

        # ---- committed: local and store agree for this key ---------------
        # The position UPDATE carried the FULL current state: accounting for
        # this key (funding included) is confirmed.  Only OTHER dirty leg
        # ROWS of this key (their accounting already rode along) stay owed.
        remaining_dirty = [
            l for l in self._dirty_legs.get(position_key, [])
            if l.leg_seq != leg.leg_seq
        ]
        if remaining_dirty:
            self._dirty_legs[position_key] = remaining_dirty
        else:
            self._dirty_legs.pop(position_key, None)
        self._leg_deltas.pop(position_key, None)
        self._uncommitted_deltas.pop(position_key, None)
        self._dirty_funding.pop(position_key, None)
        # A committed leg write also resolves any earlier AMBIGUOUS outcome
        # for this key (the position row moved to its current state).
        self._ambiguous_keys.discard(position_key)
        logger.info(
            "me inverse short oos2 v2 partial TP leg: symbol=%s stage=%s "
            "ref=%.6f fill=%.6f qty=%.12g remaining=%.12g gross=%.4f "
            "fee=%.4f slip=%.4f net=%.4f",
            position.symbol, stage, level, fill, qty,
            position.remaining_size, gross, exit_fee, exit_slippage_cost,
            net_leg,
        )
        return "OK"

    def _confirmed_leg(
        self, position: InverseShortPosition, leg: InverseShortCloseLeg,
    ) -> bool | None:
        """Verify an ambiguous partial-leg COMMIT (Issue #276).

        Returns ``True`` when PostgreSQL carries BOTH the leg row (exact
        facts) and the position state it atomically wrote, ``False`` when the
        leg row is genuinely absent, ``None`` when the outcome cannot be
        verified at all.  An unreadable outcome is NEVER treated as applied.
        """
        try:
            stored_leg = self.store.get_close_leg(
                position.position_key, leg.leg_seq,
            )
            stored_pos = self.store.get_position(position.position_key)
        except Exception:
            logger.warning(
                "me inverse short oos2 v2 leg write outcome UNVERIFIABLE "
                "(store read failed; leg stays DIRTY, nothing double-booked): "
                "key=%s stage=%s",
                position.position_key[:48], leg.exit_reason, exc_info=True,
            )
            return None
        if stored_leg is None:
            return False
        facts_match = (
            stored_leg.exit_reason == leg.exit_reason
            and stored_leg.quantity == leg.quantity
            and stored_leg.reference_price == leg.reference_price
            and stored_leg.fill_price == leg.fill_price
            and stored_leg.gross_pnl == leg.gross_pnl
            and stored_leg.exit_fee == leg.exit_fee
            and stored_leg.net_pnl == leg.net_pnl
        )
        if not facts_match:
            logger.error(
                "me inverse short oos2 v2 leg read-back MISMATCH (invariant "
                "violation): key=%s stage=%s",
                position.position_key[:48], leg.exit_reason,
            )
            return False
        if stored_pos is None:
            return None
        reflects = (
            stored_pos.remaining_size == position.remaining_size
            and stored_pos.realized_legs_net == position.realized_legs_net
            and bool(stored_pos.tp1_executed) == bool(position.tp1_executed)
            and bool(stored_pos.tp2_executed) == bool(position.tp2_executed)
        )
        if not reflects:
            # Single transaction: leg row present but position not updated
            # is impossible for a committed write — treat as not applied and
            # let the idempotent retry resolve it loudly.
            logger.error(
                "me inverse short oos2 v2 leg read-back INCONSISTENT with the "
                "position row: key=%s stage=%s",
                position.position_key[:48], leg.exit_reason,
            )
            return False
        return True

    def _leg_row_state(self, leg: InverseShortCloseLeg) -> bool | None:
        """Is THIS leg row durable with exact facts?  (round 6, P1)

        Unlike :meth:`_confirmed_leg` this checks ONLY the leg ledger row —
        never the position row's reflection of memory.  When several owed
        legs are retried in one loop, an earlier leg's committed row is
        compared against a position that memory has already advanced past
        the later legs, so the position-reflection check would misclassify
        a genuinely durable leg as absent.  The leg row and its position
        update commit in ONE transaction, so row presence alone is the
        accounting truth for "this contribution is durable".

        Returns True (present, exact facts), False (provably absent) or
        None (unreadable / fact mismatch — never guessed).
        """
        try:
            stored = self.store.get_close_leg(leg.position_key, leg.leg_seq)
        except Exception:
            logger.warning(
                "me inverse short oos2 v2 leg row read failed (outcome stays "
                "UNKNOWN): key=%s stage=%s",
                leg.position_key[:48], leg.exit_reason, exc_info=True,
            )
            return None
        if stored is None:
            return False
        facts_match = (
            stored.exit_reason == leg.exit_reason
            and stored.quantity == leg.quantity
            and stored.reference_price == leg.reference_price
            and stored.fill_price == leg.fill_price
            and stored.gross_pnl == leg.gross_pnl
            and stored.exit_fee == leg.exit_fee
            and stored.net_pnl == leg.net_pnl
        )
        if not facts_match:
            logger.error(
                "me inverse short oos2 v2 leg row MISMATCH at the same identity "
                "(invariant violation — outcome treated as UNKNOWN): key=%s "
                "stage=%s",
                leg.position_key[:48], leg.exit_reason,
            )
            return None
        return True

    def _retry_dirty_legs(self) -> int:
        """Persist retained DIRTY partial-TP legs (Issue #276).

        Runs EVERY cycle (and before a terminal close of the same key).  Each
        replay uses the IDENTICAL leg facts and the same
        ``(position_key, leg_seq)`` identity, so a retry can never book a leg
        twice — a leg row PostgreSQL already accepted resolves as a no-op
        conflict with a read-back verification.  A successful leg commit
        writes the FULL current position state, which settles every local
        delta and dirty marker for that key at once.

        The position object is resolved from ``open_positions``, then
        ``pending_closes``, then a fresh store read (terminal-close edge: the
        key already left memory but its leg rows are still owed).

        P1 (Codex round 3): a key that owns a PENDING terminal snapshot is
        SKIPPED entirely — its owed partial legs, terminal leg and outbox
        are restored ONLY through the unified durable terminal-close
        recovery transaction (``flush_pending_closes`` → ``stage_close``
        with ``partial_legs``).  An independent replay here would resolve
        the CLOSED snapshot and do a leg-only insert against a still-OPEN
        durable row (conservation break), or retire accounting markers
        before staging + terminal UPDATE are confirmed.
        """
        persisted = 0
        for position_key, legs in list(self._dirty_legs.items()):
            if position_key in self.pending_closes:
                logger.debug(
                    "me inverse short oos2 v2 dirty leg replay DEFERRED (pending "
                    "terminal snapshot owns this key's leg rows; restored only "
                    "by the unified terminal-close recovery): key=%s legs=%s",
                    position_key[:48],
                    [l.exit_reason for l in legs],
                )
                continue
            if not legs:
                self._dirty_legs.pop(position_key, None)
                continue
            position = (
                self.open_positions.get(position_key)
                or self.pending_closes.get(position_key)
            )
            if position is None:
                try:
                    position = self.store.get_position(position_key)
                except Exception:
                    logger.warning(
                        "me inverse short oos2 v2 dirty leg retry deferred "
                        "(position row unreadable): key=%s legs=%d",
                        position_key[:48], len(legs), exc_info=True,
                    )
                    continue
                if position is None:
                    # No row at all: the leg can never attach — keep the
                    # risk visible instead of silently dropping it.
                    logger.error(
                        "me inverse short oos2 v2 dirty leg OWNS NO POSITION ROW "
                        "(never claimed durable; risk stays reported): "
                        "key=%s legs=%d",
                        position_key[:48], len(legs),
                    )
                    continue
            try:
                for leg in legs:
                    self.store.commit_partial_exit(position, leg)
            except Exception:
                # Round 6 (P1): classify the outcome instead of assuming
                # failure — an earlier leg of THIS loop (or a previous
                # retry) may already be durable with a lost acknowledgement.
                unknown = False
                confirmed_legs: list[InverseShortCloseLeg] = []
                for leg in legs:
                    state = self._leg_row_state(leg)
                    if state is None:
                        unknown = True
                        break
                    if state:
                        confirmed_legs.append(leg)
                if unknown:
                    # AMBIGUOUS: some owed leg's durable state could not be
                    # read — quarantine the whole key (its delta is never
                    # added while the outcome is unknown), keep every leg
                    # owed, entries stay refused until a read-back
                    # classifies it.  AMBIGUOUS is never treated as absent.
                    self._ambiguous_keys.add(position_key)
                    self._balance_trusted = False
                    logger.warning(
                        "me inverse short oos2 v2 dirty leg retry AMBIGUOUS "
                        "(leg outcome UNKNOWN — delta QUARANTINED, accounting "
                        "untrusted): key=%s stages=%s",
                        position_key[:48],
                        [l.exit_reason for l in legs],
                        exc_info=True,
                    )
                    continue
                if confirmed_legs and len(confirmed_legs) == len(legs):
                    # Every owed leg is durable: the successful writes
                    # carried the full current position state — settle
                    # every local delta and dirty marker for the key.
                    self._dirty_legs.pop(position_key, None)
                    self._leg_deltas.pop(position_key, None)
                    self._uncommitted_deltas.pop(position_key, None)
                    self._dirty_funding.pop(position_key, None)
                    self._ambiguous_keys.discard(position_key)
                    persisted += 1
                    logger.info(
                        "me inverse short oos2 v2 dirty leg(s) persisted on "
                        "retry: key=%s stages=%s",
                        position_key[:48],
                        [l.exit_reason for l in legs],
                    )
                    continue
                if confirmed_legs:
                    # MIXED: some legs durable, some genuinely absent —
                    # retire the confirmed legs from the owed list and take
                    # THEIR contribution back out of the local deltas (the
                    # durable ledger already carries it), so reconciliation
                    # keeps adding exactly what PostgreSQL still lacks.
                    confirmed_seqs = {leg.leg_seq for leg in confirmed_legs}
                    remaining = [
                        leg for leg in legs if leg.leg_seq not in confirmed_seqs
                    ]
                    if remaining:
                        self._dirty_legs[position_key] = remaining
                    else:  # pragma: no cover - guarded by the branch above
                        self._dirty_legs.pop(position_key, None)
                    for leg in confirmed_legs:
                        carried = leg.net_pnl + leg.entry_cost_share
                        if position_key in self._uncommitted_deltas:
                            self._uncommitted_deltas[position_key] -= carried
                        if position_key in self._leg_deltas:
                            self._leg_deltas[position_key] -= carried
                    logger.warning(
                        "me inverse short oos2 v2 dirty leg retry PARTIALLY "
                        "persisted (confirmed legs retired from the owed "
                        "list and their contribution removed from the local "
                        "delta): key=%s confirmed=%s still_owed=%s",
                        position_key[:48],
                        sorted(confirmed_seqs),
                        [l.exit_reason for l in remaining],
                        exc_info=True,
                    )
                    continue
                # Nothing durable yet (every leg provably absent): keep the
                # legs and deltas exactly as they are for the next retry.
                logger.debug(
                    "me inverse short oos2 v2 dirty leg retry failed again "
                    "(legs retained; read-back PROVES none applied): key=%s "
                    "stages=%s",
                    position_key[:48],
                    [l.exit_reason for l in legs],
                    exc_info=True,
                )
                continue
            self._dirty_legs.pop(position_key, None)
            self._leg_deltas.pop(position_key, None)
            self._uncommitted_deltas.pop(position_key, None)
            # The successful write carried the current funding facts too.
            self._dirty_funding.pop(position_key, None)
            # ... and resolves any earlier AMBIGUOUS outcome for this key.
            self._ambiguous_keys.discard(position_key)
            persisted += 1
            logger.info(
                "me inverse short oos2 v2 dirty leg(s) persisted on retry: "
                "key=%s stages=%s",
                position_key[:48], [l.exit_reason for l in legs],
            )
        return persisted

    def _close(
        self,
        position: InverseShortPosition,
        exit_reference_price: float,
        reason: str,
        *,
        funding_rate_percent: float | None = None,
    ) -> InverseShortPosition | None:
        """TERMINAL close of the REMAINING quantity (Issue #276).

        Returns the CLOSED snapshot.  When the OBSERVED funding rate could
        not be made durable (round 7, P1 — Codex r4584484945) the snapshot
        is RETAINED as a pending protective close instead of being
        finalized: staged into the outbox, frozen in ``pending_closes``,
        mirrored into the local durable journal, taken out of
        ``open_positions`` so STOP/TP/TIMEOUT can never re-evaluate it,
        with the terminal UPDATE withheld until the rate reaches
        PostgreSQL.  The protective exit itself is never dropped.

        PnL model (cumulative, exact against the balance ledger): every
        committed TP leg already booked its own
        ``(gross − exit fee − exit slippage)``; the terminal close folds the
        remaining quantity's components into the SAME cumulative columns and
        computes

        ``net_pnl = Σ gross − entry_fee − Σ exit_fee − funding − (entry_slippage + Σ exit_slippage)``

        — exactly the in-process balance delta since entry, so a restart's
        ``balance_components()`` reconstruction and the in-process balance
        always agree and legs, fees or funding can never be counted twice.
        """
        if reason not in CONTOUR_EXIT_REASONS:
            raise ValueError(f"INVALID_EXIT_REASON:{reason}")

        # Issue #276: flush DIRTY partial legs of THIS position first, so
        # the terminal write can never carry leg state whose leg rows are
        # missing from the durable leg ledger.  Best effort only — a
        # protective exit is NEVER blocked by a leg-retry failure (the
        # residual risk stays reported and blocks new entries).
        if position.position_key in self._dirty_legs:
            self._retry_dirty_legs()

        # P2 (Codex r4552612002): settle OBSERVED funding INTO this
        # terminal snapshot before it is frozen.  When a partial-leg
        # commit is still unconfirmed the P1-2 guard has deferred the
        # in-cycle settlement — but this snapshot is only written after
        # staging confirmed the owed legs + outbox, so the known backlog
        # is folded here with historically correct per-period quantities
        # instead of being lost at the close.  UNKNOWN/unprovable stays
        # OPEN and is reported below — never booked as zero.
        funding_folded = self._settle_funding_for_close(
            position, funding_rate_percent,
        )
        obligation_pending = False
        if funding_folded is None:
            # Round 7 (P1, Codex r4584484945): the OBSERVED funding rate
            # could not be made durable (the obligation write failed).
            # The OLD code returned None right here, which left the
            # position in ``open_positions`` — the next cycle re-evaluated
            # the exit with FRESH inputs, so the original STOP/TIMEOUT
            # trigger, the frozen fill facts and the observed rate were all
            # lost (reproduced on d13eaf8: exit_reasons == [], position
            # still OPEN, no obligation anywhere).
            #
            # NOW nothing is dropped.  ``_persist_funding_obligation``
            # already retained the observation in ``_pending_obligations``
            # for a per-cycle retry, and the close is RETAINED below as a
            # pending protective close: frozen terminal facts, position
            # taken out of the exit algorithm (STOP/TP/TIMEOUT can never
            # re-evaluate it), entries blocked, terminal UPDATE withheld
            # until the rate is durable.  ``funding_folded = 0.0`` books
            # NOTHING — the historical quantity is unproven, so no
            # approximate funding value is ever written.
            funding_folded = 0.0
            obligation_pending = True
            logger.warning(
                "me inverse short oos2 v2 terminal close RETAINED as a pending "
                "protective close (observed funding rate not durable yet — "
                "terminal facts frozen, position out of the exit algorithm, "
                "new entries blocked, observation retried AND journaled; "
                "the original trigger is never recomputed): key=%s reason=%s",
                position.position_key[:48], reason,
            )

        closed_at = self._clock()
        slip = float(self.settings.slippage_percent)
        # SHORT cover: adverse slippage moves the fill UP.
        fill = exit_reference_price * (1.0 + slip)

        qty = position.remaining_size  # TERMINAL: the whole remainder
        gross = (
            position.entry_market_price - exit_reference_price
        ) * qty
        exit_fee = fill * qty * float(self.settings.taker_fee)
        exit_slippage_cost = (
            fill - exit_reference_price
        ) * qty
        # Cumulative totals: committed TP legs + this terminal leg.
        # ``position.slippage_cost`` holds the Σ of PARTIAL-leg exit
        # slippage while OPEN; the terminal write folds in the entry
        # slippage and the terminal exit slippage exactly once.
        gross_total = position.gross_pnl + gross
        exit_fee_total = position.exit_fee + exit_fee
        slippage_total = (
            position.slippage_cost + position.entry_slippage_cost
            + exit_slippage_cost
        )
        net_pnl = (
            gross_total
            - position.entry_fee
            - exit_fee_total
            - position.funding_paid
            - slippage_total
        )
        terminal_delta = gross - exit_fee - exit_slippage_cost

        # The terminal leg takes the EXACT remainder of the entry-cost
        # allocation, so Σ leg entry_cost_share == entry_fee + entry_slippage
        # by construction (deterministic, rounded HALF-EVEN).
        entry_cost_before = position.entry_cost_allocated
        entry_cost_remainder = round(
            (position.entry_fee + position.entry_slippage_cost)
            - entry_cost_before,
            QTY_DECIMALS,
        )
        terminal_leg = InverseShortCloseLeg(
            position_key=position.position_key,
            # A terminal leg is ALWAYS seq=3 — identity of the position's
            # final close regardless of its reason (TP1/TP2 partials own
            # seq 1 and 2).
            leg_seq=LEG_SEQ_TERMINAL,
            exit_reason=reason,
            is_terminal=True,
            quantity=qty,
            remaining_after=0.0,
            reference_price=exit_reference_price,
            fill_price=fill,
            gross_pnl=gross,
            exit_fee=exit_fee,
            exit_slippage=exit_slippage_cost,
            entry_cost_share=entry_cost_remainder,
            funding_paid_to_date=position.funding_paid,
            net_pnl=terminal_delta - entry_cost_remainder,
            cumulative_realized_net=position.realized_legs_net + terminal_delta,
            executed_at=closed_at,
            status_after=POSITION_STATUS_CLOSED,
            event_key=position.event_key,
            symbol=position.symbol,
        )
        # Retained until the staging+UPDATE are confirmed: a flush retry
        # re-stages the outbox row AND the terminal leg row together.
        self._terminal_legs[position.position_key] = terminal_leg

        self.balance += terminal_delta

        position.status = POSITION_STATUS_CLOSED
        position.remaining_size = 0.0
        if reason == "TAKE_PROFIT_3":
            position.tp3_executed = True
        position.exit_price = fill
        position.exit_reason = reason
        position.exit_fee = exit_fee_total
        position.slippage_cost = slippage_total
        position.gross_pnl = gross_total
        position.realized_legs_net = position.realized_legs_net + terminal_delta
        position.entry_cost_allocated = (
            position.entry_fee + position.entry_slippage_cost
        )
        position.net_pnl = net_pnl
        position.closed_at = closed_at
        position.duration_sec = (closed_at - position.entered_at).total_seconds()

        # Funding obligation audit (review P2-1 #6): if the rate feed was
        # down at exit, the due-but-unsettled intervals stay recorded on the
        # row (funding_periods_charged < due) — never force-settled to a
        # confirmed zero, never dropped, never retroactively booked (the
        # exit facts above stay frozen).
        unsettled = (
            self._due_funding_periods(position) - position.funding_periods_charged
        )
        if unsettled > 0:
            logger.warning(
                "me inverse short oos2 v2 close executed with %d UNSETTLED funding "
                "period(s) (rate UNKNOWN or history unprovable at exit): "
                "obligation preserved on the row and reported, NOT booked as "
                "zero; exit facts frozen: "
                "key=%s reason=%s closed_at=%s",
                unsettled, position.position_key[:48], reason,
                closed_at.isoformat(),
            )

        # ---- durable close protocol (P1 / P1-3, Issue #276 legs) ----
        # 1) Stage the EXACT terminal snapshot AND the terminal leg row
        #    durably FIRST — one idempotent transaction (outbox upsert +
        #    leg upsert on (position_key, leg_seq)): the exit facts survive
        #    a crash even if the status UPDATE below fails, and the leg
        #    ledger can never lag the position flip.  When staging fails the
        #    key is marked UNSTAGED: flush_pending_closes() retries the
        #    staging BEFORE any terminal UPDATE on subsequent cycles,
        #    entries fail closed, and the unresolved durability risk is
        #    reported every cycle (recovery is never claimed for a snapshot
        #    PostgreSQL never accepted).
        staged = False
        staging_degraded = False
        # P1-2: any DIRTY partial-leg rows still owed by this key are
        # staged in the SAME transaction as the outbox + terminal leg.  The
        # terminal row below carries their accounting (they applied in
        # memory before this close), so staging them here is what keeps the
        # durable leg ledger from losing a TP permanently when the process
        # dies after the terminal UPDATE but before the dirty-leg retry.
        # Best effort: a staging failure degrades exactly like before (the
        # whole staging is retried by flush_pending_closes(); the dirty
        # legs stay owed and reported).
        owed_partial_legs = [
            leg for leg in self._dirty_legs.get(position.position_key, ())
            if not leg.is_terminal
        ]
        # The local close delta BOTH halves below carry: the terminal leg
        # delta minus whatever funding was folded into this snapshot (both
        # were already booked against the in-memory balance, so an
        # unconfirmed terminal write owes exactly this much back).
        close_delta = terminal_delta - funding_folded
        # ------------------------------------------------------------------
        # Round 8 (P1, Codex r4587604973): DURABLE BEFORE STAGE.
        # When the OBSERVED funding rate could not reach PostgreSQL, the
        # single recovery record (frozen terminal facts + owed legs + the
        # observed obligation) must be on disk and SYNCHRONISED before the
        # terminal snapshot is staged.  Otherwise a crash right after the
        # staging COMMIT leaves a recoverable terminal snapshot with no
        # durable observed funding: restart loads the outbox without
        # ``_pending_obligations`` and finalises the close with
        # ``funding_paid = 0`` (Codex reproduced exactly that on this HEAD).
        # ------------------------------------------------------------------
        # Round 9 (P1, Codex r4590138816): the SAME durable-before-stage
        # ordering now covers EVERY protective close, not only the ones
        # carrying a funding obligation.  A STOP before the first funding
        # boundary — or one observed while the rate is UNKNOWN — has
        # ``obligation_pending == False``, and the OLD code therefore wrote
        # no record at all: with PostgreSQL down, ``stage_close`` failed and
        # the frozen exit existed ONLY in ``pending_closes``, so a restart
        # restored the position as OPEN and a later non-triggering price
        # dropped the protective exit entirely (Codex reproduced that on
        # this HEAD).  The general durable order for protective closes is
        # now identical with and without funding:
        #   immutable terminal snapshot -> durable recovery record (fsync'd)
        #   -> stage_close() -> terminal UPDATE -> retire the record.
        # ------------------------------------------------------------------
        must_journal = obligation_pending or (
            reason in PROTECTIVE_CLOSE_REASONS
        )
        journaled = True
        if must_journal:
            journaled = self._retain_protective_close(
                position, terminal_leg, owed_partial_legs, close_delta,
                staged=False,   # the outbox transaction has NOT run yet
            )
        if not journaled:
            # The recovery record is NOT durable: staging is WITHHELD so a
            # durable terminal snapshot can never exist without its local
            # recovery copy.  Both halves are retried (the journal write by
            # _retry_journal_writes(), the staging by flush).
            logger.critical(
                "me inverse short oos2 v2 close STAGING WITHHELD — the protective "
                "close could not be journaled, so no durable terminal snapshot "
                "may be created yet (retrying both halves; entries stay "
                "refused): key=%s reason=%s obligation=%s",
                position.position_key[:48], reason, obligation_pending,
            )
        else:
            try:
                staged = bool(self.store.stage_close(
                    position, terminal_leg, partial_legs=owed_partial_legs,
                ))

            except Exception:
                logger.warning(
                    "me inverse short oos2 v2 close staging failed (in-process snapshot "
                    "retained; outbox+leg staging will be retried before the terminal "
                    "UPDATE on subsequent cycles): key=%s",
                    position.position_key[:48],
                    exc_info=True,
                )
            else:
                staging_degraded = not staged
        if staged:
            self._unstaged_closes.discard(position.position_key)
            self._staging_unavailable.discard(position.position_key)
        else:
            self._unstaged_closes.add(position.position_key)
            if staging_degraded:
                # stage_close() returns False only when the outbox/leg tables
                # do not exist (migration 088 not applied): staging can never
                # succeed, so retries are skipped — the terminal UPDATE below
                # is the only durability left in this documented mode.
                self._staging_unavailable.add(position.position_key)
                # Round 14: the leg half of this close can NEVER exist —
                # the retirement proof keeps skipping it for this process
                # (never discarded on commit, unlike the marker above).
                self._staging_degraded.add(position.position_key)
        # 2) Flip the row to CLOSED — ONLY once the staging above is
        #    confirmed (P1, Codex round 2): the position may not be
        #    reported fully saved before its close-leg and outbox rows are
        #    durable.  A staging failure (exception) therefore DEFERS the
        #    terminal UPDATE instead of running it: the snapshot joins
        #    pending_closes with a local uncommitted delta (exactly like a
        #    failed UPDATE) and flush_pending_closes() restages first —
        #    owed partial legs + terminal leg + outbox in one idempotent
        #    transaction — then applies the UPDATE on a later cycle.  A
        #    restart in between is covered by the durable recovery record
        #    written ABOVE for every protective close (Round 9): the frozen
        #    snapshot is restored as a retained close and is never
        #    re-derived from market data, while the still-OPEN durable row
        #    keeps partial and terminal closes restored exactly once.
        #    The documented degraded mode (stage_close() returned False:
        #    migration 088 absent, staging impossible by definition) keeps
        #    the UPDATE as the only durability left.
        # The uncommitted close delta (``close_delta`` computed above) covers
        # BOTH local balance moves the unconfirmed terminal write has not
        # proven yet: the terminal leg delta AND the funding folded into
        # this snapshot (both were already booked against the in-memory
        # balance).  Once the store carries this CLOSED row the whole key's
        # delta is retired — the row's net_pnl/funding columns already
        # contain both amounts.
        terminal_applied = False
        # THREE reasons to WITHHOLD the terminal UPDATE — all RETAIN the
        # close (never drop it):
        #   * ``staging``    — the outbox/leg rows are not durable yet (P1-3);
        #   * ``obligation`` — the OBSERVED funding rate is not durable yet
        #     (round 7, P1, Codex r4584484945): committing the row now would
        #     freeze ``funding_periods_charged = 0`` on a CLOSED row while
        #     the rate exists only in process memory, so the flush waits
        #     until the obligation reached PostgreSQL (retried every cycle)
        #     or the local journal proved it durable.  Nothing about the
        #     exit is recomputed while it waits.
        #   * ``journal``    — the recovery record could not be written at
        #     all (round 8, P1, Codex r4587604973 / round 9, P1, Codex
        #     r4590138816): the terminal snapshot is not staged either, so
        #     nothing durable exists yet; the exit is retained and both
        #     halves are retried.  This now also covers a protective close
        #     with NO funding obligation — a memory-only ``pending_closes``
        #     entry is never enough to survive a restart.
        hold_reason: str | None = None
        if not journaled:
            hold_reason = "journal"
        elif not staged and not staging_degraded:
            hold_reason = "staging"
        elif obligation_pending:
            hold_reason = "obligation"
        if hold_reason is not None:
            self.pending_closes[position.position_key] = position
            self._uncommitted_deltas[position.position_key] = (
                self._uncommitted_deltas.get(position.position_key, 0.0)
                + close_delta
            )
            self._balance_trusted = False
            if hold_reason == "journal":
                logger.critical(
                    "me inverse short oos2 v2 close RETAINED (recovery record "
                    "not durable — staging withheld, terminal UPDATE "
                    "withheld, entries refused, both halves retried): "
                    "key=%s reason=%s net=%.4f",
                    position.position_key[:48], reason, net_pnl,
                )
            elif hold_reason == "staging":
                logger.warning(
                    "me inverse short oos2 v2 close UPDATE DEFERRED (close-leg/outbox "
                    "staging NOT confirmed — position NOT fully saved; snapshot "
                    "retained for stage-before-update retry, a restart replays "
                    "the durable recovery record written before the staging): "
                    "key=%s reason=%s net=%.4f durability_risk=True",
                    position.position_key[:48], reason, net_pnl,
                )
            else:
                logger.warning(
                    "me inverse short oos2 v2 close UPDATE DEFERRED (observed "
                    "funding obligation not durable yet — the terminal UPDATE "
                    "is withheld so a CLOSED row can never freeze an unsettled "
                    "period as charged=0 while the rate lives outside "
                    "PostgreSQL): key=%s reason=%s net=%.4f",
                    position.position_key[:48], reason, net_pnl,
                )
        if must_journal:
            # Round 8 (P1, Codex r4587604973) + round 9 (P1, Codex
            # r4590138816): the recovery record was already written
            # DURABLE-BEFORE-STAGE above.  This second, idempotent write
            # only refreshes the ``staged`` hint now that the outbox
            # transaction has committed — everything the record carries was
            # durable long before the staging could create a terminal
            # snapshot, which is the invariant this ordering guarantees.
            self._retain_protective_close(
                position, terminal_leg, owed_partial_legs, close_delta,
            )
        if hold_reason is None:
            try:
                self.store.update_position(position)
                terminal_applied = True
            except Exception:
                verdict = self._confirmed_close(position)
                if verdict is True:
                    # AMBIGUOUS COMMIT (review P2): PostgreSQL APPLIED the
                    # terminal UPDATE but the acknowledgement was lost.  Settle
                    # the local state exactly like a confirmed commit: NO
                    # uncommitted close delta (the store ledger already carries
                    # this PnL — booking it again would double-count at the
                    # next reconcile_balance()) and NO pending close (nothing
                    # is left to replay).
                    terminal_applied = True
                    logger.warning(
                        "me inverse short oos2 v2 terminal close CONFIRMED applied "
                        "despite a lost acknowledgement (no uncommitted close "
                        "delta booked): key=%s reason=%s net=%.4f",
                        position.position_key[:48], reason, net_pnl,
                    )
                elif verdict is False:
                    # PROVEN ABSENT (round 6, P1): read-back succeeded and the
                    # row provably does NOT carry this close — the delta is
                    # SAFE to add on reconciliation and the pending close
                    # stays a recovery obligation (replayed by flush until
                    # PostgreSQL accepts it).  Entries stay refused while the
                    # write is unresolved (rule 3), but no quarantine is
                    # needed: the outcome is KNOWN.
                    self.pending_closes[position.position_key] = position
                    self._uncommitted_deltas[position.position_key] = (
                        self._uncommitted_deltas.get(position.position_key, 0.0)
                        + close_delta
                    )
                    self._balance_trusted = False
                    logger.exception(
                        "me inverse short oos2 v2 close persistence failed (write "
                        "PROVEN not applied by read-back); terminal snapshot "
                        "retained for replay and new entries blocked until the "
                        "close commits (outbox staged=%s): key=%s reason=%s "
                        "net=%.4f",
                        staged, position.position_key[:48], reason,
                        net_pnl,
                    )
                else:
                    # AMBIGUOUS (round 6, P1 rule 1): the read-back itself
                    # was unavailable — PostgreSQL may have APPLIED this
                    # close with a lost acknowledgement.  The pending close
                    # and local delta are kept, but the whole key is
                    # QUARANTINED: reconcile never adds its delta while the
                    # outcome is unknown (rule 5: a confirmed COMMIT is
                    # never counted twice), accounting_consistent stays
                    # False (rule 2) and entries stay refused (rule 3) until
                    # a durable read-back classifies the write as CONFIRMED
                    # or PROVEN_ABSENT — an unknown outcome is NEVER treated
                    # as proven absent.
                    self.pending_closes[position.position_key] = position
                    self._uncommitted_deltas[position.position_key] = (
                        self._uncommitted_deltas.get(position.position_key, 0.0)
                        + close_delta
                    )
                    self._balance_trusted = False
                    self._ambiguous_keys.add(position.position_key)
                    logger.exception(
                        "me inverse short oos2 v2 close persistence AMBIGUOUS "
                        "(write outcome UNKNOWN — read-back unavailable; "
                        "delta QUARANTINED, accounting untrusted, entries "
                        "refused until a durable read-back classifies it; "
                        "outbox staged=%s): key=%s reason=%s net=%.4f",
                        staged, position.position_key[:48], reason,
                        net_pnl,
                    )
        if terminal_applied:
            # The gate above guarantees this only runs when staging was
            # confirmed (or the documented degraded mode): the staging
            # obligations can be retired together with the accounting ones.
            # The row now carries the FULL terminal accounting (cumulative
            # legs + funding + close facts): local and store agree for this
            # key — every local delta (funding AND leg components) settles.
            self._uncommitted_deltas.pop(position.position_key, None)
            self._leg_deltas.pop(position.position_key, None)
            # The terminal write also commits any DIRTY funding snapshot
            # (funding_paid rides along in the same row update).
            self._dirty_funding.pop(position.position_key, None)
            # ... and resolves any earlier AMBIGUOUS outcome for this key:
            # the durable row is now provably this snapshot.
            self._ambiguous_keys.discard(position.position_key)
            # Any DIRTY partial legs of this key are retried against the
            # now-committed row: their accounting effects are already inside
            # the terminal write, so only the missing LEG ROWS are inserted
            # (idempotent on (position_key, leg_seq)) — the leg ledger can
            # never lag the position flip.
            if position.position_key in self._dirty_legs:
                self._retry_dirty_legs()
            self._unstaged_closes.discard(position.position_key)
            self._staging_unavailable.discard(position.position_key)
            self._terminal_legs.pop(position.position_key, None)
            if staged:
                try:
                    self.store.clear_pending_close(position.position_key)
                except Exception:
                    # A lingering outbox row replays the IDENTICAL snapshot on
                    # the next restart — idempotent, never changes the numbers.
                    logger.debug(
                        "me inverse short oos2 v2 close outbox clear failed "
                        "(idempotent replay active): key=%s",
                        position.position_key[:48],
                        exc_info=True,
                    )
            # Round 9 (P1, Codex r4590138816): every protective close now
            # has a recovery record, so retire it as soon as the close is
            # provably complete instead of waiting for the next cycle's
            # flush — otherwise a fault-free run would leave a transient
            # record behind on disk.  ``_sweep_journal`` still refuses to
            # delete while an obligation, a pending close or an unstaged
            # snapshot remains for this key.
            self._sweep_journal()

        logger.info(
            "me inverse short oos2 v2 exit: symbol=%s reason=%s ref=%.6f fill=%.6f "
            "qty=%.12g gross=%.4f fees=%.4f slip=%.4f funding=%.4f net=%.4f "
            "legs=%s remaining=0",
            position.symbol, reason, exit_reference_price, fill,
            qty, gross_total, position.entry_fee + exit_fee_total,
            slippage_total, position.funding_paid, net_pnl,
            position.executed_stages,
        )
        return position

    # ------------------------------------------------------------------
    # Durable close persistence (P1) + accounting reconciliation (P2)
    # ------------------------------------------------------------------
    def _resolve_ambiguous_writes(self) -> None:
        """Classify every AMBIGUOUS write outcome by durable read-back (P1).

        Runs every cycle at the top of ``flush_pending_closes`` (the first
        step of every exit cycle) — BEFORE reconciliation, so a stale
        quarantine never outlives the read-back that classifies it.

        Per key, the source owning the unconfirmed write decides the
        read-back:

        * a pending terminal close  -> ``_confirmed_close`` — position row
          facts PLUS the terminal leg, the owed partial legs and the
          close-outbox row (rule 9: terminal confirmation covers every
          half of the operation);
        * a dirty funding snapshot  -> ``_confirmed_funding``;
        * dirty partial legs        -> per-leg ``_leg_row_state``.

        Three outcomes, never conflated:

        * **CONFIRMED** — durable state provably carries the write: every
          local marker and delta for the key retires (rule 5: a confirmed
          COMMIT is never counted twice);
        * **PROVEN_ABSENT** — the read-back succeeded and the write is
          genuinely missing: the quarantine lifts (the retained delta is
          safe to add) while the pending close / dirty snapshot stays a
          recovery obligation (rule 6);
        * **still unknown** — the key STAYS quarantined: delta not added,
          accounting untrusted, entries refused (rules 1–3).
        """
        for key in list(self._ambiguous_keys):
            try:
                if key in self.pending_closes:
                    snapshot = self.pending_closes[key]
                    verdict = self._confirmed_close(snapshot)
                    if verdict is True:
                        # CONFIRMED APPLIED — converge exactly like a
                        # committed flush (same retirement order).
                        self.pending_closes.pop(key, None)
                        self._uncommitted_deltas.pop(key, None)
                        self._leg_deltas.pop(key, None)
                        self._dirty_funding.pop(key, None)
                        if key in self._dirty_legs:
                            self._retry_dirty_legs()
                        self._unstaged_closes.discard(key)
                        self._staging_unavailable.discard(key)
                        self._terminal_legs.pop(key, None)
                        self._ambiguous_keys.discard(key)
                        try:
                            self.store.clear_pending_close(key)
                        except Exception:  # idempotent outbox replay
                            logger.debug(
                                "me inverse short oos2 v2 outbox clear failed "
                                "after ambiguous-close resolution: key=%s",
                                key[:48], exc_info=True,
                            )
                        logger.warning(
                            "me inverse short oos2 v2 AMBIGUOUS close resolved "
                            "CONFIRMED by durable read-back (delta retired, "
                            "nothing double-counted): key=%s reason=%s "
                            "net=%.4f",
                            key[:48], snapshot.exit_reason, snapshot.net_pnl,
                        )
                    elif verdict is False:
                        # PROVEN ABSENT — lift the quarantine: the retained
                        # delta is safe, the close stays owed for replay.
                        self._ambiguous_keys.discard(key)
                        self._balance_trusted = False
                        logger.warning(
                            "me inverse short oos2 v2 AMBIGUOUS close resolved "
                            "PROVEN ABSENT by durable read-back (delta "
                            "reconcilable, close replay retained): key=%s",
                            key[:48],
                        )
                    continue
                if key in self._dirty_funding:
                    snapshot = self._dirty_funding[key]
                    confirmed = self._confirmed_funding(snapshot)
                    if confirmed is not None and (
                        confirmed[0] == snapshot.funding_paid
                        and confirmed[1] == snapshot.funding_periods_charged
                    ):
                        self._uncommitted_deltas.pop(key, None)
                        self._leg_deltas.pop(key, None)
                        self._dirty_funding.pop(key, None)
                        self._ambiguous_keys.discard(key)
                        logger.warning(
                            "me inverse short oos2 v2 AMBIGUOUS funding write "
                            "resolved CONFIRMED by durable read-back (delta "
                            "retired): key=%s funding_paid=%.6f",
                            key[:48], snapshot.funding_paid,
                        )
                    elif confirmed is not None:
                        self._ambiguous_keys.discard(key)
                        self._balance_trusted = False
                        logger.warning(
                            "me inverse short oos2 v2 AMBIGUOUS funding write "
                            "resolved PROVEN ABSENT by durable read-back "
                            "(dirty snapshot retained): key=%s",
                            key[:48],
                        )
                    continue
                if key in self._dirty_legs:
                    legs = list(self._dirty_legs[key])
                    unknown = False
                    confirmed_seqs: set[int] = set()
                    for leg in legs:
                        state = self._leg_row_state(leg)
                        if state is None:
                            unknown = True
                            break
                        if state:
                            confirmed_seqs.add(leg.leg_seq)
                    if unknown:
                        continue  # stays quarantined (rule 1)
                    if legs and len(confirmed_seqs) == len(legs):
                        # Every owed leg is durable — full retirement.
                        self._dirty_legs.pop(key, None)
                        self._leg_deltas.pop(key, None)
                        self._uncommitted_deltas.pop(key, None)
                        self._dirty_funding.pop(key, None)
                        self._ambiguous_keys.discard(key)
                        logger.warning(
                            "me inverse short oos2 v2 AMBIGUOUS leg writes "
                            "resolved CONFIRMED by durable read-back: key=%s "
                            "legs=%s",
                            key[:48], sorted(confirmed_seqs),
                        )
                        continue
                    # All outcomes are KNOWN now (no None above).
                    if confirmed_seqs:
                        # Mixed: retire the durable legs from the owed list
                        # and take their contribution back out of the local
                        # deltas (the ledger already carries them).
                        remaining = [
                            leg for leg in legs
                            if leg.leg_seq not in confirmed_seqs
                        ]
                        if remaining:
                            self._dirty_legs[key] = remaining
                        else:  # pragma: no cover - guarded above
                            self._dirty_legs.pop(key, None)
                        for leg in legs:
                            if leg.leg_seq in confirmed_seqs:
                                carried = leg.net_pnl + leg.entry_cost_share
                                if key in self._uncommitted_deltas:
                                    self._uncommitted_deltas[key] -= carried
                                if key in self._leg_deltas:
                                    self._leg_deltas[key] -= carried
                        logger.warning(
                            "me inverse short oos2 v2 AMBIGUOUS leg writes "
                            "resolved PARTIALLY CONFIRMED (durable legs "
                            "retired, absent legs stay owed): key=%s "
                            "confirmed=%s still_owed=%s",
                            key[:48], sorted(confirmed_seqs),
                            [leg.exit_reason for leg in remaining],
                        )
                    else:
                        logger.warning(
                            "me inverse short oos2 v2 AMBIGUOUS leg writes "
                            "resolved PROVEN ABSENT by durable read-back "
                            "(legs retained for replay): key=%s",
                            key[:48],
                        )
                    # Every leg's outcome is classified: lift the quarantine
                    # (the remaining delta covers only proven-absent legs).
                    self._ambiguous_keys.discard(key)
                    self._balance_trusted = False
                    continue
                # Quarantined with no owning source: if no delta remains
                # there is nothing to protect — drop the quarantine loudly
                # instead of blocking entries forever (defence in depth).
                if key not in self._uncommitted_deltas:
                    logger.error(
                        "me inverse short oos2 v2 orphan AMBIGUOUS key with no "
                        "delta/markers dropped (nothing left to protect): "
                        "key=%s",
                        key[:48],
                    )
                    self._ambiguous_keys.discard(key)
                else:
                    logger.error(
                        "me inverse short oos2 v2 AMBIGUOUS key has a delta but "
                        "no pending close / dirty funding / dirty legs — "
                        "stays quarantined (fail closed, manual "
                        "investigation required): key=%s delta=%+.6f",
                        key[:48], self._uncommitted_deltas.get(key, 0.0),
                    )
            except Exception:
                logger.warning(
                    "me inverse short oos2 v2 ambiguous-write classification "
                    "attempt failed (key stays AMBIGUOUS): key=%s",
                    key[:48], exc_info=True,
                )

    def flush_pending_closes(self) -> int:
        """Persist retained terminal closes with their ORIGINAL facts.

        Runs every cycle (and at recovery, before any exit evaluation).  The
        retained snapshot object — position_key, closed_at, exit_reason,
        exit_price, PnL and funding — is replayed unchanged, so a retry can
        never alter the exit record or book realized PnL twice.  A position
        with a pending close is NOT in ``open_positions``, so STOP/TP/TIMEOUT
        can never re-evaluate it.

        P1 ordering: for every UNSTAGED snapshot the outbox staging is
        retried FIRST and the terminal UPDATE is only attempted once staging
        committed (or the outbox table is absent — documented degraded mode).
        P2: owed balance-recovery markers are retried after the flush and
        are NEVER discarded on a failed read.
        """
        flushed = 0
        # Round 8 (P1, Codex r4587604965): a journal replay whose position
        # read was UNAVAILABLE is retried here every cycle until PostgreSQL
        # answers — the record is never deleted in the meantime and the
        # restored obligation/close keep entries refused.
        # Round 10 (P1, Codex r4597065733): the retry is deliberately driven
        # by the RECOVERY GATE and not only by ``_journal_unresolved`` —
        # "the journal could not be read" is precisely the state that leaves
        # ``_journal_unresolved`` empty, which is what made the original
        # defect invisible.  The retry re-reads the actual files (one attempt
        # per cycle, never a busy loop, never blocking) until a clean read
        # restores every frozen fact and opens the gate.
        if self._journal_unresolved or self._journal_read_blocked:
            self._replay_journal()
        # Round 8 (P1, Codex r4587604973): a durable-before-stage journal
        # write that failed is retried here, so a transient filesystem
        # outage never leaves the key blocked for good.
        self._retry_journal_writes()
        # Round 6 (P1): classify AMBIGUOUS write outcomes by durable
        # read-back BEFORE anything else — a stale quarantine is released
        # (or retired) as soon as PostgreSQL can be asked, and an
        # unresolved one keeps accounting untrusted for the whole cycle.
        self._resolve_ambiguous_writes()
        # Round 7 (P1): retry every retained OBSERVED funding rate against
        # the store FIRST — a rate that reaches PostgreSQL here releases its
        # own hold in the SAME cycle, so a retained protective close never
        # waits an extra cycle for its own retry.
        self._retry_pending_obligations()
        for position_key, snapshot in list(self.pending_closes.items()):
            # Round 7 (P2, Codex r4584484952): a snapshot superseded by a
            # NEWER confirmed CLOSED row (funding settled after it was
            # staged, outbox clear failed) is RETIRED instead of replayed
            # forever against the monotone migration 089 guard.
            if self._retire_superseded_close(snapshot, source="flush"):
                continue
            if (
                position_key in self._journal_failed
                and position_key in self._pending_obligations
            ):
                # Round 8 (P1, Codex r4587604973): the observed obligation is
                # durable NOWHERE (PostgreSQL refused it AND the local
                # journal write failed).  A durable terminal snapshot may
                # never be created without its funding recovery requirement,
                # so the outbox is NOT staged either — the key stays in
                # ``_unstaged_closes`` (entries refused) while both halves
                # are retried.
                logger.error(
                    "me inverse short oos2 v2 flush withholding the outbox "
                    "staging: the observed funding obligation is durable "
                    "nowhere (journal write failed), so a terminal snapshot "
                    "may not be created yet: key=%s",
                    position_key[:48],
                )
                continue
            # -- P1: stage-before-update retry for unstaged snapshots ----
            if position_key in self._unstaged_closes:
                if position_key not in self._staging_unavailable:
                    terminal_leg = self._terminal_legs.get(position_key)
                    if terminal_leg is None:
                        # The exact leg facts were never retained in-process
                        # (only reachable when staging NEVER succeeded in a
                        # prior process — the outbox row the snapshot came
                        # from already carried its leg row atomically).
                        logger.error(
                            "me inverse short oos2 v2 re-stage impossible: terminal "
                            "leg facts unavailable in-process (degraded mode, "
                            "documented): key=%s",
                            position_key[:48],
                        )
                        self._staging_unavailable.add(position_key)
                    else:
                        try:
                            # P1-2: the re-stage carries the owed DIRTY
                            # partial legs of this key too (same idempotent
                            # transaction) — the replay is byte-for-byte for
                            # the snapshot and exactly-once for every leg.
                            owed_partial_legs = [
                                leg for leg in
                                self._dirty_legs.get(position_key, ())
                                if not leg.is_terminal
                            ]
                            # Round 7 (P1): a restored protective close also
                            # replays the partial legs FROZEN in its journal
                            # record when the in-memory dirty set no longer
                            # carries them (restart).  Idempotent: a leg row
                            # already in the ledger is a no-op, and the leg
                            # ledger can therefore never lose a TP that the
                            # retained snapshot's accounting already books.
                            record = self._journal_records.get(position_key)
                            if record is not None and record.owed_partial_legs:
                                known = {leg.leg_seq for leg in owed_partial_legs}
                                owed_partial_legs.extend(
                                    InverseShortCloseLeg.from_dict(data)
                                    for data in record.owed_partial_legs
                                    if int(data.get("leg_seq", -1)) not in known
                                )
                            if bool(self.store.stage_close(
                                snapshot, terminal_leg,
                                partial_legs=owed_partial_legs,
                            )):
                                # P1 (Codex round 3): the staging confirmed
                                # ONLY its half of the operation — the key
                                # stays in _unstaged_closes (durability
                                # risk stays visible, req 3) until the
                                # terminal UPDATE below confirms too; the
                                # retirement happens in the committed
                                # block after BOTH halves.  The re-stage
                                # is idempotent, so a later cycle simply
                                # repeats it before retrying the UPDATE.
                                pass

                            else:
                                # Outbox/leg table absent (migration 088):
                                # staging can never succeed — fall through
                                # to the UPDATE.
                                self._staging_unavailable.add(position_key)
                                # Round 14: same documented degraded mode as
                                # in ``_close`` — remembered for the whole
                                # process so the retirement proof may skip
                                # the leg half that can never exist.
                                self._staging_degraded.add(position_key)
                        except Exception:
                            logger.warning(
                                "me inverse short oos2 v2 close staging retry failed; "
                                "terminal UPDATE deferred to a later cycle "
                                "(exact snapshot retained in-process; recovery "
                                "NOT yet guaranteed): key=%s",
                                position_key[:48],
                                exc_info=True,
                            )
                            continue
                # Degraded mode (no outbox table): the terminal UPDATE is the
                # only durability left — attempt it below.
            # Round 7 (P1, Codex r4584484945): a retained protective close
            # whose OBSERVED funding rate is NOT durable yet must never be
            # committed — the CLOSED row would freeze
            # ``funding_periods_charged = 0`` while the rate lives only in
            # process memory or the local journal.  The identical snapshot
            # is replayed unchanged once the obligation reaches PostgreSQL
            # (retried above every cycle); meanwhile the position stays out
            # of ``open_positions``, so the original STOP/TIMEOUT is never
            # recomputed and no new entry can be opened.
            if position_key in self._pending_obligations:
                logger.debug(
                    "me inverse short oos2 v2 close flush WITHHELD (observed "
                    "funding obligation not durable yet; identical terminal "
                    "snapshot retained): key=%s",
                    position_key[:48],
                )
                continue
            try:
                self.store.update_position(snapshot)
            except Exception:
                verdict = self._confirmed_close(snapshot)
                if verdict is True:
                    # AMBIGUOUS COMMIT (review P2): the replayed terminal
                    # UPDATE was applied although its acknowledgement was
                    # lost — converge exactly like a committed replay (the
                    # code below) instead of retaining a close the ledger
                    # already carries.
                    logger.warning(
                        "me inverse short oos2 v2 close flush CONFIRMED applied "
                        "despite a lost acknowledgement: key=%s reason=%s "
                        "net=%.4f",
                        position_key[:48], snapshot.exit_reason,
                        snapshot.net_pnl,
                    )
                elif verdict is False:
                    # PROVEN ABSENT (round 6, P1): read-back succeeded and
                    # the row does not carry this close — the retained delta
                    # is SAFE to reconcile (durable provably lacks it) and
                    # the snapshot stays a recovery obligation replayed on
                    # the next cycle.  No quarantine: the outcome is known.
                    self._balance_trusted = False
                    logger.warning(
                        "me inverse short oos2 v2 close flush failed (write "
                        "PROVEN not applied by read-back; terminal snapshot "
                        "retained for replay, new entries blocked while the "
                        "close is unresolved): key=%s reason=%s "
                        "closed_at=%s net=%.4f durability_risk=%s",
                        position_key[:48], snapshot.exit_reason,
                        snapshot.closed_at.isoformat() if snapshot.closed_at else None,
                        snapshot.net_pnl, position_key in self._unstaged_closes,
                        exc_info=True,
                    )
                    continue
                else:
                    # AMBIGUOUS (round 6, P1 rule 1): the read-back was
                    # unavailable — the replay MAY have committed with a
                    # lost acknowledgement.  The snapshot and delta stay
                    # retained, but the key is QUARANTINED: reconcile never
                    # adds its delta while unknown, accounting stays
                    # untrusted and entries stay refused until a durable
                    # read-back classifies it (never treated as absent).
                    self._balance_trusted = False
                    self._ambiguous_keys.add(position_key)
                    logger.warning(
                        "me inverse short oos2 v2 close flush AMBIGUOUS (write "
                        "outcome UNKNOWN — delta QUARANTINED, accounting "
                        "untrusted, entries refused until read-back): key=%s "
                        "reason=%s closed_at=%s net=%.4f",
                        position_key[:48], snapshot.exit_reason,
                        snapshot.closed_at.isoformat() if snapshot.closed_at else None,
                        snapshot.net_pnl,
                        exc_info=True,
                    )
                    continue
            # -- committed (or confirmed applied despite a lost ACK): the
            #    row now carries the exact terminal facts --
            self.pending_closes.pop(position_key, None)
            self._uncommitted_deltas.pop(position_key, None)
            self._leg_deltas.pop(position_key, None)
            # The replayed terminal snapshot includes the cumulative funding,
            # so any DIRTY funding marker for this key is now confirmed too.
            self._dirty_funding.pop(position_key, None)
            # ... and any earlier AMBIGUOUS outcome for this key is now
            # resolved by the durable row itself.
            self._ambiguous_keys.discard(position_key)
            # Dirty partial-leg ROWS of this key are retried against the now
            # committed row (their accounting already rode along with the
            # terminal write): the leg ledger can never lag the position flip.
            if position_key in self._dirty_legs:
                self._retry_dirty_legs()
            self._unstaged_closes.discard(position_key)
            self._staging_unavailable.discard(position_key)
            self._terminal_legs.pop(position_key, None)
            flushed += 1
            try:
                self.store.clear_pending_close(position_key)
            except Exception:
                # The outbox row (if any) survives: the next restart replays
                # the IDENTICAL snapshot — idempotent, numbers unchanged.
                logger.debug(
                    "me inverse short oos2 v2 close outbox clear failed (idempotent "
                    "replay active): key=%s",
                    position_key[:48],
                    exc_info=True,
                )
            logger.info(
                "me inverse short oos2 v2 close flushed: key=%s reason=%s closed_at=%s "
                "exit=%.6f net=%.4f",
                position_key[:48], snapshot.exit_reason,
                snapshot.closed_at.isoformat() if snapshot.closed_at else None,
                snapshot.exit_price or 0.0, snapshot.net_pnl,
            )
        # P2: owed balance recovery is retried until it SUCCEEDS; the
        # markers survive any failed read (entries stay refused meanwhile).
        self._retry_balance_recovery()
        if self._unstaged_closes:
            logger.error(
                "me inverse short oos2 v2 UNRESOLVED close durability risk: %d terminal "
                "snapshot(s) not durably staged (outbox write never committed). "
                "Recovery is NOT guaranteed if the process terminates before a "
                "durable write succeeds; new entries are refused (fail closed): "
                "keys=%s",
                len(self._unstaged_closes), self.unstaged_close_keys,
            )
        # Round 7 (P1): retire journal records whose close AND observed
        # obligation are both durable — a record is deleted only when
        # nothing is left to replay, so an unresolved protective close can
        # never lose its local copy.
        self._sweep_journal()
        return flushed

    # ------------------------------------------------------------------
    # Round 7 (P1, Codex r4584484945): retained protective closes
    # ------------------------------------------------------------------
    def _retain_protective_close(
        self,
        position: InverseShortPosition,
        terminal_leg: InverseShortCloseLeg,
        owed_partial_legs: list[InverseShortCloseLeg],
        accounting_delta: float,
        *,
        staged: bool | None = None,
    ) -> bool:
        """Freeze one protective close into the OOS-2 local durable journal.

        Every fact Codex listed for ``PENDING_PROTECTIVE_CLOSE`` is captured
        verbatim from the ALREADY-COMPUTED close: ``position_key``,
        ``exit_reason``, ``triggered_at`` (the frozen ``closed_at`` of the
        original STOP/TIMEOUT — never re-derived), reference/fill price,
        quantity, the executed partial legs, fees/slippage (inside the
        snapshot), the observed funding rate + periods (inside the
        obligation), the accounting delta and the recovery ids.

        Returns ``True`` only when the record is durably on disk (payload
        ``fsync`` + directory entry confirmed).  A failed write NEVER raises
        into the exit path — an exit is never lost to the journal — but the
        caller must treat ``False`` as "the durable-before-stage contract is
        NOT satisfied": the key is flagged ``_journal_failed``,
        ``durability_risk`` stays True, entries stay refused and the
        terminal snapshot is NOT staged (round 8, Codex r4587604973), so a
        durable terminal snapshot can never exist without its observed
        funding obligation.  The write itself is retried every cycle by
        ``_retry_journal_writes()``.
        """
        key = position.position_key
        obligation = self._pending_obligations.get(key)
        record = PendingProtectiveClose(
            position_key=key,
            exit_reason=position.exit_reason,
            triggered_at=(
                position.closed_at.isoformat() if position.closed_at else None
            ),
            reference_price=float(terminal_leg.reference_price),
            fill_price=float(terminal_leg.fill_price),
            quantity=float(terminal_leg.quantity),
            snapshot=position.to_dict(),
            terminal_leg=terminal_leg.to_dict(),
            owed_partial_legs=[leg.to_dict() for leg in owed_partial_legs],
            obligation=obligation.to_dict() if obligation is not None else None,
            accounting_delta=float(accounting_delta),
            recovery_ids={
                "position_key": key,
                "event_key": position.event_key,
                "obligation_key": (
                    obligation.obligation_key if obligation is not None else None
                ),
            },
            written_at=self._clock().isoformat(),
            # Round 8: the durable-before-stage call writes BEFORE the
            # outbox transaction runs, so it must not claim ``staged`` from
            # the (still empty) ``_unstaged_closes`` proxy — the caller
            # passes ``staged=False`` there and the post-stage refresh
            # corrects it to the real outbox state.
            staged=(
                staged if staged is not None
                else key not in self._unstaged_closes
            ),
        )
        self._journal_records[key] = record
        # Round 12: a freshly retained record is built from an already
        # parsed, in-memory snapshot, so its prepare phase is complete by
        # construction — it is eligible for retirement once the close and
        # the rate are durably confirmed.
        self._journal_snapshots[key] = position
        self._journal_restore_ok.add(key)
        self._journal_restore_failed.discard(key)
        try:
            self.journal.write(record)
        except Exception:
            self._journal_failed.add(key)
            logger.critical(
                "me inverse short oos2 v2 pending protective close JOURNAL WRITE "
                "FAILED — the frozen exit facts and the observed funding rate "
                "now exist ONLY in process memory (an IMPOSSIBLE guarantee, "
                "reported as durability_risk with new entries refused and "
                "with the terminal snapshot NOT staged): key=%s",
                key[:48], exc_info=True,
            )
            return False
        self._journal_failed.discard(key)
        logger.warning(
            "me inverse short oos2 v2 pending protective close JOURNALED "
            "(atomic local copy of the frozen exit facts + observed rate): "
            "key=%s reason=%s staged=%s obligation=%s",
            key[:48], position.exit_reason, record.staged,
            (obligation.obligation_key[:48] if obligation is not None else None),
        )
        return True

    def _retry_pending_obligations(self) -> int:
        """Re-save every retained OBSERVED rate that PostgreSQL refused.

        Runs at the top of every flush (round 7, P1).  A success retires
        the in-memory copy — the store row becomes the single durable
        source, settleable by ``_retry_funding_obligations()`` — and
        releases that key's protective-close hold in the SAME cycle.  A
        failure changes nothing: the IDENTICAL obligation is retried next
        cycle and new entries stay refused the whole time.
        """
        saved = 0
        for key, obligation in list(self._pending_obligations.items()):
            try:
                outcome = self.store.save_funding_obligation(obligation)
            except Exception:
                logger.debug(
                    "me inverse short oos2 v2 retained funding obligation retry "
                    "FAILED (still retained, retried next cycle): key=%s",
                    key[:48], exc_info=True,
                )
                continue
            if outcome == "SAVED":
                self._pending_obligations.pop(key, None)
                self._funding_obligation_degraded.discard(key)
                saved += 1
                logger.warning(
                    "me inverse short oos2 v2 retained funding obligation "
                    "PERSISTED (protective close released for flush): key=%s "
                    "rate=%.6f%% due=%d",
                    key[:48], obligation.observed_rate_percent,
                    obligation.periods_due,
                )
            elif outcome == "ABSENT":
                # Documented degraded mode (migration 089): the hold is
                # released exactly like the original ABSENT path, and the
                # missing-table condition is reported every cycle.
                self._pending_obligations.pop(key, None)
                self._funding_obligation_degraded.add(key)
                logger.error(
                    "me inverse short oos2 v2 retained funding obligation TABLE "
                    "ABSENT while retrying (migration 089): observed rate "
                    "kept reported as degraded, hold released: key=%s",
                    key[:48],
                )
            else:
                raise RuntimeError(
                    f"UNEXPECTED_FUNDING_OBLIGATION_OUTCOME:{outcome}",
                )
        return saved

    def _replay_journal(self) -> None:
        """Replay every durable protective-close record (boot, OOS-2 only).

        Called once after ``_load_open_positions()``: the close-outbox half
        (when PostgreSQL accepted the staging) is already resumed there, so
        this pass only fills in the halves an outbox row can NEVER carry —
        the OBSERVED funding obligation and the frozen terminal-leg facts —
        plus the whole close when no outbox row exists at all (staging
        failed before the crash).

        Round 10 (P1, Codex r4597065733): the read verdict is THREE-state.
        A journal that could not be read never becomes "empty" here — it
        closes the whole-contour recovery gate (``_journal_read_blocked``),
        which keeps ``durability_risk`` True, ``accounting_consistent``
        False, new entries refused and exit evaluation suspended until a
        later cycle re-reads the files cleanly.  Records that DID load are
        still restored (replaying a healthy record is always safe), but the
        gate only opens on a read with no failure at all **and** a complete
        replay.  Nothing on disk is ever deleted or rewritten by this path.
        """
        result = self.journal.read_checked()
        blocked = result.status == JOURNAL_READ_FAILED
        failure = result.reason
        if blocked:
            logger.critical(
                "me inverse short oos2 v2 recovery journal READ FAILED — "
                "fail-closed recovery gate engaged (durability risk "
                "unresolved, accounting unconfirmed, entries refused, exit "
                "evaluation suspended; %d healthy record(s) still replayed): %s",
                len(result.records), result.reason,
            )
        for key, record in result.records.items():
            try:
                self._restore_protective_close(record)
            except JournalRestoreError as exc:
                # Round 12 (P2): PREPARE failed — nothing in engine state
                # was touched, so nothing has to be undone.  The record
                # stays the only durable copy of the frozen STOP: the gate
                # shuts, the key becomes an explicit unresolved recovery
                # obligation (fail closed, retried every cycle) and the file
                # is never retired.
                blocked = True
                failure = exc.diagnostic
                self._journal_restore_failed.add(key)
                self._journal_unresolved.add(key)
                logger.error(
                    "me inverse short oos2 v2 journal replay PREPARE FAILED "
                    "(no state touched; record KEPT, retried every cycle, "
                    "durability risk unresolved, entries refused, exit "
                    "evaluation suspended): key=%s stage=%s error=%s",
                    key[:48], exc.stage, type(exc.cause).__name__,
                    exc_info=True,
                )
            except Exception as exc:
                # APPLY failed after a successful prepare — the rollback in
                # _restore_protective_close restored the in-memory state and
                # flagged the key unresolved, so the recovery is unfinished
                # in exactly the same explicit way.
                blocked = True
                failure = (
                    f"{key[:48]}: {JOURNAL_SNAPSHOT_RESTORE_FAILED} "
                    f"(stage=apply, error={type(exc).__name__})"
                )
                self._journal_restore_failed.add(key)
                self._journal_unresolved.add(key)
                logger.error(
                    "me inverse short oos2 v2 pending protective close replay "
                    "FAILED (state rolled back, record kept, retried next "
                    "cycle): key=%s error=%s",
                    key[:48], type(exc).__name__, exc_info=True,
                )
            else:
                self._journal_restore_failed.discard(key)
        self._journal_read_blocked = blocked
        self._journal_read_failure = failure if blocked else None

    def _classify_journal_row(
        self, key: str,
    ) -> tuple[str, InverseShortPosition | None]:
        """Round 8 (P1, Codex r4587604965): three-state read verdict.

        ``FOUND`` — the durable row exists and was read back.
        ``CONFIRMED_ABSENT`` — a SUCCESSFUL read chain proved there is no
            position row **and** no outbox row, no close leg and no funding
            obligation for this key: the journal record has nothing left
            to restore, so it may be retired.
        ``READ_UNAVAILABLE`` — the outcome is unknown: ``get_position()``
            raised, or it returned "absent" while durable obligations for
            the key still exist.  An unknown outcome is NEVER treated as
            proof of absence.
        """
        try:
            stored = self.store.get_position(key)
        except Exception:
            logger.error(
                "me inverse short oos2 v2 journal replay position READ "
                "UNAVAILABLE (outcome unknown — the record is kept, the "
                "frozen close and the observed rate are restored "
                "conservatively and entries stay refused): key=%s",
                key[:48], exc_info=True,
            )
            return JOURNAL_READ_UNAVAILABLE, None
        if stored is not None:
            return JOURNAL_READ_FOUND, stored
        # "absent" is only usable as PROOF when nothing else durable is
        # still owed by this key — an outbox row, a close leg or a funding
        # obligation all prove the close really happened.
        try:
            outbox = any(
                snapshot.position_key == key
                for snapshot in self.store.list_pending_closes()
            )
            legs = list(self.store.list_close_legs(key))
            obligation = self.store.get_funding_obligation(key)
        except Exception:
            logger.error(
                "me inverse short oos2 v2 journal replay proof-of-absence READ "
                "UNAVAILABLE (record kept, entries refused): key=%s",
                key[:48], exc_info=True,
            )
            return JOURNAL_READ_UNAVAILABLE, None
        if outbox or legs or obligation is not None:
            logger.error(
                "me inverse short oos2 v2 journal replay: no position row but "
                "durable obligations still exist (outbox=%s legs=%d "
                "obligation=%s) — NOT confirmed absent, record kept): key=%s",
                bool(outbox), len(legs), obligation is not None, key[:48],
            )
            return JOURNAL_READ_UNAVAILABLE, None
        return JOURNAL_READ_CONFIRMED_ABSENT, None

    def _prepare_protective_close(
        self, record: PendingProtectiveClose,
    ) -> tuple[
        InverseShortPosition,
        InverseShortFundingObligation | None,
        InverseShortCloseLeg | None,
        list[InverseShortCloseLeg],
    ]:
        """Round 12 PHASE A (P2, Codex r4598420146): parse, cross-validate,
        mutate NOTHING.

        Everything a replay must know about a record — the frozen nested
        snapshot, the terminal leg, every owed partial leg and the observed
        funding obligation — is deserialized and checked for agreement with
        the OUTER record here.  A failure raises
        :class:`JournalRestoreError` before a single engine container is
        touched, which is exactly what the reproduced defect needed: the
        obligation and the journal record used to be registered first and
        the snapshot deserialization raised afterwards, so the next flush
        saw "nothing pending" and retired the only durable copy of the
        STOP.

        No side effects at all: no engine state, no PostgreSQL write, no
        file deletion.  The diagnostic names the record, the failing stage
        and the exception type — never journal content.
        """
        key = record.position_key

        # -- the frozen nested snapshot -------------------------------------
        # Round 13 (P2, Codex r4599970100): the REQUIRED financial fields
        # are validated on the RAW payload BEFORE the permissive
        # deserializer runs.  from_dict() would silently default a dropped
        # ``net_pnl`` to 0.0 — the close would then be recovered, retired
        # and reported consistent as a zero-PnL trade while the terminal
        # leg kept ≈ -50.85.  A non-dict payload keeps the Round 12
        # ``stage=snapshot`` diagnostic untouched.
        if isinstance(record.snapshot, dict):
            try:
                require_frozen_financial_fields(
                    record.snapshot, _SNAPSHOT_FINANCIAL_FIELDS,
                )
            except SnapshotFinancialFieldError as exc:
                raise JournalRestoreError(
                    key, "snapshot_financial", exc, code=str(exc),
                ) from exc
        try:
            snapshot = InverseShortPosition.from_dict(record.snapshot)
        except Exception as exc:
            raise JournalRestoreError(key, "snapshot", exc) from exc

        # -- agreement between the outer record and its nested snapshot -----
        try:
            if snapshot.position_key != key:
                raise ValueError("SNAPSHOT_POSITION_KEY_MISMATCH")
            if snapshot.status != POSITION_STATUS_CLOSED:
                raise ValueError("SNAPSHOT_NOT_TERMINAL")
            if snapshot.exit_reason != record.exit_reason:
                raise ValueError("SNAPSHOT_EXIT_REASON_MISMATCH")
            if snapshot.closed_at is None:
                raise ValueError("SNAPSHOT_CLOSED_AT_MISSING")
            quantity = float(record.quantity)
            if not math.isfinite(quantity) or quantity <= 0.0:
                raise ValueError("RECORD_QUANTITY_INVALID")
            for field in ("reference_price", "fill_price"):
                value = float(getattr(record, field))
                if not math.isfinite(value) or value <= 0.0:
                    raise ValueError(f"RECORD_{field.upper()}_INVALID")
            if not math.isfinite(float(record.accounting_delta)):
                raise ValueError("RECORD_ACCOUNTING_DELTA_INVALID")
        except (TypeError, ValueError) as exc:
            raise JournalRestoreError(key, "snapshot_consistency", exc) from exc

        # -- the frozen terminal leg (mandatory for a protective close) -----
        if not record.terminal_leg:
            raise JournalRestoreError(
                key, "terminal_leg", ValueError("TERMINAL_LEG_MISSING"),
            )
        # Round 13: the leg's own financial half is part of the frozen
        # contract — a defaulted ``net_pnl``/``cumulative_realized_net``
        # would silently break every agreement check below.
        if isinstance(record.terminal_leg, dict):
            try:
                require_frozen_financial_fields(
                    record.terminal_leg, _LEG_FINANCIAL_FIELDS,
                    prefix="terminal_leg.",
                )
            except SnapshotFinancialFieldError as exc:
                raise JournalRestoreError(
                    key, "terminal_leg_financial", exc, code=str(exc),
                ) from exc
        try:
            terminal_leg = InverseShortCloseLeg.from_dict(record.terminal_leg)
        except Exception as exc:
            raise JournalRestoreError(key, "terminal_leg", exc) from exc
        try:
            if terminal_leg.position_key != key:
                raise ValueError("TERMINAL_LEG_POSITION_KEY_MISMATCH")
            if (
                terminal_leg.leg_seq != LEG_SEQ_TERMINAL
                or not terminal_leg.is_terminal
            ):
                raise ValueError("TERMINAL_LEG_NOT_TERMINAL")
            if terminal_leg.exit_reason != record.exit_reason:
                raise ValueError("TERMINAL_LEG_EXIT_REASON_MISMATCH")
            if abs(float(terminal_leg.quantity) - quantity) > 1e-9:
                raise ValueError("TERMINAL_LEG_QUANTITY_MISMATCH")
            if (
                abs(float(terminal_leg.fill_price) - float(record.fill_price))
                > 1e-9
            ):
                raise ValueError("TERMINAL_LEG_FILL_PRICE_MISMATCH")
            if (
                abs(
                    float(terminal_leg.reference_price)
                    - float(record.reference_price),
                )
                > 1e-9
            ):
                raise ValueError("TERMINAL_LEG_REFERENCE_PRICE_MISMATCH")
        except (TypeError, ValueError) as exc:
            raise JournalRestoreError(key, "terminal_leg_consistency", exc) from exc

        # -- Round 13 §3.3: financial agreement snapshot ↔ terminal leg -----
        # Only invariants the engine itself already establishes when it
        # freezes a terminal close (``engine._close()`` + the
        # ``realized_net_to_date``/allocation contracts of the model) — no
        # new PnL formula.  A snapshot that disagrees with its own frozen
        # components is rejected in Phase A, so a zeroed ``net_pnl`` can
        # never be applied and never reach the retirement proof.
        try:
            if snapshot.remaining_size != 0.0:
                raise SnapshotFinancialFieldError("remaining_size", "INVALID")
            if snapshot.exit_price is None or not _isclose(
                snapshot.exit_price, terminal_leg.fill_price,
            ):
                raise SnapshotFinancialFieldError("exit_price", "INVALID")
            if not _isclose(
                snapshot.realized_legs_net,
                terminal_leg.cumulative_realized_net,
            ):
                raise SnapshotFinancialFieldError(
                    "realized_legs_net", "INVALID",
                )
            if not _isclose(
                snapshot.funding_paid, terminal_leg.funding_paid_to_date,
            ):
                raise SnapshotFinancialFieldError("funding_paid", "INVALID")
            if not _isclose(
                snapshot.entry_cost_allocated,
                snapshot.entry_fee + snapshot.entry_slippage_cost,
            ):
                raise SnapshotFinancialFieldError(
                    "entry_cost_allocated", "INVALID",
                )
            if not _isclose(
                snapshot.net_pnl,
                snapshot.realized_legs_net
                - snapshot.entry_fee
                - snapshot.entry_slippage_cost
                - snapshot.funding_paid,
            ):
                raise SnapshotFinancialFieldError("net_pnl", "INVALID")
        except SnapshotFinancialFieldError as exc:
            raise JournalRestoreError(
                key, "snapshot_financial_consistency", exc, code=str(exc),
            ) from exc
        except (TypeError, ValueError) as exc:
            raise JournalRestoreError(
                key, "snapshot_financial_consistency", exc,
            ) from exc

        # -- the owed partial legs ------------------------------------------
        owed: list[InverseShortCloseLeg] = []
        seen: set[int] = set()
        for index, data in enumerate(record.owed_partial_legs):
            # Round 13: owed legs carry frozen money too (they are staged
            # from this payload) — validated before the permissive parser.
            if isinstance(data, dict):
                try:
                    require_frozen_financial_fields(
                        data, _LEG_FINANCIAL_FIELDS,
                        prefix=f"owed_partial_legs[{index}].",
                    )
                except SnapshotFinancialFieldError as exc:
                    raise JournalRestoreError(
                        key, f"owed_partial_legs[{index}]_financial", exc,
                        code=str(exc),
                    ) from exc
            try:
                leg = InverseShortCloseLeg.from_dict(data)
            except Exception as exc:
                raise JournalRestoreError(
                    key, f"owed_partial_legs[{index}]", exc,
                ) from exc
            try:
                if leg.position_key != key:
                    raise ValueError("PARTIAL_LEG_POSITION_KEY_MISMATCH")
                if leg.is_terminal or leg.leg_seq >= LEG_SEQ_TERMINAL:
                    raise ValueError("PARTIAL_LEG_NOT_PARTIAL")
                if leg.leg_seq in seen:
                    raise ValueError("PARTIAL_LEG_SEQ_DUPLICATE")
                seen.add(leg.leg_seq)
            except (TypeError, ValueError) as exc:
                raise JournalRestoreError(
                    key, f"owed_partial_legs[{index}]_consistency", exc,
                ) from exc
            owed.append(leg)

        # -- Round 14 (P2, Codex r4601316573): frozen financial ARITHMETIC
        #    The record may carry every required field and still not close:
        #    the reproduced defect replayed a terminal leg with
        #    ``net_pnl=12345.0`` (or a shifted ``gross_pnl``/``exit_fee``/
        #    ``exit_slippage``/``entry_cost_share``) because only field
        #    PRESENCE and two position-level identities were validated.
        #    Every identity below is one the engine itself computed when the
        #    record was frozen (``_close`` / ``_partial_close``) — no new
        #    trading formula, no settings-dependent fee recomputation, and
        #    never the payload in a log line: only the stable
        #    ``JOURNAL_FINANCIAL_INVARIANT_MISMATCH:<field>`` code.
        def _invariant(field: str) -> JournalRestoreError:
            code = f"JOURNAL_FINANCIAL_INVARIANT_MISMATCH:{field}"
            return JournalRestoreError(
                key, "financial_invariant", ValueError(code), code=code,
            )

        try:
            # (1) position net == gross - entry fee - exit fee - funding -
            #     slippage — bit-identical operand order to ``_close``.
            if not _isclose(
                snapshot.net_pnl,
                snapshot.gross_pnl
                - snapshot.entry_fee
                - snapshot.exit_fee
                - snapshot.funding_paid
                - snapshot.slippage_cost,
            ):
                raise _invariant("net_pnl")
            # (2) realized legs == gross - exit fee - (slippage - entry
            #     slippage) — the accumulated total vs its own components.
            if not _isclose(
                snapshot.realized_legs_net,
                snapshot.gross_pnl
                - snapshot.exit_fee
                - snapshot.slippage_cost
                + snapshot.entry_slippage_cost,
            ):
                raise _invariant("realized_legs_net")
            # (3) terminal leg: net == gross - exit fee - exit slippage -
            #     entry cost share (the ``_close`` terminal identity).
            if not _isclose(
                terminal_leg.net_pnl,
                terminal_leg.gross_pnl
                - terminal_leg.exit_fee
                - terminal_leg.exit_slippage
                - terminal_leg.entry_cost_share,
            ):
                raise _invariant("terminal_leg.net_pnl")
            # (4) the terminal leg consumed the WHOLE remainder.
            if not _isclose(terminal_leg.remaining_after, 0.0):
                raise _invariant("terminal_leg.remaining_after")
            # (5) every owed partial leg: the same identity, and the
            #     cumulative chain — each leg continues the previous total
            #     (bit-identical operand order to ``_partial_close``).
            cumulative = 0.0
            for index, leg in enumerate(owed):
                if not _isclose(
                    leg.net_pnl,
                    leg.gross_pnl
                    - leg.exit_fee
                    - leg.exit_slippage
                    - leg.entry_cost_share,
                ):
                    raise _invariant(
                        f"owed_partial_legs[{index}].net_pnl",
                    )
                if not _isclose(
                    leg.cumulative_realized_net,
                    cumulative
                    + (leg.gross_pnl - leg.exit_fee - leg.exit_slippage),
                ):
                    raise _invariant(
                        f"owed_partial_legs[{index}].cumulative_realized_net",
                    )
                cumulative = leg.cumulative_realized_net
            if owed and not _isclose(
                terminal_leg.cumulative_realized_net,
                cumulative
                + (
                    terminal_leg.gross_pnl
                    - terminal_leg.exit_fee
                    - terminal_leg.exit_slippage
                ),
            ):
                raise _invariant("terminal_leg.cumulative_realized_net")
            # (6) aggregates — ONLY while the record carries every partial
            #     leg: a COMMITTED partial leg's facts are not frozen in
            #     this record (its durable row is the single source), so an
            #     equality against the position totals would be a guess.
            #     With all legs known the position totals ARE their sum.
            committed_partial = (
                (snapshot.tp1_executed and 1 not in seen)
                or (snapshot.tp2_executed and 2 not in seen)
            )
            if not committed_partial:
                legs_all = [*owed, terminal_leg]
                if not _isclose(
                    snapshot.gross_pnl,
                    sum(leg.gross_pnl for leg in legs_all),
                ):
                    raise _invariant("gross_pnl")
                if not _isclose(
                    snapshot.exit_fee,
                    sum(leg.exit_fee for leg in legs_all),
                ):
                    raise _invariant("exit_fee")
                if not _isclose(
                    snapshot.slippage_cost,
                    snapshot.entry_slippage_cost
                    + sum(leg.exit_slippage for leg in legs_all),
                ):
                    raise _invariant("slippage")
                if not _isclose(
                    snapshot.realized_legs_net,
                    sum(
                        leg.gross_pnl - leg.exit_fee - leg.exit_slippage
                        for leg in legs_all
                    ),
                ):
                    raise _invariant("realized_legs_net")
                if not _isclose(
                    snapshot.entry_cost_allocated,
                    sum(leg.entry_cost_share for leg in legs_all),
                ):
                    raise _invariant("entry_cost_share")
                if not _isclose(
                    snapshot.position_size,
                    sum(leg.quantity for leg in legs_all),
                ):
                    raise _invariant("position_size")
        except JournalRestoreError:
            raise
        except (TypeError, ValueError) as exc:
            raise JournalRestoreError(
                key, "financial_invariant", exc,
            ) from exc

        # -- the observed funding obligation ---------------------------------
        obligation: InverseShortFundingObligation | None = None
        if record.obligation is not None:
            try:
                obligation = InverseShortFundingObligation.from_dict(
                    record.obligation,
                )
            except Exception as exc:
                raise JournalRestoreError(
                    key, "funding_obligation", exc,
                ) from exc
            try:
                if obligation.position_key != key:
                    raise ValueError("OBLIGATION_POSITION_KEY_MISMATCH")
                if int(obligation.periods_due) < 0:
                    raise ValueError("OBLIGATION_PERIODS_DUE_INVALID")
            except (TypeError, ValueError) as exc:
                raise JournalRestoreError(
                    key, "funding_obligation_consistency", exc,
                ) from exc

        return snapshot, obligation, terminal_leg, owed

    def _forget_journal_record(self, key: str) -> None:
        """Drop every in-memory trace of a RETIRED journal record."""
        self._journal_records.pop(key, None)
        self._journal_failed.discard(key)
        self._journal_snapshots.pop(key, None)
        self._journal_restore_ok.discard(key)
        self._journal_restore_failed.discard(key)
        self._journal_retirement_proven.discard(key)

    def _restore_protective_close(self, record: PendingProtectiveClose) -> None:
        """Round 12 PHASE B — apply a record that phase A fully prepared.

        Phase A has already parsed and cross-validated every nested
        recovery fact, so this method only mutates engine state.  The
        mutations are captured and rolled back if any of them fails, and
        the caller turns the failure into an explicit unresolved recovery
        obligation — a partially restored state can therefore never LOOK
        like a finished recovery.
        """
        key = record.position_key
        # The row classification is READ-ONLY and comes first: a record
        # whose position is provably GONE has nothing left to restore, so it
        # is retired through the confirmed-absent proof (Round 8) without
        # any further parsing.  Every record that DOES carry something to
        # restore must pass phase A before a single byte of engine state is
        # touched — that ordering is what makes the restore atomic.
        verdict, stored = self._classify_journal_row(key)
        if verdict == JOURNAL_READ_CONFIRMED_ABSENT:
            # CONFIRMED_ABSENT — the ONLY state that may retire a record
            # without a close to confirm: a successful read chain proved
            # there is no position row, no outbox, no leg and no obligation
            # left, so there is no recovery obligation to lose.
            logger.warning(
                "me inverse short oos2 v2 pending protective close journal "
                "record ORPHANED (a successful read chain proved no "
                "position row, no outbox, no leg and no obligation): key=%s",
                key[:48],
            )
            self.journal.delete(key)
            self._forget_journal_record(key)
            self._journal_unresolved.discard(key)
            return

        # ---- Phase A: prepare (no side effects whatsoever) ---------------
        snapshot, obligation, terminal_leg, owed = (
            self._prepare_protective_close(record)
        )

        if verdict == JOURNAL_READ_UNAVAILABLE:
            # Round 8 (P1, Codex r4587604965): an UNAVAILABLE read is never
            # "proof of absence".  Nothing is deleted: the frozen
            # STOP/TIMEOUT facts, the observed funding and the pending
            # recovery obligation are restored conservatively, the position
            # stays out of the exit algorithm, entries stay refused and the
            # read is retried every cycle until PostgreSQL answers.
            self._journal_unresolved.add(key)
            logger.error(
                "me inverse short oos2 v2 journal replay READ UNAVAILABLE — "
                "the record is KEPT (never deleted), the frozen close and "
                "the observed funding obligation are restored "
                "conservatively and new entries stay refused until a "
                "read-back classifies the row): key=%s",
                key[:48],
            )
            stored = None

        # ---- Phase B: apply, with rollback -------------------------------
        unset = object()
        prior = (
            self._pending_obligations.get(key, unset),
            self._journal_records.get(key, unset),
            self.pending_closes.get(key, unset),
            self._uncommitted_deltas.get(key, unset),
            self._journal_snapshots.get(key, unset),
            self._terminal_legs.get(key, unset),
            self.open_positions.get(key, unset),
            key in self._unstaged_closes,
            key in self._journal_restore_ok,
            self._balance_trusted,
        )
        try:
            # -- 1) The OBSERVED rate: restored whenever PostgreSQL lacks it
            if obligation is not None:
                try:
                    durable = self.store.get_funding_obligation(key)
                except Exception:
                    durable = None
                if durable is None:
                    self._pending_obligations[key] = obligation
                    logger.warning(
                        "me inverse short oos2 v2 journal replay restored the "
                        "OBSERVED funding obligation (PostgreSQL does not have "
                        "it yet; retried every cycle): key=%s rate=%.6f%% due=%d",
                        key[:48],
                        obligation.observed_rate_percent,
                        obligation.periods_due,
                    )

            # -- 2) The terminal close itself ------------------------------
            if stored is not None and stored.status == POSITION_STATUS_CLOSED:
                # The close COMMITTED durably — only the rate may be missing,
                # which step 1 already restored.  The record has served its
                # purpose (or is kept alive by the restored obligation until
                # the sweep sees it durable).
                if key not in self._pending_obligations:
                    # Round 14 (P2, Codex r4601316564): a CLOSED durable row
                    # alone is NOT the retirement proof.  The replay runs the
                    # SAME positive proof as the sweep (the row carries this
                    # record's frozen financial facts and every leg row is
                    # durable) and fails closed when the proof refuses.  The
                    # reproduced defect deleted the record on the status
                    # alone: a second flush — or a restart — against a row
                    # whose financials disagree dropped the recovery
                    # obligation, reopened ``accounting_consistent`` and
                    # retired the only durable copy of the frozen STOP.
                    # The registration below is exactly what the proof
                    # reads; it happens INSIDE the guarded block, so the
                    # rollback above removes it again on refusal while
                    # ``_journal_restore_failed`` / ``_journal_unresolved``
                    # stay set and the caller keeps the whole contour
                    # fail-closed (``journal_read_blocked``).
                    self._journal_records[key] = record
                    self._journal_snapshots[key] = snapshot
                    if self._journal_retirement_confirmed(key):
                        if self.journal.delete(key):
                            self._forget_journal_record(key)
                            self._journal_unresolved.discard(key)
                            logger.info(
                                "me inverse short oos2 v2 pending protective "
                                "close journal record retired (close + "
                                "obligation durable, retirement proof "
                                "confirmed): key=%s",
                                key[:48],
                            )
                            return
                        # The proof is green but the FILE could not be
                        # deleted — an unknown outcome is never reported as
                        # a finished recovery (retried every cycle).
                        raise JournalRetirementUnconfirmed(
                            "JOURNAL_RETIREMENT_DELETE_FAILED",
                        )
                    raise JournalRetirementUnconfirmed(
                        "JOURNAL_RETIREMENT_UNCONFIRMED",
                    )
                # Kept only for the obligation: it is a validated, applied
                # record, so the sweep may retire it once the rate is durable.
                self._journal_records[key] = record
                self._journal_snapshots[key] = snapshot
                self._journal_restore_ok.add(key)
                return

            # Row still OPEN — or the row state is UNKNOWN because the read
            # was unavailable (never deletion): the protective close is NOT
            # durable anywhere in PostgreSQL, so restore it exactly as it
            # was frozen.
            if key not in self.pending_closes:
                self.pending_closes[key] = snapshot
                self._uncommitted_deltas[key] = (
                    self._uncommitted_deltas.get(key, 0.0)
                    + float(record.accounting_delta)
                )
                self._balance_trusted = False
                if not record.staged:
                    # No outbox row carries it — the outbox half must be
                    # (re)staged before any terminal UPDATE can be attempted.
                    self._unstaged_closes.add(key)
                self.open_positions.pop(key, None)
                logger.warning(
                    "me inverse short oos2 v2 journal replay RESTORED a pending "
                    "protective close (position removed from the exit "
                    "algorithm; original trigger never recomputed): key=%s "
                    "reason=%s triggered_at=%s delta=%.4f staged=%s",
                    key[:48], snapshot.exit_reason, record.triggered_at,
                    record.accounting_delta, record.staged,
                )
            # Frozen terminal-leg facts are needed to re-stage byte-for-byte
            # after a restart (the outbox row alone never carries them back).
            self._terminal_legs.setdefault(key, terminal_leg)
            self._journal_records[key] = record
            self._journal_snapshots[key] = snapshot
            self._journal_restore_ok.add(key)
        except Exception:
            # FIRST: the record becomes an EXPLICIT unresolved recovery
            # obligation — fail closed, retried every cycle, never retired.
            # This is set before any undo runs so even a failing rollback
            # step can never leave a state that looks processed.
            self._journal_restore_failed.add(key)
            self._journal_unresolved.add(key)
            # THEN roll back every in-memory mutation of THIS attempt: a
            # partial apply must never survive.  Each step is guarded — a
            # rollback is best-effort by nature and one failing step must
            # not abort the others.
            (
                ob, rec, pc, delta, snap, tleg, openp,
                unstaged, restore_ok, trusted,
            ) = prior

            def _undo(step) -> None:
                try:
                    step()
                except Exception:
                    logger.error(
                        "me inverse short oos2 v2 journal replay ROLLBACK step "
                        "failed (the record stays an explicit unresolved "
                        "obligation, so recovery still fails closed and is "
                        "retried): key=%s",
                        key[:48], exc_info=True,
                    )

            _undo(lambda: self._pending_obligations.pop(key, None)
                  if ob is unset else self._pending_obligations.__setitem__(key, ob))
            _undo(lambda: self._journal_records.pop(key, None)
                  if rec is unset else self._journal_records.__setitem__(key, rec))
            _undo(lambda: self.pending_closes.pop(key, None)
                  if pc is unset else self.pending_closes.__setitem__(key, pc))
            _undo(lambda: self._uncommitted_deltas.pop(key, None)
                  if delta is unset
                  else self._uncommitted_deltas.__setitem__(key, delta))
            _undo(lambda: self._journal_snapshots.pop(key, None)
                  if snap is unset
                  else self._journal_snapshots.__setitem__(key, snap))
            _undo(lambda: self._terminal_legs.pop(key, None)
                  if tleg is unset else self._terminal_legs.__setitem__(key, tleg))
            _undo(lambda: self.open_positions.pop(key, None)
                  if openp is unset else self.open_positions.__setitem__(key, openp))
            _undo(lambda: self._unstaged_closes.add(key)
                  if unstaged else self._unstaged_closes.discard(key))
            _undo(lambda: self._journal_restore_ok.add(key)
                  if restore_ok else self._journal_restore_ok.discard(key))
            _undo(lambda: setattr(self, "_balance_trusted", trusted))
            raise

    def _retry_journal_writes(self) -> None:
        """Round 8 (P1, Codex r4587604973): retry a failed journal write.

        The recovery record has to be durable BEFORE the terminal snapshot
        may be staged, so a transient filesystem failure must not leave the
        key blocked forever: the identical record is rewritten until it
        lands (the write is atomic and de-duplicated, so a retry can never
        fork or corrupt it).
        """
        for key in list(self._journal_failed):
            record = self._journal_records.get(key)
            if record is None:
                continue
            # Keep the ``staged`` hint truthful while we are here.
            record.staged = key not in self._unstaged_closes
            try:
                self.journal.write(record)
            except Exception:
                logger.warning(
                    "me inverse short oos2 v2 pending protective close journal "
                    "write RETRY failed (key stays blocked, durability risk "
                    "reported): key=%s",
                    key[:48], exc_info=True,
                )
                continue
            self._journal_failed.discard(key)
            logger.warning(
                "me inverse short oos2 v2 pending protective close journal "
                "write RECOVERED — the frozen exit facts and the observed "
                "funding rate are durable again: key=%s",
                key[:48],
            )

    def _journal_retirement_confirmed(self, key: str) -> bool:
        """Positive durable proof that a record's obligations are settled.

        Round 12 (P2, Codex r4598420146): the ABSENCE of pending operations
        is not that proof.  This is the positive read-back instead:

        * the PostgreSQL row exists and is ``CLOSED`` — the terminal close
          is durable (rule 2), which is exactly what the reproduced defect
          could NOT show: its row was still ``OPEN`` while the journal had
          already been swept away;
        * the row carries THIS record's frozen terminal facts (``closed_at``,
          ``exit_reason``, ``exit_price``, ``remaining_size``) — a different
          close is never retired against (rule 6, idempotency);
        * Round 13: the row AND the durable leg ledger also carry this
          record's frozen FINANCIAL facts — ``net_pnl``, ``gross_pnl``,
          exit fees/slippage, ``funding_paid``/``funding_periods``,
          ``realized_legs_net``, ``entry_cost_allocated`` and the terminal
          plus every owed leg's amount — so a zeroed or shifted value (the
          reproduced defect: ``net_pnl=0.0`` vs a ≈ -50.85 leg) can never
          retire the record (the documented migration-088 degraded mode —
          no leg rows exist at all — keeps the identity-only leg skip);
        * every owed partial leg row the record carries is durable, unless
          staging can never write one (the documented migration-088
          degraded mode, where the position row is the only durable half);
        * the record was fully prepared and applied (``_journal_restore_ok``,
          checked by the caller) and nothing is in flight (pending
          obligation / close / outbox — rules 3 and 4: the obligation hold
          is only ever released after PostgreSQL accepted the rate).

        A retirement carrying its own proof (confirmed-absent read chain,
        proven supersession) is accepted without re-reading.  When the
        answer is not ``True`` the record is KEPT and the unfinished
        recovery becomes an explicit unresolved obligation, so the next
        cycle classifies or replays it — never dropped, never silently
        treated as done (rules 5 and 7: ledger consistency stays with the
        existing deterministic ``reconcile_balance`` pass).
        """
        if key in self._journal_retirement_proven:
            return True
        snapshot = self._journal_snapshots.get(key)
        record = self._journal_records.get(key)
        if snapshot is None or record is None:
            # The record was never applied — nothing may be confirmed.
            self._journal_unresolved.add(key)
            return False
        try:
            stored = self.store.get_position(key)
        except Exception:
            self._journal_unresolved.add(key)
            logger.warning(
                "me inverse short oos2 v2 journal retirement UNCONFIRMED "
                "(durable row could not be read — the record is KEPT and "
                "the recovery stays an explicit unresolved obligation): "
                "key=%s",
                key[:48], exc_info=True,
            )
            return False
        if stored is None or stored.status != POSITION_STATUS_CLOSED:
            self._journal_unresolved.add(key)
            logger.warning(
                "me inverse short oos2 v2 journal retirement REFUSED — the "
                "terminal close is NOT durable yet (row is %s; the record "
                "is KEPT and replayed): key=%s",
                stored.status if stored is not None else "ABSENT", key[:48],
            )
            return False
        if (
            stored.closed_at != snapshot.closed_at
            or stored.exit_reason != snapshot.exit_reason
            or stored.exit_price != snapshot.exit_price
            or stored.remaining_size != snapshot.remaining_size
        ):
            self._journal_unresolved.add(key)
            logger.warning(
                "me inverse short oos2 v2 journal retirement REFUSED — the "
                "durable row carries a DIFFERENT close than the frozen "
                "record (never retired against another exit): key=%s",
                key[:48],
            )
            return False
        # Round 13 §3.5 (P2, Codex r4599970100): the durable row must also
        # carry THIS record's FROZEN financial facts — terminal identity
        # alone is not a retirement proof.  A zeroed or shifted amount (the
        # reproduced defect recovered net_pnl=0.0 against a ≈ -50.85 leg)
        # is never a confirmed recovery: the record is KEPT and the recovery
        # stays an explicit unresolved obligation.  Field names and the
        # record id only — never the payload.
        try:
            facts = require_frozen_financial_fields(
                record.snapshot, _SNAPSHOT_FINANCIAL_FIELDS,
            )
        except SnapshotFinancialFieldError as exc:
            self._journal_unresolved.add(key)
            logger.warning(
                "me inverse short oos2 v2 journal retirement REFUSED — the "
                "frozen record's own financial fields are damaged (%s); "
                "the record is KEPT: key=%s",
                str(exc), key[:48],
            )
            return False
        for field, column in (
            ("net_pnl", "net_pnl"),
            ("gross_pnl", "gross_pnl"),
            ("exit_fee", "exit_fee"),
            ("slippage", "slippage_cost"),
            ("funding_paid", "funding_paid"),
            ("realized_legs_net", "realized_legs_net"),
            ("entry_cost_allocated", "entry_cost_allocated"),
        ):
            if not _isclose(facts[field], getattr(stored, column)):
                self._journal_unresolved.add(key)
                logger.warning(
                    "me inverse short oos2 v2 journal retirement REFUSED — the "
                    "durable row's %s does not match the frozen record "
                    "(never retired against another financial outcome): "
                    "key=%s",
                    field, key[:48],
                )
                return False
        if int(stored.funding_periods_charged) != int(facts["funding_periods"]):
            self._journal_unresolved.add(key)
            logger.warning(
                "me inverse short oos2 v2 journal retirement REFUSED — the "
                "durable row's funding periods do not match the frozen "
                "record (funding is never lost and never duplicated): "
                "key=%s",
                key[:48],
            )
            return False
        if (
            key not in self._staging_unavailable
            and key not in self._staging_degraded
        ):
            try:
                terminal_row = self.store.get_close_leg(key, LEG_SEQ_TERMINAL)
                rows = {
                    int(data.get("leg_seq", -1)): self.store.get_close_leg(
                        key, int(data.get("leg_seq", -1)),
                    )
                    for data in record.owed_partial_legs
                }
            except Exception:
                self._journal_unresolved.add(key)
                logger.warning(
                    "me inverse short oos2 v2 journal retirement UNCONFIRMED "
                    "(leg ledger could not be read — the record is KEPT): "
                    "key=%s",
                    key[:48], exc_info=True,
                )
                return False
            if terminal_row is None:
                # Round 14 (P2, Codex r4601316586): a missing terminal leg
                # row is degraded mode ONLY when the mode itself is proven —
                # either this process closed the key with staging answering
                # False (migration 088 absent), or the store PROVES the
                # ``close_leg`` relation does not exist at all
                # (``to_regclass``).  An absent leg row with an AVAILABLE
                # ledger is data loss: the close is incomplete and the
                # record is KEPT (the reproduced defect ``pass``-ed here).
                if self.store.close_leg_ledger_available():
                    self._journal_unresolved.add(key)
                    logger.warning(
                        "me inverse short oos2 v2 journal retirement REFUSED — "
                        "the terminal leg row is MISSING while the leg "
                        "ledger is available (never degraded mode; the "
                        "record is KEPT until the ledger is whole): key=%s",
                        key[:48],
                    )
                    return False
                # PROVEN migration-088 degraded mode: staging can never
                # write a leg row, the position row is the only durable half
                # by definition, and the record's frozen financial facts were
                # still confirmed against that row above.  Nothing here can
                # be compared against an absent ledger, so the leg half of
                # the proof is skipped exactly as before — never invented,
                # never faked.
                pass
            elif any(row is None for row in rows.values()):
                self._journal_unresolved.add(key)
                logger.warning(
                    "me inverse short oos2 v2 journal retirement REFUSED — an "
                    "owed partial leg row is still missing (the record is "
                    "KEPT until every leg is durable): key=%s missing=%s",
                    key[:48], sorted(
                        [seq for seq, row in rows.items() if row is None],
                    ),
                )
                return False
            else:
                # Round 13 §3.5 + Round 14 (r4601316586): the durable leg
                # rows that DO exist must carry EVERY frozen financial fact
                # of this record — identity (seq, reason) alone would let a
                # zeroed or shifted leg amount retire the record, and the
                # baseline compared only net/fill/quantity.  Field names
                # only — never the payload.
                try:
                    terminal_leg = InverseShortCloseLeg.from_dict(
                        record.terminal_leg,
                    )
                    owed_by_seq = {
                        int(data.get("leg_seq", -1)): data
                        for data in record.owed_partial_legs
                    }
                    owed_legs = {
                        seq: InverseShortCloseLeg.from_dict(owed_by_seq[seq])
                        for seq in rows
                    }
                except Exception:
                    self._journal_unresolved.add(key)
                    logger.warning(
                        "me inverse short oos2 v2 journal retirement REFUSED — "
                        "the frozen record's leg financials could not be "
                        "parsed (the record is KEPT): key=%s",
                        key[:48], exc_info=True,
                    )
                    return False
                frozen_leg_fields = (
                    "quantity",
                    "remaining_after",
                    "reference_price",
                    "fill_price",
                    "gross_pnl",
                    "exit_fee",
                    "exit_slippage",
                    "entry_cost_share",
                    "funding_paid_to_date",
                    "net_pnl",
                    "cumulative_realized_net",
                )
                mismatched = [
                    field for field in frozen_leg_fields
                    if not _isclose(
                        getattr(terminal_row, field),
                        getattr(terminal_leg, field),
                    )
                ]
                if mismatched:
                    self._journal_unresolved.add(key)
                    logger.warning(
                        "me inverse short oos2 v2 journal retirement REFUSED — "
                        "the durable terminal leg does not match the frozen "
                        "record financially (%s); the record is KEPT: key=%s",
                        ", ".join(mismatched), key[:48],
                    )
                    return False
                for seq, row in rows.items():
                    leg = owed_legs[seq]
                    mismatched = [
                        field for field in frozen_leg_fields
                        if not _isclose(
                            getattr(row, field), getattr(leg, field),
                        )
                    ]
                    if mismatched:
                        self._journal_unresolved.add(key)
                        logger.warning(
                            "me inverse short oos2 v2 journal retirement "
                            "REFUSED — the durable partial leg %d does not "
                            "match the frozen record financially (%s); the "
                            "record is KEPT: key=%s",
                            seq, ", ".join(mismatched), key[:48],
                        )
                        return False
                # Round 14: every COMMITTED partial leg the frozen flags
                # promise must be durable too — its facts are not frozen in
                # this record (the durable row is the single source), so the
                # existence check is what pins the record to the ledger.
                committed_rows: dict[int, InverseShortCloseLeg] = {}
                for seq, executed in (
                    (LEG_SEQ_TAKE_PROFIT_1, snapshot.tp1_executed),
                    (LEG_SEQ_TAKE_PROFIT_2, snapshot.tp2_executed),
                ):
                    if not executed or seq in rows:
                        continue
                    try:
                        row = self.store.get_close_leg(key, seq)
                    except Exception:
                        self._journal_unresolved.add(key)
                        logger.warning(
                            "me inverse short oos2 v2 journal retirement "
                            "UNCONFIRMED (committed leg row could not be "
                            "read — the record is KEPT): key=%s seq=%d",
                            key[:48], seq, exc_info=True,
                        )
                        return False
                    if row is None:
                        self._journal_unresolved.add(key)
                        logger.warning(
                            "me inverse short oos2 v2 journal retirement "
                            "REFUSED — a committed partial leg row the "
                            "frozen flags promise is MISSING (the record is "
                            "KEPT until the ledger is whole): key=%s seq=%d",
                            key[:48], seq,
                        )
                        return False
                    committed_rows[seq] = row
                # Round 14: with every leg readable the durable POSITION
                # row must be exactly the sum of its durable legs — the
                # complete aggregate the finding required (the baseline
                # verified no aggregate at all).
                all_legs = [terminal_row, *rows.values(), *committed_rows.values()]
                aggregate_mismatch = (
                    "gross_pnl" if not _isclose(
                        stored.gross_pnl,
                        sum(leg.gross_pnl for leg in all_legs),
                    ) else None
                ) or (
                    "exit_fee" if not _isclose(
                        stored.exit_fee,
                        sum(leg.exit_fee for leg in all_legs),
                    ) else None
                ) or (
                    "slippage" if not _isclose(
                        stored.slippage_cost,
                        stored.entry_slippage_cost
                        + sum(leg.exit_slippage for leg in all_legs),
                    ) else None
                ) or (
                    "realized_legs_net" if not _isclose(
                        stored.realized_legs_net,
                        sum(
                            leg.gross_pnl
                            - leg.exit_fee
                            - leg.exit_slippage
                            for leg in all_legs
                        ),
                    ) else None
                ) or (
                    "entry_cost_share" if not _isclose(
                        stored.entry_cost_allocated,
                        sum(leg.entry_cost_share for leg in all_legs),
                    ) else None
                ) or (
                    "position_size" if not _isclose(
                        stored.position_size,
                        sum(leg.quantity for leg in all_legs),
                    ) else None
                )
                if aggregate_mismatch:
                    self._journal_unresolved.add(key)
                    logger.warning(
                        "me inverse short oos2 v2 journal retirement REFUSED — "
                        "the durable position row is not the sum of its "
                        "durable legs (%s); the record is KEPT: key=%s",
                        aggregate_mismatch, key[:48],
                    )
                    return False
        return True

    def _sweep_journal(self) -> None:
        """Retire journal records ONLY with a positive recovery proof.

        Round 12 (P2, Codex r4598420146): the ABSENCE of pending operations
        is NOT evidence of a finished recovery.  A record whose nested
        snapshot failed to restore never registers its protective close, so
        the old "nothing pending → delete" rule retired the only durable
        copy of the STOP while the position stayed OPEN and the next cycle
        re-opened the gate on a journal that had silently vanished.

        A record is deleted now only when ALL of this holds:

        1. its prepare/apply SUCCEEDED in this process
           (``_journal_restore_ok``) — a record that never restored is
           never retired;
        2. no recovery failure is outstanding for it
           (``_journal_restore_failed``);
        3. nothing is in flight (pending obligation, pending close,
           unstaged outbox);
        4. a positive durable read-back confirms the terminal close, or the
           retirement carries its own proof (confirmed-absent chain,
           proven supersession).

        Anything less keeps the file on disk and re-opens the explicit
        unresolved obligation so the recovery is retried instead of lost.
        """
        if not self._journal_records:
            return
        for key in list(self._journal_records):
            if key not in self._journal_restore_ok:
                # Never retired without a confirmed full restore first.
                continue
            if key in self._journal_restore_failed:
                # A failed restore keeps its only durable copy.
                continue
            if (
                key in self._pending_obligations
                or key in self.pending_closes
                or key in self._unstaged_closes
            ):
                continue
            if not self._journal_retirement_confirmed(key):
                continue
            if self.journal.delete(key):
                self._forget_journal_record(key)
                self._journal_unresolved.discard(key)
                logger.info(
                    "me inverse short oos2 v2 pending protective close journal "
                    "record retired (recovery confirmed by durable "
                    "read-back): key=%s",
                    key[:48],
                )

    def _retire_superseded_close(
        self, snapshot: InverseShortPosition, *, source: str,
    ) -> bool:
        """Retire a close-outbox snapshot SUPERSEDED by a newer CLOSED row.

        Round 7 (P2, Codex r4584484952).  The outbox snapshot is staged
        BEFORE the status flip, so when the funding settlement later
        advances ``funding_paid`` / ``funding_periods_charged`` /
        ``net_pnl`` on the CLOSED row — or when ``clear_pending_close()``
        failed and left the row behind — the snapshot is STALE.  Replaying
        it would overwrite the newer confirmed state (silently rolling the
        settled funding back in the in-memory store, hard-erroring on the
        monotone migration 089 guard in PostgreSQL) and would leave the
        pending close unresolved forever with entries blocked.

        The snapshot is retired ONLY when the supersession is provable:

        * the durable row exists and is ``CLOSED`` (terminal facts
          confirmed — rule 4: an unconfirmed snapshot is never dropped);
        * the terminal facts are IDENTICAL (``closed_at``, ``exit_reason``,
          ``exit_price``, ``remaining_size``) — only the FUNDING columns
          may differ, so a genuinely different close is never mistaken for
          this one;
        * the terminal ``leg_seq = 3`` row exists in the durable leg
          ledger, so the snapshot really belongs to a CONFIRMED close;
        * the durable row is NOT behind the snapshot
          (``funding_periods_charged`` may only have advanced), and the
          snapshot's financial state has actually been LEFT BEHIND by the
          row — an IDENTICAL snapshot is NOT stale and is left to replay
          through the normal path (that replay is a harmless no-op and is
          exactly the durable-replay contract of round 6: pending close
          resumes, entries stay blocked, one clean flush).

        Idempotent: retiring an already-retired key returns False, and a
        failed store read falls through to the normal replay path.
        """
        key = snapshot.position_key
        try:
            stored = self.store.get_position(key)
        except Exception:
            logger.debug(
                "me inverse short oos2 v2 supersession check unavailable "
                "(store read failed; snapshot replayed normally): key=%s",
                key[:48], exc_info=True,
            )
            return False
        if stored is None or stored.status != POSITION_STATUS_CLOSED:
            return False  # not committed yet — the snapshot is not stale
        if (
            stored.closed_at != snapshot.closed_at
            or stored.exit_reason != snapshot.exit_reason
            or stored.exit_price != snapshot.exit_price
            or stored.remaining_size != snapshot.remaining_size
        ):
            # A DIFFERENT close — never retire a snapshot of another exit.
            return False
        if stored.funding_periods_charged < snapshot.funding_periods_charged:
            return False  # durable is BEHIND the snapshot: not supersession
        try:
            if self.store.get_close_leg(key, LEG_SEQ_TERMINAL) is None:
                # Rule 4: terminal facts unconfirmed — the snapshot stays.
                return False
        except Exception:
            logger.debug(
                "me inverse short oos2 v2 supersession leg check unavailable "
                "(snapshot replayed normally): key=%s",
                key[:48], exc_info=True,
            )
            return False
        if (
            int(stored.funding_periods_charged)
            == int(snapshot.funding_periods_charged)
            and abs(float(stored.funding_paid or 0.0)
                    - float(snapshot.funding_paid or 0.0)) <= 1e-9
            and abs(float(stored.net_pnl or 0.0)
                    - float(snapshot.net_pnl or 0.0)) <= 1e-9
        ):
            # NOT stale: the row still says exactly what the snapshot says,
            # so the replay below is a no-op — never silently delete it.
            return False
        # Supersession proven: converge exactly like a committed flush.
        self.pending_closes.pop(key, None)
        self._uncommitted_deltas.pop(key, None)
        self._leg_deltas.pop(key, None)
        self._dirty_funding.pop(key, None)
        self._ambiguous_keys.discard(key)
        self._unstaged_closes.discard(key)
        self._staging_unavailable.discard(key)
        self._terminal_legs.pop(key, None)
        self._pending_from_store.discard(key)
        # Force a fresh ledger read so the retired delta can never be
        # double counted against the now-confirmed CLOSED row.
        self._balance_trusted = False
        try:
            self.store.clear_pending_close(key)
        except Exception:
            # Idempotent: a leftover outbox row is re-detected and
            # re-retired on the next cycle / next boot.
            logger.debug(
                "me inverse short oos2 v2 superseded outbox retire failed "
                "(idempotent retry active): key=%s",
                key[:48], exc_info=True,
            )
        # Round 12: supersession carries its OWN durable proof (identical
        # terminal facts on a CLOSED row + the terminal leg row), so the
        # journal sweep accepts this retirement without re-deriving it.
        self._journal_retirement_proven.add(key)
        logger.warning(
            "me inverse short oos2 v2 SUPERSEDED close-outbox snapshot retired "
            "(the CLOSED row already carries newer confirmed funding; the "
            "stale snapshot is never replayed over it): source=%s key=%s "
            "reason=%s durable_periods=%d snapshot_periods=%d "
            "durable_funding_paid=%.6f snapshot_funding_paid=%.6f",
            source, key[:48], snapshot.exit_reason,
            stored.funding_periods_charged, snapshot.funding_periods_charged,
            stored.funding_paid, snapshot.funding_paid,
        )
        return True

    def _retry_balance_recovery(self) -> None:
        """Retry owed balance reconciliations (P2).

        A marker is owed once its recovered close has been flushed into the
        store row; it is discarded ONLY after a reconciliation succeeds, so
        a failed ``balance_components()`` read can never silently drop the
        recovered realized PnL.  A previously FAILED reconciliation is also
        retried here until it succeeds (entries stay refused meanwhile).
        """
        owed = [
            key for key in self._pending_from_store
            if key not in self.pending_closes
        ]
        if not owed and self._balance_trusted:
            return  # nothing to reconcile
        if self.reconcile_balance():
            for key in owed:
                self._pending_from_store.discard(key)
            if owed:
                logger.info(
                    "me inverse short oos2 v2 balance recovery reconciled for %d close(s)",
                    len(owed),
                )

    def reconcile_balance(self) -> bool:
        """Deterministic ledger reconciliation (P2 + round 6 P1).

        ``balance = confirmed_balance + Σ PROVEN-ABSENT uncommitted_deltas``

        * ``confirmed_balance`` — the CONFIRMED store ledger balance (last
          successful ``balance_components()`` read: initial + closed net −
          open costs, exactly as persisted);
        * ``uncommitted_deltas`` — LOCAL uncommitted accounting per
          position_key (close deltas and funding costs booked in memory but
          not yet committed by the store), EXCLUDING every key whose last
          write outcome is still AMBIGUOUS (round 6, P1 rule 5: a COMMIT
          that may already be durable must never be added on top — the
          quarantined amount is released only when a durable read-back
          proves the write absent, or retired when it proves it applied).

        Because only proven-absent deltas are added, a resync never
        overwrites realized PnL that belongs to other pending positions and
        can be retried at any time without recalculating any close or
        booking PnL twice (rule 10: repeated reconciliation is idempotent —
        the result is a pure function of the durable read plus the two
        buckets).  While any key is ambiguous the read succeeds but
        ``_balance_trusted`` stays False (rule 2: consistency is never
        claimed for an unclassified write).  Returns False (keeping the
        memory ledger and all recovery markers intact) when the store read
        fails.
        """
        try:
            components = self.store.balance_components()
            confirmed = float(
                components.get("balance", self.settings.initial_balance)
            )
        except Exception:
            self._balance_trusted = False
            logger.warning(
                "me inverse short oos2 v2 balance reconciliation failed (memory ledger "
                "kept; balance-recovery marker retained, new entries blocked "
                "until a resync succeeds)",
                exc_info=True,
            )
            return False
        self.confirmed_balance = confirmed
        additive_total = sum(
            delta for key, delta in self._uncommitted_deltas.items()
            if key not in self._ambiguous_keys
        )
        quarantined_total = sum(
            delta for key, delta in self._uncommitted_deltas.items()
            if key in self._ambiguous_keys
        )
        restored = confirmed + additive_total
        if restored != self.balance:
            logger.info(
                "me inverse short oos2 v2 balance resync: $%.4f -> $%.4f "
                "(confirmed=$%.4f proven_absent=%+.4f quarantined=%+.4f)",
                self.balance, restored, confirmed,
                additive_total, quarantined_total,
            )
        self.balance = restored
        # Rule 2: an AMBIGUOUS write outcome keeps the ledger untrusted even
        # when the durable read itself succeeded — entries stay refused and
        # the state is reported as not-consistent until classification.
        self._balance_trusted = not self._ambiguous_keys
        return True

    # ------------------------------------------------------------------
    # Reporting (isolated accounting — nothing shared with Paper)
    # ------------------------------------------------------------------
    def mark_to_market(self, prices: dict[str, float] | None = None) -> dict[str, float]:
        unrealized = 0.0
        for position in self.open_positions.values():
            if not prices:
                continue
            raw = prices.get(position.symbol)
            if raw is None:
                continue
            price = float(raw)
            # Persist the mark so the dashboard can compute UNREALIZED PnL
            # from the position row alone (Issue #276): the UPDATE itself is
            # written by persist_marks() at the end of the cycle.
            if position.last_mark_price != price:
                position.last_mark_price = price
                self._marks_dirty.add(position.position_key)
            move = position.entry_market_price - price  # SHORT
            unrealized += move * position.remaining_size
        return {
            "balance": self.balance,
            "unrealized_pnl": unrealized,
            "equity": self.balance + unrealized,
        }

    def persist_marks(self) -> int:
        """Write the last mark price of every open position (once/cycle).

        Non-fatal by contract: a failed write keeps the key dirty and is
        retried next cycle; a failure never aborts the cycle's exits or
        entries (the mark is dashboard telemetry, not a trading decision).
        Returns the number of positions whose mark was persisted.

        P1-1 (Codex): the write goes through ``update_position_marks()``
        ONLY — the mark-only store API.  ``update_position()`` (the FULL
        object, including ``remaining_size`` / TP flags / realized PnL)
        must never be reachable from here: if a ``commit_partial_exit()``
        just failed and left this object ahead of the durable row, a
        full-object write would make that unconfirmed partial execution
        durable without its leg row, and after a restart the missed TP
        could not be recovered.  A mark write may only move telemetry.
        """
        persisted = 0
        for key in list(self._marks_dirty):
            position = self.open_positions.get(key)
            if position is None:
                # The position closed this cycle — its terminal UPDATE
                # already carried the final columns; nothing left to mark.
                self._marks_dirty.discard(key)
                continue
            try:
                self.store.update_position_marks(position)
            except Exception:
                logger.warning(
                    "me inverse short oos2 v2 mark persistence failed (retry next "
                    "cycle): key=%s",
                    key[:48], exc_info=True,
                )
                continue
            self._marks_dirty.discard(key)
            persisted += 1
        return persisted


    def snapshot(self, prices: dict[str, float] | None = None) -> dict[str, Any]:
        account = self.mark_to_market(prices)
        summary = self.store.net_pnl_summary()
        # Exposure counts only what is still OPEN (Issue #276): a partially
        # closed position contributes its REMAINING quantity only.
        gross_exposure = sum(
            p.entry_price * p.remaining_size
            for p in self.open_positions.values()
        )
        equity = account["equity"]
        total_pnl = equity - self.initial_balance
        return {
            "strategy_id": "ME_LONG_V2_INVERSE_SHORT_OOS2_V2",
            "direction": TRADE_DIRECTION,
            "balance": round(account["balance"], 2),
            "unrealized_pnl": round(account["unrealized_pnl"], 2),
            "equity": round(equity, 2),
            "starting_balance": round(self.initial_balance, 2),
            "net_pnl": round(total_pnl, 2),
            "net_pnl_pct": round(
                (total_pnl / self.initial_balance * 100.0) if self.initial_balance else 0.0, 4,
            ),
            "closed_trades": int(summary["closed_trades"]),
            "closed_net_pnl": round(summary["net_pnl"], 4),
            "open_positions": len(self.open_positions),
            # OOS-2 LOCAL capacity (Issue #276): x of 12 — never the global
            # Settings.max_open_positions.
            "capacity_limit": MAX_OPEN_POSITIONS,
            "capacity_used_pct": round(
                (len(self.open_positions) / MAX_OPEN_POSITIONS * 100.0), 4,
            ),
            "pending_closes": len(self.pending_closes),
            # Accounting reconciliation state (P2): the confirmed ledger
            # balance is reported separately from the local uncommitted
            # accounting deltas still owned by pending/failed writes.
            "confirmed_balance": round(self.confirmed_balance, 2),
            "uncommitted_delta": round(sum(self._uncommitted_deltas.values()), 4),
            "accounting_consistent": self.accounting_consistent,
            # Unresolved close durability risk (P1): never claim durable
            # recovery while a terminal snapshot is only in process memory.
            "durability_risk": self.durability_risk,
            "unstaged_closes": len(self._unstaged_closes),
            # DIRTY funding snapshots (P2): funding accreted in memory whose
            # persistence write failed — retried every cycle, never claimed
            # durable, never re-accrued.
            "dirty_funding": len(self._dirty_funding),
            # DIRTY partial-TP leg rows (Issue #276): applied in memory,
            # not yet in the durable leg ledger — retried every cycle, never
            # claimed durable, entries refused meanwhile.
            "dirty_legs": len(self._dirty_legs),
            # AMBIGUOUS write outcomes (round 6, P1): a lost acknowledgement
            # whose durable read-back has not classified the outcome — the
            # ledger is never claimed consistent and entries stay refused
            # until CONFIRMED or PROVEN_ABSENT.
            "ambiguous_writes": len(self._ambiguous_keys),
            "ambiguous_write_keys": list(self.ambiguous_write_keys),
            # Durable funding obligations (round 6, P2): observed rates
            # persisted at closes whose leg history was unreadable — settled
            # exactly once by the recovery pass; the degraded count reports
            # keys whose obligation exists ONLY in process memory (migration
            # 089 missing) and must never be mistaken for durable.
            "funding_obligations": len(self.funding_obligation_keys),
            "funding_obligations_degraded": len(
                self._funding_obligation_degraded,
            ),
            # Round 7 (P1, Codex r4584484945): protective closes RETAINED
            # with their frozen terminal facts + observed rate in the
            # OOS-2-only local durable journal, and the observed rates
            # PostgreSQL has not accepted yet (retried every cycle; a
            # journal write failure keeps durability_risk true and entries
            # refused — an impossible guarantee is reported, never claimed).
            "pending_protective_closes": len(self._journal_records),
            "pending_protective_close_keys": list(
                self.pending_protective_close_keys,
            ),
            "pending_obligations": len(self._pending_obligations),
            "pending_obligation_keys": list(self.pending_obligation_keys),
            "journal_failed": sorted(self._journal_failed),
            "journal_dir": str(self.journal.directory),
            "gross_exposure_pct": round(
                (gross_exposure / equity * 100.0) if equity else 0.0, 4,
            ),
            "activated": self.activated,
            # EXIT_ONLY (DRAINING) visibility (review P2-2) and the explicit
            # outstanding funding obligation (review P2-1): due-but-unsettled
            # intervals on OPEN (settleable) and CLOSED (frozen exit facts)
            # positions alike — an UNKNOWN rate never becomes a silent zero.
            "exit_only": self.exit_only,
            "unsettled_funding_periods": self.unsettled_funding_periods(),
            "positions": [
                {
                    "symbol": p.symbol,
                    "direction": p.direction,
                    "entry": p.entry_price,
                    "stop": p.stop_price,
                    # OOS-2 ladder: TP1 (= target), TP2, TP3 levels and the
                    # live partial-exit progress (Issue #276).
                    "target": p.target_price,
                    "tp1": p.target_price,
                    "tp2": p.tp2_price,
                    "tp3": p.tp3_price,
                    "position_size": p.position_size,
                    "remaining_size": p.remaining_size,
                    "stages_executed": list(p.executed_stages),
                    "realized_legs_net": round(p.realized_legs_net, 8),
                    "entered_at": p.entered_at.isoformat(),
                    "deadline_at": p.deadline_at.isoformat(),
                    "event_key": p.event_key[:16],
                }
                for p in sorted(
                    self.open_positions.values(), key=lambda p: p.entered_at,
                )
            ],
        }

    def entry_guard_snapshot(self) -> dict[str, Any]:
        """Issue #287 guard telemetry (observability, never an authority —
        the admission transaction is the only authority)."""
        try:
            state = self.store.cross_contour_state()
        except Exception:  # pragma: no cover - defensive
            state = None
        available = bool(state is not None and state.available)
        return {
            "max_open_positions": MAX_OPEN_POSITIONS,
            "single_active_symbol": True,
            "symbol_entry_cooldown_hours": SYMBOL_ENTRY_COOLDOWN_HOURS,
            "guard_scope": "OOS2_V1+OOS2_V2",
            "oos2_family_available": available,
            "open_total": state.open_total if available else None,
            "v2_open": state.v2_open if available else None,
            "legacy_open": state.legacy_open if available else None,
            "legacy_status": state.legacy_status if available else None,
            "admission": dict(self.admission_stats),
        }

    def pending_events(self) -> list[InverseShortEvent]:
        return self.store.list_events(status=EVENT_STATUS_CAPTURED)

    def closed_positions(self) -> list[InverseShortPosition]:
        return self.store.list_positions(status=POSITION_STATUS_CLOSED)
