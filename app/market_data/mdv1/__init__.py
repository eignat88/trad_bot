"""SHARED_MARKET_DATA_CACHE_V1 (MDV1) — shared market-data cache.

Issue #343.  See ``docs/issue343_adr_shared_market_data_cache_v1.md`` and
``docs/issue343_data_contract_v1.md``.  Default-OFF: nothing is cached until
a consumer activates MDV1 in its own config (activation never lives in the
contract file).
"""
from app.market_data.mdv1.contract import (
    MDV1_CONTRACT_VERSION,
    ContractError,
    config_fingerprint,
    latest_spec,
    make_cache_key,
    normalize_interval,
    normalize_symbol,
    range_spec,
)
from app.market_data.mdv1.lease import SingleFlightLease, LeaseInfo
from app.market_data.mdv1.metrics import Metrics, COUNTER_NAMES
from app.market_data.mdv1.provider import (
    FundingResult,
    FUNDING_API_ERROR,
    FUNDING_INVALID,
    FUNDING_MISSING,
    FUNDING_OK,
    KlineResult,
    MarketDataCacheV1,
    MdV1Config,
    ServedMeta,
)
from app.market_data.mdv1.store import MarketDataStore, StoreConfig, StoreError

__all__ = [
    "MDV1_CONTRACT_VERSION",
    "ContractError",
    "config_fingerprint",
    "latest_spec",
    "make_cache_key",
    "normalize_interval",
    "normalize_symbol",
    "range_spec",
    "SingleFlightLease",
    "LeaseInfo",
    "Metrics",
    "COUNTER_NAMES",
    "MarketDataCacheV1",
    "MdV1Config",
    "ServedMeta",
    "KlineResult",
    "FundingResult",
    "FUNDING_OK",
    "FUNDING_MISSING",
    "FUNDING_INVALID",
    "FUNDING_API_ERROR",
    "MarketDataStore",
    "StoreConfig",
    "StoreError",
]
