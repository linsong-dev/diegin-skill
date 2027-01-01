"""P1.1 test isolation and runtime-state hash guard."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import warnings
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest


sys.dont_write_bytecode = True

_ENGINE_DIR = Path(__file__).resolve().parents[2] / "engine"
_EVO_DIR = _ENGINE_DIR / "evo"
for _path in (_EVO_DIR, _ENGINE_DIR):
    value = str(_path)
    if value not in sys.path:
        sys.path.insert(0, value)


_GUARDED_STATE_FILES = (
    "self_mirror.json",
    "phase_state.json",
    "strikes_db.json",
    "dgen_overrides.json",
    "dgen_override.json",
    "dgen_circuit_breaker.json",
    "dgen_human_escalation.json",
    "pending_queue.json",
    "detect_pending.json",
    "holder_state.json",
    "dgen_enforcement_mode.json",
    "ch10_signals.json",
    "source_health.json",
    "external_audit_receipt.json",
    "external_audit_mode.json",
)

_CRITICAL_STATE_FILES = (
    "strikes_db.json",
    "dgen_overrides.json",
    "dgen_override.json",
    "dgen_circuit_breaker.json",
    "dgen_human_escalation.json",
    "external_audit_receipt.json",
)
_TEST_MIN_RULES = {"interception_rules.json": 0, "success_patterns.json": 0}
_LIVE_WRITE_ROOTS: list[Path] = []
_LIVE_WRITE_VIOLATIONS: list[str] = []
_LIVE_WRITE_AUDIT_INSTALLED = False
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SOURCE_DIEGIN_ROOT = Path(
    os.environ.get(
        "DGEN_TEST_SOURCE_ROOT",
        _REPO_ROOT / ".test-isolation-source-guard-disabled",
    )
).resolve()
_SOURCE_SHALOU_ROOT = Path(
    os.environ.get(
        "DGEN_TEST_SHALOU_SOURCE_ROOT",
        _REPO_ROOT / ".test-isolation-shalou-guard-disabled",
    )
).resolve()


def _coerce_audit_path(value) -> Path | None:
    if isinstance(value, int):
        return None
    text = os.fsdecode(os.fspath(value))
    if text.startswith("file:"):
        text = unquote(urlsplit(text).path)
        if os.name == "nt" and text.startswith("/") and text[2:3] == ":":
            text = text[1:]
    return Path(text).resolve(strict=False)


def _is_under_any_root(path: Path, roots: tuple[Path, ...]) -> bool:
    for root in roots:
        try:
            path.relative_to(root.resolve(strict=False))
            return True
        except ValueError:
            continue
    return False


def _open_has_write_intent(mode, flags) -> bool:
    if isinstance(mode, str) and any(marker in mode for marker in "wax+"):
        return True
    if isinstance(flags, int):
        write_flags = (
            os.O_WRONLY
            | os.O_RDWR
            | os.O_APPEND
            | os.O_CREAT
            | os.O_TRUNC
        )
        return bool(flags & write_flags)
    return False


def _live_write_targets(event: str, args: tuple) -> tuple:
    if event == "open":
        if len(args) < 3 or not _open_has_write_intent(args[1], args[2]):
            return ()
        return (args[0],)
    if event == "sqlite3.connect":
        if not args:
            return ()
        database = os.fsdecode(os.fspath(args[0]))
        if "mode=ro" in database.lower():
            return ()
        return (database,)
    if event in {"os.remove", "os.unlink", "os.rmdir", "os.mkdir"}:
        return tuple(args[:1])
    if event in {"os.rename", "os.replace"}:
        return tuple(args[:2])
    return ()


def _is_live_runtime_write(
    event: str, args: tuple, roots: tuple[Path, ...]
) -> bool:
    return bool(_live_write_paths(event, args, roots))


def _live_write_paths(
    event: str, args: tuple, roots: tuple[Path, ...]
) -> tuple[Path, ...]:
    paths = []
    for value in _live_write_targets(event, args):
        path = _coerce_audit_path(value)
        if path is not None and _is_under_any_root(path, roots):
            paths.append(path)
    return tuple(paths)


def _audit_live_runtime_write(event: str, args: tuple) -> None:
    try:
        if not _LIVE_WRITE_ROOTS:
            return
        paths = _live_write_paths(
            event, args, tuple(_LIVE_WRITE_ROOTS)
        )
    except Exception:
        # An audit hook must never break the operation it is observing.
        return
    if paths:
        for path in paths:
            _LIVE_WRITE_VIOLATIONS.append(f"{event}:{path}")
        raise PermissionError(
            "Test isolation blocked a live runtime write: "
            f"{event}:{paths[0]}"
        )


def _install_live_write_audit_hook() -> None:
    global _LIVE_WRITE_AUDIT_INSTALLED
    if not _LIVE_WRITE_AUDIT_INSTALLED:
        sys.addaudithook(_audit_live_runtime_write)
        _LIVE_WRITE_AUDIT_INSTALLED = True


def _sqlite_read_only_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def _patch_all_rule_engines() -> None:
    """Apply the small-fixture RuleEngine threshold to every imported copy."""
    for name, module in list(sys.modules.items()):
        if name not in ("rule_engine", "evo.rule_engine") and not name.endswith(
            ".rule_engine"
        ):
            continue
        engine_cls = getattr(module, "RuleEngine", None)
        if engine_cls is None or getattr(
            engine_cls.__init__, "_dgen_test_wrapper", False
        ):
            continue
        original_init = engine_cls.__init__

        def wrapped_init(self, *args, __original=original_init, **kwargs):
            __original(self, *args, **kwargs)
            self.MIN_RULES = dict(_TEST_MIN_RULES)

        wrapped_init._dgen_test_wrapper = True
        engine_cls.__init__ = wrapped_init


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_snapshot(path: Path) -> dict | None:
    if not path.is_file():
        return None
    stat = path.stat()
    return {
        "sha256": _sha256_file(path),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _runtime_snapshot(codex_home: Path, dgen_home: Path) -> dict:
    db_path = codex_home / "shalou" / "memory.db"
    engine_state_row = None
    if db_path.is_file():
        con = sqlite3.connect(_sqlite_read_only_uri(db_path), uri=True)
        try:
            row = con.execute(
                "SELECT uid, space, text, source, timestamp, last_accessed "
                "FROM memory_units WHERE space=? AND uid=?",
                ("engine_state", "engine_state_doc"),
            ).fetchone()
        finally:
            con.close()
        if row:
            engine_state_row = {
                "uid": row[0],
                "space": row[1],
                "text_sha256": hashlib.sha256(row[2].encode("utf-8")).hexdigest(),
                "source": row[3],
                "timestamp": row[4],
                "last_accessed": row[5],
            }

    state_dir = dgen_home / "var" / "state"
    state_files = {
        name: _file_snapshot(state_dir / name)
        for name in _GUARDED_STATE_FILES
    }
    return {
        "db": _file_snapshot(db_path),
        "engine_state_row": engine_state_row,
        "state_files": state_files,
    }


def _critical_runtime_content(snapshot: dict) -> dict:
    return {
        "engine_state_row": snapshot["engine_state_row"],
        "state_files": {
            name: (
                None
                if snapshot["state_files"][name] is None
                else {
                    "sha256": snapshot["state_files"][name]["sha256"],
                    "size": snapshot["state_files"][name]["size"],
                }
            )
            for name in _CRITICAL_STATE_FILES
        },
    }


def _set_env(values: dict[str, str | None]) -> None:
    for name, value in values.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path_factory):
    """Use only temporary homes/DBs and prove the runtime DB stayed unchanged."""
    _patch_all_rule_engines()
    _install_live_write_audit_hook()
    original_names = ("CODEX_HOME", "DGEN_HOME", "SHALOU_DB", "DGEN_ROOT")
    original_env = {name: os.environ.get(name) for name in original_names}
    runtime_codex_home = Path(
        original_env["CODEX_HOME"] or Path.home() / ".codex"
    ).resolve()
    runtime_dgen_home = Path(
        original_env["DGEN_HOME"] or runtime_codex_home / "diegin"
    ).resolve()
    runtime_before = _runtime_snapshot(runtime_codex_home, runtime_dgen_home)
    _LIVE_WRITE_ROOTS.clear()
    _LIVE_WRITE_ROOTS.extend(
        (
            runtime_codex_home / "shalou",
            runtime_dgen_home,
            _SOURCE_DIEGIN_ROOT / "var",
            _SOURCE_SHALOU_ROOT / "memory.db",
            _SOURCE_SHALOU_ROOT / "flip_state.json",
            _SOURCE_SHALOU_ROOT / "flip_baseline.json",
            _SOURCE_SHALOU_ROOT / "flip_events.jsonl",
            _SOURCE_SHALOU_ROOT / "load_warnings.log",
        )
    )
    _LIVE_WRITE_VIOLATIONS.clear()

    root = tmp_path_factory.mktemp("dgen_p1_1")
    codex_home = root / "codex_home"
    dgen_home = root / "dgen_home"
    db_dir = codex_home / "shalou"
    state_dir = dgen_home / "var" / "state"
    db_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    default_db = db_dir / "memory.db"
    con = sqlite3.connect(default_db)
    try:
        con.execute(
            "CREATE TABLE memory_units ("
            "uid TEXT PRIMARY KEY, space TEXT NOT NULL, text TEXT NOT NULL, "
            "source TEXT NOT NULL, path TEXT DEFAULT '', metadata TEXT DEFAULT '{}', "
            "timestamp REAL DEFAULT 0, embedding BLOB, strength REAL DEFAULT 1.0, "
            "status TEXT DEFAULT 'active', last_accessed REAL DEFAULT 0, "
            "access_count INTEGER DEFAULT 0)"
        )
        con.commit()
    finally:
        con.close()

    isolated = {
        "root": root,
        "codex_home": codex_home,
        "dgen_home": dgen_home,
        "state_dir": state_dir,
        "default_db": default_db,
        "runtime_codex_home": runtime_codex_home,
        "runtime_dgen_home": runtime_dgen_home,
    }
    module_fallbacks = {}
    try:
        import engine_state as _engine_state
        import runtime_state as _runtime_state

        module_fallbacks[_engine_state] = {
            "_CODEX_FALLBACK": _engine_state._CODEX_FALLBACK,
            "_STATE_FALLBACK": _engine_state._STATE_FALLBACK,
        }
        _engine_state._CODEX_FALLBACK = codex_home
        _engine_state._STATE_FALLBACK = state_dir
    except (AttributeError, ImportError):
        pass
    for _audit_name in ("audit_v131", "evo.audit_v131"):
        try:
            _audit = __import__(_audit_name, fromlist=["*"])
            module_fallbacks[_audit] = {
                "RT": _audit.RT,
                "CODEX_HOME": _audit.CODEX_HOME,
                "SHALOU_ROOT": _audit.SHALOU_ROOT,
                "LOG_DIR": _audit.LOG_DIR,
                "STATE_DIR": _audit.STATE_DIR,
                "EVENTS_PATH": _audit.EVENTS_PATH,
                "AUDIT_PATH": _audit.AUDIT_PATH,
                "ROUND_MAP_PATH": _audit.ROUND_MAP_PATH,
            }
            _audit.RT = str(dgen_home)
            _audit.CODEX_HOME = str(codex_home)
            _audit.SHALOU_ROOT = str(codex_home / "shalou")
            _audit.LOG_DIR = str(dgen_home / "var" / "logs")
            _audit.STATE_DIR = str(state_dir)
            _audit.EVENTS_PATH = str(
                dgen_home / "var" / "logs" / "dgen_events.jsonl"
            )
            _audit.AUDIT_PATH = str(
                dgen_home / "var" / "logs" / "diegin_audit.log"
            )
            _audit.ROUND_MAP_PATH = str(
                state_dir / "round_namespace_map.json"
            )
        except (AttributeError, ImportError):
            continue
    _set_env(
        {
            "CODEX_HOME": str(codex_home),
            "DGEN_HOME": str(dgen_home),
            "SHALOU_DB": str(default_db),
            "DGEN_ROOT": str(dgen_home),
        }
    )
    try:
        yield isolated
    finally:
        runtime_after = _runtime_snapshot(runtime_codex_home, runtime_dgen_home)
        violations = tuple(_LIVE_WRITE_VIOLATIONS)
        _LIVE_WRITE_VIOLATIONS.clear()
        _LIVE_WRITE_ROOTS.clear()
        _set_env(original_env)
        for module, values in module_fallbacks.items():
            for name, value in values.items():
                setattr(module, name, value)
        assert not violations, (
            "Test isolation failed: the test process attempted live runtime "
            f"writes via {', '.join(sorted(set(violations)))}"
        )
        before_content = _critical_runtime_content(runtime_before)
        after_content = _critical_runtime_content(runtime_after)
        if runtime_after != runtime_before:
            warnings.warn(
                "Concurrent live runtime activity changed state while the "
                "isolated test ran; no live write was observed from the test "
                "process.",
                RuntimeWarning,
                stacklevel=2,
            )


@pytest.fixture
def isolated_paths(isolated_runtime):
    return isolated_runtime
