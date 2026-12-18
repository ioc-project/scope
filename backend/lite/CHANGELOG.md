# Changelog

All notable changes to SCOPE Lite (`ioc-scope-lite`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Earlier versions (up to 0.1.3) were not recorded here; see the git history.

## [Unreleased]

## [0.1.6] - 2026-12-18

### Fixed

- **Protocol metrics missing from the wheel.** The wheel bundled the ACCORD and CONCORD packages without the
  `metrics_computation_engine.plugins` entry points MCE uses to find their metrics, so a wheel install evaluated no
  metric (0 stored, 0 skipped) unless the upstream packages happened to be installed too. Lite now declares the 46
  entry points itself.
- The tests put `vendor/` first on the path: the upstream `concord_mce_metrics` is an older copy that lacks
  `forged_from_command`, and whichever package was installed last won, so the suite failed on CI.

## [0.1.5] - 2026-12-18

### Fixed

- **CONCORD metrics for a run an agent drove through a wrapper script.** When the initiator is run by a script
  (`python3 cc.py state.json`), the trace holds the `init` and the agents' own `forge` calls but no `record-reply`,
  so the replay stopped in the Anchor phase and skipped 22 of the 25 metrics. The replay now rebuilds the run from
  the replies the agents forged, in the order they produced them, when no call of the script is visible. On such a
  run all 25 metrics are computed. If an agent forged several attempts, the script's choice among them cannot be
  known: each is replayed and the engine rejects the ones it does not expect at that point.

- **ACCORD metrics when a wrapper script ran `verify`.** The kernel's locked contract is read from the output of the
  `verify` call. When a script ran it and passed the contract on to the specialists itself, that output is not in the
  trace, only the `verify` call and the prompts that carry the contract: every lock metric was skipped and the lock
  was reported as fabricated. The contract the specialists were given is now taken as the kernel's when `verify` was
  run. A lock in a prompt with no `verify` behind it is still reported as fabricated, and the kernel's own output is
  still preferred when it is in the trace.

### Added

- **Explain the benefits of ACCORD and CONCORD.** A button on the application page has the Claude of the host explain
  what the protocols brought, through what happened in the sessions (the request, the exchanges between the agents,
  the steps where a protocol ran), not through metrics. The result is two texts, one for ACCORD and one for CONCORD, each a few short sentences shown in that protocol's
  box above its metrics, each with its own "Show more" for a fuller analysis. It is turned on with its own variable,
  `SCOPE_LITE_CLAUDE_EXPLAIN=on`, independent of `SCOPE_LITE_LLM`: the rest of SCOPE can keep calling an
  OpenAI-compatible endpoint. Otherwise the button is greyed out and says how to enable it. **What the agents said in
  the most recent sessions (20 at most) is sent to the model of your Claude login.**
- **The explanation is stored in the knowledge graph** (a `ProtocolBenefitsExplanation` node linked to the MAS, new in
  the ontology), so it is there when the page is opened. When sessions have arrived since it was written, the page says
  how many and the button offers to explain again. An application has one explanation: a new run replaces the previous
  one, and a run that fails leaves it as it was.
- Claude runs with read-only tools (`Read`, `Grep`, `Glob`) and at most `SCOPE_LITE_CLAUDE_MAX_TURNS` turns (20 by
  default), in a scratch directory that holds only the sessions' text, without the MCP servers or settings of the host.
  Routes: `GET` and `POST /api/v1/applications/{id}/protocol-benefits`.
- **The Claude adapter can run with tools and a turn limit** (`ClaudeCLI.run(..., tools=, max_turns=, workdir=)`).
  Without them, a call is still one turn with no tools.

## [0.1.4] - 2026-12-17

### Added

- **Cognition protocols on the application page.** The Protocols impact panel has one column per protocol
  (ACCORD, CONCORD) with the number of sessions where it was activated and enabled (for example `1/3`). The metrics
  are shown with a progress bar each. ACCORD: Converged, Lock Precision, Lock Recall, Term Utilization and Contract
  Overhead. CONCORD: Outcome Satisfied, Mean Satisfaction, Worst-off Satisfaction, Score Fairness and Protocol Share.
  A metric appears only when at least one session has a value. When no session has a protocol enabled, the panel says
  so.
- **Cognition protocols on the session page.** A new box shows, for each protocol, whether it was enabled and
  activated in the session and which agents used it. Its metrics open on demand, grouped by section (convergence,
  contract, benefits, cost).
- **`cognitionProtocolsEnabled` on the session.** It is true when the spans carry `ioc.mas.l9` as true, false
  otherwise (ontology and normalizer).
- **CONCORD metrics for runs driven from a shell.** Claude Code, Codex and Muse run the initiator as shell commands
  (`init`, `record-reply`, `mark-missing`, `status`) instead of structured skill-script calls. The replay rebuilds those
  runs, so their CONCORD metrics are computed.

### Changed

- **Protocol detection recognises the skills of these harnesses.** Skill names are matched with or without the `l9-`
  prefix, and activation is read from the `Skill` and `read_skill` tools and from shell commands that read a skill or
  run its scripts.
- **ACCORD activation and phase detection follow the same shell-driven runs**, so more of the ACCORD metrics are
  computed (phase coverage, relayed contract validity, protocol tokens).
- **Tool input is no longer cut at ingestion.** When Claude Code shortens a tool call's input (`…[N chars]`), the
  normalizer keeps the full `tool_parameters` instead.

### Known issues

- ACCORD metrics that score the locked contract (lock precision and recall, locked terms, term utilization and
  others) are skipped when the orchestrator pipes or redirects the output of `verify`, because the contract never
  appears in a tool output. `Converged` and `FabricatedLock` are then misleading (0 and 1).
- Codex's shell tool spans are not linked to its agent span, so the agents listed for a protocol can include
  `unknown` for what Codex did.
