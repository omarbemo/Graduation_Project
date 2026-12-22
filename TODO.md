# To do

## Ask the backend team

- [ ] **Hourly usage.** Can you send the CPU and network value for each hour of the last 7 days, and not only the average, lowest and highest value?
  The sample file has one summary for the whole period. Without a value for each hour we cannot see that a VM is quiet at night, so the option "turn off a VM at night and on weekends" waits for this answer.
- [ ] **7 days of data.** Can every VM come with at least 7 days, with one sample per hour? The sample file has 3 hours, which is too little for any advice.
- [ ] **Memory.** Can you send the lowest value (or p1) of `Available Memory Percentage` or `Available Memory Bytes`? The sample file has CPU only, and we need both.
- [ ] **Network.** Can you send `Network Out Total` as well? It is not required, but without it the report says that the network was not checked.
- [ ] **Cost.** Can you send the monthly cost of each VM for compute only (without disks and IP addresses), with its `azureResourceId` and the currency? Our calculation scales the whole amount, so a bill that includes disks makes the saving look too big.
- [ ] **People or not.** Do you know whether people use a VM directly (`userFacing`: true or false)? When it is missing, we use the stricter limits.
- [ ] **Tags and system.** Can you send the VM's tags, its operating system and its licence type? A tag such as "disaster recovery" can change the advice, and Windows has another price.
- [ ] **Code.** Which VMs have a GitHub repository, and can you send its link? The program reads a folder, not a link, so one of us has to download the repository first.

## Next steps for us

1. [ ] Finish the VM size part.
2. [ ] Add "turn off a VM nobody uses".
3. [ ] Add the move from a VM to Azure Functions, with the code from the `Migration` branch.
4. [ ] Add changes to Function apps, and moves from a Function app to a VM.

Waiting for the backend team: "turn off a VM at night and on weekends".
