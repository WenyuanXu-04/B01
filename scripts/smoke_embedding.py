"""Prepare charts or run a strictly offline, single-device embedding probe."""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import os
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from b01.data.readers import iter_csv_tracks, make_context, read_manifest
from b01.representations.charts import render_track

MODEL_ID = "Qwen/Qwen3-VL-Embedding-2B"
MODEL_REVISION = "9f2f7e710d6d81056aa5c0a4f04764fec6bb7bda"
SCRIPT_SHA256 = "8ffa74a1a6bb759610c57865ea416fd4daf9936cb787520e1112a3e1d547f36a"
TEXTS = ["Aircraft trajectory showing position, altitude and speed over time.",
         "航空器随时间变化的位置、飞行高度和速度。"]


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def prepare(data_root, stage, output, count):
    """Select CSV tracks in source order, without consulting questions."""
    data_root, output = data_root.resolve(), output.resolve()
    if output == data_root or data_root in output.parents:
        raise ValueError("output must not be inside raw data")
    stage_root = data_root / stage
    manifest = read_manifest(stage_root)
    context = make_context(stage, manifest)
    output.mkdir(parents=True, exist_ok=False)
    records = []
    for track in iter_csv_tracks(stage_root, context):
        records.append(render_track(track, output / f"track_{len(records):02d}.png"))
        if len(records) == count:
            break
    if len(records) != count:
        raise ValueError("not enough tracks")
    if manifest != read_manifest(stage_root):
        raise RuntimeError("source changed during preparation")
    result = {"stage": stage, "data_version": context.version, "manifest": manifest,
        "tracks": records, "texts": TEXTS, "selection": "first tracks in CSV order",
        "purpose": "runtime probe; no task answers or accuracy evaluation",
        "raw_manifest_unchanged": True}
    write_json(output / "inputs.json", result)
    return result


class FailOnVisionError(logging.Handler):
    """Prevent the official helper substituting NULL after image errors."""
    def emit(self, record):
        if record.levelno >= logging.ERROR:
            raise RuntimeError(record.getMessage())


def infer(model_dir, output, inputs):
    binding = os.environ.get("CUDA_VISIBLE_DEVICES", "").strip()
    if not binding or "," in binding or binding == "-1":
        raise RuntimeError("set CUDA_VISIBLE_DEVICES to one allocated device")
    expected = json.loads((ROOT / "configs/embedding_model_manifest.json").read_text(encoding="utf-8"))
    if expected["model_id"] != MODEL_ID or expected["hf_revision"] != MODEL_REVISION:
        raise RuntimeError("model manifest differs from audited revision")
    for item in expected["files"]:
        path = (model_dir / item["Path"]).resolve()
        if model_dir not in path.parents:
            raise ValueError("invalid model manifest path")
        h = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                h.update(chunk)
        if path.stat().st_size != item["Size"] or h.hexdigest() != item["Sha256"]:
            raise RuntimeError("model file checksum mismatch: " + item["Path"])
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import numpy as np
    import torch
    if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
        raise RuntimeError("expected exactly one visible CUDA device")
    if not torch.cuda.is_bf16_supported():
        raise RuntimeError("this experiment requires BF16")
    script = model_dir / "scripts/qwen3_vl_embedding.py"
    if hashlib.sha256(script.read_bytes()).hexdigest() != SCRIPT_SHA256:
        raise RuntimeError("implementation differs from audited revision")
    spec = importlib.util.spec_from_file_location("b01_audited_qwen_embedding", script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    guard = FailOnVisionError()
    module.logger.addHandler(guard)
    random.seed(0)
    np.random.seed(0)
    torch.manual_seed(0)
    torch.cuda.reset_peak_memory_stats()
    started = time.perf_counter()
    model = module.Qwen3VLEmbedder(str(model_dir), torch_dtype=torch.bfloat16,
        attn_implementation="sdpa", max_length=2048, max_pixels=640 * 768)
    torch.cuda.synchronize()
    load_seconds = time.perf_counter() - started
    items = [{"image": str((output / x["image"]).resolve())} for x in inputs["tracks"]]
    items += [{"text": text} for text in inputs["texts"]]
    vectors, durations = [], []
    try:
        with torch.inference_mode():
            for item in items:
                torch.cuda.synchronize()
                started = time.perf_counter()
                embedding = model.process([item]).float()
                torch.cuda.synchronize()
                durations.append(time.perf_counter() - started)
                if embedding.shape != (1, 2048) or not torch.isfinite(embedding).all():
                    raise RuntimeError("invalid embedding shape or values")
                vectors.append(embedding.cpu().numpy()[0])
    finally:
        module.logger.removeHandler(guard)
    array = np.stack(vectors)
    norms = np.linalg.norm(array, axis=1)
    if not np.allclose(norms, 1.0, atol=0.02):
        raise RuntimeError("unexpected vector norms")
    similarities = array[len(inputs["tracks"]):] @ array[:len(inputs["tracks"])].T
    np.save(output / "embeddings.npy", array, allow_pickle=False)
    result = {"status": "passed_runtime_only", "model_id": MODEL_ID,
        "model_revision": MODEL_REVISION, "implementation_sha256": SCRIPT_SHA256,
        "loaded_parameters": sum(p.numel() for p in model.model.parameters()),
        "cuda_visible_devices": binding, "device": torch.cuda.get_device_name(0),
        "device_uuid": str(torch.cuda.get_device_properties(0).uuid),
        "total_device_bytes": torch.cuda.get_device_properties(0).total_memory,
        "peak_allocated_bytes": torch.cuda.max_memory_allocated(),
        "peak_reserved_bytes": torch.cuda.max_memory_reserved(),
        "model_load_seconds": load_seconds, "encoding_seconds": durations,
        "embedding_shape": list(array.shape), "norms": norms.tolist(),
        "text_image_cosine_similarity": similarities.tolist(), "seed": 0,
        "batch_size": 1, "max_length": 2048, "max_pixels": 640 * 768,
        "dtype": "bfloat16", "attention": "sdpa", "python": sys.version,
        "torch_cuda": torch.version.cuda,
        "code_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [Path(__file__), ROOT / "src/b01/representations/charts.py",
                      ROOT / "src/b01/data/readers.py", ROOT / "src/b01/data/schemas.py",
                      ROOT / "configs/embedding_model_manifest.json"]},
        "packages": {n: importlib.metadata.version(n) for n in
            ["torch", "torchvision", "transformers", "qwen-vl-utils", "Pillow"]},
        "limitation": "Unlabelled runtime probe, not accuracy or retrieval evaluation."}
    write_json(output / "report.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--stage", choices=["stage1", "stage2"], default="stage1")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, choices=range(1, 4), default=3)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--model-dir", type=Path)
    args = parser.parse_args()
    if not args.prepare_only and args.model_dir is None:
        parser.error("--model-dir is required for inference")
    if not args.prepare_only and not os.environ.get("CUDA_VISIBLE_DEVICES", "").strip():
        parser.error("CUDA_VISIBLE_DEVICES must name an allocated device")
    inputs = prepare(args.data_root, args.stage, args.output, args.count)
    if args.prepare_only:
        print(json.dumps({"status": "prepared_only", "tracks": len(inputs["tracks"]),
                          "output": str(args.output)}, ensure_ascii=False))
        return
    try:
        report = infer(args.model_dir.resolve(), args.output, inputs)
    except Exception as exc:
        write_json(args.output / "failure.json", {"status": "failed", "error": str(exc)})
        raise
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
