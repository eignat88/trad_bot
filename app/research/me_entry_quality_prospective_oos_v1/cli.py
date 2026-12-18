"""Command-line entrypoint for the prospective OOS runtime (research-only).

Subcommands::

    manifest          print the protocol manifest + fingerprint
    migrate-check     verify the migration 098 objects exist
    run               start the runtime service (--once = single cycle)
    health            print the health report
    replay-state      dump the reconstructed variant state
    verify-fingerprint  recompute + compare against protocol_manifest
    activation        SHOW status only — changing it is refused

Exit codes::

    0  ok
    2  config error
    3  database error
    4  fingerprint mismatch
    5  activation-guard refusal

The DSN is taken from ``--dsn`` or the ``ME_PQO_DSN`` environment variable.
Nothing here can change the activation record: activation is an
administrative act that requires separate owner authorization, and this CLI
REFUSES to perform it (exit 5).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from typing import Any, Callable, Mapping, Sequence, TextIO

from .constants import (
    ACTIVATION_DEFAULT,
    ACTIVATION_STATES,
    EXPERIMENT_ID,
    PROTOCOL_VERSION,
    VARIANT_IDS,
)
from .persistence import EXPECTED_TABLES, PersistenceError, Repository
from .protocol import manifest as protocol_manifest, protocol_fingerprint
from .reconciliation import reconcile
from .runtime import STATUS_OPEN
from .runtime_service import (
    InMemoryMarketFeed,
    JsonlMarketFeed,
    RuntimeService,
)
from .source_integration import (
    DatabaseTransport,
    InMemoryTransport,
    JsonlFileTransport,
    ScannerSourceAdapter,
    UPSTREAM_TABLE,
)

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_DB = 3
EXIT_FINGERPRINT = 4
EXIT_ACTIVATION = 5

DSN_ENV = "ME_PQO_DSN"

ACTIVATION_REFUSAL = (
    "ACTIVATION REFUSED: this CLI only shows activation status. "
    "Changing the activation state requires separate owner authorization "
    "through the administrative contour (it is not a runtime operation)."
)


class CliError(RuntimeError):
    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


def _jsonable(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _resolve_dsn(args: argparse.Namespace) -> str:
    dsn = getattr(args, "dsn", None) or os.environ.get(DSN_ENV)
    if not dsn:
        raise CliError(
            f"no database DSN: pass --dsn or set {DSN_ENV}", EXIT_CONFIG)
    return dsn


def _open_repo(args: argparse.Namespace, repo_factory) -> Any:
    dsn = _resolve_dsn(args)
    repo = repo_factory(dsn)
    try:
        repo.connect()
    except Exception as exc:  # noqa: BLE001
        raise CliError(f"database unreachable: {exc}", EXIT_DB) from exc
    return repo


# ---------------------------------------------------------------------------
# subcommands
# ---------------------------------------------------------------------------

def _cmd_manifest(args: argparse.Namespace, out: TextIO) -> int:
    payload = protocol_manifest()
    out.write(json.dumps(_jsonable(payload), indent=2, sort_keys=True) + "\n")
    out.write(f"protocol_fingerprint: {protocol_fingerprint()}\n")
    return EXIT_OK


def _cmd_migrate_check(args: argparse.Namespace, out: TextIO,
                       repo_factory) -> int:
    repo = _open_repo(args, repo_factory)
    try:
        with repo.readonly() as ro:
            ping = ro.ping()
            if not ping.get("reachable"):
                out.write(f"database unreachable: {ping.get('detail')}\n")
                return EXIT_DB
            missing = ro.missing_objects()
    except PersistenceError as exc:
        out.write(f"database error: {exc}\n")
        return EXIT_DB
    finally:
        repo.close()
    tables_ok = not missing["tables"]
    funcs_ok = not missing["functions"]
    out.write(f"schema objects expected: {len(EXPECTED_TABLES)} tables\n")
    out.write(f"missing tables:    {missing['tables'] or 'none'}\n")
    out.write(f"missing functions: {missing['functions'] or 'none'}\n")
    out.write("098 migration check: "
              f"{'OK' if tables_ok and funcs_ok else 'FAILED'}\n")
    return EXIT_OK if (tables_ok and funcs_ok) else EXIT_DB


def _build_adapter(args: argparse.Namespace):
    kind = getattr(args, "source", "memory")
    dsn = getattr(args, "dsn", None) or os.environ.get(DSN_ENV, "")
    if kind == "db":
        if not dsn:
            raise CliError(
                f"--source db needs a DSN (--dsn / {DSN_ENV})", EXIT_CONFIG)
        transport = DatabaseTransport(
            dsn, table=getattr(args, "source_table", UPSTREAM_TABLE))
    elif kind == "jsonl":
        path = getattr(args, "source_jsonl", None)
        if not path:
            raise CliError("--source jsonl needs --source-jsonl PATH",
                           EXIT_CONFIG)
        transport = JsonlFileTransport(path)
    else:
        transport = InMemoryTransport()
    return ScannerSourceAdapter(transport)


#: Market feed providers (Issue #359).  ``memory``/``jsonl`` stay available
#: for testing and compatibility; ``mdv1`` is the production Bybit feed.
MARKET_FEED_PROVIDERS = ("memory", "jsonl", "mdv1")

#: Fail-closed marker used in production DB mode.
MARKET_FEED_NOT_CONFIGURED = "MARKET_FEED_NOT_CONFIGURED"


def _build_market_feed(args: argparse.Namespace):
    """Build the market feed.  FAIL-CLOSED in production mode (Issue #359).

    ``--market-provider mdv1`` wires the PQO production market adapter
    (Bybit via the shared ``BybitClient`` and the global API rate limiter).
    In ``--source db`` (production) mode an empty ``InMemoryMarketFeed`` is
    NEVER a silent fallback: a missing or unconfigured market provider
    aborts with an explicit ``MARKET_FEED_NOT_CONFIGURED``.
    """
    provider = getattr(args, "market_provider", None)
    path = getattr(args, "market_jsonl", None)
    if provider is None:
        provider = "jsonl" if path else "memory"
    source = getattr(args, "source", "memory")
    if source == "db" and provider == "memory":
        raise CliError(
            f"{MARKET_FEED_NOT_CONFIGURED}: production --source db forbids "
            f"the empty InMemoryMarketFeed silent fallback.  Pass "
            f"--market-provider mdv1 (real Bybit feed), or "
            f"--market-provider jsonl with --market-jsonl PATH.", EXIT_CONFIG)
    if provider == "mdv1":
        return _build_mdv1_feed(args)
    if provider == "jsonl":
        if not path:
            raise CliError("--market-provider jsonl needs --market-jsonl PATH",
                           EXIT_CONFIG)
        return JsonlMarketFeed(path)
    return InMemoryMarketFeed()


def _build_mdv1_feed(args: argparse.Namespace):
    """Wire the production adapter; configuration errors are EXPLICIT.

    Dependency/config problems abort with ``MARKET_FEED_NOT_CONFIGURED`` —
    a wrong configuration can never silently degrade to empty data.
    """
    try:
        from app.config import load_settings
        from app.exchange.bybit_client import BybitClient
    except Exception as exc:  # noqa: BLE001
        raise CliError(
            f"{MARKET_FEED_NOT_CONFIGURED}: mdv1 provider dependencies "
            f"unavailable ({type(exc).__name__}: {exc})", EXIT_CONFIG) from exc
    try:
        from .market_feed_mdv1 import PqoMdv1MarketFeed
    except Exception as exc:  # noqa: BLE001
        raise CliError(
            f"{MARKET_FEED_NOT_CONFIGURED}: PQO market adapter unavailable "
            f"({type(exc).__name__}: {exc})", EXIT_CONFIG) from exc
    try:
        settings = load_settings()
    except Exception as exc:  # noqa: BLE001
        raise CliError(
            f"{MARKET_FEED_NOT_CONFIGURED}: cannot load Bybit settings "
            f"({type(exc).__name__}: {exc})", EXIT_CONFIG) from exc
    return PqoMdv1MarketFeed(
        BybitClient(settings),
        max_quote_age_s=float(getattr(args, "market_max_quote_age", 120.0)))


def _build_service(args: argparse.Namespace, repo_factory) -> RuntimeService:
    repo = _open_repo(args, repo_factory) if _needs_db(args) else None
    adapter = _build_adapter(args)
    feed = _build_market_feed(args)
    service = RuntimeService(
        adapter=adapter, market_feed=feed, repository=repo,
        prospective_start=_prospective_start(args))
    return service


def _needs_db(args: argparse.Namespace) -> bool:
    return True     # every service command persists; DB is required


def _prospective_start(args: argparse.Namespace) -> dt.datetime | None:
    """The explicit ``--prospective-start`` (UTC) or ``None``.

    NEVER a drifting ``datetime.now()`` (Issue #359): when no explicit start
    is given, the durable activation ``freeze_ts`` is the boundary.  A
    ``now()`` default silently moved the boundary forward on every process
    restart, turning already-delivered events into "backfill" refusals.
    """
    raw = getattr(args, "prospective_start", None)
    if raw:
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            value = dt.datetime.fromisoformat(text)
        except ValueError as exc:
            raise CliError(f"invalid --prospective-start: {exc}",
                           EXIT_CONFIG) from exc
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt.timezone.utc)
        return value
    return None


def _cmd_run(args: argparse.Namespace, out: TextIO, repo_factory) -> int:
    service = _build_service(args, repo_factory)
    try:
        service.recover()
        if args.once:
            report = service.cycle()
            out.write(json.dumps(_jsonable(report), indent=2, sort_keys=True)
                      + "\n")
        else:
            out.write("runtime service loop started "
                      f"(experiment {EXPERIMENT_ID}, activation gate enforced)\n")
            service.run(interval_seconds=args.interval)
        return EXIT_OK
    finally:
        if service.repository is not None:
            service.repository.close()


def _cmd_health(args: argparse.Namespace, out: TextIO, repo_factory) -> int:
    service = _build_service(args, repo_factory)
    try:
        service.recover()
        health = service.health()
        out.write(json.dumps(_jsonable(health), indent=2, sort_keys=True) + "\n")
        if not health["db_reachability"].get("reachable"):
            return EXIT_DB
        return EXIT_OK
    finally:
        if service.repository is not None:
            service.repository.close()


def _cmd_market_feed_preflight(args: argparse.Namespace, out: TextIO) -> int:
    """READ-ONLY market-feed preflight (Issue #359 п.8).

    Exercises the configured market provider against the live exchange and
    prints provenance/coverage — WITHOUT starting admission and WITHOUT
    writing any trading position or research decision.  Exit code is
    fail-closed: any symbol without a usable quote or a complete VWAP-120
    window fails the preflight.
    """
    feed = _build_market_feed(args)
    symbols = [s.strip().upper() for s in
               (getattr(args, "symbols", "") or "").split(",") if s.strip()]
    if not symbols:
        raise CliError("--symbols BTCUSDT,METAUSDT,... is required",
                       EXIT_CONFIG)
    now = dt.datetime.now(dt.timezone.utc)
    report: dict[str, Any] = {
        "command": "market-feed-preflight",
        "read_only": True,
        "admission": "NOT_STARTED",
        "positions_written": 0,
        "provider": getattr(feed, "provider_name", feed.__class__.__name__),
        "cache_identity": getattr(feed, "cache_identity", None),
        "generated_at": now.isoformat(),
    }
    begin = getattr(feed, "begin_cycle", None)
    if begin is not None:
        report["fetch"] = begin(symbols)
    # PIT: the query instant is taken AFTER the fetch, so every observation
    # is physically available (the decision-cutoff-after-fetch rule).
    at_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    per_symbol: dict[str, Any] = {}
    failed = []
    for symbol in symbols:
        price = feed.observed_price(symbol, at_ms) \
            if hasattr(feed, "observed_price") else None
        funding = feed.funding_rate_at(symbol, at_ms) \
            if hasattr(feed, "funding_rate_at") else None
        cov = feed.coverage(symbol) if hasattr(feed, "coverage") else {}
        ok = bool(price is not None and price.usable) and \
            cov.get("complete_windows", 0) == 1
        per_symbol[symbol] = {
            "price_status": price.status if price is not None else None,
            "price": price.value if price is not None and price.usable else None,
            "funding_status": funding.status if funding is not None else None,
            "funding_rate_percent": (
                funding.value if funding is not None and funding.usable else None),
            "coverage": cov,
            "ok": ok,
        }
        if not ok:
            failed.append(symbol)
    report["symbols"] = per_symbol
    diag_fn = getattr(feed, "diagnostics", None)
    report["diagnostics"] = diag_fn() if diag_fn is not None else {}
    status_fn = getattr(feed, "health_status", None)
    report["health_status"] = status_fn() if status_fn is not None else None
    report["result"] = "PASS" if not failed else "FAIL"
    report["failed_symbols"] = failed
    out.write(json.dumps(_jsonable(report), indent=2, sort_keys=True) + "\n")
    return EXIT_OK if not failed else EXIT_CONFIG


def _cmd_replay_state(args: argparse.Namespace, out: TextIO,
                      repo_factory) -> int:
    repo = _open_repo(args, repo_factory)
    try:
        variants = [args.variant] if args.variant else list(VARIANT_IDS)
        dump: dict[str, Any] = {}
        for vid in variants:
            state = repo.load_variant_state(vid)
            dump[vid] = {
                "balance": state.balance,
                "positions": [
                    {
                        "position_key": p.position_key,
                        "source_event_key": p.source_event_key,
                        "symbol": p.symbol,
                        "status": p.status,
                        "entered_at": p.entered_at.isoformat(),
                        "deadline_at": p.deadline_at.isoformat(),
                        "entry_price": p.entry_price,
                        "position_size": p.position_size,
                        "remaining_size": p.remaining_size,
                        "entry_fee": p.entry_fee,
                        "entry_slippage": p.entry_slippage,
                        "funding_paid": p.funding_paid,
                        "funding_periods_charged": p.funding_periods_charged,
                        "net_pnl": p.net_pnl,
                        "legs": [l.leg_seq for l in p.legs],
                    }
                    for p in state.positions
                ],
                "open_positions": state.open_count(),
                "pending": sorted(state.pending),
                "terminal": dict(state.terminal),
                "attempts": dict(state.attempts),
            }
        out.write(json.dumps(_jsonable(dump), indent=2, sort_keys=True) + "\n")
        return EXIT_OK
    except PersistenceError as exc:
        out.write(f"database error: {exc}\n")
        return EXIT_DB
    finally:
        repo.close()


def _cmd_verify_fingerprint(args: argparse.Namespace, out: TextIO,
                            repo_factory) -> int:
    computed = protocol_fingerprint()
    repo = _open_repo(args, repo_factory)
    try:
        with repo.readonly() as ro:
            row = ro.manifest_row(computed)
    finally:
        repo.close()
    if row is None:
        out.write(f"NO_STORED_MANIFEST for fingerprint {computed}\n")
        out.write("FINGERPRINT MISMATCH (nothing stored to verify against)\n")
        return EXIT_FINGERPRINT
    stored = str(row.get("fingerprint") or "")
    out.write(f"computed: {computed}\n")
    out.write(f"stored:   {stored}\n")
    if stored != computed:
        out.write("FINGERPRINT MISMATCH\n")
        return EXIT_FINGERPRINT
    out.write("FINGERPRINT OK\n")
    return EXIT_OK


def _cmd_activation(args: argparse.Namespace, out: TextIO,
                    repo_factory) -> int:
    requested = getattr(args, "transition", None)
    if requested is not None:
        # The guard: this CLI must REFUSE to change activation state.
        if requested not in ACTIVATION_STATES:
            out.write(f"unknown activation state {requested!r}\n")
        out.write(ACTIVATION_REFUSAL + "\n")
        return EXIT_ACTIVATION
    dsn = getattr(args, "dsn", None) or os.environ.get(DSN_ENV)
    status, freeze_ts = ACTIVATION_DEFAULT, None
    if dsn:
        repo = repo_factory(dsn)
        try:
            repo.connect()
            with repo.readonly() as ro:
                row = ro.activation_row()
            if row is not None:
                status = str(row.get("status") or ACTIVATION_DEFAULT)
                freeze_ts = row.get("freeze_ts")
        except Exception as exc:  # noqa: BLE001
            out.write(f"database error: {exc}\n")
            return EXIT_DB
        finally:
            repo.close()
    out.write(f"experiment_id: {EXPERIMENT_ID}\n")
    out.write(f"protocol_version: {PROTOCOL_VERSION}\n")
    out.write(f"activation.status: {status}\n")
    out.write(f"activation.freeze_ts: "
              f"{freeze_ts.isoformat() if isinstance(freeze_ts, dt.datetime) else freeze_ts}\n")
    out.write("activation is managed by the administrative contour ONLY; "
              "this CLI never changes it.\n")
    return EXIT_OK


# ---------------------------------------------------------------------------
# argparse plumbing
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="me_entry_quality_prospective_oos_v1",
        description="Research-only prospective OOS runtime (paper, "
                    "prospective, activation-guarded).")
    parser.add_argument("--dsn", default=None,
                        help=f"PostgreSQL DSN (default: env {DSN_ENV})")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("manifest", help="print protocol manifest + fingerprint")

    sub.add_parser("migrate-check",
                   help="verify the 098 schema objects exist")

    p_run = sub.add_parser("run", help="start the runtime service")
    p_run.add_argument("--once", action="store_true",
                       help="run exactly one service cycle")
    p_run.add_argument("--interval", type=float, default=1.0,
                       help="cycle interval seconds")
    _add_source_args(p_run)

    p_health = sub.add_parser("health", help="print the health report")
    _add_source_args(p_health)

    p_pre = sub.add_parser(
        "market-feed-preflight",
        help="READ-ONLY market-feed preflight (no admission, no positions)")
    _add_source_args(p_pre)
    p_pre.add_argument("--symbols", default="BTCUSDT,METAUSDT",
                       help="comma-separated symbols to exercise")

    p_replay = sub.add_parser("replay-state",
                             help="dump reconstructed variant state")
    p_replay.add_argument("--variant", choices=list(VARIANT_IDS), default=None)

    sub.add_parser("verify-fingerprint",
                   help="recompute and compare against protocol_manifest")

    p_act = sub.add_parser("activation",
                           help="SHOW activation status only (never changes it)")
    p_act.add_argument("--transition", default=None, choices=list(ACTIVATION_STATES),
                       help="REFUSED: activation changes require separate "
                            "owner authorization")
    return parser


def _add_source_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", choices=("memory", "jsonl", "db"),
                        default="memory",
                        help="PRE_FILTER_SOURCE transport binding")
    parser.add_argument("--source-jsonl", default=None,
                        help="rolling JSONL source file")
    parser.add_argument("--source-table", default=UPSTREAM_TABLE,
                        help="upstream table for --source db (read-only)")
    parser.add_argument("--market-jsonl", default=None,
                        help="JSONL market observation feed")
    parser.add_argument("--market-provider",
                        choices=list(MARKET_FEED_PROVIDERS), default=None,
                        help="market feed provider: mdv1 = production Bybit "
                             "feed (REQUIRED in --source db mode), "
                             "jsonl/memory = testing & compatibility")
    parser.add_argument("--market-max-quote-age", type=float, default=120.0,
                        help="max quote age seconds before SOURCE_STALE")
    parser.add_argument("--prospective-start", default=None,
                        help="ISO timestamp of the prospective start")


def main(argv: Sequence[str] | None = None, *,
         repo_factory: Callable[[str], Any] | None = None,
         out: TextIO | None = None) -> int:
    out = out or sys.stdout
    factory = repo_factory or (lambda dsn: Repository(dsn))
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return EXIT_CONFIG if exc.code else EXIT_OK

    try:
        if args.command == "manifest":
            return _cmd_manifest(args, out)
        if args.command == "migrate-check":
            return _cmd_migrate_check(args, out, factory)
        if args.command == "run":
            return _cmd_run(args, out, factory)
        if args.command == "health":
            return _cmd_health(args, out, factory)
        if args.command == "market-feed-preflight":
            return _cmd_market_feed_preflight(args, out)
        if args.command == "replay-state":
            return _cmd_replay_state(args, out, factory)
        if args.command == "verify-fingerprint":
            return _cmd_verify_fingerprint(args, out, factory)
        if args.command == "activation":
            return _cmd_activation(args, out, factory)
        parser.error(f"unknown command {args.command!r}")
        return EXIT_CONFIG
    except CliError as exc:
        out.write(f"{exc}\n")
        return exc.code
    except PersistenceError as exc:
        out.write(f"database error: {exc}\n")
        return EXIT_DB


if __name__ == "__main__":       # pragma: no cover
    raise SystemExit(main())
