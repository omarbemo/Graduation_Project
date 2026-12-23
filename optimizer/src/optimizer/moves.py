"""The files of a move to Azure Functions, made from what the code scan found.

The adapter, the settings list, the step plan and the ZIP come from the planner on
the Migration branch. Nothing of the customer's code is imported or run.
"""
import hashlib
import json
import posixpath
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.utils import canonicalize_name

from ai_service.locator.safety import is_readable
from optimizer.decision import names_subscription, printable
from optimizer.models import AppScan, Move, Option, ReviewItem, Setting

FUNCTIONS_PACKAGE = "azure-functions>=1.21,<2"
PACKAGE_NAME = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
LONGEST_NAME = 60                     # of a Function app
SUFFIX = "-func"


def app_name(name: str) -> str:
    """A Function app name, which also serves as the name of the move's folder."""
    words = "-".join(re.findall(r"[a-z0-9]+", name.lower())).removesuffix(SUFFIX)
    if not words[:1].isalpha():
        words = f"app-{words}" if words else "app"
    return words[:LONGEST_NAME - len(SUFFIX)].rstrip("-") + SUFFIX


def build_move(item: ReviewItem, option: Option, scan: AppScan) -> Move:
    """The new files, the settings to fill in and the steps. Changes nothing."""
    if scan.entry is None or scan.blockers:
        raise ValueError("an app with a blocker cannot be moved")
    repo = item.repo_path.resolve()
    requirements = posixpath.join(scan.root, "requirements.txt")
    # What was read, so that the first step can tell whether the code has changed since.
    read = {path: checked(repo, path) for path in [*scan.files, requirements]}

    level = item.functions_auth.upper()
    adapter = (f"import azure.functions as func\nfrom {scan.module} import {scan.app_object} "
               "as api\n\n"
               f"app = func.AsgiFunctionApp(app=api, http_auth_level=func.AuthLevel.{level})\n")
    compile(adapter, "function_app.py", "exec")
    host = {"version": "2.0", "extensions": {"http": {"routePrefix": ""}}}
    files = {posixpath.join(scan.root, "function_app.py"): adapter,
             posixpath.join(scan.root, "host.json"): json.dumps(host, indent=2) + "\n"}
    packages = _with_functions(read[requirements].decode("utf-8-sig"))
    if packages:
        files[requirements] = packages

    # A name that gives away the subscription must not live on in the app's name.
    name = app_name("" if names_subscription(item, item.name) else item.name)
    return Move(
        name=name, root=scan.root, auth=item.functions_auth, files=files,
        configuration=dict(resourceName=name,
                           environmentVariables=[field(s) for s in scan.settings],
                           allowAdditionalKeys=True, requiresConfigurationReview=True),
        plan=_plan(item, option, scan.root or ".", name, read, files))


def write_move(move: Move, folder: Path) -> None:
    """Into a new folder, so that the files of two moves never mix."""
    folder.mkdir(parents=True)
    written = {f"code_changes/{path}": text for path, text in move.files.items()}
    written["required_configuration.json"] = json.dumps(move.configuration, indent=2) + "\n"
    written["execution_plan.json"] = json.dumps(move.plan, indent=2) + "\n"
    with ZipFile(folder / "move.zip", "w", ZIP_DEFLATED) as archive:
        for path, text in sorted(written.items()):
            file = folder / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(text.encode())       # bytes: line endings stay as they are
            archive.write(file, path)


def checked(repo: Path, path: str) -> bytes:
    """A file of the repository, not reached through a link."""
    file = repo / path
    if file.resolve() != file or not is_readable(file):
        raise ValueError("a file of the app can no longer be read")
    return file.read_bytes()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def field(setting: Setting) -> dict:
    """How the settings form asks for one setting. Its value is never known here."""
    name = setting.name
    port = name.upper().endswith(("_PORT",)) or name.upper() == "PORT"
    secret = re.search(r"PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIAL|KEY|CONNECTION_STRING",
                       name, re.I)
    sensitive = bool(secret) or not (
        port or name.upper().endswith(("_HOST", "_USER", "_USERNAME", "_NAME")))
    item = dict(key=name, label=name.replace("_", " ").title(), required=setting.required,
                source="USER", sensitive=sensitive,
                type="password" if sensitive else "integer" if port else "string")
    if port and not sensitive:
        item["validation"] = {"min": 1, "max": 65535}
    return item


def _with_functions(text: str) -> str | None:
    """requirements.txt with the Functions package added, or None when it is listed."""
    for line in text.splitlines():
        found = PACKAGE_NAME.match(line)
        if found and canonicalize_name(found[1]) == "azure-functions":
            return None
    end = "\r\n" if "\r\n" in text else "\n"
    if text and not text.endswith(("\n", "\r")):
        text += end
    return f"{text}{FUNCTIONS_PACKAGE}{end}"


def _plan(item: ReviewItem, option: Option, root: str, app: str,
          read: dict[str, bytes], files: dict[str, str]) -> dict:
    """The steps for a person or the backend. Nothing here runs them."""
    vm = printable(item, item.id)
    steps = []

    def step(name, requires, approval=False, **params):
        steps.append(dict(id=name, action=name, dependsOn=requires,
                          requiresApproval=approval, parameters=params))

    step("VERIFY_REPOSITORY", [], files={p: digest(data) for p, data in read.items()},
         requireCleanCheckout=True)
    step("CREATE_PULL_REQUEST", ["VERIFY_REPOSITORY"], True,
         files=[dict(path=p, sha256=digest(text.encode()),
                     operation="MODIFY" if p in read else "CREATE")
                for p, text in files.items()])
    step("ISOLATED_BUILD_AND_TEST", ["CREATE_PULL_REQUEST"], root=root,
         tests=["unit", "route parity", "authentication"], secretsAllowed=False)
    step("VERIFY_APPROVED_COMMIT", ["ISOLATED_BUILD_AND_TEST"], True)
    step("VALIDATE_CONFIGURATION", ["VERIFY_APPROVED_COMMIT"],
         schema="required_configuration.json")
    step("PROVISION_FLEX_APP", ["VALIDATE_CONFIGURATION"], True, app=app,
         region=printable(item, item.region),
         instanceMemoryMB=int(option.id.rsplit("-", 1)[1]),      # "functions:flex-512"
         prerequisites=["name availability", "supported Python version", "storage",
                        "identity", "network access"])
    step("BIND_APP_SETTINGS", ["PROVISION_FLEX_APP"], secretSource="BACKEND_VAULT")
    step("DEPLOY_APPROVED_APPLICATION", ["BIND_APP_SETTINGS"], root=root,
         source="FULL_APPROVED_APPLICATION", build="REMOTE", method="ONE_DEPLOY")
    step("VERIFY_PILOT", ["DEPLOY_APPROVED_APPLICATION"],
         checks=["API contracts", "authorization", "dependencies", "latency",
                 "measured bill", "rollback readiness"])
    step("SWITCH_TRAFFIC", ["VERIFY_PILOT"], True, rollback="RESTORE_PREVIOUS_ROUTING")
    step("MONITOR", ["SWITCH_TRAFFIC"], rollback="RESTORE_PREVIOUS_ROUTING")
    step("DEALLOCATE_VM", ["MONITOR"], True, resourceId=vm,
         rollback="START_VM_AND_VERIFY_BEFORE_RESTORING_ROUTE")
    return dict(planVersion=1, status="REVIEW_REQUIRED", sourceResourceId=vm, target=app,
                onFailure="STOP_AND_REVIEW", steps=steps)
