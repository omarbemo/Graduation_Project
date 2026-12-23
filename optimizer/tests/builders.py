"""Made-up backend data and a scripted model for tests."""
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from optimizer.models import FunctionLoad, ReviewItem, VmLoad

VM_ID = ("/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/prod-rg"
         "/providers/Microsoft.Compute/virtualMachines/web-vm-01")


def metric(name, samples=168, **statistics):
    return {"name": name, "available": True,
            "statistics": {"sampleCount": samples, **statistics}}


def window(metrics, hours=168):
    """One metrics[] entry; the window starts on 1 December."""
    day, hour = divmod(hours, 24)
    return {"resourceId": "vm-1", "azureResourceId": VM_ID,
            "window": {"from": "2026-12-01T00:00:00.000Z",
                       "to": f"2026-12-{1 + day:02}T{hour:02}:00:00.000Z"},
            "metrics": metrics}


def good_metrics():
    return [metric("Percentage CPU", p95=18),
            metric("Available Memory Percentage", min=74)]


def vm_payload(**changes) -> dict:
    """One D4s_v5 VM with 7 days of data. `changes` overwrite resource fields."""
    resource = {
        "id": "vm-1", "azureResourceId": VM_ID, "name": "web-vm-01",
        "type": "Microsoft.Compute/virtualMachines", "region": "eastus",
        "vmSize": "Standard_D4s_v5", "deletedAt": None,
        "properties": {"hardwareProfile": {"vmSize": "Standard_D4s_v5"},
                       "storageProfile": {"osDisk": {"osType": "Linux"}}},
        **changes,
    }
    return {"resources": [resource], "metrics": [window(good_metrics())],
            "costs": [{"azureResourceId": VM_ID, "monthlyCost": 140.16, "currency": "USD"}]}


def vm(cpu=18, memory=26, network=None, cpu_avg=None, cpu_max=None,
       **changes) -> ReviewItem:
    """A checked Linux D4s_v5, ready to review. `changes` overwrite item fields."""
    fields = {
        "id": "vm-1", "name": "web-vm-01", "type": "Microsoft.Compute/virtualMachines",
        "region": "eastus", "azure_resource_id": VM_ID, "vm_size": "Standard_D4s_v5",
        "monthly_cost": 140.16, "currency": "USD", "hours_of_data": 168,
        "user_facing": None,
        "load": VmLoad(cpu_p95=cpu, memory_p99=memory, network_p95_mbps=network,
                       cpu_avg=cpu_avg, cpu_max=cpu_max),
        **changes,
    }
    return ReviewItem(**fields)


APP_ID = VM_ID.replace("Compute/virtualMachines/web-vm-01", "Web/sites/orders-func")
GB_HOUR = 3600 * 1_024_000          # execution units of 1 GB in use for a whole hour


def function_metrics(count=1000, units=6 * GB_HOUR, memory=200 * 2**20):
    """Hourly samples; the same figure as average, P95 and highest value."""
    return [metric("OnDemandFunctionExecutionCount", avg=count, p95=count),
            metric("OnDemandFunctionExecutionUnits", avg=units, p95=units, max=units),
            metric("MemoryWorkingSet", max=memory)]


def function_payload(metrics=None, **changes) -> dict:
    """One Flex Consumption app with 7 days of data. `changes` overwrite resource fields."""
    resource = {
        "id": "app-1", "azureResourceId": APP_ID, "name": "orders-func",
        "type": "Microsoft.Web/sites", "kind": "functionapp,linux", "region": "eastus",
        "properties": {"plan": "FlexConsumption", "instanceMemoryMB": 2048,
                       "alwaysReady": []},
        **changes,
    }
    entry = window(function_metrics() if metrics is None else metrics)
    entry.update(resourceId="app-1", azureResourceId=APP_ID)
    return {"resources": [resource], "metrics": [entry],
            "costs": [{"azureResourceId": APP_ID, "monthlyCost": 100, "currency": "USD"}]}


def function_app(gb_seconds=15_768_000, executions=0, busy_gb=6, memory=200,
                 instance=2048, busiest_gb="as busy_gb", average_gb=None,
                 **changes) -> ReviewItem:
    """A checked Flex app without a bill, as busy all day unless told otherwise.
    `changes` overwrite item fields."""
    fields = {
        "id": "app-1", "name": "orders-func", "type": "Microsoft.Web/sites",
        "kind": "function_app", "region": "eastus", "azure_resource_id": APP_ID,
        "hours_of_data": 168, "instance_memory_mb": instance,
        "function_load": FunctionLoad(executions_month=executions,
                                      gb_seconds_month=gb_seconds,
                                      average_gb=busy_gb if average_gb is None else average_gb,
                                      busy_gb=busy_gb, memory_mb=memory,
                                      busiest_gb=(busy_gb if busiest_gb == "as busy_gb"
                                                  else busiest_gb)),
        **changes,
    }
    return ReviewItem(**fields)


FAILS = "<fails>"       # a Scripted reply that raises instead


class Scripted(FakeListChatModel):
    """Gives the replies in turn and remembers what it was sent."""
    seen: list = []

    def _call(self, messages, *args, **kwargs):
        self.seen.append(list(messages))
        reply = super()._call(messages, *args, **kwargs)
        if reply == FAILS:
            raise ConnectionError("secret detail")
        return reply
