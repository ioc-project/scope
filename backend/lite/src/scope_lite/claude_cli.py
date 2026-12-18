#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Model calls through the ``claude`` command (Claude Code, headless), instead of an OpenAI-compatible endpoint.

``SCOPE_LITE_LLM=claude-cli`` makes the failure extractor and the MCE judge send their prompts to ``claude -p``, so
the calls go through the Claude Code installation of the host and its login, with no API key. Each call starts a
process: it is slower than the API and counts against the usage limits of that login. Keep to your own runs and
check the terms of your plan before relying on it.

Two adapters share one runner:

* ``ClaudeChatClient`` has the interface of ``symbolic_extractor.llm.OpenAIChatClient``;
* ``ClaudeCLILLMService`` replaces MCE's ``LLMService`` (``complete`` / ``get_completion``).

By default the command runs with no tools, no slash commands, no session saved and at most one turn, in a scratch
directory. A caller can ask for read-only tools and a number of turns (``tools``, ``max_turns``): the command then
works in the directory it is given, without the MCP servers and settings of the host.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger(__name__)

JSON_ONLY = "Reply with one JSON object and nothing else: no markdown fence, no text around it."
# Variables that make the command bill an API account instead of using the login of the host.
_CREDENTIALS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


class ClaudeCLIError(RuntimeError):
    """The ``claude`` command failed or did not answer."""


@dataclass
class CLIReply:
    text: str
    structured: Any | None
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None
    model: str
    turns: int = 1


def available(binary: str = "claude") -> bool:
    return shutil.which(binary) is not None


class ClaudeCLI:
    """Runs ``claude -p`` once per call. Thread-safe: it holds no state."""

    def __init__(
        self, binary: str = "claude", model: str | None = None, timeout: float = 300.0, workdir: Path | None = None
    ):
        self.binary = binary
        self.model = model or None
        self.timeout = timeout
        self.workdir = workdir

    def _cwd(self) -> str:
        directory = self.workdir or Path(tempfile.gettempdir()) / "scope-lite-claude"
        directory.mkdir(parents=True, exist_ok=True)
        return str(directory)

    def run(
        self,
        prompt: str,
        system: str | None = None,
        schema: dict[str, Any] | None = None,
        model: str | None = None,
        *,
        tools: Sequence[str] = (),
        max_turns: int = 1,
        workdir: Path | None = None,
        timeout: float | None = None,
    ) -> CLIReply:
        """One call. ``tools`` (built-in tool names, for example ``Read``, ``Grep``) are the only ones the model may
        use, and it may use them without asking; ``max_turns`` bounds its model calls. Without tools, one turn
        is the whole call."""
        command = [
            self.binary,
            "-p",
            "--output-format",
            "json",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--tools",
            ",".join(tools),
            "--max-turns",
            str(max(1, max_turns) if tools else 1),  # no tools: nothing for a second turn
            "--system-prompt",
            system or "You are a precise assistant.",
        ]
        if tools:
            # Nothing of the host's own setup (hooks, MCP servers, permission rules) takes part in the call.
            command += ["--allowedTools", ",".join(tools), "--strict-mcp-config", "--setting-sources", ""]
        chosen = model or self.model
        if chosen:
            command += ["--model", chosen]
        if schema is not None:
            command += ["--json-schema", json.dumps(schema)]
        env = {k: v for k, v in os.environ.items() if k not in _CREDENTIALS}
        env.update({"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"})
        started = time.monotonic()
        try:
            done = subprocess.run(  # noqa: S603: the command is built here, the prompt goes through stdin
                command,
                input=prompt,
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
                cwd=str(workdir) if workdir else self._cwd(),
                env=env,
            )
        except FileNotFoundError as exc:
            raise ClaudeCLIError(
                f"`{self.binary}` not found: install Claude Code or set SCOPE_LITE_CLAUDE_BIN"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ClaudeCLIError(f"`{self.binary}` did not answer within {timeout or self.timeout:g} s") from exc
        reply = self._parse(done)
        logger.info(
            "claude call: model=%s, %d prompt + %d completion token(s), cost=%s, %.1f s",
            reply.model,
            reply.prompt_tokens,
            reply.completion_tokens,
            f"${reply.cost_usd:.4f}" if reply.cost_usd is not None else "n/a",
            time.monotonic() - started,
        )
        return reply

    @staticmethod
    def _parse(done: subprocess.CompletedProcess) -> CLIReply:
        try:
            body = json.loads(done.stdout)
        except json.JSONDecodeError:
            body = None
        if not isinstance(body, dict):
            raise ClaudeCLIError(f"claude exited {done.returncode} without a JSON answer: {done.stderr.strip()[:300]}")
        if body.get("subtype") == "error_max_turns":
            raise ClaudeCLIError(f"claude used all its turns ({body.get('num_turns')}) without an answer")
        if done.returncode != 0 or body.get("is_error"):
            raise ClaudeCLIError(f"claude failed: {str(body.get('result') or done.stderr).strip()[:300]}")
        usage = body.get("usage") or {}
        prompt_tokens = sum(
            int(usage.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
        models = list(body.get("modelUsage") or {})
        return CLIReply(
            text=str(body.get("result") or ""),
            structured=body.get("structured_output"),
            prompt_tokens=prompt_tokens,
            completion_tokens=int(usage.get("output_tokens") or 0),
            cost_usd=body.get("total_cost_usd"),
            model=models[0] if models else "claude",
            turns=int(body.get("num_turns") or 1),
        )


class ClaudeChatClient:
    """The client the symbolic extractor expects (``complete_json``, ``complete_text``, ``complete_structured_output``)."""

    def __init__(self, cli: ClaudeCLI):
        self._cli = cli

    @staticmethod
    def _usage(reply: CLIReply):
        from symbolic_extractor.usage import LLMUsage

        return LLMUsage(
            calls=1,
            prompt_tokens=reply.prompt_tokens,
            completion_tokens=reply.completion_tokens,
            cost_usd=reply.cost_usd,
            unpriced_calls=0 if reply.cost_usd is not None else 1,
        )

    def complete_text(self, system: str, user: str):
        from symbolic_extractor.llm import TextReply

        reply = self._cli.run(user, system)
        return TextReply(text=reply.text, usage=self._usage(reply))

    def complete_json(self, system: str, user: str):
        from symbolic_extractor.llm import LLMReply, UnusableReply, parse_json_object

        reply = self._cli.run(user, f"{system}\n\n{JSON_ONLY}")
        usage = self._usage(reply)
        try:
            data = reply.structured if isinstance(reply.structured, dict) else parse_json_object(reply.text)
        except ValueError as exc:
            raise UnusableReply(str(exc), usage) from exc
        return LLMReply(data=data, usage=usage)

    def complete_structured_output(self, llm_input, structured_output_schema):
        """``llm_input`` is a list of langchain messages (system, human); the schema a pydantic model."""
        from symbolic_extractor.llm import StructuredOutputReply

        system = "\n\n".join(m.content for m in llm_input if getattr(m, "type", "") == "system")
        user = "\n\n".join(m.content for m in llm_input if getattr(m, "type", "") != "system")
        reply = self._cli.run(user, system, schema=structured_output_schema.model_json_schema())
        parsed, error = None, None
        try:
            payload = reply.structured if reply.structured is not None else json.loads(reply.text)
            parsed = structured_output_schema.model_validate(payload)
        except (ValueError, TypeError) as exc:
            error = exc
        return StructuredOutputReply(
            raw_output=reply.text, parsed_output=parsed, parsing_error=error, usage=self._usage(reply)
        )


def make_llm_service(cli: ClaudeCLI):
    """An MCE ``LLMService`` whose completions come from ``claude -p``. Token log-probabilities are not available:
    the judge then reads the score from the text of the reply."""
    from mce.engine.llm import CompletionResult, LLMService
    from mce.engine.usage import record_usage

    class ClaudeCLILLMService(LLMService):
        def complete(self, prompt, model=None, system_prompt=None, *, sample=0, **kwargs):  # noqa: ARG002
            # ``model`` is the OpenAI default MCE fills in (gpt-4o): the model is the one of SCOPE_LITE_CLAUDE_MODEL.
            reply = cli.run(prompt, system_prompt)
            record_usage(reply.model, reply.prompt_tokens, reply.completion_tokens)
            return CompletionResult(
                text=reply.text,
                model=reply.model,
                prompt_tokens=reply.prompt_tokens,
                completion_tokens=reply.completion_tokens,
                logprobs=None,
                finish_reason="stop",
            )

    return ClaudeCLILLMService(mode="live")


def install_llm_service(cli: ClaudeCLI) -> None:
    """Make it the process-wide ``LLMService`` that MCE's metrics use."""
    from mce.engine.llm import LLMService

    with LLMService._lock:
        LLMService._instance = make_llm_service(cli)
        # The protocol evaluator calls ``LLMService.configure`` from the environment (an API key, a model name):
        # it must not replace this service.
        LLMService.configure = classmethod(lambda cls, *args, **kwargs: None)
