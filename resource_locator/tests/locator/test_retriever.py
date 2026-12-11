from pathlib import Path

from ai_service.locator.retriever import Hit, filter_hits

REPO = Path(__file__).parent / "fixtures" / "functions_app"


def test_filter_drops_escapes_secrets_missing_and_dedupes(tmp_path: Path):
    (tmp_path / "a.py").write_text("x\n")
    (tmp_path / ".env").write_text("SECRET=1\n")
    hits = [
        Hit("a.py", 1, 2),
        Hit("a.py", 1, 2),
        Hit("a.py", 3, 4),
        Hit("../x.py"),
        Hit("/etc/passwd"),
        Hit(".env"),
        Hit("missing.py"),
    ]
    assert [(h.path, h.start) for h in filter_hits(tmp_path, hits)] == [("a.py", 1), ("a.py", 3)]
