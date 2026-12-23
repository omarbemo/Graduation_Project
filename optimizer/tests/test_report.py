"""The report is read back from the finished PDF, as a person would see it."""
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pymupdf
import pytest

from builders import VM_ID, vm
from optimizer.calculator import vm_options
from optimizer.models import CitedReason, CodeFiles, FileRef, ReviewResult, RunResult
from optimizer.prices import NoPrice
from optimizer.report import write_json, write_pdf

PRICES = {"Standard_D4s_v5": .192, "Standard_D2s_v5": .096, "Standard_D8s_v5": .384}
URL = "https://learn.microsoft.com/azure/advisor/rules?a=1&b=2"


def hourly(size, region, windows, currency):
    if size not in PRICES:
        raise NoPrice(size)
    return PRICES[size]


def reason(text="The VM is quiet.", url=URL):
    return CitedReason(text=text, quote="P95 of CPU and Outbound Network utilization",
                       title="Azure Advisor resize rules", url=url, updated="2026-04-01")


def changed(item=None, **fields):
    """A reviewed VM with a change to Standard_D2s_v5."""
    item = item or vm()
    options = vm_options(item, hourly)
    chosen = next(o for o in options if o.id == "resize:Standard_D2s_v5")
    return ReviewResult(**{
        "item": item, "outcome": "modify", "options": options, "chosen": chosen,
        "reasons": [reason()], **fields})


def kept(item=None, **fields):
    item = item or vm()
    options = vm_options(item, hourly)
    return ReviewResult(**{"item": item, "outcome": "keep", "options": options,
                           "chosen": options[0], "reasons": [reason()], **fields})


def run_of(*results, **fields):
    saving = sum(r.chosen.saving for r in results if r.outcome in ("modify", "migrate", "shutdown"))
    return RunResult(**{
        "created_at": datetime(2026, 12, 22, tzinfo=timezone.utc), "currency": "USD",
        "results": list(results), "monthly_saving": round(saving, 2), **fields})


@pytest.fixture
def run():
    return run_of(changed())


def read_pdf(run, tmp_path):
    path = tmp_path / "report.pdf"
    write_pdf(run, path)
    return pymupdf.open(path)


@pytest.fixture
def pdf_text(tmp_path):
    """All the words of the PDF on one line, so that wrapping does not matter."""
    def text(run):
        pages = "\n".join(page.get_text() for page in read_pdf(run, tmp_path))
        return " ".join(pages.split())
    return text


def test_pdf_shows_the_decision(run, pdf_text):
    text = pdf_text(run)
    for part in ("web-vm-01", "Standard_D2s_v5", "$70.08", "P95 of CPU", "Proposed changes",
                 "Proposed changes. Nothing was changed in Azure.", "MODIFY",
                 "Saves $70.08 a month", "$840.96", "2026-12-22", "1 change",
                 "7 days of data", "Azure Advisor resize rules", "updated 2026-04-01",
                 "CPU 18.0% 36.0% 40%", "Memory 26.0% 52.0% 60%", "Only compute is priced"):
        assert part in text
    assert "0 keep" not in text


def test_quote_source_is_a_link(run, tmp_path):
    links = [link.get("uri") for page in read_pdf(run, tmp_path) for link in page.get_links()]
    assert links == [URL]


@pytest.mark.parametrize("url", ["http://example.com/a", "javascript:alert(1)",
                                 "file:///etc/passwd"])
def test_only_https_is_linked(url, tmp_path):
    pdf = read_pdf(run_of(changed(reasons=[reason(url=url)])), tmp_path)
    assert not [link for page in pdf for link in page.get_links()]


def test_a_quote_in_the_address_stays_inside_the_link(tmp_path):
    url = 'https://example.com/a?q="><b>'
    pdf = read_pdf(run_of(changed(reasons=[reason(url=url)])), tmp_path)
    assert [link["uri"] for page in pdf for link in page.get_links()] == [url]


def test_extra_cost_is_not_called_a_saving(pdf_text):
    result = changed()
    result.chosen.saving = -70.08
    result.chosen.monthly_cost = 210.24
    text = pdf_text(run_of(result))
    assert "costs $70.08 more" in text.lower()
    assert "MONTHLY EXTRA COST" in text and "$840.96" in text
    assert "SAVING" not in text and "Saves" not in text and "$-" not in text


def test_an_overloaded_keep_is_not_all_well(pdf_text):
    text = pdf_text(run_of(kept(vm(cpu=92), risks=["The VM is too busy."])))
    assert "KEEP" in text
    assert "This does not mean all is well" in text
    assert "CPU 92.0% is above the 80% limit" in text
    assert "The VM is too busy." in text


def test_a_calm_keep_has_no_warning(pdf_text):
    text = pdf_text(run_of(kept()))
    assert "KEEP" in text and "all is well" not in text


def test_other_options_show_cost_and_trouble(pdf_text):
    text = pdf_text(run_of(kept(vm(memory=40))))
    assert "Resize to Standard_D2s_v5: $70.08 a month, saves $70.08 a month" in text
    assert "memory 80.0% is above the 60% limit" in text
    text = pdf_text(run_of(changed()))
    assert "Keep Standard_D4s_v5: $140.16 a month, no change in cost. Fits." in text


def test_list_price_is_labelled(pdf_text):
    text = pdf_text(run_of(changed(vm(monthly_cost=None))))
    assert "list price for 730 hours, not your bill" in text


def test_notes_and_other_currency(pdf_text):
    item = vm(notes=["operating system not given, priced as Linux"], currency="EUR")
    text = pdf_text(run_of(changed(item), currency="EUR"))
    assert "operating system not given, priced as Linux" in text
    assert "70.08 EUR" in text and "$" not in text


def test_missing_data_is_listed(pdf_text):
    item = vm(load=None, hours_of_data=3, missing=["3 hours of data, at least 7 days needed",
                                                  "no memory data"])
    text = pdf_text(run_of(ReviewResult(item=item, outcome="insufficient_data",
                                        problems=item.missing)))
    for part in ("NOT ENOUGH DATA", "What is missing", "3 hours of data", "no memory data",
                 "0.1 days of data", "1 not enough data"):
        assert part in text


def test_needs_a_person_says_what_went_wrong(pdf_text):
    item = vm(cpu=92)
    result = ReviewResult(item=item, outcome="needs_review",
                          options=vm_options(item, hourly),
                          problems=["The model gave no answer."])
    text = pdf_text(run_of(result))
    for part in ("NEEDS A PERSON", "What went wrong", "The model gave no answer.",
                 "CPU 92.0% is above the 80% limit", "1 needs a person"):
        assert part in text


def test_files_are_listed_up_to_ten(pdf_text):
    files = CodeFiles(status="found", note="the name is built from a template in these files",
                      files=[FileRef(path=f"infra/f{n}.tf", line=n, why="defines the size")
                             for n in range(1, 14)])
    text = pdf_text(run_of(changed(files=files)))
    assert "infra/f10.tf, line 10: defines the size" in text
    assert "infra/f11.tf" not in text
    assert "and 3 more in results.json" in text
    assert "built from a template" in text
    assert "The code:" not in text


@pytest.mark.parametrize("files, said", [
    (CodeFiles(status="no_repo", note="no repository was given"), "The code: no repository was given"),
    (CodeFiles(status="failed", note="the files could not be searched"),
     "The code: the files could not be searched"),
    (None, "The code: related files were not looked for"),
    (CodeFiles(status="none", note="found in no file"), "found in no file"),
])
def test_missing_files_are_explained(files, said, pdf_text):
    item = vm() if files and files.status == "no_repo" else vm(repo_path=Path("repo"))
    assert said in pdf_text(run_of(changed(item, files=files)))


def test_what_was_not_checked(pdf_text):
    text = pdf_text(run_of(changed()))
    assert "Network: no data" in text
    # No network figure, so no network limit was used.
    assert ("unknown, so the stricter limits were used for whatever a size has less of "
            "(40% CPU, 60% memory).") in " ".join(text.split())
    text = pdf_text(run_of(changed(vm(network=100))))
    assert ("unknown, so the stricter limits were used for whatever a size has less of "
            "(40% CPU, 60% memory, 40% network).") in " ".join(text.split())
    item = vm(network=100, user_facing=False, cpu_avg=10, cpu_max=30,
              repo_path=Path("repo"))
    text = pdf_text(run_of(kept(item, files=CodeFiles(status="none"))))
    assert "Not checked" not in text


def test_awkward_text_still_builds(pdf_text):
    result = changed(vm(name="خادم <web> & co"),
                     risks=["CPU ≤ 40% → ok, memory ≥ 1", "bell\x07here\nnext \ud800"])
    text = pdf_text(run_of(result))
    assert "???? <web> & co" in text
    assert "CPU <= 40% to ok, memory >= 1" in text
    assert "bell?here next ?" in text


def test_very_long_text_runs_over_pages(tmp_path):
    long = ("word " * 2000).strip() + " THE-END"
    name = "n" * 200
    files = CodeFiles(status="found", files=[FileRef(path="p" * 300, line=None, why=long)])
    result = changed(vm(name=name), reasons=[reason(long)], risks=[long], files=files)
    pdf = read_pdf(run_of(result), tmp_path)
    assert pdf.page_count > 2
    text = "".join(page.get_text() for page in pdf)
    assert name in text.replace("\n", "")
    assert text.count("THE-END") == 3
    for page in pdf:                                  # nothing runs off the paper
        for *box, word, _, _, _ in page.get_text("words"):
            assert box[0] >= 0 and box[2] <= page.rect.width and box[3] <= page.rect.height, word


def test_wrong_total_is_refused(run, tmp_path):
    run.monthly_saving = 99
    with pytest.raises(ValueError):
        write_pdf(run, tmp_path / "report.pdf")
    assert not (tmp_path / "report.pdf").exists()


def test_a_chosen_option_outside_the_options_is_refused(tmp_path):
    result = changed()
    result.chosen = result.chosen.model_copy(update={"monthly_cost": 1})
    with pytest.raises(ValueError):
        write_pdf(run_of(result), tmp_path / "report.pdf")
    assert not (tmp_path / "report.pdf").exists()


def test_json_has_no_raw_payload(tmp_path):
    item = vm(raw={"secret": "payload"}, repo_path=Path("/home/someone/repo"),
              name="خادم \ud800")
    write_json(run_of(changed(item)), tmp_path / "results.json")
    written = (tmp_path / "results.json").read_text(encoding="utf-8")
    data = json.loads(written)
    saved = data["results"][0]["item"]
    assert "raw" not in saved and "repo_path" not in saved
    assert "payload" not in written and "someone" not in written
    assert saved["azure_resource_id"] == item.azure_resource_id
    assert data["monthly_saving"] == 70.08


# --- what a reader must not be misled about ---

NOT_LOOKED = ("The code: related files were not searched for, because that is only done "
              "when a change is proposed.")
NOT_CONFIRMED = ("The code: related files were not searched for, because no change was "
                 "confirmed.")
UNDECIDED = "The model gave no answer that passed the checks."


def undecided(item=None):
    item = item or vm()
    return ReviewResult(item=item, outcome="needs_review",
                        options=vm_options(item, hourly), problems=[UNDECIDED])


@pytest.mark.parametrize("result, said", [(kept(), NOT_LOOKED), (undecided(), NOT_CONFIRMED)],
                         ids=["keep", "needs a person"])
def test_code_that_was_not_searched_is_said(result, said, pdf_text):
    result.item.repo_path = Path("repo")
    assert said in pdf_text(run_of(result))


def test_the_network_note_replaces_no_data(pdf_text):
    item = vm(notes=["network not checked: only 10 samples, at least 84 needed"])
    text = pdf_text(run_of(changed(item)))
    assert "Network not checked: only 10 samples, at least 84 needed." in text
    assert "Network: no data" not in text and "Assumptions" not in text
    assert text.count("only 10 samples") == 1


def test_notes_are_kept_without_a_decision(pdf_text):
    item = vm(notes=["operating system not given, priced as Linux",
                     "network not checked: no usable figure"])
    text = pdf_text(run_of(undecided(item)))
    assert "Assumptions: operating system not given, priced as Linux." in text
    assert "Network not checked: no usable figure." in text


def test_a_person_gets_the_figures_to_decide_with(pdf_text):
    text = pdf_text(run_of(undecided(vm(monthly_cost=None))))
    for part in ("Current Standard_D4s_v5 $140.16", "CPU 18.0% 80%", "Memory 26.0% 80%",
                 "Options calculated (none was chosen)",
                 "Keep Standard_D4s_v5: $140.16 a month",
                 "Resize to Standard_D2s_v5: $70.08 a month",
                 "Assumptions: list price for 730 hours, not your bill."):
        assert part in text
    assert "Proposed $" not in text and "Why" not in text


def test_the_backend_id_tells_equal_names_apart(pdf_text):
    text = pdf_text(run_of(changed(vm(name="خادم", id="vm-41")),
                           kept(vm(name="جهاز", id="vm-42"))))
    assert "ID vm-41" in text and "ID vm-42" in text


def test_the_overview_has_a_row_per_resource(pdf_text):
    saves = changed(vm(name="a" * 60, id="1"))
    costs = changed(vm(name="bigger", id="2"))
    costs.chosen.saving = -140.16
    busy = kept(vm(cpu=92, name="busy", id="3"))
    calm = kept(vm(name="calm", id="4"))
    text = pdf_text(run_of(saves, costs, busy, calm))
    start, end = "Overview", "calm KEEP -"          # the calm VM is the last row
    table = text[text.index(start):text.index(end) + len(end)]
    assert "a" * 37 + "..." in table and "a" * 38 not in table
    assert "MODIFY saves $70.08" in table
    assert "bigger MODIFY costs $140.16 more" in table
    assert "busy KEEP, over a limit today -" in table
    assert table.count("over a limit today") == 1


def test_a_long_overview_splits_over_pages(tmp_path):
    results = [kept(vm(name=f"vm-number-{n:02}", id=str(n))) for n in range(80)]
    pages = [page.get_text() for page in read_pdf(run_of(*results), tmp_path)]
    first_rows = [text for text in pages if "OUTCOME" in text]      # the repeated head
    assert len(first_rows) > 1 and "OUTCOME" in pages[0]
    assert all(f"vm-number-{n:02}" in "".join(first_rows) for n in range(80))


def test_mixed_signs_are_called_net(pdf_text):
    dearer = changed(vm(id="2"))
    dearer.chosen.saving = -100
    text = pdf_text(run_of(changed(), dearer))
    assert "NET MONTHLY EXTRA COST" in text and "NET ANNUAL EXTRA COST" in text
    dearer = changed(vm(id="2"))
    dearer.chosen.saving = -10
    assert "NET MONTHLY SAVING" in pdf_text(run_of(changed(), dearer))
    assert "NET" not in pdf_text(run_of(changed(), changed(vm(id="2"))))


def test_a_smaller_size_is_said_to_allow_less_disk(pdf_text):
    assert ("The disks: a smaller size allows fewer data disks and less disk speed. "
            "Check both before you resize.") in pdf_text(run_of(changed()))


@pytest.mark.parametrize("target", ["Standard_D4as_v5", "Standard_D8s_v5"])
def test_a_size_that_is_not_smaller_may_still_allow_less_disk(target, pdf_text):
    result = changed()
    chosen = result.chosen.model_copy(update={
        "target": target, "vcpus": 8 if "D8" in target else 4})
    result.options.append(chosen)
    result.chosen = chosen
    text = pdf_text(run_of(result))
    assert ("The disks: another size may allow fewer data disks and less disk speed. "
            "Check both before you resize.") in text
    assert "a smaller size allows" not in text


@pytest.mark.parametrize("result", [kept(), undecided()], ids=["keep", "needs a person"])
def test_disks_are_not_mentioned_without_a_change(result, pdf_text):
    assert "The disks" not in pdf_text(run_of(result))


def test_the_subscription_in_a_name_or_id_is_not_printed(pdf_text):
    secret = VM_ID.split("/")[2]
    text = pdf_text(run_of(changed(vm(name=f"vm-{secret}", id=VM_ID)),
                           kept(vm(name="calm", id=secret))))
    assert secret not in text and "/subscriptions/" not in text
    assert text.count("(hidden)") == 4      # overview, heading and two IDs
    assert "calm" in text


def test_the_days_the_data_covers_are_printed(pdf_text):
    item = vm(first_day=date(2026, 12, 7), last_day=date(2026, 12, 14))
    assert "7 days of data, 2026-12-07 to 2026-12-14" in pdf_text(run_of(changed(item)))


def test_a_shutdown_is_counted_as_a_change_and_says_nothing_of_disks(pdf_text):
    item = vm(cpu=0.4, cpu_max=0.5, network=1)
    options = vm_options(item, hourly)
    off = ReviewResult(item=item, outcome="shutdown", options=options, chosen=options[-1],
                       reasons=[reason()])
    text = pdf_text(run_of(off))
    for part in ("TURN OFF", "1 change", "Saves $140.16 a month"):
        assert part in text
    assert "The disks:" not in text


TAGGED = {"tags": {"note": "load test on this size until end of March", "env": "prod"}}
SHOWN = "note = load test on this size until end of March, env = prod"
WARNED = "Tags of this resource (check that none speaks against this change): "


def test_a_change_shows_the_tags_and_says_to_check_them(pdf_text):
    text = pdf_text(run_of(changed(vm(raw=TAGGED))))
    assert f"MODIFY {WARNED}{SHOWN}" in text


@pytest.mark.parametrize("result", [kept, undecided], ids=["keep", "needs a person"])
def test_without_a_change_the_tags_are_only_listed(result, pdf_text):
    item = vm(cpu=95, raw=TAGGED)
    text = pdf_text(run_of(result(item)))
    assert f"above the 80% limit. Tags of this resource: {SHOWN}" in text
    assert "speaks against" not in text


@pytest.mark.parametrize("raw", [{}, {"tags": None}, {"tags": {}}, {"tags": ["env"]},
                                 {"tags": "env"}])
def test_without_tags_there_is_no_line(raw, pdf_text):
    assert "Tags of this resource" not in pdf_text(run_of(changed(vm(raw=raw))))


def test_a_tag_that_names_the_subscription_is_not_printed(pdf_text):
    own = "11111111-2222-3333-4444-555555555555"
    tags = {"link": f"/subscriptions/{VM_ID.split('/')[2]}/resourceGroups/a", "owner": own,
            own: "name only", "env": "prod"}
    item = vm(azure_resource_id=VM_ID.replace(VM_ID.split("/")[2], own), raw={"tags": tags})
    text = pdf_text(run_of(changed(item)))
    assert f"{WARNED}env = prod" in text
    assert own not in text and "/subscriptions/" not in text
    assert "link =" not in text and "owner =" not in text


def test_markup_in_a_tag_stays_text(pdf_text):
    item = vm(raw={"tags": {"<b>": "<i>a & b\nc"}})
    assert "<b> = <i>a & b c" in pdf_text(run_of(changed(item)))


def test_tag_values_that_are_not_text(pdf_text):
    item = vm(raw={"tags": {"owner": None, "cost-centre": 42}})
    assert "owner = null, cost-centre = 42" in pdf_text(run_of(changed(item)))


def test_no_tag_is_cut_off(pdf_text):
    item = vm(raw={"tags": {f"tag-{n}": "x" * 100 for n in range(50)} | {"last": "seen"}})
    text = pdf_text(run_of(changed(item)))
    assert "tag-49 = " in text and "last = seen" in text
