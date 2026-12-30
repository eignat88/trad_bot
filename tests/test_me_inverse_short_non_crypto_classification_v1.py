"""Issue #373 — PIT instrument classification tests (METADATA_SYMBOL_TYPE_V1).

Scope: app/research/me_inverse_short_non_crypto_prospective_oos_v1/classification.py
Coverage: mandatory SKHYNIXUSDT/SKHYUSDT rename fixture (23 §6), class
admission table (protocol.CLASS_ADMISSION), fail-closed unknown/stale
metadata, append-only history invariants, contract-change detection,
delisting.  Research-only: no PostgreSQL, no Bybit API, no network.
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import protocol
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.classification import (
    CHANGE_CONTRACT,
    CHANGE_DELISTING,
    CHANGE_INITIAL,
    CHANGE_RENAME_NEW,
    CHANGE_RENAME_OLD,
    CLASSIFICATION_METHOD,
    METADATA_FRESHNESS_MAX_S,
    HistoryRecorder,
    InstrumentMeta,
    classify,
    instrument_identity,
    spec_fingerprint,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "rename_skhynix.json"

T0 = 1_767_000_000


def meta_payload(**overrides):
    """Class-tier fixture: an equity perp (AAPL) with full metadata."""
    payload = {
        "symbol": "AAPLUSDT",
        "symbolId": "1000AAPLUSDT",
        "contractType": "LinearPerpetual",
        "status": "Trading",
        "symbolType": "stock",
        "marketRegion": "US",
        "baseCoin": "AAPL",
        "quoteCoin": "USDT",
        "underlyingTicker": "AAPL",
        "fullName": "Apple Inc Common Stock",
        "name": "AAPLUSDT",
        "launchTime": T0 - 86_400,
        "tickSize": "0.01",
        "qtyStep": "0.1",
        "minNotional": "5",
        "fundingInterval": 60,
        "priceScale": 2,
    }
    payload.update(overrides)
    return payload


def neutral_payload(**overrides):
    """Metadata with NO class-tier tokens (for CRYPTO/UNKNOWN cases)."""
    payload = {
        "symbol": "FOOUSDT",
        "symbolId": "1000FOOUSDT",
        "contractType": "LinearPerpetual",
        "status": "Trading",
        "symbolType": None,
        "marketRegion": None,
        "baseCoin": "FOO",
        "quoteCoin": "USDT",
        "underlyingTicker": "FOO",
        "fullName": "Foo Widget",
        "name": "FOO",
        "launchTime": T0 - 86_400,
        "tickSize": "0.01",
        "qtyStep": "0.1",
        "minNotional": "5",
        "fundingInterval": 60,
        "priceScale": 2,
    }
    payload.update(overrides)
    return payload


def classify_payload(payload, now=None):
    observed_at = payload.get("observed_at", T0)
    meta = InstrumentMeta.from_payload(payload, observed_at=observed_at)
    return classify(meta, now=now if now is not None else observed_at)


# ===========================================================================
# MANDATORY: SKHYNIXUSDT / SKHYUSDT rename fixture end-to-end (U-13, 23 §6)
# ===========================================================================


class TestRenameFixtureSkhynix:
    def test_fixture_present_and_shaped(self):
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        assert fixture["rename"]["old_symbol"] == "SKHYNIXUSDT"
        assert fixture["rename"]["new_symbol"] == "SKHYUSDT"
        # two snapshots + a spec change
        assert len(fixture["snapshots"]) == 2
        assert fixture["spec_change"]["field"] == "tickSize"

    def test_rename_pair_end_to_end(self):
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        snap1, snap2 = fixture["snapshots"]
        old_symbol = fixture["rename"]["old_symbol"]
        new_symbol = fixture["rename"]["new_symbol"]

        recorder = HistoryRecorder()

        # 1) classify the OLD symbol snapshot (PIT)
        c1 = classify(
            InstrumentMeta.from_payload(snap1["payload"], observed_at=snap1["observed_at"]),
            now=snap1["observed_at"],
        )
        assert c1.result == "EQUITY"
        assert c1.admission == protocol.CLASS_ADMISSION["EQUITY"] == "ALLOWED"
        assert c1.symbol == old_symbol
        assert c1.provenance["matched_token"] == "stock"
        assert c1.provenance["matched_field"] == "symbol_type"
        row1 = recorder.record(c1)
        assert row1.change_kind == CHANGE_INITIAL
        assert row1.effective_from == snap1["observed_at"]

        # 2) rename: NEW instrument identity, provenance preserved (23 §6)
        ren = recorder.rename(
            old_symbol, new_symbol, at_time=fixture["rename"]["at_time"]
        )
        assert ren.old_instrument_id == instrument_identity(old_symbol)
        assert ren.new_instrument_id == instrument_identity(new_symbol)
        assert ren.new_instrument_id != ren.old_instrument_id
        assert ren.same_contract is False  # never the same contract
        assert ren.merged is False  # never merged
        assert ren.history_rows[0].change_kind == CHANGE_RENAME_OLD
        assert ren.history_rows[1].change_kind == CHANGE_RENAME_NEW
        assert ren.history_rows[1].previous_instrument_id == ren.old_instrument_id
        # provenance preserved (copied, not regenerated)
        assert ren.provenance["matched_token"] == dict(row1.provenance)["matched_token"]
        assert ren.provenance["provenance_preserved_from"] == f"{old_symbol}#1"
        assert ren.provenance["renamed_from"] == old_symbol

        # 3) classify the NEW symbol snapshot — new identity, spec change row
        c2 = classify(
            InstrumentMeta.from_payload(snap2["payload"], observed_at=snap2["observed_at"]),
            now=snap2["observed_at"],
        )
        assert c2.result == "EQUITY"
        assert c2.admission == "ALLOWED"
        assert c2.instrument_id == ren.new_instrument_id
        assert c2.instrument_id != ren.old_instrument_id
        row4 = recorder.record(c2)
        assert row4.change_kind == CHANGE_CONTRACT  # tickSize 0.01 -> 0.001
        assert row4.effective_from == snap2["observed_at"]

        # 4) append-only history invariants across the whole pair
        rows = recorder.history()
        assert [row.change_kind for row in rows] == fixture["expectations"][
            "history_change_kinds"
        ]
        assert [row.history_seq for row in rows] == [1, 2, 3, 4]
        assert rows[0].instrument_id == rows[1].instrument_id == ren.old_instrument_id
        assert rows[2].instrument_id == rows[3].instrument_id == ren.new_instrument_id
        # old identity keeps its own rows — no automatic merging
        assert len(recorder.history(instrument_id=ren.old_instrument_id)) == 2
        assert len(recorder.history(instrument_id=ren.new_instrument_id)) == 2
        # spec fingerprint continuity: rename carried the old spec, the new
        # snapshot carries the CHANGED spec
        assert rows[1].spec_fingerprint == rows[2].spec_fingerprint == row1.spec_fingerprint
        assert rows[3].spec_fingerprint != row1.spec_fingerprint
        assert rows[3].spec_fingerprint == c2.spec_fingerprint
        # same base asset (000660.KS) does not merge identities
        assert snap1["payload"]["underlyingTicker"] == snap2["payload"]["underlyingTicker"]
        assert ren.new_instrument_id != ren.old_instrument_id


# ===========================================================================
# METADATA_SYMBOL_TYPE_V1 token rules + class admission table
# ===========================================================================


class TestTokenClassification:
    @pytest.mark.parametrize(
        "overrides,expected",
        [
            ({"symbolType": "stock"}, "EQUITY"),
            ({"symbolType": "common"}, "EQUITY"),
            ({"symbolType": "equity"}, "EQUITY"),
            ({"symbolType": "ETF"}, "ETF"),
            ({"symbolType": "etf"}, "ETF"),
            ({"symbolType": "commodity"}, "COMMODITY"),
        ],
    )
    def test_class_tokens(self, overrides, expected):
        result = classify_payload(neutral_payload(**overrides))
        assert result.result == expected
        assert result.provenance["rule"] == "CLASS_TOKEN"
        assert result.provenance["matched_field"] == "symbol_type"

    @pytest.mark.parametrize(
        "overrides,token",
        [
            ({"baseCoin": "BTC"}, "btc"),
            ({"baseCoin": "DOGE"}, "doge"),
            ({"baseCoin": "XBT"}, "xbt"),
            ({"fullName": "Nasdaq 100 Index Tracker"}, "index"),
            ({"name": "Crypto Widget"}, "crypto"),
            ({"name": "Token Inverse Exposure"}, "inverse"),
            ({"name": "ETH Swap Perp"}, "swap"),
            ({"symbol": "BARUSDT", "name": "BAR", "quoteCoin": "USDC"}, "usdt"),
        ],
    )
    def test_crypto_tokens(self, overrides, token):
        result = classify_payload(neutral_payload(**overrides))
        assert result.result == "CRYPTO_PROXY"
        assert result.provenance["rule"] == "CRYPTO_TOKEN"
        assert result.provenance["matched_token"] == token

    def test_class_token_wins_over_crypto_contract_form(self):
        # USDT-linear equity perp stays EQUITY (SKHYNIXUSDT precedent)
        result = classify_payload(meta_payload(symbolType="stock"))
        assert result.result == "EQUITY"
        assert result.allowed is True

    def test_unknown_unmatched_metadata_is_unknown(self):
        result = classify_payload(
            neutral_payload(
                symbol="FOOUSDC",
                symbolType="warrant",
                quoteCoin="USDC",
                fullName="Foo Warrant",
                name="FOO",
            ),
        )
        assert result.result == "UNKNOWN"
        assert result.admission == "REJECTED"
        assert result.provenance["rule"] == "NO_TOKEN_MATCH"


class TestClassAdmissionTable:
    @pytest.mark.parametrize(
        "result",
        ["EQUITY", "ETF", "COMMODITY", "CRYPTO_PROXY", "UNKNOWN"],
    )
    def test_class_admission_table(self, result):
        # the table itself is frozen in protocol — classification output must
        # never disagree with it
        assert protocol.CLASS_ADMISSION[result] in ("ALLOWED", "REJECTED")
        if result in ("EQUITY", "ETF", "COMMODITY"):
            assert protocol.CLASS_ADMISSION[result] == "ALLOWED"
        else:
            assert protocol.CLASS_ADMISSION[result] == "REJECTED"

    @pytest.mark.parametrize(
        "payload_factory,expected_class,expected_admission",
        [
            (lambda: meta_payload(symbolType="stock"), "EQUITY", "ALLOWED"),
            (lambda: meta_payload(symbolType="ETF"), "ETF", "ALLOWED"),
            (lambda: meta_payload(symbolType="commodity"), "COMMODITY", "ALLOWED"),
            (lambda: neutral_payload(baseCoin="BTC"), "CRYPTO_PROXY", "REJECTED"),
            (
                lambda: neutral_payload(
                    symbol="FOOUSDC",
                    symbolType="warrant",
                    quoteCoin="USDC",
                    fullName="Foo Warrant",
                    name="FOO",
                ),
                "UNKNOWN",
                "REJECTED",
            ),
        ],
    )
    def test_classification_matches_class_admission(
        self, payload_factory, expected_class, expected_admission
    ):
        result = classify_payload(payload_factory())
        assert result.result == expected_class
        assert result.admission == expected_admission
        assert result.admission == protocol.CLASS_ADMISSION[result.result]
        assert result.result in protocol.INSTRUMENT_CLASSES

    def test_stale_metadata_is_unknown_rejected(self):
        result = classify_payload(meta_payload(), now=T0 + METADATA_FRESHNESS_MAX_S + 1)
        assert result.result == "UNKNOWN"
        assert result.admission == "REJECTED"
        assert result.provenance["fail_closed_reason"] == "METADATA_STALE"


# ===========================================================================
# Fail-closed validation (contract type / identity / status / quoteCoin)
# ===========================================================================


class TestFailClosedValidation:
    @pytest.mark.parametrize(
        "overrides,now,reason",
        [
            ({"contractType": "InversePerpetual"}, None, "CONTRACT_TYPE_INVALID"),
            ({"contractType": "Spot"}, None, "CONTRACT_TYPE_INVALID"),
            ({"contractType": None}, None, "CONTRACT_TYPE_INVALID"),
            ({"status": "Halted"}, None, "STATUS_INVALID"),
            ({"status": None}, None, "STATUS_INVALID"),
            ({"quoteCoin": "EUR"}, None, "QUOTE_COIN_INVALID"),
            ({"quoteCoin": None}, None, "QUOTE_COIN_INVALID"),
            ({"symbol": ""}, None, "INSTRUMENT_IDENTITY_MISSING"),
            ({"symbol": None}, None, "INSTRUMENT_IDENTITY_MISSING"),
            ({}, T0 + METADATA_FRESHNESS_MAX_S + 1, "METADATA_STALE"),
        ],
    )
    def test_fail_closed_reasons(self, overrides, now, reason):
        result = classify_payload(meta_payload(**overrides), now=now)
        assert result.result == "UNKNOWN"
        assert result.admission == "REJECTED"
        assert result.reason == reason
        assert result.provenance["fail_closed_reason"] == reason

    def test_unknown_metadata_dict_fails_closed(self):
        result = classify({}, now=T0)
        assert result.result == "UNKNOWN"
        assert result.admission == "REJECTED"
        assert result.reason.startswith("METADATA_INVALID")

    def test_missing_observed_at_fails_closed(self):
        result = classify({"symbol": "FOOUSDT"}, now=T0)
        assert result.result == "UNKNOWN"
        assert result.reason.startswith("METADATA_INVALID")

    def test_future_metadata_fails_closed(self):
        result = classify_payload(meta_payload(), now=T0 - 1)
        assert result.result == "UNKNOWN"
        assert result.reason == "METADATA_FROM_FUTURE"

    def test_contract_type_allowlist(self):
        for allowed in ("LinearPerpetual", "LinearFutures"):
            result = classify_payload(meta_payload(contractType=allowed))
            assert result.result == "EQUITY"
        for rejected in ("InversePerpetual", "InverseFutures", "linearperpetual", ""):
            result = classify_payload(meta_payload(contractType=rejected))
            assert result.result == "UNKNOWN"
            assert result.reason == "CONTRACT_TYPE_INVALID"


# ===========================================================================
# Provenance
# ===========================================================================


class TestProvenance:
    def test_provenance_recorded(self):
        result = classify_payload(meta_payload(symbolType="commodity"))
        prov = result.provenance
        assert prov["method"] == CLASSIFICATION_METHOD
        assert prov["matched_token"] == "commodity"
        assert prov["matched_field"] == "symbol_type"
        assert prov["contract_type"] == "LinearPerpetual"
        assert prov["quote_coin"] == "USDT"
        assert prov["status"] == "Trading"
        assert prov["observed_at"] == T0
        assert prov["decision_time"] == T0
        assert prov["freshness_max_s"] == METADATA_FRESHNESS_MAX_S
        assert prov["fail_closed_reason"] is None
        assert prov["fields_scanned"]["class_tier"]  # fields are recorded

    def test_provenance_is_immutable(self):
        result = classify_payload(meta_payload())
        with pytest.raises(TypeError):
            result.provenance["matched_token"] = "tampered"


# ===========================================================================
# Append-only history invariants
# ===========================================================================


class TestHistoryRecorder:
    def test_append_only_and_immutable_rows(self):
        recorder = HistoryRecorder()
        c1 = classify_payload(meta_payload())
        row1 = recorder.record(c1)
        snapshot_of_row1 = dataclasses.replace(row1)

        c2 = classify_payload(meta_payload(tickSize="0.001"))
        row2 = recorder.record(c2)

        assert recorder.history() == (row1, row2)
        assert row1.history_seq == 1
        assert row2.history_seq == 2
        assert row2.history_seq > row1.history_seq
        # earlier row content unchanged after the later append
        assert row1 == snapshot_of_row1
        assert row1.change_kind == CHANGE_INITIAL
        # frozen rows cannot be rewritten
        with pytest.raises(dataclasses.FrozenInstanceError):
            row1.result = "CRYPTO_PROXY"
        with pytest.raises(dataclasses.FrozenInstanceError):
            row1.history_seq = 99
        with pytest.raises(TypeError):
            row1.provenance["matched_token"] = "tampered"

    def test_contract_change_creates_new_history_row(self):
        recorder = HistoryRecorder()
        row1 = recorder.record(classify_payload(meta_payload()))
        row2 = recorder.record(classify_payload(meta_payload(tickSize="0.001")))
        assert row2.change_kind == CHANGE_CONTRACT
        assert row2.spec_fingerprint != row1.spec_fingerprint
        assert row2.effective_from == T0
        assert len(recorder.history()) == 2  # a NEW row, never a rewrite

    def test_contract_change_fingerprint_fields(self):
        a = classify_payload(meta_payload())
        b = classify_payload(meta_payload(qtyStep="1"))
        c = classify_payload(meta_payload(minNotional="10"))
        d = classify_payload(meta_payload(fundingInterval=240))
        e = classify_payload(meta_payload(status="Break"))  # lifecycle, not spec
        assert a.spec_fingerprint != b.spec_fingerprint
        assert a.spec_fingerprint != c.spec_fingerprint
        assert a.spec_fingerprint != d.spec_fingerprint
        assert a.spec_fingerprint == e.spec_fingerprint  # status is not a spec

    def test_reclassification_and_no_op_rows(self):
        recorder = HistoryRecorder()
        row1 = recorder.record(classify_payload(meta_payload()))
        row2 = recorder.record(classify_payload(meta_payload()))
        assert row1.change_kind == CHANGE_INITIAL
        assert row2.change_kind != CHANGE_CONTRACT
        assert row2.spec_fingerprint == row1.spec_fingerprint

    def test_delisting_row(self):
        recorder = HistoryRecorder()
        recorder.record(classify_payload(meta_payload()))
        row2 = recorder.record(classify_payload(meta_payload(status="Closed")))
        assert row2.change_kind == CHANGE_DELISTING
        assert row2.admission == "REJECTED"

    def test_record_requires_no_store(self):
        recorder = HistoryRecorder()
        assert len(recorder) == 0
        recorder.record(classify_payload(meta_payload()))
        assert len(recorder) == 1
        assert recorder.latest("AAPLUSDT") is not None
        assert recorder.latest("NOPEUSDT") is None


# ===========================================================================
# Contract change detection + delisting at classification level
# ===========================================================================


class TestContractChangeAndDelisting:
    def test_delisted_flag_rejects_even_allowed_class(self):
        result = classify_payload(meta_payload(delisted=True))
        assert result.result == "EQUITY"  # class still computed
        assert result.admission == "REJECTED"
        assert result.delisted is True
        assert result.reason == "INSTRUMENT_DELISTED"

    def test_closed_status_is_delisted(self):
        result = classify_payload(meta_payload(status="Closed"))
        assert result.delisted is True
        assert result.admission == "REJECTED"
        assert result.reason == "INSTRUMENT_DELISTED"

    def test_spec_fingerprint_stable_deterministic(self):
        a = classify_payload(meta_payload())
        b = classify_payload(meta_payload())
        assert a.spec_fingerprint == b.spec_fingerprint
        assert spec_fingerprint(
            InstrumentMeta.from_payload(meta_payload(), observed_at=T0)
        ) == a.spec_fingerprint


# ===========================================================================
# Instrument identity (23 §6: rename => NEW identity)
# ===========================================================================


class TestInstrumentIdentity:
    def test_identity_deterministic_and_symbol_scoped(self):
        assert instrument_identity("SKHYUSDT") == instrument_identity("skhyusdt")
        assert instrument_identity("SKHYNIXUSDT") != instrument_identity("SKHYUSDT")

    def test_same_base_asset_never_same_contract(self):
        # SKHYNIXUSDT / SKHYUSDT share the underlying (000660.KS) but must
        # never be treated as one contract
        a = classify_payload(
            meta_payload(symbol="SKHYNIXUSDT", baseCoin="SKHYNIX", name="SKHYNIXUSDT")
        )
        b = classify_payload(
            meta_payload(symbol="SKHYUSDT", baseCoin="SKHY", name="SKHYUSDT")
        )
        assert a.instrument_id != b.instrument_id
        assert a.result == b.result == "EQUITY"

    def test_rename_requires_known_old_symbol(self):
        with pytest.raises(KeyError):
            HistoryRecorder().rename("UNKNOWNUSDT", "NEWUSDT")

    def test_rename_rejects_identical_symbols(self):
        recorder = HistoryRecorder()
        recorder.record(classify_payload(meta_payload()))
        with pytest.raises(ValueError):
            recorder.rename("AAPLUSDT", "AAPLUSDT")
