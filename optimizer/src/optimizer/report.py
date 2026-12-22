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
from reportlab.platypus import (CondPageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from optimizer.inputs import VM_TYPE
from optimizer.models import Option, ReviewResult, RunResult

NAVY, GREEN, GREY = "#122F45", "#007564", "#466177"
PALE_GREEN, PALE_BLUE, PALE_TEXT = "#EAF4F3", "#F0F5F8", "#C1E9E3"
RED = "#A3341F"                     # only for what must not be missed
WIDTH = 502                         # A4 less the margins, in points
MOST_FILES = 10
CHANGES = ("modify", "migrate")
OUTCOMES = {"modify": "MODIFY", "migrate": "MIGRATE", "keep": "KEEP",
            "insufficient_data": "NOT ENOUGH DATA", "needs_review": "NEEDS A PERSON"}
DIMENSIONS = {"cpu": "CPU", "memory": "Memory", "network": "Network"}
GAP = Spacer(1, 10)


def write_json(run: RunResult, path: Path) -> None:
    # The raw payload is the backend's own, and the path is on someone's computer.
    data = run.model_dump(mode="json", exclude={
        "results": {"__all__": {"item": {"raw", "repo_path"}}}})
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

    story = _summary(run)
    for result in run.results:
        story += _resource(result, run.currency)
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=40, rightMargin=40, topMargin=42,
                      bottomMargin=60, title="Azure compute review"
                      ).build(story, onFirstPage=frame, onLaterPages=frame)


def _check_figures(run: RunResult) -> None:
    for result in run.results:
        if result.chosen and result.chosen not in result.options:
            raise ValueError(f"{result.item.name}: the chosen option is not among the options")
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


def _table(rows: list[list[Paragraph]], widths: list[int], background: str) -> Table:
    """Never split: every table here is a few short rows."""
    table = Table(rows, colWidths=widths, splitByRow=0, spaceBefore=4, spaceAfter=4)
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(background)),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 12),
                               ("TOPPADDING", (0, 0), (-1, -1), 5),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return table


def _columns(rows: list[list[str]], widths: list[int]) -> Table:
    """A light table whose first row names the columns."""
    head = [_p(text.upper(), 8, GREEN, True) for text in rows[0]]
    return _table([head, *([_p(text) for text in row] for row in rows[1:])], widths, PALE_BLUE)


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
    money = [run.monthly_saving, run.monthly_saving * 12]
    box = _table([[_p(f"{period} {what}", 10, PALE_TEXT, True) for period in ("MONTHLY", "ANNUAL")],
                  [_p(_money(n, run.currency), 24, "#FFFFFF", True) for n in money]],
                 [WIDTH // 2] * 2, NAVY)
    note = _table([[_p("Proposed changes. Nothing was changed in Azure.", 11, bold=True)]],
                  [WIDTH], PALE_GREEN)
    return [
        _p("AZURE    /    COST REVIEW", 10, GREEN, True), GAP,
        _p("Virtual machine review", 27, bold=True), GAP,
        _p(f"{run.created_at:%Y-%m-%d}", 11, GREY), _p(counted, 11, GREY), GAP,
        box, note,
        _p("Only compute is priced. Disks, IP addresses, storage, monitoring, reservations "
           "and savings plans are not included.", 9, GREY)]


# --- one resource ---

def _keep_of(result: ReviewResult) -> Option | None:
    """The option that shows what the VM costs and carries today."""
    return next((o for o in result.options if o.id == "keep"), None)

def _resource(result: ReviewResult, currency: str) -> list:
    item = result.item
    kind = "Virtual machine" if item.type.lower() == VM_TYPE.lower() else item.type
    about = [kind, item.region, item.vm_size]
    if not item.unsupported:                        # its metrics were never read
        days = round(item.hours_of_data / 24, 1)
        about.append(f"{days:g} day{'' if days == 1 else 's'} of data")
    colour = GREEN if result.outcome in (*CHANGES, "keep") else RED
    story = [
        CondPageBreak(200), Spacer(1, 18),
        _p(item.name, 18, bold=True, keepWithNext=True),
        _p("    /    ".join(a for a in about if a), 9, GREY, keepWithNext=True),
        _p(OUTCOMES[result.outcome], 14, colour, True, spaceBefore=6, keepWithNext=True),
        *_warning(result)]
    if result.chosen:
        story += [*_costs(result, currency), *_load(result), *_why(result),
                  *_others(result, currency), *_files(result)]
        if result.risks:
            story += [_heading("Risks"), *(_p(f"- {risk}") for risk in result.risks)]
    else:
        missing = result.outcome == "insufficient_data"
        story += [_heading("What is missing" if missing else "What went wrong"),
                  *(_p(f"- {problem}") for problem in result.problems)]
    return story + _not_checked(result)


def _warning(result: ReviewResult) -> list:
    """So that neither "keep" nor "no decision" reads as "all is well"."""
    keep = _keep_of(result)
    if result.outcome in CHANGES or not keep or not keep.problems:
        return []
    return [_p(f"This does not mean all is well. The VM is over a limit today: "
               f"{'; '.join(keep.problems)}.", 11, RED, True, spaceAfter=4)]


def _costs(result: ReviewResult, currency: str) -> list:
    item, chosen = result.item, result.chosen
    changes = result.outcome in CHANGES
    rows = [["", "VM size", "Monthly cost"],
            ["Current", item.vm_size, _money(_keep_of(result).monthly_cost, currency)]]
    if changes:
        rows.append(["Proposed", chosen.target, _money(chosen.monthly_cost, currency)])
    story = [_columns(rows, [110, 232, 160])]
    if changes:
        said = _difference(chosen.saving, currency)
        if chosen.saving:
            said += f" ({_money(chosen.saving * 12, currency)} a year)"
        story.append(_p(f"{said[0].upper()}{said[1:]}", 12,
                        GREEN if chosen.saving >= 0 else RED, True, keepWithNext=True))
    assumptions = [*chosen.assumptions, *item.notes]
    if assumptions:
        story.append(_p(f"Assumptions: {'; '.join(assumptions)}.", 9, GREY, spaceBefore=3))
    return story


def _load(result: ReviewResult) -> list:
    """Each dimension with its limit, and today's load beside the expected one."""
    chosen = result.chosen
    today = _keep_of(result).expected
    changes = result.outcome in CHANGES
    rows = [["", "Today", *(["After the change"] if changes else []), "Limit"]]
    for key, value in chosen.expected.items():
        rows.append([DIMENSIONS.get(key, key), f"{today[key]:.1f}%",
                     *([f"{value:.1f}%"] if changes else []),
                     f"{chosen.limits[key]:g}%"])
    widths = [110, 120, 152, 120] if changes else [160, 182, 160]
    return [_heading("Expected load" if changes else "Load"), _columns(rows, widths)]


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


def _others(result: ReviewResult, currency: str) -> list:
    others = [o for o in result.options if o != result.chosen]
    if not others:
        return []
    return [_heading("Other options considered"),
            *(_p(_option(o, currency), spaceAfter=3) for o in others)]


def _option(option: Option, currency: str) -> str:
    verb = "Keep" if option.id == "keep" else "Resize to"
    trouble = f"Problems: {'; '.join(option.problems)}." if option.problems else "Fits."
    line = (f"{verb} {option.target}: {_money(option.monthly_cost, currency)} a month, "
            f"{_difference(option.saving, currency)}. {trouble}")
    if option.assumptions:
        line += f" Assumes: {'; '.join(option.assumptions)}."
    return line


def _files(result: ReviewResult) -> list:
    files = result.files
    if not files or files.status in ("no_repo", "failed"):      # said under "Not checked"
        return []
    story = [_heading("Files related to this resource")]
    for found in files.files[:MOST_FILES]:
        line = "" if found.line is None else f", line {found.line}"
        story.append(_p(f"{found.path}{line}: {found.why}", spaceAfter=3))
    if len(files.files) > MOST_FILES:
        story.append(_p(f"and {len(files.files) - MOST_FILES} more in results.json", color=GREY))
    if files.note:
        story.append(_p(f"Note: {files.note}.", 9, GREY))
    return story


def _not_checked(result: ReviewResult) -> list:
    item, files, lines = result.item, result.files, []
    if item.load and item.load.network_p95_mbps is None:
        lines.append("Network: no data.")
    if files and files.status in ("no_repo", "failed"):
        lines.append(f"The code: {files.note or 'it could not be searched'}.")
    elif not files and result.outcome in CHANGES:
        lines.append("The code: related files were not looked for.")
    if result.options and item.user_facing is None:
        lines.append("Whether people use this VM directly: unknown, "
                     "so the stricter limits were used.")
    if not lines:
        return []
    return [_heading("Not checked"), *(_p(f"- {line}") for line in lines)]
