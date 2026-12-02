"""MDV1 bar-row normalization — one canonical row shape at the boundary.

Codex review finding P1 (candle normalization): the real ``BybitClient``
returns ``app.models.Candle`` FROZEN DATACLASS objects from
``get_klines()`` / ``get_klines_range()`` — not plain lists.  Indexing
(``bar[0]``) or iterating (``list(bar)``) such an object raises
``TypeError``, so every MDV1 surface that touches raw bars must normalize
them first.  This module is the ONE place that knows the accepted input
shapes; everything downstream works with canonical rows.

Accepted input shapes (all normalized to a canonical row):

* ``app.models.Candle``-like objects — any object carrying the attributes
  ``timestamp``/``open``/``high``/``low``/``close``/``volume`` (an optional
  ``turnover`` attribute is preserved on request);
* raw Bybit kline rows — sequences ``[open_ts, o, h, l, c, v, turnover?,
  ...]`` (extra trailing fields such as turnover are dropped unless
  ``keep_turnover`` is set);
* already-canonical rows and ``dict`` rows with those keys.

Canonical row: ``[int open_ts_ms, float open, float high, float low,
float close, float volume]`` (plus ``float turnover`` when requested and
present).  Normalization is STRICT: an unparseable row raises — the cache
never fabricates a bar and never silently drops one (a silent drop would
mask a missing candle).

This module is PURE: no I/O, no clock, no network.
"""
from __future__ import annotations

from typing import Any

#: attribute names of the canonical bar shape on ``app.models.Candle``.
_ATTR_KEYS = ("timestamp", "open", "high", "low", "close", "volume")
_DICT_KEYS = ("timestamp", "open", "high", "low", "close", "volume")


class BarRowError(ValueError):
    """A bar row violated the canonical shape (fail-closed, never fixed)."""


def bar_open_ts(bar: Any) -> int:
    """Open timestamp of a bar row (any accepted shape)."""
    if hasattr(bar, "timestamp") and not isinstance(bar, (list, tuple, dict)):
        try:
            return int(bar.timestamp)
        except (TypeError, ValueError, OverflowError) as exc:
            raise BarRowError(f"unparseable bar open ts: {bar!r}") from exc
    if isinstance(bar, dict):
        try:
            return int(bar["timestamp"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise BarRowError(f"unparseable bar open ts: {bar!r}") from exc
    if isinstance(bar, (list, tuple)):
        if not bar:
            raise BarRowError("empty bar row")
        try:
            return int(bar[0])
        except (TypeError, ValueError, OverflowError) as exc:
            raise BarRowError(f"unparseable bar open ts: {bar!r}") from exc
    raise BarRowError(f"unsupported bar row type: {type(bar).__name__}")


def normalize_bar_row(bar: Any, *, keep_turnover: bool = False) -> list[Any]:
    """Normalize one bar row to ``[ts, o, h, l, c, v(, turnover)]``.

    ``keep_turnover=True`` appends the turnover field ONLY when the source
    actually carries it (raw row of 7+ elements or an object/dict with a
    turnover value) — a Candle-shaped source has no turnover and the field
    is then ABSENT (never fabricated as 0.0).
    """
    turnover: float | None = None
    if hasattr(bar, "timestamp") and not isinstance(bar, (list, tuple, dict)):
        try:
            values = [getattr(bar, name) for name in _ATTR_KEYS]
        except AttributeError as exc:
            raise BarRowError(f"bar object missing fields: {bar!r}") from exc
        if keep_turnover and getattr(bar, "turnover", None) is not None:
            turnover = float(bar.turnover)
    elif isinstance(bar, dict):
        try:
            values = [bar[key] for key in _DICT_KEYS]
        except KeyError as exc:
            raise BarRowError(f"bar dict missing fields: {bar!r}") from exc
        if keep_turnover and bar.get("turnover") is not None:
            turnover = float(bar["turnover"])
    elif isinstance(bar, (list, tuple)):
        if len(bar) < 6:
            raise BarRowError(f"bar row too short: {bar!r}")
        values = list(bar[:6])
        if keep_turnover and len(bar) > 6 and bar[6] is not None:
            turnover = float(bar[6])
    else:
        raise BarRowError(f"unsupported bar row type: {type(bar).__name__}")

    try:
        row: list[Any] = [int(values[0])]
        row.extend(float(value) for value in values[1:6])
        if turnover is not None:
            row.append(float(turnover))
    except (TypeError, ValueError, OverflowError) as exc:
        raise BarRowError(f"unparseable bar row: {bar!r}") from exc
    return row


def normalize_bar_rows(
    bars: Any, *, keep_turnover: bool = False,
) -> list[list[Any]]:
    """Normalize an iterable of bar rows (strict: one bad row raises)."""
    if bars is None:
        return []
    try:
        iterator = iter(bars)
    except TypeError as exc:
        raise BarRowError(f"bar payload is not iterable: {bars!r}") from exc
    return [normalize_bar_row(bar, keep_turnover=keep_turnover)
            for bar in iterator]


__all__ = ["BarRowError", "bar_open_ts", "normalize_bar_row",
           "normalize_bar_rows"]
