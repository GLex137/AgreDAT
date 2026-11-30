"""Acceptance checks against ONLY the dedicated verification and restore stacks.

Create synthetic material, compare it after recreation, then fingerprint all restored tables.
No working-database access, secrets in output, or paid AI calls.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy import URL, select

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

from agredat.api import view_material  # noqa: E402
from agredat.storage import Store, metadata  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("phase", choices=["before", "after", "restored"])
args = parser.parse_args()
evidence_path = root / "data" / "docker-verification.json"


def database(port):
    password = (root / ".secrets" / "db_password").read_text().strip()
    return Store(
        URL.create(
            "postgresql+psycopg",
            username="agredat",
            password=password,
            host="127.0.0.1",
            port=port,
            database="agredat",
        )
    )


def fingerprints(store):
    result = {}
    with store.engine.connect() as conn:
        for table in metadata.tables.values():
            rows = [
                json.dumps(dict(row), default=str, sort_keys=True, ensure_ascii=False)
                for row in conn.execute(select(table)).mappings()
            ]
            payload = "\n".join(sorted(rows)).encode()
            result[table.name] = {"rows": len(rows), "sha256": hashlib.sha256(payload).hexdigest()}
    return result


def checked(response, status=200):
    if response.status_code != status:
        # Do not dump a response body that could include private material.
        raise RuntimeError(f"HTTP check failed: expected {status}, got {response.status_code}")
    return response.json()


if args.phase == "restored":
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    store = database(55433)
    try:
        material = view_material(
            store.get_material(evidence["owner_id"], evidence["material"]["id"])
        )
        if material != evidence["material"]:
            raise RuntimeError("Restored source or version history differs")
        if fingerprints(store) != evidence["tables"]:
            raise RuntimeError("Restored table contents differ from the source snapshot")
    finally:
        store.engine.dispose()
    print("RESTORE PASSED: original, revisions, ownership, links, sessions and audit match.")
else:
    with httpx.Client(
        base_url="http://127.0.0.1:8001", timeout=10, headers={"Origin": "http://localhost:8001"}
    ) as client:
        password = (root / ".secrets" / "owner_password").read_text().strip()
        owner = checked(
            client.post("/api/v1/auth/login", json={"name": "owner", "password": password})
        )
        client.headers["X-CSRF-Token"] = client.cookies["agredat_csrf"]
        if args.phase == "before":
            project = checked(
                client.post(
                    "/api/v1/projects",
                    json={
                        "request_key": str(uuid4()),
                        "name": "Проверка сохранности",
                        "description": "Контрольные данные отдельного тестового окружения.",
                    },
                ),
                201,
            )
            request = {
                "request_key": str(uuid4()),
                "title": "Контрольный Markdown",
                "text": "  # Оригинал\r\n\r\nВозможно, добавим анализ.  \r\n",
                "kind": "markdown",
                "project_ids": [project["id"]],
            }
            material = checked(client.post("/api/v1/materials", json=request), 201)
            repeat = checked(client.post("/api/v1/materials", json=request), 201)
            if repeat != material:
                raise RuntimeError("Creation replay duplicated or changed the source")
            revision = {
                key: material["current"][key]
                for key in ("title", "text", "kind", "comment", "project_ids")
            }
            revision.update(
                expected_version_id=material["current"]["id"],
                comment="Контекст изменён; оригинал сохранён.",
            )
            changed = checked(client.put("/api/v1/materials/" + material["id"], json=revision))
            checked(client.put("/api/v1/materials/" + material["id"], json=revision), 409)
            if len(changed["versions"]) != 2 or changed["versions"][0]["text"] != request["text"]:
                raise RuntimeError("Original or revision history lost")
            evidence = {"owner_id": owner["owner_id"], "material": changed, "project": project}
        else:
            evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
            if owner["owner_id"] != evidence["owner_id"]:
                raise RuntimeError("Owner identity changed after recreation")
            restored = checked(client.get("/api/v1/materials/" + evidence["material"]["id"]))
            if restored != evidence["material"]:
                raise RuntimeError("Original, links or versions changed after recreation")
            projects = checked(client.get("/api/v1/projects"))["items"]
            if evidence["project"] not in projects:
                raise RuntimeError("Project missing after recreation")
            checked(client.post("/api/v1/auth/logout", json={}))
    store = database(55434)
    try:
        evidence["tables"] = fingerprints(store)
    finally:
        store.engine.dispose()
    evidence_path.parent.mkdir(exist_ok=True)
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{args.phase.upper()} PASSED: synthetic source, versions and table snapshot verified.")
