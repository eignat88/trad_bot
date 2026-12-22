"""Activation / Freeze (spec §11).

The experiment ships **ACTIVATION OFF**.  Nothing in the research contour can
turn it on: the transition DISABLED -> READY -> ACTIVE is an administrative
act recorded against the experiment identity, and it is the activation — not
the historical analysis — that sets ``freeze_ts``.

Before activation the following must exist (see
``07_deployment_plan.md`` and ``09_evaluation_criteria.md``):

* protocol manifest  (:func:`protocol.manifest`)
* source manifest    (:func:`SourceManifest.build`)
* effective config   (:func:`protocol.effective_config`)
* test report        (``04_test_report.md``)
* migration report   (``06_migration_report.md``)
* deployment plan    (``07_deployment_plan.md``)
* rollback plan      (``08_rollback_plan.md``)
* evaluation criteria (``09_evaluation_criteria.md``)
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from .constants import (
    ACTIVATION_DEFAULT,
    ACTIVATION_STATES,
    EXPERIMENT_ID,
    FREEZE_AT_ACTIVATION,
    PAPER_ONLY,
    PROSPECTIVE_ONLY,
    PROTOCOL_VERSION,
)
from .protocol import manifest as protocol_manifest, protocol_fingerprint


class ActivationError(RuntimeError):
    pass


@dataclass
class ActivationRecord:
    experiment_id: str = EXPERIMENT_ID
    status: str = ACTIVATION_DEFAULT
    freeze_ts: dt.datetime | None = None
    protocol_version: str = PROTOCOL_VERSION
    protocol_fingerprint: str = field(default_factory=protocol_fingerprint)
    history: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_active(self) -> bool:
        return self.status == "ACTIVE"

    @property
    def frozen(self) -> bool:
        return self.freeze_ts is not None


def activation_ready_check(artifacts: dict[str, bool]) -> dict[str, Any]:
    required = (
        "protocol_manifest", "source_manifest", "effective_config",
        "test_report", "migration_report", "deployment_plan",
        "rollback_plan", "evaluation_criteria",
    )
    missing = [k for k in required if not artifacts.get(k, False)]
    return {
        "required": list(required),
        "missing": missing,
        "ready_for_activation": not missing,
    }


class ActivationContour:
    """Administrative contour.  The capture/runtime role gets no write access."""

    def __init__(self) -> None:
        self.record = ActivationRecord()

    def transition(self, to: str, *, authorized: bool, at: dt.datetime | None = None,
                   artifacts: dict[str, bool] | None = None) -> ActivationRecord:
        if to not in ACTIVATION_STATES:
            raise ActivationError(f"unknown state {to!r}")
        if not authorized:
            raise ActivationError("activation transitions require separate authorization")
        now = at or dt.datetime.now(dt.timezone.utc)
        if to == "ACTIVE":
            check = activation_ready_check(artifacts or {})
            if not check["ready_for_activation"]:
                raise ActivationError(
                    f"activation blocked, missing artifacts: {check['missing']}")
            if FREEZE_AT_ACTIVATION and self.record.freeze_ts is None:
                # The freeze timestamp is set HERE, by the authorised
                # activation — never by historical analysis.
                self.record.freeze_ts = now
        if self.record.status == "ACTIVE" and to not in ("PAUSED", "ARCHIVED"):
            raise ActivationError("an active experiment can only be paused or archived")
        self.record.history.append({
            "at": now.isoformat(), "from": self.record.status, "to": to,
            "authorized": authorized,
        })
        self.record.status = to
        return self.record


def source_manifest(source_rows: list[dict[str, Any]], *, prospective_start: dt.datetime,
                    as_of: dt.datetime) -> dict[str, Any]:
    keys = [r.get("source_event_key") for r in source_rows]
    return {
        "experiment_id": EXPERIMENT_ID,
        "protocol_fingerprint": protocol_fingerprint(),
        "prospective_start": prospective_start.isoformat(),
        "as_of": as_of.isoformat(),
        "source_events": len(source_rows),
        "distinct_source_event_keys": len(set(keys)),
        "backfill_forbidden": True,
        "idempotent_redelivery": True,
        "paper_only": PAPER_ONLY,
        "prospective_only": PROSPECTIVE_ONLY,
    }


class SourceManifest:
    build = staticmethod(source_manifest)


def full_manifest(source_rows: list[dict[str, Any]], *, prospective_start: dt.datetime,
                  as_of: dt.datetime) -> dict[str, Any]:
    return {
        "protocol": protocol_manifest(),
        "source": source_manifest(source_rows, prospective_start=prospective_start,
                                  as_of=as_of),
    }
