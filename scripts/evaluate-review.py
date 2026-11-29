"""Opt-in real-vLLM quality evaluation; never replaced by fixture HTTP responses.

API key: PAWAPO_VLLM_KEY environment variable. Never written to report/log.
"""

import argparse
from copy import deepcopy
from pathlib import Path
import json
import os
import sys
from pptx import Presentation
from pptx.util import Inches

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pawapodiff.engine import inspect
from pawapodiff.orchestrator import HarnessConfig, Orchestrator, make_record
from pawapodiff.workspace import write_json


def fixture(directory, gold):
    directory.mkdir(parents=True, exist_ok=True)
    documents = {}
    for side, field in [("left", "JP"), ("right", "EN")]:
        deck = Presentation()
        deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
        for item in gold["pages"]:
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            slide.shapes.add_textbox(
                Inches(1), Inches(1), Inches(11), Inches(2)
            ).text = item[field]
            slide.notes_slide.notes_text_frame.text = item[field + "_notes"]
        path = directory / (side + ".pptx")
        deck.save(path)
        documents[side] = inspect(path)
    return documents


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url")
    parser.add_argument("--model", default="Qwen/Qwen3.8-Flash-Next")
    parser.add_argument("--model-revision", default="")
    parser.add_argument("--vllm-version", default="not-recorded")
    parser.add_argument(
        "--gold",
        type=Path,
        default=Path(__file__).resolve().parent.parent
        / "tests/fixtures/review_gold.json",
    )
    parser.add_argument("--output", type=Path, default=Path("build/live-evaluation"))
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument(
        "--with-images",
        action="store_true",
        help="Render gold slides through installed Windows PowerPoint and smoke-test vision.",
    )
    args = parser.parse_args()
    gold = json.loads(args.gold.read_text(encoding="utf-8"))
    docs = fixture(args.output, gold)
    if args.generate_only:
        print("Synthetic gold PPTX files generated: " + str(args.output))
        return 0
    if not args.base_url:
        parser.error("--base-url is required for real-model evaluation")
    tasks = ["translation", "notes"]
    images = {}
    if args.with_images:
        from pawapodiff.render import render

        for side in ("left", "right"):
            images[side] = render(args.output / (side + ".pptx"), args.output / side)
        tasks.append("layout")
    config = HarnessConfig(
        base_url=args.base_url,
        model=args.model,
        model_revision=args.model_revision,
        api_key=os.environ.get("PAWAPO_VLLM_KEY", ""),
        tasks=tasks,
        vision=args.with_images,
    )
    record = make_record(config, docs, {}, {"entries": [], "errors": [], "options": {}})
    worker = Orchestrator(
        record,
        config,
        docs,
        images,
        {},
        {},
        lambda: write_json(args.output / "run.json", record),
        {},
        lambda: False,
    )
    worker.run()
    expected = {(item["page"], item["agent"]) for item in gold["expected"]}
    actual = {
        (i["page"], i["agent"])
        for task in record["tasks"]
        for i in task.get("issues", [])
        if i["status"] == "accepted"
    }
    quality_actual = {item for item in actual if item[1] in ("translation", "notes")}
    unresolved = sum(
        i["status"] == "human"
        for task in record["tasks"]
        for i in task.get("issues", [])
    )
    recall = len(expected & quality_actual) / len(expected) if expected else 1.0
    false_positives = len(quality_actual - expected)
    report = {
        "model": args.model,
        "model_revision": args.model_revision,
        "vllm_version": args.vllm_version,
        "real_model": True,
        "status": record["status"],
        "recall": recall,
        "false_positive_locations": false_positives,
        "human_review_candidates": unresolved,
        "vision_smoke_test": args.with_images,
        "vision_quality_scored": False,
        "passed": record["status"] == "done"
        and recall >= gold["minimum_recall"]
        and false_positives <= gold["maximum_false_positive_locations"]
        and unresolved == 0,
        "scope": "Small synthetic regression set; not a broad accuracy benchmark. Vision checks transport/grounding only.",
    }
    write_json(args.output / "evaluation.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
