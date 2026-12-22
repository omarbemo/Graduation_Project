"""Static FastAPI migration planner. Never import or execute customer code."""
import ast
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path

import requests
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "resource_locator"))
from ai_service.locator.models import LocatorResult

SKIP = {"tests", "test", "__pycache__", "venv", "node_modules", "dist", "build"}
def digest(data):
    return hashlib.sha256(data).hexdigest()


def locate(state):
    inventory = json.loads((Path(state["directory"]) / "resources.json").read_text())
    matches = [r for r in inventory["resources"] if r["id"] == state["migrate"]]
    if len(matches) != 1 or matches[0]["type"].lower() != "microsoft.compute/virtualmachines":
        raise ValueError("Select one VM by resource UUID")
    vm = matches[0]
    repo = Path(state["repo"]).resolve(strict=True)
    if state.get("locator_url"):
        response = requests.post(state["locator_url"].rstrip("/") + "/locate", timeout=120,
            json=dict(resource=vm, repo_path=str(repo), allow_inferred=False,
                      change_intent="Migrate VM HTTP application to Azure Functions. Identify FastAPI entry point."))
        response.raise_for_status()
        result = LocatorResult.model_validate(response.json())
    else:
        result = LocatorResult.model_validate_json(Path(state["locator"]).read_text())
    if result.resource_id != vm["id"] or result.reason != "ok":
        raise ValueError("Locator did not confirm this resource. Manual review required.")
    return {"vm": vm, "candidates": [f.path for f in result.files]}


def checked(repo, name):
    path = Path(name)
    if path.is_absolute() or not path.parts or any(x.startswith(".") for x in path.parts):
        raise ValueError("Unsafe repository path")
    file = repo / path
    if file.resolve() != file or not file.is_file():
        raise ValueError("Missing file or symbolic link in repository path")
    return file


def config_keys(tree):
    # Inspect only variable names, never defaults or process environment values.
    keys = set()
    aliases = {"os": "os"}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            aliases.update({a.asname or "os": "os" for a in n.names if a.name == "os"})
        if isinstance(n, ast.ImportFrom) and n.module == "os":
            aliases.update({a.asname or a.name: "os."+a.name for a in n.names})
    def dotted(n):
        if isinstance(n, ast.Name):
            return aliases.get(n.id, n.id)
        if isinstance(n, ast.Attribute):
            return dotted(n.value)+"."+n.attr
        return ""
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and dotted(n.func) in {"os.getenv", "os.environ.get"}:
            key = n.args[0] if n.args else next((a.value for a in n.keywords if a.arg=="key"), None)
        elif isinstance(n, ast.Subscript) and dotted(n.value) == "os.environ":
            key = n.slice
        else:
            continue
        if not isinstance(key, ast.Constant) or not isinstance(key.value,str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",key.value):
            raise ValueError("Dynamic configuration key requires manual review")
        keys.add(key.value)
    return keys


def field(name):
    port = name.upper().endswith(("_PORT",)) or name.upper()=="PORT"
    secret = re.search(r"PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIAL|KEY|CONNECTION_STRING",name,re.I)
    sensitive = bool(secret) or not (port or name.upper().endswith(("_HOST","_USER","_USERNAME","_NAME")))
    item = dict(key=name, label=name.replace("_"," ").title(), required=True, source="USER",
                sensitive=sensitive, type="password" if sensitive else "integer" if port else "string")
    if port and not sensitive:
        item["validation"] = {"min":1,"max":65535}
    return item


def analyze(state):
    repo = Path(state["repo"]).resolve()
    entries = set()
    for name in state["candidates"]:
        if not name.endswith(".py"):
            continue
        file = checked(repo, name)
        tree = ast.parse(file.read_text())
        for n in tree.body:
            if isinstance(n,(ast.Assign,ast.AnnAssign)) and isinstance(n.value,ast.Call):
                target = n.target if isinstance(n,ast.AnnAssign) else n.targets[0]
                if isinstance(target,ast.Name) and ast.unparse(n.value.func) in {"FastAPI","fastapi.FastAPI"}:
                    entries.add((file,target.id))
    if len(entries)!=1:
        raise ValueError("Require exactly one FastAPI entry point from the locator")
    entry, obj = entries.pop()
    root = entry.parent
    if not entry.stem.isidentifier() or entry.stem in {"function_app","azure"}:
        raise ValueError("Unsupported entry module")
    if any((root / f).exists() or (root / f).is_symlink() for f in ("host.json","function_app.py")):
        raise ValueError("Existing Functions configuration requires manual review")
    keys, sources = set(), {}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if any(x.startswith(".") or x in SKIP for x in rel.parts):
            continue
        checked(repo,path.relative_to(repo))
        raw = path.read_bytes()
        tree = ast.parse(raw)
        compile(tree,str(rel),"exec")
        if any(isinstance(n,ast.Attribute) and n.attr in {"websocket","on_event","websocket_route"}
               or isinstance(n,ast.keyword) and n.arg=="lifespan" for n in ast.walk(tree)):
            raise ValueError("Lifecycle or WebSocket dependencies require manual review")
        keys.update(config_keys(tree))
        sources[str(path.relative_to(repo))]=digest(raw)
    if not any(isinstance(n,ast.Attribute) and n.attr in {"get","post","put","patch","delete","include_router","api_route"}
               for n in ast.walk(ast.parse(entry.read_text()))):
        raise ValueError("No HTTP routes found")
    return {"analysis":dict(root=str(root.relative_to(repo)),module=entry.stem, object=obj,
                            sources=sources, fields=[field(k) for k in sorted(keys)])}


def generate_code(state):
    info = state["analysis"]
    root = Path(info["root"])
    repo = Path(state["repo"]).resolve()
    req = checked(repo,root/"requirements.txt")
    raw = req.read_bytes()
    packages = set()
    for line in raw.decode().splitlines():
        if not line.strip():
            continue
        # Do not copy URLs, private indexes, credentials, or comments into the bundle.
        try:
            spec = Requirement(line.strip())
        except ValueError:
            raise ValueError("Review nonstandard requirements before migrating") from None
        if spec.url or "#" in line or "@" in line:
            raise ValueError("External dependency URL requires manual review")
        packages.add(canonicalize_name(spec.name))
    if "fastapi" not in packages:
        raise ValueError("FastAPI must be declared in requirements.txt")
    adapter = (f'import azure.functions as func\nfrom {info["module"]} import {info["object"]} as api\n\n'
               'app = func.AsgiFunctionApp(app=api, http_auth_level=func.AuthLevel.FUNCTION)\n')
    compile(adapter,"function_app.py","exec")
    files = {"function_app.py":adapter,"host.json":json.dumps(
        {"version":"2.0","extensions":{"http":{"routePrefix":""}}},indent=2)+"\n"}
    if "azure-functions" not in packages:
        files["requirements.txt"]=raw.decode().rstrip("\n")+"\nazure-functions>=1.21,<2\n"
    return {"code":{str(root/name):data for name,data in files.items()},
            "requirements_hash":digest(raw)}


def estimate_migration(state):
    from estimate_saving_tool import load_costs
    from estimate_from_metrics_tool import estimate_functions_from_metrics_tool
    from run_example import RATES
    vm = state["vm"]
    directory = Path(state["directory"])
    costs, total = load_costs(str(directory/"model_bill.csv"),"USD")
    rid = vm["azureResourceId"]
    current = costs[rid.lower()]
    cores = state.get("vcpus") or RATES.get(vm["vmSize"], (None,))[0]
    if not cores:
        raise ValueError("Supply --vcpus for this VM size")
    estimate = estimate_functions_from_metrics_tool.invoke(dict(
        metrics_path=str(directory/"metrics.json"),vm_vcpus=cores,vm_monthly_cost=current,
        region=vm["region"],resource_id=rid,example_rates=state.get("example_rates",False)))
    target = state["target"]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,58}[A-Za-z0-9]",target):
        raise ValueError("Provide a valid proposed Function App name")
    original = json.loads((directory/"resources.json").read_text())
    if any(r["name"].lower()==target.lower() for r in original["resources"]):
        raise ValueError("Target already exists in inventory")
    # Keep the source for rollback until a separate deallocation approval.
    resources = original["resources"]
    for resource in resources:
        if resource["id"] == vm["id"]:
            resource["desiredPowerState"]="deallocated"
    resources.append(dict(name=target,type="Microsoft.Web/sites",kind="functionapp,linux",
                          region=vm["region"],resourceGroup=vm["resourceGroup"],
                          plan="FlexConsumption",runtime="python",instanceMemoryMB=2048,
                          replacesResourceId=vm["id"]))
    item = dict(name=vm["name"],azureResourceId=rid,target=target,
                reason="The locator identified a FastAPI HTTP service. An ASGI adapter can expose its routes on demand. Validate runtime behavior and costs in a pilot.",
                currentMonthlyCost=current, estimate=estimate,
                monthlySavingRange=[estimate[k]["saving"] for k in ("high_usage","low_usage")])
    item["annualSavingRange"]=[round(x*12,2) for x in item["monthlySavingRange"]]
    details = dict(currency="USD",changes=[item],currentMonthlyCost=round(total,2),
                   projectedMonthlyRange=[round(total-x,2) for x in reversed(item["monthlySavingRange"])],
                   pricing="Example East US rates" if state.get("example_rates") else "Azure retail rates",
                   assumptions="730 hours, 5% idle CPU, one second per execution and unused grants. Excludes storage, networking, migration and overlap costs.")
    return {"details":details,"proposed":{"resources":resources}}


def plan(state):
    vm, info = state["vm"], state["analysis"]
    target = state["target"]
    inputs = {**info["sources"],str(Path(info["root"])/"requirements.txt"):state["requirements_hash"]}
    steps = []
    def step(name, requires, approval=False, **params):
        steps.append(dict(id=name,action=name,dependsOn=requires,requiresApproval=approval,parameters=params))
    step("VERIFY_REPOSITORY",[],files=inputs,requireCleanCheckout=True)
    step("CREATE_PULL_REQUEST",["VERIFY_REPOSITORY"],True,
         files=[dict(path=k,sha256=digest(v.encode()),operation="MODIFY" if k in inputs else "CREATE")
                for k,v in state["code"].items()])
    step("ISOLATED_BUILD_AND_TEST",["CREATE_PULL_REQUEST"],root=info["root"],
         tests=["unit","route parity","authentication"],secretsAllowed=False)
    step("VERIFY_APPROVED_COMMIT",["ISOLATED_BUILD_AND_TEST"],True)
    step("VALIDATE_CONFIGURATION",["VERIFY_APPROVED_COMMIT"],schema="required_configuration.json")
    step("PROVISION_FLEX_APP",["VALIDATE_CONFIGURATION"],True,app=target,region=vm["region"],
         prerequisites=["name availability","supported Python version","storage","identity","network access"])
    step("BIND_APP_SETTINGS",["PROVISION_FLEX_APP"],secretSource="BACKEND_VAULT")
    step("DEPLOY_APPROVED_APPLICATION",["BIND_APP_SETTINGS"],root=info["root"],
         source="FULL_APPROVED_APPLICATION",build="REMOTE",method="ONE_DEPLOY")
    step("VERIFY_PILOT",["DEPLOY_APPROVED_APPLICATION"],
         checks=["API contracts","authorization","dependencies","latency","measured bill","rollback readiness"])
    step("SWITCH_TRAFFIC",["VERIFY_PILOT"],True,rollback="RESTORE_PREVIOUS_ROUTING")
    step("MONITOR",["SWITCH_TRAFFIC"],rollback="RESTORE_PREVIOUS_ROUTING")
    step("DEALLOCATE_VM",["MONITOR"],True,resourceId=vm["id"],rollback="START_VM_AND_VERIFY_BEFORE_RESTORING_ROUTE")
    return {"plan":dict(planVersion=1,status="REVIEW_REQUIRED",sourceResourceId=vm["id"],target=target,
                        onFailure="STOP_AND_REVIEW",steps=steps),
            "configuration":dict(resourceName=target,environmentVariables=info["fields"],
                                 allowAdditionalKeys=True,requiresConfigurationReview=True)}


def publish_migration(state):
    from pdf_generator_tool.generate_report import migration_report
    from zipfile import ZipFile, ZIP_DEFLATED
    out = Path(state["output"]).resolve()
    if out.is_relative_to(Path(state["repo"]).resolve()) or out.exists():
        raise ValueError("Choose a new --output directory outside the customer checkout")
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp)/"bundle"
        stage.mkdir()
        for key,name in [("proposed","modified"),("details","changes"),("configuration","required_configuration"),
                         ("plan","execution_plan")]:
            (stage/(name+".json")).write_text(json.dumps(state[key],indent=2)+"\n")
        for rel,text in state["code"].items():
            path = stage/"code_changes"/rel
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(text)
        migration_report(state["details"],stage/"report.pdf")
        paths = sorted(p.relative_to(stage) for p in stage.rglob("*") if p.is_file())
        with ZipFile(stage/"optimization_result.zip","w",ZIP_DEFLATED) as z:
            for path in paths:
                z.write(stage/path,str(path))
        stage.rename(out)
    return {"files":{p.name:str(p) for p in out.iterdir()}}
