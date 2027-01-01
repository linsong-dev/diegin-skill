"""Tests must never delete the live Shalou runtime root."""
from __future__ import annotations

import ast
from pathlib import Path


def test_tests_never_remove_runtime_shalou_root():
    tests_root = Path(__file__).resolve().parents[1]
    violations = []
    for path in tests_root.rglob("*.py"):
        source = path.read_text(encoding="utf-8-sig")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (
                isinstance(func, ast.Attribute)
                and func.attr == "rmtree"
            ):
                continue
            segment = ast.get_source_segment(source, node) or ""
            if "CODEX_HOME" in segment and "shalou" in segment:
                violations.append(
                    "%s:%d" % (path.relative_to(tests_root), node.lineno)
                )
    assert violations == [], (
        "tests must only remove their own temporary roots: %s"
        % ", ".join(violations)
    )


def test_test_all_bootstraps_temporary_dgen_root():
    test_all = Path(__file__).resolve().parents[2] / "engine" / "test_all.py"
    source = test_all.read_text(encoding="utf-8-sig")

    assert 'mkdtemp(prefix="dgen_test_all_isolation_")' in source
    assert 'os.environ["DGEN_ROOT"] = _ISOLATED_ROOT' in source
    assert 'if not os.environ.get("DGEN_ROOT"):' not in source
    assert "_INHERITED_DGEN_ROOT" in source
    assert "atexit.register(shutil.rmtree" in source
    assert "_bootstrap_source_copy_runner()" in source
    assert 'DGEN_TEST_ALL_ISOLATED_COPY' in source
    assert 'if not os.path.isdir(os.path.join(_REPO_ROOT, ".git"))' not in source


def test_pytest_bootstraps_source_copy_before_collection():
    bootstrap = (
        Path(__file__).resolve().parents[1] / "conftest.py"
    ).read_text(encoding="utf-8")

    assert "def pytest_cmdline_main(config):" in bootstrap
    assert "_run_isolated_copy(" in bootstrap
    assert '"-m",' in bootstrap
    assert '"pytest",' in bootstrap
    assert 'DGEN_PYTEST_ISOLATED_COPY' in bootstrap
    assert '"var",' in bootstrap
    assert 'completed.stdout.encode("utf-8", errors="replace")' in bootstrap
    assert "buffer.write(output)" in bootstrap
