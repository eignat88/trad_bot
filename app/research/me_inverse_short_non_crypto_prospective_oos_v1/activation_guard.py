"""Issue #373 — activation guard (Phase 06.7): DISABLED by default.

Research / paper / prospective only.  The prospective contour must remain
inactive until an authorized activation packet exists.  While the guard is
``DISABLED`` (the frozen default — ``protocol.ACTIVATION_STATE``) it blocks:

1. **new prospective positions** (admission hold, zero ``position_ledger``
   rows — I-08);
2. **auto-activation** — activation can never flip on automatically; only an
   explicit administrative packet may enable it;
3. **freeze-timestamp creation without administrative permission**
   (require-approved style: an unratified use raises, never a silent default);
4. **historical backfill** (``BACKFILL_REFUSED`` — pre-freeze events are never
   "collected" retroactively).

The protocol fingerprint stays ``None`` while ``protocol.FREEZE_TIMESTAMP`` is
``None`` (unfrozen protocol) — verified by :meth:`ActivationGuard.protocol_fingerprint`
which mirrors :func:`protocol.protocol_fingerprint`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from . import protocol
from .protocol import (
    ACTIVATION_STATE,
    ACTIVATION_STATE_DISABLED,
    FREEZE_TIMESTAMP,
    UnapprovedParameterError,
    require_approved,
)

# ---------------------------------------------------------------------------
# Module-local constants (listed in the delivery report)
# ---------------------------------------------------------------------------

#: Only an explicit administrative activation packet may change the state.
ACTIVATION_STATE_ENABLED = "ENABLED"

#: Guard verdicts (stable strings for logs/telemetry).
BLOCK_NEW_POSITIONS = "BLOCK_NEW_POSITIONS"
BLOCK_AUTO_ACTIVATION = "BLOCK_AUTO_ACTIVATION"
BLOCK_FREEZE_TIMESTAMP = "BLOCK_FREEZE_TIMESTAMP"
BLOCK_HISTORICAL_BACKFILL = "BLOCK_HISTORICAL_BACKFILL"


class ActivationDisabledError(RuntimeError):
    """Raised when an action is attempted while the guard is DISABLED."""


class AutoActivationForbidden(RuntimeError):
    """Automatic activation is forbidden in every state (explicit only)."""


@dataclass(frozen=True)
class ActivationPacket:
    """Administrative activation packet (freeze packet).

    Explicit and administrative — no automatic path constructs this with
    approval.  No credentials ever live in the packet (or in this module).
    """

    administrative_permission: bool = False
    approved_by: Optional[str] = None
    requested_state: str = ACTIVATION_STATE_ENABLED
    #: Owner-ratified parameter supply (D-1/Q-13/Q-14) keyed by parameter name.
    ratified_parameters: tuple = ()


class ActivationGuard:
    """Fail-closed activation boundary of the runtime (07 §3, I-08)."""

    def __init__(
        self,
        state: str = ACTIVATION_STATE,
        freeze_timestamp: Optional[str] = FREEZE_TIMESTAMP,
    ) -> None:
        self.state = state
        self.freeze_timestamp = freeze_timestamp

    # -- state -------------------------------------------------------------

    @property
    def is_enabled(self) -> bool:
        return self.state == ACTIVATION_STATE_ENABLED

    @property
    def is_disabled(self) -> bool:
        return self.state == ACTIVATION_STATE_DISABLED

    # -- the four blocks ---------------------------------------------------

    def allow_new_positions(self) -> bool:
        """(1) New prospective positions — blocked while DISABLED."""
        return self.is_enabled

    def require_new_positions_allowed(self) -> None:
        if not self.allow_new_positions():
            raise ActivationDisabledError(
                "activation guard DISABLED: new prospective positions are blocked"
            )

    def allow_auto_activation(self) -> bool:
        """(2) Auto-activation — never allowed (explicit admin packet only)."""
        return False

    def enable(self, packet: ActivationPacket) -> None:
        """The ONLY activation path; auto-activation is forbidden.

        Requires an explicit administrative packet; anything else raises.
        """
        if not self.allow_auto_activation():
            pass  # auto path is structurally forbidden; explicit packet below
        if not packet.administrative_permission or not packet.approved_by:
            raise AutoActivationForbidden(
                "activation requires an explicit administrative packet; "
                "auto-activation is forbidden"
            )
        if not self.allow_freeze_timestamp(packet):
            raise UnapprovedParameterError(
                "activation refused: administrative permission for the freeze "
                "timestamp is missing"
            )
        self.state = ACTIVATION_STATE_ENABLED

    def allow_freeze_timestamp(self, packet: Optional[ActivationPacket] = None) -> bool:
        """(3) Freeze-timestamp creation needs administrative permission."""
        return bool(packet is not None and packet.administrative_permission)

    def create_freeze_timestamp(
        self, packet: Optional[ActivationPacket], requested_at: str
    ) -> str:
        """Create the protocol freeze timestamp (require-approved style).

        Without administrative permission this raises
        :class:`protocol.UnapprovedParameterError` — the runtime NEVER
        substitutes an arbitrary default.
        """
        if not self.allow_freeze_timestamp(packet):
            raise UnapprovedParameterError(
                "freeze timestamp creation requires administrative permission "
                "(require_approved-style; no silent default)"
            )
        # Unapproved parameters must be ratified in the packet before freeze.
        if packet is not None and packet.ratified_parameters:
            for name, value in packet.ratified_parameters:
                if value is None or value is False:
                    raise UnapprovedParameterError(
                        f"parameter {name!r} not ratified in the activation packet"
                    )
        self.freeze_timestamp = requested_at
        return requested_at

    def allow_historical_backfill(self) -> bool:
        """(4) Historical backfill — always blocked (BACKFILL_REFUSED)."""
        return False

    def require_no_backfill(self) -> None:
        if not self.allow_historical_backfill():
            raise ActivationDisabledError(
                "historical backfill is forbidden (BACKFILL_REFUSED): pre-freeze "
                "events are never collected retroactively"
            )

    # -- protocol fingerprint ----------------------------------------------

    def protocol_fingerprint(self) -> Optional[str]:
        """Mirror of :func:`protocol.protocol_fingerprint`.

        ``None`` while the freeze is pending (``FREEZE_TIMESTAMP is None``) —
        the manifest mirrors this state.  While the guard's own freeze
        timestamp is ``None`` the fingerprint MUST stay ``None`` even if the
        guard is somehow enabled, so an unfrozen protocol can never claim a
        frozen identity.  Once an authorized freeze packet supplies the freeze
        timestamp, the fingerprint is the same SHA-256 descriptor algorithm as
        ``protocol.protocol_fingerprint`` (computed locally because the frozen
        protocol module is immutable).
        """
        if self.freeze_timestamp is None:
            return None
        return _fingerprint_descriptor()

    def require_approved_parameter(self, name: str):
        """require_approved-style access to unapproved parameters (Q-13/Q-14)."""
        return require_approved(name)


def _fingerprint_descriptor() -> str:
    """Same descriptor algorithm as ``protocol.protocol_fingerprint``."""
    import hashlib

    descriptor = "|".join(
        [
            f"{protocol.SOURCE_IDENTITY_NAMESPACE}",
            protocol.PROTOCOL_VERSION,
            f"route={protocol.ROUTE_PRE_SCORING_SOURCE}",
            f"variants={','.join(protocol.VARIANTS)}",
            f"overlap={protocol.OVERLAP_SWEEP_S}",
            f"gap_threshold={protocol.GAP_TEMPORARY_THRESHOLD_S}",
        ]
    )
    return hashlib.sha256(descriptor.encode("utf-8")).hexdigest()
