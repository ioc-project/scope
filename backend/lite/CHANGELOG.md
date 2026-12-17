# Changelog

All notable changes to SCOPE Lite (`ioc-scope-lite`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Earlier versions (up to 0.1.3) were not recorded here; see the git history.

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
