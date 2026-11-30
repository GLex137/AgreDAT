"""PDF imports keep exact bytes and deterministic page spans in one database transaction."""

import base64
import binascii
import json
import subprocess
import sys
import threading
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .analysis import AnalysisError
from .domain import MaterialKind, VersionConflict
from .storage import NotFound, materials, pdf_files, pdf_sources, versions

MAX_BYTES = 5 * 1024 * 1024
EXTRACT_LOCK = threading.BoundedSemaphore(1)
ERRORS = {
    "pdf_invalid": "Файл повреждён или не является поддерживаемым PDF.",
    "pdf_encrypted": "PDF защищён паролем. На этом этапе защищённые файлы не импортируются.",
    "pdf_pages": "Допустим PDF от 1 до 100 страниц.",
    "pdf_resource": "PDF слишком сложен для ограниченного извлечения текста.",
    "pdf_text_size": "Извлечённый текст превышает 200 000 символов. Файл не сохранён.",
    "pdf_no_text": "В PDF нет текстового слоя. Для скана нужен OCR, который пока не подключён.",
    "pdf_timeout": "Извлечение текста превысило лимит времени. Файл не сохранён.",
}


class PdfImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_key: UUID
    title: str = Field(min_length=1, max_length=200)
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1, max_length=((MAX_BYTES + 2) // 3) * 4)
    comment: str = Field(default="", max_length=10000)
    project_ids: list[UUID] = Field(default_factory=list, max_length=20)


def extract_pdf(data):
    if not 0 < len(data) <= MAX_BYTES or not data.startswith(b"%PDF-"):
        raise AnalysisError("pdf_invalid", ERRORS["pdf_invalid"])
    if not EXTRACT_LOCK.acquire(blocking=False):
        raise AnalysisError(
            "pdf_busy", "Другой PDF уже обрабатывается. Повторите сохранение позже.", 409
        )
    try:
        result = subprocess.run(
            [sys.executable, "-m", "agredat.pdf_worker"],
            input=data,
            capture_output=True,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise AnalysisError("pdf_timeout", ERRORS["pdf_timeout"]) from None
    finally:
        EXTRACT_LOCK.release()
    if result.returncode != 0 or len(result.stdout) > 1100000:
        raise AnalysisError("pdf_resource", ERRORS["pdf_resource"])
    try:
        parsed = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise AnalysisError("pdf_invalid", ERRORS["pdf_invalid"]) from None
    if "error" in parsed:
        code = parsed["error"]
        raise AnalysisError(code, ERRORS.get(code, ERRORS["pdf_invalid"]))
    return parsed


class PdfService:
    def __init__(self, store):
        self.store = store

    def import_file(self, owner, body):
        try:
            data = base64.b64decode(body.content_base64, validate=True)
        except (ValueError, binascii.Error):
            raise AnalysisError("pdf_invalid", ERRORS["pdf_invalid"]) from None
        digest = sha256(data).hexdigest()
        filename = body.filename.replace("\\", "/").rsplit("/", 1)[-1]
        if not filename.lower().endswith(".pdf"):
            raise AnalysisError("pdf_invalid", "Выберите файл .pdf.")
        # A saved retry does not depend on a later extractor version or start another worker.
        with self.store.engine.connect() as conn:
            existing = conn.execute(
                select(materials.c.id).where(
                    materials.c.owner_id == owner, materials.c.request_key == str(body.request_key)
                )
            ).scalar_one_or_none()
            if existing:
                stored = self.store.load(conn, owner, existing)
                first = stored.versions[0]
                pdf = first.pdf_source
                if not pdf or (
                    pdf.sha256,
                    pdf.filename,
                    first.title,
                    first.comment,
                    first.project_ids,
                ) != (
                    digest,
                    filename,
                    body.title.strip(),
                    body.comment,
                    frozenset(body.project_ids),
                ):
                    raise VersionConflict("Ключ запроса уже использован с другими данными.")
                return stored
        parsed = extract_pdf(data)
        request = SimpleNamespace(
            request_key=body.request_key,
            title=body.title,
            comment=body.comment,
            project_ids=body.project_ids,
            kind=MaterialKind.PDF,
            text=parsed["text"],
        )
        result = self.store.save_material(
            owner,
            request,
            pdf_payload={
                "data": data,
                "sha256": digest,
                "filename": filename,
                **parsed,
            },
        )
        return self.store.get_material(owner, result.id)

    def original(self, owner, material_id, version_id):
        with self.store.engine.connect() as conn:
            row = conn.execute(
                select(pdf_files.c.data)
                .select_from(
                    pdf_files.join(pdf_sources)
                    .join(versions)
                    .join(materials, versions.c.material_id == materials.c.id)
                )
                .where(
                    materials.c.owner_id == owner,
                    materials.c.id == str(material_id),
                    versions.c.id == str(version_id),
                    pdf_files.c.owner_id == owner,
                )
            ).first()
            if row is None:
                raise NotFound()
            return row[0]


def pdf_view(source):
    if source is None:
        return None
    return dict(
        filename=source.filename,
        sha256=source.sha256,
        size=source.size,
        extractor=source.extractor,
        pages=[dict(number=n, start=start, end=end) for n, start, end in source.pages],
    )


def page_evidence(source, items):
    if source.pdf_source:
        for item in items:
            item["pages"] = [
                number
                for number, start, end in source.pdf_source.pages
                if item["start"] < end and item["end"] > start
            ]


def analysis_pdf(conn, row):
    pdf = (
        conn.execute(
            select(pdf_sources, pdf_files.c.sha256)
            .join(pdf_files)
            .where(
                pdf_sources.c.version_id == row["source_version_id"],
                pdf_files.c.owner_id == row["owner_id"],
            )
        )
        .mappings()
        .first()
    )
    if not pdf:
        return None
    return dict(
        filename=pdf["filename"],
        sha256=pdf["sha256"],
        extractor=pdf["extractor"],
        original_url=f"/api/v1/materials/{row['material_id']}/versions/{row['source_version_id']}/original",
    )
