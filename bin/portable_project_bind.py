#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ensure a portable Codex project exists and is selected before UI startup."""
from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import uuid


def _send(proc, payload):
    proc.stdin.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    proc.stdin.flush()


def _read_until(proc, request_id, timeout_lines=200):
    for _ in range(timeout_lines):
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("app-server closed before response id=%s" % request_id)
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if message.get("id") == request_id:
            if "error" in message:
                raise RuntimeError("app-server error: %s" % json.dumps(message["error"]))
            return message.get("result") or {}
    raise RuntimeError("app-server response id=%s not found" % request_id)


def _project_rpc(codex_exe, root, env, method, params):
    proc = subprocess.Popen(
        [codex_exe, "app-server", "--stdio"],
        cwd=root,
        env=env,
        text=True,
        encoding="utf-8",
        errors="strict",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _send(proc, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "clientInfo": {"name": "portable-project-bind", "version": "1.0"},
                "capabilities": {"experimentalApi": True},
            },
        })
        _read_until(proc, 1)
        _send(proc, {"jsonrpc": "2.0", "method": "initialized", "params": {}})
        _send(proc, {"jsonrpc": "2.0", "id": 2, "method": method, "params": params})
        return _read_until(proc, 2)
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()


def _write_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp_%d" % os.getpid()
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(temp, path)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--codex-home", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--name", default="稳定观察")
    args = parser.parse_args(argv)

    root = os.path.abspath(args.root)
    codex_home = os.path.abspath(args.codex_home)
    workspace = os.path.abspath(args.workspace)
    os.makedirs(workspace, exist_ok=True)
    codex_exe = os.path.join(root, "OpenAI.Codex", "app", "resources", "codex.exe")
    if not os.path.isfile(codex_exe):
        raise FileNotFoundError(codex_exe)

    env = os.environ.copy()
    env["CODEX_HOME"] = codex_home
    env["USERPROFILE"] = os.path.join(codex_home, "profile")
    env["HOME"] = env["USERPROFILE"]
    env["CODEX_APP_SERVER_FORCE_CLI"] = "1"
    project = None
    listing = _project_rpc(codex_exe, root, env, "project/list", {"limit": 100})
    for item in listing.get("data") or []:
        roots = {
            os.path.normcase(os.path.abspath(r.get("path", "")))
            for r in item.get("roots") or []
        }
        if os.path.normcase(workspace) in roots:
            project = item
            break
    if project is None:
        idem = uuid.uuid5(
            uuid.NAMESPACE_URL, "dgen-portable-project:" + workspace
        ).hex
        created = _project_rpc(
            codex_exe,
            root,
            env,
            "project/create",
            {
                "idempotencyKey": idem,
                "name": args.name,
                "roots": [{"path": workspace}],
                "metadata": {"purpose": "stable-observation"},
            },
        )
        project = created["project"]

    app_project_id = project["id"]
    legacy_id = str(
        uuid.uuid5(uuid.NAMESPACE_URL, "dgen-legacy-project:" + workspace)
    )
    state_path = os.path.join(codex_home, ".codex-global-state.json")
    try:
        with open(state_path, "r", encoding="utf-8-sig") as handle:
            state = json.load(handle)
    except Exception:
        state = {}
    if not isinstance(state, dict):
        state = {}
    now_ms = int(datetime.datetime.now().timestamp() * 1000)
    local_projects = state.setdefault("local-projects", {})
    if not isinstance(local_projects, dict):
        local_projects = {}
        state["local-projects"] = local_projects
    existing_legacy = None
    for key, value in local_projects.items():
        roots = value.get("rootPaths") if isinstance(value, dict) else None
        if isinstance(roots, list) and any(
            os.path.normcase(os.path.abspath(str(path)))
            == os.path.normcase(workspace)
            for path in roots
        ):
            existing_legacy = key
            break
    if existing_legacy:
        legacy_id = existing_legacy
    current = local_projects.get(legacy_id, {})
    local_projects[legacy_id] = {
        "id": legacy_id,
        "name": args.name,
        "rootPaths": [workspace],
        "createdAt": int(current.get("createdAt") or now_ms),
        "updatedAt": now_ms,
    }

    order = state.get("project-order")
    if not isinstance(order, list):
        order = []
    if legacy_id not in order:
        order.append(legacy_id)
    state["project-order"] = order

    host_key = "local:" + codex_home
    mappings = state.setdefault(
        "app-server-project-id-by-legacy-project-id-by-host", {}
    )
    if not isinstance(mappings, dict):
        mappings = {}
        state["app-server-project-id-by-legacy-project-id-by-host"] = mappings
    mappings.setdefault(host_key, {})[legacy_id] = app_project_id

    migrations = state.setdefault(
        "electron-owner-value:app-server-projects-migration-by-host:signed-out",
        {},
    )
    if not isinstance(migrations, dict):
        migrations = {}
        state[
            "electron-owner-value:app-server-projects-migration-by-host:signed-out"
        ] = migrations
    migrations[host_key] = {
        "version": 1,
        "projectsMigrated": True,
        "threadAssignmentsMigrated": False,
        "pendingThreadAssignmentIds": [],
    }
    state["electron-owner-value:selected-project:signed-out"] = {
        "type": "local",
        "projectId": legacy_id,
    }
    atom_state = state.setdefault("electron-persisted-atom-state", {})
    tabs = atom_state.setdefault("settings-workspace-tabs-v1", {})
    tab_key = '[null,null,"local"]'
    tab = tabs.setdefault(
        tab_key,
        {
            "version": 1,
            "checkpoint": {
                "routes": [],
                "topology": {
                    "focusArea": "main",
                    "layoutMode": "split",
                    "right": {
                        "activeTabId": None,
                        "open": False,
                        "tabIds": [],
                    },
                    "rightPanelFullWidth": False,
                    "tabsHidden": False,
                },
                "version": 1,
            },
            "tabsHidden": False,
            "selectedSurface": "chat",
            "sidePanelSelectedSurface": "content",
            "sidePanelContentTabId": None,
            "scrollLeft": 0,
            "composerPresentation": "compact",
            "composerVisible": True,
        },
    )
    tab["selectedProject"] = legacy_id
    _write_json(state_path, state)
    print(json.dumps({
        "ok": True,
        "project_id": app_project_id,
        "legacy_project_id": legacy_id,
        "workspace": workspace,
        "state_path": state_path,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
