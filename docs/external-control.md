# External control protocol v1

The Python product exposes a provider-neutral local interface. It does not depend on any agent SDK. External adapters are installed and released separately.

Run `python -m lib.control --root /absolute/installation --workspace default`. Send one UTF-8 JSON document on stdin, close stdin, and read one JSON response from stdout. This is a local subprocess interface, not a public unauthenticated network service.

```json
{"protocol":"dataforge.control","version":1,"request_id":"inspection-1","action":"capabilities","params":{}}
```

Every response carries the same protocol, version and request id. A success has `ok: true` and `data`. A rejection has `ok: false` and a bounded `error.code`, with process exit code 2. Unvalidated request identities are not echoed. Raw exceptions, provider diagnostics and credentials are not part of this channel.

Unknown protocol versions, actions, parameter names, malformed run ids and invalid page limits fail before dispatch. Requests are capped at 1 MiB; responses at 2 MiB. Oversized responses fail explicitly and are never silently truncated into valid-looking data.

## Actions

| Action | Purpose |
| --- | --- |
| `capabilities` | Supported actions, protocol and pagination semantics |
| `runs.list` | Compact persisted workflow history; offset and limit |
| `runs.inspect` | State, stages, usage, active execution and node model bindings |
| `runs.supervise` | Read progress, recent tool events, request IDs and cancellation intent for 1–16 distinct run IDs |
| `runs.live` | Recent sample IDs and review status for one run before packaging, optionally filtered by stage |
| `runs.discussion` | Read recent user and supervisor notes and the lead's replies for one run |
| `runs.activity` | Read current and recent command states for one `run_id`. This read does not log itself. |
| `runs.advise` | Post a supervisor note or follow-up to the delegated run with both `--only-run` and `--allow-mutations` |
| `runs.create` | Freeze a validated recipe without executing it |
| `runs.execute` | Resume a frozen run in the foreground; existing workflow locks and checkpoints apply |
| `runs.cancel` | Request cooperative cancellation without claiming the worker has already stopped |
| `runs.events` | Durable events by UTF-8 byte cursor |
| `runs.streams` | Bounded original model-stream summaries; optional stage |
| `runs.stream_delta` | Bounded original deltas for a request and byte offset |
| `runs.preview` | Verified final training records, including retained reasoning |
| `runs.quality` | Verified package inventory and content report |
| `models.list` | Configured and cached-discovered model ids, without keys or network discovery |
| `models.status` | Existing shared scheduler's active/queued counts, limit, timeout and cooldown |
| `models.limit` | Persist a validated shared model scheduling limit |

Mutation actions require the operator's `--allow-mutations` flag. This is separate from the adapter's own permission configuration. No action approves a gate, writes a credential, evaluates shell commands, edits a frozen recipe, or bypasses export validation.

## Delegating one workflow per supervisor

Open **工作监看 / Live monitor** before launching work. Give each supervisor an operator label, for example
`python -m lib.control --agent figure-check --parent-agent coordinator --only-run aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`.
The same flags work on the workflow CLI. Environment variables `DATAFORGE_AGENT` and `DATAFORGE_PARENT_AGENT` supply defaults.
Labels are for display only. Scope and mutation permissions still apply.

The unit pane shows command start and completion independently of model output. Expand the activity bar for the
delegation, notes and lead replies. Named run reads appear in the journal along with execution and cancellation.
Anonymous reads and `runs.activity` stay silent. A supervisor note has a separate receipt in `runs.discussion`.
When targeting a candidate, use its `candidate_unit_id` from the stream or its actual ID from `runs.live`.
Omit `unit_id` for a run-wide note. A request ID or transport label cannot identify a candidate.
An assigned note has reached a review. A reply alone does not establish that the candidate changed or shipped.

The journal records operation names and states only, without commands or arguments. Current work and recent
operations are visible even while the execution lock is held. With a buffering provider there can be a wait before
the first response chunk. The monitor shows elapsed wait time and never synthesizes intermediate model output.

The parent selects existing IDs from `runs.list` or creates each workflow with its own `runs.create` request ID. A work unit is one complete workflow identified by its workspace and `run_id`. Its stages share the same recipe, checkpoint history and execution lock. To check several units, send the following request with your own IDs.

```json
{"protocol":"dataforge.control","version":1,"request_id":"parent-1","action":"runs.supervise","params":{"run_ids":["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"]}}
```

`data.items` follows the input order. Check each item's `ok` before reading its `status`. A missing run or changed recipe has its own error. A failed workflow can have `ok: true` when the controller successfully read its failure. The state, execution lock, cancel marker and stream previews are sampled separately. A new attempt can start between reads.

Give each child its workspace, one run ID and the corresponding `recipe_hash`. Invoke `python -m lib.control --workspace default --only-run aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` for each request from that child. For example, send each of these JSON documents in a separate invocation.

```jsonl
{"protocol":"dataforge.control","version":1,"request_id":"child-1","action":"runs.supervise","params":{"run_ids":["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]}}
{"protocol":"dataforge.control","version":1,"request_id":"child-2","action":"runs.live","params":{"run_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","stage":"sft","limit":3}}
```

For live supervision, supply both `--agent reader --parent-agent lead` and the existing `--only-run` scope.
Use `"wait_seconds":60` alongside `run_ids` in `runs.supervise` to wait for a task update, cancellation,
worker exit or timeout (0–300 seconds, default 0). Reissue while the assignment continues. This reads local
state without calling a model. While the delegated watch is running the monitor highlights its task and
the **子智能体值守** filter lists it. Past checks remain in activity history. A numbered suggestion applies
only to its candidate. Open the highlighted strip to distinguish pending, assigned and answered suggestions.

- Compare `attempt`, `updated_at`, stage counts and `production.goals` across polls. For document and knowledge tasks, check `knowledge_context` and `production_lead` when recorded. The latter can identify recent failures by sample ID.
- `events` covers up to five recent state events. `last_tool_event` searches the retained event window for the most recent tool, even if later model events displaced it from the last five. Each supervisor keeps its own `runs.events` cursor. The first three stream summaries identify the stage and request for `runs.stream_delta`. Use `runs.streams` for additional requests. A `stream_error` means the preview could not be read.
- `runs.live` returns up to 20 recent sample summaries, default 3. Omit `stage` to let the workflow select a stage with records. The stage counters cover scanned complete lines. Check `indexing`, `partial_line` and `oversized` before interpreting coverage. These rows have `finalized: false`. Use `runs.quality` and `runs.preview` to check a packaged delivery.
- The parent can keep children read-only and handle interventions centrally. With explicit `--allow-mutations`, the scoped command permits `runs.advise`, `runs.cancel` and `runs.execute` for that run. Recheck the ID, recipe, attempt and lock before intervening. A cancellation request may coexist with `active: true`. Wait for the worker to stop and confirm its status. For an authorized restart, `runs.execute` clears the prior cancellation marker when starting a new attempt and may incur model charges. A completed or `needs_attention` run keeps its existing delivery.

`--only-run` rejects sibling IDs, workspace listing, creation and model settings with `control_run_out_of_scope`. It guards one invocation against targeting mistakes. The parent owns assignments and should prevent two supervisors from issuing conflicting commands. A caller with independent shell access can start another invocation without the flag.

`last_lesson_choice` reports the latest selection or abstention in the retained events. Compare request digests before counting decisions. A follow-up can reuse the same selection. `last_learning_update` identifies a new proposal or a deferred update. A proposal is unverified and cannot change a running workflow. Neither field includes the examples or review notes. Use `runs.events` to inspect earlier decisions.

## Discussing a review

Send the first request with `python -m lib.control --workspace default --only-run aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --allow-mutations`. Replace the sample run ID in both places. Send the second request separately to read the thread. Reads can omit `--allow-mutations`.

```jsonl
{"protocol":"dataforge.control","version":1,"request_id":"check-condition-1","action":"runs.advise","params":{"run_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","text":"Please check whether the quoted passage limits the conclusion to one year."}}
{"protocol":"dataforge.control","version":1,"request_id":"read-notes-1","action":"runs.discussion","params":{"run_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","limit":20}}
```

`runs.advise` returns the saved note in `data.message`. Reuse the same request ID and parameters to recover an acknowledgement. Changing the note under the same request ID for this run and speaker returns `control_request_id_conflict`. Each new note or follow-up needs its own request ID. The control interface always sets `speaker` to `supervisor`. The console records `user` and only the workflow lead can post a `lead` reply.

- `text` accepts 1–3000 characters and must contain visible text. Omit `unit_id` for general advice or supply the intended candidate ID (up to 256 characters). A target that has already passed review or never appears can remain pending.
- To continue a thread, set `params.reply_to` to the original message's `id` in this run, including when replying to the lead. A reply inherits the parent’s specific `unit_id`. Conflicting units and unknown parent IDs are rejected.
- `runs.discussion` returns the most recent 80 messages by default, in posting order. The allowed `limit` is 1–100. Each item includes `id`, `at` (UTC), `speaker`, `text`, `reply_to` and `unit_id`. On user and supervisor notes, `status` moves from `pending` to `assigned` when a review reserves the note, then to `answered` when the lead records a reply. An interrupted or inconclusive review can leave a note assigned. A reply alone gives no assurance of a correction or approval.

Advice lives in a separate run journal. Posting preserves the frozen recipe, training records and review decisions and initiates no model call. Only a future eligible SFT or multiturn review whose frozen lead configuration supports discussion can consider a note. Existing tasks without that configuration and completed reviews retain the notes for readers.

Each review reserves its input once, including an empty selection. Concurrent reviews skip reserved notes. The input includes up to eight messages and 7200 characters of message text, keeps the immediate parent, and includes older context while space remains. Excess notes stay available for later reviews.

## Creation and execution

`runs.create` takes `params.recipe`. It accepts the existing public recipe fields, including node model bindings, node prompts, source paths, parser and cleaning settings, QA director, generation style, reasoning, review and production settings. Internal settings roots and run ids cannot be supplied by a model request. The existing application and domain validators remain authoritative.

The request id is an idempotency key for creation. Identical retries return the reserved run id; a different request under the same id is rejected. The control receipt reserves a run identity before creation. A valid fully frozen run can be recovered after an interrupted acknowledgement. Incomplete creation is reported as `control_create_outcome_unconfirmed`, with no automatic duplicate run or deletion of partial evidence.

Execution is deliberately foreground and checkpointed. An external controller owns background registration, its queue and process lifecycle. The product does not start or supervise that controller. A controller restart can inspect and resume persistent run ids; ephemeral external job ids are not persistent run ids.

## Monitoring and cancellation

Event cursors are byte offsets at complete UTF-8 JSONL boundaries. Reads contain at most 100 records and 64 KiB. An incomplete last line is reported and left unread until it completes. Invalid cursors, corrupt events and oversized individual events are rejected without skipping ahead. Model stream deltas use the existing journal's cursor and retention semantics.

Cancellation records an intent. A running pipeline checks it and preserves committed checkpoints. External process termination, including escalation and descendant cleanup, belongs to the external runtime. A cancelled or failed prerequisite must not silently allow a dependent workflow to run.

The shared model scheduler is authoritative across nodes, roles and processes within one core installation. An external controller may also limit workflow admission. Separate installations or machines do not automatically share model quotas.

## Independent adapter validation

The [dsh package](../plugins/dsh-dataforge/README.md) owns its SDK dependencies, exact upstream compatibility declaration, tests and archive. The product's `tests/test_external_control.py` verifies the stable protocol without installing Node or a harness. Adapter tests live in its own package and use its declared SDK version. Adding a product CLI command does not require a harness adapter release.

Integrity, schema compatibility and automated review are separate quality signals. Never interpret a verified artifact hash or a model score as an independently measured semantic accuracy rate.

## Configured credential protection

Formal conversation exports, automatic workflow packages, reviewed archives, download boundaries, and machine-controller responses reject exact matches to configured model credentials. This includes retained reasoning, tool arguments, audit sidecars and compressed source-caption records. Source files and rejected records are not silently rewritten or removed. An interrupted or blocked publication is never marked complete.

The check resolves explicit backend literals and credential environment references locally. It compares credential values of at least 12 characters and never emits a matching value. It is a targeted guard for configured model credentials, not proof of general de-identification or detection of all unknown secrets. Old files remain available for private inspection; a model-only score or a historical complete manifest does not waive the current publication check.
