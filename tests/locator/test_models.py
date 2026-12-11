import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from ai_service.locator.models import (
    Evidence,
    FileCandidate,
    LocatorResult,
    ResourceContext,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _load_resource() -> dict:
    return json.loads((FIXTURES / "resource_func.json").read_text())


def test_from_backend_maps_keys():
    ctx = ResourceContext.from_backend(_load_resource())

    assert ctx.name == "web-vm-01"
    assert ctx.resource_group == "prod-rg"
    assert ctx.tags == {"env": "production"}
    assert ctx.azure_resource_id.endswith(
        "/resourceGroups/prod-rg/providers/Microsoft.Compute/virtualMachines/web-vm-01"
    )


def test_from_backend_ignores_unknown_keys_and_defaults_missing_optionals():
    raw = {
        "id": "res-002",
        "azureResourceId": "/subscriptions/s/resourceGroups/rg/providers/X/y/z",
        "name": "z",
        "type": "X/y",
        "category": "other",
        "resourceGroup": "rg",
        "region": "westeurope",
        "metrics": [1, 2, 3],
    }

    ctx = ResourceContext.from_backend(raw)

    assert ctx.tags == {}
    assert ctx.properties == {}
    assert not hasattr(ctx, "metrics")


def test_candidate_requires_evidence():
    with pytest.raises(ValidationError):
        FileCandidate(path="a.py", score=1, evidence=[])


def test_candidate_accepts_evidence():
    cand = FileCandidate(
        path="a.py",
        score=1.0,
        evidence=[Evidence(kind="anchor_match", detail="web-vm-01", line=3)],
    )

    assert cand.evidence[0].kind == "anchor_match"


def test_evidence_rejects_unknown_kind():
    with pytest.raises(ValidationError):
        Evidence(kind="guess", detail="x", line=None)


def test_locator_result_reason_is_constrained():
    with pytest.raises(ValidationError):
        LocatorResult(resource_id="res-001", files=[], graph_used=False, reason="bogus")

    ok = LocatorResult(resource_id="res-001", files=[], graph_used=False, reason="ok")
    assert ok.files == []
