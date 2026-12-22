"""The report is read back from the finished PDF, as a person would see it."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pymupdf
import pytest

from builders import vm
from optimizer.calculator import vm_options
from optimizer.models import CitedReason, CodeFiles, FileRef, ReviewResult, RunResult
from optimizer.report import write_json, write_pdf

PRICES = {"Standard_D4s_v5": .192, "Standard_D2s_v5": .096, "Standard_D8s_v5": .384}
URL = "https://learn.microsoft.com/azure/advisor/rules?a=1&b=2"


def hourly(size, region, windows, currency):
    if size not in PRICES:
        raise LookupError(size)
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
    saving = sum(r.chosen.saving for r in results if r.outcome in ("modify", "migrate"))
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
    assert said in pdf_text(run_of(changed(files=files)))


def test_what_was_not_checked(pdf_text):
    text = pdf_text(run_of(changed()))
    assert "Network: no data" in text
    assert "stricter limits were used" in text
    text = pdf_text(run_of(changed(vm(network=100, user_facing=False),
                                   files=CodeFiles(status="none"))))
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
