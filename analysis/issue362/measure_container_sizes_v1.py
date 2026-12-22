#!/usr/bin/env python3
"""ISSUE_362 / AC2 — measure the retained size of EVERY ApiTelemetry container.

Runs a synthetic no-cycle workload (the production V3 / OOS-2 V2 shape) against
a chosen implementation and then walks each instance attribute with an
id-memoised deep-size routine, so the report can state the *actual* byte
contribution of every container instead of guessing from RSS.

Usage::

    python analysis/issue362/measure_container_sizes_v1.py \
        --impl baseline --n 200000 --out analysis/issue362/results/size_baseline.json

Offline: no network, no DB, no trading code paths.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CURRENT_IMPL = REPO_ROOT / "app" / "exchange" / "api_telemetry.py"
BASELINE_IMPL = (REPO_ROOT / "analysis" / "issue362" / "baseline"
                 / "api_telemetry_pre_fix_v1.py")

CONTAINERS = (
    "_calls",
    "_duplicate_counts",
    "_by_endpoint",
    "_by_caller",
    "_by_symbol",
    "_by_interval",
    "_by_service",
    "_call_timestamps",
    "_cycle_symbols",
    "_stream_counts",
)


def _load(which: str):
    path = CURRENT_IMPL if which == "current" else BASELINE_IMPL
    name = f"api_telemetry_size_{which}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def deep_size(obj, _memo: set[int] | None = None) -> int:
    """Shallow sizes of an object graph, counting each id exactly once."""
    if _memo is None:
        _memo = set()
    try:
        oid = id(obj)
    except Exception:  # pragma: no cover
        return 0
    if oid in _memo:
        return 0
    _memo.add(oid)
    total = sys.getsizeof(obj)
    if isinstance(obj, dict):
        for k, v in obj.items():
            total += deep_size(k, _memo) + deep_size(v, _memo)
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for item in obj:
            total += deep_size(item, _memo)
    elif hasattr(obj, "__dict__"):
        total += deep_size(vars(obj), _memo)
    elif hasattr(obj, "__slots__"):
        for slot in obj.__slots__:
            if hasattr(obj, slot):
                total += deep_size(getattr(obj, slot), _memo)
    return total


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--impl", choices=("current", "baseline"), default="current")
    ap.add_argument("--n", type=int, default=200_000)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    module = _load(args.impl)
    import logging

    logging.getLogger("bybit_api_telemetry").setLevel(logging.CRITICAL)

    telemetry = module.ApiTelemetry()
    for i in range(args.n):
        telemetry.record_call(
            "/v5/market/kline" if i % 2 else "/v5/market/tickers",
            "app/paper/me_long_v2_inverse_short_v3/market_data.py",
            ("BTC", "ETH", "SOL", "XRP")[i % 4] + "USDT",
            ("5m", "15m", "1h", "4h")[i % 4],
            100 if i % 3 else 200,
            float(10 + i % 90),
            "OK" if i % 20 else "ERROR",
            ret_msg="" if i % 20 else "Too many visits",
            status_code=200 if i % 20 else 500,
            logical_request_id=f"{i:016x}",
        )
    gc.collect()

    rows = []
    total_retained = 0
    for name in CONTAINERS:
        value = getattr(telemetry, name, None)
        if value is None:
            continue
        size = deep_size(value)
        try:
            length = len(value)
        except TypeError:
            length = None
        rows.append({"container": name, "length": length,
                     "deep_bytes": size,
                     "bytes_per_item": (round(size / length, 1)
                                        if length else None)})
        total_retained += size

    scalar_names = ("_cycle_total", "_cycle_success", "_cycle_failed",
                    "_cycle_rate_limited", "_lifetime_total",
                    "_lifetime_success", "_lifetime_errors",
                    "_lifetime_rate_limited", "_stream_seq", "_cycle_id",
                    "_retained_total", "_retained_dropped_cap",
                    "_max_retained", "_peak_rps")
    scalars = {n: getattr(telemetry, n) for n in scalar_names
               if hasattr(telemetry, n)}

    payload = {
        "impl": args.impl,
        "impl_path": str((CURRENT_IMPL if args.impl == "current"
                          else BASELINE_IMPL).relative_to(REPO_ROOT)),
        # raw-bytes sha256, same convention as repro_api_telemetry_memory_v1
        # (ISSUE_362 independent review F5: size results must be hash-checkable)
        "impl_sha256": hashlib.sha256(
            (CURRENT_IMPL if args.impl == "current"
             else BASELINE_IMPL).read_bytes()).hexdigest(),
        "n_requests": args.n,
        "python": sys.version,
        "containers": rows,
        "total_retained_deep_bytes": total_retained,
        "total_retained_deep_mib": round(total_retained / 1048576, 3),
        "bytes_per_request": round(total_retained / args.n, 2),
        "scalars": scalars,
        "memory_stats": (telemetry.memory_stats()
                         if hasattr(telemetry, "memory_stats") else None),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(f"impl={args.impl} n={args.n:,}")
    print(f"{'container':22} {'len':>10} {'deep KiB':>12} {'B/item':>10}")
    for row in rows:
        print(f"{row['container']:22} {str(row['length']):>10} "
              f"{row['deep_bytes'] / 1024:12.1f} "
              f"{str(row['bytes_per_item']):>10}")
    print(f"{'TOTAL':22} {'':>10} {total_retained / 1024:12.1f} "
          f"{total_retained / args.n:10.1f}  (B/request)")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
