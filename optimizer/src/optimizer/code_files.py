"""Finds the code related to a resource, using the `resource_locator` project.

The files are extra information in the report, so nothing here may stop a review.
"""
import logging
import re

from ai_service.locator.agent import locate
from ai_service.locator.graph import NullGraph, RepowiseGraph
from ai_service.locator.mini_rag_retriever import build_retriever_from_env
from ai_service.locator.models import FileCandidate, LocatorResult, ResourceContext
from langchain_core.language_models import BaseChatModel

from optimizer.decision import names_subscription, printable
from optimizer.models import CodeFiles, FileRef, ReviewItem

log = logging.getLogger(__name__)

NO_REASON = "kept by agent"      # what the locator writes when the model gave no reason


def find_files(item: ReviewItem, change: str, llm: BaseChatModel) -> CodeFiles:
    """Never raises: the report says why there are no files."""
    try:
        if item.repo_path is None:
            return CodeFiles(status="no_repo",
                             note="no repository was given for this resource")
        if not item.repo_path.is_dir():
            return CodeFiles(status="no_repo", note="the repository path is not a folder")
        if names_subscription(item, item.name):     # the locator would send it as it is
            return CodeFiles(status="failed",
                             note="the files were not searched: the resource name "
                                  "contains the subscription ID")
        return _code_files(_locate(item, change, llm))
    except Exception as error:
        log.error("could not search the files of resource %s: %s",
                  printable(item, item.id), type(error).__name__)
        log.debug("where it failed", exc_info=True)
        return CodeFiles(status="failed",
                         note=f"the files could not be searched ({type(error).__name__})")


def _locate(item: ReviewItem, change: str, llm: BaseChatModel) -> LocatorResult:
    resource = ResourceContext.from_backend(_for_locator(item))
    graph = RepowiseGraph(item.repo_path)
    if not graph.available():
        graph = NullGraph()
    return locate(resource, item.repo_path, graph, llm, change,
                  allow_inferred=True, retriever=build_retriever_from_env())


def _for_locator(item: ReviewItem) -> dict:
    """A copy of the backend's resource with what the locator insists on filled in."""
    resource = dict(item.raw)
    # The locator puts the category into its prompt and searches for the group.
    category = " ".join(str(resource.get("category") or "").split())
    if not category or names_subscription(item, category):
        category = "function_app" if item.kind == "function_app" else "virtual_machine"
    resource["category"] = category
    found = re.search(r"/resourceGroups/([^/]+)", item.azure_resource_id, re.IGNORECASE)
    group = str(resource.get("resourceGroup") or (found[1] if found else ""))
    resource["resourceGroup"] = "" if names_subscription(item, group) else group
    tags = resource.get("tags")
    # The locator shows the model the tag values it searched for.
    resource["tags"] = {
        str(name): str(value)
        for name, value in (tags if isinstance(tags, dict) else {}).items()
        if value is not None and not names_subscription(item, str(value))}
    return resource


def _code_files(result: LocatorResult) -> CodeFiles:
    if not result.files:
        return CodeFiles(status="none",
                         note="the name of this resource was found in no file")
    return CodeFiles(status="found", files=[_file_ref(f) for f in result.files],
                     note=_note(result.files))


def _note(files: list[FileCandidate]) -> str:
    """How far the list can be trusted, judged by what led to each file."""
    kinds = {e.kind for found in files for e in found.evidence}
    notes = []
    if "agent_inferred" in kinds:
        notes.append("these files were found by meaning, not by the resource's name")
    if "name_template" in kinds:
        notes.append("the name is built from a template in these files")
    if not kinds & {"agent_read", "agent_inferred"}:
        notes.append("the model did not confirm these files; they match by name or file type")
    return "; ".join(notes)


def _file_ref(found: FileCandidate) -> FileRef:
    line = next((e.line for e in found.evidence if e.line is not None), None)
    reason = next((e.detail for e in found.evidence
                   if e.kind in ("agent_read", "agent_inferred") and e.detail != NO_REASON),
                  found.evidence[0].detail)
    return FileRef(path=found.path, line=line, why=reason)
