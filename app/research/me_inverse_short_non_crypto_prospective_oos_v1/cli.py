"""Issue #373 — research CLI for ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1.

Research / paper / prospective only: the CLI NEVER places orders, NEVER calls
the Bybit API and NEVER contains credentials (no API keys, no passwords, no
DSN defaults).  A database DSN may only arrive as a command-line argument and
is never echoed or persisted by this module.

Subcommands
-----------
* ``status``           — experiment identity, activation guard state, protocol
                         fingerprint (``None`` while unfrozen), variant table.
* ``validate-schema``  — pure structural validation of the frozen protocol
                         contract (state dictionaries, variant parameters,
                         funding grid, identity key derivations).
* ``replay-prepare``   — print the read-only replay preparation plan (no
                         writes, no historical backfill into the prospective
                         ledger).
* ``run-runtime``      — REFUSES by default.  Runs only when activation is
                         explicitly requested AND the activation guard passes
                         (administrative permission + guard checks).

Exit codes: 0 = success, 1 = validation failure, 2 = refusal (activation).
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from . import identity, protocol, runtime as runtime_module
from .activation_guard import (
    ACTIVATION_STATE_ENABLED,
    ActivationGuard,
    ActivationPacket,
    AutoActivationForbidden,
)
from .execution import ENTRY_TTL_S, VARIANT_HOLDING_S  # re-exported contract
from .protocol import (
    ACTIVATION_STATE,
    ADMISSION_STATES,
    CONTRACT_ID,
    COVERAGE_STATES,
    EVENT_STATES,
    EXIT_REASONS,
    EXPERIMENT_ID,
    EXTRA_COST_SCENARIOS,
    FREEZE_TIMESTAMP,
    FUNDING_INTERVAL_MINUTES,
    PROTOCOL_VERSION,
    SESSION_STATES,
    UNAPPROVED_PARAMETERS,
    VARIANTS,
    VARIANT_STOP_LOSS,
    VARIANT_TAKE_PROFIT,
    UnapprovedParameterError,
)

EXIT_OK = 0
EXIT_VALIDATION_FAILED = 1
EXIT_REFUSED = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="me_inverse_short_non_crypto_prospective_oos_v1",
        description=(
            "Research CLI (PAPER/RESEARCH/PROSPECTIVE only; no real orders, "
            "no exchange API calls, no credentials)."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="show experiment identity and guard state")

    p_validate = sub.add_parser(
        "validate-schema", help="validate the frozen protocol contract (pure)"
    )
    p_validate.add_argument(
        "--dsn",
        default=None,
        help=(
            "optional database DSN supplied by the operator (argument only; "
            "never echoed, never stored, never defaulted)"
        ),
    )

    p_prepare = sub.add_parser(
        "replay-prepare",
        help="print the read-only replay preparation plan (no writes)",
    )
    p_prepare.add_argument("--symbol", action="append", default=None)
    p_prepare.add_argument(
        "--out", default=None, help="optional path to write the JSON plan"
    )

    p_run = sub.add_parser(
        "run-runtime",
        help="run the prospective runtime (default: REFUSED)",
    )
    p_run.add_argument(
        "--enable-activation",
        action="store_true",
        help="explicitly request activation (still requires administrative permission)",
    )
    p_run.add_argument(
        "--administrative-permission",
        action="store_true",
        help="declare administrative permission for activation",
    )
    p_run.add_argument(
        "--approved-by",
        default=None,
        help="identifier of the approving administrator (not a credential)",
    )
    p_run.add_argument("--max-cycles", type=int, default=0)
    return parser


def cmd_status(args: argparse.Namespace) -> int:
    guard = ActivationGuard()
    payload = {
        "experiment_id": EXPERIMENT_ID,
        "contract_id": CONTRACT_ID,
        "protocol_version": PROTOCOL_VERSION,
        "mode": "PAPER/RESEARCH/PROSPECTIVE",
        "activation_state": guard.state,
        "freeze_timestamp": guard.freeze_timestamp,
        "protocol_fingerprint": guard.protocol_fingerprint(),
        "protocol_fingerprint_while_unfrozen": protocol.protocol_fingerprint(),
        "guard_checks": {
            "new_positions": guard.allow_new_positions(),
            "auto_activation": guard.allow_auto_activation(),
            "freeze_timestamp_without_permission": guard.allow_freeze_timestamp(None),
            "historical_backfill": guard.allow_historical_backfill(),
        },
        "variants": {
            v: {
                "stop_loss": VARIANT_STOP_LOSS[v],
                "take_profit": VARIANT_TAKE_PROFIT[v],
                "holding_s": VARIANT_HOLDING_S[v],
            }
            for v in VARIANTS
        },
        "entry_ttl_s": ENTRY_TTL_S,
        "unapproved_parameters": sorted(UNAPPROVED_PARAMETERS),
        "sibling_modules_available": runtime_module.SIBLING_MODULES_AVAILABLE,
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return EXIT_OK


def cmd_validate_schema(args: argparse.Namespace) -> int:
    problems: List[str] = []
    # The DSN argument is accepted for operator wiring only and is NEVER
    # echoed or persisted here (validate-schema itself is pure).
    _ = getattr(args, "dsn", None)

    if protocol.ACTIVATION_STATE != "DISABLED":
        problems.append("ACTIVATION_STATE must be DISABLED by default")
    if protocol.FREEZE_TIMESTAMP is not None:
        problems.append("FREEZE_TIMESTAMP must be None while unfrozen")
    if protocol.protocol_fingerprint() is not None:
        problems.append("protocol_fingerprint must be None while unfrozen")

    for state_list, name in (
        (EVENT_STATES, "EVENT_STATES"),
        (ADMISSION_STATES, "ADMISSION_STATES"),
        (EXIT_REASONS, "EXIT_REASONS"),
        (COVERAGE_STATES, "COVERAGE_STATES"),
        (SESSION_STATES, "SESSION_STATES"),
    ):
        if len(set(state_list)) != len(state_list):
            problems.append(f"duplicate entries in {name}")
        if not state_list:
            problems.append(f"empty state dictionary {name}")

    for variant in VARIANTS:
        if variant not in VARIANT_STOP_LOSS or variant not in VARIANT_TAKE_PROFIT:
            problems.append(f"missing variant parameters for {variant}")
        if variant not in VARIANT_HOLDING_S:
            problems.append(f"missing holding period for {variant}")
    if set(VARIANT_HOLDING_S) != set(VARIANTS):
        problems.append("VARIANT_HOLDING_S keys != VARIANTS")
    for klass in ("EQUITY", "ETF", "COMMODITY", "CRYPTO_PROXY"):
        if klass not in FUNDING_INTERVAL_MINUTES:
            problems.append(f"missing funding interval for {klass}")
    for scenario, value in EXTRA_COST_SCENARIOS.items():
        if value < 0:
            problems.append(f"negative extra cost in {scenario}")

    probe = identity.position_key("SYM", "instr-1", 0, "a" * 64, "A")
    if len(probe) != 64 or any(c not in "0123456789abcdef" for c in probe):
        problems.append("identity.position_key does not produce SHA-256 hex")

    report = {
        "result": "PASS" if not problems else "FAIL",
        "problems": problems,
        "checked": {
            "state_dictionaries": 5,
            "variants": len(VARIANTS),
            "funding_classes": len(FUNDING_INTERVAL_MINUTES),
            "extra_cost_scenarios": len(EXTRA_COST_SCENARIOS),
        },
        "dsn_supplied": getattr(args, "dsn", None) is not None,
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return EXIT_OK if not problems else EXIT_VALIDATION_FAILED


def cmd_replay_prepare(args: argparse.Namespace) -> int:
    """Read-only preparation plan: never writes to the prospective ledger and
    never backfills historical events (03 §10)."""
    symbols = args.symbol or ["<ALL_NON_CRYPTO_SYMBOLS>"]
    plan = {
        "experiment_id": EXPERIMENT_ID,
        "mode": "REPLAY_PREPARE_READ_ONLY",
        "writes": [],
        "historical_backfill": "FORBIDDEN",
        "symbols": symbols,
        "variants": list(VARIANTS),
        "entry_ttl_s": ENTRY_TTL_S,
        "holding_s": dict(VARIANT_HOLDING_S),
        "funding_grid_minutes": dict(FUNDING_INTERVAL_MINUTES),
        "extra_cost_scenarios": list(EXTRA_COST_SCENARIOS),
        "steps": [
            "verify snapshot fingerprint (read-only research store)",
            "verify minute-grid candle coverage and OHLC sanity",
            "verify funding cadence continuity per instrument class",
            "emit execution inputs for the pure execution engine",
        ],
        "notes": (
            "Research store is read-only; locked databases are never bypassed "
            "and blocking processes are never killed (03 §10)."
        ),
    }
    text = json.dumps(plan, indent=2, sort_keys=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    else:
        print(text)
    return EXIT_OK


def cmd_run_runtime(args: argparse.Namespace) -> int:
    """Default refusal: runs only with explicit activation + guard pass."""
    if not args.enable_activation:
        print(
            "REFUSED: run-runtime requires explicit activation "
            "(--enable-activation); default policy is refusal",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    packet = ActivationPacket(
        administrative_permission=args.administrative_permission,
        approved_by=args.approved_by,
        requested_state=ACTIVATION_STATE_ENABLED,
    )
    guard = ActivationGuard()
    try:
        if not packet.administrative_permission:
            raise AutoActivationForbidden(
                "administrative permission missing (--administrative-permission)"
            )
        guard.enable(packet)
    except (AutoActivationForbidden, UnapprovedParameterError) as exc:
        print(f"REFUSED: activation guard did not pass: {exc}", file=sys.stderr)
        return EXIT_REFUSED

    rt = runtime_module.ResearchRuntime(guard=guard)
    rt.start()
    reports = rt.run(max_cycles=max(0, args.max_cycles))
    print(
        json.dumps(
            {
                "activation_state": guard.state,
                "protocol_fingerprint": guard.protocol_fingerprint(),
                "cycles_run": len(reports),
                "state": rt.state,
                "mode": "PAPER/RESEARCH/PROSPECTIVE — no real orders",
            },
            indent=2,
            sort_keys=True,
        )
    )
    return EXIT_OK


_COMMANDS = {
    "status": cmd_status,
    "validate-schema": cmd_validate_schema,
    "replay-prepare": cmd_replay_prepare,
    "run-runtime": cmd_run_runtime,
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return _COMMANDS[args.command](args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
