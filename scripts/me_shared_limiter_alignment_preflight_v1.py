#!/usr/bin/env python3
"""ME_RUNTIME_SHARED_LIMITER_ALIGNMENT_V1 (Issue #340) — read-only preflight.

Purpose: prove — WITHOUT printing a single secret — that two (or more) ME
runtime services resolve ONE shared Bybit rate-limiter budget, and collect
the shared-state evidence the Issue #340 acceptance asks for (both ME PIDs
accounted for in the ONE shared state, no independent limiter state).

The tool NEVER writes anything: no config file, no state file, no lock
mutation beyond the limiter's own read-only shared lock. It never starts a
service and never restarts anything. It is safe to run on the production
host while both services are live.

Checks (exit 1 when any check fails, 2 on usage errors)
------------------------------------------------------
C1  every config loads (strict config contract) and its effective limiter
    settings are printed REDACTED (secret values are never read into the
    report — only "set"/"unset");
C2  activation semantics: explicit config-file strict boolean
    (``global_bybit_rate_limiter_enabled: true``) and
    ``global_bybit_rate_limiter_allow_env: false`` when ``--require-enabled``;
C3  ONE shared state: every config resolves the SAME
    ``global_limiter_state_path`` and it is ABSOLUTE (a repository-relative
    path would resolve per release tree — two files, i.e. an independent
    limiter state per service, which is exactly the budget bypass this
    issue excludes);
C4  contract compatibility: the configured
    ``global_limiter_contract_path`` is readable, strictly valid, and all
    consumers share ONE parameter fingerprint (``LimiterConfig.fingerprint``);
C5  permissions (POSIX): the shared state directory is not world-writable,
    the state file is not a symlink and is writable by the service user;
C6  optional ``--state``: a read-only evidence report of the shared state
    file — checksum, breaker, budget accounting, usage by priority and the
    owner PIDs recorded in the grant registry / pending registry (the
    "both ME PIDs in one shared state" evidence).

Typical production use (run per stage, see the Issue #340 runbook)::

    python scripts/me_shared_limiter_alignment_preflight_v1.py \
        --config /opt/trad_bot_me_inverse_short_oos2_v2_release/config.yaml \
        --config /opt/trad_bot_me_inverse_short_v3_release/config.yaml \
        --require-enabled

    python scripts/me_shared_limiter_alignment_preflight_v1.py \
        --state /var/lib/trad_bot/state/global_bybit_limiter_v1.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Secret-valued settings: only "set"/"unset" is ever reported.
_SECRET_KEYS = ("bybit_api_key", "bybit_api_secret", "db_password",
                "telegram_token", "telegram_chat_id")

_ACTIVATION_KEYS = ("global_bybit_rate_limiter_enabled",
                    "global_bybit_rate_limiter_allow_env")


class CheckFailure(Exception):
    """One failed alignment check (message is safe to print)."""


# ---------------------------------------------------------------- reporting
def _redacted(settings: Any) -> dict[str, Any]:
    """Effective settings, SECRET-FREE.

    Secret fields are reduced to set/unset booleans; no value, length or
    hash of a secret ever leaves this function.
    """
    out: dict[str, Any] = {
        "trading_mode": getattr(settings, "trading_mode", None),
        "secrets": {
            name: ("set" if str(getattr(settings, name, "") or "") else "unset")
            for name in _SECRET_KEYS
        },
    }
    for name in _ACTIVATION_KEYS:
        out[name] = getattr(settings, name, None)
    out["global_limiter_contract_path"] = getattr(
        settings, "global_limiter_contract_path", "")
    return out


def _limiter_block(settings: Any) -> dict[str, Any]:
    """The effective shared-limiter parameters + identity of one consumer."""
    from app.exchange.global_rate_limiter import LimiterConfig

    cfg = LimiterConfig.from_settings(settings)
    return {
        "enabled": cfg.enabled,
        "state_path": cfg.state_path,
        "state_path_is_abs": os.path.isabs(cfg.state_path),
        "fingerprint": cfg.fingerprint,
        "g_rps": cfg.g_rps,
        "burst": cfg.burst,
        "max_wait_s": cfg.max_wait_s,
        "breaker_cooldowns_s": list(cfg.breaker_cooldowns_s),
        "demand_ttl_s": cfg.demand_ttl_s,
        "pending_liveness_ttl_s": cfg.pending_liveness_ttl_s,
        "probe_lease_s": cfg.probe_lease_s,
        "lock_timeout_s": cfg.lock_timeout_s,
        "max_lifetime_s": cfg.max_lifetime_s,
        "registry_capacity": cfg.registry_capacity,
        "recovery_success_target": cfg.recovery_success_target,
        "record_retry_attempts": cfg.record_retry_attempts,
        "record_retry_backoff_s": cfg.record_retry_backoff_s,
        "shares": {k: round(v, 4) for k, v in cfg.shares.items()},
    }


def _raw_config_keys(config_path: Path) -> dict[str, Any]:
    """The literal activation-related keys of the config file (no secrets)."""
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        return {}
    keep = {k: v for k, v in doc.items()
            if k in _ACTIVATION_KEYS or k == "global_limiter_contract_path"
            or k.startswith("global_limiter_")}
    return keep


# ------------------------------------------------------------------- checks
def _contract_params(doc: dict[str, Any]) -> dict[str, Any]:
    """Semantic parameters of a contract document (comments excluded)."""
    return {k: v for k, v in doc.items() if not k.startswith("_")}


def compare_contracts(path_a: str, path_b: str) -> dict[str, Any]:
    """Semantic comparison of TWO limiter contracts (Issue #340 review).

    Used to verify the PREPARED contract against the contract ALREADY
    DEPLOYED at ``/var/lib/trad_bot/state/limiter_contract.production.json``.
    The decision rule of the Issue #340 runbook: an EXISTING contract that
    is semantically compatible is KEPT — it is never replaced just because
    a new artifact was shipped.

    Compatible means: identical parameter sets, identical values (numbers
    compared numerically), and the SAME resolved ``global_limiter_state_path``
    (two different state files would be two independent budgets).
    """
    def _load(path: str) -> dict[str, Any]:
        return _contract_params(json.loads(
            Path(path).read_text(encoding="utf-8")))

    try:
        params_a = _load(path_a)
        params_b = _load(path_b)
    except (OSError, ValueError) as exc:
        return {"compatible": False, "error": f"{type(exc).__name__}: {exc}"}

    from app.config.settings import resolve_limiter_state_path

    keys_a, keys_b = set(params_a), set(params_b)
    diff: dict[str, Any] = {
        "only_in_a": sorted(keys_a - keys_b),
        "only_in_b": sorted(keys_b - keys_a),
        "value_diffs": {},
    }
    for key in sorted(keys_a & keys_b):
        va, vb = params_a[key], params_b[key]
        same = va == vb
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            same = float(va) == float(vb)
        if not same:
            diff["value_diffs"][key] = {"a": va, "b": vb}

    state_a = resolve_limiter_state_path(
        str(params_a.get("global_limiter_state_path", "")))
    state_b = resolve_limiter_state_path(
        str(params_b.get("global_limiter_state_path", "")))
    compatible = (
        not diff["only_in_a"] and not diff["only_in_b"]
        and not diff["value_diffs"] and state_a == state_b
    )
    return {
        "contract_a": str(path_a),
        "contract_b": str(path_b),
        "resolved_state_a": state_a,
        "resolved_state_b": state_b,
        "same_state": state_a == state_b,
        "diff": diff,
        "compatible": compatible,
        "decision": (
            "KEEP the existing contract — do not replace it"
            if compatible else
            "DIVERGENT — resolve before any activation (fail-closed); a "
            "replacement needs a separate approval and a state-file plan"),
    }
def _check_one_config(config_path: Path, require_enabled: bool) -> dict[str, Any]:
    from app.config import load_settings

    env_file = config_path.parent / ".env"
    try:
        settings = load_settings(path=config_path, env_file=env_file)
    except Exception as exc:                       # noqa: BLE001
        raise CheckFailure(
            f"C1 {config_path}: load_settings failed "
            f"({type(exc).__name__}: {exc})") from exc

    report: dict[str, Any] = {
        "config_path": str(config_path),
        "raw_keys": _raw_config_keys(config_path),
        "effective": _redacted(settings),
        "limiter": _limiter_block(settings),
    }

    # C2 — activation semantics.
    if require_enabled:
        enabled = getattr(settings, "global_bybit_rate_limiter_enabled", False)
        allow_env = getattr(settings, "global_bybit_rate_limiter_allow_env", False)
        if enabled is not True:
            raise CheckFailure(
                f"C2 {config_path}: global_bybit_rate_limiter_enabled is "
                f"{enabled!r} — explicit config-file strict boolean `true` "
                "is required (--require-enabled)")
        if allow_env is not False:
            raise CheckFailure(
                f"C2 {config_path}: global_bybit_rate_limiter_allow_env is "
                f"{allow_env!r} — Issue #340 requires `false` (activation "
                "is config-file only; ENV can never flip the shared limiter)")
    return report


def _check_alignment(reports: list[dict[str, Any]]) -> None:
    """C3/C4 — ONE shared state and ONE parameter fingerprint."""
    if len(reports) < 2:
        return
    state_paths = {r["limiter"]["state_path"] for r in reports}
    if len(state_paths) != 1:
        raise CheckFailure(
            f"C3 consumers resolve DIFFERENT limiter state files: "
            f"{sorted(state_paths)} — that is an independent limiter state "
            "per service (budget bypass); pin one absolute "
            "global_limiter_state_path via the shared contract")
    (state_path,) = state_paths
    if not os.path.isabs(state_path):
        raise CheckFailure(
            f"C3 resolved state path {state_path!r} is not ABSOLUTE — a "
            "repository-relative path resolves once per release tree, so "
            "two ME releases would open two different states (bypass)")
    fingerprints = {r["limiter"]["fingerprint"] for r in reports}
    if len(fingerprints) != 1:
        raise CheckFailure(
            "C4 consumers resolve DIFFERENT shared parameter fingerprints "
            f"{sorted(fingerprints)} — point every consumer at ONE "
            "global_limiter_contract_path (fail-closed)")


def _check_permissions(state_path: str) -> list[str]:
    """C5 — POSIX shared-state permission expectations (fail-closed on the
    dangerous cases, informational on 'not created yet')."""
    notes: list[str] = []
    if os.name != "posix":
        notes.append("C5 permissions: skipped (non-POSIX host)")
        return notes
    parent = Path(state_path).parent
    if not parent.exists():
        notes.append(
            f"C5 {parent} does not exist yet — pre-create it shared before "
            "the first activation: install -d -g tradbot -m 2770 "
            f"{parent}")
        return notes
    mode = parent.stat().st_mode
    if mode & 0o002:
        raise CheckFailure(
            f"C5 {parent} is world-writable — the enabled limiter refuses "
            "to start here; use a group-owned setgid directory "
            "(install -d -g tradbot -m 2770 ...)")
    if not (mode & 0o020):
        notes.append(
            f"C5 {parent} is NOT group-writable (mode {oct(mode & 0o777)}) "
            "— every service user must be able to create lock/witness "
            "files here")
    else:
        notes.append(f"C5 {parent}: mode {oct(mode & 0o777)} OK (group-shared)")
    state_file = Path(state_path)
    if state_file.is_symlink():
        raise CheckFailure(
            f"C5 {state_file} is a symlink — the limiter opens O_NOFOLLOW "
            "and fail-closes; point at a regular file")
    if state_file.exists():
        if not os.access(state_file, os.W_OK):
            raise CheckFailure(
                f"C5 {state_file} exists but is not writable by this user")
        notes.append(f"C5 {state_file}: exists, writable by this user")
    else:
        notes.append(f"C5 {state_file}: not created yet (created on first "
                     "acquire by the first activated service)")
    return notes


# ------------------------------------------------------------- state report
def _state_report(state_path: str,
                  expected_fingerprint: str | None) -> dict[str, Any]:
    """Read-only evidence report of the ONE shared limiter state."""
    from app.exchange import global_rate_limiter as grl

    path = Path(state_path)
    if not path.exists():
        raise CheckFailure(f"C6 shared state {state_path} does not exist")
    if path.is_symlink():
        raise CheckFailure(f"C6 shared state {state_path} is a symlink")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CheckFailure(
            f"C6 shared state {state_path} is unreadable/corrupt "
            f"({type(exc).__name__}) — treat as an incident; never repair "
            "the state in place (see the Issue #340 runbook)") from exc
    if not isinstance(raw, dict):
        raise CheckFailure(
            f"C6 shared state {state_path} is not a JSON object — corrupt")
    # grl._checksum() itself excludes the "checksum" key from the body.
    checksum_ok = raw.get("checksum") == grl._checksum(raw)

    grants = raw.get("grants") or {}
    pending = raw.get("pending") or {}
    grant_pids: dict[str, int] = {}
    for rec in grants.values():
        if isinstance(rec, dict):
            pid = str(rec.get("pid", "?"))
            grant_pids[pid] = grant_pids.get(pid, 0) + 1
    pending_pids: dict[str, int] = {}
    for rec in pending.values():
        if isinstance(rec, dict):
            pid = str(rec.get("pid", "?"))
            pending_pids[pid] = pending_pids.get(pid, 0) + 1

    stored_fingerprint = raw.get("config_fingerprint")
    report: dict[str, Any] = {
        "state_path": str(path),
        "checksum_ok": checksum_ok,
        "schema": raw.get("schema"),
        "wall_ts": raw.get("wall_ts"),
        "state_age_s": round(time.time() - float(raw.get("wall_ts", 0)), 1),
        "boot_id": raw.get("boot_id"),
        "epoch": raw.get("epoch"),
        "tokens": raw.get("tokens"),
        "total_grants": raw.get("total_grants"),
        "epoch_grants": raw.get("epoch_grants"),
        "refill_total": raw.get("refill_total"),
        "usage_by_priority": raw.get("usage_by_priority"),
        "breaker": {k: raw.get("breaker", {}).get(k)
                    for k in ("state", "level", "success_streak",
                              "cooldown_until_wall")},
        "anomalies": raw.get("anomalies"),
        "config_fingerprint": stored_fingerprint,
        "config_fingerprint_matches": (
            None if expected_fingerprint is None
            else stored_fingerprint == expected_fingerprint),
        "grants_registry_size": len(grants),
        "pending_registry_size": len(pending),
        "grant_owner_pids": grant_pids,
        "pending_owner_pids": pending_pids,
    }
    if not checksum_ok:
        raise CheckFailure(
            "C6 shared state checksum INVALID — treat as an incident; never "
            "repair the state in place (see the Issue #340 runbook)")
    if expected_fingerprint is not None and \
            stored_fingerprint != expected_fingerprint:
        raise CheckFailure(
            "C6 shared state config_fingerprint "
            f"{stored_fingerprint!r} != expected {expected_fingerprint!r} — "
            "the state was written by differently-parameterised consumers "
            "(config_mismatch; fail-closed)")
    return report


# --------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Issue #340 ME shared-limiter alignment preflight "
                    "(read-only, secret-free)")
    parser.add_argument(
        "--config", action="append", default=[], metavar="PATH",
        help="config.yaml of one consumer (repeat once per service)")
    parser.add_argument(
        "--contract", default=None, metavar="PATH",
        help="expected global_limiter_contract_path (must match every "
             "consumer's resolved contract path)")
    parser.add_argument(
        "--state", default=None, metavar="PATH",
        help="shared limiter state file for the read-only evidence report")
    parser.add_argument(
        "--contract-compare", nargs=2, default=None,
        metavar=("PATH_A", "PATH_B"),
        help="read-only semantic comparison of two limiter contracts "
             "(e.g. the DEPLOYED /var/lib/trad_bot/state/limiter_contract."
             "production.json vs the prepared deploy/config artifact); "
             "exit 0 = compatible (KEEP the existing one), 1 = divergent")
    parser.add_argument(
        "--require-enabled", action="store_true",
        help="require explicit config-file activation (strict boolean true, "
             "allow_env=false) in every given config")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.config and not args.state and not args.contract_compare:
        build_parser().print_usage()
        return 2

    failures: list[str] = []
    reports: list[dict[str, Any]] = []
    notes: list[str] = []
    contract_comparison: dict[str, Any] | None = None

    if args.contract_compare:
        contract_comparison = compare_contracts(*args.contract_compare)
        if contract_comparison.get("error"):
            failures.append(
                f"C4 contract comparison failed: {contract_comparison['error']}")
        elif not contract_comparison["compatible"]:
            failures.append(
                "C4 contracts are DIVERGENT (see contract_comparison) — "
                "fail-closed: resolve before any activation")

    for cfg in args.config:
        try:
            reports.append(_check_one_config(Path(cfg), args.require_enabled))
        except CheckFailure as exc:
            failures.append(str(exc))

    if reports and not failures:
        try:
            _check_alignment(reports)
        except CheckFailure as exc:
            failures.append(str(exc))

    if args.contract:
        for rep in reports:
            resolved = rep["raw_keys"].get("global_limiter_contract_path", "")
            if resolved and os.path.normpath(str(resolved)) != \
                    os.path.normpath(args.contract):
                failures.append(
                    f"C4 {rep['config_path']}: contract path {resolved!r} "
                    f"!= expected {args.contract!r}")

    expected_fingerprint = (
        reports[0]["limiter"]["fingerprint"] if reports else None)
    state_report: dict[str, Any] | None = None
    if args.state:
        try:
            state_report = _state_report(args.state, expected_fingerprint)
        except CheckFailure as exc:
            failures.append(str(exc))
        try:
            notes.extend(_check_permissions(args.state))
        except CheckFailure as exc:
            failures.append(str(exc))

    output = {
        "tool": "me_shared_limiter_alignment_preflight_v1",
        "issue": 340,
        "configs": reports,
        "contract_comparison": contract_comparison,
        "state": state_report,
        "notes": notes,
        "failures": failures,
        "result": "PASS" if not failures else "FAIL",
    }
    print(json.dumps(output, indent=2, sort_keys=True, default=str))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
