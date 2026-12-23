"""The command: `docs` prepares the documents, `run` reviews the resources of a file
and `evaluate` measures the decisions on the examples.

Every setup problem is found before the first model call. It ends, like a file that
cannot be written, with exit code 2 and a message that says what is wrong.
"""
import argparse
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from functools import partial
from pathlib import Path

import requests
from ai_service.llm import ENV_FILE, load_dotenv, make_llm
from langchain_core.language_models import BaseChatModel

from mini_rag.doc_index import DocIndex
from optimizer.code_files import find_files
from optimizer.code_scan import scan_app, scan_triggers
from optimizer.decision import printable
from optimizer.evaluate import check_names, load_examples, measure
from optimizer.function_inputs import SITE_TYPE
from optimizer.graph import Deps, review_all
from optimizer.inputs import load_request
from optimizer.knowledge import (download, home, load_docs, load_sources, open_index,
                                 search_for)
from optimizer.models import Option, ReviewItem, ReviewResult, RunResult
from optimizer.moves import free_name, renamed, write_move
from optimizer.prices import function_prices, vm_hourly
from optimizer.readings import same
from optimizer.report import write_json, write_pdf
from optimizer.waiting import WaitingModel

PROVIDERS = ("groq", "nvidia", "ollama", "openrouter")
MOVES = "moves"         # the folder in --out with one folder for each move


class CommandError(Exception):
    """Something the user has to put right; the message says what."""


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    load_dotenv(ENV_FILE)       # first, so that everything after it sees the settings
    try:
        if args.command == "docs":
            _docs()
        elif args.command == "run":
            _run(args)
        else:
            _evaluate(args)
    except CommandError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m optimizer",
                                     description="Cost advice for Azure VMs and Function apps")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("docs", help="download the guidance pages and build the index")
    run = commands.add_parser("run", help="review the resources of a file")
    run.add_argument("input", type=Path, help="the backend's JSON")
    measured = commands.add_parser(
        "evaluate", help="review the examples and count the expected decisions")
    measured.add_argument("--runs", type=_positive, default=1,
                          help="how many times to review them all")
    for command in (run, measured):
        command.add_argument("--out", type=Path, required=True,
                             help="folder for report.pdf, results.json and moves/")
        command.add_argument("--llm", choices=PROVIDERS, required=True)
        command.add_argument("--model", help="instead of the provider's default model")
    return parser.parse_args(argv)


def _positive(text: str) -> int:
    number = int(text)          # argparse words the error for text that is no number
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def _pages() -> Path:
    return home() / "pages"


# --- the commands ---

def _docs() -> None:
    sources = load_sources()
    try:
        download(sources, _pages())
    except (RuntimeError, OSError) as error:
        raise CommandError(f"{error}\nCheck the network and run `docs` again.") from error
    _index()
    print(f"{len(sources)} pages downloaded and indexed in {home()}")


def _run(args: argparse.Namespace) -> None:
    items = _input(args.input)
    run = review_all(items, _prepare(args, items))
    # Shown before anything is written, so that no failure loses what the model answered.
    for result in run.results:
        print(_line(result, run.currency))
    _write_files(run, args.out)


def _evaluate(args: argparse.Namespace) -> None:
    try:
        path, expected = load_examples()
        items = _input(path)
        check_names(items, expected)
    except ValueError as error:
        raise CommandError(str(error)) from error
    _write_files(measure(items, expected, _prepare(args, items), args.runs), args.out)


def _write_files(run: RunResult, out: Path) -> None:
    run = _with_own_names(run)
    files = [(write_json, run, "results.json"), (write_pdf, run, "report.pdf")]
    files += [(write_move, r.move, f"{MOVES}/{r.move.name}") for r in run.results if r.move]
    written = []
    for write, what, name in files:
        try:
            write(what, out / name)
        except OSError as error:
            done = (f"; {_listed(written)} {'was' if len(written) == 1 else 'were'} "
                    f"written to {out}" if written else "")
            raise CommandError(
                f"could not write {out / name}: {error.strerror or error}{done}") from error
        written.append(name)
    print(f"Written to {out}: {_listed(written)}")


def _listed(names: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def _with_own_names(run: RunResult) -> RunResult:
    """No two moves share a name, and none has that of an app that is there already.
    Done before anything is written, so that every file names the same app."""
    taken = {r.item.name.lower() for r in run.results if same(r.item.type, SITE_TYPE)}
    results = []
    for result in run.results:
        if result.move:
            name = free_name(result.move.name, taken)
            taken.add(name)
            result = result.model_copy(update={"move": renamed(result.move, name)})
        results.append(result)
    return run.model_copy(update={"results": results})


# --- the setup ---

def _prepare(args: argparse.Namespace, items: list[ReviewItem]) -> Deps:
    """Everything a review needs, each checked before the first model call."""
    _output_folder(args.out, items)
    llm = _model(args.llm, args.model)
    index = _index()
    _check_prices(items)
    if any(item.repo_path for item in items) and not shutil.which("rg"):
        print("ripgrep (rg) is not installed, so related files cannot be searched.",
              file=sys.stderr)
    return Deps(llm=llm, hourly=vm_hourly, function_prices=function_prices,
                scan_app=lambda item: scan_app(item.repo_path, item.app_path),
                scan_triggers=lambda item: scan_triggers(item.repo_path, item.app_path),
                search=partial(search_for, index), find_files=partial(find_files, llm=llm))


def _input(path: Path) -> list[ReviewItem]:
    try:
        return load_request(path)
    except ValueError as error:
        # A message can quote an Azure resource ID, which holds the subscription ID.
        message = re.sub(r"(?i)(/subscriptions/)[^/\s]+", r"\1<hidden>", str(error))
        raise CommandError(f"cannot use the input file: {message}") from error


def _output_folder(out: Path, items: list[ReviewItem]) -> None:
    try:
        if any(_is_inside(out, item.repo_path) for item in items if item.repo_path):
            raise CommandError(f"the --out folder {out} is inside a repository that is reviewed, "
                               "and nothing may be added to that code; give another one")
        moves = out / MOVES
        if os.path.lexists(moves):
            raise CommandError(f"{moves} is there already, probably from an earlier run, and the "
                               "files of two runs must not mix; give another --out folder")
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=out):       # an existing folder can be read-only
            pass
    except OSError as error:
        raise CommandError(f"cannot write to the --out folder {out}: {error.strerror}; "
                           "give another one") from error


def _is_inside(out: Path, repo: Path) -> bool:
    """Compares the folders on the disk, as one folder can be written in several ways."""
    out = out.resolve()
    return repo.exists() and any(folder.exists() and folder.samefile(repo)
                                 for folder in (out, *out.parents))


def _model(kind: str, model: str | None) -> BaseChatModel:
    try:
        return WaitingModel(inner=make_llm(kind, model))
    except SystemExit as error:         # a missing key; the text says where to put it
        raise CommandError(str(error)) from error
    except ImportError as error:
        raise CommandError(f"the package for {kind} is not installed; run with "
                           f"`uv run --extra {kind} python -m optimizer ...`") from error
    except Exception as error:          # the text of such an error may repeat a key
        raise CommandError(f"could not set up the {kind} model ({type(error).__name__}); "
                           "check its key, the model name and the network") from error


def _index() -> DocIndex:
    """The index of the downloaded pages, built now if it is not up to date."""
    try:
        docs = load_docs(load_sources(), _pages())
    except RuntimeError as error:
        raise CommandError(str(error)) from error
    try:
        index = open_index()
        index.build(docs)
    except Exception as error:
        if "already accessed" in str(error):        # the local Qdrant folder's lock
            raise CommandError("the document index is in use, probably by another run; "
                               "wait for it to finish") from error
        raise CommandError(
            f"could not open the document index ({type(error).__name__}: {error})\n"
            "The first time, the search models are downloaded, which needs the network."
        ) from error
    return index


def _check_prices(items: list[ReviewItem]) -> None:
    """One price call for each kind of resource, so that an unreachable price service
    stops the run early."""
    vm = next((i for i in items if i.load), None)
    app = next((i for i in items if i.function_load), None)
    calls = []
    if vm:
        calls.append(partial(vm_hourly, vm.vm_size, vm.region,
                             vm.windows and not vm.own_windows_license, vm.currency))
    if app:
        calls.append(partial(function_prices, app.region, app.currency))
    for call in calls:
        try:
            call()
        except requests.RequestException as error:
            raise CommandError(f"cannot get prices from prices.azure.com ({error}); "
                               "check the network and run again") from error
        except LookupError:
            pass        # no price for this in this region; the review says so


# --- what is shown ---

def _line(result: ReviewResult, currency: str) -> str:
    item = result.item
    # Control characters could drive the terminal. They are dropped before the check,
    # so that dropping them cannot put a hidden ID back together.
    name = "".join(c for c in " ".join(item.name.split())
                   if not unicodedata.category(c).startswith("C"))
    name = printable(item, name)
    line = f"{name}: {result.outcome}"
    chosen = result.chosen
    if not chosen or chosen.action == "keep":
        return line
    today = next(o.target for o in result.options if o.id == "keep")
    change = f"{today} {'' if chosen.action == 'shutdown' else 'to '}{chosen.target}"
    return f"{line}, {change}, {_money(chosen, currency)}"


def _money(option: Option, currency: str) -> str:
    """What a change does to the bill: both ends when that depends on the use."""
    worst = option.saving
    best = worst if option.best_saving is None else option.best_saving
    if worst < 0 < best:
        return (f"costs up to {-worst:.2f} {currency} more or saves up to {best:.2f} "
                f"{currency} a month")
    ends = dict.fromkeys(f"{abs(saving):.2f}" for saving in sorted((worst, best), key=abs))
    figures = f"{' to '.join(ends)} {currency}"
    return f"saves {figures} a month" if worst >= 0 else f"costs {figures} more a month"


if __name__ == "__main__":
    sys.exit(main())
