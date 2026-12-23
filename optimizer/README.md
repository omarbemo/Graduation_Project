# Resource Optimizer

One command reads the backend's JSON file about a list of Azure virtual machines (VMs) and
Function apps and writes a report. For each resource the report proposes to keep it, change its
size, turn it off or move it, or it says why there is no proposal. Nothing is changed in Azure.

The steps, the possible results and the document search are explained in the
[main README](../README.md#how-it-works). This file has the details:

- [Set up](#set-up) and [commands](#commands)
- [What the program writes](#what-the-program-writes) and [the settings form](#the-settings-form)
- [Input](#input): every field the backend can send, with a complete example
- [When each change is offered](#when-each-change-is-offered) and
  [what a move needs from the code](#what-a-move-needs-from-the-code)
- [What leaves your computer](#what-leaves-your-computer) and [known limits](#known-limits)
- [The measurement](#the-measurement) and [tests](#tests)

## Set up

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) and
[ripgrep](https://github.com/BurntSushi/ripgrep) (`rg`). Run the commands from this
`optimizer/` folder.

The model's key goes into `resource_locator/.env` (copy `resource_locator/.env.example`).
That file is ignored by git. Never put a key in the repository or on the command line.

| `--llm` | Where the model runs | Line in `.env` | Default model |
|---------|----------------------|----------------|---------------|
| `nvidia` | NVIDIA's service | `NVIDIA_API_KEY=` | `nvidia/nemotron-3-ultra-550b-a55b` |
| `groq` | Groq's service | `GROQ_API_KEY=` | `qwen/qwen3.8-27b` |
| `ollama` | your own computer | none | `llama3.1` |
| `openrouter` | OpenRouter and the company that runs the model | `OPENROUTER_API_KEY=` | `nvidia/nemotron-3.5-super-vl:free` |

The commands below use `groq`. For another one, write its name after `--llm` and after `--extra`,
which installs the package for it. `--model <name>` picks another model than the default. `ollama`
has not been tried with this command.

We switched the commands from `nvidia` to `groq` on 2026-12-23: that day NVIDIA's free service
needed minutes for one answer, too slow to work with, and Groq answered in seconds. `nvidia` is
still supported.

About `groq`, with a free account (limits seen on 2026-12-23):

- Each model has its own limits: 100 requests a day, 200,000 tokens a day and 8,000 tokens a minute.
  A token is a piece of a word.
- One review of the fourteen examples needs about 17 to 20 requests and about 80,000 tokens. So
  about two reviews fit into a day.
- When a daily limit is used up, the program still waits and asks again several times. Then it
  reports each resource that needs the model as "needs a person".

About `openrouter`:

- A free account allows 50 requests a day and 20 a minute
  ([limits](https://openrouter.ai/docs/api/reference/limits)). Failed requests count too
  ([pricing](https://openrouter.ai/pricing)). One review of the fourteen examples needs about 20.
- The free models may be overloaded. The default was the only one of four free models that answered
  when we tried them on 2026-12-23. It took 110 seconds for one decision.
- A free service may keep what it is sent. Use only made-up data there.
- `--model <id>` picks another model, for example a paid one such as `z-ai/glm-5.3`.

All these free models are for testing. For production, GLM or a frontier model (one of the strongest
models that exist) will be connected.

## Commands

**`docs`** downloads the guidance pages and builds the search index. Do this once, and again
when you want newer pages. The first time it also downloads the two search models (about
700 MB). Pages and index are kept in `~/.cache/resource_optimizer`, or in the folder that the
environment variable `OPTIMIZER_HOME` names.

```bash
uv run python -m optimizer docs
```

**`run`** reviews the resources of a file:

```bash
uv run --extra groq python -m optimizer run examples/resources.json --out out --llm groq
```

It prints one line per resource and writes the files into the `--out` folder. The exit code is
0 when the review finished, and 2 for a setup problem such as a missing key, a bad input file or
a folder that cannot be written.

**`evaluate`** reviews the fourteen examples and counts the decisions that match the expected
ones in [`examples/expected.json`](examples/expected.json). It works only in a checkout of the
repository:

```bash
uv run --extra groq python -m optimizer evaluate --llm groq --runs 1 --out out/evaluation
```

`--runs` says how many times to review them all. More runs show how much the answers vary. Three runs in one day are
more than a free account at Groq or OpenRouter allows.

It prints one line per resource and run, and one total per run. The files it leaves in `--out`
are those of the last run. The exit code is 0 whatever the count is.

**When the model's service is overloaded** (HTTP status 429, 502, 503 or 504), the program waits
and asks again. It makes at most 5 attempts for each call, with 2, 4, 8 and 16 seconds between
them. After that the call counts as failed. With `groq`, its own client also asks again by itself,
up to 6 times in each of these attempts.

**Calls for one resource.** A decision takes at most 3 calls. Reading the code before a move takes
at most 2. If the move is then ruled out, there is one more decision with at most 3 calls. The
file search has its own limit of 25 steps, or 15 when neither the resource's name nor a pattern that builds it
is in the files.

## What the program writes

| File in `--out` | What it is |
|-----------------|------------|
| `report.pdf` | For people. Page 1 has the total and an overview of all resources. Then each resource has its costs, its load and limits, the reasons with their quotes and links, the risks, the other options, and what was not checked |
| `results.json` | For programs. The same results, with every option and its figures |
| `moves/<app name>/` | Only for a proposed move to Azure Functions, one folder for each |

An earlier `report.pdf` and `results.json` in the folder are replaced. But if the folder already
has a `moves` folder, the command stops before the first model call, so that the files of two runs
never mix. Give another `--out` folder then. `--out` must also not be inside a repository that is
reviewed.

This is the folder of a move for the example `quotes-vm-10`, whose app is in the folder `backend/`
of its repository:

```
moves/quotes-vm-10-func/
  code_changes/
    backend/function_app.py        new: hands each web request to the existing app
    backend/host.json              new: the settings of Azure Functions itself
    backend/requirements.txt       the app's own list of packages, plus azure-functions
  required_configuration.json      the settings the app needs: names only, never values
  execution_plan.json              the steps of the move
  move.zip                         all the files above
```

- `requirements.txt` is missing here if the app's own list already names `azure-functions`.
- The name comes from the VM: lower case, with `-func` at the end. If that name is taken in this
  run, it gets `-2`, `-3` and so on.
- `execution_plan.json` has 12 steps, from checking the repository to turning the VM off. Five of
  them need a person's approval, and the report explains each step. This program does not carry
  out any of them.
- Your own code is not changed. The new files have never been run with your app, so build and test
  it first.

## The settings form

An app reads settings such as the address of its database. After a move somebody has to enter
them again. The form in [`settings_form/`](settings_form/) shows one field for each setting that
the code scan found. It is a preview for the frontend team: it checks what you type, and it saves
and sends nothing. So use sample values only.

1. **Try it with the sample settings.** Start a small web server on your own computer, from the
   `optimizer/` folder:

   ```bash
   uv run python -m http.server 8000 --bind 127.0.0.1 --directory settings_form
   ```

   Open <http://127.0.0.1:8000> in a browser. Ctrl+C stops the server. A double click on
   `index.html` is not enough: browsers do not load the parts of such a page without a server.
2. **Or use the settings of your own move.** Put the form and the move's
   `required_configuration.json` into one folder, with the name of your move in the third line:

   ```bash
   mkdir -p out/form
   cp settings_form/index.html settings_form/configuration.mjs out/form/
   cp out/moves/quotes-vm-10-func/required_configuration.json out/form/
   uv run python -m http.server 8000 --bind 127.0.0.1 --directory out/form
   ```

3. **Fill it in.** Each row has the name of a setting and a field for its value. What may be a
   secret is hidden while you type. A port must be from 1 to 65535. A field may stay empty only if
   the code has a default for it. "Add setting" adds a row for a setting that the scan did not find.
4. **Press "Validate example".** The browser points to a required field that is empty or a port
   that is out of range, and no name may appear twice. If all is well, the page says "Example
   validated locally. No settings were saved or sent."

The form needs no internet connection: it loads only the two files beside it.

To use it for real, the frontend calls `mountConfiguration(container, schema, save)` from
[`configuration.mjs`](settings_form/configuration.mjs). `schema` is the content of
`required_configuration.json`. `save` is the frontend's own function: it gets the names and values
and must send them to the backend only. An optional setting that was left empty is not passed on,
so that the default in the code stays in use.

## Input

One JSON file with three lists: `resources`, `metrics` (how busy each one was) and `costs`. This is
a complete example with a VM and a Function app. Saved as a file in the folder `examples/`, it
also finds the code of both apps. [`examples/resources.json`](examples/resources.json) has fourteen
resources.

```json
{
  "resources": [
    {
      "id": "vm-10",
      "azureResourceId": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/prod-rg/providers/Microsoft.Compute/virtualMachines/quotes-vm-10",
      "name": "quotes-vm-10",
      "type": "Microsoft.Compute/virtualMachines",
      "region": "eastus",
      "vmSize": "Standard_D2s_v5",
      "properties": {"storageProfile": {"osDisk": {"osType": "Linux"}}},
      "tags": {"traffic": "a few requests an hour"},
      "userFacing": true,
      "repoPath": "repos/orders-app",
      "appPath": "backend/main.py",
      "functionsAuth": "function"
    },
    {
      "id": "fn-14",
      "azureResourceId": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/prod-rg/providers/Microsoft.Web/sites/search-fn-14",
      "name": "search-fn-14",
      "type": "Microsoft.Web/sites",
      "kind": "functionapp,linux",
      "region": "eastus",
      "properties": {"plan": "FlexConsumption", "instanceMemoryMB": 2048, "alwaysReady": []},
      "tags": {},
      "userFacing": true,
      "repoPath": "repos/search-app"
    }
  ],
  "metrics": [
    {
      "azureResourceId": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/prod-rg/providers/Microsoft.Compute/virtualMachines/quotes-vm-10",
      "window": {"from": "2026-12-07T00:00:00.000Z", "to": "2026-12-14T00:00:00.000Z"},
      "metrics": [
        {"name": "Percentage CPU", "statistics": {"sampleCount": 168, "avg": 2, "p95": 4, "max": 6}},
        {"name": "Available Memory Percentage", "statistics": {"sampleCount": 168, "min": 80}},
        {"name": "Network Out Total", "statistics": {"sampleCount": 168, "p95": 3600000}}
      ]
    },
    {
      "azureResourceId": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/prod-rg/providers/Microsoft.Web/sites/search-fn-14",
      "window": {"from": "2026-12-07T00:00:00.000Z", "to": "2026-12-14T00:00:00.000Z"},
      "metrics": [
        {"name": "OnDemandFunctionExecutionCount", "statistics": {"sampleCount": 168, "avg": 21000, "p95": 21600}},
        {"name": "OnDemandFunctionExecutionUnits", "statistics": {"sampleCount": 168, "avg": 21504000000, "p95": 22118400000, "max": 22500000000}},
        {"name": "MemoryWorkingSet", "statistics": {"sampleCount": 168, "max": 1468006400}}
      ]
    }
  ],
  "costs": [
    {
      "azureResourceId": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/prod-rg/providers/Microsoft.Compute/virtualMachines/quotes-vm-10",
      "monthlyCost": 70.08,
      "currency": "USD"
    }
  ]
}
```

### `resources[]`: for every resource

`id`, `azureResourceId`, `name`, `type` and `region` are required. If one of them is missing, or if
an ID appears twice, the whole file is refused. The `region` may be written as `eastus`, `East US`
or `EastUS`. These fields are optional, and they change the advice:

| Optional field | What it does | Without it |
|----------------|--------------|------------|
| `tags` | Sent to the model. A tag can be the only sign that a quiet VM must stay as it is, such as a disaster-recovery standby | The model sees no tags |
| `userFacing` | `true` if people wait for this resource's answers, `false` if not | Treated as user-facing, with the stricter limits |
| `repoPath` | A folder with the code, as an absolute path or relative to the input file | No related files and no move |
| `appPath` | The app's file or folder inside `repoPath` | The program looks for the app itself. If it finds several, no move can be chosen |
| `resourceGroup` | A search word for the file search | Taken from `azureResourceId` |
| `category` | Tells the file search what kind of resource this is | `virtual_machine` or `function_app` |
| `deletedAt` | Set for a deleted resource, which is then not reviewed | Reviewed |

### `resources[]`: for a VM

The `type` is `Microsoft.Compute/virtualMachines`.

| Field | What it does | Without it |
|-------|--------------|------------|
| `vmSize` (or `properties.hardwareProfile.vmSize`) | Today's size. If both are given, they must agree | "Needs a person" |
| `properties.storageProfile.osDisk.osType` (or `properties.osType`) | `Windows` or `Linux`, for the price | Priced as **Linux**, also if it is Windows. The report says so |
| `properties.licenseType` | `Windows_Server` or `Windows_Client`: you already own the licence | A Windows VM is priced with the licence |
| `functionsAuth` | Who may call the app after a move to Azure Functions. `function`: each caller needs a key. `anonymous`: everyone, so the app must check its users itself | `function` |

Any other value of `functionsAuth` is refused, because a wrong guess could open an app to everyone.

### `resources[]`: for a Function app

The `type` is `Microsoft.Web/sites`. All three fields are needed. Without one of them the result is
"needs a person".

| Field | Value |
|-------|-------|
| `kind` (or `properties.kind`) | Must contain `functionapp`, for example `functionapp,linux` |
| `properties.plan` (or `plan`) | `FlexConsumption`. In this plan you pay for each execution and for the memory in use while the app runs |
| `properties.instanceMemoryMB` | `512`, `2048` or `4096`: the memory of one instance. An instance is one running copy of the app |

Other plans are not supported. The older Consumption plan bills by observed memory, so its CPU use
cannot be worked out.

**Apps with always-ready instances are not supported either.** Azure keeps these instances running all
day and bills them at other prices. If there are none, say so with an empty list: `"alwaysReady": []` in
`properties` or in `properties.functionAppConfig.scaleAndConcurrency`. Metrics whose names begin with
`AlwaysReady` are read too, and a 0 there also means none. If the data says nothing about it, the app is
reviewed, and the report says that its figures do not hold if there are such instances.

### `metrics[]`

One entry for each resource, named by `azureResourceId` (or `resourceId`, which is the resource's
`id`). If there are several entries for one resource, the longest is used. These rules hold for VMs and
for Function apps:

- **At least 7 days**, best with one sample per hour. `window.from` and `window.to` must say the time
  span, as ISO 8601 times such as `2026-12-07T00:00:00.000Z`. Without a `window` the resource counts as
  having 0 hours of data and gets "not enough data".
- **At least 84 samples.** Every metric except `MemoryWorkingSet` needs its `sampleCount`. A figure from
  fewer samples counts as missing.
- **At most one hour between two samples, and at least one minute.** Longer gaps are read as missing hours. With
  shorter ones, the network of a VM is not checked and a Function app gets "not enough data".
- A metric with `"available": false` is ignored, as if it were missing.
- **Figures must be JSON numbers**, here and in `costs`. A figure in quotes, such as `"70.08"`, counts as
  missing, and no message says that the quotes are the reason.

`p95` is the value that 95% of the samples do not exceed. It stands for the busy hours without the
rarest peaks.

For a VM:

| Metric | Unit | Statistics | Needed |
|--------|------|------------|--------|
| `Percentage CPU` | percent | `p95` | yes |
| | | `avg` and `max` | Only for turning off and moves. Without them, neither is offered |
| `Available Memory Percentage` (or `Available Memory Bytes`) | percent (or bytes) | the **lowest** value `min`, or `p1`, which is used if both are given. **Not** `p95` or `p99` | yes |
| `Network Out Total` | bytes in one sample | `p95` | Only for turning off. Without it, the network is not checked |
| `Network In Total` | | | May be sent. This version does not use it |

`avg` and `p95` must not be above `max`. Otherwise `avg` and `max` are both ignored, as if they were
missing.

Why the lowest memory: the metric says how much memory is **free**. The busiest moment is when the
least is free. A high percentile of free memory would describe a quiet moment and make the VM look
smaller than it needs to be.

For a Function app:

| Metric | Unit | Statistics | Needed |
|--------|------|------------|--------|
| `OnDemandFunctionExecutionCount` | executions in one sample | `avg` and `p95` | yes |
| `OnDemandFunctionExecutionUnits` | megabyte-milliseconds in one sample. 1,024,000 of them are one GB-second, which is 1 GB of memory in use for one second | `avg` and `p95` | yes |
| | | `max` | Only for a move to a VM. Without it, no VM can be chosen |
| `MemoryWorkingSet` | bytes, of one instance | `max` | no. Without it, a smaller memory size cannot be chosen |

The `max` of the execution units must not be below their `avg` or `p95`. Otherwise it is ignored, as if
it were missing.

The monthly load is estimated from the samples. A missing sample counts as no use. If more than 5% of
the samples are missing, the report says that the load may be higher.

### `costs[]`

`azureResourceId`, `monthlyCost` and `currency` (`USD` if it is missing). There may be one row for
each resource, and all rows must use the same currency. `monthlyCost` must be the **compute cost
only**. The program scales the whole figure for a new size, so a bill that includes disks makes the
saving look too big. A resource without a row, or with a cost of 0, is priced from the list price.

## When each change is offered

The calculator works out the options and their figures. The model can only choose an option that
fits.

**Another VM size.** Normally these are cheaper sizes with a quarter, half or the same number of
vCPUs (processor cores of a VM). A VM whose CPU or memory is above 80% today is too small. Then only
sizes with the same or double the vCPUs are considered, also if they cost more. The model gets at
most six sizes.

**Turn off a VM.** Offered when nothing seems to use it. The program multiplies each CPU percentage by
the number of vCPUs. The highest value times vCPUs must be 2 or less, and `p95` times vCPUs below 3. So
a VM with 2 vCPUs may never have been above 1%. The outgoing network must be below 2% of what its size
can send. This follows the shutdown rule of Azure Advisor, Microsoft's advice service, but takes the
highest CPU of the whole time measured. Without the CPU's `avg` and `max` or without the network figure,
it is not offered. The report says how many days were measured, and that work that runs once a month may
not show in them.

**Move a VM's app to Azure Functions.** Offered with 512 MB and 2,048 MB of memory, if the input has
the code and the `avg` and `max` of the CPU, and if the VM is not above 80% today. If there is no
Flex Consumption price for the region, no move is offered, and the VM is still reviewed. (A Function
app without this price is reported as "needs a person".) The cost depends on how often the app is
called, so the report gives two estimates:

- The **high estimate** is the cost if the app were as busy all month as at its highest CPU.
- The **low estimate** is the cost if the app is called little. Only the CPU use above 5% is paid.

**The high estimate is not an upper limit.** Both count CPU use only. Requests that wait, for example for
a database, and many short requests cost more. So the option also says how many requests may run at the
same time, on average day and night, for the move to stay cheaper than today.

The move can be chosen only if the scan finds nothing that stops it and the high estimate is no more than
today's cost. If the VM runs Windows, the option says that the app must work on Linux.

**Another memory size for a Function app.** Smaller sizes are offered if they can save money. The
next larger one is offered if more than 80% of the memory is in use. A smaller size also has less
CPU, so a run can take longer. That is why its saving is shown as a range that starts at 0.

**Move a Function app to a VM.** The report shows up to three Linux sizes: the cheapest ones that carry the
busiest hour measured, have room for the memory of at least one instance, and cost less than today. A
trigger is what starts a function. A move to a VM is possible only if web requests, not timers or queue
messages, start every function. So none of the sizes can be chosen if:

- the input does not have the code, or the code has another trigger,
- the busiest hour is not known, because the `max` of the execution units is missing,
- a few hours carry most of the load: the `avg` of the execution units is above their `p95`.

The expected load must stay inside these limits:

| What is offered, for which resource | CPU | Network | Memory |
|-------------------------------------|-----|---------|--------|
| A smaller VM size, user-facing or unknown (only for what gets smaller) | 40% | 40% | 60% |
| A VM size, in all other cases | 80% | 80% | 80% |
| A VM for a Function app, user-facing or unknown | 40% | not checked | 60% |
| A VM for any other Function app | 80% | not checked | 80% |
| Less memory for a Function app, user-facing or unknown | | | 60% |
| Another memory size, in all other cases | | | 80% |

"Unknown" means that the input does not say whether people use the resource (`userFacing`).

Money:

- With a bill, a new VM size costs: your bill × new list price ÷ old list price.
- Without a bill (or with a bill of 0), the report uses the pay-as-you-go list price and says so. For
  a VM that is the price for 730 hours, for a Function app the price of its measured load.
- The cost on Azure Functions is what is left after the free monthly amounts, 250,000 executions and
  100,000 GB-seconds. All apps of a subscription share these.
- When a cost is a range, the report shows the higher cost first, and the total saving counts that one.
  For a move to Azure Functions this is the high estimate.
- Only **compute** is priced. Disks, IP addresses, storage, monitoring, reservations and savings plans
  are not. A VM that is turned off still pays for its disks and IP addresses until they are deleted.
- Prices are read live from `prices.azure.com`.

## What a move needs from the code

A move to Azure Functions works for one kind of app: a web app in Python that uses the library
FastAPI, with a `requirements.txt` in its folder or in one above it. The scan reads the code as text.
**The code is never run or imported.** For a Flask or Django app the program says that only FastAPI apps
can be moved.

The scan rules a move out if it finds, for example:

- background threads, timers, extra processes or a scheduler such as APScheduler,
- a pool (threads or processes that wait for work) that is made when the app starts, also when another
  function of the app makes it then, or a function that keeps its result (`lru_cache`),
- WebSockets, or code that runs when the app starts or stops,
- SQLite or another database in a file (TinyDB, `shelve`, Chroma, DuckDB), or files written to the disk,
- a database address on the same machine that no setting can change,
- data or a queue that the app keeps in memory and that a request changes. If the variable has `cache` in its name,
  this is only a warning,
- a module that only Windows has, such as `winreg` or `win32com`, because the new app runs on Linux. An
  import inside `try` with `except ImportError` is allowed. One behind `if os.name == "nt"` is not,
- an existing `function_app.py` or `host.json`,
- an import that leads nowhere, or a line in `requirements.txt` that it cannot carry over, such as
  `-r other.txt` or a web address.

Other findings are only warnings in the report, for example `BackgroundTasks`, work that a request hands
to other threads, large packages such as `torch`, an import that `requirements.txt` does not name, or a
setting whose name is worked out while the app runs.

If the model then chooses the move, it reads the app's code itself and looks for what the scan cannot
see, such as a request that takes over 230 seconds. Each problem it names must point to a real line.
"No problems" counts only if it is the whole answer. If the model names a problem but its quote or file
cannot be found, an empty list in its next answer does not count as "no problems" either. If the model
finds a problem, or if the code could not be checked, the move is ruled out and the model decides again.

One exception: a file of the app with `secret` in its name, such as `secrets.py`, is never opened. The report
then only warns that it was not checked, and the move can still be chosen. Read that file yourself.

Before the files are written, the scan runs once more. If the code changed in the meantime, the result
is "needs a person".

## What leaves your computer

With `--llm nvidia`, `--llm groq` or `--llm openrouter`, this is sent to that company's service.
OpenRouter passes it on to the company that runs the model. A free service may keep what it is sent,
so use only made-up data there.

**For each decision:**

- The resource's name, type, region, tags and notes, the days of data and whether people use it. For a
  VM also its size and operating system, for a Function app its plan and memory size.
- The first and last measured day, for a Function app and for a VM that could be turned off or moved.
- Its load figures, and the options with their costs and savings. These come from your bill, if there
  is one. For a Function app for which a move to a VM is offered, the load figures include the memory
  in use by all running instances together, on average and, if known, in the busiest hour.
- If the input has the code: what the scan found that matters for a move, at most five problems and
  five warnings. Each is a fixed sentence with the file's path and the line number. It can contain the
  name of a variable, a library or a setting, but no line of your code. For a Function app these are
  the triggers that a VM does not have.
- Also with the code: for a VM for which a move is offered, that it runs a FastAPI web app, if the
  scan found that app. If the scan found no problem and no warning, the model is told that it looked
  for data kept in memory, files written to the disk, local databases and background work and found
  nothing. For a Function app that can move to a VM, the model is told that every function is started
  by a web request.
- After a move was ruled out: also the problems that the model itself found in the code.

The Azure resource ID is not sent. A name, a tag or a finding of the scan that contains the resource's
subscription ID is left out or shown as `hidden`.

**Before a move to Azure Functions, the code check sends the app's code:** the whole text of the
Python file with the app and of every file in the repository that it imports, directly or through
another file, with the paths of these files. If the text of the files is more than 120,000 characters,
nothing is sent and the move is ruled out. Only this is hidden first:

- this resource's own subscription ID, and any ID that stands behind `/subscriptions/`,
- logins inside web addresses (`https://user:password@host`),
- texts that the code keeps under a name with `password`, `passwd`, `pwd`, `secret`, `token`,
  `credential`, `api_key`, `access_key` or `private_key` in it, for example `db_password = "..."`. If such a
  text has 8 characters or more, it is also hidden in the rest of the code, unless the code uses the same
  word as a name. In a dict under such a name the keys are hidden too, but only where they stand in
  the dict,
- the first value of a call that names such a setting in an option, as in
  `Field("...", alias="DB_PASSWORD")`.

**Everything else is sent.** So a password is still sent if it stands under another name
(`STRIPE = "..."`), only in a comment, inside a longer text, or in a call without a name
(`login("admin", "...")`). The search does not know every way to write code either: in `passwords.append("...")` or
`for password in ("...", "...")` nothing is hidden. If a file cannot be searched for passwords, no code is sent and
the move is ruled out.

**For another size, turning off or a move to a VM, with a `repoPath`, the file search sends:**

- the change ("resize A to B", "turn off" or "move from Azure Functions to a VM") and the resource's
  name, type and category,
- paths of files in the repository, with the **search words** that matched and the line numbers. The
  search words are the resource name, the **resource group name** and tag values,
- **the code that the locator's model reads**, and matched lines when it searches the code itself.

**Nothing is hidden in the code that the file search sends.** A password in such a file is sent, and so is
a subscription ID.

Sometimes the code builds the name from parts, such as `"${var.prefix}-vm"`. Then up to 100 characters of
that line are sent first, before the model reads any file.

**What is never read:** files with the names `.env*`, `*.pem`, `*.key`, `*.pfx`, `*secret*`,
`local.settings.json` or `appsettings*.json`, files that are not text, files over 1 MB, and links.

**For customer code, use a local model (`--llm ollama`)**, as long as there is no contract with a service that
covers such code. That path has not been tested.

To other services: Microsoft's price service gets region, VM size and currency. The guidance pages come
from Microsoft Learn and the search models from Hugging Face. The document search itself runs on your
computer. If you turn on `LOCATOR_RAG=1` together with `LOCATOR_RAG_EMBEDDER=cohere`, the file search
also sends code to Cohere.

On your computer: `results.json` contains the full Azure resource IDs. A move's folder and its ZIP can
contain a copy of the app's `requirements.txt`, together with the names of its files and settings. Read
them before you pass them on.

## Known limits

About the advice:

- **A quote is checked for being real, not for being the right one.** A real sentence can
  be about another kind of VM. A quote can even leave out the word "Don't" before it, which reverses
  its meaning. **A person must read the quotes** before acting.
- **A real figure can be used for the wrong point.** The code checks that every figure and
  date in a reason was given to the model, not that it is used for what it measures. A number written as a
  word, such as "half", is not checked. **Read the reasons.**
- **Disks are not checked.** Another size can allow fewer data disks and less disk speed.
  Check both before you resize.
- Only the 16 VM sizes in
  [`src/optimizer/data/vm_sizes.json`](src/optimizer/data/vm_sizes.json) can be reviewed
  (D, Das, E and F series). Others are reported as "needs a person".
- For Function apps only the Flex Consumption plan is supported, and only without always-ready instances.
- **Each app is priced as if it had all the free monthly amounts to itself.** With several apps in one
  subscription, the total saving can be too high.

About moves:

- **The cost of a move to Azure Functions counts CPU use only.** Time that requests spend waiting is not in
  it. See [when each change is offered](#when-each-change-is-offered).
- **Only the app in the repository is checked.** Whatever else runs on the VM is not known.
- **The new app has not been run.** The scan and the model can miss a problem. Whether the app fits into
  the chosen memory must be tested.
- For a move to Azure Functions, the program does not search for the infrastructure and pipeline files
  that name the VM. The report says so.
- For a move to a VM, no files are written.

About running it:

- **`repoPath` can name any folder on this computer.** That is fine for a command that you run yourself.
  It must be limited to one place before this is offered through a web address.
- **One run at a time**: two runs would open the same document index.
- `LOCATOR_MAX_PROMPT_TOKENS` makes only the file search smaller, not the decision and not the code
  check.
- Groq's free account has small limits, listed under [set up](#set-up). In the measured runs, one decision
  request had about 2,600 to 5,600 input tokens. The longest was for `quotes-vm-10`, which can be moved to
  Azure Functions. The code check also sends the whole app. So expect waiting or refused calls.
- A local model needs a context window (the most text it can read at once) that holds the whole request.

## The measurement

**This section covers only the seven VM examples, from before turning off, moves and Function apps
were added.** All fourteen examples have not been measured yet.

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
