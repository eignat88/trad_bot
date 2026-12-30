"""Issue #373 — deterministic identity derivations (I-2/I-5).

All business keys are deterministic SHA-256 derivations from normalized
identities, mirroring the upstream ``ME_UPSTREAM_SOURCE_V1`` convention:

    key = SHA256(namespace | normalized payload)

Identity NEVER embeds contour properties (protocol fingerprint, freeze
timestamp) and never embeds mutable metadata (rename → new instrument
identity, 23_non_crypto_trading_session_contract.md §6).
"""
from __future__ import annotations

import hashlib

from .protocol import CONTRACT_ID, SOURCE_IDENTITY_NAMESPACE

#: Contour-side key namespaces (event-key compatibility envelope).
POSITION_NS = f"{CONTRACT_ID}|position"
EVENT_STATE_NS = f"{CONTRACT_ID}|event_state"
ADMISSION_NS = f"{CONTRACT_ID}|admission"
OBLIGATION_NS = f"{CONTRACT_ID}|funding_obligation"
SETTLEMENT_NS = f"{CONTRACT_ID}|funding_settlement"


def sha256_hex(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _norm(*parts: object) -> str:
    return "|".join("" if p is None else str(p).strip() for p in parts)


def validate_source_event_key(source_event_key: str) -> None:
    """Identity validation of a canonical-source event key (I-5).

    Accepts only the upstream namespace shape
    ``SHA256 hex`` derived from ``ME_UPSTREAM_SOURCE_V1``; keys from any
    other stream (OOS2 V2 / V3) are rejected as non-canonical.
    """
    key = (source_event_key or "").strip()
    if len(key) != 64 or any(c not in "0123456789abcdef" for c in key.lower()):
        raise ValueError(f"malformed source_event_key: {source_event_key!r}")


def recompute_source_event_key(normalized_identity: str) -> str:
    """Recompute the upstream key from its normalized original identity.

    ``normalized_identity`` is the exact normalization produced by the
    upstream capture (``me_upstream_source_v1/identity.py``).  Used by the
    reader's identity validation: a stored key that does not match the
    recomputation is quarantined, never silently accepted.
    """
    return sha256_hex(f"{SOURCE_IDENTITY_NAMESPACE}|{normalized_identity}")


def position_key(
    contract_symbol: str,
    instrument_id: str,
    opened_at_ms: int,
    entry_source_event_key: str,
    variant: str,
) -> str:
    """Business key of one position (one per variant per entry event)."""
    return sha256_hex(
        _norm(POSITION_NS, contract_symbol, instrument_id, opened_at_ms, entry_source_event_key, variant)
    )


def event_state_key(source_event_key: str, variant: str) -> str:
    return sha256_hex(_norm(EVENT_STATE_NS, source_event_key, variant))


def admission_decision_key(source_event_key: str, variant: str) -> str:
    return sha256_hex(_norm(ADMISSION_NS, source_event_key, variant))


def funding_obligation_key(position_key_: str, funding_timestamp_ms: int) -> str:
    """The funding business key (I-1): one obligation per position period."""
    return sha256_hex(_norm(OBLIGATION_NS, position_key_, funding_timestamp_ms))


def funding_settlement_key(position_key_: str, funding_timestamp_ms: int) -> str:
    """One primary posting per obligation (I-1)."""
    return sha256_hex(_norm(SETTLEMENT_NS, position_key_, funding_timestamp_ms))
