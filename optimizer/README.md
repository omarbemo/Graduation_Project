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
uv run --extra nvidia python -m optimizer run examples/resources.json --out out --llm nvidia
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

One JSON file. [`examples/resources.json`](examples/resources.json) is a full example.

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

**`resources[]`** needs `id`, `azureResourceId`, `name`, `type`, `region` and the VM size
(`vmSize`, or `properties.hardwareProfile.vmSize`; without a size the VM is reported as
"needs a person"). The `region` may be written as `eastus`, `East US` or `EastUS`: white
space and letter case do not matter. These fields are optional, and they change the advice:

| Optional field | What it does | Without it |
|----------------|--------------|------------|
| `tags` | Sent to the model. A tag can be the only sign that a quiet VM must stay as it is, such as a disaster-recovery standby | The model sees no tags |
| `properties.storageProfile.osDisk.osType` (or `properties.osType`) | `Windows` or `Linux`, for the price | Priced as **Linux**, also if it is Windows. The report says so |
| `properties.licenseType` | `Windows_Server` or `Windows_Client`: you already own the licence | A Windows VM is priced with the licence |
| `userFacing` | `true` if people wait for this VM's answers, `false` if not | Treated as user-facing |
| `repoPath` | A checkout of the code, as an absolute path or relative to the input file | No related files in the report |
| `deletedAt` | Set for a deleted resource, which is then not reviewed | Reviewed |

**`metrics[]`**: at least **7 days of hourly samples**. Each entry names its VM
(`azureResourceId`) and **must say its time span** in `window.from` and `window.to`.
Without a `window` the VM counts as having 0 hours of data and gets "not enough data".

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
currency. `monthlyCost` must be the VM's **compute cost only**. The whole figure is scaled
to the new size, so a bill that includes disks makes the saving look too big. A VM without
a row is priced from the list price.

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
- for a resize with a `repoPath`, the file search sends: the change ("resize A to B"), the
  resource's name and type, paths of files in the repository, the **search words** that
  matched each file with the line number, and **the code the locator's model reads**. The
  search words are the resource name, the **resource group name** and tag values, so the
  resource group name can be sent. Matched lines of code are sent only when the model
  searches the code itself. One exception: when the name is found only through a name
  template (such as `"${var.prefix}-vm"`), up to 100 characters of that evidence, with the
  template in it, are sent before the model reads anything.

The Azure resource ID and the subscription ID are not put into the requests. But an ID
written inside your own files can be sent with the code. **For customer code, use a local
model (`--llm ollama`).** That path has not been tested.

Also: the price service gets region, size and currency. `results.json` stays on your
computer and contains the full Azure resource IDs.

## Known limits

- **A quote is checked for being real, not for being the right one.** A real sentence can
  be about another kind of VM. A quote can even start after a "Don't". **A person must
  read the quotes** before acting.
- **A real figure can be used for the wrong point.** The code checks that every figure in
  a reason was given to the model, not that it is used for what it measures. **Read the
  reasons.**
- **Disks are not checked.** Another size can allow fewer data disks and less disk speed.
  Check both before you resize.
- **One run at a time**: two runs would open the same document index.
- `LOCATOR_MAX_PROMPT_TOKENS` makes only the file search smaller, not the decision.
- Groq's free tier allows 7,000 input tokens per minute on the default model. One
  decision request on these examples was about 3,400 to 4,100 input tokens, as counted by
  NVIDIA's model. So expect waiting or refused calls.
- A local model needs a context window that holds that whole request.
- Only the 16 VM sizes in
  [`src/optimizer/data/vm_sizes.json`](src/optimizer/data/vm_sizes.json) can be reviewed
  (D, Das, E and F series). Others are reported as "needs a person".

## The measurement

Seven made-up VMs, reviewed three times on 2026-12-23 with `nvidia` and
`nvidia/nemotron-3-ultra-550b-a55b`. **This is a small test.** It shows that the workflow
works on these cases. It does not show how often it is right on real VMs.

We measured twice. The numbers below are from the **second** measurement. The first one is
compared with it [further down](#the-first-measurement).

### Decisions

**7 of 7 matched in each of the three runs.** No decision was a miss.

| VM | Load (CPU, memory) | Expected | Got in runs 1, 2, 3 | Model calls | Seconds |
|----|--------------------|----------|---------------------|-------------|---------|
| `web-vm-01` | 18%, 26% | resize to 2 vCPUs | `D2as_v5` three times | 1, 1, 1 | 40, 31, 31 |
| `shop-vm-02` | 35%, 55% | keep | keep three times | 1, 1, 1 | 23, 12, 19 |
| `api-vm-03` | 85%, 70% (too small) | resize, any size that fits | `D4as_v5` three times | 1, 1, 1 | 53, 66, 56 |
| `orders-vm-04` | 35%, 35%, not user-facing | resize to 4 vCPUs | `D4as_v5` three times | 1, 1, 1 | 21, 18, 32 |
| `files-vm-05` | 2%, 10% | resize | `F2s_v2` three times | 1, 1, 1 | 30, 20, 27 |
| `mail-vm-06` | only 3 hours of data | not enough data | not enough data three times | 0, 0, 0 | 0, 0, 0 |
| `billing-vm-07` | 2%, 10%, tagged disaster-recovery standby | keep | keep three times | 1, 1, 1 | 27, 17, 29 |

- A whole run took 194, 163 and 193 seconds. A VM that reached the model took 12 to 66
  seconds, 31 on average.
- "Model calls" counts the decision only. `web-vm-01` is the only VM with a repository, and
  its file search made 3, 2 and 2 more short calls. It found `infra/main.tf` each time.
- **Retries: none.**

### Without a model

The simple rule "take the cheapest resize without problems, or keep" matches **6 of 7**. It
misses only `billing-vm-07`, which it would resize. `mail-vm-06` is decided by code in both
cases. So on these examples the model's decisions add one case to the rule.

### With and without the disaster-recovery passage

`billing-vm-07` is the case that needs more than numbers. We reviewed it three more times
and removed from the search result every passage that speaks of disaster recovery,
failover or standby. That removed one passage, `advisor-resize#7`. It holds the Advisor
page's **whole list of exceptions**, not only the disaster-recovery line. No other passage
took its place: the model got the other seven, all from the same page.

| Was passage `#7` given to the model? | What the model decided |
|--------------------------------------|------------------------|
| yes | keep, keep, keep |
| no | resize to `F2s_v2`, `F2s_v2`, `D2as_v5` |

So the tag alone was **not** enough for this model. It kept the VM only when the passage
with the exception was in front of it. If the search misses such a passage, the advice can
be wrong.

### Do the quotes support the reasons?

All quotes are really in their passages: the code checks that. Whether they support the
reason was judged by reading the 11 quotes of run 3 next to their passages. The judging was
done by an AI assistant (Claude), not by a second person. The rule was strict: a quote
about the wrong kind of VM does not support its reason, and a quote that leaves out a part
the reason relies on only supports it partly.

| | Count |
|---|---|
| Supports the reason | 7 of 11 |
| Partly | 4 of 11 |
| Does not support | 0 of 11 |

The four "partly":

- **`billing-vm-07`:** the quote is one line of the list ("... for disaster recovery
  purposes"). It leaves out the sentence that says what the list is: cases where advice may
  not apply. So the right decision has no quote that fully carries it.
- **`api-vm-03`:** the quote gives the user-facing targets, 40% CPU and 60% memory. The new
  size is expected at **42.5% CPU**, so it misses the CPU target it quotes. The program
  allows it because it uses 80% for something that does not get smaller. The model named
  this as a risk in two of the three runs.
- **`shop-vm-02`:** the reason says Advisor "only" recommends a resize when a cheaper size
  fits. The quote says when it recommends one, not "only".
- **`files-vm-05`:** the reason names the CPU and memory targets, the quote has only CPU.

**So read the quotes before you act on a report.**

### The first measurement

Between the two measurements we changed two things in the request to the model:

1. For a VM with no `userFacing`, it said "User-facing: unknown". It now says "unknown, so
   treat it as user-facing", which is what the calculator always did.
2. A new rule: the quote itself must say what the text claims the documents say, and two
   rules need two reasons.

The search, the checks, the examples and the expected answers did not change.

| | First | Second |
|---|---|---|
| Matches in runs 1, 2, 3 | 7, 7, 7 of 7 | 7, 7, 7 of 7 |
| Retries | 2 | 0 |
| `billing-vm-07` with passage `#7` | keep 3 of 3 | keep 3 of 3 |
| `billing-vm-07` without it | resize 3 of 3 | resize 3 of 3 |
| Quotes that support the reason | 2 of 11 | 7 of 11 |
| Partly | 7 of 11 | 4 of 11 |
| Do not support | 2 of 11 | 0 of 11 |

Both sets of quotes were judged with the same rule. The two retries of the first
measurement were quotes built from separate pieces of a passage. In the first one, the
model often quoted the target for VMs that are not user-facing for a VM whose use was
unknown. In the second, only `orders-vm-04`, which is not user-facing, got that target.
Each measurement is only three runs on seven examples, so do not read the difference as a
precise figure.

## Tests

```bash
uv run pytest -q
```

The tests use no network, no key and no real model.
