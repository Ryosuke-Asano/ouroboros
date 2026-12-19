"""Devin execution via one private ACP stdio process per task."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
import shutil

from ouroboros.copilot.acp_client import AcpClientError, StdioAcpClient
from ouroboros.copilot.acp_events import AcpEventTranslator
from ouroboros.core.errors import ProviderError
from ouroboros.core.types import Result
from ouroboros.orchestrator.adapter import (
    DEFAULT_TOOLS,
    AgentMessage,
    ParamSupport,
    ResolvedWorkerCwd,
    RuntimeCapabilities,
    RuntimeHandle,
    TaskResult,
    resolve_worker_cwd,
    worker_cwd_failure_message,
)
from ouroboros.runtime.child_env import DEFAULT_OUROBOROS_STRIP_KEYS, build_child_env

_MODES = {"default": "ask", "ask": "ask", "acceptEdits": "accept-edits", "plan": "plan"}


def _error(kind: str, message: str) -> AgentMessage:
    return AgentMessage(
        type="result",
        content=message,
        data={
            "subtype": "error",
            "error_type": kind,
            "runtime_transport": "acp",
            "runtime_event_type": "turn.failed",
            "runtime_backend": "devin",
        },
    )


class DevinAcpRuntime:
    """Use native modes and decline interactive approvals. Never replay a turn."""

    runtime_backend = "devin"
    capabilities = RuntimeCapabilities(
        skill_dispatch=False,
        targeted_resume=False,
        structured_output=True,
        system_prompt_support=ParamSupport.TRANSLATED,
        tool_restriction_support=ParamSupport.IGNORED,
        empty_tool_restriction_support=ParamSupport.IGNORED,
        permission_mode_support=ParamSupport.TRANSLATED,
    )

    def __init__(
        self,
        *,
        cli_path: str | Path | None = None,
        cwd: str | Path | ResolvedWorkerCwd | None = None,
        model: str | None = None,
        llm_backend: str | None = None,
        permission_mode: str = "acceptEdits",
        startup_timeout: float | None = None,
        idle_timeout: float | None = None,
    ) -> None:
        self.working_directory = resolve_worker_cwd(cwd)
        self.cli_path = shutil.which(str(cli_path or "devin"))
        self.permission_mode = permission_mode
        self.model = model
        self.llm_backend = llm_backend
        # ExecuteSeedHandler sends zero for no caller-imposed deadline.
        # The ACP transport always requires finite, positive watchdogs.
        self.startup_timeout = startup_timeout or 60.0
        self.idle_timeout = idle_timeout or 300.0

    async def execute_task(
        self,
        prompt: str,
        tools: list[str] | None = None,
        system_prompt: str | None = None,
        resume_handle: RuntimeHandle | None = None,
        resume_session_id: str | None = None,
        reasoning_effort: str | None = None,
        model: str | None = None,
    ) -> AsyncIterator[AgentMessage]:
        cwd = self.working_directory
        failure = worker_cwd_failure_message(
            cwd, runtime_backend=self.runtime_backend, resume_handle=resume_handle
        )
        if failure:
            yield failure
            return
        assert cwd is not None
        if resume_session_id or (resume_handle and resume_handle.resume_session_id):
            yield _error("UnsupportedResume", "Start a fresh Devin ACP task.")
            return
        # The standard code strategy sends the full default set even when
        # no narrowing was requested. Never silently widen a custom set.
        if tools is not None and set(tools) != set(DEFAULT_TOOLS):
            yield _error("UnsupportedTools", "Devin ACP cannot enforce a tool allow-list.")
            return
        if not self.cli_path:
            yield _error("cli_unavailable", "Install Devin CLI or configure its executable path.")
            return
        mode = _MODES.get(self.permission_mode)
        if mode is None:
            yield _error("UnsupportedPermissionMode", "Use default, ask, plan or acceptEdits.")
            return
        command = [self.cli_path, "acp", "--process-model", "in-process"]
        selected = model or self.model
        if selected and selected != "default":
            command.extend(["--model", selected])
        try:
            env = build_child_env(
                strip_keys=(*DEFAULT_OUROBOROS_STRIP_KEYS, "CLAUDECODE", "DEVIN_MODEL"),
                depth_error_factory=lambda *_: RuntimeError("Maximum agent depth exceeded"),
            )
            async with StdioAcpClient(
                command,
                cwd=cwd,
                env=env,
                startup_timeout=self.startup_timeout,
                idle_timeout=self.idle_timeout,
                permission_handler=lambda _: {"outcome": {"outcome": "cancelled"}},
            ) as client:
                await client.initialize()
                session = await client.new_session()
                modes = session.get("modes")
                if not isinstance(modes, dict) or mode not in {
                    m.get("id") for m in (modes.get("availableModes") or []) if isinstance(m, dict)
                }:
                    yield _error(
                        "UnsupportedPermissionMode", "Devin did not advertise the requested mode."
                    )
                    return
                if modes.get("currentModeId") != mode:
                    await client.set_mode(mode)
                sid = session["sessionId"]
                translator = AcpEventTranslator(sid, agent_label="Devin")
                yield AgentMessage(
                    type="system",
                    content="Devin ACP session started",
                    data={
                        "subtype": "init",
                        "acp_session_id": sid,
                        "runtime_transport": "acp",
                        "runtime_event_type": "session.started",
                        "runtime_backend": "devin",
                    },
                )
                for frame in client.startup_updates:
                    for message in translator.translate(frame):
                        yield message
                composed = f"{system_prompt}\n\n{prompt}" if system_prompt else prompt
                # This ACP session has no human approval channel. The independent
                # evaluation job owns mechanical verification, even for test ACs.
                composed += (
                    "\n\nExecution policy: Implement with file editing and reading tools. "
                    "Leave all shell commands, tests, lint and builds to Ouroboros evaluation. "
                    "Never retry a denied operation. Finish after reading back the edit, "
                    "report verification as pending, and never claim a test ran."
                )
                denials = 0
                async for frame in client.prompt(composed):
                    for message in translator.translate(frame):
                        yield message
                    if frame.get("method") == "session/request_permission":
                        denials += 1
                        if denials >= 2:
                            yield _error(
                                "PermissionDenied",
                                "Repeated ACP approval requests; stop and defer tests to evaluation.",
                            )
                            return
        except AcpClientError as exc:
            # Server error strings can contain raw command output and credentials.
            yield _error(
                exc.error_type,
                f"Devin ACP failed ({exc.error_type}). Check devin auth status and CLI compatibility.",
            )
        except (OSError, RuntimeError, ValueError) as exc:
            yield _error(
                type(exc).__name__,
                "Devin ACP process failed. Check CLI, working directory and timeouts.",
            )

    async def execute_task_to_result(
        self,
        prompt: str,
        tools: list[str] | None = None,
        system_prompt: str | None = None,
        resume_handle: RuntimeHandle | None = None,
        resume_session_id: str | None = None,
    ) -> Result[TaskResult, ProviderError]:
        messages = [
            m
            async for m in self.execute_task(
                prompt, tools, system_prompt, resume_handle, resume_session_id
            )
        ]
        if not messages or not messages[-1].is_final or messages[-1].is_error:
            reason = (
                messages[-1].content
                if messages and messages[-1].is_error
                else "Missing terminal ACP result"
            )
            return Result.err(ProviderError(message=reason, provider="devin"))
        return Result.ok(
            TaskResult(success=True, final_message=messages[-1].content, messages=tuple(messages))
        )
