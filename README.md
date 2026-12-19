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

The promotion-source workflow checks PR direction and repository identity. GitHub returned HTTP 403 for branch protection on this private repository under its current plan. Until the owner enables protection, direct pushes and merges with failed checks remain technically possible. Task G02 tracks requiring PRs, the promotion check, stale-review dismissal and enforcement for administrators. Confirm a reviewer is available for mandatory peer approval. The owner chooses any change to billing or visibility.

## Definition of done

Use the feature checklist in the specification. A PR identifies task and requirement IDs, records verification of failure paths, and links the evidence needed for its phase gate. Keep credentials, private screenshots and personal task payloads out of review artifacts.
