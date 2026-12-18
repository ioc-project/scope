# Changelog

All notable changes to the SCOPE Ontology will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Versioning starts at `1.0.0` with this open-source release.

## [Unreleased]

### Added

- `neurosymbolic-ontology.ttl`: `mas:commonKnowledgeCheck` on `Claim` (`correct`, `incorrect`, `unknown`): the result of
  checking, without a source, an assertive claim that no `Fact` backs. `correct` means it is general knowledge and
  true, so it needs no `Fact`. Absent when the claim was not checked. `mas:CommonKnowledgeCheckShape` allows it only
  on assertive claims that are not `evaluative`.

## [1.2.1] - 2026-12-18

### Added

- `analysis-ontology.ttl`: `ProtocolBenefitsExplanation`, an explanation written by a model of what the Cognition
  protocols brought to the sessions of an MAS, with `explainsApplication` (to the `MAS`), `explanation`,
  `explanationSummary`, `explanationByProtocol` (JSON, one summary and analysis per protocol), `explainedSessions`, `explainedByModel`, `explanationTurns` and `explanationCostUsd`. `reportedAt` also applies to it.
- `neurosymbolic-ontology.ttl`: `mas:status` also applies to `Session`, with the values `running` and `done`
  (`mas:SessionStatusShape`). It is required: every Session carries one.

### Fixed

- `neurosymbolic-ontology.ttl`: `successCriteria` (`Goal`) and `acceptanceCriteria` (`Task`) are marked
  `mas:multiValued`, as their definitions say ("repeat the property to state several criteria"). The generated
  models type them `list[str]`, not `str`, so the extraction's lists validate.

## [1.2.0] - 2026-11-26

### Added

- `neurosymbolic-ontology.ttl`: the symbolic state of a trajectory (what agents assert, believe, intend and
  derive), as `mas:SymbolicStateElement`s: `Fact`, `Claim`, `Goal`, `Task`, `Constraint`, `AgentCapability` and
  `SystemPrompt`, with the relations between them and to the execution nodes (`generatedBy`, `groundedIn`,
  `ownedBy`, `inputClaim`, `supportedBy`, `conflictsWith`, `sameAs`...). New component `neurosymbolic`, versioned
  in lockstep with the others. Moved from the `ioc-core-oxp-ces` repository, with the namespace of this ontology.
  Includes `ioc-core-oxp-ces` #75: `supportedBy` also links a `Fact` to a `Fact` or a `Claim` (the arguments of a tool call
  traced to what they came from).
- `validation.py`: three opposite-direction pairs of the new ontology (`generatedBy`/`inputClaim`,
  `supportedBy`/`inContext`, `groundedOn`/`inContext`) are not inverses; they are exempt from the
  "bidirectional duplicate" check.
- `analysis-ontology.ttl`: `CognitiveFailureReport` gets optional `level` (`detection`: the failure's consequence
  was seen; `risk`: only its precondition is open) and `rule` (the detector rule that fired). Set by the rule-based
  detectors, which write one report per finding; absent on LLM-judged reports.

## [1.1.0] - 2026-10-24

### Changed

- `analysis-ontology.ttl`: `CognitiveFailureReport` no longer has `reportedAt` (it was required). Its `name` is the
  failure's name in the challenges taxonomy (e.g. "Incomplete Synthesis"), `code` stays the taxonomy code.
- `metrics-ontology.ttl`: `reasoning` is defined once for both `MetricResult` and `CognitiveFailureReport` (it was
  declared twice, with conflicting `sh:minCount`, which recent pyshacl versions reject). It is no longer required on
  `CognitiveFailureReport`.

## [1.0.6] - 2026-10-20

### Added

- `analysis-ontology.ttl`: `CognitiveFailureReport`, one detection of a cognitive failure from the challenges
  taxonomy in a session: `code` (the challenge's code, e.g. `IR-1`), `confidence` (`low` | `medium` | `high`) and
  `reasoning`. It is linked to its `Session` by `reportsOn` and, when the failure happened in one call, to that call
  by the new `atCall`. `reportsOn` and `reportedAt` now also apply to it.
- `analysis-ontology.ttl`: `CognitionProtocolReport` (which Cognition protocols were enabled and which activated in a session, as
  `protocolsEnabled` / `protocolsActivated` lists) and `CognitionProtocolExecutionReport` (how one protocol went in
  a session: `protocol`, the agents and skills that had it and used it, `metricCount`), both linked to their
  `Session` by `reportsOn`. Reports carry `sessionId` and `reportedAt`.
- `metrics-ontology.ttl`: `measures` may now target a `CognitionProtocolExecutionReport`, so a protocol's evaluation
  metrics are `MetricResult`s attached to its report.
- `mas:multiValued` annotation: marks a datatype property as a list. `scripts/generate_models.py` types such a
  property as a list of its range.
- `hatch_build.py`: a build hook that generates `mas-shapes.ttl` and the KG models when the package is built from
  a source checkout, so `{ git = "...", subdirectory = "ontology" }` and `pip install ./ontology` give a complete
  package, not only the CI-built wheel. Built from an sdist (scripts absent, files already inside) it does nothing.

## [1.0.5] - 2026-10-12

### Added

- `metrics-ontology.ttl`: required `timestamp` (`xsd:dateTime`) on `MetricResult`, the time the observation was computed, so a metric's results can be ordered and bucketed over time.

## [1.0.4] - 2026-10-12

### Added

- `metrics-ontology.ttl`: optional evaluation-cost properties on `MetricResult`, for metrics computed with an
  LLM: `evaluationModel`, `evaluationPromptTokenCount`, `evaluationCompletionTokenCount`,
  `evaluationTotalTokenCount` and `evaluationCost` (an estimate from token counts and list price).

## [1.0.3] - 2026-10-12

### Added

- `semantic-ontology.ttl`: `TrajectoryContext` semantic element holding the trajectory context a
  `Transition` contributed to its session, one property per constituent (`evidence`,
  `claims`, `intents`, `workUnits`, `provenanceLinks`,
  `coordinationEvents`, `flags`, `finalAnswer`), and the `hasContext` link from
  `Transition`, so the running context can be rebuilt from the trajectory.

## [1.0.2] - 2026-10-05

### Fixed

- `semantic-ontology.ttl`: `containsSemanticGroup` had its `sh:path` and `rdfs:domain`/`rdfs:range`
  reversed (copy-pasted from `containsSession`). Corrected to `domain mas:MAS`, `range
  mas:SemanticGroup`, `sh:path :containsSemanticGroup`, matching its own description ("MAS contains
  this SemanticGroup").

## [1.0.1] - 2026-10-05

### Added

- `semantic-ontology.ttl`: `containsSemanticGroup` link from `MAS` to `SemanticGroup`.

### Fixed

- `mas-ontology.ttl`: optional `mas:success` boolean on `ExecutionElement`, so `Session` and every
  `*Call` model accepts the success flag already set by `norm`.

## [1.0.0] - 2026-09-30

### Added

Initial open-source release of the SCOPE Ontology.

- Five bundled Turtle ontologies, all under a single `mas:` namespace:
  - `mas-ontology.ttl` — core execution schema: structural types (`MAS`, `Agent`, `LLM`, `Tool`,
    `Processing`), their execution instances, and the normalized State/Transition trajectory.
  - `semantic-ontology.ttl` — embedding layer linking State/Execution nodes to embeddings.
  - `metrics-ontology.ttl` — Metric/MetricResult definition-observation split.
  - `analysis-ontology.ttl` — group-scoped analysis reports (consistency, anomaly, normal
    behaviour) computed over a `SemanticGroup` of sessions.
  - `insight-ontology.ttl` — rendered, catalog-templated insights attached to a target KG node.
- SHACL shapes: hand-maintained multi-node/conditional constraints in `mas-shapes-custom.ttl`,
  plus `scripts/generate_shacl_shapes.py` to scaffold class-level shapes from the ontology files.
- `scope-ontology` Python package:
  - `get_ontology_path()` / `load_graph()` for programmatic access to the bundled files.
  - `validate_bundled_ontologies()` — structural validation of the ontology files themselves.
  - `verify_kg_object()` — SHACL-based verification of a single constructed KG node/edge object.
  - Generated Pydantic KG node/edge models (`models/nodes/`, `models/edges/`) reflecting each
    property's SHACL requirement tier (mandatory / recommended / optional).
- Per-component semantic versioning (`mas`, `semantic`, `metrics`, `analysis`, `insight`), with
  `mas`/`metrics`/`analysis`/`insight` kept in lockstep and `semantic` versioned independently —
  see [docs/VERSIONING.md](docs/VERSIONING.md).
- Documentation published to [ioc-project.github.io/scope-ontology](https://ioc-project.github.io/scope-ontology/)
  (Widoco, WebVOWL, LODE) for the `mas` and `metrics` ontologies, via CI on every push to `main`.
