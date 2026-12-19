"""Pure helpers behind the chat harness."""

from __future__ import annotations

from pathlib import Path
import subprocess

from ouroboros.gui import harness, installers, workspace


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def _problem(cwd: Path) -> str | None:
    return workspace.workspace_problem(workspace.git_state(str(cwd)))


def test_workspace_problem_reports_missing_repo_and_commit(tmp_path: Path) -> None:
    assert "not a git" in (_problem(tmp_path) or "")
    _git(tmp_path, "init", "-q")
    assert "no commits" in (_problem(tmp_path) or "")
    (tmp_path / "a.txt").write_text("a")
    _git(tmp_path, "add", "a.txt")
    _git(
        tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"
    )
    assert _problem(tmp_path) is None


def test_item_text_prefers_description() -> None:
    assert (
        harness._item_text({"description": "Returns True", "verify_command": "x"}) == "Returns True"
    )
    assert harness._item_text("plain") == "plain"


def test_effective_runtime_routes_sdkless_claude_to_cli(monkeypatch) -> None:
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: None if name == "claude_agent_sdk" else real(name, *a, **k),
    )
    assert harness.effective_runtime("claude", public=True) == "claude-cli"
    assert harness.effective_runtime("codex", public=True) == "codex"


def test_installer_commands_are_fixed_vendor_commands() -> None:
    methods = {m["id"]: m for m in installers.methods_for("codex")}
    assert methods["npm"]["command"] == "npm install -g @openai/codex"
    script = installers.find("opencode", "script")
    assert script is not None
    assert installers.argv(script)[:2] == ["/bin/bash", "-c"]
    assert installers.methods_for("nonexistent") == []


def test_reloaded_chats_are_marked_interrupted(isolated_home: Path) -> None:
    import json

    chats = harness.chats_dir()
    (chats / "abc123.json").write_text(
        json.dumps(
            {
                "id": "abc123",
                "title": "t",
                "mode": "interview",
                "status": "thinking",
                "suggestion": {"pending": True, "question": "q"},
                "messages": [],
            }
        )
    )
    loaded = harness.Harness().get("abc123")
    assert loaded is not None
    assert loaded["status"] == "interrupted"
    assert loaded["suggestion"] == {"pending": False}


def test_create_rejects_missing_folder(isolated_home: Path) -> None:
    import pytest

    with pytest.raises(ValueError):
        harness.Harness().create({"goal": "x", "cwd": str(isolated_home / "nope")})


def test_auto_profile_wins_over_implicit_claude_fallback() -> None:
    from unittest.mock import patch

    from ouroboros.gui.harness import _auto_runtime_override

    with (
        patch("ouroboros.config.loader.load_config") as load,
        patch("ouroboros.gui.harness.effective_runtime", return_value="claude-cli"),
    ):
        load.return_value.orchestrator.runtime_profile.stages = {"execute": "devin"}
        assert _auto_runtime_override(None) is None
        assert _auto_runtime_override("claude-cli") == "claude-cli"
        load.return_value.orchestrator.runtime_profile = None
        assert _auto_runtime_override(None) == "claude-cli"
