# To do

## Ask the backend team

What each field looks like, with a complete example, is in
[`optimizer/README.md`](optimizer/README.md#input).

For all resources:

- [ ] **Hourly usage.** Can you send the CPU and network value for each hour of the last 7 days, and not only the average, lowest and highest value?
  The sample file that we got from you (not in this repository) has one summary for the whole period. Without a value for each hour we cannot see that a VM is quiet at night, so the option "turn off a VM at night and on weekends" waits for this answer.
- [ ] **7 days of data.** Can every VM and every Function app come with at least 7 days, with one sample per hour? The sample file has 3 hours, which is too little for any advice.
- [ ] **How the samples come.** How far apart are they? And if an hour had no use, does it come as 0 or not at all?
  We work out the time between two samples from their number, and we need at least 84 of them. If quiet hours are left out, an app that is used little can look as if it has too little data. Samples more than one hour apart look the same as missing hours, so the program reads them as hourly samples with gaps.
- [ ] **Cost.** Can you send the monthly cost of each VM and Function app for compute only (without disks, IP addresses and storage), with its `azureResourceId` and the currency? Our calculation scales the whole amount, so a bill that includes disks makes the saving look too big.
- [ ] **People or not.** Do you know whether people use a resource directly (`userFacing`: true or false)? When it is missing, we use the stricter limits.
- [ ] **Tags.** Can you send the tags? A tag such as "disaster recovery" can change the advice.
- [ ] **Code.** Which resources have a GitHub repository, and can you send its link? The program reads a folder, not a link, so one of us has to download the repository first. Without the code, no move can be proposed.

For VMs:

- [ ] **Average and highest CPU.** Can you send `avg` and `max` of `Percentage CPU`, next to `p95`? Without both, "turn off" and the move to Azure Functions are not offered.
- [ ] **Memory.** Can you send the lowest value (or p1) of `Available Memory Percentage` or `Available Memory Bytes`? The sample file has CPU only, and we need both.
- [ ] **Requests.** For a VM with a web app: how many requests come in an hour, and how long do they take (average and highest)? Without this, the cost of a move to Azure Functions is worked out from CPU use only. That does not show requests that wait, for example for a database, and they cost money too. The input has no field for this yet.
- [ ] **Network.** Can you send `Network Out Total` as well? Without it "turn off" is not offered, because a VM that only sends data would look unused. For another size it is not required, but the report then says that the network was not checked.
- [ ] **Operating system.** Can you send the operating system and the licence type? Windows has another price.
- [ ] **Data disks.** Can you send how many data disks a VM has, and their speed? A smaller size can allow fewer disks and less disk speed. The program does not check this today, so a person has to.
- [ ] **Where the app is (`appPath`).** If a repository has several apps, can you send the file or folder of the one that runs on this VM? The program finds a single app by itself. With several it cannot know which one is meant, and no move can be chosen.
- [ ] **Who may call a moved app (`functionsAuth`).** Should each caller need a key (`function`), or does the app check its users itself (`anonymous`)? Without an answer we use `function`, so today's users are refused until they have a key.

For Function apps:

- [ ] **Settings.** Can you send `kind`, the plan and `instanceMemoryMB`? We support the Flex Consumption plan only. Without these three, an app is not reviewed.
- [ ] **Always-ready instances.** Does the app have instances that Azure keeps running all day? Can you send the list `alwaysReady`, and an empty list if there are none? The metrics that begin with `AlwaysReady` also help. An app that has such instances is not reviewed. If we do not know, the report says that its figures may not hold.
- [ ] **Metrics.** Can you send these three? The first two are required. Are the units the ones below?
  - `OnDemandFunctionExecutionCount`: `avg` and `p95` of the executions in one sample.
  - `OnDemandFunctionExecutionUnits`: `avg`, `p95` and `max` of the megabyte-milliseconds in one sample. Without `max`, no move to a VM can be chosen. We count 1,024,000 of them as one GB-second. With another unit, every cost would be wrong.
  - `MemoryWorkingSet`: `max`, in bytes, of one instance. Without it, a smaller memory size cannot be chosen.

## Next steps for us

- [x] Finish the VM size part.
- [x] Add "turn off a VM nobody uses".
- [x] Add the move from a VM to Azure Functions, with the code from the `Migration` branch.
- [x] Add changes to Function apps, and moves from a Function app to a VM.
- [x] Measure the decisions on all fourteen examples.
- [ ] Choose the production model (GLM or a frontier model, one of the strongest models that exist) and the contract, including what it says about customer code. Then measure it with `evaluate --runs 3`: the free accounts allowed only one run per model, so we do not know how much the answers of one model vary. OpenRouter is connected (`--llm openrouter`). The free services are used for testing only.
- [ ] Review the instructions to the model again with the production model, on examples that were not used before. They were adjusted while testing with small, free models.
- [ ] Let the model ask for more before it decides, at most five times: another calculation, or another search in the documents. Compare the number of right decisions before and after, and keep it only if that number rises. It was postponed because the free limits do not allow a fair comparison.
- [ ] When the model's JSON is not complete (for example a bracket is missing), say exactly that in the correction. Today it only says that there is no JSON object with a "final" object in it, and a small model then failed three times (`optimizer/src/optimizer/decision.py`).
- [ ] Try a local model (`--llm ollama`), for customers whose code must not go to an outside service. This path has not been tested.
- [ ] Limit `repoPath` to one folder before the program is offered through a web address. Today it can name any folder on the computer.
- [ ] A file of the app with `secret` in its name is not opened, and that is only a warning. It should rule a move out, or a person should confirm it (`optimizer/src/optimizer/code_scan.py`).
- [ ] Print Arabic and other letters in the PDF. Today they show as `?`, for example in a tag (`optimizer/src/optimizer/report.py`).
- [ ] When a service's daily limit is used up, stop at once and say so. Today the program waits and asks again, for every resource (`optimizer/src/optimizer/waiting.py`).

Waiting for the backend team: "turn off a VM at night and on weekends".
