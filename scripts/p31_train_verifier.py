"""P31 verifier training: score a trajectory window against a description.

The task-1 bottleneck is choosing between options that the rule layer cannot refute.
This model learns ``f(window, description) -> score`` on (sparse window, dense label)
pairs produced by ``p31_label_factory.py`` and shaped as 4-choice items by
``p31_build_benchmark.py``.

Design notes
------------
* A window is resampled to a fixed 64 steps in time order; channels are metric and
  normalised per window, so the model never sees raw competition ids or dates.
* A description is a small set of categorical attributes (phase sequence, altitude
  band, trend, speed band, closed-loop), which is exactly the information the task-1
  option parser extracts from Chinese options. Keeping the interface categorical makes
  the later integration a mapping problem, not a text-modelling problem.
* Training is listwise: softmax over the four options of an item, cross-entropy on the
  constructed answer. Accuracy therefore has a 25% chance baseline by construction.
* Splits are by source day and by aircraft, never by random row, to avoid the same
  flight leaking into validation.

Runs on a GPU host (torch). Usage:

    python p31_train_verifier.py \
        --train outputs/p31_20261207/benchmark_20261201.jsonl \
        --val outputs/p31_20261207/benchmark_20261203.jsonl \
        --epochs 20 --out-dir outputs/p31_train/run1
"""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

PHASES = ("ground", "climb", "level", "descent", "other")
PHASE_INDEX = {name: i for i, name in enumerate(PHASES)}
ALT_BUCKETS = 6
GS_BUCKETS = 6
TRENDS = ("climb", "descend", "level")
TREND_INDEX = {name: i for i, name in enumerate(TRENDS)}
STEPS = 64


def load_items(paths: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in paths:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.strip():
                items.append(json.loads(line))
    return items


def split_by_aircraft(items: list[dict[str, Any]], seed: int, val_fraction: float = 0.2):
    """Hold out whole aircraft, so no flight appears in both splits."""
    aircraft = sorted({str(item.get("item_id", "")).split("_")[0] for item in items})
    rng = random.Random(seed)
    rng.shuffle(aircraft)
    cut = max(1, int(len(aircraft) * val_fraction))
    val_ids = set(aircraft[:cut])
    train = [it for it in items if str(it.get("item_id", "")).split("_")[0] not in val_ids]
    val = [it for it in items if str(it.get("item_id", "")).split("_")[0] in val_ids]
    return train, val


def window_tensor(points: list[list[float]]) -> np.ndarray:
    """[N,6] raw points (t,lat,lon,alt_m,gs_ms,trk) -> [8, STEPS] normalised channels."""
    arr = np.array([p for p in points if p[0] is not None], dtype=np.float64)
    if arr.shape[0] < 2:
        arr = np.repeat(arr[:1], 2, axis=0) if arr.shape[0] else np.zeros((2, 6))
    t = arr[:, 0]
    t = t - t[0]
    span = max(t[-1], 1e-6)
    grid = np.linspace(0.0, span, STEPS)

    def interp(values: np.ndarray) -> np.ndarray:
        good = ~np.isnan(values)
        if good.sum() < 2:
            return np.zeros(STEPS)
        return np.interp(grid, t[good], values[good])

    lat = interp(arr[:, 1])
    lon = interp(arr[:, 2])
    alt = interp(arr[:, 3])
    gs = interp(arr[:, 4])
    trk = interp(arr[:, 5])

    lat0, lon0 = lat[0], lon[0]
    dlat_km = (lat - lat0) * 111.32
    dlon_km = (lon - lon0) * 111.32 * math.cos(math.radians(lat0))
    alt_km = alt / 1000.0
    gs_n = gs / 100.0
    trk_rad = np.radians(trk)
    dt_norm = grid / span

    channels = np.stack(
        [dt_norm, dlat_km / 50.0, dlon_km / 50.0, alt_km / 10.0, gs_n, np.sin(trk_rad), np.cos(trk_rad), np.ones(STEPS)],
        axis=0,
    )
    return channels.astype(np.float32)


def option_tensor(option: dict[str, Any]) -> dict[str, torch.Tensor]:
    phases = [PHASE_INDEX.get(p, PHASE_INDEX["other"]) for p in option.get("phase_sequence", [])]
    multi = np.zeros(len(PHASES), dtype=np.float32)
    for index in phases:
        multi[index] = 1.0
    return {
        "phase_multi": torch.from_numpy(multi),
        "alt_bucket": torch.tensor([int(option.get("alt_bucket", 0))], dtype=torch.long),
        "trend": torch.tensor([TREND_INDEX.get(option.get("trend", "level"), 2)], dtype=torch.long),
        "gs_bucket": torch.tensor([int(option.get("gs_bucket", 0))], dtype=torch.long),
        "closed_loop": torch.tensor([1.0 if option.get("closed_loop") else 0.0], dtype=torch.float32),
    }


class WindowEncoder(nn.Module):
    def __init__(self, hidden: int = 64, gru: int = 96) -> None:
        super().__init__()
        self.conv = nn.Sequential(
            nn.Conv1d(8, hidden, kernel_size=5, padding=2),
            nn.GELU(),
            nn.Conv1d(hidden, hidden, kernel_size=5, padding=2),
            nn.GELU(),
        )
        self.gru = nn.GRU(hidden, gru, batch_first=True, bidirectional=True)
        self.attn = nn.Linear(2 * gru, 1)
        self.out = nn.Linear(2 * gru, 128)

    def forward(self, x: torch.Tensor) -> torch.Tensor:  # x: [B, 8, T]
        h = self.conv(x).transpose(1, 2)
        h, _ = self.gru(h)
        w = torch.softmax(self.attn(h).squeeze(-1), dim=1).unsqueeze(-1)
        pooled = (h * w).sum(dim=1)
        return self.out(pooled)


class OptionEncoder(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.phase = nn.Linear(len(PHASES), 32)
        self.alt = nn.Embedding(ALT_BUCKETS, 16)
        self.trend = nn.Embedding(len(TRENDS), 16)
        self.gs = nn.Embedding(GS_BUCKETS, 16)
        self.loop = nn.Linear(1, 8)
        self.out = nn.Sequential(nn.Linear(88, 128), nn.GELU(), nn.Linear(128, 128))

    def forward(self, batch: dict[str, torch.Tensor]) -> torch.Tensor:
        parts = [
            self.phase(batch["phase_multi"]),
            self.alt(batch["alt_bucket"]).squeeze(1),
            self.trend(batch["trend"]).squeeze(1),
            self.gs(batch["gs_bucket"]).squeeze(1),
            self.loop(batch["closed_loop"]),
        ]
        return self.out(torch.cat(parts, dim=-1))


def collate(items: list[dict[str, Any]], device: torch.device):
    windows = torch.from_numpy(np.stack([window_tensor(it["sparse_view"]) for it in items])).to(device)
    n_options = len(items[0]["options"])
    per_attr: dict[str, list[Any]] = {k: [] for k in ("phase_multi", "alt_bucket", "trend", "gs_bucket", "closed_loop")}
    for item in items:
        tensors = [option_tensor(option) for option in item["options"]]
        for key in per_attr:
            per_attr[key].append(torch.stack([t[key] for t in tensors]))
    batch = {key: torch.cat(values, dim=0).to(device) for key, values in per_attr.items()}
    answers = torch.tensor([item["answer_index"] for item in items], dtype=torch.long, device=device)
    return windows, batch, answers, n_options


@torch.no_grad()
def evaluate(model, items, device, batch_size=16) -> dict[str, float]:
    model["window"].eval()
    model["option"].eval()
    correct = 0
    total = 0
    for start in range(0, len(items), batch_size):
        chunk = items[start:start + batch_size]
        windows, batch, answers, n_options = collate(chunk, device)
        w = model["window"](windows)
        o = model["option"](batch).view(len(chunk), n_options, -1)
        scores = torch.einsum("bd,bod->bo", w, o)
        pred = scores.argmax(dim=1)
        correct += int((pred == answers).sum())
        total += len(chunk)
    return {"accuracy": correct / max(1, total), "items": total}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--train", action="append", required=True)
    parser.add_argument("--val", action="append", default=None)
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--max-items", type=int, default=0)
    args = parser.parse_args()

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    train_items = load_items(args.train)
    if args.max_items:
        train_items = train_items[: args.max_items]
    if args.val:
        val_items = load_items(args.val)
        # Leak fix: never train on an aircraft that appears in the validation file.
        val_aircraft = {str(it.get("item_id", "")).split("_")[0] for it in val_items}
        before = len(train_items)
        train_items = [
            it for it in train_items
            if str(it.get("item_id", "")).split("_")[0] not in val_aircraft
        ]
        print(f"[split] dropped {before - len(train_items)} train items sharing val aircraft", flush=True)
    else:
        train_items, val_items = split_by_aircraft(train_items, args.seed, 0.2)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    model = {"window": WindowEncoder().to(device), "option": OptionEncoder().to(device)}
    params = list(model["window"].parameters()) + list(model["option"].parameters())
    optimizer = torch.optim.AdamW(params, lr=args.lr, weight_decay=1e-4)

    history = []
    best = -1.0
    t0 = time.time()
    for epoch in range(1, args.epochs + 1):
        model["window"].train()
        model["option"].train()
        random.shuffle(train_items)
        total_loss = 0.0
        batches = 0
        for start in range(0, len(train_items), args.batch_size):
            chunk = train_items[start:start + args.batch_size]
            if len(chunk) < 2:
                continue
            windows, batch, answers, n_options = collate(chunk, device)
            w = model["window"](windows)
            o = model["option"](batch).view(len(chunk), n_options, -1)
            scores = torch.einsum("bd,bod->bo", w, o) * 10.0
            loss = F.cross_entropy(scores, answers)
            optimizer.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(params, 1.0)
            optimizer.step()
            total_loss += float(loss.detach())
            batches += 1
        metrics = evaluate(model, val_items, device) if val_items else {"accuracy": float("nan"), "items": 0}
        record = {
            "epoch": epoch,
            "train_loss": round(total_loss / max(1, batches), 4),
            "val_accuracy": round(metrics["accuracy"], 4),
            "val_items": metrics["items"],
            "elapsed_s": round(time.time() - t0, 1),
        }
        history.append(record)
        print(json.dumps(record), flush=True)
        if metrics["accuracy"] > best:
            best = metrics["accuracy"]
            torch.save(
                {"window": model["window"].state_dict(), "option": model["option"].state_dict()},
                out_dir / "best.pt",
            )

    summary = {
        "evidence": "P31 verifier training run",
        "device": str(device),
        "train_items": len(train_items),
        "val_items": len(val_items),
        "epochs": args.epochs,
        "best_val_accuracy": round(best, 4),
        "chance_baseline": 0.25,
        "gate": {"rule": "best_val_accuracy >= 0.50", "passed": best >= 0.50},
        "history": history,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2)[:1200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
