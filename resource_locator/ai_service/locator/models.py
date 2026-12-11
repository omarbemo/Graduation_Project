from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ResourceContext(BaseModel):
    id: str
    azure_resource_id: str
    name: str
    type: str
    category: str
    resource_group: str
    region: str
    tags: dict[str, str] = Field(default_factory=dict)
    properties: dict = Field(default_factory=dict)

    @classmethod
    def from_backend(cls, resource: dict) -> "ResourceContext":
        return cls(
            id=resource["id"],
            azure_resource_id=resource["azureResourceId"],
            name=resource["name"],
            type=resource["type"],
            category=resource["category"],
            resource_group=resource["resourceGroup"],
            region=resource["region"],
            tags=resource.get("tags") or {},
            properties=resource.get("properties") or {},
        )


class Evidence(BaseModel):
    kind: Literal["anchor_match", "graph_edge", "agent_read", "name_template", "agent_inferred"]
    detail: str
    line: int | None = None


class FileCandidate(BaseModel):
    path: str
    score: float
    evidence: list[Evidence]

    @field_validator("evidence")
    @classmethod
    def _require_evidence(cls, value: list[Evidence]) -> list[Evidence]:
        if not value:
            raise ValueError("a file candidate must carry at least one piece of evidence")
        return value


class LocatorResult(BaseModel):
    resource_id: str
    files: list[FileCandidate]
    graph_used: bool
    reason: Literal["ok", "no_anchor", "step_cap", "inferred"]
