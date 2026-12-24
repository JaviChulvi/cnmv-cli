from __future__ import annotations

import importlib
import tomllib
from importlib.metadata import distribution
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_pyproject_metadata_is_complete() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]

    assert project["name"] == "cnmv-cli"
    assert project["description"].strip()
    assert project["readme"] == "README.md"
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert project["requires-python"] == ">=3.11"
    assert project["authors"] == [{"name": "Javier Chulvi"}]
    assert {"cnmv", "esef", "xbrl", "filings", "cli"}.issubset(set(project["keywords"]))
    assert any(c.startswith("Programming Language :: Python :: 3.11") for c in project["classifiers"])
    assert not any(c.startswith("License ::") for c in project["classifiers"])

    urls = project["urls"]
    assert urls["Homepage"] == "https://github.com/JaviChulvi/cnmv-cli"
    assert urls["Repository"] == "https://github.com/JaviChulvi/cnmv-cli"
    assert urls["Issues"] == "https://github.com/JaviChulvi/cnmv-cli/issues"
    assert project["scripts"] == {"cnmv": "cnmv_cli.cli:app"}


def test_license_file_and_cli_entry_point() -> None:
    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in license_text
    assert "Javier Chulvi" in license_text
    assert "Permission is hereby granted, free of charge" in license_text

    eps = distribution("cnmv-cli").entry_points.select(
        group="console_scripts", name="cnmv"
    )
    assert len(eps) == 1
    ep = next(iter(eps))
    assert ep.value == "cnmv_cli.cli:app"
    module_name, attr_name = ep.value.split(":", 1)
    assert ep.load() is getattr(importlib.import_module(module_name), attr_name)
