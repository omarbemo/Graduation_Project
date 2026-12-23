"""What `requirements.txt` says about a move."""
import time

import pytest

from code_samples import APP, places, repo      # noqa: F401 (`repo` is a fixture)
from optimizer.code_requirements import package_names
from optimizer.code_scan import scan_app


@pytest.mark.parametrize("text, line, word", [
    ("", None, "fastapi"),
    ("# fastapi\nuvicorn\nfastapi-users\n", None, "fastapi"),
    ("fastapi\r\n\r\n-r other.txt\r\n", 3, "another"),
    ("--extra-index-url https://me:never-copy@example.com\nfastapi\n", 1, "option"),
    ("fastapi\nshop @ https://me:never-copy@example.com/shop.whl\n", 2, "address"),
    ("fastapi\ngit+https://never-copy@example.com/shop.git  # ours\n", 2, "address"),
    ("fastapi\nhttps://example.com/shop.whl\n", 2, "address"),
    ("fastapi\n./shop\n", 2, "cannot be read"),
    ("-r other.txt\n", 1, "another"),               # fastapi may be in the other list
    ("fastapi\nx==1 --global-option=y\n", 2, "option"),
    ("fastapi==0.1 \\\n    --hash=sha256:aa\nx==1 --hash=sha256:bb\n", 1, "hash"),
    (b"\xff\xfef\x00a\x00", None, "damaged"),
])
def test_requirements_that_block(repo, text, line, word):
    repo({"main.py": APP, "requirements.txt": text})
    result = scan_app(repo.path)
    [blocker] = result.blockers
    assert places([blocker]) == [("requirements.txt", line)] and word in blocker.what
    assert "never-copy" not in result.model_dump_json()


@pytest.mark.parametrize("text", [
    "fastapi # http://localhost:8080/docs https://example.com/@me\n"
    "uvicorn # ssh://git@example.com/x me@example.com a:b@c\n",
    "# https://example.com\n\n  \nfastapi  # see https://example.com -r x\n",
    "FastAPI[standard] >= 0.110 ; python_version > '3'\r\nuvicorn\r\n",
    "# fastapi \\\nfastapi", "fastapi  # web \\", "fastapi  # web \\\n",
    "uvicorn \\\n# web\nfastapi\n", "requests==2.0\nfastapi==0.1 \\\n  ; python_version > '3'\n",
])
def test_requirements_that_are_fine(repo, text):
    repo({"main.py": APP, "requirements.txt": text})
    result = scan_app(repo.path)
    assert (result.blockers, result.warnings) == ([], [])


@pytest.mark.parametrize("text, line", [
    ("fastapi\n# --index-url https://me:never-copy@example.com/simple\n", 2),
    ("fastapi  # from https://me:never-copy@example.com/x.git\n", 1),
    ("fastapi\r\nuvicorn \\\r\n  # https://never-copy@example.com\r\n", 3),     # a token
    ("fastapi  # ours \\\nhttps://me:never-copy@example.com/shop.whl\n", 2),
    ("#https://me:never/copy@example.com\nfastapi\n", 1),
])
def test_a_password_in_a_comment(repo, text, line):
    # The file goes into the move and its ZIP with all its comments.
    repo({"main.py": APP, "requirements.txt": text})
    result = scan_app(repo.path)
    [blocker] = result.blockers
    assert places([blocker]) == [("requirements.txt", line)] and "password" in blocker.what
    assert "never" not in result.model_dump_json() and "example" not in blocker.what


def test_a_long_line_does_not_hang_the_scan(repo):
    repo({"main.py": APP, "requirements.txt": "fastapi" + " " * 60_000 + "x\n"})
    start = time.perf_counter()
    assert places(scan_app(repo.path).blockers) == [("requirements.txt", None),
                                                    ("requirements.txt", 1)]
    assert time.perf_counter() - start < 3


def test_the_names_of_the_packages():
    text = ("# x\r\nFastAPI[all]>=0.1\r\n"
            "Azure_Functions \\\r\n  >=1  # y\r\nfastapi\r\n-r a\r\n./b\r\n")
    assert package_names(text) == {"fastapi": 2, "azure-functions": 3}


@pytest.mark.parametrize("text, names", [
    ("fastapi  # web \\\nuvicorn\nhttpx\n", {"fastapi": 1, "httpx": 3}),       # swallowed
    ("fastapi\n# web \\\nuvicorn\n", {"fastapi": 1, "uvicorn": 3}),
    ("fastapi \\\n# web \\\nuvicorn\n", {"fastapi": 1, "uvicorn": 3}),
    ("fastapi\\\n#egg\nuvicorn\\", {"fastapi": 1, "uvicorn": 3}),
])
def test_split_lines_are_joined_before_comments_are_cut(repo, text, names):
    assert package_names(text) == names                     # the same as pip's own reading


def test_a_swallowed_package_is_not_listed(repo):
    repo({"main.py": APP, "requirements.txt": "uvicorn  # web \\\nfastapi\n"})
    [blocker] = scan_app(repo.path).blockers
    assert places([blocker]) == [("requirements.txt", None)] and "fastapi" in blocker.what


def test_requirements_that_are_a_link(repo):
    repo({"main.py": APP, "../other/requirements.txt": "fastapi"})
    (repo.path / "requirements.txt").symlink_to("../other/requirements.txt")
    [blocker] = scan_app(repo.path).blockers
    assert places([blocker]) == [("requirements.txt", None)] and "is a link" in blocker.what


def test_several_faults_in_requirements(repo):
    repo({"main.py": APP, "requirements.txt": "uvicorn\n./shop\n-r a.txt\n--pre\n./b\n"})
    assert places(scan_app(repo.path).blockers) == [("requirements.txt", n) for n in (2, 3, 4, 5)]
    repo({"requirements.txt": "uvicorn\n./shop\n"})
    assert places(scan_app(repo.path).blockers) == [("requirements.txt", None),
                                                    ("requirements.txt", 2)]


@pytest.mark.parametrize("package", [
    "torch", "tensorflow", "transformers", "sentence-transformers", "onnxruntime",
    "opencv-python", "sentence_transformers==2", "opencv-python-headless"])
def test_large_packages_are_warnings(repo, package):
    repo({"main.py": APP, "requirements.txt": f"fastapi\n{package}\n"})
    result = scan_app(repo.path)
    assert result.blockers == [] and places(result.warnings) == [("requirements.txt", 2)]
    assert "large" in result.warnings[0].what
