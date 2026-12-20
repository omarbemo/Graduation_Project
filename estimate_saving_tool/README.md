# Savings estimator

From this directory run `../.venv/bin/python run_example.py` to generate
`example/modified.json` and `example/changes.json`. The inputs are resources.json,
metrics.json and model_bill.csv in example/. Edit RESIZES for proposed VM sizes
by UUID and RATES for East US Linux capacity and prices. The example uses
a fixed price snapshot. No Azure resources are changed.

Run `../.venv/bin/python -m unittest` from this directory.

## Interpreting savings

Resize multiplies the VM bill by target/current hourly price. This assumes the same runtime and proportional discounts. Use only eligible compute charges for that VM. Separate fixed charges, licensing and commitments before applying a price ratio. Add any new unpriced resources to the projection before relying on totals.

The 4 to 2 vCPU change would roughly double CPU utilization to 40% average and 60% peak under linear scaling. RAM also falls from 16 to 8 GiB. Collect a representative workload cycle with memory, disk, network, latency and CPU peaks and load test before resizing production.

Functions Flex scenarios assume one vCPU per 2 GiB instance, one equivalent execution per busy instance-second and unused monthly grants. Average CPU minus five percentage points gives 0.6 busy instances. Sustaining the highest observed interval requires rounding 1.2 up to two whole instances. These are sensitivity cases, not statistical bounds. The headline uses the higher cost. For the sample rates, subtract 100,000 GB-s and 250,000 executions separately, floor each at zero and apply $0.000026/GB-s and $0.40/million executions. Storage, monitoring, networking and migration are excluded.

Prefer measured billed GB-seconds and execution counts from a pilot. The tool's function_replacements input supports execution counts, average duration and memory as an approximation. Concurrency, billing floors and other apps consuming grants can change the result.

References: [Azure retail API](https://learn.microsoft.com/rest/api/cost-management/retail-prices/azure-retail-prices), [Functions pricing](https://azure.microsoft.com/en-us/pricing/details/functions/), [Dsv5 sizes](https://learn.microsoft.com/azure/virtual-machines/sizes/general-purpose/dsv5-series).
