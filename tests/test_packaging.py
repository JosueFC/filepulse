"""Deployment files must agree with each other and actually work."""

import sys
from pathlib import Path

from streamlit.testing.v1 import AppTest

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 has no tomllib
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent


def _requirements(lines):
    out = {}
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#"):
            name, _, version = line.partition(">=")
            out[name.strip().lower()] = version.strip()
    return out


def test_requirements_txt_matches_pyproject_runtime_dependencies():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = _requirements(pyproject["project"]["dependencies"])
    hosted = _requirements((ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines())

    assert hosted == declared


def test_version_is_the_same_in_pyproject_and_package():
    import app

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert app.__version__ == pyproject["project"]["version"]


def test_root_entry_point_runs_the_real_page():
    at = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=30)
    at.run()

    assert not at.exception
    assert any("Waiting for a file" in i.value for i in at.info)


def test_upload_limit_is_capped_for_the_free_hosting_tier():
    config = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))

    assert config["server"]["maxUploadSize"] <= 50
