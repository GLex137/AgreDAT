"""Freeze the installed runtime dependency closure, keeping tools out of the image."""

from importlib.metadata import distribution, distributions
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

root = Path(__file__).resolve().parents[1]
pending = [
    "fastapi",
    "uvicorn",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "psycopg-binary",
    "tzdata",
    "colorama",
    "cryptography",
    "pypdf",
]
resolved = {}
while pending:
    name = canonicalize_name(pending.pop())
    if name in resolved:
        continue
    package = distribution(name)
    resolved[name] = package.version
    for raw in package.requires or ():
        requirement = Requirement(raw)
        if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
            pending.append(requirement.name)
(root / "requirements.txt").write_text(
    "# Runtime pins; generated from the tested environment.\n"
    + "".join(f"{name}=={version}\n" for name, version in sorted(resolved.items())),
    encoding="utf-8",
)
(root / "requirements-dev.txt").write_text(
    "# Includes runtime and verification tools.\n"
    + "".join(
        f"{canonicalize_name(p.metadata['Name'])}=={p.version}\n"
        for p in sorted(distributions(), key=lambda p: p.metadata["Name"].lower())
        if p.metadata["Name"].lower() != "pip"
    ),
    encoding="utf-8",
)
