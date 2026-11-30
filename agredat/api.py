"""Versioned HTTP boundary. Single-process local deployment for the first slice."""

import json
import logging
import secrets
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from .analysis import AnalysisError
from .analysis_service import AnalysisService
from .config import Settings
from .domain import AccessDenied, InvalidInput, MaterialKind, VersionConflict
from .embeddings import EmbeddingInput
from .pdf import PdfImport, PdfService, pdf_view
from .provider_settings import ProviderInput, ProviderPreferences
from .reviews import ReviewInput, ReviewService, review_view, reviewed_markdown
from .search import SearchService
from .security import digest, hash_password, verify_password
from .semantic import SemanticQuery, SemanticService
from .storage import NotFound, Store, analyses, owners

logger = logging.getLogger("agredat")
STATIC = Path(__file__).parent / "web"


class Login(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=1024)


class ProjectInput(BaseModel):
    request_key: UUID
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)


class MaterialInput(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=200000)
    kind: MaterialKind = MaterialKind.TEXT
    comment: str = Field(default="", max_length=10000)
    project_ids: list[UUID] = Field(default_factory=list, max_length=20)


class CreateMaterial(MaterialInput):
    request_key: UUID


class ReviseMaterial(MaterialInput):
    expected_version_id: UUID


class StartAnalysis(BaseModel):
    expected_version_id: UUID
    allow_external: bool = False


def view_version(version, include_text=True):
    result = dict(
        id=str(version.id),
        number=version.number,
        author_id=str(version.author_id),
        parent_id=str(version.parent_id) if version.parent_id else None,
        title=version.title,
        kind=version.kind.value,
        comment=version.comment,
        project_ids=sorted(str(x) for x in version.project_ids),
        content_hash=version.content_hash,
        created_at=version.created_at.isoformat(),
        processing_state="saved",
        review_state="unreviewed",
        pdf=pdf_view(version.pdf_source),
    )
    if include_text:
        result["text"] = version.text
    return result


def view_material(material, include_history=True):
    result = dict(
        id=str(material.id),
        owner_id=str(material.owner_id),
        current=view_version(material.current, include_history),
        is_inbox=material.is_inbox,
    )
    if include_history:
        result["versions"] = [view_version(v) for v in material.versions]
    return result


def view_project(project):
    return dict(
        id=str(project.id),
        name=project.name,
        description=project.description,
        created_at=project.created_at.isoformat(),
    )


def page(items, offset, limit, serialize):
    return {
        "items": [serialize(x) for x in items[:limit]],
        "next_offset": offset + limit if len(items) > limit else None,
    }


def create_app(settings=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = settings or Settings.from_env()
    store = Store(settings.database_url)
    semantic = SemanticService(store)
    dummy_hash = hash_password(secrets.token_urlsafe(32))
    rates = defaultdict(deque)
    rate_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(app):
        store.seed_owner(settings.admin_name, settings.admin_password)
        yield
        store.engine.dispose()

    app = FastAPI(
        title="AgreDat",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.store = store
    app.state.semantic = semantic
    app.state.preferences = ProviderPreferences(store, settings.analysis, settings.encryption_key)
    app.state.analysis = AnalysisService(store, settings.analysis, app.state.preferences)
    app.state.reviews = ReviewService(store)
    app.state.pdf = PdfService(store)

    def material_view(material, history=True):
        result = view_material(material, history)
        with store.engine.connect() as conn:
            rows = conn.execute(
                select(analyses)
                .where(
                    analyses.c.owner_id == str(material.owner_id),
                    analyses.c.material_id == str(material.id),
                )
                .order_by(analyses.c.created_at)
            ).mappings()
            states = {
                row["source_version_id"]: (row["status"], review_view(conn, row)) for row in rows
            }
        for version in [result["current"], *result.get("versions", [])]:
            run_state = states.get(version["id"])
            if run_state:
                status, review = run_state
                version["review_state"] = review["review_state"]
                version["processing_state"] = {
                    "succeeded": "processed",
                    "running": "processing",
                    "failed": "error",
                    "unknown": "unknown",
                }[status]
        return result

    @app.middleware("http")
    async def guard(request, call_next):
        started = time.monotonic()
        request_id = str(uuid4())
        mutating = request.method not in ("GET", "HEAD", "OPTIONS")
        if mutating:
            origin = request.headers.get("origin")
            if origin and origin != settings.origin:
                return JSONResponse(
                    {"error": {"code": "origin", "message": "Недопустимый источник запроса."}}, 403
                )
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return JSONResponse(
                    {"error": {"code": "content_type", "message": "Требуется JSON."}}, 415
                )
            size = 0
            chunks = []
            size_limit = (
                8 * 1048576 if request.url.path == "/api/v1/materials/import-pdf" else 1048576
            )
            async for chunk in request.stream():
                size += len(chunk)
                if size > size_limit:
                    return JSONResponse(
                        {
                            "error": {
                                "code": "size",
                                "message": "Запрос превышает допустимый размер.",
                            }
                        },
                        413,
                    )
                chunks.append(chunk)
            request._body = b"".join(chunks)
        try:
            response = await call_next(request)
        except Exception as exc:
            logger.error(
                json.dumps(
                    dict(
                        event="request_error", request_id=request_id, error_type=type(exc).__name__
                    )
                )
            )
            response = JSONResponse(
                {"error": {"code": "internal", "message": "Ошибка приложения."}}, 500
            )
        response.headers.update(
            {
                "X-Request-ID": request_id,
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": (
                    "default-src 'self'; script-src 'self'; style-src 'self'; "
                    "object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
                ),
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            }
        )
        logger.info(
            json.dumps(
                dict(
                    event="http",
                    request_id=request_id,
                    method=request.method,
                    status=response.status_code,
                    duration_ms=round((time.monotonic() - started) * 1000),
                )
            )
        )
        return response

    def fail(code, message, status):
        return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Never echo validation input: login bodies contain passwords.
        return fail("validation", "Проверьте обязательные поля, формат и допустимый размер.", 422)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return fail("http", str(exc.detail), exc.status_code)

    @app.exception_handler(InvalidInput)
    async def invalid_error(request, exc):
        return fail("validation", str(exc), 422)

    @app.exception_handler(AnalysisError)
    async def analysis_error(request, exc):
        return fail(exc.code, exc.message, exc.status)

    @app.exception_handler(VersionConflict)
    async def conflict_error(request, exc):
        return fail("conflict", str(exc), 409)

    @app.exception_handler(AccessDenied)
    async def access_error(request, exc):
        return fail("forbidden", "Доступ запрещён.", 403)

    @app.exception_handler(NotFound)
    async def missing_error(request, exc):
        return fail("not_found", "Объект не найден.", 404)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, exc):
        logger.error(json.dumps(dict(event="database_error", error_type=type(exc).__name__)))
        return fail("storage", "Хранилище недоступно. Повторите запрос позже.", 503)

    def rate_limit(key, limit):
        now = time.monotonic()
        with rate_lock:
            timestamps = rates[key]
            while timestamps and timestamps[0] < now - 60:
                timestamps.popleft()
            if len(timestamps) >= limit:
                raise HTTPException(429, "Слишком много запросов. Подождите минуту.")
            timestamps.append(now)

    def authenticated(request: Request):
        session = store.session(request.cookies.get("agredat_session", ""))
        if not session:
            raise HTTPException(401, "Войдите в приложение.")
        rate_limit(("owner", session["owner_id"]), 180)
        if request.method not in ("GET", "HEAD"):
            csrf = request.headers.get("x-csrf-token", "")
            if not secrets.compare_digest(session["csrf_hash"], digest(csrf)):
                raise HTTPException(403, "Защита запроса не пройдена. Войдите повторно.")
        return session["owner_id"]

    @app.post("/api/v1/auth/login")
    def login(body: Login, request: Request, response: Response):
        rate_limit(("login", request.client.host if request.client else "local"), 10)
        owner = store.owner_credentials(body.name)
        valid = verify_password(body.password, owner["password_hash"] if owner else dummy_hash)
        if not owner or not valid:
            raise HTTPException(401, "Неверное имя или пароль.")
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        store.start_session(owner["id"], token, csrf)
        response.set_cookie(
            "agredat_session",
            token,
            httponly=True,
            secure=settings.secure_cookie,
            samesite="strict",
            max_age=43200,
            path="/",
        )
        # This readable cookie persists CSRF state across page reloads, never session credentials.
        response.set_cookie(
            "agredat_csrf",
            csrf,
            secure=settings.secure_cookie,
            samesite="strict",
            max_age=43200,
            path="/",
        )
        return {"owner_id": owner["id"]}

    @app.post("/api/v1/auth/logout")
    def logout(request: Request, response: Response, owner=Depends(authenticated)):
        store.end_session(request.cookies["agredat_session"])
        response.delete_cookie("agredat_session")
        response.delete_cookie("agredat_csrf")
        return {"ok": True}

    @app.get("/api/v1/auth/me")
    def me(owner=Depends(authenticated)):
        return {"owner_id": owner}

    @app.get("/api/v1/schema")
    def schema(owner=Depends(authenticated)):
        return app.openapi()

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready():
        with store.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            conn.execute(select(owners.c.id).limit(1))
        return {"status": "ok"}

    @app.get("/api/v1/projects")
    def list_projects(
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=100),
        owner=Depends(authenticated),
    ):
        return page(store.list_projects(owner, offset, limit), offset, limit, view_project)

    @app.post("/api/v1/projects", status_code=201)
    def create_project(body: ProjectInput, owner=Depends(authenticated)):
        return view_project(store.create_project(owner, body))

    @app.get("/api/v1/materials")
    def list_materials(
        offset: int = Query(0, ge=0),
        limit: int = Query(25, ge=1, le=50),
        project_id: UUID | None = None,
        inbox: bool = False,
        owner=Depends(authenticated),
    ):
        if project_id and inbox:
            raise HTTPException(422, "Выберите проект либо входящие.")
        return page(
            store.list_materials(owner, offset, limit, project_id, inbox),
            offset,
            limit,
            lambda x: material_view(x, False),
        )

    @app.post("/api/v1/materials", status_code=201)
    def create_material(body: CreateMaterial, owner=Depends(authenticated)):
        return material_view(store.save_material(owner, body))

    @app.get("/api/v1/search")
    def search(
        q: str = Query(min_length=2, max_length=200),
        offset: int = Query(0, ge=0, le=10000),
        limit: int = Query(25, ge=1, le=50),
        project_id: UUID | None = None,
        inbox: bool = False,
        category: Literal["all", "source", "confirmed"] = "all",
        owner=Depends(authenticated),
    ):
        phrase = q.strip()
        if len(phrase) < 2 or (project_id and inbox):
            raise HTTPException(422, "Введите от 2 символов; выберите проект либо входящие.")
        return page(
            SearchService(store).find(owner, phrase, offset, limit, project_id, inbox, category),
            offset,
            limit,
            lambda hit: hit,
        )

    @app.post("/api/v1/search/semantic")
    def semantic_search(body: SemanticQuery, owner=Depends(authenticated)):
        return semantic.search(owner, body)

    @app.get("/api/v1/settings/semantic")
    def semantic_preferences(owner=Depends(authenticated)):
        return semantic.preferences.get(owner).model_dump()

    @app.put("/api/v1/settings/semantic")
    def save_semantic_preferences(body: EmbeddingInput, owner=Depends(authenticated)):
        return semantic.preferences.save(owner, body)

    @app.get("/api/v1/materials/{material_id}")
    def get_material(material_id: UUID, owner=Depends(authenticated)):
        return material_view(store.get_material(owner, material_id))

    @app.put("/api/v1/materials/{material_id}")
    def revise_material(material_id: UUID, body: ReviseMaterial, owner=Depends(authenticated)):
        return material_view(store.save_material(owner, body, material_id))

    @app.post("/api/v1/materials/import-pdf", status_code=201)
    def import_pdf(body: PdfImport, owner=Depends(authenticated)):
        return material_view(app.state.pdf.import_file(owner, body))

    @app.get("/api/v1/materials/{material_id}/versions/{version_id}/original")
    def pdf_original(material_id: UUID, version_id: UUID, owner=Depends(authenticated)):
        return Response(
            app.state.pdf.original(owner, material_id, version_id),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="original-{version_id}.pdf"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/v1/analysis/config")
    def analysis_config(owner=Depends(authenticated)):
        return app.state.preferences.effective(owner).public()

    @app.get("/api/v1/settings/providers")
    def get_provider_settings(owner=Depends(authenticated)):
        return app.state.preferences.public(owner)

    @app.put("/api/v1/settings/providers")
    def save_provider_settings(body: ProviderInput, owner=Depends(authenticated)):
        return app.state.preferences.save(owner, body)

    @app.get("/api/v1/materials/{material_id}/analyses")
    def list_analyses(
        material_id: UUID,
        offset: int = Query(0, ge=0),
        limit: int = Query(25, ge=1, le=50),
        owner=Depends(authenticated),
    ):
        return page(
            app.state.analysis.list(owner, material_id, offset, limit), offset, limit, lambda x: x
        )

    @app.post("/api/v1/materials/{material_id}/analyses")
    def start_analysis(material_id: UUID, body: StartAnalysis, owner=Depends(authenticated)):
        return app.state.analysis.start(
            owner, material_id, body.expected_version_id, body.allow_external
        )

    @app.get("/api/v1/analyses/{analysis_id}/reviews")
    def review_history(
        analysis_id: UUID,
        offset: int = Query(0, ge=0),
        limit: int = Query(25, ge=1, le=50),
        owner=Depends(authenticated),
    ):
        return page(
            app.state.reviews.history(owner, analysis_id, offset, limit), offset, limit, lambda x: x
        )

    @app.post("/api/v1/analyses/{analysis_id}/reviews")
    def save_review(analysis_id: UUID, body: ReviewInput, owner=Depends(authenticated)):
        return app.state.reviews.save(owner, analysis_id, body)

    @app.get("/api/v1/analyses/{analysis_id}/reviewed-markdown")
    def review_markdown(analysis_id: UUID, owner=Depends(authenticated)):
        run = app.state.analysis.get(owner, analysis_id)
        if run["status"] != "succeeded":
            raise HTTPException(409, "Результат ещё не готов.")
        return Response(
            reviewed_markdown(run),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="review-{analysis_id}.md"'},
        )

    @app.get("/api/v1/analyses/{analysis_id}/markdown")
    def analysis_markdown(analysis_id: UUID, owner=Depends(authenticated)):
        run = app.state.analysis.get(owner, analysis_id)
        if run["status"] != "succeeded":
            raise HTTPException(409, "Результат ещё не готов.")
        return Response(
            run["markdown"],
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="analysis-{analysis_id}.md"'},
        )

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/app.js")
    def javascript():
        return FileResponse(STATIC / "app.js", media_type="text/javascript")

    @app.get("/app.css")
    def styles():
        return FileResponse(STATIC / "app.css", media_type="text/css")

    return app
