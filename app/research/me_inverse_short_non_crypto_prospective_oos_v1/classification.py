"""Issue #373 — PIT instrument classification (METADATA_SYMBOL_TYPE_V1).

Research-only module.  No production PostgreSQL, no Bybit API, no network.

Policy (02 §2 п.30 / 06 §4.4 / 15 §U-01 / 23 §6)
------------------------------------------------
Classification is derived ONLY from exchange instrument metadata that was
observed point-in-time (``observed_at`` must be available at decision time).
Ticker-name heuristics (EQ ``metrics.py:23``) are forbidden for the CLASS
tier: EQUITY/ETF/COMMODITY claims must be backed by metadata fields
(``symbolType``/``baseCoin``/``underlyingTicker``/``fullName``/``name``).

METADATA_SYMBOL_TYPE_V1 token rules (work order §1):

* ``common``/``stock``/``equity`` → ``EQUITY``; ``etf`` → ``ETF``;
  ``commodity`` → ``COMMODITY``  (CLASS tier — word matches on metadata
  fields, never the symbol);
* ``crypto``/``btc``/``usdt``/``doge``/``xbt``/``linear``/``inverse``/
  ``swap``/``index`` → ``CRYPTO_PROXY``  (CRYPTO tier — contract-form and
  underlying tokens; precedent 02: "usdt-linear-inverse → CRYPTO_PROXY");
* otherwise → ``UNKNOWN``.

CLASS tier takes precedence over CRYPTO tier (an equity perp whose quote
coin is USDT stays ``EQUITY`` — the universe of the experiment).

Fail-closed (result forced to ``UNKNOWN`` / admission ``REJECTED``):
missing/blank exchange instrument identity, invalid ``contractType`` (must
be ``LinearPerpetual`` or ``LinearFutures``), invalid/unknown ``status`` or
``quoteCoin``, missing/ future ``observed_at``, stale metadata
(``now - observed_at > METADATA_FRESHNESS_MAX_S`` — 23 §6 "Stale metadata
(> 24h) → UNKNOWN"), or otherwise unknown metadata.

Delisting (``delisted`` flag or ``status == "Closed"``) keeps the computed
class but forces ``admission = REJECTED`` (23 §6: new entries blocked).

History (06 §4.4: append-only, PIT-correct) is collected by the store-free
:class:`HistoryRecorder` — immutable rows including ``effective_from``;
a contract spec change appends a NEW row; a rename appends NEW instrument
identity rows and NEVER merges contracts (23 §6, SKHYNIXUSDT/SKHYUSDT).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from . import identity, protocol

# ---------------------------------------------------------------------------
# Module-local constants (not present in protocol.py — listed in the report)
# ---------------------------------------------------------------------------

#: Classification policy id (06 §4.4 ``classification_method``).
CLASSIFICATION_METHOD = "METADATA_SYMBOL_TYPE_V1"

#: Namespace of the deterministic exchange instrument identity (23 §6:
#: "identity по symbol снапшота"; rename => NEW identity).
INSTRUMENT_IDENTITY_NAMESPACE = f"{protocol.CONTRACT_ID}|instrument_identity"

#: 23 §6: "Stale metadata (> 24h) -> classification/status -> UNKNOWN".
METADATA_FRESHNESS_MAX_S = 24 * 3600

#: Only these exchange contract types are admitted (work order §1);
#: anything else fails closed.
CONTRACT_TYPES_ALLOWED = frozenset({"LinearPerpetual", "LinearFutures"})

#: Exchange ``status`` values recognised by the model (23 §4 source A).
KNOWN_STATUSES = frozenset({"Trading", "Break", "Closed", "PreLaunch"})

#: Exchange ``quoteCoin`` values recognised by the model.
KNOWN_QUOTE_COINS = frozenset({"USDT", "USDC", "USD"})

#: Status that marks a delisted/closed contract (23 §6).
DELISTED_STATUS = "Closed"

#: CLASS-tier tokens (word matches) -> instrument class.
CLASS_TOKENS: Mapping[str, str] = MappingProxyType(
    {
        "common": "EQUITY",
        "stock": "EQUITY",
        "equity": "EQUITY",
        "etf": "ETF",
        "commodity": "COMMODITY",
    }
)

#: CRYPTO-tier tokens (substring matches) -> CRYPTO_PROXY.
CRYPTO_TOKENS: tuple[str, ...] = (
    "crypto",
    "btc",
    "usdt",
    "doge",
    "xbt",
    "linear",
    "inverse",
    "swap",
    "index",
)

#: Fields scanned by the CLASS tier (metadata only — never the symbol).
CLASS_TIER_FIELDS: tuple[str, ...] = (
    "symbol_type",
    "base_coin",
    "underlying_ticker",
    "full_name",
    "name",
)

#: Fields scanned by the CRYPTO tier (metadata + contract form).
#: ``contract_type`` is deliberately NOT scanned here: it is validated
#: separately (must be LinearPerpetual/LinearFutures) and its universal
#: "Linear*" prefix would otherwise collapse the "else -> UNKNOWN" branch.
CRYPTO_TIER_FIELDS: tuple[str, ...] = CLASS_TIER_FIELDS + (
    "symbol",
    "quote_coin",
)

#: Contract spec fields whose change constitutes a CONTRACT_CHANGE row.
SPEC_FINGERPRINT_FIELDS: tuple[str, ...] = (
    "contract_type",
    "tick_size",
    "qty_step",
    "min_notional",
    "funding_interval",
    "price_scale",
)

#: History row change kinds (append-only vocabulary).
CHANGE_INITIAL = "INITIAL"
CHANGE_CONTRACT = "CONTRACT_CHANGE"
CHANGE_RECLASSIFIED = "RECLASSIFIED"
CHANGE_DELISTING = "DELISTING"
CHANGE_RENAME_OLD = "RENAME_PREVIOUS_IDENTITY"
CHANGE_RENAME_NEW = "RENAME_NEW_IDENTITY"
CHANGE_OBSERVED = "OBSERVED"

# ---------------------------------------------------------------------------
# Instrument identity
# ---------------------------------------------------------------------------


def instrument_identity(symbol: str) -> str:
    """Deterministic exchange instrument identity (23 §6).

    Identity is derived from the snapshot ``symbol`` ONLY — never from the
    base asset.  A rename produces a NEW identity; two symbols on the same
    underlying (SKHYNIXUSDT / SKHYUSDT) are never the same contract.
    """
    norm = (symbol or "").strip().upper()
    if not norm:
        raise ValueError("instrument_identity: symbol must be non-empty")
    return identity.sha256_hex(f"{INSTRUMENT_IDENTITY_NAMESPACE}|{norm}")


# ---------------------------------------------------------------------------
# Metadata wrapper
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstrumentMeta:
    """Point-in-time exchange instrument metadata snapshot."""

    symbol: str
    observed_at: int  # epoch seconds; the PIT moment of the snapshot
    contract_type: str | None = None
    status: str | None = None
    quote_coin: str | None = None
    base_coin: str | None = None
    underlying_ticker: str | None = None
    full_name: str | None = None
    name: str | None = None
    symbol_type: str | None = None
    symbol_id: str | None = None
    market_region: str | None = None
    launch_time: int | None = None
    delisted: bool = False
    tick_size: str | None = None
    qty_step: str | None = None
    min_notional: str | None = None
    funding_interval: int | None = None
    price_scale: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, Any],
        *,
        observed_at: int | None = None,
    ) -> "InstrumentMeta":
        """Build a snapshot from a Bybit ``instruments-info``-shaped payload.

        ``observed_at`` resolution: explicit argument, then payload
        ``observed_at``, then payload ``metadata_fetched_at``.  Missing PIT
        timestamp raises ``ValueError`` (handled fail-closed by
        :func:`classify`).
        """
        if not isinstance(payload, Mapping):
            raise ValueError("instrument_meta payload must be a mapping")

        def _get(*keys: str) -> Any:
            for key in keys:
                if key in payload and payload[key] not in (None, ""):
                    return payload[key]
            return None

        obs = observed_at
        if obs is None:
            obs = _get("observed_at", "metadata_fetched_at")
        if obs is None:
            raise ValueError("instrument metadata is missing observed_at")
        obs = int(obs)

        launch = _get("launchTime", "launch_time", "launch_time_ms")
        funding = _get("fundingInterval", "funding_interval")
        price_scale = _get("priceScale", "price_scale")
        delisted = bool(_get("delisted", "isDelisted") or False)
        return cls(
            symbol=str(_get("symbol", "Symbol") or ""),
            observed_at=obs,
            contract_type=_get("contractType", "contract_type"),
            status=_get("status", "tradingStatus", "trading_status"),
            quote_coin=_get("quoteCoin", "quote_coin"),
            base_coin=_get("baseCoin", "base_coin"),
            underlying_ticker=_get("underlyingTicker", "underlying_ticker"),
            full_name=_get("fullName", "full_name"),
            name=_get("name"),
            symbol_type=_get("symbolType", "symbol_type"),
            symbol_id=_get("symbolId", "symbol_id"),
            market_region=_get("marketRegion", "market_region"),
            launch_time=None if launch is None else int(launch),
            delisted=delisted,
            tick_size=_get("tickSize", "tick_size"),
            qty_step=_get("qtyStep", "qty_step"),
            min_notional=_get("minNotional", "min_notional"),
            funding_interval=None if funding is None else int(funding),
            price_scale=None if price_scale is None else int(price_scale),
            raw=MappingProxyType(dict(payload)),
        )


def spec_fingerprint(meta: InstrumentMeta) -> str:
    """Deterministic fingerprint of the contract SPEC (not lifecycle)."""
    parts = []
    for name in SPEC_FINGERPRINT_FIELDS:
        value = getattr(meta, name)
        parts.append("" if value is None else str(value))
    return identity.sha256_hex("|".join(parts))


# ---------------------------------------------------------------------------
# Classification result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Classification:
    """PIT classification of one instrument metadata snapshot."""

    symbol: str
    instrument_id: str
    result: str  # protocol.INSTRUMENT_CLASSES
    admission: str  # ALLOWED | REJECTED
    provenance: Mapping[str, Any]
    observed_at: int
    decision_time: int
    reason: str
    delisted: bool
    spec_fingerprint: str

    @property
    def allowed(self) -> bool:
        return self.admission == "ALLOWED"


def _fail_closed(
    meta: InstrumentMeta | None,
    *,
    decision_time: int,
    reason: str,
) -> Classification:
    symbol = meta.symbol if meta is not None else ""
    observed_at = meta.observed_at if meta is not None else 0
    return Classification(
        symbol=symbol,
        instrument_id=instrument_identity(symbol) if symbol else "",
        result="UNKNOWN",
        admission=protocol.CLASS_ADMISSION["UNKNOWN"],
        provenance=MappingProxyType(
            {
                "method": CLASSIFICATION_METHOD,
                "rule": "FAIL_CLOSED",
                "fail_closed_reason": reason,
                "observed_at": observed_at,
                "decision_time": decision_time,
            }
        ),
        observed_at=observed_at,
        decision_time=decision_time,
        reason=reason,
        delisted=bool(meta.delisted) if meta is not None else False,
        spec_fingerprint=spec_fingerprint(meta) if meta is not None else "",
    )


def _words(value: str) -> Sequence[str]:
    return [w for w in re.split(r"[^a-z0-9]+", value.lower()) if w]


def _classify_tokens(meta: InstrumentMeta) -> tuple[str, str, str, str]:
    """Return ``(result, rule, matched_token, matched_field)``."""
    # CLASS tier: word matches on metadata fields only (no symbol).
    for fname in CLASS_TIER_FIELDS:
        value = getattr(meta, fname)
        if not value:
            continue
        for word in _words(str(value)):
            if word in CLASS_TOKENS:
                return (
                    CLASS_TOKENS[word],
                    "CLASS_TOKEN",
                    word,
                    fname,
                )
    # CRYPTO tier: substring matches incl. contract form (02 precedent:
    # usdt/linear/inverse => CRYPTO_PROXY).
    for fname in CRYPTO_TIER_FIELDS:
        value = getattr(meta, fname)
        if not value:
            continue
        lowered = str(value).lower()
        for token in CRYPTO_TOKENS:
            if token in lowered:
                return (
                    "CRYPTO_PROXY",
                    "CRYPTO_TOKEN",
                    token,
                    fname,
                )
    return ("UNKNOWN", "NO_TOKEN_MATCH", "", "")


def classify(
    instrument_meta: InstrumentMeta | Mapping[str, Any],
    now: int | None = None,
) -> Classification:
    """Classify one instrument metadata snapshot at a point in time.

    ``now`` is the decision time used for the freshness check (23 §6: stale
    metadata > ``METADATA_FRESHNESS_MAX_S`` => fail-closed ``UNKNOWN``).
    When ``now`` is omitted the decision is taken at ``observed_at``.

    Never raises for data problems: unknown/invalid metadata yields the
    fail-closed ``UNKNOWN`` classification with the reason recorded in the
    provenance.
    """
    meta: InstrumentMeta | None
    try:
        if isinstance(instrument_meta, InstrumentMeta):
            meta = instrument_meta
        else:
            meta = InstrumentMeta.from_payload(instrument_meta)
    except (ValueError, TypeError, KeyError) as exc:
        decision_time = int(now) if now is not None else 0
        return _fail_closed(
            None,
            decision_time=decision_time,
            reason=f"METADATA_INVALID: {exc}",
        )

    decision_time = int(now) if now is not None else meta.observed_at

    # --- fail-closed validation -----------------------------------------
    if not (meta.symbol or "").strip():
        return _fail_closed(
            meta, decision_time=decision_time, reason="INSTRUMENT_IDENTITY_MISSING"
        )
    if meta.observed_at is None or meta.observed_at <= 0:
        return _fail_closed(
            meta, decision_time=decision_time, reason="METADATA_OBSERVED_AT_MISSING"
        )
    if meta.observed_at > decision_time:
        return _fail_closed(
            meta, decision_time=decision_time, reason="METADATA_FROM_FUTURE"
        )
    if decision_time - meta.observed_at > METADATA_FRESHNESS_MAX_S:
        return _fail_closed(
            meta, decision_time=decision_time, reason="METADATA_STALE"
        )
    if meta.contract_type not in CONTRACT_TYPES_ALLOWED:
        return _fail_closed(
            meta, decision_time=decision_time, reason="CONTRACT_TYPE_INVALID"
        )
    if meta.status not in KNOWN_STATUSES:
        return _fail_closed(
            meta, decision_time=decision_time, reason="STATUS_INVALID"
        )
    if meta.quote_coin not in KNOWN_QUOTE_COINS:
        return _fail_closed(
            meta, decision_time=decision_time, reason="QUOTE_COIN_INVALID"
        )

    # --- token classification -------------------------------------------
    result, rule, matched_token, matched_field = _classify_tokens(meta)
    delisted = bool(meta.delisted) or meta.status == DELISTED_STATUS
    admission = protocol.CLASS_ADMISSION[result]
    if delisted:
        admission = "REJECTED"
        reason = "INSTRUMENT_DELISTED"
    else:
        reason = (
            f"{rule}:{matched_token}@{matched_field}"
            if matched_token
            else f"{rule}"
        )

    provenance: dict[str, Any] = {
        "method": CLASSIFICATION_METHOD,
        "rule": rule,
        "matched_token": matched_token,
        "matched_field": matched_field,
        "fields_scanned": {
            "class_tier": list(CLASS_TIER_FIELDS),
            "crypto_tier": list(CRYPTO_TIER_FIELDS),
        },
        "contract_type": meta.contract_type,
        "status": meta.status,
        "quote_coin": meta.quote_coin,
        "symbol_type": meta.symbol_type,
        "symbol_id": meta.symbol_id,
        "base_coin": meta.base_coin,
        "underlying_ticker": meta.underlying_ticker,
        "observed_at": meta.observed_at,
        "decision_time": decision_time,
        "freshness_max_s": METADATA_FRESHNESS_MAX_S,
        "fresh_at_decision": True,
        "delisted": delisted,
        "fail_closed_reason": None,
    }
    return Classification(
        symbol=meta.symbol.strip(),
        instrument_id=instrument_identity(meta.symbol),
        result=result,
        admission=admission,
        provenance=MappingProxyType(provenance),
        observed_at=meta.observed_at,
        decision_time=decision_time,
        reason=reason,
        delisted=delisted,
        spec_fingerprint=spec_fingerprint(meta),
    )


# ---------------------------------------------------------------------------
# Append-only classification history (store-free)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HistoryRow:
    """One immutable append-only classification history row (06 §4.4)."""

    history_seq: int
    instrument_id: str
    symbol: str
    result: str
    admission: str
    provenance: Mapping[str, Any]
    observed_at: int
    effective_from: int
    recorded_at: int
    change_kind: str
    spec_fingerprint: str
    reason: str
    previous_instrument_id: str | None = None


@dataclass(frozen=True)
class RenameRecord:
    """Result of a rename (23 §6): NEW instrument identity, never merged."""

    old_symbol: str
    new_symbol: str
    old_instrument_id: str
    new_instrument_id: str
    effective_from: int
    provenance: Mapping[str, Any]
    same_contract: bool = False  # NEVER the same contract identity
    merged: bool = False  # NEVER merged
    history_rows: tuple[HistoryRow, ...] = ()


class HistoryRecorder:
    """Store-free append-only collector of immutable classification rows.

    Invariants:
    * ``record`` / ``rename`` only APPEND — no update, no delete;
    * rows are frozen dataclasses and their provenance is immutable;
    * ``history_seq`` strictly increases;
    * a contract spec change appends a NEW ``CONTRACT_CHANGE`` row;
    * a rename appends a ``RENAME_PREVIOUS_IDENTITY`` row (old identity) and
      a ``RENAME_NEW_IDENTITY`` row (new identity) — old rows stay under the
      old identity forever.
    """

    def __init__(self) -> None:
        self._rows: list[HistoryRow] = []

    # -- append-only writes ---------------------------------------------
    def record(
        self,
        classification: Classification,
        *,
        effective_from: int | None = None,
        change_kind: str | None = None,
        previous_instrument_id: str | None = None,
    ) -> HistoryRow:
        prior = [
            row
            for row in self._rows
            if row.instrument_id == classification.instrument_id
        ]
        if change_kind is None:
            if not prior:
                change_kind = CHANGE_INITIAL
            elif classification.delisted and not any(
                row.change_kind == CHANGE_DELISTING for row in prior
            ):
                change_kind = CHANGE_DELISTING
            elif prior[-1].spec_fingerprint != classification.spec_fingerprint:
                change_kind = CHANGE_CONTRACT
            elif prior[-1].result != classification.result:
                change_kind = CHANGE_RECLASSIFIED
            else:
                change_kind = CHANGE_OBSERVED
        row = HistoryRow(
            history_seq=len(self._rows) + 1,
            instrument_id=classification.instrument_id,
            symbol=classification.symbol,
            result=classification.result,
            admission=classification.admission,
            provenance=MappingProxyType(dict(classification.provenance)),
            observed_at=classification.observed_at,
            effective_from=(
                classification.observed_at
                if effective_from is None
                else int(effective_from)
            ),
            recorded_at=classification.decision_time,
            change_kind=change_kind,
            spec_fingerprint=classification.spec_fingerprint,
            reason=classification.reason,
            previous_instrument_id=previous_instrument_id,
        )
        self._rows.append(row)  # append-only
        return row

    def rename(
        self,
        old_symbol: str,
        new_symbol: str,
        *,
        at_time: int | None = None,
    ) -> RenameRecord:
        """RENAME support (23 §6).

        Preserves provenance of the old symbol and creates a NEW instrument
        identity for the new symbol — the same base asset is NEVER treated as
        the same contract (SKHYNIXUSDT / SKHYUSDT precedent).
        """
        old_norm = (old_symbol or "").strip()
        new_norm = (new_symbol or "").strip()
        if not old_norm or not new_norm:
            raise ValueError("rename: symbols must be non-empty")
        if old_norm == new_norm:
            raise ValueError("rename: old and new symbols are identical")
        prior = [row for row in self._rows if row.symbol == old_norm]
        if not prior:
            raise KeyError(f"rename: unknown old symbol {old_norm!r}")
        prev = prior[-1]
        effective_from = prev.observed_at if at_time is None else int(at_time)
        old_id = instrument_identity(old_norm)
        new_id = instrument_identity(new_norm)
        if old_id == new_id:  # pragma: no cover - guarded by symbol inequality
            raise ValueError("rename: identity collision")

        preserved = dict(prev.provenance)
        preserved["provenance_preserved_from"] = (
            f"{old_norm}#{prev.history_seq}"
        )
        preserved["renamed_from"] = old_norm
        preserved["renamed_from_instrument_id"] = old_id

        row_old = HistoryRow(
            history_seq=len(self._rows) + 1,
            instrument_id=old_id,
            symbol=old_norm,
            result=prev.result,
            admission=prev.admission,
            provenance=MappingProxyType(dict(prev.provenance)),
            observed_at=prev.observed_at,
            effective_from=effective_from,
            recorded_at=effective_from,
            change_kind=CHANGE_RENAME_OLD,
            spec_fingerprint=prev.spec_fingerprint,
            reason=f"RENAMED_TO:{new_norm}",
            previous_instrument_id=None,
        )
        self._rows.append(row_old)
        row_new = HistoryRow(
            history_seq=len(self._rows) + 1,
            instrument_id=new_id,
            symbol=new_norm,
            result=prev.result,
            admission=prev.admission,
            provenance=MappingProxyType(preserved),
            observed_at=prev.observed_at,
            effective_from=effective_from,
            recorded_at=effective_from,
            change_kind=CHANGE_RENAME_NEW,
            spec_fingerprint=prev.spec_fingerprint,
            reason=f"RENAMED_FROM:{old_norm}",
            previous_instrument_id=old_id,
        )
        self._rows.append(row_new)
        return RenameRecord(
            old_symbol=old_norm,
            new_symbol=new_norm,
            old_instrument_id=old_id,
            new_instrument_id=new_id,
            effective_from=effective_from,
            provenance=MappingProxyType(preserved),
            history_rows=(row_old, row_new),
        )

    # -- read-only views -------------------------------------------------
    def history(
        self,
        symbol: str | None = None,
        instrument_id: str | None = None,
    ) -> tuple[HistoryRow, ...]:
        rows: Sequence[HistoryRow] = self._rows
        if symbol is not None:
            rows = [row for row in rows if row.symbol == symbol]
        if instrument_id is not None:
            rows = [row for row in rows if row.instrument_id == instrument_id]
        return tuple(rows)

    def latest(self, symbol: str) -> HistoryRow | None:
        rows = [row for row in self._rows if row.symbol == symbol]
        return rows[-1] if rows else None

    def __len__(self) -> int:
        return len(self._rows)
