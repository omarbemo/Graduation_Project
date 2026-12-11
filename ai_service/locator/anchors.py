from pydantic import BaseModel

from ai_service.locator.models import ResourceContext

IAC_GLOBS = ["*.tf", "*.bicep", "azuredeploy*.json", ".github/workflows/*.yml"]

CATEGORY_GLOBS: dict[str, list[str]] = {
    "function_app": ["host.json", "function.json", "function_app.py", "*.csproj", "local.settings.json"],
    "app_service": ["web.config", "Dockerfile", "appsettings*.json", "Procfile", "package.json"],
    "virtual_machine": ["Dockerfile", "docker-compose*.yml", "*.service", "deploy*.sh", "*.ps1"],
}


class Anchors(BaseModel):
    terms: list[str]
    file_globs: list[str]
    # The resource name, stated explicitly (never inferred from term order).
    name: str = ""


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def derive_anchors(r: ResourceContext) -> Anchors:
    terms = _dedupe(
        [r.name, r.resource_group]
        + [value for value in r.tags.values() if len(value) > 3]
    )
    globs = _dedupe(CATEGORY_GLOBS.get(r.category, []) + IAC_GLOBS)
    return Anchors(terms=terms, file_globs=globs, name=r.name)
