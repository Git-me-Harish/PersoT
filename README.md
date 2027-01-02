# PersoT · Orbit

A self-hosted personal agent for one operator. The supervisor turns requests into typed tasks. Temporal owns execution progress. A single gateway checks permissions, budgets and approvals before tools can act. The desktop mascot and mission control show what the same agents are doing.

## Start here

- [Product and engineering specification](docs/Personal%20multi-agent%20system%20end-to-end%20project%20document.md)
- [Delivery tracker](docs/Delivery.xlsx) · editable work items, phase gates, requirement coverage and decision log
- Open the Tasks sheet and filter by status or phase. Pick the next open task whose dependencies have passed. At pickup, enter the owner and select In-Progress. At review, record the PR and test evidence. Select Completed once the acceptance check passes and the work lands in its target branch. For outstanding work, put the follow-up ID in Comments. A failed acceptance check keeps the task In-Progress. Coordinate workbook edits through one branch at a time because Git cannot merge individual Excel cells.

## Delivery goal

Ship v1 by **7 January 2027**, day 20 from the 19 December kickoff. The [dated roadmap](docs/Personal%20multi-agent%20system%20end-to-end%20project%20document.md#roadmap) maps each phase to its work items and required evidence. Track daily progress and missed gates in the Excel workbook.

Provider access is on hold pending funding and explicit approval. Use credential-free fixtures, local services and CI checks during development.

## Branches and release reviews

Start each feature or agent branch at current testing. Open its PR against testing. Promote testing to staging by reviewed PR, run integration, orchestration and scenario evaluations on the candidate SHA, then promote staging to main by reviewed PR with deploy and rollback evidence. Resolve release defects through testing and promote again. Use merge commits for promotions so the branches retain common history. After a feature or agent PR merges, verify its latest tip is included in testing and remove the remote and local short-lived branches. Retain main, staging, testing and branches with outstanding work.

GitHub protects main and staging, including for admins. Each promotion requires one approving review and the GitHub Actions source check. New commits dismiss stale reviews. Force pushes and branch deletion are disabled.

## Definition of done

Use the feature checklist in the specification. A PR identifies task and requirement IDs, records verification of failure paths, and links the evidence needed for its phase gate. Keep credentials, private screenshots and personal task payloads out of review artifacts.

## Runtime compatibility

Install uv and run `uv run --locked python evals/runtime_compatibility.py` with Python 3.12. The check evaluates a Cedar rule, discovers an in-process MCP server, and starts an ephemeral Temporal development server for a workflow round trip. The first Temporal run downloads its CLI.

### Development secrets

PersoT uses Infisical Cloud for persistent development secrets. Create a Secret Manager project named **PersoT**, select the development environment (slug `dev`), and create these folders and entries.

| Folder | Secret | Consumer |
| --- | --- | --- |
| `/models` | `ANTHROPIC_API_KEY` | Anthropic model metadata check |
| `/database` | `ORBIT_DEV_DB_PASSWORD` | Local Postgres bootstrap |

Install the [Infisical CLI](https://infisical.com/docs/cli/overview) and run the following in PowerShell from the repo root. Enter your project ID at the prompt. The model lookup prints only the returned model IDs. Run each command when you need its service.

```powershell
uv sync --locked
infisical login
$projectId = Read-Host 'Infisical project ID'
infisical secrets-manager run --projectId=$projectId --env=dev --path=/models -- .\.venv\Scripts\python.exe -c "from anthropic import Anthropic; c = Anthropic(); print([c.models.retrieve(m).id for m in ('claude-opus-5-5','claude-sonnet-5-5','claude-haiku-5-5')])"
infisical secrets-manager run --projectId=$projectId --env=dev --path=/database -- docker compose -f infra/compose/dev.yml up -d --wait
```

Keep each folder limited to the credentials its consumer needs. For an existing Postgres volume, store its current password or coordinate a password change in Postgres. PR checks generate disposable credentials. When deploying, give each service its own read-only machine identity scoped to the required environment and secrets. Agents access external services through the gateway.

## Development workspace

From the repository root run `uv sync --locked`, then `uv run ruff check .`, `uv run mypy` and `uv run pytest -q`. The shared Python package in `packages/schemas` defines TaskSpec. API and workflow code can import it from `orbit_schemas`.

The Compose command above starts Postgres with pgvector and NATS JetStream on loopback. Set `ORBIT_DEV_DB_PORT` or `ORBIT_DEV_NATS_PORT` if their default ports are occupied. To stop the services and retain the data, run the same Infisical-wrapped Compose command with `down` in place of `up -d --wait`.

### Shared wire contracts

From the repository root, run `pnpm install --frozen-lockfile` and `pnpm run contracts:generate` after changing a Python contract. The generated JSON Schema and TypeScript declarations live in `packages/schemas/generated`. Run `pnpm run contracts:check` to verify typed consumers. CI regenerates both files and checks for drift. Publishers assign strictly increasing event sequence numbers within the subscribed stream. The schema checks each number individually.

### Durable planning

The Temporal workflow `orbit.plan.v1` takes a typed task, workflow limits and per-call reservations. Its registered planner activity receives those bounds and may return a clarification request or a validated plan. The result includes the reserved usage. Tool dispatch and task completion occur in later stages.

Run `uv run --locked python evals/planning_recovery.py` to exercise this stage without provider credentials. The eval kills its worker process at a pending question, confirms the process exited, sends answers while it is offline, then starts a fresh worker. An invocation log shared across both workers verifies that the completed planner activity ran once. It also exercises a budget denial before any activity runs.

### Local task API

Run `uv run --locked python evals/task_intake.py` for a self-contained intake check. It exercises FastAPI against a temporary Temporal server with a credential-free fixture planner.

To serve the API against a running Temporal instance, use `uv run --locked uvicorn orbit_api.app:create_app --factory --host 127.0.0.1`. The development endpoint is loopback-only by deployment convention and has no authentication. The API uses `ORBIT_TEMPORAL_ADDRESS` (default `localhost:7233`) and queues planning on `orbit-planning`. A worker with the planning workflow and planner activity registered must poll that queue for planning to advance.

Submit a task in PowerShell:

```powershell
$key = [guid]::NewGuid().ToString()
$body = @{ text = 'Find available seats'; acceptance_criteria = @('List seat IDs') } | ConvertTo-Json
$receipt = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/v1/tasks -Headers @{'Idempotency-Key'=$key} -ContentType application/json -Body $body
Invoke-RestMethod "http://127.0.0.1:8000/v1/tasks/$($receipt.id)"
```

Reuse the same key and task on retry. Temporal retains the mapping for its workflow history retention period. A changed task with the same key returns HTTP 409. The lookup includes a Temporal run ID for inspecting its history. The `planned` state means the planner produced a validated plan. Tool execution and task acceptance are subsequent stages. Development intake assigns zero provider tokens and zero provider cost.

### Tool gateway

The in-process MCP gateway binds each endpoint to an agent identity supplied by the host. Cedar checks exact tool grants during discovery and again on every call. Registered handlers validate their arguments and can raise the risk tier for a particular operation. The declared tier sets a minimum.

Permitted read-only tools can execute immediately. A local write needs a host-provided action scope, a PostgreSQL ledger and a registered write handler. The gateway reserves the task and operation ID before dispatch. A matching retry can retrieve the saved receipt for 24 hours. Reusing that ID with changed arguments returns `idempotency_conflict`. An unresolved or expired receipt requires reconciliation. External writes require approval, and human-only operations return `human_handoff`. Run `uv run --locked pytest -q tests/test_gateway.py` for the grant checks. CI also runs the local-write race and failure cases against PostgreSQL.

The trusted host can launch a dedicated stdio gateway with `python -m orbit_gateway.github --repository OWNER/REPO`. Give the MCP caller only the stdio channel. For a later live deployment, inject `ORBIT_GITHUB_READ_TOKEN` from a dedicated Infisical folder into that gateway process alone. The deployment selects the repository and grants the caller `github.repository_counts`. The adapter returns the archived flag, open issue count and star count. A fine-grained token for this endpoint needs repository metadata read access. [GitHub endpoint documentation](https://docs.github.com/en/rest/repos/repos#get-a-repository)

The repository reader loads its bundled `agents/repository-reader/agent.yaml` on startup. To manage grants at runtime, pass `--manifest PATH` pointing to a host-controlled copy. Increase its integer version when changing grants. To revoke access in an existing session, publish a higher version with `tools: []`. Discovery and tool calls check the file on each request. A malformed or missing replacement logs an error and keeps the last accepted grants. Invalid initial configuration prevents startup.

Run `uv run --locked pytest -q tests/test_gateway_credentials.py` for the offline integration check. Its child process generates a disposable token and uses an in-memory upstream. The test requires no Infisical login, GitHub token or model provider access.

### Exact-action approval proofs

Task intake records a submission span and stores its W3C traceparent in the accepted planning workflow memo. Idempotent retries link to the original submission. Trusted workers can restore the parent with `task_trace_context(client, task_id)` and pass it to `gateway.for_agent`.

The gateway emits an OpenTelemetry span for each MCP tool call. Configure the host tracer provider or pass a tracer to `Gateway`. The gateway records task and operation IDs, registered names, risk tier, decision ID, and outcome. The operator settlement span inherits the original review context. A committed decision carries its span context to the resumed worker in the same transaction. Existing reviews without settlement context fall back to the original gateway span. CI publishes `approval-traces` with the simulated approve and reject runs, including dispatch and receipt events. The same artifact includes four worker-loss traces. The supervising test records confirmed process exit and checks the committed database intent. Replacement workers export their actual gateway spans, and a separate inventory query verifies the final hold. A killed process can lose its unfinished span.

Production exporter configuration belongs to the deployment.

#### Enroll a local operator passkey

Apply `infra/compose/approval-ledger.sql` to the operator database. Supply its connection string as `ORBIT_OPERATOR_DB_DSN` through the host's secret manager and run `uv run --locked python -m orbit_api.enroll` on that host. Open the private link printed in the terminal in a current Chrome browser on the same machine, choose **Create passkey**, and complete the device prompt. The service listens on loopback port 8765 and accepts one registration within five minutes. Stop it with Ctrl+C after enrollment. This registers the operator credential for the localhost deployment. To inspect one pending action, stop enrollment and run `uv run --locked python -m orbit_api.enroll --review DECISION_ID` with its gateway-issued decision ID. Open the new terminal link, inspect the exact review document, choose Approve or Reject, and verify with the enrolled passkey. The database records the choice and credential together. For executable approvals, inject the Ed25519 private key as `ORBIT_APPROVAL_SIGNING_KEY_PEM` into the operator review process through the host secret manager and configure the gateway with the matching public key. The operator service saves the short-lived signed proof in the same transaction as the verified approval. Without the signing key, the review records a decision only.

Register `orbit_workflows.approval.ApprovalWait` and the bound activity `orbit_api.resume.ResumeApproval(dsn, gateway, configuration_revision).resume` on the trusted worker queue. Start the workflow with the gateway-issued decision ID. It waits up to five minutes, checks the persisted decision, and resumes the exact reviewed action through the gateway. Only the ID and status enter workflow history. A changed configuration requires a new review.

The trusted operator service can create an expiring standing rule from an explicitly approved Tier 2 review using `ApprovalLedger.create_standing_rule(decision_id, expires)`. The rule permits new operations only within the same task, agent, tool, configuration revision and exact submitted and validated arguments. Each admitted operation records the rule ID and claims its write intent in one transaction. Revoke the rule with `revoke_standing_rule(rule_id)`. Rule management is internal until the authenticated operator interface is connected.

For a tier 2 or 3 call, the trusted host can bind an MCP endpoint to a task ID, operation ID and tool configuration revision. The gateway returns an action digest covering that scope, agent, tool, effective tier and arguments. Change the configuration revision when a tool changes destination or behavior.

When an approved-write tool first requests consent, a gateway configured with an approval ledger saves the review document in PostgreSQL. It contains the agent, tool, risk tier, configuration revision, submitted arguments and validated arguments used to compute the action digest. The MCP prompt includes the decision ID, review state and expiry. Repeating the same request reuses that decision and deadline. A change to the reviewed inputs creates a separate decision. The decision ID identifies the review and grants no authority to settle or execute it.

The approval service can sign the reviewed digest with a short-lived Ed25519 token. The gateway verifies the signature and recomputes the digest on the resumed call. A mismatched or expired proof returns `invalid_approval`. Configure the gateway with `approval_ledger=ApprovalLedger(conninfo)` to claim a previously approved review and record its write intent in one PostgreSQL transaction. Without a ledger the gateway returns `idempotency_required`. Existing development databases can apply `infra/compose/approval-ledger.sql` with psql. New Compose volumes install it at startup.

An explicitly registered `write_handler(arguments, scope)` receives the trusted task and operation IDs after the claim commits. Use that pair as the provider idempotency key. Return a receipt suitable for storage and disclosure to the calling agent. The gateway saves the receipt before reporting success. With valid approval proof, a replay of the same decision and action can retrieve the receipt for 24 hours. For a claimed action with an unresolved result, an optional read-only `lookup_receipt(arguments, scope)` can recover the provider receipt by operation identity. Expired saved receipts stay unavailable. For a reversible write, an adapter may return `RecoveryDecision.RETRY_SAME_KEY` only after confirming absence and verifying the provider still enforces deduplication for the original task and operation. The gateway reserves one recovery attempt in PostgreSQL and revalidates approval before dispatch. An inconclusive lookup returns `None`. In that case the gateway returns `reconciliation_required` and holds further dispatch. Bindings without a write handler still stop at `write_intent_recorded`. Live provider adapters remain pending.
### Operator-confirmed semantic memory

Use `python -m orbit_api.curator` on the trusted operator host with `ORBIT_MEMORY_DB_DSN`. The `propose` subcommand reads a JSON object from stdin with a unique proposal `id`, a stable `fact_id`, a `base_revision` (zero for a new fact) and `content`. Content includes `namespace`, `subject`, `relation`, `value`, `source` and `confidence`. Submit ordinary facts only. Use `pending` to find review IDs and `review PROPOSAL_ID` to inspect the before and proposed values.

`confirm PROPOSAL_ID` publishes the reviewed version. `reject PROPOSAL_ID` closes the proposal. A correction must refer to the current revision. If competing corrections arrive, review and resubmit the stale correction against the new revision. The memory gateway exposes current confirmed facts through `memory.search_facts` within the specialist's session namespaces. Semantic facts persist across tasks until corrected or deleted. `forget FACT_ID` removes proposals and all content versions, retaining the fact ID to prevent resurrection by retry. Apply `infra/compose/semantic-memory.sql` to existing development databases.

The curator's `export` subcommand writes retained semantic revisions and proposal decisions to JSON on stdout. Deleted facts are absent from subsequent exports.

### Episodic memory and planner context

The trusted planner activity assembles a stable instruction prefix and separate slots for the task, host-selected skills, sourced episodic memories and recent clarifications. It uses UTF-8 byte lengths as a conservative local sizing rule, reserves ten percent for the response, then checks the provider's estimated input token count before generation. It admits complete records. A required task or latest clarification that cannot fit fails before transmission. Optional records containing explicit `vault:` or `infisical:` references are omitted. This filter handles those reference formats; sensitive-record classification belongs at ingestion.

The default intake has zero model allowance. For a funded deployment, configure `planner_queue`, `planner_tokens_per_call`, `planner_cost_microusd_per_call` and a sufficient overall `task_budget` in `create_app`. The corresponding activity worker is `python -m orbit_api.planner_worker --model MODEL --max-microusd-per-token RATE` on the default `orbit-planner-model` queue. The deployment supplies its key through Infisical and sets RATE to an upper bound covering both input and output pricing for its selected model. Optional `--read-namespace` arguments are trusted host grants and require `ORBIT_MEMORY_DB_DSN`. An unfunded checkout can run `pytest -q tests/test_planner_context.py` using an in-memory provider transport.

The trusted reflection host records ordinary task observations through `EpisodeStore.record` with a stable event UUID, namespace, source and confidence. Keep sensitive material and vault references in their dedicated store. Each episode expires within 180 days. Expired episodes stop appearing immediately; `purge_expired()` removes the stored rows. Operator deletion uses `forget(task_id, episode_id)`. Only the task and event IDs remain after deletion to prevent delayed retries from restoring content.

The host can launch `python -m orbit_api.memory_gateway --task TASK_UUID --agent NAME --specialist-directory PATH` with a database connection supplied as `ORBIT_MEMORY_DB_DSN`. At session creation the gateway reads the named specialist’s `memory.read` namespace list. An omitted list grants no access. Each session is bound to one task. MCP callers supply search text and a result limit. Results include provenance, confidence, creation, last-use and expiration timestamps.

The store supports PostgreSQL full-text ranking and optional cosine search using host-supplied embeddings. It combines their ranks with reciprocal rank fusion and compares vectors only within a matching embedding space and dimension. New Compose volumes apply the schema automatically. For existing pgvector databases, apply `infra/compose/episodic-memory.sql`. The integration check is `uv run --locked python evals/episodic_memory.py` with a disposable database supplied through `ORBIT_TEST_DB_DSN`.

### Shared device leases


The development Compose stack provides Valkey on loopback port 6379. Its append-only volume stores one increasing fencing counter per resource. Give each device or browser profile a stable UUID. Activities can acquire a timed lease with `DeviceLeases.hold(resource, priority, ttl_ms)`. Exiting the context releases the lease on success, failure or cancellation. Long-running activities must renew before expiry. A failed renewal means the holder has lost ownership.

A device server owns one `DeviceInput` instance per physical resource. Route each individual input through its `dispatch` method. It checks ownership after waiting for earlier input to finish. An interactive acquisition can supersede a background holder. An input already admitted may finish, and queued inputs from the former holder are refused. Keep the server as the sole executor for that resource. Restoring an older Valkey snapshot requires quiescing executors and invalidating outstanding leases.

Run `uv run --locked python evals/device_leases.py` against the development stack to exercise races, preemption, expiry and cancellation cleanup. Set `ORBIT_TEST_VALKEY_URL` for a different test instance.

### Research worker lifecycle

The intake host loads routing manifests from its bundled `agents/<name>/agent.yaml` files. Set `specialist_directory` in `create_app` to use a host-managed directory. Each manifest names a registered Temporal child workflow implementing the `Assignment` and `ResearchResult` contracts, its role (`collector` or `writer`), integer version and concurrency limit per batch. The directory name must match the specialist name. Gateway permissions are checked separately at tool discovery and execution.

Increase the version when changing a route. Intake validates the whole directory on submission and saves its accepted snapshot in workflow history. Invalid updates retain the last valid registry. Removing a specialist directory removes it from new tasks. Already accepted tasks continue with their recorded routes and limits. Keep the referenced worker implementations available until those tasks have finished.

A plan can finish with a `writer` step whose `depends_on` names the research steps it should compare. Register `ResearchWriter` alongside `ResearchChild` and `ResearchSupervisor` on the workflow worker. The writer consumes one workflow step and uses its predecessors' evidence without a model or a second page fetch. Its section in `planning_result.research.sections` contains a `document` with the report title, the research question and passages for each predecessor, and a numbered list of source URLs. Each passage carries a one-based source number. Repeated passages within a section appear once. The document preserves reported source text, including conflicting statements.

For public programme pages and other static HTML sources, start a dedicated collector with `uv run --locked python -m orbit_api.research_worker --sources sources.json`. The host supplies a JSON object mapping source labels to exact HTTPS URLs, for example `{"Auckland Data Science":"https://www.auckland.ac.nz/en/study/study-options/find-a-study-option/master-of-data-science-mdats.html"}`. Set `collection_queue="orbit-research-sources"` in the intake host and allow one tool call per configured page in each child allocation. This worker needs no model credentials.

The collector reads each configured page through the research gateway. It matches the task goal against page text locally and returns up to one short passage per source with its URL. A missing match across all pages fails the assignment. These passages provide evidence for a later synthesis step. The collector accepts static HTML up to 2 MB per page and requires the configured URL to serve the page directly.

To execute research plans submitted to `POST /v1/tasks`, configure the API host with `create_app(..., task_budget=total, research_allocation=per_child)` and register the planning and research workflows and activities on its queue. These budgets are host settings. Planning uses part of the total first. The supervisor checks each step's specialist and reserves the child allocations against the remaining budget before starting collection. Independent steps may run concurrently. Each dependent step receives its declared predecessors' cited results keyed by step ID. The final sections follow plan order.

Task readback returns `researched` and the cited report under `planning_result.research` after successful collection. Omitting `research_allocation` preserves the planning-only intake behavior. Run `uv run --locked python evals/task_intake.py` to exercise both modes against a local Temporal service.

A Temporal worker serving research batches registers `ResearchSupervisor`, `ResearchChild`, and an activity named `orbit.research.collect.v1` on the same task queue. The activity receives one assignment and its resource limits. It returns findings with a claim, source URL and supporting excerpt.

The supervisor reserves all child allocations before dispatch. Each collection activity must heartbeat during long operations and release its resources in a cancellation handler or `finally` block. The heartbeat deadline is ten seconds or the assignment's wall-time limit, whichever is shorter. A cancellation request waits for the activity and child workflows to finish cleanup while their deadlines allow. Run `uv run --locked python evals/research_compatibility.py` to exercise parallel collection, budget rejection and cancellation with a local Temporal service.
