"""P681 code-quality baseline contract tests (pure AST analysis, no DB/network)."""
import importlib.util
import json
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
_SCRIPT = _BACKEND / "scripts" / "code_quality_baseline.py"
_SNAP = _BACKEND / "tests" / "code_quality_baseline.json"


def _load_analyzer():
    spec = importlib.util.spec_from_file_location("code_quality_baseline", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_code_quality_baseline_policy_defined():
    snap = json.loads(_SNAP.read_text(encoding="utf-8"))
    pol = snap["policy"]
    assert pol["max_function_lines_target"] == 120
    assert set(pol["scope_dirs"]) == {"routes", "services", "core", "utils", "robots", "middleware"}
    assert "tests" in pol["excluded"]
    m = snap["metrics"]
    assert m["files_count"] > 100
    assert m["functions_total"] > 1000
    for k in pol["ratchet_metrics"]:
        assert isinstance(m[k], int) and m[k] >= 0


def test_code_quality_ratchet_caps_never_grow():
    mod = _load_analyzer()
    snap = json.loads(_SNAP.read_text(encoding="utf-8"))
    cur = mod.analyze_backend(_BACKEND)
    for key in snap["policy"]["ratchet_metrics"]:
        assert cur[key] <= snap["metrics"][key], f"{key} grew: {snap['metrics'][key]} -> {cur[key]}"
    # anti-cheat: scope must not have been gutted to shrink metrics
    assert cur["files_count"] >= int(snap["metrics"]["files_count"] * 0.9)
