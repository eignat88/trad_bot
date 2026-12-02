"""MAIN_PR_SAFETY_MDV1_GATE_V1 — routing tests for the MDV1 regression gate
in ``.github/workflows/main-pr-safety.yml`` (Issue #343 acceptance findings
CI-01 / CI-02).

CI-01: the MDV1 regression suite must be a REQUIRED gate whenever MDV1 code
is in scope.  CI-02: the scope routing must map every MDV1-relevant path to
the MDV1 gate, keep working for MIXED changes (MDV1 + HTF-baseline, MDV1 +
frozen-trading), and stay DEFAULT-DENY: a changed file that matches no known
scope must never silently map to "no tests required" — it falls through to
the strictest applicable gate.

Architecture (mirrored from
``tests/test_htf_baseline_short_phase2_scope_routing_v1.py``): the routing
lives in the inline ``python3 - <<'PY_SCOPE'`` classifier heredoc of the
workflow.  These tests execute the REAL classification script extracted from
that heredoc and pin:

* the CI-02 path table: every MDV1 code file (``app/market_data/mdv1/*``,
  ``analysis/issue343_impl/mdv1_load_test_v1.py``), every MDV1 test file
  (``tests/test_mdv1_*.py``) and the MDV1 config/docs route the MDV1 gate;
* mixed changes accumulate gates — MDV1 + HTF-baseline requests the MDV1
  gate AND the HTF gate; MDV1 + frozen-trading requests the MDV1 gate AND
  the frozen-trading fingerprint guard;
* DEFAULT-DENY: unknown paths and empty feeds fall through to the strictest
  gates (never "no tests"), while known non-MDV1 scopes keep routing exactly
  their own gates (nothing existing is weakened — the HTF three-way class
  semantics are untouched);
* drift guards: the workflow's ``FROZEN_TRADING_PATHS`` stays equal to the
  T12 ``FROZEN_FINGERPRINTS_V1`` baseline and the workflow's MDV1 surface
  covers the isolation gate's declared MDV1 surface;
* workflow wiring: the MDV1 gate step runs the pinned offline regression
  suite as a required step, the frozen-trading guard is required when
  routed, the routing contract itself runs on every PR, no fail-open
  escapes, and every pre-existing safety step/condition stays in place.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "main-pr-safety.yml"
ISOLATION = ROOT / "tests" / "test_htf_baseline_short_phase2_isolation_v1.py"
FINGERPRINTS = ROOT / "tests" / "test_mdv1_frozen_fingerprints_v1.py"
HEREDOC_START = "python3 - <<'PY_SCOPE'"
HEREDOC_END = "PY_SCOPE"

# --- gate decision tokens (GITHUB_OUTPUT contract of the heredoc) -----------
MDV1_REQUIRED = "required"
NOT_REQUIRED = "not_required"

# --- HTF three-way classes (unchanged semantics, asserted for mixed cases) --
PHASE2_ONLY = "PHASE2_ONLY"
MIXED_WITH_PHASE2 = "MIXED_WITH_PHASE2"
NO_PHASE2 = "NO_PHASE2"

# --- workflow step names ---------------------------------------------------
MDV1_ROUTING_STEP = "Verify MDV1 scope routing"
MDV1_GATE_STEP = "Run MDV1 regression gate"
FROZEN_GATE_STEP = "Run frozen-trading fingerprint guard"
ISOLATION_STEP = "Verify HTF Phase-2 isolation"
MIXED_STEP = (
    "Verify HTF frozen invariants and causal/parity/closed-bar regression"
)
DETECT_STEP = "Detect HTF Phase-2 changes"
BASELINE_STEP = "Run baseline safety tests"
HTF_ROUTING_STEP = "Verify HTF Phase-2 scope routing"

#: the pinned offline MDV1 regression suite (CI-01): exactly these modules
MDV1_REGRESSION_MODULES = [
    "tests/test_mdv1_candle30_v1.py",
    "tests/test_mdv1_contract_store_lease_v1.py",
    "tests/test_mdv1_frozen_fingerprints_v1.py",
    "tests/test_mdv1_multiprocess_v1.py",
    "tests/test_mdv1_provider_v1.py",
    "tests/test_mdv1_review_fix_candle_normalization_v1.py",
    "tests/test_mdv1_review_fix_decision_cutoff_v1.py",
    "tests/test_mdv1_review_fix_empty_history_v1.py",
]

# --- CI-02 routing table: MDV1-relevant paths ------------------------------
#: MDV1 shared market-data code (Issue #343)
MDV1_CODE_PATHS = [
    "app/market_data/mdv1/provider.py",
    "app/market_data/mdv1/lease.py",
    "app/market_data/mdv1/store.py",
    "app/market_data/mdv1/metrics.py",
    "app/market_data/mdv1/contract.py",
    "app/market_data/mdv1/adapters.py",
    "app/market_data/mdv1/candle30.py",
    "app/market_data/mdv1/rows.py",
    "analysis/issue343_impl/mdv1_load_test_v1.py",
]
#: MDV1 test files (tests/test_mdv1_*.py)
MDV1_TEST_PATHS = MDV1_REGRESSION_MODULES + [
    "tests/test_mdv1_acceptance_arch_v1.py",
    "tests/test_mdv1_scope_routing_v1.py",
]
#: MDV1 config and docs
MDV1_CONFIG_PATHS = [
    "mdv1_contract.v1.json",
    "deploy/config/mdv1_consumer_activation.v1.json",
    "deploy/config/mdv1_contract.production.json",
]
MDV1_DOC_PATHS = [
    "docs/issue343_adr_shared_market_data_cache_v1.md",
    "docs/issue343_data_contract_v1.md",
    "analysis/issue343/issue343_flows.json",
    "reports/issue343_pr_v1.md",
    "reports/mdv1_load_test_v1_results.json",
]
#: every CI-02 path must route the MDV1 gate
MDV1_ALL_PATHS = (
    MDV1_CODE_PATHS + MDV1_TEST_PATHS + MDV1_CONFIG_PATHS + MDV1_DOC_PATHS
)

# --- known non-MDV1 scopes -------------------------------------------------
#: HTF-baseline surface (governed by the existing three-way HTF routing)
HTF_BASELINE_PATHS = [
    "app/research/htf_baseline_short_phase2_observer_runner_v1.py",
    "tests/test_htf_baseline_short_phase2_causal_contracts_v1.py",
    "docs/research/HTF_BASELINE_SHORT_PHASE2_PROTOCOL_V1.md",
    "tools/research/htf_baseline_short_phase2_freeze_record_v1.py",
]
#: frozen Point-B stack (FROZEN_PATHS of the isolation gate)
FROZEN_POINT_B_PATHS = [
    "app/research/prospective_observer.py",
    "app/research/htf_keylevel_point_b.py",
    "app/research/prospective_registry.json",
]
#: frozen-trading contour (T12 frozen fingerprints)
FROZEN_TRADING_PATHS = [
    "app/paper/me_long_v2_inverse_short_v3/engine.py",
    "app/paper/me_long_v2_inverse_short_v3/protocol.py",
    "app/paper/me_long_v2_inverse_short_v3/models.py",
    "app/paper/me_long_v2_inverse_short_v3/config.py",
    "app/paper/me_long_v2_inverse_short_oos2_v2/engine.py",
    "app/paper/me_long_v2_inverse_short_oos2_v2/protocol.py",
    "app/paper/me_long_v2_inverse_short_oos2_v2/models.py",
    "app/paper/me_long_v2_inverse_short_oos2_v2/config.py",
]

#: paths matching NO known scope — DEFAULT-DENY territory
UNKNOWN_PATHS = [
    "README.md",
    "app/main.py",
    "config.yaml",
    "requirements.txt",
    "sql/migrations/077_me_short_a_fill_feasibility_v1.sql",
    "deploy/systemd/trad-bot.service",
    "tools/bybit_order_submit_reconcile_v1.py",
    "app/exchange/bybit_client.py",
    "app/shadow/runner.py",
]

#: mixed fixtures (CI-02): MDV1 + HTF-baseline and MDV1 + frozen-trading
MIXED_MDV1_HTF_PAIRS = [
    (
        "app/market_data/mdv1/provider.py",
        "app/research/htf_baseline_short_phase2_observer_runner_v1.py",
    ),
    (
        "app/market_data/mdv1/lease.py",
        "tests/test_htf_baseline_short_phase2_causal_contracts_v1.py",
    ),
    (
        "app/market_data/mdv1/store.py",
        "docs/research/HTF_BASELINE_SHORT_PHASE2_PROTOCOL_V1.md",
    ),
    (
        "tests/test_mdv1_provider_v1.py",
        "tools/research/htf_baseline_short_phase2_freeze_record_v1.py",
    ),
    (
        "analysis/issue343_impl/mdv1_load_test_v1.py",
        "app/research/htf_baseline_short_phase2_observer_runner_v1.py",
    ),
    (
        "mdv1_contract.v1.json",
        "app/research/htf_keylevel_point_b.py",
    ),
]
MIXED_MDV1_FROZEN_PAIRS = [
    (
        "app/market_data/mdv1/candle30.py",
        "app/paper/me_long_v2_inverse_short_v3/engine.py",
    ),
    (
        "app/market_data/mdv1/metrics.py",
        "app/paper/me_long_v2_inverse_short_v3/models.py",
    ),
    (
        "tests/test_mdv1_contract_store_lease_v1.py",
        "app/paper/me_long_v2_inverse_short_oos2_v2/protocol.py",
    ),
    (
        "docs/issue343_data_contract_v1.md",
        "app/paper/me_long_v2_inverse_short_oos2_v2/config.py",
    ),
]
MIXED_MDV1_FROZEN_POINT_B_PAIRS = [
    (
        "app/market_data/mdv1/adapters.py",
        "app/research/prospective_observer.py",
    ),
    (
        "tests/test_mdv1_multiprocess_v1.py",
        "app/research/htf_keylevel_point_b.py",
    ),
]

FORBIDDEN_FAIL_OPEN = ("continue-on-error", "|| true", "||true", "set +e")


# ---------------------------------------------------------------------------
# workflow script extraction and execution (the REAL classifier)
# ---------------------------------------------------------------------------


def _workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _detection_script() -> str:
    """Extract the real PY_SCOPE classification script from the workflow."""
    lines = _workflow_text().splitlines()
    start = next((i for i, ln in enumerate(lines) if HEREDOC_START in ln), None)
    if start is None:
        pytest.fail("workflow no longer embeds the PY_SCOPE detection heredoc")
    body: list[str] = []
    for line in lines[start + 1 :]:
        if line.strip() == HEREDOC_END:
            break
        body.append(line)
    else:
        pytest.fail("PY_SCOPE heredoc terminator not found")
    indents = [len(ln) - len(ln.lstrip()) for ln in body if ln.strip()]
    if not indents:
        pytest.fail("PY_SCOPE heredoc is empty")
    cut = min(indents)
    return "\n".join(ln[cut:] if ln.strip() else "" for ln in body)


def _run_routing(paths, tmp_path, monkeypatch) -> dict:
    """Execute the workflow's real classifier over ``paths``.

    Returns ``{"class", "changed", "mdv1_gate", "frozen_gate"}`` and
    validates the GITHUB_OUTPUT contract: exactly one ``class=`` /
    ``changed=`` / ``mdv1_gate=`` / ``frozen_gate=`` decision each, with the
    ``class``/``changed`` pair consistent with the pinned HTF semantics.
    """
    changed = tmp_path / "changed_files"
    changed.write_bytes(b"\0".join(p.encode("utf-8") for p in paths) + b"\0")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    monkeypatch.setenv("HTF_PHASE2_CHANGED_FILES", str(changed))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    exec(  # noqa: S102 - executing the audited workflow heredoc is the point
        compile(_detection_script(), "main-pr-safety.yml:PY_SCOPE", "exec"),
        {"__name__": "__main__"},
    )
    written = output.read_text(encoding="utf-8")

    def _decision(pattern: str, what: str) -> str:
        values = re.findall(pattern, written, flags=re.MULTILINE)
        assert values, f"detection script wrote no {what} decision: {written!r}"
        assert len(set(values)) == 1, (
            f"detection script wrote conflicting {what} decisions: "
            f"{values!r}"
        )
        return values[-1]

    cls = _decision(r"^class=(\S+)\s*$", "class")
    changed_flag = _decision(r"^changed=(true|false)\s*$", "changed")
    mdv1_gate = _decision(r"^mdv1_gate=(\S+)\s*$", "mdv1_gate")
    frozen_gate = _decision(r"^frozen_gate=(\S+)\s*$", "frozen_gate")
    assert cls in {PHASE2_ONLY, MIXED_WITH_PHASE2, NO_PHASE2}, cls
    assert mdv1_gate in {MDV1_REQUIRED, NOT_REQUIRED}, mdv1_gate
    assert frozen_gate in {MDV1_REQUIRED, NOT_REQUIRED}, frozen_gate
    expected_changed = "false" if cls == NO_PHASE2 else "true"
    assert changed_flag == expected_changed, (
        f"class={cls} inconsistent with changed={changed_flag}"
    )
    return {
        "class": cls,
        "changed": changed_flag,
        "mdv1_gate": mdv1_gate,
        "frozen_gate": frozen_gate,
    }


def _steps() -> dict[str, str]:
    chunks = re.split(r"\n      - name: ", _workflow_text())
    steps: dict[str, str] = {}
    for chunk in chunks[1:]:
        name, _, rest = chunk.partition("\n")
        steps[name.strip()] = rest
    return steps


def _routed_steps_for(cls: str) -> list[str]:
    routed = []
    for name, block in _steps().items():
        match = re.search(
            r"steps\.htf_phase2_scope\.outputs\.class == '([A-Z0-9_]+)'", block
        )
        if match and match.group(1) == cls:
            routed.append(name)
    return routed


# ---------------------------------------------------------------------------
# CI-02: the MDV1 path table routes the MDV1 gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", MDV1_CODE_PATHS)
def test_mdv1_code_paths_route_the_mdv1_gate(path, tmp_path, monkeypatch):
    routing = _run_routing([path], tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED, (
        f"MDV1 code path does not route the MDV1 gate: {path}"
    )


@pytest.mark.parametrize("path", MDV1_TEST_PATHS)
def test_mdv1_test_files_route_the_mdv1_gate(path, tmp_path, monkeypatch):
    routing = _run_routing([path], tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED, (
        f"MDV1 test file does not route the MDV1 gate: {path}"
    )


@pytest.mark.parametrize("path", MDV1_CONFIG_PATHS + MDV1_DOC_PATHS)
def test_mdv1_config_and_docs_route_the_mdv1_gate(path, tmp_path, monkeypatch):
    routing = _run_routing([path], tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED, (
        f"MDV1 config/docs path does not route the MDV1 gate: {path}"
    )


def test_mdv1_surface_routes_mdv1_gate_in_one_changeset(tmp_path, monkeypatch):
    # the whole CI-02 surface in ONE change set still requires the gate
    routing = _run_routing(MDV1_ALL_PATHS, tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED


def test_mdv1_scope_match_is_normalized(tmp_path, monkeypatch):
    for path in (
        "./app/market_data/mdv1/provider.py",
        "app\\market_data\\mdv1\\lease.py",
        "APP/Market_Data/MDV1/Store.py",
    ):
        routing = _run_routing([path], tmp_path, monkeypatch)
        assert routing["mdv1_gate"] == MDV1_REQUIRED, (
            f"MDV1 routing must normalize path syntax: {path}"
        )


# ---------------------------------------------------------------------------
# CI-02: mixed changes request BOTH gates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mdv1_path,htf_path", MIXED_MDV1_HTF_PAIRS)
def test_mixed_mdv1_and_htf_baseline_requests_both_gates(
    mdv1_path, htf_path, tmp_path, monkeypatch
):
    """MDV1 + HTF-baseline together: the MDV1 gate AND the HTF gate."""
    routing = _run_routing([mdv1_path, htf_path], tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED, (
        f"mixed change lost the MDV1 gate: {mdv1_path} + {htf_path}"
    )
    assert routing["class"] != NO_PHASE2, (
        f"mixed change lost the HTF gate: {mdv1_path} + {htf_path}"
    )
    assert _routed_steps_for(routing["class"]), (
        f"HTF class {routing['class']} routes no gate step"
    )


@pytest.mark.parametrize("mdv1_path,frozen_path", MIXED_MDV1_FROZEN_PAIRS)
def test_mixed_mdv1_and_frozen_trading_requests_both_gates(
    mdv1_path, frozen_path, tmp_path, monkeypatch
):
    """MDV1 + frozen-trading together: the MDV1 gate AND the frozen-trading
    fingerprint guard."""
    routing = _run_routing([mdv1_path, frozen_path], tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED, (
        f"mixed change lost the MDV1 gate: {mdv1_path} + {frozen_path}"
    )
    assert routing["frozen_gate"] == MDV1_REQUIRED, (
        f"mixed change lost the frozen-trading gate: {mdv1_path} + {frozen_path}"
    )


@pytest.mark.parametrize("mdv1_path,frozen_path", MIXED_MDV1_FROZEN_POINT_B_PAIRS)
def test_mixed_mdv1_and_frozen_point_b_requests_both_gates(
    mdv1_path, frozen_path, tmp_path, monkeypatch
):
    """MDV1 + frozen Point-B stack together: the MDV1 gate AND the HTF
    frozen-invariant gate (the frozen constraints stay fail-closed)."""
    routing = _run_routing([mdv1_path, frozen_path], tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED
    assert routing["class"] != NO_PHASE2, (
        "frozen Point-B path must keep routing the frozen-guarded HTF gate"
    )
    assert _routed_steps_for(routing["class"])


def test_three_way_mix_accumulates_every_gate(tmp_path, monkeypatch):
    # MDV1 + HTF-baseline + frozen-trading + an unknown file in ONE PR
    paths = [
        "app/market_data/mdv1/contract.py",
        "app/research/htf_baseline_short_phase2_observer_runner_v1.py",
        "app/paper/me_long_v2_inverse_short_v3/engine.py",
        "README.md",
    ]
    routing = _run_routing(paths, tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED
    assert routing["frozen_gate"] == MDV1_REQUIRED
    assert routing["class"] == MIXED_WITH_PHASE2
    assert _routed_steps_for(MIXED_WITH_PHASE2)


# ---------------------------------------------------------------------------
# DEFAULT-DENY: unknown paths never map to "no tests required"
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", UNKNOWN_PATHS)
def test_unknown_paths_fall_through_to_the_strictest_gates(
    path, tmp_path, monkeypatch
):
    """A changed file that matches NO known scope must NOT silently map to
    "no tests required": it falls through to the strictest applicable gates
    (MDV1 regression + frozen-trading fingerprints)."""
    routing = _run_routing([path], tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED, (
        f"unknown path silently maps to no tests: {path}"
    )
    assert routing["frozen_gate"] == MDV1_REQUIRED, (
        f"unknown path silently maps to no tests: {path}"
    )


def test_unknown_mixed_with_known_scope_stays_default_deny(
    tmp_path, monkeypatch
):
    # one known HTF path + one unknown path: the unknown file keeps the
    # strictest gates (and the known file keeps its HTF gate)
    routing = _run_routing(
        ["app/research/htf_baseline_short_phase2_observer_runner_v1.py",
         "app/shadow/runner.py"],
        tmp_path,
        monkeypatch,
    )
    assert routing["mdv1_gate"] == MDV1_REQUIRED
    assert routing["frozen_gate"] == MDV1_REQUIRED
    assert routing["class"] == MIXED_WITH_PHASE2


def test_empty_change_set_fails_closed(tmp_path, monkeypatch):
    # an empty changed-file feed (diff computation failure shape) must never
    # silently skip the gates either
    routing = _run_routing([], tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == MDV1_REQUIRED
    assert routing["frozen_gate"] == MDV1_REQUIRED
    assert routing["class"] == NO_PHASE2  # HTF semantics unchanged (pinned)


ALL_KNOWN_AND_UNKNOWN = (
    MDV1_ALL_PATHS
    + HTF_BASELINE_PATHS
    + FROZEN_POINT_B_PATHS
    + FROZEN_TRADING_PATHS
    + UNKNOWN_PATHS
    + [".github/workflows/main-pr-safety.yml"]
)


@pytest.mark.parametrize("path", ALL_KNOWN_AND_UNKNOWN)
def test_every_changed_file_requests_at_least_one_gate(
    path, tmp_path, monkeypatch
):
    """DEFAULT-DENY invariant: no single changed file may route to "no tests
    required" — at least one gate (MDV1 / frozen-trading / HTF) is always
    requested."""
    routing = _run_routing([path], tmp_path, monkeypatch)
    gate_requested = (
        routing["mdv1_gate"] == MDV1_REQUIRED
        or routing["frozen_gate"] == MDV1_REQUIRED
        or routing["class"] != NO_PHASE2
    )
    assert gate_requested, f"path maps to no gate at all: {path}"


# ---------------------------------------------------------------------------
# known non-MDV1 scopes keep routing exactly their own gates (nothing
# existing is weakened or over-triggered)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", HTF_BASELINE_PATHS + FROZEN_POINT_B_PATHS)
def test_pure_htf_baseline_change_routes_htf_gate_without_mdv1_regression(
    path, tmp_path, monkeypatch
):
    routing = _run_routing([path], tmp_path, monkeypatch)
    assert routing["mdv1_gate"] == NOT_REQUIRED
    assert routing["frozen_gate"] == NOT_REQUIRED
    assert routing["class"] != NO_PHASE2, (
        f"HTF-baseline path lost its HTF gate: {path}"
    )


@pytest.mark.parametrize("path", FROZEN_TRADING_PATHS)
def test_pure_frozen_trading_change_requires_the_frozen_guard(
    path, tmp_path, monkeypatch
):
    routing = _run_routing([path], tmp_path, monkeypatch)
    assert routing["frozen_gate"] == MDV1_REQUIRED
    assert routing["mdv1_gate"] == NOT_REQUIRED
    assert routing["class"] == NO_PHASE2  # HTF semantics unchanged (pinned)


def test_pure_mdv1_change_requires_mdv1_gate_without_frozen_guard(
    tmp_path, monkeypatch
):
    routing = _run_routing(
        ["app/market_data/mdv1/candle30.py"], tmp_path, monkeypatch
    )
    assert routing["mdv1_gate"] == MDV1_REQUIRED
    assert routing["frozen_gate"] == NOT_REQUIRED


def test_gate_workflow_change_is_fully_verified(tmp_path, monkeypatch):
    # changes to the gate's own routing must be verified by the gates it
    # orchestrates (fail-closed, like the HTF GATE_PATHS philosophy)
    routing = _run_routing(
        [".github/workflows/main-pr-safety.yml"], tmp_path, monkeypatch
    )
    assert routing["mdv1_gate"] == MDV1_REQUIRED
    assert routing["frozen_gate"] == MDV1_REQUIRED


# ---------------------------------------------------------------------------
# drift guards: the workflow scope lists stay equal to their sources of truth
# ---------------------------------------------------------------------------


def _workflow_scope_names(tmp_path, monkeypatch) -> dict:
    changed = tmp_path / "changed_files"
    changed.write_bytes(b"")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    monkeypatch.setenv("HTF_PHASE2_CHANGED_FILES", str(changed))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    ns: dict = {}
    exec(  # noqa: S102 - executing the audited workflow heredoc is the point
        compile(_detection_script(), "main-pr-safety.yml:PY_SCOPE", "exec"),
        ns,
    )
    return ns


def test_frozen_trading_scope_matches_frozen_fingerprints_baseline(
    tmp_path, monkeypatch
):
    """The workflow's FROZEN_TRADING_PATHS must stay exactly the frozen ME
    contour pinned by T12 (FROZEN_FINGERPRINTS_V1) — any drift means the
    frozen-trading guard would miss a frozen file."""
    tree = ast.parse(FINGERPRINTS.read_text(encoding="utf-8"))
    baseline = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "FROZEN_FINGERPRINTS_V1" in names:
                baseline = ast.literal_eval(node.value)
    assert baseline is not None, "FROZEN_FINGERPRINTS_V1 not found"
    ns = _workflow_scope_names(tmp_path, monkeypatch)
    assert set(ns["FROZEN_TRADING_PATHS"]) == set(baseline), (
        "workflow FROZEN_TRADING_PATHS drifted from FROZEN_FINGERPRINTS_V1: "
        f"{set(ns['FROZEN_TRADING_PATHS']) ^ set(baseline)}"
    )


def test_frozen_trading_scope_behavior_matches_baseline(tmp_path, monkeypatch):
    # every fingerprinted module routes the frozen gate (behavioral)
    for path in FROZEN_TRADING_PATHS:
        routing = _run_routing([path], tmp_path, monkeypatch)
        assert routing["frozen_gate"] == MDV1_REQUIRED, path


MDV1_SURFACE_ENTRIES = {
    "tests/test_mdv1_frozen_fingerprints_",
    "tests/test_mdv1_",
    "reports/mdv1_",
    "reports/issue343_",
    "docs/issue343_",
    "deploy/config/mdv1_",
    "app/market_data/mdv1/",
    "analysis/issue343/",
    "analysis/issue343_impl/",
    "mdv1_contract.v1.json",
}


def _isolation_allowed_new_prefixes() -> tuple:
    tree = ast.parse(ISOLATION.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "ALLOWED_NEW_PREFIXES" in names:
                return ast.literal_eval(node.value)
    pytest.fail("ALLOWED_NEW_PREFIXES not found in the isolation gate")


def test_mdv1_surface_covers_the_isolation_gate_mdv1_surface(
    tmp_path, monkeypatch
):
    """Drift guard both ways: the MDV1 entries of the isolation gate's
    declared surface are exactly the pinned MDV1 routing surface, and every
    one of them routes the MDV1 gate."""
    allowed_new = _isolation_allowed_new_prefixes()
    mdv1_entries = {
        entry
        for entry in allowed_new
        if entry in MDV1_SURFACE_ENTRIES
        or entry.startswith(("tests/test_mdv1_", "reports/mdv1_",
                             "reports/issue343_", "docs/issue343_",
                             "deploy/config/mdv1_", "app/market_data/mdv1",
                             "analysis/issue343"))
    }
    assert mdv1_entries == MDV1_SURFACE_ENTRIES, (
        "isolation-gate MDV1 surface drifted: "
        f"{mdv1_entries ^ MDV1_SURFACE_ENTRIES}"
    )
    ns = _workflow_scope_names(tmp_path, monkeypatch)
    routing_surface = set(ns["MDV1_EXACT_PATHS"]) | set(ns["MDV1_PREFIXES"])
    for entry in MDV1_SURFACE_ENTRIES:
        covered = any(
            entry == surface_entry or entry.startswith(surface_entry)
            for surface_entry in routing_surface
        )
        assert covered, (
            f"MDV1 surface entry missing from the workflow routing: {entry}"
        )
    # behavioral: every declared MDV1 entry routes the MDV1 gate
    for entry in MDV1_SURFACE_ENTRIES:
        sample = entry if not entry.endswith("_") else entry + "sample_v1.py"
        routing = _run_routing([sample], tmp_path, monkeypatch)
        assert routing["mdv1_gate"] == MDV1_REQUIRED, (
            f"isolation-gate MDV1 entry escapes the MDV1 gate routing: {entry}"
        )


# ---------------------------------------------------------------------------
# workflow wiring (text level, dependency-free)
# ---------------------------------------------------------------------------


def test_mdv1_gate_step_runs_the_pinned_regression_suite():
    step = _steps()[MDV1_GATE_STEP]
    assert "python -m pytest" in step
    for module in MDV1_REGRESSION_MODULES:
        assert module in step, f"MDV1 gate must run {module}"
        assert (ROOT / module).is_file(), f"MDV1 gate module missing: {module}"
    # no extra test modules smuggled in or dropped
    run_modules = set(re.findall(r"tests/test_[A-Za-z0-9_]+\.py", step))
    assert run_modules == set(MDV1_REGRESSION_MODULES), (
        f"MDV1 gate module set drifted: {run_modules ^ set(MDV1_REGRESSION_MODULES)}"
    )


def test_mdv1_gate_step_is_required_and_routed_on_the_mdv1_output():
    step = _steps()[MDV1_GATE_STEP]
    assert (
        "if: github.event_name != 'pull_request' || "
        "steps.htf_phase2_scope.outputs.mdv1_gate == 'required'" in step
    )
    for forbidden in FORBIDDEN_FAIL_OPEN:
        assert forbidden not in step, f"fail-open escape in MDV1 gate: {forbidden}"


def test_frozen_trading_guard_step_is_required_and_routed():
    step = _steps()[FROZEN_GATE_STEP]
    assert (
        "if: github.event_name != 'pull_request' || "
        "steps.htf_phase2_scope.outputs.frozen_gate == 'required'" in step
    )
    assert "tests/test_mdv1_frozen_fingerprints_v1.py" in step
    for forbidden in FORBIDDEN_FAIL_OPEN:
        assert forbidden not in step, (
            f"fail-open escape in frozen-trading guard: {forbidden}"
        )


def test_mdv1_scope_routing_tests_run_on_every_run_unrouted():
    step = _steps()[MDV1_ROUTING_STEP]
    assert "tests/test_mdv1_scope_routing_v1.py" in step
    # the routing contract must NOT be routed by its own (possibly broken)
    # routing decision
    assert "htf_phase2_scope.outputs" not in step
    assert "\n        if:" not in step


def test_detection_step_emits_mdv1_and_frozen_gate_outputs(
    tmp_path, monkeypatch
):
    changed = tmp_path / "changed_files"
    changed.write_bytes(b"app/market_data/mdv1/provider.py\0")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    monkeypatch.setenv("HTF_PHASE2_CHANGED_FILES", str(changed))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    exec(  # noqa: S102 - executing the audited workflow heredoc is the point
        compile(_detection_script(), "main-pr-safety.yml:PY_SCOPE", "exec"),
        {"__name__": "__main__"},
    )
    written = output.read_text(encoding="utf-8")
    assert re.search(r"(?m)^mdv1_gate=\S+$", written), written
    assert re.search(r"(?m)^frozen_gate=\S+$", written), written
    # the HTF output contract is preserved
    assert re.search(r"(?m)^class=\S+$", written), written
    assert re.search(r"(?m)^changed=(true|false)$", written), written


def test_no_fail_open_escapes_in_mdv1_steps():
    for name in (MDV1_GATE_STEP, FROZEN_GATE_STEP, MDV1_ROUTING_STEP):
        step = _steps()[name]
        for forbidden in FORBIDDEN_FAIL_OPEN:
            assert forbidden not in step, f"fail-open escape in {name}"


# ---------------------------------------------------------------------------
# nothing weakened: every pre-existing safety step/condition stays in place
# ---------------------------------------------------------------------------

PRE_EXISTING_STEPS = [
    "Checkout source",
    "Setup Python",
    "Install offline test dependencies",
    "Compile Python sources",
    BASELINE_STEP,
    HTF_ROUTING_STEP,
    "Fetch PR base for HTF Phase-2 scope",
    DETECT_STEP,
    ISOLATION_STEP,
    MIXED_STEP,
]


def test_existing_safety_guards_are_not_weakened():
    steps = _steps()
    for name in PRE_EXISTING_STEPS:
        assert name in steps, f"pre-existing safety step removed: {name}"
    # baseline safety tests still run unconditionally
    assert "tests/test_paper_safety_gate_config.py" in steps[BASELINE_STEP]
    # the HTF routing contract is still verified on every run, unrouted
    assert "tests/test_htf_baseline_short_phase2_scope_routing_v1.py" in (
        steps[HTF_ROUTING_STEP]
    )
    assert "\n        if:" not in steps[HTF_ROUTING_STEP]
    # detection is still PR-only, --no-renames and NUL-delimited
    detect = steps[DETECT_STEP]
    assert "if: github.event_name == 'pull_request'" in detect
    assert "id: htf_phase2_scope" in detect
    assert "git diff --name-only -z" in detect
    assert "--no-renames" in detect
    # the class-routed HTF gates keep their exact routing
    isolation = steps[ISOLATION_STEP]
    assert "steps.htf_phase2_scope.outputs.class == 'PHASE2_ONLY'" in isolation
    assert "tests/test_htf_baseline_short_phase2_isolation_v1.py" in isolation
    assert "--deselect" not in isolation
    mixed = steps[MIXED_STEP]
    assert "steps.htf_phase2_scope.outputs.class == 'MIXED_WITH_PHASE2'" in mixed
    assert "--deselect" in mixed
    for token in (PHASE2_ONLY, MIXED_WITH_PHASE2, NO_PHASE2):
        assert token in _workflow_text(), f"class token {token} missing"


def test_mdv1_gate_additions_do_not_touch_htf_classification_semantics(
    tmp_path, monkeypatch
):
    """The HTF three-way class behavior for the pinned fixtures is exactly
    what the pre-MDV1 workflow produced (regression anchors kept)."""
    phase2_only = [
        ".github/workflows/main-pr-safety.yml",
        "app/research/htf_baseline_short_phase2_observer_runner_v1.py",
        "tests/test_htf_baseline_short_phase2_isolation_v1.py",
        "docs/research/HTF_BASELINE_SHORT_PHASE2_PROTOCOL_V1.md",
        "deploy/systemd/trad-bot-htf-baseline-short-observer.service",
        "sql/migrations/075_htf_baseline_short_phase2_privilege_hardening.sql",
    ]
    mixed = [
        "app/research/htf_baseline_short_phase2_observer_runner_v1.py",
        "tests/test_htf_baseline_short_phase2_bybit_candle_source_v1.py",
        "app/main.py",
        "tests/test_db_config.py",
    ]
    no_phase2 = ["README.md", "app/main.py", "tests/test_db_config.py"]
    assert (
        _run_routing(phase2_only, tmp_path, monkeypatch)["class"] == PHASE2_ONLY
    )
    assert (
        _run_routing(mixed, tmp_path, monkeypatch)["class"] == MIXED_WITH_PHASE2
    )
    assert _run_routing(no_phase2, tmp_path, monkeypatch)["class"] == NO_PHASE2
