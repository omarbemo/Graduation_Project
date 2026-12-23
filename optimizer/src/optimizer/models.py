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


class FunctionLoad(BaseModel):
    executions_month: float
    gb_seconds_month: float
    average_gb: float                      # GB in use at once, over all samples
    busy_gb: float                         # the same in the busy hour (P95)
    busiest_gb: float | None = None        # and in the busiest one, if that is known
    memory_mb: float | None = None         # highest use of one instance


class ReviewItem(BaseModel):
    """One resource from the backend, checked and ready for the next steps."""
    id: str
    name: str
    type: str
    kind: Literal["vm", "function_app"] = "vm"
    region: str
    azure_resource_id: str
    vm_size: str | None = None             # None for a Function app
    instance_memory_mb: int | None = None  # of a Function app
    windows: bool = False
    own_windows_license: bool = False      # such a VM is priced like Linux
    user_facing: bool | None = None        # None: unknown, treated as True
    repo_path: Path | None = None
    app_path: str | None = None            # the app's folder or file inside the repository
    functions_auth: Literal["function", "anonymous"] = "function"   # who may call a moved app
    monthly_cost: float | None = None      # None: no usable bill
    currency: str = "USD"
    hours_of_data: float = 0
    first_day: date | None = None          # of the window that was used
    last_day: date | None = None
    load: VmLoad | None = None
    function_load: FunctionLoad | None = None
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


class Finding(BaseModel):
    """Something in a customer's code that matters for a move to another service."""
    path: str                              # relative to the repository; "" for all of it
    line: int | None = None
    what: str                              # in plain words, for the report


class Setting(BaseModel):
    """A setting that the code reads. Its value is never known here."""
    name: str
    required: bool                         # False when the code has a default


class AppScan(BaseModel):
    """What was found in the code of a FastAPI app, without running it."""
    entry: str | None = None               # None: no app was found, and `blockers` says why
    root: str = ""                         # the folder that becomes the Function app
    module: str = ""                       # as imported from there, for example "app.main"
    app_object: str = ""
    files: list[str] = []                  # the entry and every local module it leads to
    blockers: list[Finding] = []
    warnings: list[Finding] = []
    settings: list[Setting] = []
    digests: dict[str, str] = {}           # SHA-256 of `files` and requirements.txt as checked


class CodeCheck(BaseModel):
    """What the model found when it read the app's code before a move."""
    clear: bool                            # it read all of the code and found nothing
    blockers: list[Finding]
    problem: str = ""                      # why the code could not be checked
    calls: int                             # model calls, also those that failed


class Move(BaseModel):
    """The files of a move to Azure Functions, and what has to be done with them."""
    name: str                              # the Function app's, and the move's folder
    root: str                              # AppScan.root
    auth: str                              # ReviewItem.functions_auth
    files: dict[str, str]                  # new text by path in the repository
    configuration: dict                    # the settings, as the settings form reads them
    plan: dict                             # the steps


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
    scan: AppScan | None = None            # of a VM's app; None without a repository
    code_checked: bool = False             # the model read the code and found no blocker
    move: Move | None = None               # only for a move to Azure Functions
    problems: list[str] = []               # why there is no decision
    calls: int = 0                         # model calls, also to check the code; not the
                                           # ones of the file search


class RunResult(BaseModel):
    created_at: datetime
    currency: str
    results: list[ReviewResult]
    monthly_saving: float                  # sum over the outcomes in CHANGES
