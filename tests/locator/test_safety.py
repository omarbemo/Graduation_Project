from pathlib import Path

from ai_service.locator.safety import is_readable


def test_secrets_unreadable(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("KEY=value\n")
    pfx = tmp_path / "cert.pfx"
    pfx.write_text("data")

    assert is_readable(env) is False
    assert is_readable(pfx) is False


def test_secret_globs_match_case_insensitively(tmp_path: Path):
    upper_pfx = tmp_path / "cert.PFX"
    upper_pfx.write_text("data")
    env_local = tmp_path / ".env.local"
    env_local.write_text("KEY=value\n")
    secret_cfg = tmp_path / "my_secret_config.yaml"
    secret_cfg.write_text("a: 1\n")

    assert is_readable(upper_pfx) is False
    assert is_readable(env_local) is False
    assert is_readable(secret_cfg) is False


def test_plain_source_file_is_readable(tmp_path: Path):
    src = tmp_path / "main.py"
    src.write_text("print('hi')\n")

    assert is_readable(src) is True


def test_binary_unreadable(tmp_path: Path):
    blob = tmp_path / "data.bin"
    blob.write_bytes(b"\x00")

    assert is_readable(blob) is False


def test_nul_after_8kb_is_still_readable(tmp_path: Path):
    late = tmp_path / "late_nul.txt"
    late.write_bytes(b"a" * 8192 + b"\x00")

    assert is_readable(late) is True


def test_oversized_file_unreadable(tmp_path: Path):
    big = tmp_path / "big.txt"
    big.write_bytes(b"a" * (1_048_576 + 1))

    assert is_readable(big) is False


def test_file_at_size_limit_readable(tmp_path: Path):
    edge = tmp_path / "edge.txt"
    edge.write_bytes(b"a" * 1_048_576)

    assert is_readable(edge) is True


def test_missing_file_unreadable(tmp_path: Path):
    assert is_readable(tmp_path / "does_not_exist.py") is False


def test_directory_unreadable(tmp_path: Path):
    assert is_readable(tmp_path) is False


def test_symlink_unreadable(tmp_path: Path):
    target = tmp_path / "real.txt"
    target.write_text("hello\n")
    link = tmp_path / "link.txt"
    link.symlink_to(target)

    assert is_readable(target) is True
    assert is_readable(link) is False


def test_sensitive_config_unreadable(tmp_path: Path):
    from ai_service.locator.safety import is_sensitive_config

    for name in ("local.settings.json", "appsettings.json", "AppSettings.Production.json"):
        path = tmp_path / name
        path.write_text('{"a": 1}\n')
        assert is_readable(path) is False
        assert is_sensitive_config(path) is True
    plain = tmp_path / "settings.json"
    plain.write_text("{}\n")
    assert is_sensitive_config(plain) is False
