"""Contract tests for the execution-only Devin backend. No real CLI or network."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from typing import Any

import pytest

from ouroboros.backends import get_backend_capability
from ouroboros.gui.settings import SettingsModel, StagedForm
from ouroboros.orchestrator.adapter import DEFAULT_TOOLS, RuntimeHandle
from ouroboros.orchestrator.devin_acp_runtime import DevinAcpRuntime
from ouroboros.orchestrator.runtime_factory import create_agent_runtime

_SERVER = """
import sys,json
def send(**msg):
    print(json.dumps(dict(jsonrpc="2.0", **msg)),flush=True)
def result(req,**data):
    send(id=req["id"],result=data)
def req(method):
    m=json.loads(input())
    assert m["method"]==method
    return m
result(req("initialize"),protocolVersion=1,agentCapabilities={})
s=req("session/new")
assert s["params"]["mcpServers"]==[]
result(s,sessionId="a",modes={"currentModeId":"ask","availableModes":[{"id":"ask"},{"id":"accept-edits"}]})
m=req("session/set_mode")
assert m["params"]=={"sessionId":"a","modeId":"accept-edits"}
result(m)
p=req("session/prompt")
text=p["params"]["prompt"][0]["text"]
assert text.startswith("system\\n\\nexample") and "Never retry" in text
send(id=12,method="session/request_permission",params={"sessionId":"a","options":[]})
assert json.loads(input())["result"]["outcome"]=={"outcome":"cancelled"}
for sid,kind,value in [("b","agent_message_chunk","wrong"),("a","agent_thought_chunk","private"),("a","agent_message_chunk","done")]:
    send(method="session/update",params={"sessionId":sid,"update":{"sessionUpdate":kind,"content":{"type":"text","text":value}}})
send(method="_cognition.ai/agent_stopped",params={})
result(p,stopReason="end_turn")
"""


def test_stage_and_factory(tmp_path: Path) -> None:
    cap = get_backend_capability("devin")
    assert cap and cap.supports_runtime and not cap.supports_llm
    assert not cap.supports_interview_driver
    form = StagedForm.from_json({"stages": {"execute": {"runtime": "devin"}}})
    assert (
        SettingsModel({}).plan_changes(form)["orchestrator.runtime_profile.stages.execute"]
        == "devin"
    )
    runtime = create_agent_runtime(
        backend="devin", llm_backend="opencode", cwd=tmp_path, cli_path=sys.executable
    )
    assert isinstance(runtime, DevinAcpRuntime)
    assert runtime.llm_backend == "opencode"
    assert not runtime.capabilities.targeted_resume
    handle = RuntimeHandle(backend=runtime.runtime_backend, cwd=str(tmp_path))
    assert RuntimeHandle.from_dict(handle.to_dict()) == handle


@pytest.mark.asyncio
async def test_real_stdio_transport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = asyncio.create_subprocess_exec
    calls = []

    async def substitute(*args: str, **kw: Any) -> asyncio.subprocess.Process:
        calls.append(args[1:])
        assert kw["cwd"] == str(tmp_path.resolve())
        assert "OUROBOROS_AGENT_RUNTIME" not in kw["env"]
        return await spawn(sys.executable, "-u", "-c", _SERVER, **kw)

    monkeypatch.setenv("OUROBOROS_AGENT_RUNTIME", "devin")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", substitute)
    runtime = create_agent_runtime(
        backend="devin",
        cli_path=sys.executable,
        cwd=tmp_path,
        model="example",
        permission_mode="acceptEdits",
        startup_output_timeout_seconds=0,
        stdout_idle_timeout_seconds=0,
    )
    assert isinstance(runtime, DevinAcpRuntime)
    assert (runtime.startup_timeout, runtime.idle_timeout) == (60, 300)
    result = await runtime.execute_task_to_result(
        "example", tools=list(DEFAULT_TOOLS), system_prompt="system"
    )
    assert result.is_ok
    task = result.value
    assert task.final_message == "done"
    assert not any("private" in m.content or "wrong" in m.content for m in task.messages)
    assert any(m.data.get("permission_decision") == "deny" for m in task.messages)
    assert calls == [("acp", "--process-model", "in-process", "--model", "example")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "kind"),
    [
        ({"tools": []}, "UnsupportedTools"),
        ({"tools": ["Read"]}, "UnsupportedTools"),
        ({"resume_session_id": "old"}, "UnsupportedResume"),
    ],
)
async def test_fail_before_launch(options: dict[str, Any], kind: str) -> None:
    runtime = DevinAcpRuntime(cli_path=sys.executable)
    events = [m async for m in runtime.execute_task("example", **options)]
    assert len(events) == 1 and events[0].is_error and events[0].data["error_type"] == kind


@pytest.mark.asyncio
async def test_no_automatic_elevation() -> None:
    runtime = DevinAcpRuntime(cli_path=sys.executable, permission_mode="bypassPermissions")
    result = await runtime.execute_task_to_result("example")
    assert result.is_err
    assert "acceptEdits" in result.error.message


@pytest.mark.asyncio
async def test_repeated_denial_stops_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = asyncio.create_subprocess_exec
    script = (
        _SERVER.split("send(id=12")[0]
        + """
for i in range(3):
    send(id=i+12,method="session/request_permission",params={"sessionId":"a","options":[]})
    assert json.loads(input())["result"]["outcome"]=={"outcome":"cancelled"}
"""
    )

    async def substitute(*args: str, **kw: Any) -> asyncio.subprocess.Process:
        return await spawn(sys.executable, "-u", "-c", script, **kw)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", substitute)
    runtime = DevinAcpRuntime(cli_path=sys.executable, cwd=tmp_path)
    messages = [m async for m in runtime.execute_task("example", system_prompt="system")]
    assert messages[-1].is_error and "Repeated ACP" in messages[-1].content
    assert sum(m.data.get("permission_decision") == "deny" for m in messages) == 2
