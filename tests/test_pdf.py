"""PDF bytes, page evidence, safe rejection, access, replay and version preservation."""

import base64
import io
import subprocess
from hashlib import sha256
from uuid import uuid4

import pytest
import test_analysis
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import insert, select
from test_analysis import login, run

from agredat.analysis import AnalysisError
from agredat.pdf import EXTRACT_LOCK, extract_pdf
from agredat.security import hash_password
from agredat.storage import pdf_files, pdf_sources


@pytest.fixture
def pdf_context(settings):
    yield from test_analysis.context.__wrapped__(settings)


def make_pdf(
    texts=("Possibly we will connect a local model.", "No decision has been made yet."),
    encrypted=False,
):
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    for text in texts:
        page = writer.add_blank_page(width=612, height=792)
        if text:
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
            )
            stream = DecodedStreamObject()
            stream.set_data(b"BT /F1 12 Tf 72 720 Td (" + text.encode("ascii") + b") Tj ET")
            page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("test-only-password")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def import_pdf(client, data=None, **extra):
    data = make_pdf() if data is None else data
    body = dict(
        request_key=str(uuid4()),
        title="Synthetic PDF",
        filename="sample.pdf",
        content_base64=base64.b64encode(data).decode(),
    )
    body.update(extra)
    return client.post("/api/v1/materials/import-pdf", json=body), body


def test_import_exact_bytes_pages_repeat_and_context_revision(pdf_context, monkeypatch):
    client, app, provider, owner = pdf_context
    data = make_pdf()
    response, body = import_pdf(client, data)
    assert response.status_code == 201
    source = response.json()
    current = source["current"]
    assert current["kind"] == "pdf"
    assert current["pdf"]["sha256"] == sha256(data).hexdigest()
    assert len(current["pdf"]["pages"]) == 2
    for page, expected in zip(current["pdf"]["pages"], ("Possibly", "No decision"), strict=True):
        assert current["text"][page["start"] : page["end"]].startswith(expected)
    url = f"/api/v1/materials/{source['id']}/versions/{current['id']}/original"
    original = client.get(url)
    assert original.content == data and "attachment" in original.headers["content-disposition"]
    monkeypatch.setattr(
        "agredat.pdf.extract_pdf", lambda data: pytest.fail("Saved retry started extraction")
    )
    assert client.post("/api/v1/materials/import-pdf", json=body).json() == source
    assert (
        client.post(
            "/api/v1/materials/import-pdf",
            json=body | {"content_base64": base64.b64encode(make_pdf(("Other PDF.",))).decode()},
        ).status_code
        == 409
    )
    revised = {key: current[key] for key in ("title", "text", "kind", "comment", "project_ids")}
    revised.update(expected_version_id=current["id"], comment="New context")
    edited = client.put(f"/api/v1/materials/{source['id']}", json=revised)
    assert edited.status_code == 200
    second = edited.json()["current"]
    assert second["pdf"] == current["pdf"]
    assert (
        client.get(f"/api/v1/materials/{source['id']}/versions/{second['id']}/original").content
        == data
    )
    assert (
        client.put(
            f"/api/v1/materials/{source['id']}",
            json=revised | {"expected_version_id": second["id"], "text": "Modified text"},
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"/api/v1/materials/{source['id']}",
            json=revised | {"expected_version_id": second["id"], "kind": "text"},
        ).status_code
        == 422
    )
    assert provider.calls == 0
    with app.state.store.engine.connect() as conn:
        assert len(conn.execute(select(pdf_files)).all()) == 1
        assert len(conn.execute(select(pdf_sources)).all()) == 2


def test_pdf_analysis_and_review_keep_page_provenance(pdf_context):
    client, app, provider, owner = pdf_context
    source = import_pdf(client)[0].json()
    provider.quote = "No decision has been made yet."
    result = run(client, source).json()
    assert result["status"] == "succeeded"
    assert result["knowledge"][0]["pages"] == [2]
    assert "Страницы PDF: 2" in result["markdown"]
    assert result["source_pdf"]["sha256"] == source["current"]["pdf"]["sha256"]
    review = client.post(
        f"/api/v1/analyses/{result['id']}/reviews",
        json=dict(
            request_key=str(uuid4()),
            expected_revision=0,
            item_index=0,
            action="correct",
            kind="наблюдение",
            text="No decision yet.",
        ),
    )
    assert review.status_code == 200
    assert review.json()["items"][0]["pages"] == [2]
    assert (
        "Страницы PDF: 2" in client.get(f"/api/v1/analyses/{result['id']}/reviewed-markdown").text
    )
    assert provider.calls == 1


@pytest.mark.parametrize(
    "data,code",
    [
        (b"not pdf", "pdf_invalid"),
        (b"%PDF-broken", "pdf_invalid"),
        (make_pdf(("",)), "pdf_no_text"),
        (make_pdf(encrypted=True), "pdf_encrypted"),
        (make_pdf(("x",) * 101), "pdf_pages"),
    ],
)
def test_pdf_rejection_leaves_no_partial_material(pdf_context, data, code):
    client, app, provider, owner = pdf_context
    response, _ = import_pdf(client, data)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert client.get("/api/v1/materials").json()["items"] == []
    with app.state.store.engine.connect() as conn:
        assert conn.execute(select(pdf_files)).first() is None


def test_pdf_no_forged_creation_foreign_access_or_wrong_version(pdf_context):
    client, app, provider, owner = pdf_context
    source = import_pdf(client)[0].json()
    assert (
        client.post(
            "/api/v1/materials",
            json={"request_key": str(uuid4()), "title": "Fake", "text": "not PDF", "kind": "pdf"},
        ).status_code
        == 422
    )
    url = f"/api/v1/materials/{source['id']}/versions/{source['current']['id']}/original"
    assert client.get(url.replace(source["id"], str(uuid4()))).status_code == 404
    with app.state.store.engine.begin() as conn:
        conn.execute(
            insert(test_analysis.owners).values(
                id=str(uuid4()), name="other", password_hash=hash_password(test_analysis.PASSWORD)
            )
        )
    login(client, "other")
    assert client.get(url).status_code == 404
    client.headers.pop("X-CSRF-Token")
    assert import_pdf(client)[0].status_code == 403


def test_pdf_extractor_timeout_busy_and_blank_page(monkeypatch):
    parsed = extract_pdf(make_pdf(("First page.", "", "Last page.")))
    assert len(parsed["pages"]) == 3
    assert parsed["pages"][1][1] == parsed["pages"][1][2]
    assert EXTRACT_LOCK.acquire(False)
    try:
        with pytest.raises(AnalysisError, match="Другой PDF"):
            extract_pdf(make_pdf())
    finally:
        EXTRACT_LOCK.release()

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("worker", 15)

    monkeypatch.setattr("agredat.pdf.subprocess.run", timeout)
    with pytest.raises(AnalysisError) as caught:
        extract_pdf(make_pdf())
    assert caught.value.code == "pdf_timeout"
    assert EXTRACT_LOCK.acquire(False)
    EXTRACT_LOCK.release()


def test_page_spans_cross_page_and_resource_limit(pdf_context):
    client, app, provider, owner = pdf_context
    source = import_pdf(client)[0].json()
    provider.quote = source["current"]["text"]
    result = run(client, source).json()
    assert result["knowledge"][0]["pages"] == [1, 2]
    # Large decoded content is rejected before text extraction, even in a small compressed file.
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    stream = DecodedStreamObject()
    stream.set_data(b" " * (2 * 1024 * 1024 + 1))
    page[NameObject("/Contents")] = writer._add_object(stream.flate_encode())
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(AnalysisError) as caught:
        extract_pdf(output.getvalue())
    assert caught.value.code == "pdf_resource"


def test_pdf_reuses_binary_within_owner_and_isolates_other_owner(pdf_context):
    client, app, provider, owner = pdf_context
    first = import_pdf(client)[0].json()
    second = import_pdf(client)[0].json()
    assert first["id"] != second["id"]
    with app.state.store.engine.connect() as conn:
        assert len(conn.execute(select(pdf_files)).all()) == 1
    with app.state.store.engine.begin() as conn:
        conn.execute(
            insert(test_analysis.owners).values(
                id=str(uuid4()), name="other", password_hash=hash_password(test_analysis.PASSWORD)
            )
        )
    login(client, "other")
    assert import_pdf(client)[0].status_code == 201
    with app.state.store.engine.connect() as conn:
        assert len(conn.execute(select(pdf_files)).all()) == 2
