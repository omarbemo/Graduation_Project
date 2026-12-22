"""Data types shared by the workflow steps."""
from pathlib import Path

from pydantic import BaseModel


class VmLoad(BaseModel):
    cpu_p95: float
    memory_p99: float                      # percent used
    network_p95_mbps: float | None = None


class ReviewItem(BaseModel):
    """One resource from the backend, checked and ready for the next steps."""
    id: str
    name: str
    type: str
    region: str
    azure_resource_id: str
    vm_size: str | None = None
    windows: bool = False
    own_windows_license: bool = False      # such a VM is priced like Linux
    user_facing: bool | None = None        # None: unknown, treated as True
    repo_path: Path | None = None
    monthly_cost: float | None = None      # None: no usable bill
    currency: str = "USD"
    hours_of_data: float = 0
    load: VmLoad | None = None
    missing: list[str] = []                # why the data is not enough
    unsupported: str | None = None         # why this version cannot review it
    notes: list[str] = []
    raw: dict = {}
