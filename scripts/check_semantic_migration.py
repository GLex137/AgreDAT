"""Compare all pre-migration table fingerprints after adding derived search tables."""

import argparse
import json
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("evidence", type=Path)
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
check = """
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
response = subprocess.run(
    [
        "docker",
        "--config",
        str(root / ".secrets/docker-client"),
        "compose",
        "exec",
        "-T",
        "app",
        "python",
        "-c",
        check,
    ],
    capture_output=True,
    text=True,
    check=True,
    cwd=root,
)
current = json.loads(response.stdout)
evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
for name, expected in evidence["tables"].items():
    if current.get(name) != expected:
        raise RuntimeError(f"Pre-migration table changed: {name}")
if set(current) - set(evidence["tables"]) != {"embedding_cache", "semantic_settings"}:
    raise RuntimeError("Unexpected schema change")
evidence["migration"] = "passed"
evidence["after_tables"] = current
args.evidence.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
print(f"MIGRATION PASSED: {len(evidence['tables'])} original tables preserved")
