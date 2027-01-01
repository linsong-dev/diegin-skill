# -*- coding: utf-8 -*-
from __future__ import annotations

import doc_locator


def test_doc_root_can_be_derived_from_codex_home(tmp_path, monkeypatch):
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    monkeypatch.delenv("DGEN_HOME", raising=False)
    monkeypatch.delenv("DGEN_DOC_ROOT", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    assert doc_locator._home() == str(codex_home / "diegin")
    assert doc_locator.derive_root() == str(tmp_path / "迭进沙漏" / "真源")
