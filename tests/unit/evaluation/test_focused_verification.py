"""Regression tests for diff-driven verification and final Auto verdicts."""

from pathlib import Path
import subprocess
from unittest.mock import AsyncMock

import pytest

from ouroboros.core.types import Result
from ouroboros.evaluation.artifact_collector import ArtifactCollector, git_changes
from ouroboros.evaluation.focused import GESTURES, select_suites
from ouroboros.gui.harness import _AUTO_WATCH, _auto_outcome
from ouroboros.mcp.tools.evaluation_job import run_evaluation_job
from ouroboros.mcp.types import MCPToolResult


def test_evidence(tmp_path: Path):
    def git(*args):
        subprocess.run(
            [
                "git",
                "-c",
                "user.email=test@example.org",
                "-c",
                "user.name=Test",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=tmp_path,
            check=True,
        )

    git("init", "-q")
    path = tmp_path / GESTURES
    path.mkdir(parents=True)
    service = path / "service.ts"
    service.write_text("old\n")
    git("add", ".")
    git("commit", "-qm", "baseline")
    service.write_text("new\n")
    git("add", ".")
    (path / "test").mkdir()
    (path / "test/contextMenuPolicy.test.ts").write_text("unit")
    (tmp_path / "_dist").mkdir()
    (tmp_path / "_dist/app.js").write_text("generated")
    (tmp_path / ".env.local").write_text("private")
    paths, _ = git_changes(tmp_path)
    suites = select_suites(tmp_path, paths)
    assert [Path(p).name for p in suites] == [
        "contextMenuPolicy.test.ts",
        "mouseGestureService.test.ts",
    ]
    files = ArtifactCollector().collect("File: _dist/app.js", str(tmp_path)).files
    assert "+new" in files[0].content
    assert {f.content.strip() for f in files[1:]} == {"new", "unit"}


@pytest.mark.parametrize(
    ("approval", "expected"),
    [
        ("REJECTED", "failed"),
        ("NOT APPROVED (unverified)", "unverified"),
        ("APPROVED", "completed"),
    ],
)
def test_outcome(approval, expected):
    found = _AUTO_WATCH["approval"].match("Final Approval: " + approval)
    assert found
    markers = {"approval": found[1]}
    assert _auto_outcome("succeeded", False, "completed", markers) == expected
    assert _auto_outcome("succeeded", True, "completed", markers) == "stopped"
    assert (
        _auto_outcome("succeeded", False, "completed", {"artifact": "complete_unverified"})
        == "unverified"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [False, True])
async def test_retry(success):
    def result(ok):
        return Result.ok(
            MCPToolResult(content=(), meta={"final_approved": ok, "evidence_missing": not ok})
        )

    handler = AsyncMock()
    handler.handle.side_effect = [result(False), result(success)]
    answer = await run_evaluation_job(
        evaluate_handler=handler,
        arguments={},
        session_id="s",
        deadline_seconds=30,
        force_in_process=True,
        auto_evolve=True,
        event_store=None,
        job_manager=None,
        start_ralph_handler=None,
    )
    assert handler.handle.await_count == 2
    assert answer.meta["final_approved"] == success
    if not success:
        assert answer.meta["chained_ralph_skipped"] == "insufficient_evidence"
