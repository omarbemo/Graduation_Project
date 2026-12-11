from pathlib import Path

from ai_service.locator.templates import find_name_templates

FIXTURE = Path(__file__).parent / "fixtures" / "templated_iac"


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return tmp_path


def test_terraform_template_and_tfvars_value():
    result = {c.path: c for c in find_name_templates(FIXTURE, "orders-func")}

    assert set(result) == {"infra/main.tf", "infra/prod.tfvars"}
    main = result["infra/main.tf"]
    assert main.score == 1.5
    assert main.evidence[0].kind == "name_template"
    assert main.evidence[0].line == 2
    assert "builds 'orders-func'" in main.evidence[0].detail
    assert result["infra/prod.tfvars"].score == 1.0
    assert "value 'orders'" in result["infra/prod.tfvars"].evidence[0].detail


def test_bare_interpolation_never_matches(tmp_path: Path):
    repo = _repo(tmp_path, {"a.tf": 'name = "${var.x}"\nn2 = "${var.x}-a"\n'})
    assert find_name_templates(repo, "orders-func") == []
    assert find_name_templates(repo, "anything") == []


def test_bicep_template(tmp_path: Path):
    repo = _repo(tmp_path, {"main.bicep": "resource f 'x' = {\n  name: '${prefix}-func'\n}\n"})
    assert [c.path for c in find_name_templates(repo, "orders-func")] == ["main.bicep"]


def test_arm_concat(tmp_path: Path):
    repo = _repo(
        tmp_path,
        {"azuredeploy.json": '{\n "name": "[concat(parameters(\'p\'), \'-func\')]"\n}\n'},
    )
    assert [c.path for c in find_name_templates(repo, "orders-func")] == ["azuredeploy.json"]


def test_arm_format(tmp_path: Path):
    repo = _repo(
        tmp_path,
        {"azuredeploy.json": '{\n "name": "[format(\'{0}-func\', parameters(\'p\'))]"\n}\n'},
    )
    assert [c.path for c in find_name_templates(repo, "orders-func")] == ["azuredeploy.json"]


def test_github_actions_interpolation(tmp_path: Path):
    repo = _repo(
        tmp_path,
        {".github/workflows/d.yml": "jobs:\n  x:\n    app-name: ${{ env.PREFIX }}-func\n"},
    )
    assert [c.path for c in find_name_templates(repo, "orders-func")] == [
        ".github/workflows/d.yml"
    ]


def test_short_literal_never_matches(tmp_path: Path):
    repo = _repo(tmp_path, {"a.tf": 'name = "${var.p}-f"\n'})
    assert find_name_templates(repo, "orders-f") == []


def test_secret_files_not_scanned(tmp_path: Path):
    repo = _repo(
        tmp_path,
        {
            "main.tf": 'name = "${var.prefix}-func"\n',
            ".env": "prefix=orders\n",
            "secret.tfvars": 'prefix = "orders"\n',
        },
    )
    paths = [c.path for c in find_name_templates(repo, "orders-func")]
    assert paths == ["main.tf"]


def test_unterminated_long_line_is_fast(tmp_path: Path):
    import time

    repo = _repo(
        tmp_path,
        {
            "a.tf": 'x = "' + "${a}" * 200 + "\n",
            "b.bicep": "x = '" + "${a}" * 200 + "\n",
            "c.tf": 'x = "' + "${a}" * 30 + "\n",
        },
    )
    start = time.monotonic()
    assert find_name_templates(repo, "orders-func") == []
    assert time.monotonic() - start < 2


def test_many_interpolations_are_fast_and_never_match(tmp_path: Path):
    import time

    mixed = "-".join("${a}" for _ in range(12)) + "-zzz"
    repo = _repo(
        tmp_path,
        {
            "a.tf": 'x = "' + "${a}" * 200 + 'zzz"\n',
            "b.tf": 'x = "' + "${a}" * 12 + 'zzz"\n',
            "c.tf": f'x = "{mixed}"\n',
            "d.bicep": "x = '" + "${a}" * 200 + "zzz'\n",
        },
    )
    start = time.monotonic()
    assert find_name_templates(repo, "orders-func-abcdefghijklmnopqrstu") == []
    assert time.monotonic() - start < 0.5


def test_adjacent_interpolations_still_match(tmp_path: Path):
    repo = _repo(tmp_path, {"a.tf": 'x = "${a}${b}-func"\n'})
    assert [c.path for c in find_name_templates(repo, "orders-func")] == ["a.tf"]
