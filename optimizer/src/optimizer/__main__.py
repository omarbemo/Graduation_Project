"""The command: `docs` prepares the documents, `run` reviews the resources of a file.

Every setup problem is found before the first model call, and ends with exit code 2
and a message that says what to do.
"""
import argparse
import re
import sys
import tempfile
from functools import partial
from pathlib import Path

import requests
from ai_service.llm import ENV_FILE, load_dotenv, make_llm
from langchain_core.language_models import BaseChatModel

from mini_rag.doc_index import DocIndex
from optimizer.code_files import find_files
from optimizer.decision import names_subscription
from optimizer.graph import Deps, review_all
from optimizer.inputs import load_request
from optimizer.knowledge import (download, home, load_docs, load_sources, open_index,
                                 search_for)
from optimizer.models import ReviewItem, ReviewResult
from optimizer.prices import vm_hourly
from optimizer.report import write_json, write_pdf

PROVIDERS = ("groq", "nvidia", "ollama")


class SetupError(Exception):
    """Something to put right before a run; the message says what."""


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    load_dotenv(ENV_FILE)       # first, so that everything after it sees the settings
    try:
        if args.command == "docs":
            _docs()
        else:
            _run(args)
    except SetupError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m optimizer",
                                     description="Right-sizing advice for Azure VMs")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("docs", help="download the guidance pages and build the index")
    run = commands.add_parser("run", help="review the resources of a file")
    run.add_argument("input", type=Path, help="the backend's JSON")
    run.add_argument("--out", type=Path, required=True,
                     help="folder for report.pdf and results.json")
    run.add_argument("--llm", choices=PROVIDERS, required=True)
    run.add_argument("--model", help="instead of the provider's default model")
    return parser.parse_args(argv)


def _pages() -> Path:
    return home() / "pages"


# --- the commands ---

def _docs() -> None:
    sources = load_sources()
    try:
        download(sources, _pages())
    except (RuntimeError, OSError) as error:
        raise SetupError(f"{error}\nCheck the network and run `docs` again.") from error
    _index()
    print(f"{len(sources)} pages downloaded and indexed in {home()}")


def _run(args: argparse.Namespace) -> None:
    items = _input(args.input)
    _output_folder(args.out)
    llm = _model(args.llm, args.model)
    index = _index()
    _check_prices(items)

    run = review_all(items, Deps(llm=llm, hourly=vm_hourly,
                                 search=partial(search_for, index),
                                 find_files=partial(find_files, llm=llm)))
    # The JSON first: a failing PDF must not lose what the model answered.
    write_json(run, args.out / "results.json")
    for result in run.results:
        print(_line(result, run.currency))
    write_pdf(run, args.out / "report.pdf")
    print(f"Written: {args.out / 'report.pdf'} and {args.out / 'results.json'}")


# --- the setup ---

def _input(path: Path) -> list[ReviewItem]:
    try:
        return load_request(path)
    except ValueError as error:
        # A message can quote an Azure resource ID, which holds the subscription ID.
        message = re.sub(r"(?i)(/subscriptions/)[^/\s]+", r"\1<hidden>", str(error))
        raise SetupError(f"cannot use the input file: {message}") from error


def _output_folder(out: Path) -> None:
    try:
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=out):       # an existing folder can be read-only
            pass
    except OSError as error:
        raise SetupError(f"cannot write to the --out folder {out}: {error.strerror}; "
                         "give another one") from error


def _model(kind: str, model: str | None) -> BaseChatModel:
    try:
        return make_llm(kind, model)
    except SystemExit as error:         # a missing key; the text says where to put it
        raise SetupError(str(error)) from error
    except ImportError as error:
        raise SetupError(f"the package for {kind} is not installed; run with "
                         f"`uv run --extra {kind} python -m optimizer ...`") from error
    except Exception as error:          # the text of such an error may repeat a key
        raise SetupError(f"could not set up the {kind} model ({type(error).__name__}); "
                         "check its key, the model name and the network") from error


def _index() -> DocIndex:
    """The index of the downloaded pages, built now if it is not up to date."""
    try:
        docs = load_docs(load_sources(), _pages())
    except RuntimeError as error:
        raise SetupError(str(error)) from error
    try:
        index = open_index()
        index.build(docs)
    except Exception as error:
        if "already accessed" in str(error):        # the local Qdrant folder's lock
            raise SetupError("the document index is in use, probably by another run; "
                             "wait for it to finish") from error
        raise SetupError(
            f"could not open the document index ({type(error).__name__}: {error})\n"
            "The first time, the search models are downloaded, which needs the network."
        ) from error
    return index


def _check_prices(items: list[ReviewItem]) -> None:
    """One price call, so that an unreachable price service stops the run early."""
    item = next((i for i in items if i.load), None)
    if item is None:
        return
    try:
        vm_hourly(item.vm_size, item.region,
                  item.windows and not item.own_windows_license, item.currency)
    except requests.RequestException as error:
        raise SetupError(f"cannot get prices from prices.azure.com ({error}); "
                         "check the network and run again") from error
    except LookupError:
        pass                            # only this size has none; its review says so


# --- what is shown ---

def _line(result: ReviewResult, currency: str) -> str:
    item = result.item
    name = "(name hidden)" if names_subscription(item, item.name) else " ".join(item.name.split())
    line = f"{name}: {result.outcome}"
    chosen = result.chosen
    if not chosen or chosen.action == "keep":
        return line
    said = "saves" if chosen.saving >= 0 else "costs"
    more = "" if chosen.saving >= 0 else " more"
    return (f"{line}, {item.vm_size} to {chosen.target}, "
            f"{said} {abs(chosen.saving):.2f} {currency}{more} a month")


if __name__ == "__main__":
    sys.exit(main())
