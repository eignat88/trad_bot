"""ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1.

Independent, research-only, paper-only, prospective-only runtime for the four
entry-quality variants A / C / J / K of ``ME_LONG_V2_INVERSE_SHORT_OOS2_V2``.

* source   — a single shared ``PRE_FILTER_SOURCE`` stream, independent of
             admission and of the working paper/live contour;
* features — point-in-time VWAP120 Distance, Upper Wick Ratio and Signal Age,
             versioned and immutable;
* admission— frozen guard order, ``FILTER_REJECTED`` terminal,
             ``RETRY_UNTIL_TTL``, ``SOURCE_BLOCKED`` at TTL;
* portfolios — fully isolated per variant, identical starting state;
* capture  — Execution Observation Capture with bounded retention;
* activation — OFF by default; freeze timestamp set only by authorised
             activation.

Nothing here changes any existing strategy, scanner gate, OOS, or live
execution, and no result from the historical Replay is used to promote
anything to live.
"""
from __future__ import annotations

from .constants import EXPERIMENT_ID, PROTOCOL_VERSION, VARIANT_IDS
from .protocol import effective_config, manifest, protocol_fingerprint

__all__ = [
    "EXPERIMENT_ID",
    "PROTOCOL_VERSION",
    "VARIANT_IDS",
    "effective_config",
    "manifest",
    "protocol_fingerprint",
]
