# symbolic-extractor-worker

Extracts the symbolic state of a session (claims, facts, goals, tasks, constraints, capabilities, system
prompts and the relations between them) and writes it to the KG, as a queue worker. It wraps the
[`symbolic-extractor`](../../symbolic-extractor) library and follows the layout of the other workers.

The worker is the only place where the extraction library and the KG meet; neither knows about the other:

| Step | Done by |
|---|---|
| 1. read the session and its trajectory (with the handoffs and the final call) as dicts, so the session must be normalised first | the API library: `scope.client.neurosymbolic.get_symbolic_extraction_input` |
| 2. parse them (`SessionData`, `SessionTrajectory`) and run the pipeline (`symbolic_extractor.pipeline.build_pipeline`) with the LLM of the environment | the library: `SymbolicExtractor.process` |
| 3. turn the result into node and edge rows (`symbolic_extractor.graph.to_graph`) | the library |
| 4. write them, replacing what was written for the session before (a new extraction can word claims differently, so their ids change) | the API library: `scope.client.neurosymbolic.write_symbolic_state` |
| 5. forward the message to the output queue | the worker |

`same_claims` is computed with the embedding model of the environment (`EMBEDDING_MODEL_NAME`, dem's
`OpenAIEmbedder` as in scope's embedding worker, API only, no `torch`); `SYMBOLIC_EXTRACTOR_NO_SAME_CLAIMS=1` skips it. The KG has no
relation for it, so it only shows in the extraction result. A failed extraction is logged and dropped, nothing is
forwarded. A write with gaps (an edge towards a KG node that is not there) is logged as a warning and the message is
still forwarded; `SymbolicExtractorWorker.extract` returns the `WriteReport`.

## Queues

- **Input:** `new_session_to_symbolic_extractor`, fed by the norm worker (its `NORM_OUTPUT_QUEUE`).
- **Output:** `new_session_to_failure_detection`, read by the failure-detection worker.

## Running

```bash
cp .env.template .env        # Neo4j, RabbitMQ, LLM
uv sync --extra dev
uv run symbolic-extractor-worker-cli --test
uv run symbolic-extractor-worker-cli --run-once --input msg.json --output out.json
uv run pytest
```

The LLM settings are those of the extractor: `OPENAI_API_KEY` (or `LLM_API_KEY`), `LLM_MODEL_NAME`,
`LLM_BASE_URL` (or `OPENAI_BASE_URL`), plus `EMBEDDING_MODEL_NAME` for the embeddings.

## Saving the result locally (`--save-result`)

To look at what the extraction gives for a session without touching the KG, use the `--run-once` mode with
`--save-result DIR`. The input is a queue message as for every worker (`{"session_id": "..."}`, inline or in a file; a
list of them is a batch). Each session is read from the KG and extracted with the same pipeline as the worker, and the
result is saved instead of being written to the KG. Nothing is forwarded and `--output` is not used. Run it from this
folder (the `.env` is read from here).

```bash
echo '{"session_id": "<session_id>"}' > msg.json
uv run symbolic-extractor-worker-cli --run-once --input msg.json --save-result results --html
```

- `results/output/<sid>.json`: the extraction result, and `results/output/embeddings_<sid>.json` with `same_claims`.
- `results/input/trajectory_<sid>.json`: the trajectory read from the KG, which the page needs.
- `results/output/<sid>_claims.html` with `--html`: the page of `symbolic-extractor/scripts/claims_graph.py` (see its
  [README](../../symbolic-extractor/README.md#3-claims-graph-scriptsclaims_graphpy); the script can also be run by hand
  on the result file). It needs a checkout of the repository.

Options that only apply with `--save-result`: `--live` (replay the session node by node with `live_process`, as if it
was in progress), `--no-fact-match` (every fact of the earlier tool calls of an agent call is an `input_fact`, without
checking the text of the input), `--same-claim-threshold` and `--similarity-threshold` (see the Settings of the library
README); `--no-same-claims` skips the `same_claims` embeddings in any mode. At the end of each session it prints what
was found (claims, tasks, relations, ...) and the LLM usage. A session that fails is logged and the next one still runs;
the command fails at the end if any did.

`SYMBOLIC_LLM_CONCURRENCY` (default `1`) is the maximum number of LLM requests in flight at the same time. The worker
has one pool for all its sessions, so it caps the requests of the sessions together, whatever
`max_inflight_messages` is.

`SYMBOLIC_FACT_CLAIMS_PER_REQUEST` (default `1`) is the maximum number of claims of one tool result judged in one
request, instead of one request per claim. A larger value sends each tool result fewer times (fewer tokens and
requests) but asks the model a harder question; see the library README before changing it.

A request that fails (an LLM error, an unusable reply) does not fail the session: it is skipped, the session is written
without what that request would have given, and one `WARNING` at the end of the extraction lists the failed requests.
Only refused credentials (401/403) fail the session.
