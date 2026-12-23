# Graduation Project: Azure Resource Optimizer

This project looks at how busy Azure resources are and proposes what to do with each one:
keep it, change its size, turn it off or move it. It reviews virtual machines (VMs), which are
rented computers, and Function apps, which are programs that Azure runs only when they are
called. Each proposal shows the money, gives quotes from Microsoft's documentation as reasons,
and names the code files to look at or adds the new files for a move.

**It changes nothing in Azure.** The result is a report, and a person decides.

## How it works

![The workflow in nine steps. Code checks the data, scans the app's code and calculates the options. Mini-RAG searches Microsoft's guidance. The AI model picks an option and code checks the answer, with at most 3 tries. For another size, turning off or a move to a VM, the resource locator then finds the related files. For a move to Azure Functions, the AI model reads the app's code: if it finds a problem, the search and the decision start again without that move, and if not, code writes the new files. At the end, code writes the report, also for the results keep, not enough data and needs a person.](docs/images/workflow.png)

The backend, which collects the data from Azure, is another team's program and not in this repository. It sends one
JSON file. Steps 1 to 8 run for
one resource at a time. Step 9 runs once, at the end.

1. **Check the data** (code): is this a resource the program supports, with at least 7 days of
   measurements?
2. **Scan the code** (code): only if the input names a folder with the app's code. The program
   reads the code as text, never runs it, and looks for what would break in a move.
3. **Calculate the options** (code): for each option the cost from live Azure prices, the
   saving or extra cost, and whether it stays inside the limits.
4. **Search Microsoft's guidance** (Mini-RAG): find passages with the rules for these options,
   and passages that say when not to follow them.
5. **Decide** (AI model): pick one option and quote the passages as reasons.
6. **Check the answer** (code): is each quote really in its passage, was every number in digits and
   date given to the model, and may this option be chosen? If not, the model is told what is
   wrong. It gets at most 3 tries.
7. One of these two, for a proposed change:
   - **Find the related files** (resource locator): for another size, turning off or a move to
     a VM, find the files that define or deploy the resource. This also needs the code folder.
   - **Read the app's code** (AI model): for a move to Azure Functions, look for problems that
     the scan missed. Code checks that each line the model points to is really there. If there
     is a problem, or the code could not be checked, the move is ruled out and the review goes
     back to step 4. This happens at most once.
8. **Write the new files** (code): only for a move to Azure Functions. The changed code, the
   list of settings to fill in, and the steps of the move.
9. **Write the report** (code): `report.pdf` for people and `results.json` for programs, with
   all resources together.

## The possible results

| Result | In `results.json` | Meaning |
|--------|-------------------|---------|
| Change the size | `modify` | Another VM size, or another memory size for a Function app |
| Turn off | `shutdown` | Nothing seems to use this VM |
| Move to Azure Functions | `migrate` | The VM's app can run as a Function app. The new files are written |
| Move to a VM | `migrate` | A VM is cheaper for this Function app. Its code must be changed by hand |
| Keep | `keep` | The model chose today's setup. The report warns if a limit is exceeded today |
| Not enough data | `insufficient_data` | Less than 7 days of the needed measurements. The model is not asked |
| Needs a person | `needs_review` | No answer passed the checks, the resource is not supported, a price or guidance was missing, the code changed during the review, or the review stopped with an error |

## How the documents are embedded and searched

An AI model can make up a rule. So the program gives it passages from Microsoft's own pages,
and every reason must quote one of them. Finding fitting passages and giving them to a model
is called retrieval-augmented generation (RAG).

![How the documents are embedded and searched. Before, once: download Microsoft's pages, cut them into passages, turn the meaning of each passage into 384 numbers, list its words, and store all of it in an index on this computer. Then, for each resource: write the questions, search by meaning and by words, join the two lists, let a second model read and sort the best 15, and give the best passages to the AI. An example shows how a passage with Microsoft's exceptions keeps a standby VM from being made smaller.](docs/images/documents.png)

- **The pages:** ten pages from Microsoft Learn about VMs, Azure Functions and their costs.
  They are listed in [`sources.json`](optimizer/src/optimizer/data/sources.json).
- **Passages:** each page is cut at its headings into passages of at most 1,500 characters.
- **Search by meaning:** a small model, `BAAI/bge-small-en-v1.5`, turns each passage into 384
  numbers. This is called embedding. Texts with a similar meaning get similar numbers.
- **Search by words:** BM25, a classic formula, scores the words that a question and a passage
  share. It finds exact terms that the search by meaning can miss.
- **Joining the two lists:** a passage gets points for its place in each list, 1 / (60 + place),
  and the points are added. This is called reciprocal rank fusion (RRF).
- **Sorting again:** a second, slower model, `bge-reranker-v2-m3`, reads the question together
  with each of the best 15 passages and gives the final order.

The model then gets the best 5 passages with rules and the best 3 with exceptions. When turning
off is an option it gets up to 3 more, and when a move can be chosen up to 6 more: 3 for the
move and 3 against it. The index and both search models run on your own computer.

## The three folders

| Folder | What it is |
|--------|------------|
| [`optimizer/`](optimizer/) | The workflow above: the calculator, the checks, the decision, the files of a move and the report. Start here. |
| [`Mini-RAG/`](Mini-RAG/) | The search module. `doc_index` searches the guidance pages, and `repo_index` searches the code of a repository. |
| [`resource_locator/`](resource_locator/) | Takes one Azure resource and a folder with code, and returns the files that define, deploy or implement that resource, with evidence for each file. It can also answer questions about a repository. |

How they work together:

- `optimizer` uses the other two as Python libraries: Mini-RAG's `doc_index` for the search in
  step 4, and the locator to find the related files in step 7.
- `optimizer` also takes its model setup and the file with the keys, `resource_locator/.env`,
  from the locator.
- The locator can use Mini-RAG too. With `LOCATOR_RAG=1`, it starts from files that
  `repo_index` finds by meaning when the name of a resource is in no file.

## Workflow and agent

Both words are used for programs with an AI model, and this project has one of each. Both are
built with LangGraph, a library that connects steps into a graph.

- **The optimizer is a workflow.** Its steps and their order are fixed in code. The model
  answers one question at a time, and code checks each answer.
- **The locator has an agent in it.** Here the model chooses its own next step. It can read a
  file, search for a text or list a folder, as often as it needs, up to a limit of 25 steps
  (15 when neither the resource's name nor a pattern that builds it is in the files). It cannot change
  anything.

## Quick start

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) (installs the packages),
[ripgrep](https://github.com/BurntSushi/ripgrep) (searches files) and an API key from
[Groq](https://console.groq.com/keys), whose service runs the AI model. A free account is enough
for a test, but it has [small daily limits](optimizer/README.md#set-up). The free models are used
for testing only. For production, GLM or a frontier model (one of the strongest models that exist)
will be connected.

1. Clone this repository. As long as this branch is not merged into `main`, name it:
   `git clone -b azure-cost-optimizer https://github.com/omarbemo/Graduation_Project.git`
2. Copy `resource_locator/.env.example` to `resource_locator/.env` and put your key on the
   `GROQ_API_KEY=` line. Git ignores that file.
3. Download the guidance pages and build the index. The first time, this also downloads the two
   search models, about 700 MB.
4. Review the fourteen made-up examples.

```bash
cd optimizer
uv run python -m optimizer docs
uv run --extra groq python -m optimizer run examples/resources.json --out out --llm groq
```

The report is `optimizer/out/report.pdf`. If a run wrote the files of a move, the next run needs
another `--out` folder, so that they never mix.

With `--llm groq`, data about the resources and code from their folders are sent to Groq. Before a move to Azure
Functions that is all the Python code of the app, and not every password in it is hidden. So use a free service only
with made-up data. See [what leaves your computer](optimizer/README.md#what-leaves-your-computer). The input format, the
limits and all commands are also in [`optimizer/README.md`](optimizer/README.md).

## Measured results

On 2026-12-23 two free test models reviewed the fourteen made-up examples, and then eight new examples
that no model had seen before the instructions were final. Each model reviewed each example once.

| | The 14 examples | The 8 new ones |
|---|---|---|
| `nemotron-3.5-super-vl` (OpenRouter) | 13 of 14 | 8 of 8 |
| `gpt-oss-20b` (Groq), a small model | 12 of 14 | 6 of 8 |
| A simple rule without a model: the cheapest option that fits (two ways to count the saving) | 11 or 12 of 14 | 3 or 4 of 8 |

- **What the model adds is reading.** Four of the new examples have a tag that changes the answer, and the
  simple rule cannot read. Among the fourteen, it would shrink the server that stands by for a
  disaster and turn off the server that goes live next month. Both models kept these two running.
- **The documents matter in such cases.** We took away the passages that name these exceptions. Then a
  third model (`gpt-oss-120b`) shrank the first server and turned off the second one, three times out of three.
- **The small model did not act on two tags in the new examples** ("load test on this size until end of March"
  and "the disk speed of this size, not its CPU") and proposed a smaller size. So compare each proposal with the resource's tags, which the report shows.
- **A model can also miss what the rule finds.** Each model missed one move that saves money and that the simple
  rule chose.

This is a small test with made-up data. We changed some instructions after we had seen misses on the 14
examples, so their count is a little too friendly. It does not show how often the advice is right for real
resources. All decisions, misses and quotes are in [the measurement](optimizer/README.md#the-measurement).

## Tests

Each folder is a separate uv project with its own tests. From the main folder:

```bash
cd optimizer && uv run pytest -q
cd ../resource_locator && uv sync --inexact && uv run pytest -q
cd ../Mini-RAG && uv sync --inexact && uv run pytest -q
```

The locator and Mini-RAG can also be used on their own. See
[the locator's README](resource_locator/README.md) and [Mini-RAG's README](Mini-RAG/README.md).

## Authors

- **Omar Bassam:** Mini-RAG, the resource locator, and the optimizer, which joins the work of both authors.
- **omartarek2423:** on the `Lnagraph` branch, the first LangGraph workflow for VM costs, with live Azure prices, the
  PDF report and the method that prices a load on Azure Functions. On the `Migration` branch, the generator for the
  files of a move, the steps of a move, the settings form and the example `orders-app`.
