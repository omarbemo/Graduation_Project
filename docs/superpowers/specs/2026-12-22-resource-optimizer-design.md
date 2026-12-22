# Design: resource optimizer workflow

Date: 2026-12-22. Status: approved 2026-12-22, with the build order below.
Readers: the AI team (two people), and whoever builds it.

## Intent

The backend team sends us Azure resources with their metrics and cost. For each resource we want one clear answer: keep it, change its settings, or move it between a server and a serverless service. The answer must rest on Microsoft's own guidance, not on the model's memory and not on savings alone. The result is a PDF that a person can read and trust.

Today the parts exist but are not connected:

- `resource_locator/` finds the files behind a resource.
- `Mini-RAG/` searches documents and code.
- The `Lnagraph` branch prices a VM resize and draws a PDF, but a person types in the new size.

This project joins them into one workflow and adds the missing part, the decision.

## Goals

1. One command takes the backend's data and produces one PDF and one JSON result.
2. Every decision to change something quotes the Azure documents, and code checks that the quotes are real.
3. All four changes are covered: modify a VM, move a VM to Azure Functions, modify a Function app, move a Function app to a VM.
4. A move is reported as confirmed only after the code was checked. Otherwise the report says the code was not checked.
5. A later step that edits the code and the Azure resource can be added without redesigning the workflow.

## Non-goals (this version)

- Editing code, or changing anything in Azure. The PDF always says "proposed".
- Other services. App Service and Container Apps come next, one type at a time.
- An HTTP endpoint for the backend. We define the JSON format now and add the endpoint once both teams agree on it. A run takes minutes, so it will need a background job, not a simple request.
- Reservations, savings plans, Spot VMs and on/off schedules.

## Anti-goals (failure even if it runs)

- The model recommends a change without real support in the documents.
- A cost or CPU number in the report comes from the model instead of from code.
- Too little data still produces a confident recommendation.
- One failing resource stops the whole run.
- Secrets or subscription IDs reach the model.

## Build order

Each step works on its own and is measured before the next one starts. Each gets its own plan.

1. **VMs only, from input to PDF,** with no extra model questions (approach 1 below). Includes the example set and the count of correct decisions.
2. **Extra questions** (approach 3). Kept only if the count improves.
3. **Moves and Function apps:** VM to Functions with the code check, then Function app changes and moves back to a VM.

## Approaches considered

1. **Fixed steps.** Calculate, search, then one model call. Simplest and fastest, but the model cannot ask for anything more.
2. **Free agent.** The model picks its own tools. Most flexible, but it can skip the documents, and two runs can differ.
3. **Fixed steps, then a few extra questions (chosen by the owner).** Calculation and document search always run. The model then sees both and may calculate or search again, up to 5 times, before it decides. It costs a little more to build and test than option 1, but it guarantees the documents are used and still allows follow-up questions.

## Workflow

One LangGraph graph handles one resource. A plain loop runs it for each resource, one at a time, and then one report covers them all.

```
START
  │
check_data ── too little data ──────────────────────────────► result
  │
calculate_options      code: possible options, cost, expected load
  │
search_documents       Mini-RAG: 15 passages found, best 8 kept
  │
decide ⇄ calculate / search again (at most 5)
  │
check_decision ── invalid: tell the model why, at most 2 retries ── still invalid ─► result (needs a person)
  │
  ├─ keep ──────────────────────────────────────────────────► result
  ├─ modify ──► locate_files ───────────────────────────────► result
  └─ migrate ─► locate_files ─► check_code
                                  ├─ possible, or unknown ──► result
                                  └─ blocked: remove the move options, go back to decide (once)
```

The loop back from `check_code` ends by design: with the move options gone, the second decision can only be keep or modify.

### Outcomes

| Outcome | Meaning |
|---|---|
| `keep` | The resource is right as it is. |
| `modify` | Same service, new size or settings. |
| `migrate` | Move between VM and Functions. |
| `insufficient_data` | Set by code. The report lists what is missing. |
| `needs_review` | The model failed or never gave a valid answer. A person must look. |

## Input

One JSON file. It keeps the format the backend already uses for resources and metrics and adds the fields marked "new".

- `resources[]`: the current fields (`id`, `azureResourceId`, `name`, `type`, `kind`, `category`, `region`, `resourceGroup`, `sku`, `vmSize`, `tags`, `properties`). New and optional: `repoPath` (a local checkout) and `userFacing` (true or false).
- `metrics[]`: the current format (`window.from`, `window.to`, and `statistics` with `avg`, `min`, `max`, `p95`). New: `p99`.
- `costs[]` (new): `azureResourceId`, `monthlyCost`, `currency`.

What each type needs, over at least 7 days:

| Type | Required | Used if present |
|---|---|---|
| VM | CPU p95, memory p99 | outbound network p95 |
| Function app | number of executions, execution units | memory |

Statistics are per time sample. For a Function app, the total is `avg × sampleCount`, and the p95 sample gives the busy load. A Flex Consumption app also needs its instance memory size in `properties`. Azure reports *available* memory (`Available Memory Percentage` or `Available Memory Bytes`), so the busiest moment is its lowest value: used = 100 minus the p1 of available memory, or minus the minimum when p1 is missing. Bytes are converted using the VM size table.

Seven days is Azure Advisor's default window. Missing required data gives `insufficient_data`, and the model is not called. If network data is missing, the report says the network was not checked. If the cost is missing, the public list price for 730 hours is used and labelled as such.

## The calculator

A calculator that supports the decision. It never makes the decision.

It produces a list of **options**, each with an ID, the action, the target, the monthly cost (a low and a high figure when it is an estimate), the saving, the expected load, whether it fits the limits, and the assumptions used.

| Current | Options |
|---|---|
| VM | keep; nearby sizes, smaller and larger; Functions Flex Consumption |
| Function app | keep; the other instance memory sizes (512, 2,048 or 4,096 MB); the cheapest VM sizes that can carry the load |

Rules:

- **Prices** come from the Azure Retail Prices API, using the friend's existing code. It was checked on 2026-12-22 for three VM sizes and both Functions plans in two regions.
- **VM sizes:** that API does not give vCPU, memory or network limits. A small table of common sizes is committed as data. A size that is not in the table is reported as unsupported, never guessed.
- **Function app to VM:** the busy load is converted to CPU and memory with Microsoft's Flex figures (512 MB = 0.25 core, 2,048 MB = 1 core), then checked against the limits below.
- **VM to Functions** has no load limit to check in numbers. Whether it fits is settled by the code check.
- **Classic Consumption apps** have no memory setting to change, so their options are keep and move to a VM.
- **A change can cost more.** An overloaded VM may need a larger size. The saving is then negative and is shown as an extra cost.
- **Limits for a VM after a change,** from Azure Advisor's resize rules:

  | | CPU p95 and network p95 | Memory p99 |
  |---|---|---|
  | User-facing | 40% or lower | 60% or lower |
  | Not user-facing | 80% or lower | 80% or lower |

  These limits apply to anything the change makes smaller. CPU, memory or network that stays the same or grows only has to stay at 80% or lower. Otherwise a normal VM at 50% CPU could never switch to a cheaper size with the same capacity.

  Larger sizes are offered only when the VM is under pressure now: CPU p95 or memory p99 above 80%.

  When `userFacing` is not given, the stricter row applies and the report says so.
- **Estimates are ranges.** VM to Functions is estimated from CPU, so the high cost is the headline figure. A smaller Function memory size also has less CPU, so runs may take longer; that is a range too.
- **Temporary disk:** a Windows VM can only be resized between sizes that both have, or both lack, a local temporary disk. Linux has no such limit, but the report mentions the difference.
- Only compute is priced. Disks, IP addresses, storage, monitoring and migration work are listed as "not included".

### What happens to the friend's code

- **Keep:** live price lookup with paging and retry, free monthly grants, Functions pricing, the CPU-based estimate, the PDF style, and the check that the report's totals agree.
- **Replace:** the fixed price table, the typed-in size, the single-file keyword search, the sample guidance file, and the committed output files.
- **Add:** Functions to VM, Function memory changes, and several options per resource.

The `Lnagraph` branch is merged first and its files are moved afterwards, so its author stays in the history. The root README keeps the project introduction.

## The documents

A small chosen list, not all of Azure's documentation. Too many loosely related passages make the decision worse.

| Document | Used for |
|---|---|
| Well-Architected guide: Virtual Machines | VM |
| Azure Advisor: resize and shut down rules | VM |
| Well-Architected guide: Azure Functions | Functions |
| Functions plans, scaling and limits | Functions, moves |
| Flex Consumption plan | Functions, moves |
| Functions consumption costs | Functions, moves |
| Functions best practices | Functions, moves |
| Choose an Azure compute service | moves |
| Well-Architected: optimizing component costs | all |

- **List in git, pages not in git.** One file holds each page's ID, address and the types it applies to. A command downloads the pages. Microsoft Learn returns clean Markdown for these pages, including the date each was last updated.
- **No price or size tables.** Those are data, and the calculator owns them.
- **Splitting:** Mini-RAG gets a document index next to its code index. It splits by heading, keeps the heading path with each passage, repeats the table header when a table is split, and never cuts text off. The code index stays as it is, because its 40-line pieces separate tables from their headings.
- **Search:** same method as today (meaning plus keywords, then the reranker). It searches only documents for this resource type, runs one query per kind of action being considered, finds 15 passages and keeps the best 8. Both numbers are settings.
- **Everything runs locally.** Only the chosen passages go to the model.

## The decision

The model receives the resource summary, the options and the 8 passages. It may ask for up to 5 more calculations or searches. It then returns the outcome, the chosen option's ID, its reasons, and the risks. Each reason carries a passage ID and an exact quote.

Code rejects the answer unless:

1. The option exists, matches the outcome, and fits the limits. `keep` is always allowed.
2. There is at least one reason, also for `keep`, and each quote appears in a passage given to the model in this run.
3. For a change, at least one quote comes from a document for this resource type or this move.
4. Every number in the model's own text also appears in what it was given.

If the documents argue against a cheaper option, the documents win. This is an instruction to the model; code can check that a quote is real, but not that it was understood correctly. That is why the quotes are printed in the report for a person to read.

All figures in the report come from the calculator, never from the model's text.

## The code check for a move

The locator finds the files, then the model reads them and looks for blockers. It returns `possible`, `blocked` or `unknown`. Each blocker names a file and line that was actually read.

- **To Functions:** databases or other installed servers, data kept on the local disk, an HTTP request that can take over 230 seconds, constant background work, operating system or driver needs.
- **To a VM:** triggers and bindings that only the Functions runtime provides, and heavy reliance on automatic scaling.

With no `repoPath`, when no files are found, or when the model fails here, the result is `unknown`. The report then says "possible move, code not checked".

## The report

One PDF. The JSON result holds the same data. The figures below are only a sample.

```
AZURE COST REVIEW
3 resources reviewed · 1 change · 1 keep · 1 not enough data
Estimated saving: $70.08 a month

web-vm-01                                             MODIFY
Standard_D4s_v5 → Standard_D2s_v5
$140.16 → $70.08 a month
Expected CPU 36% (limit 40%) · memory 52% (limit 60%)

Why
 "P95 of CPU and Outbound Network utilization at 40% or lower"
  Azure Advisor resize rules, updated 2026-04-01, link

Other options considered
 Move to Functions: $80 to $273 a month, not chosen because ...

Files related to this resource
 infra/main.tf        line 12   defines the VM size
 deploy.yml           line 8    deploys to web-vm-01

Risks, assumptions, what was not checked
```

- `insufficient_data` and `needs_review` get a short section saying what is missing.
- The total adds only the resources marked modify or migrate. Unconfirmed moves are shown separately and are not in the total.

## Where it lives

```
optimizer/          new project: graph, calculator, decision, report, command
  knowledge/        the document list and the download command
  examples/         sample inputs
resource_locator/   used as a library; at most a small change to share the model setup
Mini-RAG/           one addition: the document index
```

`optimizer` uses the other two as local packages. Neither of them depends on it.

## Errors and safety

- A failure on one resource gives that resource `needs_review`, and the run continues.
- If prices cannot be fetched, or the documents are not indexed, the run stops at the start with a clear message. A decision without them has no basis.
- Azure resource IDs, which contain the subscription ID, are never sent to the model. Names, tags, metrics and code are treated as data, not as instructions.
- The locator's existing filter for secret files applies to every file read.
- With a hosted model such as NVIDIA's, the resource summary and the code it reads leave the computer. That is fine for our own demo repos. For customer code, use a local model.

## Testing

- **Automatic tests** use a scripted model, fixed prices and tiny documents. No network and no real models. They cover every path in the diagram, each rejection rule, all four kinds of change, and one failing resource among good ones.
- **Example set:** at least seven sample resources with the outcome we expect: a VM to shrink, a VM to keep, a VM to move, a VM whose move is blocked by its code, a Function app to move to a VM, one with 3 hours of data, and one where the documents argue against the cheapest option. A command runs them on the real model and reports how many match. That number is useful for the graduation report.

## Done when

1. One command on the example set produces the PDF and the JSON.
2. The friend's original example, with 3 hours of CPU data, gives "not enough data".
3. Every change in the report has at least one checked quote with a link.
4. The existing locator and Mini-RAG tests still pass.
5. The root README explains the whole project and how to run it, and the work is on GitHub.

## Left to the builder

Names, prompt wording, exact search queries, the VM size table's contents, the PDF layout details, and how the model setup is shared with the locator's scripts.
