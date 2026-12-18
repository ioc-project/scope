# ioc-scope-retention

Retention for the SCOPE knowledge graph: remove the sessions that are **too old** or **too many**, by a
policy the user sets. It has no dependency, and the graph is reached through anything with
`execute(query, params) -> list[dict]` (the SCOPE Neo4j connector is one).

```python
from scope_retention import Neo4jSessionGraph, PeriodicPruner, RetentionPolicy, prune

policy = RetentionPolicy.from_days(30, max_sessions=5000, min_sessions=20, max_delete_per_run=200)
graph = Neo4jSessionGraph(connector)
graph.ensure_indexes()                       # once: an index on sessionId per label

report = prune(graph, RetentionPolicy.from_days(30, dry_run=True))   # what would go
print(report.summary())

PeriodicPruner(graph, policy, interval_seconds=3600,
               protected=lambda: sessions_being_processed(),
               on_report=lambda r: print(r.summary())).start()
```

With a `max_sessions` limit, call `pruner.session_added()` each time a session is stored: it runs a prune at
once (in its own thread) when the graph then holds more sessions than the limit, at most once per
`trigger_gap_seconds` (default 30) and never while another run is in progress. The first call runs, because the
count is learned from a run.

## Policy

| Field | Meaning |
|---|---|
| `max_age_seconds` / `from_days(n)` | Remove sessions older than this. Age is the session's own time: its `endTime`, else its `startTime` (epoch seconds) |
| `max_sessions` | Keep at most this many: the oldest beyond it go |
| `min_sessions` | Never remove the newest N, whatever the limits say |
| `max_delete_per_run` | Cap per run, oldest first; the rest goes at the next run |
| `dry_run` | Plan and report, delete nothing |

With no limit set the policy is disabled. A session without a time is never removed (its age is unknown) and
counts as the newest. Sessions in `protected` are never removed but take a place in `max_sessions`.

## What a removal takes

- every node carrying the session's `sessionId`: the session, its calls (`MASCall`, `AgentCall`, `LLMCall`,
  `ToolCall`, `ProcessingCall`), `State` and `Transition`;
- the results attached to those nodes that carry no `sessionId`: `MetricResult -[:measures]->` and
  `CognitiveFailureReport -[:reportsOn]->`.

The session node goes last, so an interrupted removal is finished by the next run. Shared nodes stay: the MAS,
agent, tool, model and processing definitions, and the `Metric` definitions. Labels and relationships are
parameters of `Neo4jSessionGraph` (`session_labels`, `dependents`) for graphs with other node types.

## Tests

`pytest` runs without a database. Set `SCOPE_RETENTION_TEST_NEO4J=bolt://localhost:7687,neo4j,<password>`
to also run the test against a real Neo4j: **it empties that database**, use a throwaway one.
