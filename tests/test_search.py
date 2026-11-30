"""Search uses owned current sources and latest confirmed snapshots, never model calls."""

from uuid import uuid4

import pytest
import test_analysis
from test_analysis import login, material, run
from test_pdf import make_pdf
from test_reviews import decision


@pytest.fixture
def search_context(settings):
    yield from test_analysis.context.__wrapped__(settings)


def find(client, query, **params):
    response = client.get("/api/v1/search", params={"q": query, **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_literal_unicode_offsets_and_pagination(search_context):
    client, app, provider, owner = search_context
    first = material(client, "😀 ФРАЗА [.*] 100%_ и ёж.")
    second = material(client, "Другая фраза [.*] 100%_.")
    page = find(client, "фраза", limit=1)
    assert page["items"][0]["material_id"] == second["id"]
    assert page["next_offset"] == 1
    older = find(client, "фраза", limit=1, offset=1)
    hit = older["items"][0]
    assert hit["material_id"] == first["id"] and older["next_offset"] is None
    assert first["current"]["text"][hit["start"] : hit["end"]] == "ФРАЗА"
    snippet = hit["snippet"]
    assert snippet["text"][snippet["start"] : snippet["end"]] == "ФРАЗА"
    assert len(find(client, "[.*]")["items"]) == 2
    assert len(find(client, "100%_")["items"]) == 2
    assert len(find(client, "ЁЖ")["items"]) == 1
    assert find(client, "фраза", category="confirmed")["items"] == []
    assert provider.calls == 0


def test_latest_review_only_and_no_old_version_knowledge(search_context):
    client, app, provider, owner = search_context
    source = material(client)
    result = run(client, source).json()
    assert find(client, "подключить", category="confirmed")["items"] == []
    assert decision(client, result)[0].status_code == 200
    hit = find(client, "подключить", category="confirmed")["items"][0]
    assert hit["analysis_id"] == result["id"] and hit["review_revision"] == 1
    assert source["current"]["text"][hit["start"] : hit["end"]] == hit["quote"]
    assert (
        decision(client, result, "correct", 1, kind="задача", text="Проверить двигатель")[
            0
        ].status_code
        == 200
    )
    assert find(client, "подключить", category="confirmed")["items"] == []
    assert find(client, "двигатель")["items"][0]["edited"] is True
    assert decision(client, result, "reject", 2)[0].status_code == 200
    assert find(client, "двигатель")["items"] == []
    assert decision(client, result, "confirm", 3)[0].status_code == 200
    assert find(client, "двигатель")["items"]
    revised = client.put(
        f"/api/v1/materials/{source['id']}",
        json=dict(
            title="Новая версия",
            text="Заменённый текст",
            expected_version_id=source["current"]["id"],
        ),
    )
    assert revised.status_code == 200
    assert find(client, "двигатель")["items"] == []
    assert find(client, "Возможно", category="source")["items"] == []
    assert provider.calls == 1


def test_project_inbox_and_owner_scope(search_context):
    client, app, provider, owner = search_context
    project = client.post(
        "/api/v1/projects", json={"request_key": str(uuid4()), "name": "Проект"}
    ).json()
    source = client.post(
        "/api/v1/materials",
        json={
            "request_key": str(uuid4()),
            "title": "Название",
            "text": "Маркер в проекте",
            "project_ids": [project["id"]],
        },
    ).json()
    inbox = material(client, "Маркер во входящих")
    assert [
        hit["material_id"] for hit in find(client, "маркер", project_id=project["id"])["items"]
    ] == [source["id"]]
    assert [hit["material_id"] for hit in find(client, "маркер", inbox=True)["items"]] == [
        inbox["id"]
    ]
    assert (
        client.get(
            "/api/v1/search", params={"q": "маркер", "project_id": project["id"], "inbox": True}
        ).status_code
        == 422
    )
    app.state.store.seed_owner("other", test_analysis.PASSWORD)
    login(client, "other")
    assert find(client, "маркер")["items"] == []
    assert (
        client.get(
            "/api/v1/search", params={"q": "маркер", "project_id": project["id"]}
        ).status_code
        == 404
    )
    material(client, "Маркер другого владельца")
    login(client)
    assert len(find(client, "маркер")["items"]) == 2


def test_title_comment_and_request_validation(search_context):
    client, app, provider, owner = search_context
    source = client.post(
        "/api/v1/materials",
        json={
            "request_key": str(uuid4()),
            "title": "Фонарик",
            "text": "Текст без совпадения",
            "comment": "Комментарий о батарейке",
        },
    ).json()
    assert find(client, "фонарик")["items"][0]["field"] == "title"
    assert find(client, "батарейке")["items"][0]["field"] == "comment"
    assert find(client, "фонарик")["items"][0]["version_id"] == source["current"]["id"]
    for params in (
        {"q": " "},
        {"q": "  "},
        {"q": "а"},
        {"q": "а" * 201},
        {"q": "текст", "category": "unknown"},
        {"q": "текст", "limit": 51},
        {"q": "текст", "offset": 10001},
    ):
        assert client.get("/api/v1/search", params=params).status_code == 422
    client.cookies.clear()
    assert client.get("/api/v1/search", params={"q": "фонарик"}).status_code == 401


def test_pdf_page_provenance_for_source_and_confirmed(search_context):
    import base64

    client, app, provider, owner = search_context
    pdf = client.post(
        "/api/v1/materials/import-pdf",
        json={
            "request_key": str(uuid4()),
            "title": "Search PDF",
            "filename": "search.pdf",
            "content_base64": base64.b64encode(
                make_pdf(["Page one.", "Evidence on page two."])
            ).decode(),
        },
    )
    assert pdf.status_code == 201
    source = pdf.json()
    hit = find(client, "evidence")["items"][0]
    assert hit["pages"] == [2]
    provider.quote = "Evidence on page two."
    result = run(client, source).json()
    assert result["status"] == "succeeded"
    assert (
        decision(client, result, "correct", kind="решение", text="Подтверждённый вывод PDF")[
            0
        ].status_code
        == 200
    )
    hit = find(client, "вывод PDF", category="confirmed")["items"][0]
    assert hit["pages"] == [2] and hit["version_id"] == source["current"]["id"]
    assert source["current"]["text"][hit["start"] : hit["end"]] == hit["quote"]
