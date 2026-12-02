"""Run the bounded stage2 chat audit using frozen P2 evidence (@req REQ-51, REQ-52)."""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
from random import Random
from statistics import mean, median
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_questions, make_context, read_manifest
from b01.models.llm_client import ChatClient, LLMConfig, ModelRequestError
from b01.tasks.task1 import _code_hash
from b01.tasks.task1_digest import build_assertion_digest, build_digest

SEED = 20261202
# Within each question type, deliberately include cases with and without a unique zero.
QUOTAS = {"segment": (5, 5), "region_rule": (3, 2), "region_event": (10, 5)}


def select_questions(rows):
    rng = Random(SEED)
    groups = []
    for kind, quotas in QUOTAS.items():
        selected = []
        for unique, count in zip((True, False), quotas, strict=True):
            pool = sorted(row["sample_id"] for row in rows
                          if row["kind"] == kind and row["unique_zero"] is unique)
            selected.extend(rng.sample(pool, count))
        rng.shuffle(selected)
        groups.append(selected)
    return [sample for block in zip_longest(*groups) for sample in block if sample is not None]


def unique_choice(row):
    zero = [item["option"] for item in row["options"]
            if all(fact["status"] != "contradicted" for fact in item["assertions"])]
    if (len(zero) == 1) != row["unique_zero"] or len(zero) != row["zero_contradictions"]:
        raise ValueError(f"inconsistent P2 zero-contradiction record for {row['sample_id']}")
    return zero[0] if len(zero) == 1 else None


def count_contradictions(row, choice):
    option = next(item for item in row["options"] if item["option"] == choice)
    return sum(fact["status"] == "contradicted" for fact in option["assertions"])


def save(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")


def run_item(client, item, row):
    started = monotonic()
    try:
        decision = asdict(client.complete(item["digest"]))
    except ModelRequestError as error:
        decision = {"error": error.diagnostic()}
    else:
        decision["selected_contradictions"] = count_contradictions(row, decision["choice"])
    return {key: item[key] for key in ("sample_id", "kind", "p2_unique_zero", "prompt_sha256")} | {
        **decision, "seconds": round(monotonic() - started, 4)}


def summarize(rows):
    complete = [row for row in rows if "choice" in row]
    comparable = [row for row in rows if row["p2_unique_zero"] is not None]
    metered = [usage for row in rows if (usage := row.get("usage") or row.get("error", {}).get("usage"))]
    contradicted = sum(row["selected_contradictions"] > 0 for row in complete)
    return {
        "attempted": len(rows), "format_valid": len(complete), "p2_comparable": len(comparable),
        "first_pass_valid": sum(row["attempts"] == 1 for row in complete),
        "selected_with_contradictions": contradicted,
        "selected_contradiction_rate": round(contradicted / len(complete), 6) if complete else None,
        "p2_agree": sum(row.get("choice") == row["p2_unique_zero"] for row in comparable),
        "mean_seconds": round(mean(row["seconds"] for row in rows), 4) if rows else None,
        "metered": len(metered),
        "tokens": {key: {"sum": sum(values), "mean": round(mean(values), 2),
                         "median": median(values), "max": max(values)}
                   for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                   if (values := [usage[key] for usage in metered])},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--p2-output", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--reference-results", type=Path, help="P3 results.json for the same 30 questions")
    parser.add_argument("--assertion-digest", action="store_true", help="give the model per-option evidence")
    args = parser.parse_args()
    source, baseline, output = (path.resolve() for path in (args.input_dir, args.p2_output, args.output_dir))
    if any(output.is_relative_to(path) or path.is_relative_to(output) for path in (source, baseline)):
        parser.error("output must be disjoint from input and P2 evidence")

    assertions = (baseline / "phase_assertions.jsonl").read_bytes()
    p2_run = json.loads((baseline / "run_phase.json").read_text(encoding="utf-8"))
    source_manifest = read_manifest(source)
    context = make_context("stage2", source_manifest)
    if source_manifest != p2_run["source_manifest"] or context.version != p2_run["dataset"]:
        raise ValueError("P2 evidence belongs to another stage2 release")
    rows = [json.loads(line) for line in assertions.splitlines()]
    by_id = {row["sample_id"]: row for row in rows}
    questions = {q.identifier: q for kind in ("segment", "region") for q in iter_questions(source, context, kind)}
    if len(rows) != 200 or len(by_id) != 200 or by_id.keys() != questions.keys():
        raise ValueError("P2 and the release must have identical 200-question coverage")
    if any(q.has_answer_field for q in questions.values()):
        raise ValueError("stage2 audit expects unlabeled questions")

    samples = select_questions(rows)
    reference = None
    if args.reference_results is not None:
        ref_bytes = args.reference_results.read_bytes()
        prior = json.loads(ref_bytes)
        if [row["sample_id"] for row in prior] != samples or any(
                row.get("choice") not in ("A", "B", "C", "D") for row in prior):
            raise ValueError("reference results must contain choices for exactly the same 30 ordered questions")
        reference = {"sha256": sha256(ref_bytes).hexdigest(), "questions": len(prior),
                     "selected_with_contradictions": sum(
                         count_contradictions(by_id[row["sample_id"]], row["choice"]) > 0 for row in prior)}

    items = []
    for sample in samples:
        digest = (build_assertion_digest(questions[sample], by_id[sample]) if args.assertion_digest
                  else build_digest(questions[sample]))
        items.append({"sample_id": sample, "kind": by_id[sample]["kind"],
                      "p2_unique_zero": unique_choice(by_id[sample]), "digest": digest.text,
                      "estimated_input_tokens": digest.estimated_input_tokens,
                      "prompt_sha256": sha256(digest.text.encode("utf-8")).hexdigest()})
    if source_manifest != read_manifest(source):
        raise ValueError("stage2 release changed while assembling prompts")

    config = LLMConfig.from_env(concurrency=4, max_attempts=2 if args.assertion_digest else 1)
    client = ChatClient(config)
    output.mkdir(parents=True)
    save(output / "prompts.json", items)
    def run_prompt(item):
        return run_item(client, item, by_id[item["sample_id"]])

    started = monotonic()
    with ThreadPoolExecutor(max_workers=config.concurrency) as pool:
        pilot = list(pool.map(run_prompt, items[:config.concurrency]))
        save(output / "pilot.json", pilot)
        results = pilot
        if any("choice" in row or row["error"]["category"] == "invalid_response" for row in pilot):
            results += list(pool.map(run_prompt, items[config.concurrency:]))
    save(output / "results.json", results)
    report = {
        "model": config.model, "dataset": context.version, "seed": SEED, "quotas": QUOTAS,
        "digest": "option_assertions" if args.assertion_digest else "flat", "reference": reference,
        "question_code_sha256": _code_hash(), "audit_code_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "p2_sha256": sha256(assertions).hexdigest(), "endpoint_sha256": sha256(config.endpoint.encode()).hexdigest(),
        "chat": client.stats(), "max_attempts": config.max_attempts, "wall_seconds": round(monotonic() - started, 4),
        "planned": len(items), "overall": summarize(results),
        "by_kind": {kind: summarize([row for row in results if row["kind"] == kind]) for kind in QUOTAS},
    }
    save(output / "summary.json", report)
    print(json.dumps(report))
    return int(len(results) != len(items) or any("error" in row for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
