"""Wrapper around the Critique CLI (`critique finish --repair none --json`, local engine).

Critique's "local" engine still sends the diff and repo file contents to
critique.sh for inference, so it is off by default (on-prem constraint).
"""
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

PASS_OUTCOMES = {"verified", "no_proven_defect"}
# Exit codes that carry a verdict (0 pass; 2-4 findings/unverified). 5 = tool failure.
VERDICT_EXIT_CODES = {0, 2, 3, 4}


class CritiqueDisabledError(RuntimeError):
    """Raised when Critique is not explicitly enabled."""


@dataclass
class ReviewResult:
    passed: bool
    findings: list[dict]
    raw: dict


def review_diff(repo: Path, intent: str, timeout_s: int = 600) -> ReviewResult:
    if os.environ.get("LOCATOR_CRITIQUE_ENABLED") != "1":
        raise CritiqueDisabledError(
            "critique disabled: sends code off-prem (set LOCATOR_CRITIQUE_ENABLED=1 to allow)"
        )
    binary = os.environ.get("LOCATOR_CRITIQUE_BIN") or shutil.which("critique")
    if not binary:
        raise RuntimeError("critique CLI not installed")

    # Never pass --engine and never use the `cloud` subcommand. `--repair none`
    # keeps the repo untouched before human approval (= `critique review`).
    # Critique 0.3.0 rejects `--intent=<text>`; the value must be its own token.
    argv = [binary, "finish", "--repair", "none", "--intent", intent, "--json"]
    try:
        proc = subprocess.run(
            argv, cwd=repo, timeout=timeout_s, capture_output=True, text=True
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"critique timed out after {timeout_s}s") from None
    except OSError:
        raise RuntimeError("critique CLI not installed") from None

    try:
        raw = json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError):
        raise RuntimeError(f"critique returned non-JSON output (exit code {proc.returncode})") from None
    if not isinstance(raw, dict):
        raise RuntimeError(f"critique returned unexpected JSON (exit code {proc.returncode})")

    outcome = raw.get("outcome")
    if outcome == "infrastructure_error":
        raise RuntimeError(f"critique failed: outcome infrastructure_error (exit code {proc.returncode})")
    if proc.returncode not in VERDICT_EXIT_CODES:
        raise RuntimeError(f"critique failed: unexpected exit code {proc.returncode}")

    issues = raw.get("issues")
    findings = issues if isinstance(issues, list) else []
    passed = proc.returncode == 0 and outcome in PASS_OUTCOMES
    return ReviewResult(passed=passed, findings=findings, raw=raw)
