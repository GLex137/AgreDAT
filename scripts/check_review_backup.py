"""Read-only fingerprints: live Compose, then its dedicated restore copy. No source output."""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from sqlalchemy import URL, select

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

from agredat.storage import Store, metadata  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("phase", choices=["snapshot", "recreated", "restored"])
parser.add_argument("--evidence", type=Path, default=root / "data" / "reviews-backup.json")
args = parser.parse_args()

LIVE_CHECK = """
import hashlib, json
from sqlalchemy import select
from agredat.config import Settings
from agredat.storage import Store, metadata
store = Store(Settings.from_env().database_url)
with store.engine.connect() as conn:
    result = {}
    for table in metadata.tables.values():
        rows = [json.dumps(dict(row), default=str, sort_keys=True, ensure_ascii=False)
                for row in conn.execute(select(table)).mappings()]
        result[table.name] = {'rows': len(rows), 'sha256': hashlib.sha256(
            '\\n'.join(sorted(rows)).encode()).hexdigest()}
print(json.dumps(result))
store.engine.dispose()
"""


def live():
    response = subprocess.run(
        [
            "docker",
            "--config",
            str(root / ".secrets" / "docker-client"),
            "compose",
            "-f",
            str(root / "compose.yaml"),
            "exec",
            "-T",
            "app",
            "python",
            "-c",
            LIVE_CHECK,
        ],
        capture_output=True,
        check=True,
        text=True,
    )
    return json.loads(response.stdout)


def restored():
    password = (root / ".secrets" / "db_password").read_text().strip()
    store = Store(
        URL.create(
            "postgresql+psycopg",
            username="agredat",
            password=password,
            host="127.0.0.1",
            port=55433,
            database="agredat",
        )
    )
    result = {}
    try:
        with store.engine.connect() as conn:
            for table in metadata.tables.values():
                rows = [
                    json.dumps(dict(row), default=str, sort_keys=True, ensure_ascii=False)
                    for row in conn.execute(select(table)).mappings()
                ]
                result[table.name] = {
                    "rows": len(rows),
                    "sha256": hashlib.sha256("\n".join(sorted(rows)).encode()).hexdigest(),
                }
    finally:
        store.engine.dispose()
    return result


tables = restored() if args.phase == "restored" else live()
if args.phase == "snapshot":
    if not tables["analysis_reviews"]["rows"]:
        raise RuntimeError("A review-history sample is required")
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps({"tables": tables}, indent=2), encoding="utf-8")
else:
    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    if tables != evidence["tables"]:
        raise RuntimeError("Table fingerprints differ; do not treat the copy as verified")
    evidence[args.phase] = "passed"
    args.evidence.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
print(f"{args.phase.upper()} PASSED: {len(tables)} tables, including review history")
