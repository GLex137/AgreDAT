"""Durable manual attempts. Network calls never run inside a database transaction."""

import json
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from uuid import uuid4

from sqlalchemy import case, func, insert, select, update

from .analysis import (
    RULES_VERSION,
    AnalysisError,
    ChatProvider,
    ProviderFailure,
    money,
    render_markdown,
    reservation,
    validate_result,
)
from .domain import VersionConflict
from .pdf import analysis_pdf, page_evidence
from .reviews import review_view
from .storage import NotFound, analyses, materials, owners, utc


def view_analysis(row, current_version_id, conn):
    result = {
        key: row[key]
        for key in (
            "id",
            "material_id",
            "source_version_id",
            "source_hash",
            "provider",
            "model",
            "rules_version",
            "status",
            "review_state",
            "markdown",
            "error_code",
        )
    }
    result.update(
        knowledge=json.loads(row["knowledge_json"]),
        usage=json.loads(row["usage_json"]),
        reserved_usd=str(row["reserved_usd"]),
        actual_usd=str(row["actual_usd"]) if row["actual_usd"] is not None else None,
        created_at=utc(row["created_at"]).isoformat(),
        finished_at=utc(row["finished_at"]).isoformat() if row["finished_at"] else None,
        is_current=row["source_version_id"] == str(current_version_id),
    )
    result.update(review_view(conn, row))
    result["source_pdf"] = analysis_pdf(conn, row)
    return result


class AnalysisService:
    def __init__(self, store, settings, preferences=None):
        self.store, self.settings = store, settings
        self.preferences = preferences
        self.provider_factory = ChatProvider

    def list(self, owner, material_id, offset=0, limit=25):
        material = self.store.get_material(owner, material_id)
        with self.store.engine.connect() as conn:
            rows = conn.execute(
                select(analyses)
                .where(analyses.c.owner_id == owner, analyses.c.material_id == str(material_id))
                .order_by(analyses.c.created_at.desc(), analyses.c.id)
                .offset(offset)
                .limit(limit + 1)
            )
            return [view_analysis(row, material.current.id, conn) for row in rows.mappings()]

    def get(self, owner, analysis_id):
        with self.store.engine.connect() as conn:
            row = (
                conn.execute(
                    select(analyses).where(
                        analyses.c.owner_id == owner, analyses.c.id == str(analysis_id)
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise NotFound()
            material = conn.execute(
                select(materials.c.current_version_id).where(
                    materials.c.id == row["material_id"], materials.c.owner_id == owner
                )
            ).scalar_one()
            return view_analysis(row, material, conn)

    def start(self, owner, material_id, expected_version_id, allow_external):
        cfg = self.preferences.effective(owner) if self.preferences else self.settings
        now = datetime.now(UTC)
        with self.store.engine.begin() as conn:
            conn.execute(select(owners.c.id).where(owners.c.id == owner).with_for_update()).first()
            material = self.store.load(conn, owner, material_id, lock=True)
            if material.current.id != expected_version_id:
                raise VersionConflict("Версия исходника изменилась. Откройте материал заново.")
            source = material.current
            # Uncertain attempts retain their reservation. A crash must never cause another charge.
            conn.execute(
                update(analyses)
                .where(
                    analyses.c.owner_id == owner,
                    analyses.c.status == "running",
                    analyses.c.created_at < now - timedelta(seconds=130),
                )
                .values(status="unknown", error_code="outcome_unknown", finished_at=now)
            )
            existing = (
                conn.execute(
                    select(analyses).where(
                        analyses.c.owner_id == owner,
                        analyses.c.source_version_id == str(source.id),
                        analyses.c.provider == cfg.provider,
                        analyses.c.model == cfg.model,
                        analyses.c.rules_version == RULES_VERSION,
                    )
                )
                .mappings()
                .first()
            )
            if existing:
                return view_analysis(existing, source.id, conn)
            if cfg.reason():
                raise AnalysisError("disabled", cfg.reason(), 409)
            if cfg.provider == "openrouter" and not allow_external:
                raise AnalysisError(
                    "external_consent", "Разрешите передачу этой версии в OpenRouter.", 403
                )
            if len(source.text) > 20000:
                raise AnalysisError(
                    "analysis_size", "На этом этапе анализ ограничен 20 000 символами."
                )
            reserve = reservation(cfg, source).quantize(
                Decimal("0.00000001"), rounding=ROUND_CEILING
            )
            if cfg.provider == "openrouter":
                spent = conn.execute(
                    select(
                        func.sum(
                            case(
                                (
                                    analyses.c.actual_usd > analyses.c.reserved_usd,
                                    analyses.c.actual_usd,
                                ),
                                else_=analyses.c.reserved_usd,
                            )
                        )
                    ).where(
                        analyses.c.owner_id == owner,
                        analyses.c.provider == "openrouter",
                        analyses.c.created_at
                        >= now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
                    )
                ).scalar() or Decimal(0)
                if reserve > money(cfg.per_run_usd) or spent + reserve > money(cfg.monthly_usd):
                    raise AnalysisError("budget", "Расчётный резерв превышает лимит расходов.", 409)
            run_id = str(uuid4())
            conn.execute(
                insert(analyses).values(
                    id=run_id,
                    owner_id=owner,
                    material_id=str(material_id),
                    source_version_id=str(source.id),
                    source_hash=source.content_hash,
                    provider=cfg.provider,
                    model=cfg.model,
                    rules_version=RULES_VERSION,
                    status="running",
                    review_state="unreviewed",
                    markdown="",
                    knowledge_json="[]",
                    usage_json="{}",
                    reserved_usd=reserve,
                    created_at=now,
                )
            )
            self.store.record(conn, owner, "analysis.start", run_id)
        # Injected providers in tests exercise this same boundary without sending real data.
        cost, usage = None, {}
        try:
            content, usage, cost = self.provider_factory(cfg).complete(source)
            summary, items = validate_result(content, source)
            page_evidence(source, items)
            values = dict(
                status="succeeded",
                markdown=render_markdown(source, summary, items, cfg.provider, cfg.model),
                knowledge_json=json.dumps(items, ensure_ascii=False),
                usage_json=json.dumps(usage),
                actual_usd=cost,
            )
        except ProviderFailure as exc:
            values = dict(
                status="unknown" if exc.uncertain else "failed",
                error_code=exc.code,
                actual_usd=cost,
                usage_json=json.dumps(usage),
            )
        with self.store.engine.begin() as conn:
            conn.execute(
                update(analyses)
                .where(analyses.c.id == run_id)
                .values(**values, finished_at=datetime.now(UTC))
            )
            self.store.record(conn, owner, "analysis." + values["status"], run_id)
        return self.get(owner, run_id)
