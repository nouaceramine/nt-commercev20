#!/usr/bin/env python3
"""P681 code-quality baseline — deterministic stdlib AST metrics + ratchet policy.

Scope (backend production code only — tests/migrations excluded):
  routes/, services/, core/, utils/, robots/, middleware/

Metrics tracked:
  - functions_over_120_lines : functions with span > 120 lines (target: 0 for new code; ratchet cap)
  - max_function_lines       : longest single function span (ratchet cap)
  - bare_except_clauses      : `except:` without exception type (ratchet cap — hides crashes)
  - max_cyclomatic_complexity: highest McCabe-like decision count per function (ratchet cap)

Ratchet rule: a change must NEVER increase any cap metric above the committed snapshot.
Intentional refactoring that improves metrics can refresh the snapshot explicitly via:
  python3 backend/scripts/code_quality_baseline.py --write
"""
import argparse
import ast
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SNAPSHOT = BACKEND_ROOT / "tests" / "code_quality_baseline.json"

SCOPE_DIRS = ["routes", "services", "core", "utils", "robots", "middleware"]
MAX_FUNCTION_LINES_TARGET = 120

_DECISION_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp, ast.ExceptHandler)


def _func_complexity(fn_node) -> int:
    score = 1
    stack = list(ast.iter_child_nodes(fn_node))
    # walk children but do not descend into nested function definitions
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, _DECISION_NODES):
            score += 1
        elif isinstance(node, ast.BoolOp):
            score += max(1, len(node.values) - 1)
        elif isinstance(node, ast.comprehension):
            score += len(node.ifs)
        elif isinstance(node, ast.match_case):
            score += 1
        stack.extend(ast.iter_child_nodes(node))
    return score


def _iter_scope_files(backend_root: Path):
    files = []
    for d in SCOPE_DIRS:
        root = backend_root / d
        if root.is_dir():
            files.extend(p for p in root.rglob("*.py") if "__pycache__" not in str(p))
    return sorted(files, key=lambda p: str(p))


def analyze_backend(backend_root: Path) -> dict:
    files_count = 0
    total_lines = 0
    functions_total = 0
    functions_over_120 = 0
    max_function_lines = 0
    bare_except = 0
    max_cyc = 0

    for path in _iter_scope_files(backend_root):
        try:
            src = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src)
        except SyntaxError:
            continue
        files_count += 1
        total_lines += len(src.splitlines())
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                span = (node.end_lineno or node.lineno) - node.lineno + 1
                functions_total += 1
                if span > MAX_FUNCTION_LINES_TARGET:
                    functions_over_120 += 1
                if span > max_function_lines:
                    max_function_lines = span
                cyc = _func_complexity(node)
                if cyc > max_cyc:
                    max_cyc = cyc
            elif isinstance(node, ast.ExceptHandler) and node.type is None:
                bare_except += 1

    return {
        "files_count": files_count,
        "total_lines": total_lines,
        "functions_total": functions_total,
        "functions_over_120_lines": functions_over_120,
        "max_function_lines": max_function_lines,
        "bare_except_clauses": bare_except,
        "max_cyclomatic_complexity": max_cyc,
    }


def build_snapshot(backend_root: Path) -> dict:
    return {
        "version": 1,
        "policy": {
            "scope_dirs": SCOPE_DIRS,
            "excluded": ["tests", "__pycache__"],
            "max_function_lines_target": MAX_FUNCTION_LINES_TARGET,
            "ratchet_metrics": [
                "functions_over_120_lines",
                "max_function_lines",
                "bare_except_clauses",
                "max_cyclomatic_complexity",
            ],
            "rule": "Caps never increase unless explicitly rebaselined after verified refactoring.",
        },
        "metrics": analyze_backend(backend_root),
    }


def check_snapshot(backend_root: Path, snapshot_path: Path) -> list:
    snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
    base = snap["metrics"]
    cur = analyze_backend(backend_root)
    violations = []
    for key in snap["policy"]["ratchet_metrics"]:
        if cur[key] > base[key]:
            violations.append(f"{key} grew: {base[key]} -> {cur[key]} (cap exceeded)")
    return violations


def main():
    ap = argparse.ArgumentParser(description="P681 code-quality baseline")
    ap.add_argument("--write", action="store_true", help="Write/refresh baseline snapshot")
    ap.add_argument("--check", action="store_true", help="Check current code against snapshot caps")
    ap.add_argument("--snapshot", default=str(DEFAULT_SNAPSHOT))
    args = ap.parse_args()
    snap_path = Path(args.snapshot)
    if args.write:
        snap_path.parent.mkdir(parents=True, exist_ok=True)
        snap = build_snapshot(BACKEND_ROOT)
        snap_path.write_text(json.dumps(snap, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(json.dumps(snap["metrics"], ensure_ascii=False))
        return 0
    violations = check_snapshot(BACKEND_ROOT, snap_path)
    if violations:
        print("\n".join(violations))
        return 1
    print("code-quality baseline OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
