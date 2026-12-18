#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Settings of the daemon, read from the environment (and from ``<home>/.env``, see ``load_env_file``)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ENV_HOME = "SCOPE_LITE_HOME"
BUNDLED_FAILURE_CONFIG = Path(__file__).parent / "data" / "cognitive_failure_config.yaml"


def default_home() -> Path:
    """``$SCOPE_LITE_HOME``, else ``~/.scope-lite``."""
    return Path(os.getenv(ENV_HOME) or Path.home() / ".scope-lite").expanduser()


def load_env_file(path: Path) -> list[str]:
    """Set the ``KEY=VALUE`` lines of ``path`` that the environment does not already define. Returns the keys set.

    This is where a service keeps the Neo4j and model credentials: the launchd/systemd unit then holds none.
    """
    if not path.is_file():
        return []
    loaded = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.removeprefix("export ").strip()
        value = value.strip().strip("\"'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, ""))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, ""))
    except ValueError:
        return default


def _optional(name: str, kind: type) -> float | int | None:
    """The number in ``name``, ``None`` when it is unset, empty, ``off`` or not a number."""
    try:
        return kind(os.environ[name])
    except (KeyError, ValueError):
        return None


def _flag(name: str, default: str) -> str:
    value = os.getenv(name, default).strip().lower()
    return value if value in ("on", "off", "auto") else default


@dataclass(frozen=True)
class LiteConfig:
    home: Path
    host: str = "127.0.0.1"  # where the OTLP/HTTP receiver listens
    port: int = 4318
    grpc_port: int | None = None  # OTLP/gRPC receiver; None leaves it off (from_env turns it on at 4317)
    grace_seconds: float = 3.0  # after session.end, for the spans that trail it
    idle_timeout_seconds: float = 300.0  # a session that never ends is closed after this much silence
    log_session_keys: tuple[str, ...] = (
        "session.id",
        "conversation.id",
    )  # attributes that tell which session a log is of
    max_workers: int = 4  # normalization and other local jobs
    llm_workers: int = 2  # jobs that call a model: bounded apart so they cannot starve normalization
    max_retries: int = 3
    retry_backoff_seconds: float = 2.0
    override: bool = False  # replace the graph of a session that is normalized again
    mce: str = "on"  # on | off
    mce_judge: str = "auto"  # on | off | auto: the MCE metrics a judge model scores (on when a model is configured)
    failures: str = "auto"  # on | off | auto (on when a model is configured)
    harness_content: str = "off"  # on | off: keep the prompts, replies and tool I/O of a coding harness in its graph
    ui: str = "off"  # on | off: serve the SCOPE API and the Lite UI (from_env turns it on)
    ui_host: str = "127.0.0.1"
    ui_port: int = 8088
    ui_dir: Path | None = None  # the built Lite UI; None: lite-ui/dist of the checkout
    ui_origins: tuple[str, ...] = ()  # other sites allowed to call the API from a browser (a UI dev server)
    protocols: str = "on"  # on | off: detect and evaluate the Cognition protocols (ACCORD, CONCORD, ...)
    retention_max_age_days: float | None = None  # sessions older than this leave the graph; None: no age limit
    retention_max_sessions: int | None = None  # at most this many sessions stay in the graph; None: no limit
    retention_min_sessions: int = 0  # the newest sessions that are never removed
    retention_max_delete: int | None = 100  # per run, oldest first; the rest at the next run
    retention_interval_seconds: float = 3600.0
    retention_trigger_gap_seconds: float = 30.0  # least time between two runs started by the session limit
    retention_dry_run: bool = False  # report what would be removed, remove nothing
    mce_config: Path | None = None
    failure_config: Path | None = None
    llm: str = "api"  # api | claude-cli: where model calls go (an OpenAI-compatible endpoint, or the `claude` command)
    claude_bin: str = "claude"
    claude_model: str | None = None  # --model of the claude command; None: its default
    claude_timeout_seconds: float = 300.0
    claude_explain: str = (
        "off"  # on | off: the button that has Claude explain the benefits of the protocols (needs `claude`)
    )
    claude_max_turns: int = 20  # turns the model may take when it works with tools (the explanation of the benefits)
    llm_cache: str = (
        "on"  # on | off: reuse the model's answers when a session is extracted again (<home>/llm-cache.sqlite3)
    )
    llm_cache_max_mb: float = 256.0  # the cache drops the least recently used answers beyond this size

    @property
    def spool_dir(self) -> Path:
        return self.home / "spool"

    @property
    def llm_cache_file(self) -> Path:
        return self.home / "llm-cache.sqlite3"

    @property
    def llm_cache_max_bytes(self) -> int:
        return int(self.llm_cache_max_mb * 1024 * 1024)

    @property
    def env_file(self) -> Path:
        return self.home / ".env"

    @property
    def health_url(self) -> str:
        host = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        return f"http://{host}:{self.port}/healthz"

    def resolved_failure_config(self) -> Path:
        """The failures to look for: the setting, else ``<home>/cognitive_failure_config.yaml``, else the bundled one."""
        for candidate in (
            self.failure_config,
            os.getenv("COGNITIVE_FAILURE_CONFIG_PATH") and Path(os.environ["COGNITIVE_FAILURE_CONFIG_PATH"]),
            self.home / "cognitive_failure_config.yaml",
        ):
            if candidate and Path(candidate).is_file():
                return Path(candidate)
        return BUNDLED_FAILURE_CONFIG

    def resolved_mce_config(self) -> Path | None:
        """The metrics to compute; ``None`` lets the MCE package pick (``MCE_WORKER_CONFIG``, else its bundled one)."""
        for candidate in (self.mce_config, self.home / "mce_config.yaml"):
            if candidate and Path(candidate).is_file():
                return Path(candidate)
        return None

    def llm_configured(self) -> bool:
        """Whether a model can be called: the `claude` command is installed, or an endpoint or key is set."""
        if self.llm == "claude-cli":
            from scope_lite.claude_cli import available

            return available(self.claude_bin)
        return bool(os.getenv("OPENAI_API_KEY") or os.getenv("LLM_BASE_MODEL_URL_MCE"))

    def judge_enabled(self) -> bool:
        """Whether the MCE metrics scored by a judge model (the stochastic ones) are computed."""
        if self.mce_judge != "auto":
            return self.mce_judge == "on"
        return self.llm_configured()

    def harness_content_enabled(self) -> bool:
        return self.harness_content == "on"

    def protocols_enabled(self) -> bool:
        return self.protocols == "on"

    def failures_enabled(self) -> bool:
        if self.failures != "auto":
            return self.failures == "on"
        return self.llm_configured()

    @classmethod
    def from_env(cls) -> "LiteConfig":
        def path(name: str) -> Path | None:
            return Path(os.environ[name]).expanduser() if os.getenv(name) else None

        return cls(
            home=default_home(),
            host=os.getenv("SCOPE_LITE_OTLP_HOST", "127.0.0.1"),
            port=_int("SCOPE_LITE_OTLP_PORT", 4318),
            grpc_port=None if _flag("SCOPE_LITE_GRPC", "on") == "off" else _int("SCOPE_LITE_OTLP_GRPC_PORT", 4317),
            grace_seconds=_float("SCOPE_LITE_GRACE_SECONDS", 3.0),
            idle_timeout_seconds=_float("SCOPE_LITE_IDLE_TIMEOUT_SECONDS", 300.0),
            log_session_keys=tuple(
                k.strip()
                for k in os.getenv("SCOPE_LITE_LOG_SESSION_KEYS", "session.id,conversation.id").split(",")
                if k.strip()
            )
            or ("session.id",),
            max_workers=max(1, _int("SCOPE_LITE_MAX_WORKERS", 4)),
            llm_workers=max(1, _int("SCOPE_LITE_LLM_WORKERS", 2)),
            max_retries=max(0, _int("SCOPE_LITE_MAX_RETRIES", 3)),
            override=os.getenv("SCOPE_LITE_OVERRIDE", "").lower() in ("1", "true", "yes"),
            retention_max_age_days=_optional("SCOPE_LITE_RETENTION_MAX_AGE_DAYS", float),
            retention_max_sessions=_optional("SCOPE_LITE_RETENTION_MAX_SESSIONS", int),
            retention_min_sessions=max(0, _int("SCOPE_LITE_RETENTION_MIN_SESSIONS", 0)),
            retention_max_delete=_optional("SCOPE_LITE_RETENTION_MAX_DELETE", int)
            if os.getenv("SCOPE_LITE_RETENTION_MAX_DELETE")
            else 100,
            retention_interval_seconds=max(60.0, _float("SCOPE_LITE_RETENTION_INTERVAL_SECONDS", 3600.0)),
            retention_trigger_gap_seconds=max(0.0, _float("SCOPE_LITE_RETENTION_TRIGGER_GAP_SECONDS", 30.0)),
            retention_dry_run=os.getenv("SCOPE_LITE_RETENTION_DRY_RUN", "").lower() in ("1", "true", "yes"),
            mce=_flag("SCOPE_LITE_MCE", "on"),
            mce_judge=_flag("SCOPE_LITE_MCE_JUDGE", "auto"),
            failures=_flag("SCOPE_LITE_FAILURES", "auto"),
            harness_content=_flag("SCOPE_LITE_HARNESS_CONTENT", "off"),
            ui=_flag("SCOPE_LITE_UI", "on"),
            ui_host=os.getenv("SCOPE_LITE_UI_HOST", "127.0.0.1"),
            ui_port=_int("SCOPE_LITE_UI_PORT", 8088),
            ui_dir=path("SCOPE_LITE_UI_DIR"),
            ui_origins=tuple(o.strip() for o in os.getenv("SCOPE_LITE_UI_ORIGINS", "").split(",") if o.strip()),
            protocols=_flag("SCOPE_LITE_PROTOCOLS", "on"),
            mce_config=path("SCOPE_LITE_MCE_CONFIG"),
            failure_config=path("SCOPE_LITE_FAILURE_CONFIG"),
            llm="claude-cli" if os.getenv("SCOPE_LITE_LLM", "").strip().lower() in ("claude-cli", "claude") else "api",
            claude_bin=os.getenv("SCOPE_LITE_CLAUDE_BIN") or "claude",
            claude_model=os.getenv("SCOPE_LITE_CLAUDE_MODEL") or None,
            claude_timeout_seconds=max(1.0, _float("SCOPE_LITE_CLAUDE_TIMEOUT_SECONDS", 300.0)),
            claude_explain="on"
            if os.getenv("SCOPE_LITE_CLAUDE_EXPLAIN", "").strip().lower() in ("on", "1", "true", "yes")
            else "off",
            claude_max_turns=max(1, _int("SCOPE_LITE_CLAUDE_MAX_TURNS", 20)),
            llm_cache=_flag("SCOPE_LITE_LLM_CACHE", "on"),
            llm_cache_max_mb=max(1.0, _float("SCOPE_LITE_LLM_CACHE_MAX_MB", 256.0)),
        )
