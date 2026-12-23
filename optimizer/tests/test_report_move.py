"""What the report says about turning off, moves and Function apps, read from the PDF."""
from pathlib import Path

import pymupdf
import pytest

from builders import VM_ID, function_app, vm
from optimizer.calculator import vm_options
from optimizer.function_options import function_options
from optimizer.models import AppScan, Finding, Move, ReviewResult, Setting
from optimizer.moves import build_move
from optimizer.prices import FunctionPrices
from optimizer.report import write_pdf
from test_report import changed, hourly, kept, pdf_text, reason, run_of  # noqa: F401

# Round figures: the made-up Functions prices are not those of any region.
CHEAP = FunctionPrices(gb_second=.000026, execution=.0000004)
DEAR = FunctionPrices(gb_second=.01, execution=.0000004)

ONLY_APP = "Only this app was checked. Whatever else runs on the VM is not known."
KEY = "Every caller needs a key, so today's users are refused until they have one"
OPEN = "Anyone who knows the address can call the app, so it must check its users itself"
RANGE = "Costs that depend on use are shown as the expensive case."
BUSY = "if it were as busy all month as at its highest CPU"
MOVE_RANGE = f"For a move to Azure Functions, the change shown is that of the app {BUSY}."
NO_CPU = ("The data has no average or highest CPU, so neither turning the VM off nor a move "
          "to Azure Functions was considered.")
NO_PRICE = "There was no price for Azure Functions, so a move to it was not considered."
BY_HAND = "The code must be changed by hand. No files were written for this move."


def app_scan(blockers=(), warnings=(), settings=("DB_HOST", "API_KEY")):
    return AppScan(entry="app/main.py", module="app.main", app_object="app",
                   files=["app/main.py", "app/db.py"],
                   blockers=list(blockers), warnings=list(warnings),
                   settings=[Setting(name=n, required=True) for n in settings])


def idle(**changes):
    """A VM that is nearly unused, with code, so that every option is offered."""
    fields = dict(cpu=.4, cpu_avg=.2, cpu_max=.5, network=1, repo_path=Path("repo"))
    return vm(**{**fields, **changes})


def findings(count, what="starts a background thread"):
    return [Finding(path=f"app/part{n}.py", line=n + 1, what=what) for n in range(count)]


def moving(item=None, scan=None, prices=CHEAP, memory=512, auth="function", **fields):
    """A VM with a confirmed move to Azure Functions."""
    item = item or idle(functions_auth=auth)
    scan = scan or app_scan()
    options = vm_options(item, hourly, scan, prices)
    chosen = next(o for o in options if o.id == f"functions:flex-{memory}")
    move = Move(name="web-vm-01-func", root="", auth=item.functions_auth, files={},
                configuration={}, plan=plan(memory))
    return ReviewResult(**{"item": item, "outcome": "migrate", "options": options,
                           "chosen": chosen, "scan": scan, "code_checked": True,
                           "move": move, "reasons": [reason()], **fields})


STEPS = ["VERIFY_REPOSITORY", "CREATE_PULL_REQUEST", "ISOLATED_BUILD_AND_TEST",
         "VERIFY_APPROVED_COMMIT", "VALIDATE_CONFIGURATION", "PROVISION_FLEX_APP",
         "BIND_APP_SETTINGS", "DEPLOY_APPROVED_APPLICATION", "VERIFY_PILOT",
         "SWITCH_TRAFFIC", "MONITOR", "DEALLOCATE_VM"]


def plan(memory=512):
    steps = [{"id": name, "requiresApproval": name == "DEALLOCATE_VM",
              "parameters": {"app": "web-vm-01-func", "region": "eastus",
                             "instanceMemoryMB": memory}
              if name == "PROVISION_FLEX_APP" else {}} for name in STEPS]
    return {"steps": steps}


def off(item=None, **fields):
    item = item or idle(repo_path=None)
    options = vm_options(item, hourly)
    chosen = next(o for o in options if o.id == "shutdown")
    return ReviewResult(**{"item": item, "outcome": "shutdown", "options": options,
                           "chosen": chosen, "reasons": [reason()], **fields})


def app_result(option_id="keep", item=None, triggers=(), prices=CHEAP, **fields):
    item = item or function_app()
    options = function_options(item, hourly, prices,
                               None if triggers is None else list(triggers))
    chosen = next(o for o in options if o.id == option_id)
    return ReviewResult(**{"item": item, "outcome": chosen.action, "options": options,
                           "chosen": chosen, "reasons": [reason()], **fields})


def only(text, part):
    assert text.count(part) == 1, f"{text.count(part)} times: {part}"


# --- outcomes, title and the first page ---

@pytest.mark.parametrize("result, outcome", [
    (off(), "TURN OFF"), (moving(), "MOVE TO FUNCTIONS"),
    (app_result("vm:Standard_D8s_v5", function_app(busy_gb=1)), "MOVE TO A VM")],
    ids=["off", "functions", "vm"])
def test_the_outcome_is_named(result, outcome, pdf_text):
    text = pdf_text(run_of(result))
    assert text.count(outcome) == 2                 # overview and the resource
    assert "Azure compute review" in text and "Virtual machine review" not in text
    assert "MIGRATE" not in text


def test_the_overview_says_what_a_range_shows(pdf_text):
    result, memory = moving(), app_result("memory:512")
    text = pdf_text(run_of(result))
    only(text, MOVE_RANGE)
    assert f"saves ${result.chosen.saving:,.2f}" in text and RANGE not in text
    text = pdf_text(run_of(memory))
    assert RANGE in text and MOVE_RANGE not in text
    text = pdf_text(run_of(result, memory))
    only(text, f"{MOVE_RANGE} Other costs that depend on use are shown as the expensive case.")
    # A range that was not chosen is not in the overview.
    for run in (run_of(off(), changed()), run_of(kept_beside_a_move())):
        text = pdf_text(run)
        assert RANGE not in text and MOVE_RANGE not in text


def test_a_move_from_a_vm_has_no_expensive_case(pdf_text):
    """Its figures count CPU only, so neither of them is an upper limit."""
    results = [moving(), kept_beside_a_move(app_scan(blockers=findings(2))),
               kept(idle(), scan=app_scan(),
                    options=vm_options(idle(), hourly, app_scan(), DEAR))]
    text = pdf_text(run_of(*results))
    assert "expensive case" not in text and text.count(BUSY) > 5
    assert ("It stays below today's cost only while on average at most 4 requests run at the "
            "same time, day and night") in text


def kept_beside_a_move(scan=None, **fields):
    item = idle()
    scan = scan or app_scan()
    options = vm_options(item, hourly, scan, CHEAP)
    return ReviewResult(**{"item": item, "outcome": "keep", "options": options,
                           "chosen": options[0], "scan": scan, "reasons": [reason()],
                           **fields})


# --- a move to Azure Functions ---

def test_a_move_shows_both_ends_of_the_cost(pdf_text):
    result = moving()
    chosen = result.chosen
    cheap = result.options[0].monthly_cost - chosen.best_saving
    assert cheap != chosen.monthly_cost
    text = pdf_text(run_of(result))
    assert f"${chosen.monthly_cost:,.2f}, or ${cheap:,.2f} if the app is called little" in text
    assert (f"Saves ${chosen.saving:,.2f} a month (${chosen.saving * 12:,.2f} a year) {BUSY}, "
            f"and up to ${chosen.best_saving:,.2f} a month if the app is called little") in text


def test_a_move_says_what_was_checked(pdf_text):
    text = pdf_text(run_of(moving()))
    for part in ("What was checked in the code", "without running it",
                 "The model then read the app's code", "2 files, starting at app/main.py",
                 "Nobody ran the app"):
        assert part in text
    assert "What was checked" not in pdf_text(run_of(kept_beside_a_move()))


def test_code_that_changed_is_not_shown_as_confirmed(pdf_text):
    item = idle()
    result = ReviewResult(item=item, outcome="needs_review", scan=app_scan(),
                          code_checked=True, options=vm_options(item, hourly, app_scan(), CHEAP),
                          problems=["the code changed since it was checked"])
    text = pdf_text(run_of(result))
    assert "the code changed since it was checked" in text
    assert "What was checked" not in text and "Nobody ran" not in text
    assert "a person has to check the code first" in text
    assert ("The code: related files were not searched for, because no change was "
            "confirmed.") in text
    assert "only done when a change is proposed" not in text


def test_the_warnings_are_listed_once_and_cut(pdf_text):
    scan = app_scan(warnings=findings(20, "uses a large package"))
    text = pdf_text(run_of(moving(scan=scan)))
    assert "Warnings from the code" in text
    only(text, "uses a large package (app/part0.py, line 1)")
    assert "app/part14.py" in text and "app/part15.py" not in text
    assert "and 5 more" in text
    assert "Warnings from the code" not in pdf_text(run_of(moving()))


def test_the_settings_are_named_and_cut(pdf_text):
    names = [f"SETTING_{n:02}" for n in range(20)]
    text = pdf_text(run_of(moving(scan=app_scan(settings=names))))
    assert "Settings to fill in" in text and "values are not in this report" in text
    assert "SETTING_14, and 5 more" in text and "SETTING_15" not in text
    text = pdf_text(run_of(moving(scan=app_scan(settings=()))))
    assert "No settings were found in the code." in text


def test_who_can_open_the_app(pdf_text):
    text = pdf_text(run_of(moving()))
    assert KEY in text and OPEN not in text
    text = pdf_text(run_of(moving(auth="anonymous")))
    assert OPEN in text and KEY not in text


def test_turning_off_says_how_long_it_was_measured(pdf_text):
    said = "Work that runs once a month may not show in them."
    text = pdf_text(run_of(off(idle(repo_path=None, hours_of_data=180))))
    only(text, f"The load was measured for 7.5 days. {said}")
    assert text.index("The load was measured") < text.index("Stop the VM in the Azure portal")
    assert said not in pdf_text(run_of(moving()))


def test_the_steps_are_in_plain_words(pdf_text):
    text = pdf_text(run_of(moving()))
    assert not [name for name in STEPS if name in text]
    for part in ("1. Check that the repository still holds the code that was checked.",
                 "Create the Function app web-vm-01-func (512 MB, Flex Consumption) in eastus",
                 "7. Give the app its settings. Passwords and keys are filled in from a secure "
                 "store, never from this file.",
                 "12. Turn the VM off (stop and deallocate it).", "Needs approval."):
        assert part in text
    assert "vault" not in text
    only(text, ONLY_APP)
    assert text.index("12. Turn the VM off") < text.index(ONLY_APP)
    assert "only this app was checked;" not in text
    assert ("The files are in the folder moves/web-vm-01-func/") in text


def test_every_step_that_a_move_has_is_in_words(tmp_path, pdf_text):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    (tmp_path / "requirements.txt").write_text("fastapi\n")
    from optimizer.code_scan import scan_app
    scan = scan_app(tmp_path)
    assert not scan.blockers
    result = moving(idle(repo_path=tmp_path), scan)
    result.move = build_move(result.item, result.chosen, scan)
    text = pdf_text(run_of(result))
    assert not [s["id"] for s in result.move.plan["steps"] if s["id"] in text]


def test_a_move_without_a_change_of_cost_is_said_once(pdf_text):
    result = moving()
    text = pdf_text(run_of(result))
    only(text, "the free monthly amounts are shared by the whole subscription")
    only(text, "the cost depends on how often the app is called")
    # The other move can carry fewer requests, so it says its own number.
    assert "Also assumes: the cost is worked out from CPU use only;" in text
    assert "Files that refer to this VM" in text
    assert "The code:" not in text


def test_a_move_that_was_not_chosen_is_not_called_checked(pdf_text):
    text = pdf_text(run_of(kept_beside_a_move()))
    assert "A first scan of the code found nothing that rules it out" in text
    assert "Move to Azure Functions (Flex Consumption, 512 MB)" in text
    assert "little a month" not in text and " a month, or $" in text


def test_a_blocked_move_shows_its_reason_once(pdf_text):
    text = pdf_text(run_of(kept_beside_a_move(app_scan(blockers=findings(40)))))
    only(text, "the code: starts a background thread (app/part0.py, line 1)")
    only(text, "and 35 more")
    assert "the same problems in the code as above" in text
    assert "found nothing that rules it out" not in text


def test_a_move_that_costs_more_says_so(pdf_text):
    text = pdf_text(run_of(kept(idle(), scan=app_scan(),
                                options=vm_options(idle(), hourly, app_scan(), DEAR))))
    assert f"{BUSY}, it would cost more than today" in text


@pytest.mark.parametrize("problem", [
    "the code could not be checked: the model gave no answer (X)",
    "the code: the code could not be checked because of a fault in the scan"],
    ids=["model check", "scan"])
def test_a_check_that_failed_is_not_shortened_to_a_finding(problem, pdf_text):
    result = kept_beside_a_move()
    for option in result.options:
        if option.id.startswith("functions:"):
            option.fits = False
            option.problems = [problem]
    text = pdf_text(run_of(result))
    assert text.count(f"Problems: {problem}.") == 2
    assert "same problems" not in text


def test_the_subscription_in_a_path_or_setting_is_not_printed(pdf_text):
    secret = VM_ID.split("/")[2]
    scan = app_scan(warnings=[Finding(path=f"a/{secret}.py", line=1, what="uses a package")],
                    settings=[f"KEY_{secret}"])
    scan.entry = f"{secret}.py"
    text = pdf_text(run_of(moving(scan=scan), kept_beside_a_move(
        app_scan(blockers=[Finding(path=f"{secret}.py", line=2, what="uses SQLite")]))))
    assert secret not in text and "(hidden)" in text


# --- turning off ---

def test_a_shutdown_says_what_still_costs_and_how_to_undo_it(pdf_text):
    text = pdf_text(run_of(off()))
    only(text, "disks and IP addresses still cost money")
    only(text, "deallocated")
    assert "To turn it back on" in text and "press Start" in text
    for other in (changed(), kept()):
        assert "To turn it back on" not in pdf_text(run_of(other))


# --- Function apps ---

def test_a_function_app_shows_its_load(pdf_text):
    text = pdf_text(run_of(app_result(item=function_app(executions=1_234_000))))
    for part in ("Function app", "1,234,000 executions and 15,768,000 GB-seconds a month",
                 "The highest memory use of one instance is 200 MB.",
                 "Current Flex Consumption, 2048 MB"):
        assert part in text
    assert "VM size" not in text and "None" not in text
    text = pdf_text(run_of(app_result(item=function_app(memory=None))))
    assert "highest memory use" not in text and "executions" in text
    assert "executions" not in pdf_text(run_of(changed()))


def test_smaller_memory_saves_up_to(pdf_text):
    result = app_result("memory:512")
    chosen = result.chosen
    assert chosen.saving == 0 and chosen.best_saving > 0
    text = pdf_text(run_of(result))
    assert (f"Saves up to ${chosen.best_saving:,.2f} a month in the cheap case, and nothing "
            "in the expensive case") in text
    assert "with less CPU a run can take longer; then nothing is saved" in text
    assert "MODIFY no change in cost" in text and RANGE in text
    assert "The disks" not in text


def test_more_memory_that_may_cost_more(pdf_text):
    result = app_result("memory:4096", function_app(memory=1900))
    chosen = result.chosen
    text = pdf_text(run_of(result))
    assert (f"Costs ${-chosen.saving:,.2f} more a month") in text
    assert "and no more than today in the cheap case" in text
    assert "The Function app is over a limit today" not in text
    text = pdf_text(run_of(app_result(item=function_app(memory=1900))))
    assert "The Function app is over a limit today" in text and "The VM is over" not in text


def test_a_move_to_a_vm_says_the_code_must_be_changed(pdf_text):
    text = pdf_text(run_of(app_result("vm:Standard_D8s_v5", function_app(busy_gb=1))))
    only(text, BY_HAND)
    assert "CPU - " in text                 # today's CPU is not known for a Function app
    assert "the code must be changed by hand" not in text
    assert BY_HAND not in pdf_text(run_of(app_result()))


def test_every_vm_that_cannot_be_chosen_says_that_the_code_was_not_given(pdf_text):
    result = app_result(item=function_app(busy_gb=1), triggers=None)
    vms = [o for o in result.options if o.id.startswith("vm:")]
    assert len(vms) > 1
    text = pdf_text(run_of(result))
    said = "Problems: the code was not given, so its triggers are not known."
    assert text.count(said) == len(vms)
    assert "same problems" not in text and "no repository was given" not in text


def test_a_trigger_found_in_the_code_is_listed_once(pdf_text):
    found = Finding(path="function_app.py", line=3, what="is started by a timer trigger")
    text = pdf_text(run_of(app_result(item=function_app(busy_gb=1), triggers=[found])))
    only(text, "the code: is started by a timer trigger (function_app.py, line 3)")
    assert "the same problems in the code as above" in text


def test_the_limits_of_a_function_app(pdf_text):
    item = function_app(busy_gb=1)
    text = pdf_text(run_of(app_result(item=item)))
    assert ("Whether people use this app directly: unknown, so the stricter limits were used "
            "(60% memory for a smaller memory size; 40% CPU and 60% memory for a VM).") in text
    text = pdf_text(run_of(app_result(item=function_app(busy_gb=1, user_facing=False))))
    assert "stricter limits" not in text


# --- what was not considered ---

def test_no_average_or_highest_cpu(pdf_text):
    only(pdf_text(run_of(kept(vm(network=100)))), NO_CPU)
    assert NO_CPU not in pdf_text(run_of(kept(idle())))


def test_no_repository(pdf_text):
    said = "The code: no repository was given, so no move to Azure Functions was considered."
    only(pdf_text(run_of(kept(idle(repo_path=None)))), said)
    assert said not in pdf_text(run_of(kept_beside_a_move()))
    text = pdf_text(run_of(kept(vm(network=100))))          # the CPU line says the move
    assert "The code: no repository was given." in text and said not in text


def test_no_network_data(pdf_text):
    said = "Network: no data, so turning the VM off was not considered."
    only(pdf_text(run_of(kept(idle(network=None)))), said)
    assert said not in pdf_text(run_of(kept(idle())))
    noted = idle(network=None, notes=["network not checked: no usable figure"])
    assert ("Network not checked: no usable figure, so turning the VM off was not "
            "considered.") in pdf_text(run_of(kept(noted)))


def test_no_functions_price(pdf_text):
    without = ReviewResult(item=idle(), outcome="keep", options=vm_options(idle(), hourly),
                           chosen=vm_options(idle(), hourly)[0], scan=app_scan(),
                           reasons=[reason()])
    only(pdf_text(run_of(without)), NO_PRICE)
    assert NO_PRICE not in pdf_text(run_of(kept_beside_a_move()))
    assert NO_PRICE not in pdf_text(run_of(kept(idle(repo_path=None))))
    busy = kept(idle(cpu=92, cpu_max=95), scan=app_scan())      # not offered for another reason
    assert NO_PRICE not in pdf_text(run_of(busy))


# --- the page ---

def test_a_wrong_total_with_a_shutdown_is_refused(tmp_path):
    run = run_of(off())
    run.monthly_saving = 1
    with pytest.raises(ValueError):
        write_pdf(run, tmp_path / "report.pdf")
    assert not (tmp_path / "report.pdf").exists()


def test_long_lists_and_paths_stay_on_the_page(tmp_path):
    path = "folder/" * 27 + "x" * 11            # 200 characters
    long = [Finding(path=path, line=n, what="starts a background thread") for n in range(40)]
    names = [f"A_VERY_LONG_SETTING_NAME_{'X' * 120}_{n}" for n in range(60)]
    scan = app_scan(warnings=long, settings=names)
    scan.entry = path
    write_pdf(run_of(moving(scan=scan), kept_beside_a_move(app_scan(blockers=long))),
              tmp_path / "report.pdf")
    pdf = pymupdf.open(tmp_path / "report.pdf")
    for page in pdf:
        for x0, y0, x1, y1, word, *_ in page.get_text("words"):
            assert x0 >= 0 and x1 <= page.rect.width - 30 and y1 <= page.rect.height, word
    assert path in "".join(page.get_text() for page in pdf).replace("\n", "")
