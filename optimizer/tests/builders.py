"""Made-up backend data and a scripted model for tests."""
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from optimizer.models import ReviewItem, VmLoad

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
