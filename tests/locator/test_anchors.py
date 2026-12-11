import json
from pathlib import Path

from ai_service.locator.anchors import Anchors, derive_anchors
from ai_service.locator.models import ResourceContext

FIXTURES = Path(__file__).parent / "fixtures"
IAC_GLOBS = ["*.tf", "*.bicep", "azuredeploy*.json", ".github/workflows/*.yml"]


def _resource(**overrides) -> ResourceContext:
    data = dict(
        id="res-x",
        azure_resource_id="/subscriptions/s/resourceGroups/rg-a/providers/X/y/thing",
        name="thing-api",
        type="Microsoft.Web/sites",
        category="app_service",
        resource_group="rg-a",
        region="westeurope",
    )
    data.update(overrides)
    return ResourceContext(**data)


def test_vm_anchors():
    raw = json.loads((FIXTURES / "resource_func.json").read_text())
    anchors = derive_anchors(ResourceContext.from_backend(raw))

    assert isinstance(anchors, Anchors)
    assert "web-vm-01" in anchors.terms
    assert "prod-rg" in anchors.terms
    assert "production" in anchors.terms
    assert "Dockerfile" in anchors.file_globs
    assert "*.tf" in anchors.file_globs


def test_unknown_category_still_has_iac_globs():
    anchors = derive_anchors(_resource(category="something_else"))

    for glob in IAC_GLOBS:
        assert glob in anchors.file_globs
    assert "Dockerfile" not in anchors.file_globs


def test_function_app_globs():
    anchors = derive_anchors(_resource(category="function_app"))

    for glob in ["host.json", "function.json", "function_app.py", "*.csproj", "local.settings.json"]:
        assert glob in anchors.file_globs


def test_app_service_globs():
    anchors = derive_anchors(_resource(category="app_service"))

    for glob in ["web.config", "Dockerfile", "appsettings*.json", "Procfile", "package.json"]:
        assert glob in anchors.file_globs


def test_terms_skip_short_tags_and_dedupe():
    r = _resource(
        name="thing-api",
        resource_group="rg-a",
        tags={"env": "dev", "team": "payments", "owner": "payments", "blank": ""},
    )
    anchors = derive_anchors(r)

    assert anchors.terms == ["thing-api", "rg-a", "payments"]


def test_terms_dedupe_name_and_tag_and_skip_empty_name():
    r = _resource(name="shared", resource_group="", tags={"app": "shared"})
    anchors = derive_anchors(r)

    assert anchors.terms == ["shared"]


def test_file_globs_deduped():
    anchors = derive_anchors(_resource(category="app_service"))

    assert len(anchors.file_globs) == len(set(anchors.file_globs))
    assert anchors.file_globs.count("Dockerfile") == 1
