"""Gold cases and adversarial model outputs for the durable review harness."""

from copy import deepcopy
from io import BytesIO
import csv
import json
import threading
import time
from pathlib import Path
import pytest
from openpyxl import Workbook
from fastapi.testclient import TestClient
from pptx import Presentation
from pawapodiff.orchestrator import (
    HarnessConfig,
    Orchestrator,
    make_record,
    page_data,
    deterministic,
    validate_issues,
)
from pawapodiff.term_table import parse_table, contains
from pawapodiff.server import create_app
from pawapodiff.workspace import read_json, InstanceLock, protect
from test_comparison_table import document, shape


def docs():
    return {
        "left": {
            **document([[shape("a", "製品アルファ")], [shape("a", "製品アルファ")]]),
            "speaker_notes": ["製品アルファの説明", "製品アルファの説明"],
        },
        "right": {
            **document([[shape("a", "Product alpha")], [shape("a", "Product Alpha")]]),
            "speaker_notes": ["Product alpha notes", "Product Alpha notes"],
        },
    }


def table():
    return parse_table(
        "日本語表記,正式な英語表記,許容する別表記\n製品アルファ,Product Alpha,Alpha Product\n".encode(),
        "names.csv",
    )


def test_gold_terminology_exact_alias_boundaries_and_notes():
    value = docs()
    first = deterministic("terminology", page_data(value, 1, {}), table())
    assert len(first) == 2 and {i["scope"] for i in first} == {"slide", "notes"}
    assert all(i["table_row"] == 2 and i["status"] == "accepted" for i in first)
    assert deterministic("terminology", page_data(value, 2, {}), table()) == []
    value["right"]["slides"][0][0]["text"] = "Alpha Product"
    assert len(deterministic("terminology", page_data(value, 1, {}), table())) == 1
    assert not contains("Alphabet", "Alpha", {})
    assert contains(
        "product-alpha",
        "Product Alpha",
        {
            "case_sensitive": False,
            "space_sensitive": False,
            "punctuation_sensitive": False,
        },
    )


def test_import_xlsx_csv_conflicts_formulas_and_limits():
    book = Workbook()
    sheet = book.active
    sheet.append(["日本語表記", "正式な英語表記", "許容する別表記"])
    sheet.append(["製品", "Product", "A|B"])
    out = BytesIO()
    book.save(out)
    value = parse_table(out.getvalue(), "terms.xlsx")
    assert value["entries"][0]["aliases"] == ["A", "B"]
    sheet.append(["製品", "Other", ""])
    out = BytesIO()
    book.save(out)
    assert parse_table(out.getvalue(), "terms.xlsx")["errors"][0]["row"] == 3
    sheet.append(["別製品", "=1+1", ""])
    out = BytesIO()
    book.save(out)
    with pytest.raises(ValueError, match="数式"):
        parse_table(out.getvalue(), "terms.xlsx")
    with pytest.raises(ValueError):
        parse_table(b"x" * (5 * 1024 * 1024 + 1), "large.csv")
    with pytest.raises(ValueError):
        parse_table(b"a,b\nx,y", "bad.csv")


def output(page=1, **extra):
    return {
        "summary": "fixture",
        "issues": [
            {
                "page": page,
                "scope": "slide",
                "location": "a",
                "source": "製品アルファ",
                "target": "Product alpha",
                "description": "表記候補",
                "evidence": "JPとENの引用",
                "severity": "medium",
                **extra,
            }
        ],
        "warning": "",
    }


@pytest.mark.parametrize(
    "answer",
    [
        output(page=999),
        output(page=2),
        output(evidence=""),
        output(scope="unknown"),
        output(severity="critical"),
        {**output(), "warning": "truncated"},
    ],
)
def test_invalid_model_outputs_never_become_valid_issues(answer):
    value = docs()
    lookup = {p: page_data(value, p, {}) for p in (1, 2)}
    with pytest.raises(ValueError):
        validate_issues(answer, "translation", lookup[1], lookup)


def run_with(caller, **settings):
    config = HarnessConfig(tasks=["translation"], pages=[1], **settings)
    record = make_record(config, docs(), {}, table())
    cache = {}
    checkpoints = []
    worker = Orchestrator(
        record,
        config,
        docs(),
        {},
        {},
        table(),
        lambda: checkpoints.append(deepcopy(record)),
        cache,
        lambda: False,
        caller,
    )
    worker.run()
    return record, worker, cache, checkpoints


def test_verifier_recheck_feedback_and_repetition_bound():
    calls = []

    def caller(config, prompt, payload, images):
        calls.append(payload)
        if "candidates" in payload:
            return {
                "issues": [
                    {
                        "issue_id": i["id"],
                        "decision": "retry",
                        "reason": "原文の意味を再確認",
                    }
                    for i in payload["candidates"]
                ]
            }
        return output()

    record, _, _, checkpoints = run_with(caller, max_rechecks=5)
    task = record["tasks"][0]
    assert task["status"] == "done" and task["issues"][0]["status"] == "human"
    assert (
        len(task["history"]) == 2
    )  # Identical proposals stop before the configured maximum.
    assert calls[2]["recheck_feedback"] == ["原文の意味を再確認"]
    assert checkpoints and record["status"] == "done"


def test_verifier_cannot_promote_fabricated_quotes_and_cleared_candidates_are_auditable():
    def caller(config, prompt, payload, images):
        if "candidates" in payload:
            return {
                "issues": [
                    {"issue_id": i["id"], "decision": "accepted", "reason": "確認"}
                    for i in payload["candidates"]
                ]
            }
        return output(source="原文に存在しない文章")

    record, _, _, _ = run_with(caller)
    assert record["tasks"][0]["issues"][0]["status"] == "human"
    steps = iter([output(), {"summary": "修正後は問題なし", "issues": []}])

    def corrected(config, prompt, payload, images):
        if "candidates" in payload:
            return {
                "issues": [
                    {"issue_id": i["id"], "decision": "retry", "reason": "引用を確認"}
                    for i in payload["candidates"]
                ]
            }
        return next(steps)

    record, _, _, _ = run_with(corrected)
    task = record["tasks"][0]
    assert (
        task["issues"] == []
        and len(task["history"]) == 2
        and task["history"][0]["issues"]
    )


def test_failed_verification_and_cache_invalidation():
    record, _, _, _ = run_with(
        lambda *args: output()
    )  # Verifier returns a new finding, not a decision.
    assert record["status"] == "partial" and record["tasks"][0]["status"] == "failed"

    def empty(*args):
        return {"summary": "no issues", "issues": []}

    record, worker, cache, _ = run_with(empty)
    assert cache and record["status"] == "done"
    record["tasks"][0]["status"] = "queued"
    worker.caller = lambda *args: (_ for _ in ()).throw(
        AssertionError("cache was not reused")
    )
    worker.run()
    assert record["tasks"][0]["cached"] is True
    worker.config.model_revision = "new-weights"
    record["tasks"][0]["status"] = "queued"
    worker.run()
    assert record["tasks"][0]["status"] == "failed"


def test_page_order_image_pairs_and_cancellation(tmp_path):
    from PIL import Image

    calls = []
    cancel = threading.Event()
    images = {s: [] for s in ("left", "right")}
    for side in images:
        for p in (1, 2):
            path = tmp_path / f"{side}-{p}.png"
            Image.new("RGB", (20, 20)).save(path)
            images[side].append(path)
    config = HarnessConfig(tasks=["translation", "layout"], concurrency=2)
    record = make_record(config, docs(), {}, table())

    def caller(config, prompt, payload, pictures):
        calls.append((payload["page"], list(pictures)))
        return {"summary": "fixture", "issues": []}

    worker = Orchestrator(
        record,
        config,
        docs(),
        images,
        {},
        table(),
        lambda: None,
        {},
        cancel.is_set,
        caller,
    )
    worker.run()
    assert [c[0] for c in calls] == [1, 1, 2, 2]
    assert all(
        not pics or pics == [images[s][page - 1] for s in ("left", "right")]
        for page, pics in calls
    )
    cancel.set()
    record["tasks"][0]["status"] = "queued"
    worker.run()
    assert (
        record["status"] == "cancelled" and record["tasks"][0]["status"] == "cancelled"
    )


HEADERS = {"host": "127.0.0.1", "x-pawapo-token": "token"}


def upload(client):
    files = {}
    for side, text in [("left", "製品アルファ"), ("right", "Product alpha")]:
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(0, 0, 100000, 100000).text = text
        slide.notes_slide.notes_text_frame.text = text
        out = BytesIO()
        deck.save(out)
        files[side] = (side + ".pptx", out.getvalue())
    r = client.post(
        "/api/jobs?mode=consistency&name=fixture", headers=HEADERS, files=files
    )
    assert r.status_code == 200, r.text
    key = r.json()["id"]
    for _ in range(300):
        value = client.get("/api/jobs/" + key, headers=HEADERS).json()
        if value["status"] in ("done", "error"):
            break
        time.sleep(0.01)
    assert value["status"] == "done", value
    return key


def wait_run(client, key):
    for _ in range(300):
        result = client.get(f"/api/jobs/{key}/harness", headers=HEADERS).json()
        if result["runs"] and result["runs"][-1]["status"] not in ("queued", "running"):
            return result["runs"][-1]
        time.sleep(0.01)
    raise AssertionError("run did not finish")


def test_case_table_run_export_state_and_restart(tmp_path):
    with TestClient(
        create_app("token", root=tmp_path), base_url="http://127.0.0.1"
    ) as client:
        key = upload(client)
        preview = client.post(
            f"/api/jobs/{key}/term-table/preview?filename=t.csv",
            headers=HEADERS,
            content="日本語表記,正式な英語表記\n製品アルファ,Product Alpha\n".encode(),
        ).json()
        assert not preview["errors"]
        assert (
            client.put(
                f"/api/jobs/{key}/term-table",
                headers=HEADERS,
                json={"revision": preview["revision"]},
            ).status_code
            == 200
        )
        response = client.post(
            f"/api/jobs/{key}/harness",
            headers=HEADERS,
            json={"tasks": ["terminology"], "api_key": "NEVER-SAVE-ME"},
        )
        assert response.status_code == 200, response.text
        run = wait_run(client, key)
        assert run["status"] == "done"
        assert len(run["tasks"][0]["issues"]) == 2
        issue = run["tasks"][0]["issues"][0]
        url = f'/api/jobs/{key}/harness/{run["id"]}'
        assert (
            client.put(
                url + "/issues/" + issue["id"],
                headers=HEADERS,
                json={"state": "excluded"},
            ).status_code
            == 422
        )
        assert (
            client.put(
                url + "/issues/" + issue["id"],
                headers=HEADERS,
                json={"state": "resolved", "reason": "corrected"},
            ).status_code
            == 200
        )
        csv_result = client.get(url + "/export?format=csv", headers=HEADERS)
        assert "Product Alpha" in csv_result.text
        assert "NEVER-SAVE-ME" not in client.get(url + "/export", headers=HEADERS).text
        assert (
            client.get("/api/workbench/cases", headers=HEADERS).json()["cases"][0][
                "name"
            ]
            == "fixture"
        )
    with TestClient(
        create_app("token", root=tmp_path), base_url="http://127.0.0.1"
    ) as client:
        assert (
            client.get("/api/jobs/" + key, headers=HEADERS).json()["status"] == "done"
        )
        restored = client.get(f"/api/jobs/{key}/harness", headers=HEADERS).json()[
            "runs"
        ][0]
        assert restored["tasks"][0]["issues"][0]["review_status"] == "resolved"
        assert (
            client.delete("/api/workbench/cases/" + key, headers=HEADERS).status_code
            == 200
        )
        assert not (tmp_path / key).exists()
    assert all(
        "NEVER-SAVE-ME" not in p.read_text(errors="ignore")
        for p in tmp_path.rglob("*.json")
    )


def test_settings_key_handling_and_instance_lock(tmp_path):
    with TestClient(
        create_app("token", root=tmp_path), base_url="http://127.0.0.1"
    ) as client:
        assert (
            client.put(
                "/api/workbench/settings",
                headers=HEADERS,
                json={"api_key": "private-key", "save_key": False},
            ).status_code
            == 200
        )
        assert "private-key" not in (tmp_path / "settings.json").read_text()
        assert (
            "api_key"
            not in client.get("/api/workbench/settings", headers=HEADERS).json()[
                "config"
            ]
        )
        import os

        if os.name == "nt":
            assert protect(protect("private-key"), decrypt=True) == "private-key"
        else:
            assert (
                client.put(
                    "/api/workbench/settings",
                    headers=HEADERS,
                    json={"api_key": "private-key", "save_key": True},
                ).status_code
                == 422
            )
    first = InstanceLock(tmp_path)
    second = InstanceLock(tmp_path)
    assert first.acquired and not second.acquired
    first.close()
    third = InstanceLock(tmp_path)
    assert third.acquired
    third.close()


def test_api_retries_failed_tasks_only_and_refreshes_dependent_summary(
    tmp_path, monkeypatch
):
    calls = []

    def fake_call(self, role, payload, pictures):
        calls.append(role)
        if role == "notes" and calls.count("notes") == 1:
            raise ValueError("fixture transient review failure")
        return {"summary": "fixture", "issues": []}

    monkeypatch.setattr(Orchestrator, "call", fake_call)
    with TestClient(
        create_app("token", root=tmp_path), base_url="http://127.0.0.1"
    ) as client:
        key = upload(client)
        r = client.post(
            f"/api/jobs/{key}/harness",
            headers=HEADERS,
            json={"tasks": ["translation", "notes", "overview"]},
        )
        assert r.status_code == 200
        run = wait_run(client, key)
        assert run["status"] == "partial"
        assert run["tasks"][-1]["status"] == "interrupted" and "overview" not in calls
        r = client.post(
            f'/api/jobs/{key}/harness/{run["id"]}/retry', headers=HEADERS, json={}
        )
        assert r.status_code == 200, r.text
        run = wait_run(client, key)
        assert run["status"] == "done"
        assert (
            calls.count("translation") == 1
            and calls.count("notes") == 2
            and calls.count("overview") == 1
        )
        mapping = client.get(f"/api/jobs/{key}/mapping/1", headers=HEADERS).json()
        source = mapping["left"][0]["id"]
        assert (
            client.put(
                f"/api/jobs/{key}/mapping/1",
                headers=HEADERS,
                json={"pairs": {source: None}},
            ).status_code
            == 200
        )
        assert client.get(f"/api/jobs/{key}/harness", headers=HEADERS).json()["runs"][
            0
        ]["stale"]
        assert (
            client.post(
                f'/api/jobs/{key}/harness/{run["id"]}/retry', headers=HEADERS, json={}
            ).status_code
            == 409
        )


def test_restart_marks_only_unfinished_tasks_interrupted(tmp_path):
    from pawapodiff.workspace import write_json

    with TestClient(
        create_app("token", root=tmp_path), base_url="http://127.0.0.1"
    ) as client:
        key = upload(client)
    value = {
        "runs": [
            {
                "id": "test",
                "status": "running",
                "message": "",
                "input_hash": "old",
                "tasks": [
                    {"id": "done", "status": "done"},
                    {"id": "pending", "status": "running"},
                ],
            }
        ],
        "table": {"entries": [], "errors": [], "options": {}},
    }
    write_json(tmp_path / key / "harness.json", value)
    with TestClient(
        create_app("token", root=tmp_path), base_url="http://127.0.0.1"
    ) as client:
        run = client.get(f"/api/jobs/{key}/harness", headers=HEADERS).json()["runs"][0]
        assert run["status"] == "interrupted"
        assert [t["status"] for t in run["tasks"]] == ["done", "interrupted"]


def test_active_run_blocks_mapping_and_cancel_is_bounded(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def fake_call(self, role, payload, pictures):
        entered.set()
        release.wait(5)
        return {"summary": "fixture", "issues": []}

    monkeypatch.setattr(Orchestrator, "call", fake_call)
    with TestClient(
        create_app("token", root=tmp_path), base_url="http://127.0.0.1"
    ) as client:
        key = upload(client)
        run_id = client.post(
            f"/api/jobs/{key}/harness", headers=HEADERS, json={"tasks": ["translation"]}
        ).json()["id"]
        try:
            assert entered.wait(2)
            assert (
                client.put(
                    f"/api/jobs/{key}/mapping/1", headers=HEADERS, json={"pairs": {}}
                ).status_code
                == 409
            )
            assert (
                client.delete(
                    "/api/workbench/cases/" + key, headers=HEADERS
                ).status_code
                == 409
            )
            assert (
                client.delete(
                    f"/api/jobs/{key}/harness/{run_id}", headers=HEADERS
                ).status_code
                == 200
            )
        finally:
            release.set()
        assert wait_run(client, key)["status"] == "cancelled"


def test_communication_retries_are_distinct_from_semantic_rechecks():
    from pawapodiff.llm_diagnostics import LLMError

    count = 0

    def transient(*args):
        nonlocal count
        count += 1
        if count == 1:
            raise LLMError("LLM_TIMEOUT", "fixture timeout")
        return {"summary": "fixture", "issues": []}

    record, _, _, _ = run_with(transient, network_retries=1)
    assert record["status"] == "done" and count == 2
    assert len(record["tasks"][0]["history"]) == 1


def test_layout_bounds_are_candidates_not_automatic_failures():
    value = docs()
    value["right"]["slides"][0][0]["box"] = [99, 20, 30, 40]
    result = deterministic("layout", page_data(value, 1, {}), {})
    assert len(result) == 1 and result[0]["status"] == "human" and result[0]["grounded"]
