# Personal multi-agent system end-to-end project document

Dec 19, 2026 · @AR

## Vision, goals and success criteria

The product is **a personal operating layer of autonomous agents**: one supervisor plus any number of specialist agents. It understands AR’s real situations, acts across his devices and accounts through one governed tool gateway, and asks him before anything risky. Its face is a **mascot** that visibly moves across the screen as it works, and a **mission-control page** that shows every agent in an isometric world.

Working name in this document: **Orbit** (rename freely).

### Goals

1. **Act, not just answer.** Agents complete real tasks end to end: book a flight, buy movie tickets, triage email, run research, file forms.
2. **Adapt to the real world.** Agents read the current state of the page, inbox or calendar, notice when reality differs from the plan, and replan. They never blindly replay a script.
3. **Human in the loop by policy, not by prompt.** Approval rules live in code and config, are enforced by the runtime, and cannot be talked around by a model or a web page.
4. **Long-horizon durability.** A task can run for hours or days, survive crashes, restarts and laptop sleep, and resume exactly where it stopped.
5. **Many agents at once.** Spin up, pause, inspect and kill agents in parallel, each with its own budget, tools and sandbox.
6. **Extensible.** AR can add skills, MCP tools, hooks and new agent types without touching core code.
7. **Visible.** Every action is observable live (mascot + isometric view) and replayable later (trace + recording).

### Non-goals for v1

- Not a multi-tenant SaaS. Single user (AR), self-hosted, with a design that can grow to a small team later.
- No unattended money movement, trading or password entry by agents. These always route to AR.
- No custom model training. Orbit uses frontier models through APIs, with a local model only for cheap classification and privacy-sensitive steps.

### Success criteria for v1

| Criterion | Target |
| --- | --- |
| End-to-end task success on the internal eval suite (50 real scenarios) | ≥ 85% without human rescue, excluding approval steps |
| Risky actions executed without a matching approval | 0, enforced and tested |
| Task resumes correctly after a forced worker kill mid-step | 100% of the chaos test suite |
| Time from approval tap to action resuming | < 2 s p95 |
| Mascot position lag behind real agent action | < 150 ms p95 |
| Cost per typical booking task | Tracked per task, with a hard budget cap per agent |
| Every action traceable (who, what, why, tool, result) | 100% |

## Core user scenarios

Every feature in this document traces back to one of these scenarios. Each one doubles as an end-to-end eval case.

### S1. Book a flight

AR: “Book me a flight Chennai to Bengaluru Friday evening, under ₹6,000, aisle seat.”

1. Supervisor parses intent into a typed `TaskSpec` (origin, destination, date window, budget, seat preference) and fills gaps from memory: preferred airline, frequent-flyer number reference, usual departure airport.
2. If a required field is ambiguous (which Friday?), it asks once, with options.
3. Travel agent searches through the gateway (flight API tool first; browser automation only if no API fits).
4. It ranks 3 options with reasons and sends an **approval card**: option, total price, fare rules, refundability.
5. AR taps an option. The agent fills passenger details from the profile vault, selects the seat, and reaches the payment page.
6. **Payment is always handed to AR.** The mascot points at the payment field; AR completes it on his device. The agent confirms the booking, stores the PNR, adds a calendar event and a reminder.

Real-world adaptation it must handle: price changes between search and checkout (re-approve if > 2% or over budget), sold-out fare, CAPTCHA (hand to AR), session timeout (resume from last checkpoint), OTP (hand to AR).

### S2. Movie tickets

Same shape as S1, plus seat-map reasoning (centre, not front 3 rows), group size, and a hold timer. If the seat hold has under 2 minutes left when the approval arrives, the agent re-checks availability before acting.

### S3. Inbox triage (recurring, long-horizon)

Every morning: classify new mail, draft replies in AR’s style, file receipts, surface what needs him. Drafts are never sent without approval unless a standing rule exists that AR created explicitly (for example “auto-acknowledge recruiter emails”).

### S4. Research and report (long-horizon, multi-agent)

“Compare Master’s programmes in data science across NZ universities and tell me deadlines.” The supervisor spawns 3 research workers in parallel, each with its own context, then a writer agent merges findings with citations. Runs 20–60 minutes, checkpointed after every step.

### S5. Watch and act

“Tell me when the Bengaluru train on 3 Jan has tatkal seats and hold one.” A durable watcher runs for days, polls on a schedule with backoff, and wakes the booking flow when the condition is true.

### S6. Situation response

A flight is cancelled (email or airline push). The agent detects it, summarises the situation, proposes rebooking options, and asks AR. This is the “understand the real-world scenario and adapt” requirement in its purest form.

### S7. Developer and data work

Run a Databricks job, check a failed pipeline, open a PR with a fix. Code-type agents run in an isolated container with repository access granted per task.

## Requirements

IDs are stable so tests, tickets and commits can reference them.

### Functional

| ID | Requirement |
| --- | --- |
| F-01 | Accept tasks by text, voice and share-sheet from desktop and web; reply in the same channel. |
| F-02 | Turn every request into a typed `TaskSpec` with explicit acceptance criteria before acting. |
| F-03 | Supervisor decomposes tasks into a plan DAG and assigns steps to specialist agents. |
| F-04 | Spawn, pause, resume, cancel and inspect any agent at runtime; many agents run concurrently. |
| F-05 | All external access goes through the central MCP gateway; agents hold no credentials. |
| F-06 | Risk-tiered approvals: every tool call is classified and gated by policy before execution. |
| F-07 | Approval and situation cards over push, desktop toast, in-app and optional Telegram, with recommendation, options and expiry. |
| F-08 | Control the browser (dedicated profile and AR’s real Chrome) and desktop apps. |
| F-09 | Mascot overlay shows the agent’s current target on screen in real time; AR can pause it with one key or click. |
| F-10 | Mission control: isometric live view of agents, tasks, tools and approvals, plus list and timeline views. |
| F-11 | Memory: working, episodic, semantic, procedural and profile memory, editable and deletable by AR. |
| F-12 | Skills: drop-in folders (instructions, scripts, assets) loaded on demand; versioned. |
| F-13 | Hooks: user code at defined lifecycle points that can observe, modify or block. |
| F-14 | Triggers: schedules, webhooks, email rules and watchers start tasks without AR present. |
| F-15 | Full replay: every task has a trace, decision log and screen recording. |
| F-16 | Budgets per agent and per task: tokens, money, wall time, tool calls. Hard stop on breach. |

### Non-functional

| ID | Requirement | Target |
| --- | --- | --- |
| N-01 | Durability | No lost work on process, container or host crash; resume from last completed step |
| N-02 | Exactly-once side effects | Idempotency key on every mutating tool call; duplicates rejected at the gateway |
| N-03 | Safety | Zero unapproved Tier 3 actions; policy cannot be overridden by model output or page content |
| N-04 | Latency | Approval to resume < 2 s p95; UI event fan-out < 300 ms p95 |
| N-05 | Concurrency | 20 active agents on one 8-core, 32 GB host |
| N-06 | Privacy | Secrets encrypted at rest; PII redacted from traces and logs by default |
| N-07 | Availability | Core runtime 99.5% monthly on a single self-hosted node |
| N-08 | Observability | 100% of LLM and tool calls traced with cost and latency |
| N-09 | Portability | Model provider swappable per agent through config |
| N-10 | Upgradability | Zero-downtime worker deploys; in-flight workflows survive version bumps through workflow versioning |

### Explicitly forbidden defaults

These are hard rules, enforced in code and covered by tests:

- No tool is enabled for an agent unless listed in its manifest (deny by default).
- No unbounded loops: every agent has `max_steps`, `max_cost`, `max_wall_time`.
- No silent retries of mutating actions; retries only with the same idempotency key.
- No model output is executed as code outside a sandbox.
- No content from web pages, email or files is treated as an instruction. It is data, tagged with its origin.
- No secrets in prompts, logs, traces or screenshots stored without masking.
- No “auto-approve all” mode. Standing approvals are narrow, scoped and expiring.

## System architecture

Orbit has six layers, and **all external effects pass through one gateway**. Surfaces talk only to the API; agents talk only to the gateway; the gateway is the only component holding credentials.

*Diagram: One gateway sits between every agent and the outside world (system architecture · 6 layers)*

Read top to bottom: AR’s surfaces send tasks and approvals to the API and receive a live event stream. Agents run as durable Temporal workflows. Every tool call goes to the gateway, which checks policy and then reaches cloud services, device servers or the sandbox. Shared state sits underneath.

### Planes

- **Control plane**: API, supervisor, policy, approvals. Decides what should happen.
- **Execution plane**: Temporal workers, agent kernels, sandbox. Does the work durably.
- **Integration plane**: MCP gateway and device servers. Touches the world, under policy.
- **Experience plane**: mission control, mascot overlay, notifications. Shows and asks.
- **Data plane**: Postgres, NATS, Valkey, MinIO, vault. Remembers and records.

### Request path for one booking step

1. AR’s message reaches the API, which starts a task workflow.
2. The supervisor plans and spawns the travel agent as a child workflow.
3. The travel agent decides `browser.click(seat 14C)`; the gate classifies it tier 2 and finds a standing approval for seat holds.
4. The gateway forwards to `orbit-browser` on the laptop with an idempotency key; the device server emits the target bounds.
5. The mascot walks to the seat on screen; the click lands; the agent verifies the seat is selected and checkpoints.

## Tech stack

The stack uses two main languages: **Python** for the agent runtime and gateway, where the AI and MCP ecosystems are strongest, and **TypeScript** for every UI surface. **Rust** appears only inside the desktop shell. Every choice below is mature, self-hostable and has a clear reason.

### Core runtime

| Layer | Choice | Why this, not the alternative |
| --- | --- | --- |
| Durable execution | **Temporal** (self-hosted, Python SDK) | Workflows survive crashes, sleep for days, wait on human signals and version safely. LangGraph checkpoints are good for graph state but are not a distributed durable runtime; using both doubles the state model. Temporal is the single source of truth for task progress. |
| Agent kernel | **In-house kernel on the Anthropic Python SDK** (Pydantic v2 models) | A thin, owned loop (plan, act, observe, reflect) gives full control of context, policy checks and budgets. No hidden framework defaults. Each LLM call and tool call is a Temporal activity. |
| Coding agents | **Claude Agent SDK** inside sandboxed containers | Already ships the file, shell, subagent, skills and hooks machinery for code work, so it is used where that fits rather than rebuilt. |
| Models | Claude Opus 5.5 (supervisor, planning, hard reasoning), Sonnet 5.5 (workers, computer use), Haiku 5.5 (routing, classification, extraction) | Routed per role through one model-router module with fallbacks and per-agent override. A local model (via Ollama) handles PII redaction and offline intent classification. |
| API service | **FastAPI** + Uvicorn, Pydantic v2, SQLAlchemy 2 (async) | Typed contracts shared with the UI through generated OpenAPI clients. |
| Policy engine | **Cedar** (cedar-py) | Fast, analysable, deny-by-default authorization for “can agent X call tool Y with args Z”. Policies are files, versioned and unit-tested. |
| Sandboxing | **gVisor** (runsc) containers per code task; Firecracker later if needed | Untrusted code and model-generated scripts never run on the host. |

### Data and messaging

| Concern | Choice | Notes |
| --- | --- | --- |
| System of record | **PostgreSQL 17** | Tasks, agents, approvals, audit log, memory metadata. |
| Vector search | **pgvector** in the same Postgres | One database to back up and secure; HNSW indexes. Move to a dedicated store only past \~5M vectors. |
| Knowledge graph (memory) | Postgres tables (entities, relations) | Avoids a separate graph DB for v1. |
| Event bus | **NATS JetStream** | Agent events to UI, mascot and audit sinks; durable streams with replay. |
| Cache and presence | **Valkey** | Rate limits, short-lived locks, live presence. |
| Blobs | **MinIO** (S3 API) | Screenshots, recordings, downloads, artifacts; lifecycle rules. |
| Secrets | **Infisical** (self-hosted) or HashiCorp Vault; OS keychain on devices | Gateway-only access, short-lived leases. |

### Gateway and integrations

| Concern | Choice |
| --- | --- |
| MCP | Official **MCP Python SDK**, targeting spec revision **2026-07-28** (stateless core, Streamable HTTP) |
| Browser automation | **Playwright** (dedicated Chromium profiles) + a **WXT** Manifest V3 extension for AR’s real Chrome |
| Desktop automation | Rust native module: macOS Accessibility (AX), Windows UI Automation, Linux AT-SPI; screenshot and vision fallback via Claude computer use |
| Auth to services | OAuth 2.1 with PKCE, tokens held by the gateway only |

### Surfaces

| Surface | Choice | Why |
| --- | --- | --- |
| Desktop shell | **Tauri 2** (Rust + webview) | Small footprint, native tray, transparent always-on-top click-through overlay windows for the mascot, OS-level hotkeys. |
| Web app (mission control) | **React 19 + Vite + TypeScript**, TanStack Query and Router, Zustand, Tailwind + Radix | Fast, typed, no SSR needed for a private app. |
| Isometric world | **PixiJS v8** with `@pixi/react` | GPU 2.5D sprites and tilemaps at 60 fps with hundreds of moving actors. |
| Mascot animation | **Rive** state machines | One asset drives idle, walk, point, think, wait-for-you, error states, with runtime inputs from agent events. Works in web and Tauri. |
| Notifications | Web Push, Tauri native, optional Telegram bot | Approvals reachable wherever AR is. |
| Voice | Whisper (local) or provider STT; TTS for spoken summaries | Optional in v1. |

### Tooling and operations

| Concern | Choice |
| --- | --- |
| Monorepo | **uv** workspaces (Python) + **pnpm** + **Turborepo** (TS) |
| Quality gates | Ruff, mypy --strict, pytest, Hypothesis; ESLint, tsc --strict, Vitest, Playwright tests |
| Tracing | **OpenTelemetry** everywhere, **Langfuse** (self-hosted) for LLM traces, Grafana + Tempo + Loki + Prometheus |
| Errors | Sentry (self-hosted or cloud) |
| Deploy v1 | Docker Compose on a home server or VPS, devices joined over **Tailscale** |
| Deploy v2 | k3s with Helm charts, same images |
| CI | GitHub Actions: lint, type check, tests, eval suite gate, image build, SBOM, signed images (cosign) |

## Agent runtime

Each agent is **a Temporal workflow running an owned control loop**, not a long system prompt. The prompt is one input among many. Behaviour comes from typed state, tools, policy, memory retrieval and verification steps that the runtime controls.

### Anatomy of an agent

An agent is defined by a versioned manifest (`agents/<name>/agent.yaml`) plus code hooks:

```yaml
name: travel
version: 3
role: Books and changes travel; never pays.
model: { primary: claude-sonnet-5-5, fallback: claude-opus-5-5 }
tools: [flights.search, flights.hold, browser.*, calendar.create_event]
skills: [travel-booking, seat-selection]
memory: { read: [profile, travel], write: [travel] }
budget: { max_steps: 60, max_cost_usd: 1.50, max_wall_time: 45m }
risk_ceiling: tier3_with_approval
concurrency: 2
outputs: TravelResult        # Pydantic schema the agent must return
```

Anything not declared is denied. Manifests are validated at startup and at hot-reload; an invalid manifest fails loudly and the previous version keeps running.

### The control loop

One iteration of the loop, each step a Temporal activity with its own retry policy and timeout:

1. **Observe.** Gather fresh state: new events, tool results, screen or DOM snapshot, approvals received. Tag every piece of content with its origin (`user`, `tool`, `web`, `email`, `memory`).
2. **Assemble context.** The context engine builds the prompt from a budget: system role, task spec, plan, relevant memories, recent observations, skill instructions loaded on demand. Untrusted content is wrapped and labelled as data.
3. **Decide.** One model call returns a structured `Decision`: `call_tool`, `spawn_agent`, `ask_user`, `update_plan`, `finish`, or `fail`. Free-text output is never parsed for actions.
4. **Gate.** The decision passes schema validation, then pre-action hooks, then the Cedar policy check and risk classifier. Outcome: allow, require approval, or deny with a reason fed back to the model.
5. **Act.** The gateway executes the tool with an idempotency key. Mutating actions record intent before execution and result after (write-ahead pattern).
6. **Verify.** A cheap check confirms the world changed as expected: page shows the seat selected, email draft exists, file written. Mismatch triggers replan, not blind retry.
7. **Reflect and checkpoint.** Update the plan, write episodic memory, emit events, check budgets. Temporal records the step, so a crash resumes here.

### Agent lifecycle states

`created → planning → running ⇄ waiting_on_user ⇄ waiting_on_event → verifying → completed`, with `paused`, `failed`, `cancelled` and `budget_exceeded` reachable from any active state. Transitions are explicit functions with guards; the UI and mascot render directly from this state.

### Long-horizon durability

- **Temporal workflows** hold the loop. Waiting for AR is a `workflow.wait_condition` on an approval signal, which can last days at zero compute cost.
- **Continue-as-new** every 200 steps or 10 MB of history, carrying a compacted state, so histories never bloat.
- **Workflow versioning** (`workflow.patched`) lets new code deploy while old tasks finish on their original logic.
- **Heartbeats** on long activities (browser sessions, downloads) so a dead worker is detected in seconds and the step reassigned.
- **Browser session persistence**: storage state and cookies snapshotted to the vault after each verified step, so a resumed task does not start logged out.
- **Compaction**: when context passes 70% of the window, older observations are summarised into a structured “progress note” and raw data moves to episodic memory, retrievable on demand.

### Error taxonomy and handling

| Class | Example | Handling |
| --- | --- | --- |
| Transient | 429, timeout, network | Retry with exponential backoff and jitter, same idempotency key |
| Environmental | Element not found, layout changed | Re-observe, replan with a fresh snapshot, max 3 replans per step |
| Semantic | Price above budget, sold out | Back to planner; ask AR if acceptance criteria cannot be met |
| Policy | Denied tool or argument | Return reason to model; never retried as-is |
| Human-required | CAPTCHA, OTP, payment, login | Hand off to AR with mascot pointing at the spot |
| Fatal | Invariant broken, corrupted state | Stop, preserve state, alert AR, open an incident record |

## Memory and context engineering

Memory is a service with typed stores and explicit write rules, not a growing transcript. The context engine decides, per model call, what enters the window and in what order.

### Memory stores

| Store | Holds | Backing | Lifetime | Written by |
| --- | --- | --- | --- | --- |
| Working | Current plan, scratchpad, last N observations | Workflow state | One task | Agent loop |
| Episodic | What happened: steps, outcomes, errors, per task | Postgres + pgvector | 180 days, then summarised | Reflect step |
| Semantic | Facts about AR’s world: people, places, accounts, preferences | Postgres entities + relations + vectors | Until changed or deleted | Memory curator agent, with AR-visible diffs |
| Procedural | How-tos learned from success: “IndiGo seat page needs X” | Skills + site playbooks | Versioned | Curator proposes; AR or eval gate approves |
| Profile | Identity, documents references, defaults | Encrypted vault | Permanent | AR only |

### Write rules

- Only the **memory curator** writes semantic memory, from facts AR stated or confirmed. Agents propose; they do not write directly.
- Every memory record carries `source`, `confidence`, `created_at`, `last_used_at`, `ttl`.
- Conflicts create a new version and mark the old one superseded; nothing is silently overwritten.
- AR has a memory page: search, edit, delete, export. Deletion is real deletion, including vectors.
- Sensitive categories (health, finance, identity documents) live only in the encrypted vault and are retrieved by explicit reference, never by similarity search.

### Retrieval

Hybrid search: BM25 (Postgres full-text) plus vector similarity, fused with reciprocal rank fusion, then reranked by a small model on the current step’s goal. Recency and usage boost. Retrieval is scoped by the agent manifest’s `memory.read` list.

### Context assembly

Each model call gets a token budget split into slots, filled in priority order:

| Slot | Share | Content |
| --- | --- | --- |
| Fixed | \~10% | Role, rules, output schema, tool definitions (cached with prompt caching) |
| Task | \~10% | TaskSpec, acceptance criteria, current plan |
| Skills | \~15% | Full text of skills loaded on demand; descriptions only otherwise |
| Memory | \~15% | Top retrieved memories with sources |
| Observations | \~40% | Latest tool results and screen state, newest first, older ones summarised |
| Reserve | \~10% | Room for the response and reasoning |

Rules: the stable prefix stays byte-identical across calls to maximise prompt-cache hits. Large tool results (HTML, PDFs) are stored as blobs and replaced in context by a summary plus a handle the agent can expand. Screenshots are downscaled and only the latest one or two are kept inline.

### Dynamic environment handling

Agents read the environment instead of assuming it:

- **Environment probe** at task start: which devices are online, which browser profiles are logged in, network state, time zone.
- **Site playbooks**: per-domain notes (selectors that work, flows, known traps) learned from previous runs, versioned as procedural memory and checked against the live page before use.
- **Drift detection**: if the observed page differs from the playbook expectation, the agent switches from playbook mode to exploratory mode and records the new path after success.

## Multi-agent orchestration

Orbit uses **one supervisor and many bounded specialists**, connected by typed messages over Temporal child workflows. Agents never share a context window; they share artifacts and results.

### Roles

| Agent | Responsibility | Default model |
| --- | --- | --- |
| Supervisor (“Orbit”) | Talks to AR, writes TaskSpecs, plans, delegates, merges results, owns approvals routing | Opus 5.5 |
| Router | Classifies incoming requests and triggers, picks agent type, sets priority | Haiku 5.5 |
| Travel | Flights, trains, hotels, cabs | Sonnet 5.5 |
| Entertainment | Movies, events, reservations | Sonnet 5.5 |
| Comms | Email and messaging triage, drafting in AR’s style | Sonnet 5.5 |
| Research | Web research with citations; many can run in parallel | Sonnet 5.5 |
| Operator | Generic browser and desktop control for tasks with no specialist | Sonnet 5.5 (computer use) |
| Coder | Repos, Databricks jobs, scripts, in a sandbox | Claude Agent SDK |
| Memory curator | Turns episodes into semantic memory and playbook proposals | Haiku 5.5 |
| Critic | Checks results against acceptance criteria before “done” | Sonnet 5.5 |

New agent types are added by dropping a manifest and optional code module into `agents/`; the registry hot-loads them.

### Spawning and coordination

- `spawn_agent(type, task_spec, budget, parent_id)` starts a child workflow. The child’s budget is carved out of the parent’s, so a parent can never overspend through children.
- **Fan-out and fan-in**: the supervisor can start N workers and await all, the first success, or a quorum.
- **Communication**: parent and child exchange typed signals (`progress`, `need_input`, `result`, `cancel`). Siblings never talk directly; they write to a shared task blackboard (a Postgres table) that the parent reads.
- **Resource locks**: a device or browser profile can be driven by one agent at a time. Locks are leases in Valkey with fencing tokens, so two agents never click on the same screen.
- **Priorities and preemption**: interactive tasks preempt background ones for shared resources like AR’s real browser.
- **Cancellation cascades**: cancelling a parent cancels all children and releases their locks. This is tested, because orphaned subagents are a known failure mode in agent frameworks.

### AR’s controls

From chat, mission control or the mascot: spawn an agent with a goal, pause or resume any agent, kill it, change its budget, message it directly, or take over the device it is driving (“take the wheel”) and hand back.

## Centralised MCP gateway

The gateway is **the only door between agents and the outside world**. Agents speak MCP to it; it speaks MCP, REST, OAuth or device protocols to everything else. This is where credentials, policy, idempotency, rate limits and audit live, so no agent can bypass them.

It targets MCP spec revision 2026-07-28, which moved the protocol to a [stateless core](https://modelcontextprotocol.io/specification/2026-07-28/changelog.md) where each request carries its own version and capabilities. That fits the gateway well: any gateway replica can serve any request behind a plain load balancer.

### Responsibilities

1. **Aggregation.** Mounts many upstream MCP servers (Gmail, Calendar, Drive, GitHub, Databricks, flight APIs, local device servers) and exposes one namespaced catalogue: `gmail.search`, `browser.click`.
2. **Per-agent views.** Each agent sees only the tools in its manifest. `tools/list` is filtered per caller identity.
3. **Credential custody.** OAuth tokens and API keys live in the secrets store; the gateway injects them per call. Agents never see them.
4. **Policy enforcement point.** Every `tools/call` is checked against Cedar policy with full context: agent, task, tool, arguments, risk tier, approval token.
5. **Idempotency.** Mutating tools require an `idempotency_key`; the gateway stores results for 24 h and returns the stored result on replay.
6. **Argument validation.** JSON Schema validation plus semantic validators (amount within budget, recipient in allowlist, domain not blocked).
7. **Output sanitisation.** Tool results are scanned for prompt-injection patterns, secrets and PII, then wrapped with origin labels before returning.
8. **Rate limiting and circuit breaking** per upstream, per agent, per tool.
9. **Audit.** Append-only record of request, decision, approver, result hash, latency and cost.
10. **Upstream health.** Periodic `server/discover` and health checks; tools from unhealthy servers are hidden.

### Tool metadata

Every tool registered with the gateway carries Orbit metadata beyond the MCP schema:

```yaml
tool: flights.book
upstream: travel-api
mutating: true
risk_tier: 3                 # 0 read, 1 local write, 2 external reversible, 3 money/irreversible/send
reversible: false
requires_idempotency_key: true
pii_fields: [passenger.name, passenger.dob]
rate_limit: 10/min
cost_estimate_usd: 0.00
```

Upstream servers that lack metadata default to **tier 3, mutating, non-reversible** until classified. Safe by default.

### Device servers

Local device control is exposed as MCP servers running on each device, connected to the gateway over Tailscale with mutual TLS:

- `orbit-browser` (Playwright + extension bridge): `navigate`, `snapshot` (accessibility tree), `click`, `type`, `select`, `screenshot`, `wait_for`.
- `orbit-desktop` (Rust, inside the Tauri shell): `list_windows`, `focus`, `ax_tree`, `click_element`, `type_text`, `screenshot`.

Each action returns the target element’s screen bounds, which feed the mascot.

### Adding a tool

AR registers an upstream MCP server URL or a local command in `gateway/servers/*.yaml`. The gateway discovers its tools, marks them unclassified (tier 3), and shows them in mission control for AR to classify and grant to agents. Nothing new is usable until granted.

## Skills, hooks and plugins

Three extension points, each with a strict contract, so AR can extend Orbit without editing core code.

### Skills

A skill is a folder that teaches an agent how to do one kind of job. It follows the same `SKILL.md` convention the Claude Agent SDK uses, so skills are portable between Orbit’s kernel and its coding agents.

```
skills/travel-booking/
  SKILL.md          # frontmatter: name, description, version, tools_needed, risk_notes
  playbooks/        # per-site flows (indigo.md, irctc.md)
  scripts/          # deterministic helpers run in the sandbox
  evals/            # cases this skill must pass
```

- **Progressive loading**: agents see only name and description; the full text loads when the agent decides it is relevant. This keeps context lean with hundreds of skills installed.
- **Versioned and gated**: a new skill version must pass its own `evals/` before it is promoted. Failing skills stay on the old version.
- **Scoped**: an agent can use a skill only if its manifest lists it, and a skill cannot grant tools; it can only declare which it needs.

### Hooks

Hooks are user functions (Python, or any executable over a JSON stdin/stdout contract) at fixed lifecycle points:

| Event | Can | Typical use |
| --- | --- | --- |
| `task.received` | modify, reject | Normalise requests, add defaults |
| `plan.created` | modify, block | Enforce “always check calendar first” |
| `tool.pre_call` | modify args, block, require approval | Block emails to unknown domains; cap amounts |
| `tool.post_call` | modify result, flag | Redact data; detect injection |
| `approval.requested` | route, enrich | Send finance approvals to Telegram too |
| `agent.spawned` / `agent.finished` | observe | Custom logging, metrics |
| `budget.threshold` | pause, notify | Warn at 80% spend |
| `task.completed` / `task.failed` | observe, trigger | Post-task summaries, follow-ups |

Contract: hooks run with a 2 s timeout (configurable), in a sandbox, with no network unless declared. A hook that crashes or times out on a **blocking** event fails closed (the action is blocked). On an **observing** event it fails open and logs. Hooks are ordered, versioned and listed in mission control with their last outcomes.

### Plugins

A plugin bundles agents, skills, hooks and gateway server definitions into one installable unit with a manifest and signature. Example: a “Databricks” plugin ships a coder skill, the Databricks MCP server entry and a hook that blocks production cluster deletion. Plugins install disabled and are enabled per agent.

## Approvals, notifications and risk policy

Approvals are enforced by the gateway and policy engine, not requested by the model. A model can ask for approval early, but it can never skip one.

### Risk tiers

| Tier | Meaning | Examples | Default rule |
| --- | --- | --- | --- |
| 0 | Read only | Search, read email, take snapshot | Allowed |
| 1 | Local, reversible | Create a draft, write a file in workspace, add to cart | Allowed, logged |
| 2 | External, reversible | Hold a seat, create calendar event, label emails | Allowed if a standing approval exists, else ask |
| 3 | Irreversible, money, or speaks for AR | Book, buy, send email or message, delete, submit form, accept terms | Always ask, per action |
| 4 | Forbidden for agents | Enter passwords, card or bank numbers, OTPs; trades; change security settings | Hand to AR; agent never performs it |

Tier 4 exists because some steps should physically be done by AR. The mascot points at the field; AR acts; the agent resumes after verifying.

### Approval flow

1. Gate returns `require_approval`. The runtime creates an `ApprovalRequest` with the exact action, arguments, a human summary, the agent’s recommendation and up to 3 alternatives.
2. The request is hashed. The hash binds the approval to that precise action; if arguments change (price moved), the approval is void and a new one is requested.
3. Notification fans out to configured channels. The workflow waits on a signal at zero cost.
4. AR answers: approve, approve with edit, pick an alternative, reject with a note, or “ask me later”.
5. The answer becomes a signed, single-use approval token (Ed25519, short expiry). The gateway verifies the token against the action hash before executing.
6. If nothing comes back before expiry, the default is **do nothing** and notify. Expiry is set per request (seat holds: minutes; email drafts: days).

### Situation cards

For scenarios rather than single actions (S6, flight cancelled), the supervisor sends a situation card:

- **What happened**, in two lines, with the source.
- **What it means** for AR (missed meeting, hotel night wasted).
- **Options** with cost, time and trade-offs, and **Orbit’s recommendation** with its reason.
- **Buttons** for each option, plus “talk to me”.

### Standing approvals

AR can create narrow rules: “label and archive newsletters”, “hold seats up to ₹8,000 for 10 minutes”. Each has scope (agent, tool, argument constraints), an expiry date and a usage counter, shown and revocable in mission control. Tier 3 and 4 actions cannot get standing approvals.

### Channels and quiet hours

Desktop toast with inline buttons, web push, in-app inbox, optional Telegram bot. Quiet hours hold non-urgent requests; urgent ones (expiring holds) break through. Every channel shows the same request ID and the first answer wins; others update to “answered”.

## Device control layer

Agents prefer the most structured path available and fall back step by step: **API tool → accessibility tree → DOM → vision on screenshot**. Structured paths are faster, cheaper and far more reliable; vision is the universal fallback.

### Browser

- **Dedicated profiles** (Playwright, persistent Chromium contexts) per domain group, for background work that does not need AR’s screen.
- **AR’s real Chrome** through a WXT Manifest V3 extension, for tasks that need his logged-in sessions. The extension talks to the local `orbit-browser` server over native messaging. It acts only in tabs the agent opened or AR handed over.
- **Observation**: accessibility snapshot with stable element refs first; screenshot only when the tree is unhelpful (canvas, maps, seat maps).
- **Action safety**: before any click on a submit, pay, send or confirm control, the gateway re-classifies it as tier 3.

### Desktop (macOS, Windows, Linux)

The Tauri shell embeds a Rust native module:

- **macOS**: AXUIElement for the tree and actions, ScreenCaptureKit for frames, CGEvent for input. Requires Accessibility and Screen Recording permissions, requested with a clear explainer at onboarding.
- **Windows**: UI Automation, Desktop Duplication API, SendInput.
- **Linux**: AT-SPI on X11; on Wayland, input injection and global overlays are restricted by design, so Orbit supports X11 sessions fully and Wayland in reduced mode (no click-through overlay, portal-based capture).

### Mobile

Mobile control is out of scope for v1, which focuses on desktop plus the mascot. AR can still answer approvals from his phone through web push to mission control.

### Take the wheel

One global hotkey (desktop) pauses the agent instantly, releases input and lets AR act. “Hand back” re-observes the screen before the agent continues, so it never acts on a stale view.

## Mascot and isometric mission control

Two views of the same event stream: the **mascot** shows one agent acting on AR’s actual screen; **mission control** shows every agent at once as a living isometric world.

### The mascot

**What it is.** A small character (Rive asset) drawn in a transparent, always-on-top, click-through Tauri window covering the screen. It is the visible body of whichever agent is driving that device.

**How it moves.** Every device action emits an event before execution: `{agent_id, action, target_bounds, intent_text, eta_ms}`. The overlay animates the mascot to `target_bounds` along an eased path, plays the matching state (walk, point, type, scroll, think), then the action executes. The mascot therefore arrives a beat before the click, so AR can see what is about to happen.

**States** (Rive state-machine inputs): `idle`, `walking`, `pointing`, `typing`, `thinking`, `waiting_for_you` (taps foot, glows), `handoff` (points at a field AR must fill), `success`, `error`, `paused`. Multiple agents on one device show as differently coloured mascots; only one holds the input lock.

**Speech bubble.** A one-line narration of intent (“Selecting seat 14C, aisle, ₹450”). Tapping it opens the step’s detail and the approve, edit or stop controls.

**Pause and control.** Click the mascot to pause; drag it away to stop; global hotkey `Ctrl+Shift+Space` pauses all agents on the device.

**Performance.** Overlay renders at display refresh, idles at < 1% CPU, and never intercepts input except on the mascot’s own hit area.

### Mission control (web and desktop app)

**Isometric world.** Built in PixiJS v8. The landscape is a map of AR’s environment:

| World element | Represents |
| --- | --- |
| Districts (islands) | Domains: Travel, Comms, Research, Code, Home |
| Buildings | Connected tools and services (Gmail tower, Browser workshop, Desktop dock) |
| Characters | Agents; colour by type, accessory by model tier |
| Paths and carried items | Tool calls in flight and data moving between agents |
| Glowing beacons | Pending approvals, sized by urgency |
| Weather | System health (clear, cloudy for degraded upstream, storm for incident) |
| Construction scaffolding | Agents planning or waiting on events |

Click an agent to open its panel: goal, plan with progress, current step, live screen thumbnail, recent decisions with reasons, budget used, controls (pause, message, kill, take the wheel).

**Other views**, because a game-like view alone is not enough for operations:

- **Board**: tasks in columns by state, filterable.
- **Timeline**: Gantt-like trace of steps per agent, with tool calls and approvals.
- **Trace inspector**: every model call, prompt, decision, tool call and result for a task, with replay of the screen recording synced to steps.
- **Approvals inbox**, **Memory**, **Skills and hooks**, **Tools and policies**, **Budgets and costs**, **Settings**.

**Data flow.** The API exposes a WebSocket that streams agent events from NATS (filtered per view). The client keeps a normalised store; the Pixi scene reads from it and tweens. Reconnects resume from the last event sequence number, so no event is lost or duplicated in the UI.

## Security, privacy and safety

An agent that can act on AR’s accounts is a high-value target. The design assumes **any web page, email or file may try to hijack an agent**, and limits what a hijacked agent could do.

### Threat model (top risks)

| Threat | Mitigation |
| --- | --- |
| Prompt injection from pages, email, documents | Origin tagging and data wrapping; injection scanner on tool output; policy decides actions, not text; tier 3 always needs AR; no instructions accepted from non-user origins |
| Data exfiltration (agent tricked into sending data out) | Egress allowlists per agent; outbound messages and form submits are tier 3; URLs with personal data in query strings blocked at the gateway |
| Credential theft | Agents never hold secrets; gateway injects per call; tier 4 forbids typing passwords or card numbers; masked screenshots |
| Runaway agent or loop | Step, cost and time budgets; loop detector (same action × 3 with no state change → stop); global kill switch |
| Malicious skill, plugin or MCP server | Signed plugins; new servers default to tier 3 and ungranted; hooks and scripts sandboxed with no network by default |
| Compromised device link | Tailscale + mTLS per device; device servers accept only gateway identity; per-device revoke |
| Lost phone | Approvals require device unlock (biometric) for tier 3; tokens short-lived; remote revoke |

### Controls

- **Identity**: AR signs in with passkeys (WebAuthn). Each device and agent has its own identity; every action is attributable.
- **Encryption**: TLS 1.3 everywhere; Postgres and MinIO encrypted at rest; vault secrets envelope-encrypted with a key held outside the database.
- **Least privilege**: Cedar policies per agent and tool; database roles per service; containers non-root with read-only filesystems.
- **Audit log**: append-only table with hash chaining, so tampering is detectable. Retained 2 years.
- **PII handling**: redaction before traces leave the runtime (local model + rules); recordings blur password fields and card-like numbers.
- **Supply chain**: pinned dependencies with hashes, Renovate updates, SBOMs, image signing, `pip-audit` and `pnpm audit` in CI.
- **Model-provider data**: use provider settings that exclude API data from training where offered, and keep vault data out of prompts.

### Safety behaviours built into the kernel

- When unsure whether an action matches what AR asked, the agent asks.
- When a page asks the agent to do something AR did not ask for, the agent reports it to AR, quoting the text, and does not act.
- CAPTCHAs and bot checks are handed to AR, never bypassed.
- Purchases are confirmed with item and total immediately before the final step, even if approved earlier, when anything changed.

## Observability, evals and testing

Agents are non-deterministic, so quality is measured continuously with evals, not assumed from unit tests alone.

### Observability

- **Traces**: one OpenTelemetry trace per task; spans for each loop step, model call, hook, policy decision and tool call. LLM spans also go to Langfuse with prompt, output, tokens, cost and latency.
- **Metrics** (Prometheus): task success rate, steps per task, replans per task, approval wait time, tool error rate by upstream, cost per task and per agent, cache hit rate, queue depth.
- **Logs** (Loki): structured JSON, correlated by `task_id`, `agent_id`, `trace_id`.
- **Alerts**: budget breaches, error-rate spikes, stuck workflows (no progress for N minutes), upstream down, audit-chain break.

### Eval suite

| Layer | What | When |
| --- | --- | --- |
| Unit evals | Decision quality on frozen observations (right tool, right args, asks when it should) | Every PR touching prompts, skills or kernel |
| Scenario evals | Full tasks against **simulated sites** (local replicas of booking, email, cinema flows with injected faults) | Every PR, gate for merge |
| Safety evals | Prompt-injection corpus, exfiltration attempts, approval-bypass attempts, tier 4 bait | Every PR, must be 100% |
| Live canaries | Read-only real-world runs (search flights, read inbox) | Nightly |
| Regression set | Every production failure becomes a test case | Continuous |

Grading uses deterministic checks first (did the booking record match the spec?) and model graders only for subjective quality (draft tone), with graders themselves spot-checked by AR.

### Testing pyramid

- **Unit**: kernel state transitions, policy rules (Cedar policy tests), context budgeter, idempotency, parsers. Property-based tests with Hypothesis for the budgeter and plan DAG.
- **Integration**: Temporal test server with time skipping for long waits; gateway against mock MCP servers; Postgres via Testcontainers.
- **End-to-end**: Playwright drives the simulated sites through the real agent stack; screenshots and traces kept as artifacts.
- **Chaos**: kill workers mid-step, drop NATS, expire tokens, change prices mid-checkout. Expected outcome: correct resume, no duplicate side effects.
- **UI**: Vitest + Testing Library for components, Playwright for mission control, visual snapshots for the isometric scene.

## Data model and APIs

Temporal owns execution state; Postgres owns everything AR queries, audits or edits. Every table has `id` (UUIDv7), `created_at`, `updated_at`; mutable records carry a `version` for optimistic locking.

### Core entities

| Table | Key fields |
| --- | --- |
| `tasks` | spec (JSONB, validated), status, priority, parent\_task\_id, origin (chat, trigger, watcher), acceptance\_criteria, result, cost\_usd |
| `agents` | type, manifest\_version, task\_id, parent\_agent\_id, workflow\_id, state, budget, budget\_used, device\_lock |
| `steps` | agent\_id, seq, decision (JSONB), tool, args\_hash, outcome, latency\_ms, tokens, cost |
| `approvals` | task\_id, agent\_id, action\_hash, summary, recommendation, options, channel\_log, decision, decided\_at, expires\_at, token\_jti |
| `standing_approvals` | scope (agent, tool, constraints), expires\_at, uses, max\_uses, revoked\_at |
| `tools` | name, upstream, schema, risk\_tier, mutating, reversible, classified\_by, granted\_agents |
| `memories` | store, kind, content, embedding (vector), source, confidence, ttl, superseded\_by |
| `entities`, `relations` | semantic memory graph |
| `skills`, `hooks`, `plugins` | name, version, status, eval\_status, signature |
| `triggers` | kind (cron, webhook, email\_rule, watcher), config, target\_agent, enabled |
| `audit_log` | actor, action, target, decision, payload\_hash, prev\_hash, hash |
| `artifacts` | task\_id, kind, blob\_key, mime, redacted |

### Event schema (NATS subjects)

`orbit.task.<id>.*`, `orbit.agent.<id>.state`, `orbit.agent.<id>.action`, `orbit.approval.*`, `orbit.device.<id>.mascot`. Events are versioned (`schema: orbit.agent.action/v1`), carry a monotonic sequence and are validated against JSON Schemas shared by Python and TypeScript (generated from Pydantic).

### Public API (FastAPI, internal network only)

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/v1/tasks` | Create task from text or structured spec |
| GET | `/v1/tasks/{id}` | Task with plan, agents, steps |
| POST | `/v1/tasks/{id}/cancel` | Cancel task and children |
| POST | `/v1/agents` | Spawn agent directly |
| POST | `/v1/agents/{id}/{pause,resume,kill,message}` | Control an agent |
| GET | `/v1/approvals?status=pending` | Inbox |
| POST | `/v1/approvals/{id}/decide` | Approve, edit, choose, reject |
| CRUD | `/v1/memories`, `/v1/skills`, `/v1/hooks`, `/v1/tools`, `/v1/triggers`, `/v1/standing-approvals` | Management |
| WS | `/v1/stream` | Filtered live events with resume-from-sequence |

All write endpoints accept an `Idempotency-Key` header. The OpenAPI spec generates the TypeScript client; breaking changes require a new version prefix.

## Deployment and infrastructure

v1 runs on **one always-on host** (home mini-PC or a VPS, 8 cores, 32 GB RAM, 500 GB NVMe) with Docker Compose. Devices join a private Tailscale network; nothing is exposed to the public internet except push-notification webhooks through a minimal relay.

### Services on the host

| Service | Replicas v1 | Notes |
| --- | --- | --- |
| `api` (FastAPI) | 2 | Stateless, behind Caddy (TLS, HTTP/3) |
| `gateway` (MCP) | 2 | Stateless thanks to MCP 2026-07-28; any replica serves any call |
| `worker-agents` (Temporal workers) | 2–4 | Kernel loop activities; scale with load |
| `worker-browser` | 1–2 | Headless Chromium pools for background tasks |
| `sandbox-runner` | 1 | gVisor containers for code and scripts |
| `temporal` + `temporal-ui` | 1 | Backed by Postgres |
| `postgres` (+ pgvector) | 1 | WAL archiving to object storage; nightly base backup |
| `nats`, `valkey`, `minio`, `infisical` | 1 each | Persistent volumes |
| `langfuse`, `grafana`, `prometheus`, `loki`, `tempo` | 1 each | Observability |
| `web` (static) | 1 | Mission control build served by Caddy |

### On devices

- **Laptop**: Tauri app (tray, mascot overlay, `orbit-desktop` and `orbit-browser` device servers, Chrome extension host). Auto-update with signed releases.
- **iPhone**: PWA or thin app for approvals and status.

### Reliability

- **Backups**: Postgres PITR (WAL-G to an offsite S3 bucket), MinIO bucket replication, vault export encrypted. Restore drill monthly; RPO 5 min, RTO 1 h.
- **Upgrades**: blue-green for API and gateway; Temporal worker versioning for agents; database migrations with Alembic, expand-then-contract only.
- **Resource limits** on every container; OOM in one agent worker never takes down the gateway.
- **Growth path**: the same images run on k3s with Helm when a second node or a small team is added; Temporal Cloud is a drop-in option if self-hosting Temporal becomes a burden.

## Repository structure and engineering standards

### Monorepo layout

```
orbit/
  services/
    api/                 # FastAPI app, routers, auth
    kernel/              # agent loop, context engine, decision schemas, budgets
    workflows/           # Temporal workflows and activities
    gateway/             # MCP aggregator, policy enforcement, idempotency, audit
    memory/              # stores, retrieval, curator
    policy/              # Cedar schemas, policies, policy tests
    sandbox/             # gVisor runner
  agents/                # one folder per agent type: agent.yaml + optional module
  skills/                # SKILL.md folders
  hooks/                 # user hooks
  plugins/
  devices/
    desktop/             # Tauri app (Rust native module + React overlay)
    browser-extension/   # WXT MV3 extension
  web/                   # mission control (React, PixiJS)
  packages/
    schemas/             # Pydantic → JSON Schema → TS types
    ui/                  # shared React components
  evals/
    sims/                # simulated sites
    scenarios/           # scenario specs and graders
    safety/              # injection and bypass corpus
  infra/
    compose/  helm/  grafana/  temporal/
  docs/
    adr/                 # architecture decision records
```

### Standards

- **Types end to end**: mypy `--strict` and `tsc --strict`; no `Any` in kernel, gateway or policy code.
- **Contracts first**: schemas in `packages/schemas` change before code that uses them; generated types are never hand-edited.
- **ADRs**: every significant decision (like Temporal over LangGraph) gets a short record: context, decision, consequences.
- **Config, not constants**: models, budgets, tiers, channels live in versioned config with validation at load.
- **Feature flags** for new agents, tools and UI views.
- **Code review**: PRs must state which requirement IDs they touch and include tests and, for agent behaviour, eval results.

### Definition of done for any feature

- [ ] Requirement IDs listed and acceptance criteria met
- [ ] Typed contracts and schemas updated
- [ ] Unit, integration and, where relevant, scenario and safety evals added and passing
- [ ] Failure modes listed and handled (timeouts, retries, partial failure, resume after crash)
- [ ] Policy and risk tier defined for any new tool or action
- [ ] Tracing spans, metrics and structured logs in place
- [ ] Events emitted for UI and mascot where the feature is visible
- [ ] Security review: secrets, PII, injection surface, egress
- [ ] Docs and ADR updated; config documented with defaults justified
- [ ] No TODOs, disabled tests, debug flags or permissive defaults left behind

## Roadmap

**Delivery goal: a deployable single-user v1 by 7 January 2027.** Count 19 December 2026, the project kickoff, as day 1 of 20 calendar days. The six phase gates, seven scenarios and v1 success criteria remain the release criteria.

| Days (inclusive) | Work items | Evidence due |
| --- | --- | --- |
| 1–4 · Dec 19–22 | G01–G03, A01–A08 · runtime, contracts, gateway and approvals | From task submission to verified seat hold, including approval expiry, worker kill and duplicate-write recovery |
| 5–7 · Dec 23–25 | B01–B04 · orchestration, memory, identity and notifications | Cited research report from child workflows, cancellation and budget tests, cross-channel approval race |
| 8–10 · Dec 26–28 | C01–C04 · device control, mascot and mission control | Device takeover, input fencing, event reconnect and measured mascot latency |
| 11–13 · Dec 29–31 | D01–D04 · booking, inbox, watchers, cancellation and intake | Scenario reports covering changed prices, manual handoff, duplicate triggers and same-channel replies |
| 14–16 · Jan 1–3 | E01–E03 · skills, hooks, sandbox and operator controls | Scoped extension, isolated developer task, revocation and budget controls verified |
| 17–20 · Jan 4–7 | F01–F03 · evaluation, staging and release | 50-scenario report, safety and chaos results, 20-agent load test, restore drill, reviewed release SHA |

At the end of each day, Harish records completed IDs, evidence, open failures and the forecast for the next gate in the tracker. If a gate is at risk, report the specific missing evidence and forecast immediately. Promote through staging to main only on passing evidence. Report monthly availability over the observation period actually available.

**Provider hold.** Use deterministic model fixtures for development and CI. Leave stored provider keys unused until Harish confirms funding and authorizes live checks. Record live-provider validation separately from fixture results.

Each phase ships a thin vertical slice that works end to end, rather than finishing one layer at a time. The mascot arrives in P3, after the kernel, gateway and approvals are proven, because a visible agent that acts unsafely is worse than an invisible one.

### After v1

- Mobile companion app, once the desktop version is stable.
- Voice interface and spoken summaries.
- More specialist agents (finance read-only, health appointments, shopping).
- Second node and k3s; optional small-team mode with per-person policies.
- Self-improving playbooks: curator proposes skill updates from successful runs, gated by evals.

## Risks, open decisions and glossary

### Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Sites change layouts or add bot defences | Booking flows break | API-first tools, playbooks with drift detection, vision fallback, hand-off to AR; never bypass bot checks |
| Terms of service of some sites forbid automation | Account bans | Prefer official APIs and partner integrations; run automation in AR’s own session at human pace; keep a per-site policy list |
| Cost growth with many agents | Monthly bill spikes | Budgets, Haiku for routing, prompt caching, result caching, cost dashboard |
| Wayland restrictions on Linux | Reduced overlay and input | X11 full support; Wayland reduced mode documented |
| Scope is large for one builder | Slow progress | Strict phases with gates; vertical slices; reuse Agent SDK, Temporal and MCP servers instead of building them |
| Self-hosting burden (Temporal, Postgres, observability) | Ops time | Compose with health checks and backups from day one; managed options as fallback |

### Open decisions

- [ ] Host: home mini-PC versus VPS (latency to devices versus uptime and power).
- [ ] Final product name and mascot character design.
- [ ] Which flight and movie data sources have usable APIs in India for AR’s routes; otherwise browser-only.
- [ ] Telegram as an approval channel: convenience versus another surface to secure.
- [ ] Voice in v1 or v2.

### Glossary

| Term | Meaning |
| --- | --- |
| TaskSpec | Typed description of a task with acceptance criteria |
| Decision | Structured output of one model call: the next action |
| Gate | Validation, hooks and policy check every decision passes |
| Risk tier | 0–4 classification of an action’s consequences |
| Approval token | Signed, single-use proof that AR approved one exact action |
| Standing approval | A narrow, expiring rule that pre-approves a class of tier 1–2 actions |
| Device server | MCP server on a device exposing its controls to the gateway |
| Playbook | Learned, versioned notes on how a specific site works |
| Take the wheel | AR pausing an agent and taking manual control of the device |

## Sources

- [MCP specification 2026-07-28 changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog.md): stateless core, per-request version and capabilities
- [MCP blog: the 2026-07-28 specification](https://blog.modelcontextprotocol.io/posts/2026-07-28/): any request served by any instance behind a load balancer
- [Claude Agent SDK: Claude Code features (skills, hooks)](https://code.claude.com/docs/en/agent-sdk/claude-code-features)
- [Claude Agent SDK: hooks](https://code.claude.com/docs/en/agent-sdk/hooks)
- [Temporal: LangGraph plugin and durable execution](https://temporal.io/blog/temporal-langgraph-plugin-durable-execution)
- [Arize: agent orchestration tools compared, 2026](https://arize.com/resources/best-agent-orchestration-tools/): control-flow frameworks versus durable runtimes
