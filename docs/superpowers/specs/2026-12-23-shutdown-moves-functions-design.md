# Design: turn off unused VMs, moves, and Function apps

Status: the owner approved the list of features and their order on 2026-12-23 and asked to build them without a further stop. The detailed choices below are the builder's; each is marked "choice" where another answer was possible.
It extends `2026-12-22-resource-optimizer-design.md`. Where the two differ, this one is newer.

## Why

The optimizer can only propose another VM size. The owners want it to propose what really fits: turning a VM off, moving it to Azure Functions, changing a Function app, or moving a Function app to a VM. The friend's branch `Migration` already writes the code for a move from a VM to Functions, but does not decide whether the move is right. This design joins the two.

## Goals

1. Propose turning off a VM that nobody used for 7 days, by Microsoft's own rule.
2. Propose a move from a VM to Azure Functions only after the code was checked, and deliver the changed files, the list of settings and the steps.
3. Review Function apps: keep, another memory size, or a VM.
4. Every proposal keeps the existing rules: figures from code, quotes from Microsoft's pages checked by code, a person reads the report.

## Not goals

- Turning a VM off at night. It needs hourly values, which the backend may not have.
- Changing anything in Azure, opening pull requests, or running a customer's code.
- Writing code for a move from Functions to a VM, or for frameworks other than FastAPI.

## Approaches considered

1. **Merge the friend's workflow next to ours.** Fast, but there would be two ways in, two reports, and a move without a decision.
2. **Rewrite moves from scratch in our workflow.** Clean, but it throws away good, tested work.
3. **One workflow, with the friend's parts as steps in it (chosen).** Our graph decides and checks; their generator, settings list and step plan run after a confirmed move. The branch is merged with its history first, and its files are moved afterwards, so their author stays visible.

## Workflow

```
check_data ─► calculate_options ─► search_documents ─► decide ⇄ check_decision
                    │                                        │
       scans the code first, if there is a repo              ├─ keep ───────────────► report
                                                             ├─ modify, shutdown ─► locate_files ─► report
                                                             └─ migrate ─► check_code
                                                                  ├─ clear ─► build_move ─► report
                                                                  └─ blocked: that move can no longer
                                                                     be chosen; decide again (once)
```

## A. Turn off an unused VM

- New action and outcome `shutdown`, option ID `shutdown`.
- Microsoft's rule (Azure Advisor): over 7 days, CPU P95 summed over all cores below 3%, average CPU at most 2% in the last 3 days (highest value, all cores), outbound network below 2%.
- **Choice:** the backend sends one summary for the week, so the 2% rule is applied to the highest value of the whole week. That is stricter than Microsoft.
- **Choice:** without network data or without the highest CPU value, the option is not offered. A VM that only sends data would otherwise look unused.
- The compute cost becomes 0. The report says that the disks and IP addresses still cost money, and that the VM must be stopped *and deallocated*.
- The passage with Microsoft's exceptions (disaster recovery, upcoming traffic) is searched as today, and the model must weigh it.

## B. Move a VM to Azure Functions

**Input.** Optional `appPath` on a resource: the folder or file of the app inside `repoPath`. The backend's CPU statistics must have `avg` and `max` for a cost estimate.

**Cost.** A range, from the friend's estimator with two changes. Flex Consumption, 512 MB (0.25 core) and 2,048 MB (1 core).
- *Cheap case:* only the average CPU above 5% is billed.
- *Expensive case:* the instances needed for the busiest value of the week run all month, and at least one.
- The expensive case is the headline figure. **Choice:** a move can only be chosen when even the expensive case does not cost more than today.
- The free monthly amounts are subtracted, and the report says they are shared by the whole subscription.

**Code scan (no model, before the decision).** It reads files and never runs them. A move needs the code: without `repoPath`, a VM gets no Functions options, and a Function app's VM options cannot be chosen.
- *Finding the app:* `appPath` if given; otherwise the only FastAPI app in the repository. None or several: the move cannot be chosen, and the report asks for `appPath`. The locator is not used here, because a repository rarely contains the name of its VM.
- *Blockers,* each with file and line: background threads, processes and schedulers; WebSockets; start and stop hooks; SQLite and files written to disk; a database on `localhost`; login or session data kept in a module variable that requests change; an existing Functions configuration; a layout whose imports do not work from the folder that becomes the Function app.
- *Warnings:* large machine-learning packages, `BackgroundTasks`, settings names that cannot be read.
- *Settings:* names from `os.getenv`, `os.environ` and `pydantic` settings classes. Names only, never values.

**Code check (the model, after it chose the move).** The model reads the app's files and lists further blockers, such as requests that can take over 230 seconds. Each needs a file and a line copied from it; code checks that the line is there. A blocker, or a failed check, removes the move and the model decides again, once.

**Result.** For a confirmed move: `moves/<name>/` with `code_changes/`, `required_configuration.json`, `execution_plan.json` and a ZIP of these. The original code is not changed. `moves/` must not exist yet in the output folder (`--out`). A second run into the same folder stops before the first model call, so files of two runs never mix. The entry layout `app/main.py` with `requirements.txt` in the main folder is supported, and comments in `requirements.txt` are kept.

**Access.** `functionsAuth`: `function` (the default: each caller needs a key) or `anonymous` (the app checks its users itself). The report says which one was used and what it means for today's users.

## C. Function apps

- Type `Microsoft.Web/sites` with `functionapp` in `kind`. Plan: Flex Consumption only. Others are reported as not supported.
- The classic Consumption plan is not supported either, and the report says why. It bills by observed memory, so its CPU use cannot be worked out. Microsoft calls it legacy and retires it on Linux on 30 September 2028.
- Required over 7 days: the execution count and execution units metrics of the plan, each with `avg`, `p95` and `sampleCount`. The app also needs `properties.instanceMemoryMB`.
- Options: keep; 512, 2,048 and 4,096 MB; the three cheapest VM sizes that carry the busy load within the limits.
- **Smaller memory** also means less CPU, so a run can take up to as much longer as it has less CPU. The cost is a range: in the expensive case, smaller memory saves nothing. It is offered when the cheap case saves something, and the report shows the range. It can only be chosen when the memory in use is known and stays inside the limits.
- **To a VM:** the busy load is converted with Microsoft's Flex figures (2,048 MB = 1 core). Without the code (`repoPath`), a VM cannot be chosen. The scan blocks the move when the app uses triggers other than HTTP. The report says that the code must be changed by hand.

## Documents

Added pages: Well-Architected guide for Functions, Functions scale and hosting, Flex Consumption plan, consumption costs, Functions best practices, choosing a compute service. Each page is tagged for the kinds of review it serves. A Function app is reviewed only on Flex Consumption, so no page is there to review the classic Consumption plan. A VM review searches the VM pages, and the move pages only when a move can be chosen, so today's VM decisions keep today's passages.

## Report

One PDF as today. New outcomes in plain words: "TURN OFF", "MOVE TO FUNCTIONS", "MOVE TO A VM". A move shows the cost range, what was checked in the code, the warnings, the names of the settings, the access choice and the steps. A move that could not be chosen is listed under "Other options" with the reason.

## Testing

- Unit tests without network, key or model, as today. The generated app is started only in a test with our own example.
- The probes that broke the friend's version become tests: background thread, scheduler, SQLite, sessions in memory, `pydantic` settings, `app/main.py` layout, comments in `requirements.txt`.
- New examples with neutral names: an unused VM; the same load with a tag that matches one of Microsoft's exceptions; a VM whose app can move; the same load with a scheduler in the code; Function apps to keep, to shrink and to move to a VM.
- `evaluate` measures all examples three times, and the README reports every miss.
