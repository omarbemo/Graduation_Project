"""Generate a PDF from two inventories and the estimator's change explanations."""
import argparse
import json
from pathlib import Path
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, KeepTogether

ROOT = Path(__file__).resolve().parent
EXAMPLE = ROOT.parent / "estimate_saving_tool" / "example"
NAVY, GREEN, GREY = "#122F45", "#007564", "#466177"


def inventory(path):
    rows = json.loads(path.read_text(encoding="utf-8"))["resources"]
    index = {r["azureResourceId"].lower(): r for r in rows}
    if len(index) != len(rows):
        raise ValueError("Duplicate Azure resource ID")
    return index


def report(original, modified, changes, output):
    old, new = inventory(original), inventory(modified)
    data = json.loads(changes.read_text(encoding="utf-8"))
    items = data["changes"]
    changed = {k for k in old if old[k] != new.get(k)}
    if old.keys() != new.keys() or len(items) != len(changed):
        raise ValueError("Inventory changes do not match the resize report")
    for item in items:
        k = item["azureResourceId"].lower()
        field = item["field"]
        if (k not in changed or old[k][field] != item["before"] or new[k][field] != item["after"]
                or old[k]["name"] != item["name"]):
            raise ValueError("Stale change details")
        changed.remove(k)
        if round(item["currentMonthlyCost"] - item["proposedMonthlyCost"], 2) != item["monthlySaving"]:
            raise ValueError("Inconsistent resource savings")
    saved = round(sum(i["monthlySaving"] for i in items), 2)
    if (saved != data["monthlySaving"] or round(saved*12, 2) != data["annualSaving"]
            or round(data["currentMonthlyCost"]-data["proposedMonthlyCost"], 2) != saved):
        raise ValueError("Inconsistent report totals")

    def p(text, size=11, color=NAVY, bold=False):
        return Paragraph(escape(str(text)), ParagraphStyle("text", fontName="Helvetica-Bold" if bold else "Helvetica",
                         fontSize=size, leading=size*1.37, textColor=colors.HexColor(color)))

    def table(rows, widths, bg):
        result = Table(rows, colWidths=widths)
        result.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),colors.HexColor(bg)),
                                    ("LEFTPADDING",(0,0),(-1,-1),12),
                                    ("TOPPADDING",(0,0),(-1,-1),8),
                                    ("BOTTOMPADDING",(0,0),(-1,-1),8)]))
        return result

    def money(n):
        return f"${n:,.2f}" if data["currency"] == "USD" else f"{n:,.2f} {data['currency']}"

    def frame(canvas, doc):
        canvas.setFillColor(colors.HexColor(GREEN))
        canvas.rect(0, A4[1]-7, A4[0], 7, fill=1, stroke=0)
        canvas.setFont("Helvetica-Bold", 9)
        canvas.drawString(46, 34, "AZURE   /   PROPOSED CHANGES")
        canvas.drawRightString(A4[0]-46, 34, f"{data['currency']}     /     {doc.page:02}")

    doc = SimpleDocTemplate(str(output), pagesize=A4, leftMargin=40, rightMargin=40,
                            topMargin=42, bottomMargin=60, title="Azure compute savings")
    gap = Spacer(1, 12)
    story = [p("AZURE    /    COST REVIEW", 10, GREEN, True), gap,
             p("Estimated compute savings", 27, NAVY, True),
             p(f"Reviewed {len(old)}   /   Proposed changes {len(items)}   /   Unchanged {len(old)-len(items)}", 11, GREY),
             gap, table([[p(t, 10, "#C1E9E3", True) for t in ("MONTHLY SAVINGS", "ANNUAL SAVINGS")],
                         [p(money(data[key]), 24, "#FFFFFF", True) for key in ("monthlySaving", "annualSaving")]],
                        [251,251], NAVY),
             table([[p("Current monthly bill    " + money(data["currentMonthlyCost"]), 11),
                     p("Proposed monthly bill    " + money(data["proposedMonthlyCost"]), 11)]],
                   [251,251], "#EAF4F3"), gap]
    for c in items:
        r = old[c["azureResourceId"].lower()]
        story.append(KeepTogether([gap, p(c["name"], 19, NAVY, True),
            p(f"{r.get('resourceGroup','')}    /    {r.get('region',r.get('location',''))}    /    Virtual machine",10,GREY),
            gap, table([[p(t,9,GREEN,True) for t in ("VM SIZE","HOURLY RATE","MONTHLY COST")]] +
                        [[p(("Current    " if key == "before" else "Proposed    ") + c[key],10,NAVY,True),p(f"${c[rate]:.3f}"),p(money(c[cost]))]
                         for key,rate,cost in [("before","currentHourlyRate","currentMonthlyCost"),
                                              ("after","proposedHourlyRate","proposedMonthlyCost")]],
                       [210,130,162],"#F0F5F8"), gap,
            p(f"Estimated savings of {money(c['monthlySaving'])} per month and {money(c['annualSaving'])} per year",12,GREEN,True),
            gap,p("Why consider this resize?",13,NAVY,True),p(c["reason"])]))
        for ref in c.get("references", []):
            story.extend([gap, p("Retrieved guidance  /  " + ref["source"], 10, GREEN, True),
                          p(ref["text"], 10, GREY)])
    if items:
        story.extend([gap, p("Before resizing",13,NAVY,True), p(data["caution"])])
    story.append(KeepTogether([
                              gap, p("Calculation assumptions",11,GREY,True), p(data["basis"],10,GREY)]))
    doc.build(story, onFirstPage=frame, onLaterPages=frame)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key, filename in [("original","resources"), ("modified","modified"), ("changes","changes")]:
        parser.add_argument("--"+key, type=Path, default=EXAMPLE / (filename+".json"))
    parser.add_argument("--output", type=Path, default=ROOT/"report.pdf")
    report(**vars(parser.parse_args()))


def migration_report(details, output):
    from reportlab.lib.styles import getSampleStyleSheet
    styles = getSampleStyleSheet()
    item = details["changes"][0]
    est = item["estimate"]
    def text(s, style="BodyText"):
        return Paragraph(escape(str(s)), styles[style])
    def price(n):
        return f"${n:,.2f}" if n>=0 else f"-${-n:,.2f}"
    rows = [["CPU scenario","Functions / month","Savings / month","Savings / year"]]
    for label,k in [("Average above idle","low_usage"),("Sustained peak","high_usage")]:
        v = est[k]
        rows.append([label,price(v["functions_cost"]),price(v["saving"]),price(v["saving"]*12)])
    table = Table(rows, colWidths=[130,122,112,104],rowHeights=30)
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor(NAVY)),
         ("TEXTCOLOR",(0,0),(-1,0),colors.white),("BACKGROUND",(0,1),(-1,-1),colors.HexColor("#EAF4F3")),
         ("VALIGN",(0,0),(-1,-1),"MIDDLE"),("ALIGN",(1,1),(-1,-1),"RIGHT")]))
    story=[text("CloudSage   /   Migration review","Heading2"),text("FastAPI on Azure Functions","Title"),
           text(f'{item["name"]} to {item["target"]}   |   Flex Consumption   |   USD',"Heading3"),
           text(item["reason"]),text("Cost scenarios","Heading2"),
           text(f'Current VM compute bill of {price(item["currentMonthlyCost"])} per month. CPU averaged {est["avg_cpu"]:g}% and peaked at {est["peak_cpu"]:g}% over {est["hours_of_data"]:g} hours.'),
           Spacer(1,14),table,Spacer(1,10),text("Negative savings indicate a cost increase. "+est["note"]),
           text(details["pricing"]+". "+details["assumptions"]),text("Before changing traffic","Heading2"),
           text("Review the generated files and required settings. Test the complete approved application in isolation. Verify function keys, database access, API responses and performance. Compare measured costs with the current bill before approving a switch. Keep the VM available for rollback.")]
    for ref in item.get("references",[]):
        story.extend([text("Retrieved guidance","Heading2"),text(ref["source"]),text(ref["text"])])
    SimpleDocTemplate(str(output),pagesize=A4,leftMargin=55,rightMargin=55,topMargin=42,bottomMargin=45).build(story)
