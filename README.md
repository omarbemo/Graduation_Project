# Graduation Project

This project looks at how busy Azure virtual machines are and proposes which of them to
resize, with the money, the reasons from Microsoft's documents and the code files to look at.
It changes nothing in Azure.

![The workflow in seven steps: check the data, calculate the options, search Microsoft's guidance, decide, check the answer, find the related files, write the report](docs/images/workflow.png)

## How it works

The backend sends one JSON file. Steps 1 to 6 run for one virtual machine at a time.

1. **Check the data** (normal code): is this a virtual machine the program supports, with at
   least 7 days of CPU and memory data?
2. **Calculate the options** (normal code): for each size that could replace this one, the
   price, the saving or extra cost, and the expected load compared with the limits.
3. **Search Microsoft's guidance** (Mini-RAG): find up to 8 passages about choosing a size
   and about when not to resize.
4. **Decide** (the AI model): pick one of the options and give quotes from the passages as
   reasons.
5. **Check the answer** (normal code): is each quote in the passage it names, is every number
   one the model was given, and does the chosen size fit the limits? If not, the model is
   told what is wrong. It gets at most 3 calls.
6. **Find the related files** (the resource locator, which also uses the AI model): only for
   a proposed change, and only if the input names a code repository.
7. **Write the report** (normal code): `report.pdf` for people and `results.json` for
   programs, with all virtual machines together.

Each virtual machine ends with one of four results:

- **Change** (`modify` in the files): another size is proposed, with what it saves or costs.
- **Keep:** the model chose today's size. The report warns if the VM is over a limit today.
- **Not enough data:** there is less than 7 days of CPU or memory data. The model is not
  asked.
- **Needs a person:** no answer passed the checks in 3 calls, the resource is not a
  supported VM, the document search found nothing, or the review stopped with an error.

## The three folders

| Folder | What it is |
|--------|------------|
| [`optimizer/`](optimizer/) | The workflow above: the calculator, the checks, the model's decision and the report. Start here. |
| [`resource_locator/`](resource_locator/) | Resource-to-code locator. It takes one Azure resource as JSON and a local checkout of a repo, and returns the files that define, deploy or implement that resource, with evidence for each file. It also answers free-text questions about a repo (`POST /ask`). |
| [`Mini-RAG/`](Mini-RAG/) | Retrieval module: hybrid search (dense embeddings and BM25, fused with RRF, then an ONNX reranker) over uploaded documents. It also has `doc_index`, which searches guidance pages, and `repo_index`, an incremental code indexer for whole repositories. |

## How they connect

- `optimizer` uses both other folders as Python libraries. `Mini-RAG`'s `doc_index` finds
  the passages in step 3. `resource_locator` finds the files in step 6, and its model setup
  and `.env` file are shared.
- The locator can also use Mini-RAG by itself. When it cannot find a resource by its name,
  an AI search takes over. With `LOCATOR_RAG=1`, that search starts from files that
  `repo_index` finds by meaning.

## Run the whole workflow

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/),
[ripgrep](https://github.com/BurntSushi/ripgrep) and an NVIDIA API key.

1. Copy `resource_locator/.env.example` to `resource_locator/.env` (if you do not have it
   yet) and put your key on the `NVIDIA_API_KEY=` line. Git ignores that file.
2. Run:

```bash
cd optimizer
uv run python -m optimizer docs
uv run --extra nvidia python -m optimizer run examples/resources.json --out out --llm nvidia
```

The report is `optimizer/out/report.pdf`. The input format, the limits, what is sent to the
model's service and how good the decisions were are in
[`optimizer/README.md`](optimizer/README.md).

## Tests

Each folder is a separate uv project with its own tests. From the main folder:

```bash
cd optimizer && uv run pytest -q
cd ../resource_locator && uv sync --inexact && uv run pytest -q
cd ../Mini-RAG && uv sync --inexact && uv run pytest -q
```

To use search by meaning in the locator on its own, add Mini-RAG for one command. This
leaves the locator's locked packages as they are:

```bash
cd resource_locator
export LOCATOR_RAG=1
uv run --with-editable ../Mini-RAG python scripts/demo.py --rag
```

The first time, this downloads the search models. A traceback from Qdrant can appear when
the program ends; the result above it is complete. For the server, add the same
`--with-editable ../Mini-RAG` to the command in the locator's README (a single worker).
The settings are in [`resource_locator/README.md`](resource_locator/README.md), section
"Semantic search with Mini-RAG".

## Authors

- Omar Bassam
- omartarek2423
