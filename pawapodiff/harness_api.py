"""Workbench routes kept separate from the legacy comparison API."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import csv
from io import StringIO
import re
import threading
import time
from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from .orchestrator import (
    HarnessConfig,
    Orchestrator,
    AGENT_PROMPTS,
    ROLES,
    make_record,
    digest,
)
from .llm import endpoint, list_models, chat, ReviewRequest
from .workspace import read_json, write_json, protect
from .term_table import parse_table


class SettingsRequest(HarnessConfig):
    save_key: bool = False
    keep_saved_key: bool = True


class ApplyTable(BaseModel):
    revision: str = Field(min_length=64, max_length=64)


class IssueState(BaseModel):
    state: str = Field(pattern="^(open|resolved|excluded|confirmed)$")
    reason: str = Field(default="", max_length=2000)


class RetryRequest(BaseModel):
    api_key: str = Field(default="", max_length=4096)


def install_harness(app, work, jobs, get_job, persist_job):
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Orchestrator")
    records, caches, cancels = {}, {}, {}
    lock = threading.RLock()
    settings_path = work / "settings.json"

    def state(key):
        with lock:
            if key not in records:
                value = read_json(
                    work / key / "harness.json",
                    {"runs": [], "table": {"entries": [], "errors": [], "options": {}}},
                )
                for run in value["runs"]:
                    if run["status"] in ("queued", "running"):
                        run.update(
                            status="interrupted",
                            message="前回の実行が中断されました。未完了タスクを再実行できます。",
                        )
                        for task in run["tasks"]:
                            if task["status"] in ("running", "queued"):
                                task.update(
                                    status="interrupted", message="前回の起動で中断"
                                )
                records[key] = value
                caches[key] = read_json(work / key / "task-cache.json", {})
            return records[key]

    def save(key):
        with lock:
            write_json(work / key / "harness.json", records[key])
            write_json(work / key / "task-cache.json", caches[key])

    def busy(key):
        return any(r["status"] in ("running", "queued") for r in state(key)["runs"])

    app.state.harness_busy = busy
    app.state.harness_lock = lock

    def resolve(config):
        if not config.api_key.get_secret_value():
            value = read_json(settings_path, {})
            saved = value.get("config", {})
            if value.get("protected_key") and all(
                saved.get(k) == config.public().get(k) for k in ("base_url", "provider")
            ):
                try:
                    config.api_key = protect(value["protected_key"], decrypt=True)
                except ValueError as error:
                    raise HTTPException(422, str(error)) from error
                config = HarnessConfig(**{**config.public(), "api_key": config.api_key})
        return config

    def launch(key, run, config):
        job = get_job(key)
        run["case_id"] = key
        cancelled = threading.Event()
        cancels[(key, run["id"])] = cancelled
        docs, images, mappings, table = (
            deepcopy(job.documents),
            deepcopy(job.images),
            deepcopy(job.mappings),
            deepcopy(state(key)["table"]),
        )
        config = HarnessConfig(
            **{
                **config.public(),
                "api_key": config.api_key,
                "prompts": run.get("effective_prompts", config.prompts),
            }
        )
        worker = Orchestrator(
            run,
            config,
            docs,
            images,
            mappings,
            table,
            lambda: save(key),
            caches[key],
            cancelled.is_set,
            state_lock=lock,
        )

        def execute():
            try:
                worker.run()
            except Exception:
                import logging

                logging.getLogger(__name__).exception(
                    "Orchestrator infrastructure failure run=%s", run["id"]
                )
                with lock:
                    run.update(
                        status="partial",
                        message="実行基盤でエラーが発生しました。空き容量と診断ログを確認してください。",
                    )
                    for task in run["tasks"]:
                        if task["status"] in ("running", "queued"):
                            task.update(
                                status="interrupted", message="実行基盤のエラーで中断"
                            )
                    try:
                        save(key)
                    except OSError:
                        logging.getLogger(__name__).error(
                            "Could not save run=%s; check disk space", run["id"]
                        )

        pool.submit(execute)

    @app.get("/api/workbench/guide")
    def guide():
        from .web import frontend_directory
        from fastapi.responses import FileResponse

        path = frontend_directory().parents[1] / "docs" / "WORKBENCH_GUIDE.md"
        if not path.is_file():
            raise HTTPException(
                404, "手順書が見つかりません。最新の配布版を使用してください。"
            )
        return FileResponse(
            path,
            media_type="text/markdown; charset=utf-8",
            filename="Workbench-guide.md",
        )

    @app.get("/api/workbench/settings")
    def settings():
        value = read_json(settings_path, {})
        return {
            "config": {**HarnessConfig().public(), **value.get("config", {})},
            "has_saved_key": bool(value.get("protected_key")),
            "prompts": AGENT_PROMPTS,
            "roles": ROLES,
            "storage": str(work),
            "model_card": "https://huggingface.co/Qwen/Qwen3.8-Flash-Next",
            "vllm_recipe": "https://recipes.vllm.ai/Qwen/Qwen3.8-Flash-Next",
        }

    @app.put("/api/workbench/settings")
    def set_settings(body: SettingsRequest):
        try:
            endpoint(body, "")
            old = read_json(settings_path, {})
            encrypted = ""
            if body.save_key:
                if body.api_key.get_secret_value():
                    encrypted = protect(body.api_key.get_secret_value())
                elif body.keep_saved_key and all(
                    old.get("config", {}).get(k) == body.public().get(k)
                    for k in ("base_url", "provider")
                ):
                    encrypted = old.get("protected_key", "")
            config = HarnessConfig(**body.model_dump()).public()
            write_json(settings_path, {"config": config, "protected_key": encrypted})
            return {"saved": True, "has_saved_key": bool(encrypted)}
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.post("/api/workbench/probe")
    def probe(body: HarnessConfig):
        from PIL import Image, ImageDraw
        import tempfile

        try:
            config = resolve(body)
            available = list_models(config)
            if config.model not in [m["id"] for m in available]:
                raise ValueError(
                    "配信モデル名がモデル一覧にありません。vLLMのserved-model-nameを確認してください。"
                )
            test = ReviewRequest(
                **{
                    **config.public(),
                    "api_key": config.api_key,
                    "tasks": ["translation"],
                    "max_tokens": min(config.max_tokens, 512),
                }
            )
            # User content cannot be leaked by these synthetic capability probes.
            text = chat(
                test,
                "接続確認です。summaryを接続OK、issuesを空配列にしたJSONのみを返してください。",
                {"probe": "text"},
                [],
            )
            if text.get("warning"):
                raise ValueError("文章テストの応答形式を確認できません。")
            vision = False
            if config.vision:
                with tempfile.TemporaryDirectory(prefix="Pawapo-probe-") as folder:
                    from pathlib import Path

                    path = Path(folder) / "probe.png"
                    image = Image.new("RGB", (200, 100), "white")
                    ImageDraw.Draw(image).rectangle((20, 20, 80, 80), fill="red")
                    image.save(path)
                    answer = chat(
                        test,
                        "画像の四角形の色を英語小文字1語でsummaryに入れ、issuesは空配列のJSONで返してください。",
                        {"probe": "image"},
                        [path],
                    )
                    if (
                        answer.get("warning")
                        or answer.get("summary", "").strip().lower() != "red"
                    ):
                        raise ValueError(
                            "画像テストの正答を確認できませんでした。配信モデルの画像対応を確認してください。"
                        )
                    vision = True
            return {
                "text": True,
                "vision": vision,
                "models": available,
                "message": "文章"
                + ("・画像" if vision else "")
                + "の動作確認が成功しました。",
            }
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/api/workbench/term-template")
    def template():
        content = "日本語表記,正式な英語表記,許容する別表記\n製品アルファ,Product Alpha,Alpha Product\n"
        return Response(
            content.encode("utf-8-sig"),
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="official-terms-template.csv"'
            },
        )

    @app.get("/api/workbench/cases")
    def cases():
        return {
            "cases": [
                {
                    "id": key,
                    "name": job.facts.get("name", key),
                    "status": job.status,
                    "mode": job.mode,
                    "created_at": job.facts.get("created_at"),
                    "pages": len(job.documents.get("left", {}).get("slides", [])),
                }
                for key, job in list(jobs.items())
            ]
        }

    @app.delete("/api/workbench/cases/{key}")
    def delete_case(key: str):
        job = get_job(key, False)
        with lock:
            if (
                busy(key)
                or job.status in ("running", "queued")
                or job.render_status == "running"
                or any(
                    r["status"] in ("running", "queued") for r in job.reviews.values()
                )
            ):
                raise HTTPException(
                    409, "処理を中止・完了してから案件を削除してください。"
                )
            import shutil

            shutil.rmtree(work / key)
            records.pop(key, None)
            caches.pop(key, None)
            del jobs[key]
        return {"deleted": True}

    @app.get("/api/jobs/{key}/term-table")
    def terms(key: str):
        get_job(key)
        return state(key)["table"]

    @app.post("/api/jobs/{key}/term-table/preview")
    async def preview(
        key: str,
        request: Request,
        filename: str,
        case_sensitive: bool = True,
        space_sensitive: bool = True,
        punctuation_sensitive: bool = True,
    ):
        get_job(key)
        content = bytearray()
        async for part in request.stream():
            content.extend(part)
            if len(content) > 5 * 1024 * 1024:
                raise HTTPException(413, "対応表は5MB以下にしてください。")
        try:
            table = parse_table(
                content,
                filename,
                {
                    "case_sensitive": case_sensitive,
                    "space_sensitive": space_sensitive,
                    "punctuation_sensitive": punctuation_sensitive,
                },
            )
        except Exception as error:
            raise HTTPException(
                422,
                (
                    str(error)
                    if isinstance(error, ValueError)
                    else "対応表の形式を確認してください。"
                ),
            ) from error
        table["revision"] = digest(table)
        with lock:
            state(key)["preview"] = table
        return table

    @app.put("/api/jobs/{key}/term-table")
    def apply_table(key: str, body: ApplyTable):
        get_job(key)
        with lock:
            if busy(key):
                raise HTTPException(
                    409, "検査の完了・中止後に対応表を適用してください。"
                )
            value = state(key)
            table = value.get("preview")
            if not table or table["revision"] != body.revision or table["errors"]:
                raise HTTPException(
                    422, "エラーのない対応表をプレビューしてから適用してください。"
                )
            value["table"] = table
            value.pop("preview", None)
            save(key)
        return table

    @app.delete("/api/jobs/{key}/term-table")
    def clear_table(key: str):
        get_job(key)
        with lock:
            if busy(key):
                raise HTTPException(
                    409, "検査の完了・中止後に対応表を解除してください。"
                )
            state(key)["table"] = {"entries": [], "errors": [], "options": {}}
            save(key)
        return {"cleared": True}

    @app.get("/api/jobs/{key}/harness")
    def runs(key: str):
        job = get_job(key)
        value = state(key)
        current_hash = digest([job.documents, job.mappings, value["table"]])
        # Snapshots: concurrent background writes never expose partial task mutations.
        with lock:
            result = deepcopy(value)
        for run in result["runs"]:
            run["stale"] = run["input_hash"] != current_hash
        return result

    @app.post("/api/jobs/{key}/harness")
    def start(key: str, body: HarnessConfig):
        job = get_job(key)
        try:
            endpoint(body, "")
            config = resolve(body)
            with lock:
                if busy(key):
                    raise HTTPException(409, "この案件は検査中です。")
                if "layout" in config.tasks and (
                    not config.vision or job.render_status != "done"
                ):
                    raise ValueError(
                        "レイアウト検査には画像入力対応の指定とスライド画像の生成が必要です。"
                    )
                if "terminology" in config.tasks and not state(key)["table"]["entries"]:
                    raise ValueError(
                        "公式表記チェックには対応表を読み込んで適用してください。使わない場合は検査をOFFにしてください。"
                    )
                run = make_record(
                    config, job.documents, job.mappings, state(key)["table"]
                )
                state(key)["runs"].append(run)
                save(key)
                launch(key, run, config)
            return {"id": run["id"]}
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    def find(key, run_id):
        get_job(key)
        run = next((r for r in state(key)["runs"] if r["id"] == run_id), None)
        if not run:
            raise HTTPException(404, "検査履歴がありません。")
        return run

    @app.delete("/api/jobs/{key}/harness/{run_id}")
    def cancel(key: str, run_id: str):
        run = find(key, run_id)
        if (key, run_id) in cancels:
            cancels[(key, run_id)].set()
        run["message"] = "中止要求を受け付けました。送信済みの通信が戻ると停止します。"
        save(key)
        return {"message": run["message"]}

    @app.post("/api/jobs/{key}/harness/{run_id}/retry")
    def retry(key: str, run_id: str, body: RetryRequest):
        job = get_job(key)
        with lock:
            run = find(key, run_id)
            if busy(key):
                raise HTTPException(409, "検査中です。")
            if run["input_hash"] != digest(
                [job.documents, job.mappings, state(key)["table"]]
            ):
                raise HTTPException(
                    409,
                    "入力・対応付け・対応表が変更されました。新しい検査を開始してください。",
                )
            config = resolve(
                HarnessConfig(**{**run["config"], "api_key": body.api_key})
            )
            pending = [
                t
                for t in run["tasks"]
                if t["status"] in ("failed", "cancelled", "interrupted")
            ]
            if not pending:
                raise HTTPException(409, "再実行する未完了タスクはありません。")
            for task in pending:
                task.update(status="queued", message="再実行待ち")
            # A final summary depends on all page results and must be refreshed.
            for task in run["tasks"]:
                if task["role"] == "overview":
                    task.update(status="queued", message="再集約待ち")
            run.update(status="queued", message="未完了タスクを再実行")
            save(key)
            launch(key, run, config)
        return {"id": run_id}

    @app.put("/api/jobs/{key}/harness/{run_id}/issues/{issue_id}")
    def update_issue(key: str, run_id: str, issue_id: str, body: IssueState):
        with lock:
            run = find(key, run_id)
            if run["status"] in ("queued", "running"):
                raise HTTPException(
                    409, "検査の完了・中止後に確認状態を変更してください。"
                )
            found = [
                i
                for t in run["tasks"]
                for i in t.get("issues", [])
                if i["id"] == issue_id
            ]
            if not found:
                raise HTTPException(404, "指摘がありません。")
            if body.state == "excluded" and not body.reason.strip():
                raise HTTPException(422, "除外理由を入力してください。")
            for issue in found:
                issue["review_status"] = body.state
                issue["history"].append(
                    {
                        "stage": "human",
                        "state": body.state,
                        "reason": body.reason,
                        "at": time.time(),
                    }
                )
            save(key)
        return {"updated": True}

    @app.get("/api/jobs/{key}/harness/{run_id}/export")
    def export(key: str, run_id: str, format: str = "json"):
        with lock:
            run = deepcopy(find(key, run_id))
        value = {
            "run": run,
            "term_table": run.get("input_snapshot", {}).get(
                "term_table", state(key)["table"]
            ),
            "mappings": run.get("input_snapshot", {}).get(
                "mappings", get_job(key).mappings
            ),
        }
        if format == "json":
            import json

            return Response(
                json.dumps(value, ensure_ascii=False, indent=2),
                media_type="application/json",
                headers={
                    "Content-Disposition": 'attachment; filename="review-issues.json"'
                },
            )
        if format != "csv":
            raise HTTPException(422, "formatはcsvまたはjsonです。")
        stream = StringIO()
        writer = csv.writer(stream)
        columns = [
            "id",
            "page",
            "scope",
            "location",
            "agent",
            "severity",
            "description",
            "source",
            "target",
            "evidence",
            "suggestion",
            "status",
            "verification_reason",
            "review_status",
            "table_row",
            "recheck_count",
            "duplicate_of",
        ]
        writer.writerow(columns)
        seen = set()
        for task in run["tasks"]:
            for issue in task.get("issues", []):
                if issue["id"] in seen or issue.get("duplicate_of"):
                    continue
                seen.add(issue["id"])
                values = [str(issue.get(c, "")) for c in columns]
                writer.writerow(
                    [
                        "'" + v if v.lstrip().startswith(("=", "+", "-", "@")) else v
                        for v in values
                    ]
                )
        return Response(
            stream.getvalue().encode("utf-8-sig"),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="review-issues.csv"'},
        )

    def shutdown():
        for event in cancels.values():
            event.set()
        pool.shutdown(wait=True, cancel_futures=True)

    app.state.harness_shutdown = shutdown
