"""SHARED_MARKET_DATA_CACHE_V1 (MDV1) — contract, cache key, fingerprint.

Issue #343 implementation.  This module is PURE: no I/O, no clock, no network.

Canonical cache key (``docs/issue343_data_contract_v1.md`` §1)::

    cache_key = "MDV1|{exchange}|{category}|{symbol}|{interval}|{window_kind}|{window_spec}"

* one canonical key per data set — the key never contains consumer identity,
  limiter priority or policy (data is shared, policy is not);
* the interval is normalised exactly like ``CandleSync.normalize_timeframe``
  (``5m -> 5``, ``30m -> 30``); the category is part of the key because the
  exchange client hard-codes ``linear``;
* snapshot data (tickers / funding) uses ``interval=none`` and
  ``window_kind=snapshot``.

The contract version and ``config_fingerprint`` are stored inside every entry:
a consumer running a different contract version can never silently read an
entry written by another version (fail-closed: treated as a miss).
"""
from __future__ import annotations

import hashlib
import json
import re

#: Contract identity.  Bump ONLY with a data-contract revision.
MDV1_CONTRACT_VERSION = "MDV1"

#: Window kinds (``window_kind`` component of the key).
WINDOW_LATEST = "latest"            # last N bars INCLUDING the forming one
WINDOW_CLOSED_LATEST = "closed"     # last N CLOSED bars
WINDOW_RANGE = "range"              # immutable historical window
WINDOW_SNAPSHOT = "snapshot"        # tickers / funding observations

INTERVAL_NONE = "none"

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}$")
_INTERVAL_RE = re.compile(r"^[0-9]{1,4}$|^[DWMS]$")

#: Tolerated input spellings -> canonical Bybit interval string.
_INTERVAL_ALIASES = {
    "1m": "1", "3m": "3", "5m": "5", "15m": "15", "30m": "30",
    "60m": "60", "120m": "120", "240m": "240", "360m": "360", "720m": "720",
    "1h": "60", "4h": "240", "d": "D", "w": "W", "m": "M",
}


class ContractError(ValueError):
    """A cache-key or contract input violated the canonical form."""


class PitContractError(ContractError):
    """A PIT contract was violated (ARCH-03, fail-closed)."""


#: PIT contract modes (ARCH-03).  EVERY provider call declares which
#: contract it runs under — the two contracts are never mixed:
#:
#: * ``PIT_PROSPECTIVE`` — a forward, real-time decision.  An explicit
#:   ``decision_cutoff_ms`` is MANDATORY (its absence is a fail-closed
#:   error, never a silent "no PIT"): a served row must be CLOSED before
#:   the cutoff AND the data must have been RECEIVED before it.
#: * ``PIT_HISTORICAL_REPLAY`` — replay/backtest of an already-fixed
#:   decision.  The cutoff (when given) filters rows by close time, the
#:   availability-time rule is explicitly NOT applied, and the result is
#:   MARKED as replay so it can never be mistaken for prospective
#:   evidence.
PIT_PROSPECTIVE = "prospective"
PIT_HISTORICAL_REPLAY = "historical_replay"
PIT_MODES = (PIT_PROSPECTIVE, PIT_HISTORICAL_REPLAY)


def normalize_pit_mode(raw: str | None) -> str:
    """Validate a PIT mode (fail-closed: an unknown mode raises)."""
    text = str(raw or "").strip().lower()
    if text not in PIT_MODES:
        raise PitContractError(
            f"pit_mode must be one of {PIT_MODES}, got {raw!r}")
    return text


def normalize_interval(raw: str) -> str:
    """Canonicalise a timeframe string exactly like the analytics layer.

    Accepts ``"5"``, ``"5m"``, ``"30"`` ... and the day/week/month letters.
    Raises :class:`ContractError` for anything else — the cache never guesses.
    """
    if not isinstance(raw, str):
        raise ContractError(f"interval must be str, got {type(raw).__name__}")
    text = raw.strip()
    if not text:
        raise ContractError("interval must be non-empty")
    alias = _INTERVAL_ALIASES.get(text.lower())
    if alias is not None:
        return alias
    if _INTERVAL_RE.match(text):
        return text.upper() if text.isalpha() else text
    raise ContractError(f"unrecognised interval {raw!r}")


def normalize_symbol(raw: str) -> str:
    if not isinstance(raw, str):
        raise ContractError(f"symbol must be str, got {type(raw).__name__}")
    text = raw.strip().upper()
    if not _SYMBOL_RE.match(text):
        raise ContractError(f"unrecognised symbol {raw!r}")
    return text


def make_cache_key(
    *,
    symbol: str,
    interval: str,
    window_kind: str,
    window_spec: str,
    exchange: str = "bybit",
    category: str = "linear",
) -> str:
    """Build the canonical MDV1 cache key."""
    if window_kind not in (
        WINDOW_LATEST, WINDOW_CLOSED_LATEST, WINDOW_RANGE, WINDOW_SNAPSHOT,
    ):
        raise ContractError(f"unknown window_kind {window_kind!r}")
    if not isinstance(window_spec, str) or not window_spec:
        raise ContractError("window_spec must be a non-empty string")
    sym = "ALL" if window_kind == WINDOW_SNAPSHOT and symbol == "ALL" \
        else normalize_symbol(symbol)
    iv = INTERVAL_NONE if interval in (None, "", "none") else normalize_interval(interval)
    key = "|".join((
        MDV1_CONTRACT_VERSION, exchange.strip().lower(), category.strip().lower(),
        sym, iv, window_kind, window_spec,
    ))
    return key


def latest_spec(limit: int) -> str:
    """window_spec for a latest-N window."""
    limit = int(limit)
    if limit < 1 or limit > 1000:
        raise ContractError(f"latest limit out of bounds: {limit}")
    return f"latest:{limit}"


def range_spec(start_ms: int, end_ms: int) -> str:
    """window_spec for an inclusive historical window (ms bounds)."""
    start_ms, end_ms = int(start_ms), int(end_ms)
    if start_ms < 0 or end_ms < start_ms:
        raise ContractError(f"bad range [{start_ms}, {end_ms}]")
    return f"range:{start_ms}-{end_ms}"


# ------------------------------------------------------------------
# Contract configuration + fingerprint
# ------------------------------------------------------------------

#: Canonical default parameters.  A deployed contract file overrides these;
#: activation flags are FORBIDDEN inside the contract (Issue #253/#340 model).
DEFAULT_CONTRACT_PARAMS: dict[str, object] = {
    "mdv1_state_path": "var/state/market_data_cache_v1",
    "mdv1_tickers_ttl_s": 8.0,
    "mdv1_funding_ttl_s": 3600.0,
    "mdv1_lease_ttl_s": 30.0,
    "mdv1_max_wait_s": 30.0,
    "mdv1_retention_max_entries": 4096,
    "mdv1_retention_max_age_s": 172800.0,
}

#: Activation must live in per-consumer config, never in the contract.
FORBIDDEN_CONTRACT_KEYS = frozenset({
    "mdv1_enabled",
    "mdv1_allow_env",
    "mdv1_consumer",
    "global_bybit_rate_limiter_enabled",
    "global_bybit_rate_limiter_allow_env",
})


class ContractErrorActivation(ContractError):
    """The contract file tried to carry an activation key."""


def load_contract_params(raw: dict) -> dict[str, object]:
    """Merge a contract dict over the defaults, rejecting activation keys."""
    if not isinstance(raw, dict):
        raise ContractError("contract must be a JSON object")
    params = dict(DEFAULT_CONTRACT_PARAMS)
    for key, value in raw.items():
        if key.startswith("_"):
            continue  # commentary fields
        if key in FORBIDDEN_CONTRACT_KEYS:
            raise ContractErrorActivation(
                f"contract must not carry activation key {key!r}")
        if key not in params:
            raise ContractError(f"unknown contract key {key!r}")
        params[key] = value
    return params


def config_fingerprint(params: dict[str, object]) -> str:
    """Deterministic sha256 over the canonical contract parameters."""
    canonical = json.dumps(
        {k: params[k] for k in sorted(params)}, sort_keys=True,
        separators=(",", ":"), ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def entry_checksum(entry_without_checksum: dict) -> str:
    """Deterministic sha256 of an entry dict (the ``checksum`` field excluded)."""
    canonical = json.dumps(
        entry_without_checksum, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
