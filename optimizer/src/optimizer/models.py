"""Data types shared by the workflow steps."""
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel


class VmLoad(BaseModel):
    cpu_p95: float
    memory_p99: float                      # percent used
    network_p95_mbps: float | None = None
    cpu_avg: float | None = None           # percent; with cpu_max, or neither is given
    cpu_max: float | None = None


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
    first_day: date | None = None          # of the window that was used
    last_day: date | None = None
    load: VmLoad | None = None
    missing: list[str] = []                # why the data is not enough
    unsupported: str | None = None         # why this version cannot review it
    notes: list[str] = []
    raw: dict = {}


Action = Literal["keep", "modify", "migrate", "shutdown"]
CHANGES = ("modify", "migrate", "shutdown")    # the outcomes that change something


class Option(BaseModel):
    """One thing that could be done with a resource, with figures worked out by code."""
    id: str                                # "keep", "shutdown" or "resize:<size>"
    action: Action
    target: str                            # VM size, or "turned off"
    # int first, so that whole figures print as "4 vCPUs" and not "4.0 vCPUs".
    vcpus: int | float
    memory_gib: int | float
    monthly_cost: float
    saving: float                          # negative when it costs more
    best_saving: float | None = None       # the cheap case, only when the cost is a range
    expected: dict[str, float]             # percent: cpu, memory, network (if known)
    limits: dict[str, float]               # same keys
    fits: bool
    problems: list[str] = []
    assumptions: list[str] = []


class Reason(BaseModel):
    text: str                              # the model's own explanation
    passage_id: str
    quote: str                             # copied from that passage


class Decision(BaseModel):
    """What the model chose. Nothing here is trusted until it has been checked."""
    action: Action
    option_id: str
    reasons: list[Reason]
    risks: list[str] = []


Outcome = Literal["keep", "modify", "migrate", "shutdown", "insufficient_data",
                  "needs_review"]


class FileRef(BaseModel):
    path: str                              # relative to the repository
    line: int | None
    why: str


class CodeFiles(BaseModel):
    """The code related to a resource, or why there is none to show."""
    status: Literal["found", "none", "no_repo", "failed"]
    files: list[FileRef] = []
    note: str = ""


class CitedReason(BaseModel):
    """A reason whose quote was checked, with where the quote comes from."""
    text: str
    quote: str
    title: str
    url: str
    updated: str


class ReviewResult(BaseModel):
    item: ReviewItem
    outcome: Outcome
    options: list[Option] = []
    chosen: Option | None = None
    reasons: list[CitedReason] = []
    risks: list[str] = []
    files: CodeFiles | None = None         # None: not looked for
    problems: list[str] = []               # why there is no decision
    calls: int = 0                         # model calls to decide; file search not counted


class RunResult(BaseModel):
    created_at: datetime
    currency: str
    results: list[ReviewResult]
    monthly_saving: float                  # sum over the outcomes in CHANGES
