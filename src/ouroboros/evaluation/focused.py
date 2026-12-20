"""Select trusted Floorp browser tests using actual workspace changes."""

from __future__ import annotations

from pathlib import Path
import re
import sys

from ouroboros.evaluation.artifact_collector import eligible, git_changes
from ouroboros.evaluation.models import CheckResult, CheckType

CHROME = Path("browser-features/chrome/common")
GESTURES = CHROME / "mouse-gesture"


def select_suites(root: Path, changes: list[Path]) -> list[str]:
    selected: set[Path] = set()
    for path in changes:
        rel = path.relative_to(root)
        if not rel.is_relative_to(CHROME) or not rel.name.endswith((".ts", ".tsx")):
            continue
        if rel.is_relative_to(GESTURES):
            selected.update(
                GESTURES / "test" / name
                for name in ("contextMenuPolicy.test.ts", "mouseGestureService.test.ts")
            )
        if rel.name.endswith(".test.ts"):
            selected.add(rel)
        else:

            def normalize(s: str) -> str:
                return re.sub("[^a-z0-9]", "", s.lower())

            for test in (path.parent / "test").glob("*.test.ts"):
                if normalize(test.name[:-8]) == normalize(path.stem):
                    selected.add(test.relative_to(root))
    return sorted(p.as_posix() for p in selected if eligible(root, root / p))


async def focused_check(root: Path) -> CheckResult | None:
    from ouroboros.evaluation.mechanical import run_command

    root = root.resolve()
    env = Path.home() / ".local/floorp-checks/browser/env"
    if not env.is_file() or not (root / "floorp-runtime.lock.json").is_file():
        return None
    paths, _ = git_changes(root)
    suites = select_suites(root, paths)
    if not suites:
        return None
    runner = Path(__file__).with_name("floorp_browser.py")
    command = (
        "bash",
        "-ec",
        'Q="$HOME/.local/floorp-checks"; source "$Q/browser/env"; exec flock -w 10 "$B/gate.lock" "$@"',
        "floorp",
        sys.executable,
        "-I",
        "-Bu",
        str(runner),
        *suites,
    )
    for attempt in (1, 2):
        # A second launch is only appropriate for missing evidence.
        result = await run_command(command, timeout=95, working_dir=root)
        failed = "FAIL focused assertion" in result.stdout.splitlines()
        if failed or result.return_code == 0 or attempt == 2:
            break
    missing = not failed and (result.timed_out or result.return_code != 0)
    passed = not failed and not missing
    message = (
        "Evidence unavailable"
        if missing
        else "Focused tests passed"
        if passed
        else "Focused tests failed"
    )
    return CheckResult(
        check_type=CheckType.TEST,
        passed=passed,
        executed=not missing,
        message=f"{message} (attempt {attempt}): {', '.join(suites)}",
        details={
            "command": ["floorp_browser.py", *suites],
            "return_code": result.return_code,
            "stdout_tail": result.stdout[-1600:],
            "evidence_missing": missing,
            "timed_out": result.timed_out,
        },
    )
