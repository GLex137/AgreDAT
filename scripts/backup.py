"""Binary-safe pg_dump backup and restore into the dedicated recovery project only."""

import argparse
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("operation", choices=["backup", "verify-restore"])
parser.add_argument("archive", type=Path)
parser.add_argument("--environment", choices=["local", "verification"], default="local")
args = parser.parse_args()
docker = ["docker", "--config", str(root / ".secrets" / "docker-client")]
if args.operation == "backup":
    compose_file = "compose.verify.yaml" if args.environment == "verification" else "compose.yaml"
    args.archive.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation protects previous snapshots. Failed dumps are never kept as valid backups.
    with args.archive.open("xb") as file:
        try:
            subprocess.run(
                [
                    *docker,
                    "compose",
                    "-f",
                    str(root / compose_file),
                    "exec",
                    "-T",
                    "db",
                    "pg_dump",
                    "-U",
                    "agredat",
                    "-d",
                    "agredat",
                    "-Fc",
                ],
                stdout=file,
                check=True,
            )
        except (OSError, subprocess.SubprocessError):
            file.close()
            args.archive.unlink()
            raise
    print("Резервная копия создана:", args.archive.resolve())
else:
    compose = [*docker, "compose", "-f", str(root / "compose.restore.yaml")]
    subprocess.run([*compose, "up", "-d", "--wait"], check=True)
    with args.archive.open("rb") as file:
        subprocess.run(
            [
                *compose,
                "exec",
                "-T",
                "db",
                "pg_restore",
                "-U",
                "agredat",
                "-d",
                "agredat",
                "--clean",
                "--if-exists",
                "--exit-on-error",
                "--no-owner",
                "--no-privileges",
            ],
            stdin=file,
            check=True,
        )
    print("Копия восстановлена только в agredat-restore, порт 55433. Рабочая БД не изменена.")
