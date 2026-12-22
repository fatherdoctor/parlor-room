"""Which Parlor Room this is, for `parlor-room --version`.

`version` in pyproject.toml is the one place that says it, and a release tag is `v` and the same text. Python writes the
beta of an installed package in its own short form: 0.3.0b1 is 0.3.0-beta.1.
"""

import tomllib
from importlib import metadata
from pathlib import Path


def version():
    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    try:
        # A checkout has the file beside the package; another copy can be installed at the same time.
        return tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"]
    except (OSError, ValueError, KeyError):
        pass
    try:
        return metadata.version("parlor-room")
    except metadata.PackageNotFoundError:
        return "of an unknown version"
