# Azure cost tools

Run both commands from the tools directory with Python 3.13.

```sh
.venv/bin/python estimate_saving_tool/run_example.py
.venv/bin/python pdf_generator_tool/generate_report.py
```

The estimator reads the inventory, separate CPU metrics and model bill in
estimate_saving_tool/example. It writes modified.json and changes.json there.
The offline example evaluates configured resize proposals. It uses a snapshot
of East US Linux prices and assumes 730 hours of runtime.

The PDF tool accepts --original, --modified and --changes paths, defaulting
to resources.json, modified.json and changes.json in the example folder.
Use --output to override pdf_generator_tool/report.pdf. The report supports
VM resizes and requires the same resource IDs in both inventories.

For a new environment run python3 -m venv .venv then
.venv/bin/python -m pip install -r requirements.txt.

## LangGraph workflow

Run from /Users/omar/tools with the Mini-RAG checkout present.

```sh
.venv/bin/python workflow.py
.venv/bin/python -m unittest test_workflow
```

```mermaid
flowchart LR
  Start --> estimate_savings
  estimate_savings -->|Changes| mini_rag
  estimate_savings -->|Unchanged| generate_pdf
  mini_rag --> generate_pdf --> End
```

The compiled graph is available as workflow.graph. The default uses the example
VM proposal and the estimator's offline East US Linux rate snapshot. It retrieves
one passage per change using Mini-RAG's BM25 encoder and temporary in-memory
Qdrant. Use --knowledge path/to/guide.md for a different paragraph-separated
guide. The example guide is local sample text. Retrieval supplies cited context
only. No LLM, automatic resize selection or Azure deployment occurs.

For hybrid retrieval, start Mini-RAG and index your documents according to
Mini-RAG/README.md. Supply the indexed project ID in place of 123.

```sh
.venv/bin/python workflow.py --project 123 --api http://127.0.0.1:8000
```

This sends a query with the VM sizes and capacity terms to the search endpoint
with reranking enabled. Errors stop the run. The server's configured providers
may process the query. Retrieved passages are copied into changes.json and
report.pdf. Use a project appropriate for the report audience.

--directory points to a folder containing resources.json, metrics.json and
model_bill.csv. --resizes accepts a JSON object mapping UUIDs to target sizes,
for example --resizes '{"b7560491-2fc8-4ff6-9a43-f991178026c5":"Standard_D2s_v5"}'.
Use --resizes '{}' to test the unchanged branch. --output defaults to output/
and replaces modified.json, changes.json and report.pdf on each successful run.

## FastAPI VM to Azure Functions

The migration branch uses the existing locator contract, Python AST analysis,
a deterministic FastAPI adapter template, the Functions cost estimator, Mini-RAG
guidance and a migration PDF. It does not run customer code or use Azure tokens.

From the project root install requirements.txt into .venv, then run the offline
example with a fresh output path. The supplied locator.json is an example response.

```sh
.venv/bin/python workflow.py \
  --migrate b7560491-2fc8-4ff6-9a43-f991178026c5 \
  --target web-vm-01-func --repo migration_example/repo \
  --locator migration_example/locator.json --example-rates \
  --output "$(mktemp -d)/review"
```

Use --directory for resources.json, metrics.json and model_bill.csv. Replace
--locator with --locator-url http://127.0.0.1:8001 for an existing trusted
locator service with an injected chat model and LOCATOR_REPO_ROOT configured.
Use a clean, immutable checkout visible at the same path to both services.
Check the locator's model provider and repository access policy first.
Omit --example-rates for retail USD pricing and supply --vcpus for other
VM sizes. Pass --project to use an indexed Mini-RAG project. Guidance is
advisory. Do not give the graph credentials or filled-in settings.

### Backend handoff

* optimization_result.zip is a review bundle. Validate paths and hashes against
  a trusted checkout, pin the base commit and reject stale or unapproved edits.
  code_changes contains full replacement files at repository-relative paths.
  Apply them to a new branch and open a PR. Never deploy this ZIP directly.
* Build the complete approved application from the plan's application root
  with host.json at the deployment root. Exclude local settings, secrets and
  development files. Verify Python and dependency support in an isolated worker.
* required_configuration.json contains only names and input metadata.
  Run `.venv/bin/python -m http.server 8088 --bind 127.0.0.1 --directory migration_ui`
  to preview the sample form at http://127.0.0.1:8088. Import mountConfiguration
  from migration_ui/configuration.mjs in the actual frontend. Pass a container,
  the approved schema and an async save(values) callback that posts over HTTPS
  to your authenticated backend and rejects on failure. The preview has no save
  callback. Enforce key, type, authorization and reserved-setting rules server-side.
  Resolve secrets through the backend vault. Never include them in AI state or logs.
* execution_plan.json is a proposal. Independently authorize each operation,
  pin the approved revision, configure storage, identity, networking and access,
  test API and auth parity (the adapter requires a function key), and verify costs.
  The proposed deallocated VM in modified.json is an end state only. Retain the
  original VM through cutover and monitoring. Require approval before stopping it.
* The example uses CPU scenarios, not a savings guarantee. The cost estimate
  excludes overlapping deployments and noncompute costs.

### Supported inputs and checks

One VM, one directly declared FastAPI app, HTTP routes and a plain requirements.txt
beside the entry module. A nested app directory must be self-contained. Review
implicit dependencies, background processes, filesystem state, sibling imports,
settings frameworks and secrets manually. Direct os.getenv, os.environ.get
and os.environ subscripts are recognized. All detected names are conservatively
required, including those with defaults. Add undiscovered keys in the form.
Existing host.json/function_app.py, ambiguous entries, dynamic configuration
keys and detected WebSocket/lifecycle hooks require manual review.

```sh
.venv/bin/python -m unittest test_workflow test_migration
(cd estimate_saving_tool && ../.venv/bin/python -m unittest)
```

Only the bundled test fixture runs in the adapter tests. The real locator
endpoint is mocked. No cloud operations, PR creation or production secret
storage are performed by this checkout.
