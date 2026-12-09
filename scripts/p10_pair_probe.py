"""Blind 4B fact-card probe on twenty still-tied P9 questions (@req REQ-51)."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from hashlib import sha256
from pathlib import Path
from random import Random
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_questions, make_context, read_manifest
from b01.models.llm_client import ChatClient, LLMConfig, ModelRequestError
from b01.tasks.task1 import _write_atomic
from b01.tasks.task1_digest import _assertion_value, build_digest
from p10_task1 import read_jsonl

SEED = 20261203


def has_complete_sequence(facts):
    sequences = [fact for fact in facts if fact["kind"] == "phase_sequence"]
    return bool(sequences) and all(fact["status"] == "supported" for fact in sequences)


def select_pairs(summary, evidence):
    rng = Random(SEED)
    references, blind = [], []
    for row in summary["p9_105"]["rows"]:
        if len(row["after"]) < 2:
            continue
        sample = row["sample_id"]
        facts = {option["option"]: option["assertions"] for option in evidence[sample]["options"]}
        supported = [letter for letter in row["after"] if has_complete_sequence(facts[letter])]
        other = [letter for letter in row["after"] if letter not in supported]
        if len(supported) == 1 and other:
            reference = supported[0]
            references.append((sample, [reference, rng.choice(other)], reference))
        else:
            blind.append((sample, rng.sample(row["after"], 2), None))
    rng.shuffle(references)
    rng.shuffle(blind)
    chosen = (references + blind)[:20]
    rng.shuffle(chosen)
    for _, options, _ in chosen:
        rng.shuffle(options)
    return chosen


def _window_text(span):
    return f'{span["start"]:.1f}–{span["end"]:.1f}'


def facts_card(question, evidence, original):
    common = build_digest(question)
    facts = {row["option"]: row["assertions"] for row in evidence["options"]}
    options = dict(common.options)
    relevant = {label for key in original for item in facts[key]
                for label in ((item.get("label"),) + tuple(l for g in item.get("phase_groups", ()) for l in g))
                if label}
    rows = [common.stem, "只比较两张卡，必须二选一。对照公共观测及时间先后。阶段候选有重叠时按区间解释；"
            "未检出不能当作反证。choice 只能是 A 或 B，理由请引用一个 F 编号。"]
    for display, letter in zip("AB", original, strict=True):
        rows.append(f"{display} 卡描述：{options[letter]}")
        presented = set()
        for fact in facts[letter]:
            if fact["kind"] in ("phase", "phase_sequence", "unresolved_clause"):
                continue
            claim = _assertion_value(fact["claim"])
            observed = fact.get("actual")
            if observed is None:
                observed = fact.get("observed", fact.get("observed_brackets"))
            if observed is not None:
                rendered = f"{display} 卡 · {claim} · 观测 {_assertion_value(observed)}"
                if rendered not in presented:
                    rows.append(f"F{len(rows)-1} {rendered[:220]}")
                    presented.add(rendered)
    rows.append("两卡共用的阶段候选（相对秒；按时间排序，可能有重叠）")
    for label, items in evidence["timeline"].items():
        if relevant and label not in relevant:
            continue
        choices = sorted(items, key=lambda item: (-item["confidence"],
                         item["span"]["start"] - item["span"]["end"], item["span"]["start"]))[:6]
        choices.sort(key=lambda item: item["span"]["start"])
        for item in choices:
            rows.append(f'F{len(rows)-1} {item["phase"]} {_window_text(item["span"])} 秒，置信 {item["confidence"]:.2f}')
    rows.append("两卡共用的数值及区域观测")
    for item in common.observations[:16]:
        rows.append(f"F{len(rows)-1} {item[:230]}")
    return "\n".join(rows)


def run(client, case):
    try:
        decision = client.complete(case["prompt"], ("A", "B"))
    except ModelRequestError as error:
        return {**case, "error": error.diagnostic()}
    seen = set(re.findall(r"(?m)^F\d+\b", case["prompt"]))
    cited = re.findall(r"F\d+", decision.reason)
    letter = case["display_mapping"][decision.choice]
    return {**case, "decision": asdict(decision), "original_choice": letter,
            "reference_agreement": letter == case["reference"] if case["reference"] else None,
            "reason_cites_existing_fact": bool(cited) and set(cited) <= seen}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--phase-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    summary = json.loads((args.phase_dir / "task1_summary.json").read_text(encoding="utf-8"))
    source = args.phase_dir / "phase_assertions.jsonl"
    if sha256(source.read_bytes()).hexdigest() != summary["phase_assertions_sha256"]:
        raise ValueError("P10 metrics and phase evidence disagree")
    evidence = read_jsonl(source, "sample_id")
    context = make_context("stage2", read_manifest(args.input_dir))
    if context.version != summary["dataset"]:
        raise ValueError("require the P10 dataset")
    questions = {q.identifier: q for kind in ("segment", "region")
                 for q in iter_questions(args.input_dir, context, kind)}
    cases = [{"sample_id": sample, "display_mapping": dict(zip("AB", pair, strict=True)),
              "reference": reference, "prompt": facts_card(questions[sample], evidence[sample], pair)}
             for sample, pair, reference in select_pairs(summary, evidence)]
    if len(cases) != 20 or any(questions[row["sample_id"]].has_answer_field for row in cases):
        raise ValueError("expected twenty residual unlabeled test cases")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    config = LLMConfig.from_env(max_attempts=2, concurrency=4)
    if config.model.rsplit("/", 1)[-1] != "Qwen3-4B-AWQ":
        raise ValueError("this experiment uses Qwen3-4B-AWQ only")
    client = ChatClient(config)
    with ThreadPoolExecutor(max_workers=config.concurrency) as pool:
        results = list(pool.map(lambda case: run(client, case), cases))
    metrics = {"model": config.model, "seed": SEED, "total": len(results),
               "valid": sum("decision" in item for item in results),
               "local_reference_available": sum(item["reference"] is not None for item in results),
               "local_reference_scored": sum(item.get("reference_agreement") is not None for item in results),
               "local_reference_agreement": sum(item.get("reference_agreement") is True for item in results),
               "reasons_citing_existing_fact": sum(item.get("reason_cites_existing_fact", False) for item in results),
               "reference_display_letters": Counter(label for row in results for label, original in row["display_mapping"].items()
                                                    if row["reference"] == original),
               "display_choices": Counter(item["decision"]["choice"] for item in results if "decision" in item),
               "chat": client.stats()}
    _write_atomic(args.output, (json.dumps({"metrics": metrics, "rows": results}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print(json.dumps(metrics, ensure_ascii=False))


if __name__ == "__main__":
    main()
