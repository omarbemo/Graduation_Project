"""Writes what a person reads (the PDF) and what the backend reads (the JSON).

Every figure comes from the calculator. Every piece of text from outside goes
through `_safe`, so that no name or model answer can break the PDF.
"""
import json
import re
import unicodedata
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (CondPageBreak, KeepTogether, Paragraph, SimpleDocTemplate,
                                Spacer, Table, TableStyle)

from optimizer.calculator import AS_BUSY, LABELS, STRICT, under_pressure
from optimizer.code_scan import FAILED
from optimizer.decision import printable, safe_tags
from optimizer.inputs import VM_TYPE
from optimizer.models import CHANGES, Option, ReviewResult, RunResult
from optimizer.report_move import change_blocks, told_elsewhere

NAVY, GREEN, GREY = "#122F45", "#007564", "#466177"
PALE_GREEN, PALE_BLUE, PALE_TEXT = "#EAF4F3", "#F0F5F8", "#C1E9E3"
RED = "#A3341F"                     # only for what must not be missed
WIDTH = 502                         # A4 less the margins, in points
MOST_FILES = 10
NAME_CUT = 40                       # characters of a name in the overview
NETWORK_NOTE = "network not checked"        # how `inputs` starts that note
OUTCOMES = {"modify": "MODIFY", "shutdown": "TURN OFF", "keep": "KEEP",
            "insufficient_data": "NOT ENOUGH DATA", "needs_review": "NEEDS A PERSON"}
DIMENSIONS = {"cpu": "CPU", "memory": "Memory", "network": "Network"}
GAP = Spacer(1, 10)


def write_json(run: RunResult, path: Path) -> None:
    # The raw payload is the backend's own, and the path is on someone's computer.
    data = run.model_dump(mode="json", exclude={
        "results": {"__all__": {"item": {"raw", "repo_path"}, "scan": {"digests"}}}})
    for result in data["results"]:
        if result["move"]:              # their text is in the folder of the move
            result["move"]["files"] = sorted(result["move"]["files"])
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


def write_pdf(run: RunResult, path: Path) -> None:
    """Raises ValueError, and writes nothing, when the figures disagree."""
    _check_figures(run)

    def frame(canvas, doc):
        canvas.setFillColor(colors.HexColor(GREEN))
        canvas.rect(0, A4[1] - 7, A4[0], 7, fill=1, stroke=0)
        canvas.setFont("Helvetica-Bold", 9)
        canvas.drawString(46, 34, "AZURE   /   PROPOSED CHANGES")
        canvas.drawRightString(A4[0] - 46, 34, f"{_safe(run.currency)}     /     {doc.page:02}")

    story = _summary(run) + _overview(run)
    for result in run.results:
        story += _resource(result, run.currency)
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=40, rightMargin=40, topMargin=42,
                      bottomMargin=60, title="Azure compute review"
                      ).build(story, onFirstPage=frame, onLaterPages=frame)


def _check_figures(run: RunResult) -> None:
    for result in run.results:
        if result.chosen and result.chosen not in result.options:
            name = printable(result.item, result.item.name)
            raise ValueError(f"{name}: the chosen option is not among the options")
    total = sum(r.chosen.saving for r in run.results if r.chosen and r.outcome in CHANGES)
    if round(total, 2) != round(run.monthly_saving, 2):
        raise ValueError(f"the total saving {run.monthly_saving} is not the sum "
                         f"of the chosen savings {round(total, 2)}")


# --- text ---

def _safe(text) -> str:
    """Only what the built-in font can draw."""
    text = str(text).replace("≤", "<=").replace("≥", ">=").replace("→", "to")
    text = re.sub(r"[\t\n\r]+", " ", text)          # line breaks are not worth a "?"
    text = "".join("?" if unicodedata.category(c) == "Cc" else c for c in text)
    return text.encode("cp1252", "replace").decode("cp1252")


def _markup(markup: str, size=10, color=NAVY, bold=False, **style) -> Paragraph:
    """For text that is already escaped."""
    return Paragraph(markup, ParagraphStyle(
        "text", fontName="Helvetica-Bold" if bold else "Helvetica", fontSize=size,
        leading=size * 1.37, textColor=colors.HexColor(color),
        allowWidows=0, allowOrphans=0, **style))


def _p(text, size=10, color=NAVY, bold=False, **style) -> Paragraph:
    return _markup(escape(_safe(text)), size, color, bold, **style)


def _heading(text) -> Paragraph:
    return _p(text, 12, bold=True, spaceBefore=12, spaceAfter=3, keepWithNext=True)


def _money(amount: float, currency: str) -> str:
    """Never negative: the words around it say which way the money goes."""
    figure = f"{abs(amount):,.2f}"
    return f"${figure}" if currency == "USD" else f"{figure} {currency}"


def _difference(saving: float, currency: str) -> str:
    if not saving:
        return "no change in cost"
    if saving > 0:
        return f"saves {_money(saving, currency)} a month"
    return f"costs {_money(saving, currency)} more a month"


def _table(rows: list[list[Paragraph]], widths: list[int], background: str,
           long=False) -> Table:
    """Only a long table may split, and it then repeats its first row."""
    table = Table(rows, colWidths=widths, splitByRow=int(long), repeatRows=int(long),
                  spaceBefore=4, spaceAfter=4)
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(background)),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 12),
                               ("TOPPADDING", (0, 0), (-1, -1), 5),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return table


def _columns(rows: list[list], widths: list[int], long=False) -> Table:
    """A light table whose first row names the columns. A cell is text or a paragraph."""
    head = [_p(text.upper(), 8, GREEN, True) for text in rows[0]]
    body = [[c if isinstance(c, Paragraph) else _p(c) for c in row] for row in rows[1:]]
    return _table([head, *body], widths, PALE_BLUE, long)


# --- the first page ---

def _summary(run: RunResult) -> list:
    outcomes = [r.outcome for r in run.results]
    changes = sum(o in CHANGES for o in outcomes)
    person = outcomes.count("needs_review")
    counts = [
        (changes, "change" if changes == 1 else "changes"),
        (outcomes.count("keep"), "keep"),
        (outcomes.count("insufficient_data"), "not enough data"),
        (person, "needs a person" if person == 1 else "need a person")]
    reviewed = f"{len(outcomes)} resource{'' if len(outcomes) == 1 else 's'} reviewed"
    counted = "   /   ".join([reviewed, *(f"{n} {word}" for n, word in counts if n)])

    what = "EXTRA COST" if run.monthly_saving < 0 else "SAVING"
    savings = [r.chosen.saving for r in run.results if r.chosen and r.outcome in CHANGES]
    net = "NET " if any(s > 0 for s in savings) and any(s < 0 for s in savings) else ""
    money = [run.monthly_saving, run.monthly_saving * 12]
    box = _table([[_p(f"{net}{period} {what}", 10, PALE_TEXT, True)
                   for period in ("MONTHLY", "ANNUAL")],
                  [_p(_money(n, run.currency), 24, "#FFFFFF", True) for n in money]],
                 [WIDTH // 2] * 2, NAVY)
    note = _table([[_p("Proposed changes. Nothing was changed in Azure.", 11, bold=True)]],
                  [WIDTH], PALE_GREEN)
    return [
        _p("AZURE    /    COST REVIEW", 10, GREEN, True), GAP,
        _p("Azure compute review", 27, bold=True), GAP,
        _p(f"{run.created_at:%Y-%m-%d}", 11, GREY), _p(counted, 11, GREY), GAP,
        box, note,
        _p("Only compute is priced. Disks, IP addresses, storage, monitoring, reservations "
           "and savings plans are not included.", 9, GREY)]


def _overview(run: RunResult) -> list:
    """One row per resource, so that page 1 already says where to look."""
    if not run.results:
        return []
    rows = [["Resource", "Outcome", "Monthly change"]]
    for result in run.results:
        name = _safe(printable(result.item, result.item.name))
        if len(name) > NAME_CUT:
            name = name[:NAME_CUT - 3] + "..."
        outcome = _outcome(result)
        keep = _keep_of(result)
        if keep and keep.problems:
            outcome += f', <font color="{RED}">over a limit today</font>'
        change = "-"
        chosen = result.chosen if result.outcome in CHANGES else None
        if chosen and (chosen.saving or chosen.best_saving is not None):
            change = _difference(chosen.saving, run.currency).removesuffix(" a month")
        rows.append([_p(name, 9), _markup(outcome, 9), _p(change, 9)])
    # Not `_heading`: keeping it with the table would move a long one off page 1.
    story = [_p("Overview", 12, bold=True, spaceBefore=12, spaceAfter=3),
             _columns(rows, [212, 182, 108], long=True)]
    ranges = [r.chosen for r in run.results
              if r.outcome in CHANGES and r.chosen and r.chosen.best_saving is not None]
    moves = [option for option in ranges if _is_move(option)]
    said = [f"For a move to Azure Functions, the change shown is that of the app {AS_BUSY}."
            ] if moves else []
    if len(ranges) > len(moves):
        said.append(f"{'Other costs' if moves else 'Costs'} that depend on use are shown as the "
                    "expensive case.")
    if said:
        story.append(_p(" ".join(said), 9, GREY))
    return story


# --- one resource ---

def _keep_of(result: ReviewResult) -> Option | None:
    """The option that shows what the VM costs and carries today."""
    return next((o for o in result.options if o.id == "keep"), None)


def _outcome(result: ReviewResult) -> str:
    if result.outcome != "migrate":
        return OUTCOMES[result.outcome]
    return f"MOVE TO {'FUNCTIONS' if _is_move(result.chosen) else 'A VM'}"


def _is_move(option: Option) -> bool:
    """From a VM to Azure Functions."""
    return option.id.startswith("functions:")


def _resource(result: ReviewResult, currency: str) -> list:
    item = result.item
    if item.kind == "function_app":
        kind = "Function app"
    else:
        kind = "Virtual machine" if item.type.lower() == VM_TYPE.lower() else item.type
    about = [kind, item.region, item.vm_size]
    if not item.unsupported:                        # its metrics were never read
        days = round(item.hours_of_data / 24, 1)
        said = f"{days:g} day{'' if days == 1 else 's'} of data"
        if item.first_day:
            said += f", {item.first_day} to {item.last_day}"
        about.append(said)
    about.append(f"ID {printable(item, item.id)}")  # names can look alike once made safe
    colour = GREEN if result.outcome in (*CHANGES, "keep") else RED
    story = [
        CondPageBreak(200), Spacer(1, 18),
        _p(printable(item, item.name), 18, bold=True, keepWithNext=True),
        _p("    /    ".join(a for a in about if a), 9, GREY, keepWithNext=True),
        _p(_outcome(result), 14, colour, True, spaceBefore=6, keepWithNext=True),
        *_warning(result), *_tag_line(result)]
    if result.chosen:
        story += [*_costs(result, currency), *_load(result), *_why(result), *_change(result),
                  *_others(result, currency), *_files(result)]
        if result.risks:
            story += [_heading("Risks"), *(_p(f"- {risk}") for risk in result.risks)]
    else:
        missing = result.outcome == "insufficient_data"
        story += [_heading("What is missing" if missing else "What went wrong"),
                  *(_p(f"- {printable(result.item, problem)}") for problem in result.problems)]
        if _keep_of(result):                        # a person now has to decide with these
            story += [GAP, *_costs(result, currency), *_load(result),
                      *_others(result, currency)]
        else:
            story += _assumptions(result)
    return story + _not_checked(result)


def _warning(result: ReviewResult) -> list:
    """So that neither "keep" nor "no decision" reads as "all is well"."""
    keep = _keep_of(result)
    if result.outcome in CHANGES or not keep or not keep.problems:
        return []
    what = "Function app" if result.item.kind == "function_app" else "VM"
    return [_p(f"This does not mean all is well. The {what} is over a limit today: "
               f"{'; '.join(keep.problems)}.", 11, RED, True, spaceAfter=4)]


def _tag_line(result: ReviewResult) -> list:
    """A tag can speak against a change, so a person has to see it."""
    tags = safe_tags(result.item)
    if not tags:
        return []
    listed = ", ".join(
        f"{name} = {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
        for name, value in tags.items())
    check = (" (check that none speaks against this change)"
             if result.outcome in CHANGES else "")
    return [_p(f"Tags of this resource{check}: {listed}", spaceAfter=3)]


def _costs(result: ReviewResult, currency: str) -> list:
    chosen, keep = result.chosen, _keep_of(result)
    changes = result.outcome in CHANGES
    plain = result.item.kind == "vm" and (not changes or chosen.action == "modify")
    rows = [["", "VM size" if plain else "Runs on", "Monthly cost"],
            ["Current", keep.target, _money(keep.monthly_cost, currency)]]
    if changes:
        rows.append(["Proposed", chosen.target, _cost(chosen, keep, currency)])
    table = _columns(rows, [110, 232, 160])
    table.keepWithNext = changes                    # the saving belongs under it
    story = [table]
    if changes:
        said = _saving(chosen, currency, yearly=True)
        story.append(_p(f"{said[0].upper()}{said[1:]}", 12,
                        GREEN if chosen.saving >= 0 else RED, True))
    return story + _assumptions(result)


def _when(option: Option) -> str:
    # A move costs less when the app is called less. Another memory size does not.
    return "if the app is called little" if _is_move(option) else "in the cheap case"


def _cost(option: Option, keep: Option, currency: str, per="") -> str:
    """Both ends of a range, the higher one first."""
    cost = _money(option.monthly_cost, currency) + per
    if option.best_saving is None:
        return cost
    cheap = keep.monthly_cost - option.best_saving
    return f"{cost}, or {_money(cheap, currency)} {_when(option)}"


def _saving(option: Option, currency: str, yearly=False) -> str:
    saving, best = option.saving, option.best_saving
    worst = AS_BUSY if _is_move(option) else "in the expensive case"
    if best is not None and not saving and best > 0:
        return (f"saves up to {_money(best, currency)} a month {_when(option)}, and nothing "
                f"{worst}")
    said = _difference(saving, currency)
    if yearly and saving:
        said += f" ({_money(saving * 12, currency)} a year)"
    if best is None:
        return said
    said += f" {worst}"
    if saving > 0:
        return f"{said}, and up to {_money(best, currency)} a month {_when(option)}"
    if best > 0:
        return f"{said}, or saves up to {_money(best, currency)} a month {_when(option)}"
    if best < 0:
        return f"{said}, and {_money(best, currency)} more at best"
    return f"{said}, and no more than today {_when(option)}"


def _said(result: ReviewResult) -> list[str]:
    """What the figures rest on. The network note is said under "Not checked"."""
    if result.item.unsupported:                     # nothing was worked out from them
        return []
    option = result.chosen or _keep_of(result)
    elsewhere = told_elsewhere(result)
    return [printable(result.item, text) for text in [
        *(a for a in (option.assumptions if option else []) if a not in elsewhere),
        *(n for n in result.item.notes if not n.startswith(NETWORK_NOTE))]]


def _assumptions(result: ReviewResult) -> list:
    said = _said(result)
    if not said:
        return []
    return [_p(f"Assumptions: {'; '.join(said)}.", 9, GREY, spaceBefore=3)]


def _load(result: ReviewResult) -> list:
    """Each dimension with its limit, and today's load beside the expected one."""
    keep = _keep_of(result)
    chosen = result.chosen or keep
    changes = result.outcome in CHANGES and bool(chosen.expected)
    if not chosen.expected:             # turned off or moved: only today's load is left
        chosen = keep
    heading = _heading("Expected load" if changes else "Load")
    story = [heading]
    load = result.item.function_load
    if load:
        said = (f"Today: {load.executions_month:,.0f} executions and "
                f"{load.gb_seconds_month:,.0f} GB-seconds a month (GB of memory times seconds "
                "of running).")
        if load.memory_mb is not None:
            said += f" The highest memory use of one instance is {load.memory_mb:.0f} MB."
        story.append(_p(said))
    if chosen.expected:
        rows = [["", "Today", *(["After the change"] if changes else []), "Limit"]]
        for key, value in chosen.expected.items():
            rows.append([DIMENSIONS.get(key, key),
                         f"{keep.expected[key]:.1f}%" if key in keep.expected else "-",
                         *([f"{value:.1f}%"] if changes else []),
                         f"{chosen.limits[key]:g}%"])
        widths = [110, 120, 152, 120] if changes else [160, 182, 160]
        story.append(_columns(rows, widths))
    return story if len(story) > 1 else []


def _why(result: ReviewResult) -> list:
    story = [_heading("Why")]
    for reason in result.reasons:
        title = reason.title + (f", updated {reason.updated}" if reason.updated else "")
        address = escape(_safe(reason.url), {'"': "&quot;"})
        if reason.url.startswith("https://"):
            address = f'<link href="{address}" color="{GREEN}">{address}</link>'
        story += [
            _p(reason.text, spaceBefore=4, spaceAfter=4),
            _p(f'"{reason.quote}"', 10, GREY, leftIndent=14, keepWithNext=True),
            _p(title, 9, GREEN, True, leftIndent=14, keepWithNext=True),
            _markup(address, 8, GREY, leftIndent=14, spaceAfter=4)]
    return story


def _change(result: ReviewResult) -> list:
    story = []
    for block in change_blocks(result):
        if block.style == "heading":
            story.append(_heading(block.text))
        elif block.style == "step":
            markup = escape(_safe(block.text))
            if block.alert:
                markup += f'<br/><font color="{RED}"><b>{escape(_safe(block.alert))}</b></font>'
            story.append(KeepTogether([_markup(markup, spaceAfter=3)]))
        else:
            text = f"- {block.text}" if block.style == "item" else block.text
            story.append(_p(text, spaceAfter=3, keepWithNext=block.style == "lead"))
    return story


def _others(result: ReviewResult, currency: str) -> list:
    others = [o for o in result.options if o != result.chosen]
    if not others:
        return []
    heading = ("Other options considered" if result.chosen
               else "Options calculated (none was chosen)")
    said = {*_said(result), *(printable(result.item, t) for t in told_elsewhere(result))}
    shown: list[list[str]] = []                     # the code problems already listed
    return [_heading(heading),
            *(_p(_option(result, o, currency, said, shown), spaceAfter=3) for o in others)]


def _option(result: ReviewResult, option: Option, currency: str, said: set[str],
            shown: list[list[str]]) -> str:
    """One line about an option. What the page has already said is not said again."""
    keep = _keep_of(result)
    if option.id == "keep":
        verb = f"Keep {option.target}"
    elif option.action == "shutdown":
        verb = "Turn the VM off"
    elif _is_move(option):
        verb = f"Move to {option.target}"
    elif option.id.startswith("vm:"):
        verb = f"Move to a VM, {option.target}"
    elif result.item.kind == "function_app":
        verb = f"Change to {option.target}"
    else:
        verb = f"Resize to {option.target}"

    problems = [printable(result.item, p) for p in option.problems]
    # Only what was found in the code, not why it could not be looked at.
    code = [p for p in problems if p.startswith("the code: ") and p != f"the code: {FAILED}"]
    if code:
        code += [p for p in problems if re.fullmatch(r"and \d+ more", p)]
    if code and code in shown:
        first = problems.index(code[0])
        problems = [p for p in problems if p not in code]
        problems.insert(first, "the same problems in the code as above")
    elif code:
        shown.append(code)

    if problems:
        trouble = f"Problems: {'; '.join(problems)}."
    elif not _is_move(option):
        trouble = "Fits."
    elif not result.chosen:
        trouble = ("Nothing was found that rules it out, but a person has to check the code "
                   "first.")
    elif not result.code_checked:
        trouble = ("A first scan of the code found nothing that rules it out; the model did "
                   "not read the code.")
    else:
        trouble = "Fits."
    line = (f"{verb}: {_cost(option, keep, currency, ' a month')}, "
            f"{_saving(option, currency)}. {trouble}")

    assumptions = [printable(result.item, a) for a in option.assumptions]
    new = [a for a in assumptions if a not in said]
    said.update(new)
    if new:
        label = "Assumes" if len(new) == len(assumptions) else "Also assumes"
        line += f" {label}: {'; '.join(new)}."
    return line


def _files(result: ReviewResult) -> list:
    files = result.files
    if not files or files.status in ("no_repo", "failed"):      # said under "Not checked"
        return []
    story = [_heading("Files related to this resource")]
    if files.note:                                  # first: it says how far to trust them
        story.append(_p(f"Note: {files.note}.", 9, GREY, spaceAfter=3, keepWithNext=True))
    more = len(files.files) - MOST_FILES
    for number, found in enumerate(files.files[:MOST_FILES], 1):
        line = "" if found.line is None else f", line {found.line}"
        story.append(_p(printable(result.item, f"{found.path}{line}: {found.why}"), spaceAfter=3,
                        keepWithNext=more > 0 and number == MOST_FILES))
    if more > 0:
        story.append(_p(f"and {more} more in results.json", color=GREY))
    return story


def _not_checked(result: ReviewResult) -> list:
    item, lines = result.item, []
    # Whether turning off or a move to Functions was open to this VM at all.
    vm = item.kind == "vm" and bool(result.options) and item.load is not None
    no_cpu = vm and item.load.cpu_max is None
    network = next((n for n in item.notes if n.startswith(NETWORK_NOTE)), None)
    if network:                                     # there was data, but unusable
        said = f"{network[0].upper()}{network[1:]}"
    elif item.load and item.load.network_p95_mbps is None:
        said = "Network: no data"
    else:
        said = None
    if said:
        if vm and not no_cpu and item.load.network_p95_mbps is None:
            said += ", so turning the VM off was not considered"
        lines.append(f"{said}.")
    if no_cpu:
        lines.append("The data has no average or highest CPU, so neither turning the VM off "
                     "nor a move to Azure Functions was considered.")
    elif (vm and result.scan and not under_pressure(item.load)
          and not any(_is_move(o) for o in result.options)):
        lines.append("There was no price for Azure Functions, so a move to it was not "
                     "considered.")
    if result.outcome == "modify" and item.kind == "vm":
        smaller = result.chosen.vcpus < _keep_of(result).vcpus
        lines.append(f"The disks: {'a smaller' if smaller else 'another'} size "
                     f"{'allows' if smaller else 'may allow'} fewer data disks and less "
                     "disk speed. Check both before you resize.")
    lines += _code_not_checked(result)
    lines += _strict_limits(result)
    if not lines:
        return []
    # A few short lines: one left over on the next page is easy to miss.
    return [KeepTogether([_heading("Not checked"), *(_p(f"- {line}") for line in lines)])]


def _code_not_checked(result: ReviewResult) -> list[str]:
    item, files = result.item, result.files
    no_repo = item.repo_path is None and result.scan is None
    if no_repo and result.options and (not files or files.status == "no_repo"):
        if item.kind == "function_app":
            # An option that needs the code already says that it was not given.
            told = any("the code was not given" in p
                       for o in result.options for p in o.problems)
            return [] if told else ["The code: no repository was given."]
        said = "The code: no repository was given"
        if item.load and item.load.cpu_max is not None:     # else said with the CPU
            said += ", so no move to Azure Functions was considered"
        return [f"{said}."]
    if files and files.status in ("no_repo", "failed"):
        return [printable(item, f"The code: {files.note or 'it could not be searched'}.")]
    if files:
        return []
    if result.move:
        return ["Files that refer to this VM, such as infrastructure or pipeline files, were "
                "not searched for."]
    if result.outcome in CHANGES:
        return ["The code: related files were not looked for."]
    if result.options:
        why = ("that is only done when a change is proposed" if result.chosen
               else "no change was confirmed")
        return [f"The code: related files were not searched for, because {why}."]
    return []


def _strict_limits(result: ReviewResult) -> list[str]:
    item = result.item
    if not result.options or item.user_facing is not None:
        return []
    if item.kind == "function_app":
        used = []
        if any(o.id.startswith("memory:") and o.limits.get("memory") == STRICT["memory"]
               for o in result.options):
            used.append(f"{STRICT['memory']}% memory for a smaller memory size")
        if any(o.id.startswith("vm:") for o in result.options):
            used.append(f"{STRICT['cpu']}% CPU and {STRICT['memory']}% memory for a VM")
        if not used:
            return []
        return ["Whether people use this app directly: unknown, so the stricter limits were "
                f"used ({'; '.join(used)})."]
    measured = item.load and item.load.network_p95_mbps is not None
    limits = ", ".join(f"{limit}% {LABELS[key]}" for key, limit in STRICT.items()
                       if key != "network" or measured)
    return ["Whether people use this VM directly: unknown, so the stricter "
            f"limits were used for whatever a size has less of ({limits})."]
