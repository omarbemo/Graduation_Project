# Resource Optimizer

One command reads the backend's JSON about a list of Azure virtual machines and writes a
report that says, for each one:

- **keep** it as it is,
- **resize** it (with the new size and the money saved or added),
- **not enough data**, or
- **needs a person**, when the program could not reach a decision it can defend.

Nothing is changed in Azure. The report is a proposal.

This is step 1 of the project. It reviews virtual machines only.

## How it works

![The workflow in seven steps: check the data, calculate the options, search Microsoft's guidance, decide, check the answer, find the related files, write the report](../docs/images/workflow.png)

The steps and the four results are explained in the
[main README](../README.md#how-it-works).

## Set up

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) and
[ripgrep](https://github.com/BurntSushi/ripgrep) (`rg`). Run the commands from this
`optimizer/` folder.

The model's key goes into `resource_locator/.env` (copy `resource_locator/.env.example`).
That file is ignored by git. Never put a key in the repository or on the command line.

| `--llm` | Where the model runs | Line in `.env` |
|---------|----------------------|----------------|
| `nvidia` | NVIDIA's service | `NVIDIA_API_KEY=` |
| `groq` | Groq's service | `GROQ_API_KEY=` |
| `ollama` | your own computer | none |

`--model <name>` picks another model than the provider's default. The measurement below
used `nvidia` with its default, `nvidia/nemotron-3-ultra-550b-a55b`. `groq` and `ollama`
have not been tried with this command.

## Commands

Download the guidance pages and build the search index. Do this once, and again when you
want newer pages. The first time it also downloads the search models.

```bash
uv run python -m optimizer docs
```

Review the VMs of a file:

```bash
uv run --extra nvidia python -m optimizer run examples/vms.json --out out --llm nvidia
```

This writes `out/report.pdf` (for people) and `out/results.json` (for the backend) and
prints one line per VM. The exit code is 0 when the review finished, and 2 for a setup
problem such as a missing key, a bad input file or a folder that cannot be written.

Measure the decisions on the seven examples (this works only in a checkout of the
repository):

```bash
uv run --extra nvidia python -m optimizer evaluate --llm nvidia --runs 3 --out out/evaluation
```

It prints one line per VM and run, and one total per run. The PDF and JSON it leaves in
`--out` are those of the last run. The exit code is 0 whatever the count is.

## Input

One JSON file. [`examples/vms.json`](examples/vms.json) is a full example.

```json
{
  "resources": [{
    "id": "vm-1",
    "azureResourceId": "/subscriptions/.../virtualMachines/web-vm-01",
    "name": "web-vm-01",
    "type": "Microsoft.Compute/virtualMachines",
    "region": "eastus",
    "vmSize": "Standard_D4s_v5",
    "tags": {},
    "properties": {"storageProfile": {"osDisk": {"osType": "Linux"}}},
    "repoPath": "repos/web-app",
    "userFacing": true
  }],
  "metrics": [{
    "azureResourceId": "/subscriptions/.../virtualMachines/web-vm-01",
    "window": {"from": "2026-12-07T00:00:00.000Z", "to": "2026-12-14T00:00:00.000Z"},
    "metrics": [
      {"name": "Percentage CPU", "statistics": {"sampleCount": 168, "p95": 18}},
      {"name": "Available Memory Percentage", "statistics": {"sampleCount": 168, "min": 74}}
    ]
  }],
  "costs": [{
    "azureResourceId": "/subscriptions/.../virtualMachines/web-vm-01",
    "monthlyCost": 140.16,
    "currency": "USD"
  }]
}
```

**`resources[]`**: `id`, `azureResourceId`, `name`, `type`, `region` and the VM size are
needed. Two fields are optional:

- `repoPath`: a checkout of the code, as an absolute path or relative to the input file.
- `userFacing`: `true` if people wait for this VM's answers, `false` if not. Without it
  the VM is treated as user-facing.

**`metrics[]`**: at least **7 days of hourly samples**.

| Metric | Statistic to send | Needed |
|--------|-------------------|--------|
| `Percentage CPU` | `p95` | yes |
| `Available Memory Percentage` (or `Available Memory Bytes`) | the **lowest** value (`min`), or its `p1`. **Not** `p95` or `p99` | yes |
| `Network Out Total` (bytes) | `p95` | no |
| `Network In Total` | | may be sent; this version does not use it |

Why the lowest memory: the metric says how much memory is **free**. The busiest moment is
when the least is free. A high percentile of free memory would describe a quiet moment and
make the VM look smaller than it needs to be.

Every statistic needs its `sampleCount`. A CPU or memory figure from fewer than 84
samples counts as missing.

**`costs[]`**: `azureResourceId`, `monthlyCost`, `currency`. All rows must use the same
currency.

## The limits

A size is only proposed if the expected load on it stays inside these limits.

| What gets smaller, on which VM | CPU | Network | Memory |
|--------------------------------|-----|---------|--------|
| The new size has less of it, and the VM is user-facing or unknown | 40% | 40% | 60% |
| Everything else (not user-facing, or it does not get smaller) | 80% | 80% | 80% |

A VM whose CPU or memory is above 80% today is too small. Then only sizes with the same
or double the vCPUs are considered, also if they cost more.

Money:

- With a bill, the new cost is the bill scaled by how much the list price changes.
- Without a bill (or with a bill of 0), the report uses the pay-as-you-go list price for
  730 hours and says so.
- Only **compute** is priced. Disks, IP addresses, storage, monitoring, reservations and
  savings plans are not.
- Prices are read live from `prices.azure.com`.

## What leaves your computer

With `--llm nvidia` or `--llm groq`, this is sent to that company's service:

- the resource's name, type, region, size, operating system, tags and notes,
- its load figures, the days of data, whether people use it, and the calculated costs and
  savings (which come from your bill, if there is one),
- for a resize with a `repoPath`: the resource's name and type, paths of files in the
  repository, the lines the search matched (they can name the resource group or a tag
  value), and **the code the locator's model reads**.

The Azure resource ID and the subscription ID are not put into the requests. But an ID
written inside your own files can be sent with the code. **For customer code, use a local
model (`--llm ollama`).** That path has not been tested.

Also: the price service gets region, size and currency. `results.json` stays on your
computer and contains the full Azure resource IDs.

## Known limits

- **A quote is checked for being real, not for being the right one.** A real sentence can
  be about another kind of VM. A quote can even start after a "Don't". **A person must
  read the quotes** before acting.
- **One run at a time**: two runs would open the same document index.
- `LOCATOR_MAX_PROMPT_TOKENS` makes only the file search smaller, not the decision.
- Groq's free tier allows 7,000 input tokens per minute on the default model. One
  decision request on these examples was 3,400 to 4,100 input tokens. So expect waiting or
  refused calls.
- A local model needs a context window that holds that whole request.
- Only the 16 VM sizes in
  [`src/optimizer/data/vm_sizes.json`](src/optimizer/data/vm_sizes.json) can be reviewed
  (D, Das, E and F series). Others are reported as "needs a person".

## The measurement

Seven made-up VMs, reviewed three times on 2026-12-23 with `nvidia` and
`nvidia/nemotron-3-ultra-550b-a55b`. **This is a small test.** It shows that the workflow
works on these cases. It does not show how often it is right on real VMs.

### Decisions

**7 of 7 matched in each of the three runs.** No decision was a miss. The reasons given for
them were weaker, see below.

| VM | Load (CPU, memory) | Expected | Got in runs 1, 2, 3 | Model calls | Seconds |
|----|--------------------|----------|---------------------|-------------|---------|
| `web-vm-01` | 18%, 26% | resize to 2 vCPUs | `D2as_v5` three times | 1, 1, 1 | 57, 37, 69 |
| `shop-vm-02` | 35%, 55% | keep | keep three times | 1, 1, 1 | 20, 20, 14 |
| `api-vm-03` | 85%, 70% (too small) | resize, any size that fits | `F4s_v2`, `F4s_v2`, `D4as_v5` | 1, 1, 1 | 41, 40, 62 |
| `orders-vm-04` | 35%, 35%, not user-facing | resize to 4 vCPUs | `D4as_v5` three times | 1, 1, 2 | 56, 19, 46 |
| `files-vm-05` | 2%, 10% | resize | `F2s_v2` three times | 1, 2, 1 | 45, 44, 54 |
| `mail-vm-06` | only 3 hours of data | not enough data | not enough data three times | 0, 0, 0 | 0, 0, 0 |
| `billing-vm-07` | 2%, 10%, tagged disaster-recovery standby | keep | keep three times | 1, 1, 1 | 18, 17, 16 |

- A whole run took 237, 177 and 260 seconds. A VM that reached the model took 14 to 69
  seconds, 37 on average.
- "Model calls" counts the decision only. `web-vm-01` is the only VM with a repository, and
  its file search made 3, 2 and 2 more short calls. It found `infra/main.tf` each time.
- **Retries: 2.** Both times the model built a quote from separate pieces of a passage
  (once with `...` between them), the check refused it, and the second answer passed.

### Without a model

The simple rule "take the cheapest resize without problems, or keep" matches **6 of 7**. It
misses only `billing-vm-07`, which it would resize. `mail-vm-06` is decided by code in both
cases. So on these examples the model's decisions add one case to the rule.

### With and without the disaster-recovery passage

`billing-vm-07` is the case that needs more than numbers. We reviewed it three more times
and removed from the search result every passage that speaks of disaster recovery,
failover or standby. That removed one passage, `advisor-resize#7`.

| Passage given to the model? | What the model decided |
|-----------------------------|------------------------|
| yes | keep, keep, keep |
| no | resize to `F2s_v2`, `F2s_v2`, `D2s_v5` |

So the tag alone was **not** enough for this model. It kept the VM only when the document
with the exception was in front of it. If the search misses such a passage, the advice can
be wrong.

### Do the quotes support the reasons?

All quotes are really in their passages: the code checks that. Whether they support the
reason was judged by reading the 11 quotes of run 3 next to their passages. The judging was
strict and was done by an AI assistant (Claude), not by a second person.

| | Count |
|---|---|
| Supports the reason | 4 of 11 |
| Partly | 5 of 11 |
| Does not support | 2 of 11 |

- **`shop-vm-02`: right decision, wrong reason.** The model quoted the target for VMs that
  are **not** user-facing. This VM is unknown, so it counts as user-facing. Runs 1 and 3
  quoted this; run 2 quoted the user-facing target.
- **`api-vm-03`: no quote really supports the larger size.** One is the short line
  "Rightsize the VMs and their dependencies". The other is again the target for VMs that are
  not user-facing. The expected CPU of the new size, 42.5%, is above Microsoft's 40% target
  for user-facing VMs. The program allows it because it uses 80% for something that does not
  get smaller.
- **`orders-vm-04`:** the three quotes are on the right kind of VM, but each supports only a
  part of what the model said with it. One text says "same family" for a change of family.
- **`web-vm-01`, `files-vm-05`, `billing-vm-07`:** each has at least one quote that supports
  its reason.

**So read the quotes before you act on a report.**

## Tests

```bash
uv run pytest -q
```

The tests use no network, no key and no real model.
