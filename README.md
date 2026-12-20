# PersoT · Orbit

A self-hosted personal agent for one operator. The supervisor turns requests into typed tasks. Temporal owns execution progress. A single gateway checks permissions, budgets and approvals before tools can act. The desktop mascot and mission control show what the same agents are doing.

## Start here

- [Product and engineering specification](docs/Personal%20multi-agent%20system%20end-to-end%20project%20document.md)
- [Delivery tracker](docs/Delivery.xlsx) · editable work items, phase gates, requirement coverage and decision log
- Open the Tasks sheet and filter by status or phase. Start with A01. At pickup, enter the owner and select In-Progress. At review, record the PR and test evidence. Select Completed once the acceptance check passes and the work lands in its target branch. For outstanding work, put the follow-up ID in Comments. A failed acceptance check keeps the task In-Progress. Coordinate workbook edits through one branch at a time because Git cannot merge individual Excel cells.

## First delivery window

The specification estimates six phases over about 28 weeks for one builder. The following 22 working days are a proposed first iteration. Re-estimate after measuring the first gate. A failed gate extends the window.

| Days | Deliverable | Review evidence |
| --- | --- | --- |
| 1–3 | Resolve runtime compatibility, bootstrap development and CI, agree on contracts | Locked dependencies, clean checkout test, sample task and decision fixtures |
| 4–7 | Start a typed task through the API and run a bounded workflow | Task ID and trace, invalid request rejected, worker restart test |
| 8–12 | Route a simulated seat hold through the policy gateway | Denial for missing grant, human approval for external hold, same-key replay |
| 13–16 | Bind and expire approvals, reconcile uncertain outcomes | Changed args, late approval, duplicate delivery and post-effect crash tests |
| 17–19 | Assemble replay, redaction and the first scenario eval | One trace from request to verified hold, scrubbed artifacts, failure fixtures |
| 20–22 | Exercise the slice in staging and review outstanding work | Integration and chaos reports, evidence links, revised estimate for P2 |

## Branches and release reviews

Start each feature or agent branch at current testing. Open its PR against testing. Promote testing to staging by reviewed PR, run integration, orchestration and scenario evaluations on the candidate SHA, then promote staging to main by reviewed PR with deploy and rollback evidence. Resolve release defects through testing and promote again. Use merge commits for promotions so the branches retain common history.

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
