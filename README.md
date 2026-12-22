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
