"""Literal local search over current sources and current human review snapshots."""

import json
import re

from sqlalchemy import and_, select

from .storage import analyses, analysis_reviews, links, materials, pdf_sources, versions


def excerpt(text, match):
    start = max(0, match.start() - 65)
    end = min(len(text), match.end() + 100)
    return dict(
        text=text[start:end],
        start=match.start() - start,
        end=match.end() - start,
        leading=start > 0,
        trailing=end < len(text),
    )


def project_clause(project_id):
    return (
        select(links.c.version_id)
        .where(
            links.c.version_id == materials.c.current_version_id,
            links.c.project_id == str(project_id),
        )
        .exists()
    )


def inbox_clause():
    return (
        ~select(links.c.version_id)
        .where(links.c.version_id == materials.c.current_version_id)
        .exists()
    )


def source_statement(owner):
    statement = (
        select(
            materials.c.id.label("material_id"),
            versions.c.id.label("version_id"),
            versions.c.number,
            versions.c.title,
            versions.c.text,
            versions.c.comment,
            versions.c.kind,
            versions.c.content_hash,
            pdf_sources.c.pages_json,
            analyses.c.id.label("analysis_id"),
            analyses.c.review_revision,
            analysis_reviews.c.items_json,
        )
        .select_from(
            materials.join(versions, materials.c.current_version_id == versions.c.id)
            .outerjoin(pdf_sources, pdf_sources.c.version_id == versions.c.id)
            .outerjoin(
                analyses,
                and_(
                    analyses.c.source_version_id == versions.c.id,
                    analyses.c.owner_id == owner,
                    analyses.c.status == "succeeded",
                    analyses.c.review_revision > 0,
                ),
            )
            .outerjoin(
                analysis_reviews,
                and_(
                    analysis_reviews.c.analysis_id == analyses.c.id,
                    analysis_reviews.c.revision == analyses.c.review_revision,
                ),
            )
        )
        .where(materials.c.owner_id == owner)
        .order_by(materials.c.created_at.desc(), materials.c.id, analyses.c.id)
    )
    return statement


class SearchService:
    def __init__(self, store):
        self.store = store

    def find(self, owner, query, offset, limit, project_id=None, inbox=False, category="all"):
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        statement = source_statement(owner)
        with self.store.engine.connect() as conn:
            if project_id:
                self.store.selected_projects(conn, owner, (project_id,))
                statement = statement.where(project_clause(project_id))
            if inbox:
                statement = statement.where(inbox_clause())
            hits = []
            seen = 0
            previous = None
            # One SQL snapshot; bounded buffering, no original PDF bytes or old versions loaded.
            rows = conn.execution_options(yield_per=20).execute(statement).mappings()
            try:
                for row in rows:
                    candidates = []
                    base = dict(
                        material_id=row["material_id"],
                        version_id=row["version_id"],
                        version_number=row["number"],
                        title=row["title"],
                        format=row["kind"],
                        source_hash=row["content_hash"],
                    )
                    if previous != row["material_id"] and category != "confirmed":
                        for field in ("text", "title", "comment"):
                            match = pattern.search(row[field])
                            if match:
                                pages = [
                                    number
                                    for number, start, end in json.loads(row["pages_json"] or "[]")
                                    if field == "text"
                                    and start < match.end()
                                    and end > match.start()
                                ]
                                candidates.append(
                                    base
                                    | dict(
                                        category="source",
                                        field=field,
                                        snippet=excerpt(row[field], match),
                                        start=match.start(),
                                        end=match.end(),
                                        pages=pages,
                                    )
                                )
                                break
                    previous = row["material_id"]
                    if row["items_json"] and category != "source":
                        for index, item in enumerate(json.loads(row["items_json"])):
                            match = pattern.search(item["text"])
                            if item["state"] != "confirmed" or not match:
                                continue
                            candidates.append(
                                base
                                | dict(
                                    category="confirmed",
                                    field="knowledge",
                                    snippet=excerpt(item["text"], match),
                                    analysis_id=row["analysis_id"],
                                    review_revision=row["review_revision"],
                                    item_index=index,
                                    kind=item["kind"],
                                    edited=item["edited"],
                                    quote=item["quote"],
                                    start=item["start"],
                                    end=item["end"],
                                    pages=item.get("pages", []),
                                )
                            )
                    for hit in candidates:
                        if seen >= offset:
                            hits.append(hit)
                        seen += 1
                        if len(hits) > limit:
                            return hits
            finally:
                rows.close()
            return hits
