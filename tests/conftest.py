"""Run source-repository pytest from a disposable copy before collection."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


_ISOLATED_ENV = "DGEN_PYTEST_ISOLATED_COPY"
_REPO_ROOT = Path(__file__).resolve().parents[1]


def _ignore_source_copy(_directory: str, names: list[str]) -> set[str]:
    ignored = {
        ".git",
        ".pytest_cache",
        ".venv",
        "__pycache__",
        "skills",
        "var",
    }
    return {name for name in names if name in ignored}


def _run_isolated_copy(args: list[str], capture_manager=None) -> int:
    if os.environ.get(_ISOLATED_ENV) == "1":
        return 0
    if not (_REPO_ROOT / ".git").is_dir():
        return 0

    # This hook is a process bootstrap: the outer pytest instance never
    # collects tests. Suspend its fd capture before running the disposable
    # child so finalization cannot observe a capture stream already reaped by
    # the child process.
    if capture_manager is not None:
        capture_manager.suspend_global_capture(in_=True)

    temp_root = Path(tempfile.mkdtemp(prefix="dgen_pytest_source_copy_"))
    copy_root = temp_root / _REPO_ROOT.name
    try:
        shutil.copytree(
            _REPO_ROOT,
            copy_root,
            ignore=_ignore_source_copy,
        )
        env = os.environ.copy()
        env[_ISOLATED_ENV] = "1"
        env["DGEN_TEST_ALL_ISOLATED_COPY"] = "1"
        env["DGEN_TEST_SOURCE_ROOT"] = str(_REPO_ROOT)
        env["DGEN_TEST_SHALOU_SOURCE_ROOT"] = str(
            _REPO_ROOT.parent / "shalou"
        )
        env["TEMP"] = str(temp_root)
        env["TMP"] = str(temp_root)
        command = [sys.executable, "-m", "pytest", *args]
        completed = subprocess.run(
            command,
            cwd=copy_root,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if completed.stdout:
            stream = sys.stdout or sys.__stdout__
            output = completed.stdout.encode("utf-8", errors="replace")
            buffer = getattr(stream, "buffer", None)
            if buffer is not None:
                buffer.write(output)
                buffer.flush()
            else:
                stream.write(completed.stdout)
                stream.flush()
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
    return completed.returncode


def pytest_cmdline_main(config):
    if os.environ.get(_ISOLATED_ENV) == "1":
        return None
    if not (_REPO_ROOT / ".git").is_dir():
        return None
    capture_manager = config.pluginmanager.getplugin("capturemanager")
    result = _run_isolated_copy(
        list(config.invocation_params.args),
        capture_manager=capture_manager,
    )
    # The outer pytest is only a dispatcher. Exit directly after the child has
    # completed and its output has been flushed, bypassing the now-suspended
    # outer capture finalizer.
    os._exit(result)
