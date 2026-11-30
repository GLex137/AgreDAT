"""Small explicit local quality probe; synthetic text only, never downloads models."""

import json
import time
from pathlib import Path

from agredat.embeddings import QUERY_INSTRUCTION, EmbeddingInput, LocalEmbeddings


def main():
    cfg = EmbeddingInput(local_url="http://127.0.0.1:11434")
    provider = LocalEmbeddings(cfg, time.monotonic() + 120)
    identity = provider.identity()
    documents = [
        "Оригиналы PDF сохраняются неизменными. Извлечённый текст связан со страницами файла.",
        "Передавать материалы облачному провайдеру запрещено. "
        "Анализ выполняется на этом компьютере.",
        "Рассматривается возможность подключения локальной модели; "
        "принятого решения в этой фразе нет.",
        "Для огорода нужно купить семена помидоров и подготовить грядки.",
    ]
    probes = [
        ("Где взять первоначальный документ и узнать номер страницы?", 0),
        ("Разрешена ли отправка данных во внешние сервисы?", 1),
        ("Уже решено использовать ИИ на своём ПК?", 2),
        ("Что требуется для выращивания овощей?", 3),
    ]
    vectors = provider.embed(documents)
    queries = provider.embed([QUERY_INSTRUCTION + query for query, _ in probes])
    results = []
    for (query, expected), vector in zip(probes, queries, strict=True):
        scores = [sum(a * b for a, b in zip(vector, doc, strict=True)) for doc in vectors]
        best = max(range(len(scores)), key=scores.__getitem__)
        results.append(
            dict(
                query=query,
                expected=expected,
                found=best,
                passed=best == expected and scores[best] >= 0.30,
                scores=[round(x, 4) for x in scores],
            )
        )
    evidence = dict(
        model=cfg.model,
        model_key=identity,
        documents=documents,
        probes=results,
        passed=all(x["passed"] for x in results),
    )
    Path("data").mkdir(exist_ok=True)
    Path("data/semantic-model-quality.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {"model": cfg.model, "passed": evidence["passed"], "probes": results},
            ensure_ascii=False,
        )
    )
    if not evidence["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
