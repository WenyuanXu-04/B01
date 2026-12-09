"""Train the shared P31 event encoder on real sparse event shards.

@req REQ-58 Use masked supervision and keep the independent evaluations separate.

V2 projects the scale one-hot vector to 8 features for both window heads. Each
class has two direction logits. Where a direction is annotated, class 1 means
clockwise for turns, upward for staircases, or positive speed change. Class 0
means the opposite or downward approach. Direction CE uses the class and
direction masks. Proxy supervision is opt-in and out-and-back is diagnostic.
Checkpoint selection uses direct-class validation F1. Threshold calibration
requires both positive and negative validation observations for a v2 class.

Human v2 metrics map hold, stepped and oscillate to their corresponding heads.
Monotonicity has an unscored row in v2 and orbit is unannotated in the review.
Human windows keep their original review interval
and use the relevant model scale, so they are a separate cross-scale check.

V3 consumes atom shards with field availability, per-token labels and
independent target masks. Checkpoints and threshold calibration use its own
validation split.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import random
import sys
from time import perf_counter
from typing import NamedTuple

import numpy as np

import p31_event_dataset as dataset
from p31_predicates import atomic_json


HUMAN_REVIEW = dataset.BASE / 'review_results/review_result_A_xwy.jsonl'
P26 = dataset.BASE / 'p26_external/cases_p26.json'
TENSOR_KEYS = ('x', 'y', 'label_mask', 'point_y', 'bounds', 'boundary_mask', 'direction', 'direction_mask')
V2_TENSOR_KEYS = ('x', 'y', 'label_mask', 'direction', 'direction_mask', 'scale')
V3_INPUT_KEYS = ('x', 'scale', 'field_mask')
V3_TARGET_KEYS = ('y', 'label_mask', 'point_y', 'point_label_mask', 'boundary', 'boundary_mask',
                  'geometry', 'geometry_mask', 'direction', 'direction_mask')
V3_TENSOR_KEYS = (*V3_INPUT_KEYS, *V3_TARGET_KEYS, 'window_s')
V3_DIRECTIONS = ('climb', 'descent', 'accel', 'decel', 'turn', 'orbit')
V3_GEOMETRY_SCALE = (1000., 1000., 1., 1., 1., 180., 180.)
SCALES = tuple(dataset.SCALE_CLASSES)
V2_DIRECTIONS = ('orbit', 'fly_around', 'staircase', 'acceleration', 'deceleration', 'approach')
HUMAN_V2_LABELS = ('hold', 'monotonic', 'stepped', 'oscillate', 'orbit')
HUMAN_V2_HEADS = {'hold': ('altitude_hold', 'mid'), 'stepped': ('staircase', 'long'),
                  'oscillate': ('fluctuation', 'mid')}
THRESHOLD_GRID = range(20, 81, 5)


class AtomOutputs(NamedTuple):
    window: object
    points: object
    boundary: object
    geometry: object
    direction: object


def stride_reduce(arrays, steps):
    if steps == dataset.STEPS:
        return arrays
    x, point_y = arrays['x'], arrays['point_y']
    reduced_x = np.zeros((len(x), x.shape[1], steps), dtype=x.dtype)
    reduced_y = np.zeros((len(x), point_y.shape[1], steps), dtype=point_y.dtype)
    for i, length in enumerate((x[:, 7] == 1).sum(axis=1)):
        indices = np.linspace(0, length - 1, steps, dtype=int) if length > steps else np.arange(length)
        reduced_x[i, :, :len(indices)] = x[i][:, indices]
        reduced_y[i, :, :len(indices)] = point_y[i][:, indices]
    return {**arrays, 'x': reduced_x, 'point_y': reduced_y}


def read_v2_shard(shard, source, count):
    """Validate and translate the v2 shard fields used by the training heads."""
    arrays = {key: shard['classes' if key == 'y' else key] for key in V2_TENSOR_KEYS}
    scales, size, proxy = (shard[key] for key in ('scale', 'window_s', 'proxy'))
    nclasses = len(dataset.CLASSES_V2)
    if (arrays['x'].shape != (count, dataset.CHANNELS, dataset.STEPS) or arrays['x'].dtype != np.float32
            or scales.shape != (count,) or size.shape != (count,)
            or any(array.shape != (count, nclasses) for array in
                   (arrays['y'], arrays['label_mask'], arrays['direction'], arrays['direction_mask'], proxy))):
        raise ValueError(f'Invalid v2 tensor shapes or observation dtype in {source}')
    scale_id = np.full(count, -1, dtype=np.int64)
    for i, scale in enumerate(SCALES):
        selected = scales == scale
        scale_id[selected] = i
        if np.any(size[selected] != dataset.SCALE_WINDOWS[scale]['window_s']):
            raise ValueError(f'Window length differs from {scale} scale in {source}')
    if np.any(scale_id < 0):
        raise ValueError(f'Unknown observation scale in {source}')
    applicable = np.array([[label in dataset.SCALE_CLASSES[scale] for label in dataset.CLASSES_V2] for scale in SCALES])
    proxy_class = np.array([label in dataset.PROXIES_V2 for label in dataset.CLASSES_V2])
    directional = np.array([label in V2_DIRECTIONS for label in dataset.CLASSES_V2])
    y, mask, direction, direction_mask = (arrays[key] for key in ('y', 'label_mask', 'direction', 'direction_mask'))
    if (any(not np.isin(array, (0, 1)).all() for array in (y, mask, direction_mask))
            or np.any(mask > applicable[scale_id]) or not np.array_equal(proxy, y * proxy_class)
            or not np.isin(direction, (-1, 0, 1)).all() or not np.array_equal(direction_mask, direction >= 0)
            or np.any(direction_mask > y * directional)):
        raise ValueError(f'Invalid v2 class, scale, proxy or direction masks in {source}')
    return {**arrays, 'scale': scale_id, 'y': y.astype(np.uint8, copy=False), 'label_mask': mask.astype(bool),
            'direction': direction.astype(np.int8, copy=False), 'direction_mask': direction_mask.astype(bool)}


def read_v3_shard(shard, source, count):
    """Read the v3 contract without reducing the token axis used by boundary targets."""
    layout = dataset.v3_layout()
    arrays = {}
    for key in V3_TENSOR_KEYS:
        name = 'y_atom' if key == 'y' else key
        shape, dtype = layout[name]
        value = shard[name]
        if value.shape != (count, *shape) or value.dtype != np.dtype(dtype):
            raise ValueError(f'Invalid v3 tensor {name} in {source}: {value.shape} {value.dtype}')
        arrays[key] = value
    scale_ids = np.full(count, -1, np.int64)
    for i, scale in enumerate(SCALES):
        selected = arrays['scale'] == scale
        if np.any(arrays['window_s'][selected] != dataset.SCALE_WINDOWS[scale]['window_s']):
            raise ValueError(f'Window length differs from {scale} scale in {source}')
        scale_ids[selected] = i
    if np.any(scale_ids < 0):
        raise ValueError(f'Unknown v3 observation scale in {source}')
    arrays['scale'] = scale_ids
    raw_binary = ('y', 'label_mask', 'point_y', 'point_label_mask', 'boundary', 'boundary_mask',
                  'field_mask', 'geometry_mask', 'direction_mask')
    if any(np.any(arrays[key] > 1) for key in raw_binary):
        raise ValueError(f'Non-binary v3 target or mask in {source}')
    for key in ('label_mask', 'point_label_mask', 'boundary_mask', 'field_mask', 'geometry_mask', 'direction_mask'):
        arrays[key] = arrays[key].astype(bool, copy=False)
    y, label_mask = arrays['y'], arrays['label_mask']
    field_mask = arrays['field_mask']
    points, point_mask = arrays['point_y'], arrays['point_label_mask']
    boundary, boundary_mask = arrays['boundary'], arrays['boundary_mask']
    geometry, geometry_mask = arrays['geometry'], arrays['geometry_mask']
    direction, direction_mask = arrays['direction'], arrays['direction_mask']
    x = arrays['x']
    actual = x[:, 7, :] == 1
    applicable = np.array([[atom in dataset.V3_SCALES[scale] for atom in dataset.ATOMS] for scale in SCALES])[scale_ids]
    geometric = np.array([atom in ('turn', 'orbit') for atom in dataset.ATOMS])
    directional = np.array([atom in V3_DIRECTIONS for atom in dataset.ATOMS])
    if (np.any(field_mask & ~actual[:, None, :]) or np.any(label_mask & ~applicable)
            or np.any(point_mask & ~(applicable[:, :, None] & actual[:, None, :]))
            or np.any(points > point_mask) or not np.array_equal(y.astype(bool), points.any(axis=2))
            or np.any(boundary > boundary_mask) or np.any(boundary_mask & ~point_mask[:, :, None, :])
            or not np.isfinite(geometry).all() or np.any(geometry_mask.any(axis=2) > y * geometric)
            or not np.isin(direction, (-1, 0, 1)).all() or not np.array_equal(direction_mask, direction >= 0)
            or np.any(direction_mask > y * directional)):
        raise ValueError(f'Invalid v3 field, point, boundary, geometry or direction masks in {source}')
    times = x[:, 0, :]
    if np.any((times[actual] < 0) | (times[actual] > 1)) or np.any(np.diff(times, axis=1)[actual[:, 1:]] <= 0):
        raise ValueError(f'Invalid sparse v3 token times in {source}')
    return arrays


def load_dataset(path, steps, smoke, *, allow_partial=False):
    meta = dataset.read_json(path / 'dataset_stats.json')
    schema = meta['schema']
    atoms = schema == dataset.VERSION_V3
    multiscale = schema in (dataset.VERSION_V2, dataset.VERSION_V3)
    if not multiscale and schema != dataset.VERSION:
        raise ValueError(f'Unsupported dataset schema: {meta["schema"]}')
    profile = dataset.PROFILE_V3 if atoms else dataset.PROFILE_V2 if multiscale else dataset.PROFILE_V1
    if meta.get('profile', profile) != profile:
        raise ValueError(f'Dataset profile differs from its schema: {meta["profile"]}')
    if atoms:
        if (steps != dataset.STEPS or tuple(meta['class_order']) != dataset.ATOMS
                or tuple(meta['field_order']) != dataset.FIELDS_V3 or tuple(meta['geometry_order']) != dataset.GEOMETRY_V3):
            raise ValueError('V3 requires --steps 64 and the canonical atom, field and geometry orders')
    elif multiscale and (steps != dataset.STEPS or tuple(meta['class_order']) != dataset.CLASSES_V2):
        raise ValueError('V2 requires --steps 64 and the canonical 12-class order')
    partial = not meta['gates_passed']
    if partial and not allow_partial:
        raise ValueError(f'Dataset gates failed: {meta.get("failures", [])}')
    if smoke != (meta['mode'] == 'smoke'):
        raise ValueError('The training mode must match the recorded dataset mode')
    days = tuple(sorted(meta['dates']))
    if atoms and not smoke:
        if len(days) < 3 or meta['date_split'] != dataset.v3_date_split(days):
            raise ValueError('V3 date partition differs from the dataset split policy')
    elif multiscale and not smoke:
        if (len(days) < 3 and not set(days) <= set(dataset.scan.DAYS)) or meta['date_split'] != dataset.v2_date_split(days):
            raise ValueError('V2 date partition differs from the dataset split policy')
    if not multiscale and not smoke and not partial:
        if days != dataset.scan.DAYS or meta['total_samples'] < dataset.MIN_TOTAL:
            raise ValueError('Full training requires a complete six-day dataset above the sample gate')
        if any(meta['classes'][label]['positives'] < dataset.MIN_POSITIVE for label in dataset.CLASSES):
            raise ValueError('Full training requires enough positives for each class')
    processed, groups = {}, {}
    channels = meta.get('channels')
    keys = V3_TENSOR_KEYS if atoms else V2_TENSOR_KEYS if multiscale else TENSOR_KEYS
    widths = (12,) if atoms else (dataset.LEGACY_CHANNELS, dataset.CHANNELS)
    for day, part in sorted(meta['dates'].items()):
        source = path / part['filename']
        if dataset.digest(source) != part['sha256']:
            raise ValueError(f'Shard SHA-256 mismatch: {source}')
        with np.load(source, allow_pickle=False) as shard:
            split = shard['split']
            if atoms:
                arrays = read_v3_shard(shard, source, len(split))
            elif multiscale:
                arrays = read_v2_shard(shard, source, len(split))
            else:
                arrays = {key: shard[key] for key in keys}
            for aircraft, leg, name in zip(shard['aircraft_id'], shard['leg_id'], split, strict=True):
                expected = (dataset.split_v2(day, aircraft, smoke, meta['date_split']) if multiscale
                            else dataset.split_for(day, aircraft, smoke))
                if name != expected or (multiscale and not leg.startswith(day + '/')):
                    raise ValueError(f'Date/aircraft split mismatch in {source}')
                for key in (('aircraft', aircraft), ('leg', leg)):
                    if groups.setdefault(key, name) != name:
                        raise ValueError(f'{key[0]} crosses splits in {source}')
        x = arrays['x']
        if (x.ndim != 3 or x.shape[0] != len(split) or x.shape[2] != dataset.STEPS
                or x.shape[1] not in widths):
            raise ValueError(f'Unsupported sparse observation shape {x.shape} in {source}')
        if channels is None:
            channels = x.shape[1]
        if channels != x.shape[1]:
            raise ValueError(f'Expected {channels} observation channels, found {x.shape[1]} in {source}')
        length = x[:, 7, :].sum(axis=1)
        if (not np.isfinite(x).all()
                or not np.array_equal(x[:, 7, :], np.arange(dataset.STEPS) < length[:, None])
                or (length < dataset.MIN_POINTS).any() or (arrays['y'] > arrays['label_mask']).any()):
            raise ValueError(f'Invalid sparse observations or masks in {source}')
        for name in np.unique(split):
            selected = {key: array[split == name] for key, array in arrays.items()}
            processed.setdefault(name, []).append(stride_reduce(selected, steps))
    result = {name: {key: np.concatenate([part[key] for part in pieces]) for key in keys}
              for name, pieces in processed.items()}
    if {name: len(part['x']) for name, part in result.items()} != meta['split_counts']:
        raise ValueError('Dataset partition counts differ from the metadata')
    missing = {'train', 'validation'} - result.keys()
    if missing:
        raise ValueError(f'Dataset lacks required partitions: {", ".join(sorted(missing))}')
    if partial:
        failures = '; '.join(meta.get('failures', [])) or 'no failure details recorded'
        print(f'Warning: --allow-partial accepted a dataset with failed gates: {failures}', file=sys.stderr, flush=True)
    return meta, result


def model_class(*, multiscale=False, atoms=False):
    import torch
    from torch import nn
    from torch.nn import functional as f
    from torch.nn.utils.rnn import pack_padded_sequence, pad_packed_sequence

    class EventEncoder(nn.Module):
        def __init__(self, hidden, channels):
            super().__init__()
            if atoms and channels != 12:
                raise ValueError('V3 requires 12 observation channels')
            stem_channels = channels + len(dataset.FIELDS_V3) if atoms else channels
            self.conv = nn.Sequential(nn.Conv1d(stem_channels, hidden, 5, padding=2), nn.GELU(),
                                      nn.Conv1d(hidden, hidden, 5, padding=2), nn.GELU())
            self.gru = nn.GRU(hidden, hidden, batch_first=True, bidirectional=True)
            if atoms:
                n = len(dataset.ATOMS)
                self.scale = nn.Linear(len(SCALES), 8, bias=False)
                self.window = nn.Linear(2 * hidden + 8, n)
                self.points = nn.Linear(2 * hidden + 8, n)
                self.boundary = nn.Linear(2 * hidden + 8, 2 * n)
                self.geometry = nn.Linear(2 * hidden + 8, n * len(dataset.GEOMETRY_V3))
                self.direction = nn.Linear(2 * hidden + 8, 2 * n)
            elif multiscale:
                self.scale = nn.Linear(len(SCALES), 8, bias=False)
                self.window = nn.Linear(2 * hidden + 8, len(dataset.CLASSES_V2))
                self.direction = nn.Linear(2 * hidden + 8, 2 * len(dataset.CLASSES_V2))
            else:
                self.points = nn.Linear(2 * hidden, len(dataset.CLASSES))
                self.window = nn.Linear(2 * hidden, len(dataset.CLASSES))
                self.direction = nn.Linear(2 * hidden, len(dataset.DIRECTIONS))
                self.bounds = nn.Linear(2 * hidden, 2 * len(dataset.CLASSES))

        def forward(self, x, scale=None, field_mask=None):
            actual = x[:, 7, :] > 0
            length = actual.sum(dim=1).clamp_min(1)
            if atoms:
                if scale is None or field_mask is None or field_mask.shape != (len(x), len(dataset.FIELDS_V3), x.shape[-1]):
                    raise ValueError('V3 requires a scale and eight field-mask channels per input')
                observed = actual[:, None, :]
                fields = field_mask.bool() & observed
                channel_mask = torch.cat((observed, fields[:, [0, 0, 1, 2, 3, 3]], observed,
                                          fields[:, [5, 6, 7, 4]]), dim=1)
                x = torch.cat((x.masked_fill(~channel_mask, 0.), fields.to(dtype=x.dtype)), dim=1)
            features = self.conv(x).transpose(1, 2) * actual.unsqueeze(-1)
            packed = pack_padded_sequence(features, length.cpu(), batch_first=True, enforce_sorted=False)
            sequence, _ = self.gru(packed)
            sequence, _ = pad_packed_sequence(sequence, batch_first=True, total_length=x.shape[-1])
            pooled = (sequence * actual.unsqueeze(-1)).sum(dim=1) / length[:, None]
            if atoms:
                n, steps = len(dataset.ATOMS), x.shape[-1]
                codes = f.one_hot(scale, num_classes=len(SCALES)).to(dtype=pooled.dtype)
                scale_features = self.scale(codes)
                window_context = torch.cat((pooled, scale_features), dim=1)
                point_context = torch.cat((sequence, scale_features[:, None, :].expand(-1, steps, -1)), dim=2)
                return AtomOutputs(
                    self.window(window_context),
                    self.points(point_context).transpose(1, 2),
                    self.boundary(point_context).transpose(1, 2).reshape(len(x), n, 2, steps),
                    self.geometry(window_context).reshape(len(x), n, len(dataset.GEOMETRY_V3)),
                    self.direction(window_context).reshape(len(x), n, 2),
                )
            if multiscale:
                codes = f.one_hot(scale, num_classes=len(SCALES)).to(dtype=pooled.dtype)
                features = torch.cat((pooled, self.scale(codes)), dim=1)
                return self.window(features), self.direction(features).reshape(len(x), len(dataset.CLASSES_V2), 2)
            return (self.window(pooled), self.points(sequence).transpose(1, 2), self.direction(pooled),
                    torch.sigmoid(self.bounds(pooled).reshape(len(x), len(dataset.CLASSES), 2)))

    return EventEncoder


def loss_for(output, batch, weights, class_weights=None):
    from torch.nn import functional as f

    window, points, direction, bounds = output
    x, y, label_mask, point_y, target_bounds, boundary_mask, target_direction, direction_mask = batch

    def masked(loss, mask):
        return (loss * mask).sum() / mask.sum().clamp_min(1)

    window_mask = label_mask
    point_mask = label_mask[:, :, None] * x[:, 7:8, :]
    if class_weights is not None:
        window_mask = window_mask * class_weights
        point_mask = point_mask * class_weights[None, :, None]
    window_loss = masked(f.binary_cross_entropy_with_logits(window, y.float(), pos_weight=weights, reduction='none'), window_mask)
    point_loss = masked(f.binary_cross_entropy_with_logits(points, point_y.float(), pos_weight=weights[None, :, None], reduction='none'), point_mask)
    direction_loss = masked(f.binary_cross_entropy_with_logits(direction, target_direction.clamp_min(0).float(), reduction='none'), direction_mask)
    boundary_loss = masked(f.smooth_l1_loss(bounds, target_bounds, reduction='none'), boundary_mask)
    return (window_loss + point_loss) / 2 + .5 * (boundary_loss + direction_loss)


def v2_supervision(arrays, include_proxy):
    enabled = np.array([label not in dataset.DIAGNOSTIC_V2 and (include_proxy or label not in dataset.PROXIES_V2)
                        for label in dataset.CLASSES_V2])
    return {**arrays, 'label_mask': arrays['label_mask'] & enabled,
            'direction_mask': arrays['direction_mask'] & enabled}


def loss_for_v2(output, batch, weights, class_weights=None):
    """Use masked window BCE and per-class two-way direction CE."""
    from torch.nn import functional as f

    window, direction = output
    _, y, label_mask, target, direction_mask, _ = batch
    if class_weights is not None:
        label_mask = label_mask * class_weights
    window_loss = f.binary_cross_entropy_with_logits(window, y.float(), pos_weight=weights, reduction='none')
    direction_loss = f.cross_entropy(direction.transpose(1, 2), target.long().clamp_min(0), reduction='none')
    window_mean = (window_loss * label_mask).sum() / label_mask.sum().clamp_min(1)
    direction_mean = (direction_loss * direction_mask).sum() / direction_mask.sum().clamp_min(1)
    return window_mean + .5 * direction_mean


def loss_for_v3(output, batch, weights, class_weights=None):
    """Normalize each task by the number of its own observed targets."""
    from torch.nn import functional as f

    (_, _, _, y, label_mask, points, point_mask, boundary, boundary_mask,
     geometry, geometry_mask, direction, direction_mask) = batch

    def masked(loss, mask):
        return (loss * mask).sum() / mask.sum().clamp_min(1)

    if class_weights is not None:
        label_mask = label_mask * class_weights
        point_mask = point_mask * class_weights[None, :, None]
    window_loss = masked(f.binary_cross_entropy_with_logits(output.window, y.float(), pos_weight=weights,
                                                             reduction='none'), label_mask)
    point_loss = masked(f.binary_cross_entropy_with_logits(output.points, points.float(), pos_weight=weights[:, None],
                                                            reduction='none'), point_mask)
    boundary_loss = masked(f.binary_cross_entropy_with_logits(output.boundary, boundary.float(), reduction='none'),
                           boundary_mask)
    geometry_loss = masked(f.l1_loss(output.geometry, geometry / output.geometry.new_tensor(V3_GEOMETRY_SCALE),
                                     reduction='none'), geometry_mask)
    direction_loss = masked(f.cross_entropy(output.direction.transpose(1, 2), direction.long().clamp_min(0),
                                            reduction='none'), direction_mask)
    return window_loss + point_loss + .5 * (boundary_loss + geometry_loss + direction_loss)


def score_class(prediction, truth, mask):
    prediction, truth = prediction[mask].astype(bool), truth[mask].astype(bool)
    tp = int(np.count_nonzero(prediction & truth))
    fp = int(np.count_nonzero(prediction & ~truth))
    fn = int(np.count_nonzero(~prediction & truth))
    return dict(precision=tp / (tp + fp) if tp + fp else 0., recall=tp / (tp + fn) if tp + fn else None,
                f1=2 * tp / (2 * tp + fp + fn) if tp + fn else None, positives=tp + fn,
                true_positive=tp, false_positive=fp, false_negative=fn, observed=len(truth))


def macro(rows):
    values = [row['f1'] for row in rows if row['f1'] is not None]
    return sum(values) / len(values) if values else None


def binary(pred_hold, true_hold, known):
    rows = {'hold': score_class(pred_hold, true_hold, known), 'change': score_class(~pred_hold, ~true_hold, known)}
    return dict(classes=rows, macro_f1=macro(rows.values()),
                accuracy=float((pred_hold[known] == true_hold[known]).mean()) if known.any() else None,
                evaluated=int(known.sum()))


def metrics(predictions, y, mask):
    rows = {label: score_class(predictions[:, i], y[:, i], mask[:, i].astype(bool))
            for i, label in enumerate(dataset.CLASSES)}
    known = mask[:, 0].astype(bool) & y[:, :len(dataset.HEIGHT)].any(axis=1)
    return dict(classes=rows, macro_f1=macro(rows.values()),
                hold_vs_change=binary(predictions[:, 0], y[:, 0].astype(bool), known))


def v2_metrics(predictions, arrays, include_proxy, directions=None):
    rows = {}
    for i, label in enumerate(dataset.CLASSES_V2):
        known = arrays['label_mask'][:, i].astype(bool)
        role = ('diagnostic' if label in dataset.DIAGNOSTIC_V2 else
                'proxy' if label in dataset.PROXIES_V2 else 'direct')
        trained = role == 'direct' or (role == 'proxy' and include_proxy)
        score = score_class(predictions[:, i], arrays['y'][:, i], known)
        if not trained:
            # Keep test support visible for disabled heads without scoring their random logits.
            for field in ('precision', 'recall', 'f1', 'true_positive', 'false_positive', 'false_negative'):
                score[field] = None
        if directions is not None and label in V2_DIRECTIONS:
            supported = arrays['direction_mask'][:, i].astype(bool)
            score['direction'] = dict(observed=int(supported.sum()),
                                      accuracy=float((directions[supported, i].argmax(axis=1)
                                                      == arrays['direction'][supported, i]).mean())
                                      if trained and supported.any() else None)
        rows[label] = dict(score, role=role, enabled=trained)
    return dict(classes=rows, macro_f1=macro(row for row in rows.values() if row['role'] == 'direct'))


def boundary_match_error(predicted, target):
    """Match the smaller sorted set in order, minimizing absolute error."""
    if len(predicted) > len(target):
        predicted, target = target, predicted
    costs = np.zeros(len(target) + 1)
    for time in predicted:
        costs = np.minimum.accumulate(np.r_[np.inf, costs[:-1] + np.abs(target - time)])
    return float(costs[-1]), len(predicted)


def v3_boundary_metrics(logits, boundary, mask, times_s):
    """Match positive tokens one to one and report timing plus unmatched counts."""
    n = len(dataset.ATOMS)
    counts = np.zeros((n, 2, 3), np.int64)
    errors = np.zeros((n, 2))
    active = (logits >= 0.) & mask
    targets = boundary.astype(bool) & mask
    for sample, atom, side in np.argwhere((active | targets).any(axis=-1)):
        actual = times_s[sample, targets[sample, atom, side]]
        predicted = times_s[sample, active[sample, atom, side]]
        error, matched = boundary_match_error(predicted, actual)
        counts[atom, side] += len(actual), len(predicted), matched
        errors[atom, side] += error

    def report(totals, error):
        truth, predictions, matched = map(int, totals)
        return dict(mae_s=float(error / matched) if matched else None, targets=truth, predictions=predictions,
                    matched=matched, unmatched_targets=truth - matched, unmatched_predictions=predictions - matched)

    return dict(overall=report(counts.sum(axis=(0, 1)), errors.sum()),
                classes={atom: {label: report(counts[i, side], errors[i, side])
                                for side, label in enumerate(('start', 'end'))}
                         for i, atom in enumerate(dataset.ATOMS)})


def v3_geometry_metrics(predicted, target, mask):
    error = predicted.astype(np.float64) * np.asarray(V3_GEOMETRY_SCALE) - target

    def summarize(values):
        return dict(mae=float(np.mean(values)) if len(values) else None, observed=int(len(values)))

    def report(difference, known):
        center = difference[..., :2][known[..., :2].all(axis=-1)]
        with np.errstate(over='ignore'):
            radius_error = np.abs(np.expm1(difference[..., 2][known[..., 2]]))
        if not np.isfinite(radius_error).all():
            raise ValueError('Non-finite radius relative error in v3 evaluation')
        return dict(center_km=summarize(np.linalg.norm(center, axis=-1) / 1000.),
                    radius_relative=summarize(radius_error),
                    sweep_deg=summarize(np.abs(difference[..., 5][known[..., 5]])),
                    turn_angle_deg=summarize(np.abs(difference[..., 6][known[..., 6]])))

    return dict(overall=report(error, mask),
                classes={atom: report(error[:, i], mask[:, i])
                         for i, atom in enumerate(dataset.ATOMS) if atom in ('turn', 'orbit')})


def v3_metrics(output, arrays, thresholds):
    decision = output.window >= threshold_logits(thresholds)
    windows, points, directions = {}, {}, {}
    for i, atom in enumerate(dataset.ATOMS):
        windows[atom] = score_class(decision[:, i], arrays['y'][:, i], arrays['label_mask'][:, i])
        points[atom] = score_class(output.points[:, i] >= 0., arrays['point_y'][:, i], arrays['point_label_mask'][:, i])
        if atom in V3_DIRECTIONS:
            known = arrays['direction_mask'][:, i]
            estimated = output.direction[known, i].argmax(axis=1)
            directions[atom] = dict(observed=int(known.sum()),
                                    accuracy=float((estimated == arrays['direction'][known, i]).mean()) if known.any() else None)
    times_s = arrays['x'][:, 0, :].astype(np.float64) * arrays['window_s'][:, None]
    return dict(classes=windows, macro_f1=macro(windows.values()), point_classes=points, point_macro_f1=macro(points.values()),
                boundary=v3_boundary_metrics(output.boundary, arrays['boundary'], arrays['boundary_mask'], times_s),
                geometry=v3_geometry_metrics(output.geometry, arrays['geometry'], arrays['geometry_mask']),
                direction=directions)


def predict(torch, model, data, device, batch_size, *, scale=None, with_direction=False):
    model.eval()
    logits, directions = [], []
    with torch.inference_mode():
        for i in range(0, len(data), batch_size):
            selection = slice(i, i + batch_size)
            x = torch.from_numpy(data[selection]).to(device)
            output = model(x) if scale is None else model(x, torch.from_numpy(scale[selection]).to(device))
            logits.append(output[0].cpu().numpy())
            if with_direction:
                directions.append(output[1].cpu().numpy())
    result = np.concatenate(logits)
    return (result, np.concatenate(directions)) if with_direction else result


def predict_v3(torch, model, arrays, device, batch_size):
    model.eval()
    chunks = [[] for _ in AtomOutputs._fields]
    with torch.inference_mode():
        for i in range(0, len(arrays['x']), batch_size):
            selection = slice(i, i + batch_size)
            inputs = [torch.from_numpy(arrays[key][selection]).to(device) for key in V3_INPUT_KEYS]
            for collected, tensor in zip(chunks, model(*inputs), strict=True):
                collected.append(tensor.cpu().numpy())
    result = AtomOutputs(*(np.concatenate(parts) for parts in chunks))
    if not all(np.isfinite(values).all() for values in result):
        raise ValueError('Non-finite outputs in v3 evaluation')
    return result


def threshold_logits(thresholds):
    return np.log(thresholds) - np.log1p(-thresholds)


def select_thresholds(logits, y, mask, *, require_negatives=False):
    logits = logits.astype(np.float64, copy=False)
    thresholds = np.full(y.shape[1], .5)
    for i in range(y.shape[1]):
        known = mask[:, i].astype(bool)
        if not y[known, i].any() or (require_negatives and y[known, i].all()):
            continue
        best = max(THRESHOLD_GRID, key=lambda percent: (
            score_class(logits[:, i] >= threshold_logits(percent / 100), y[:, i], known)['f1'],
            -abs(percent - 50), percent,
        ))
        thresholds[i] = best / 100
    return thresholds


def threshold_metrics(logits, y, mask, thresholds):
    return metrics(logits >= 0, y, mask), metrics(logits >= threshold_logits(thresholds), y, mask)


def training_weights(y, mask, class_weight):
    positive = np.count_nonzero(y * mask, axis=0)
    negative = np.count_nonzero((1 - y) * mask, axis=0)
    pos_weights = np.clip(negative / np.maximum(positive, 1), 1, 20)
    class_weights = np.ones(y.shape[1])
    represented = positive > 0
    if class_weight == 'balanced' and represented.any():
        inverse_frequency = (positive[represented] + negative[represented]) / positive[represented]
        class_weights[represented] = inverse_frequency / inverse_frequency.mean()
    return pos_weights, class_weights


def test_case_ids(path, dates, *, multiscale=False):
    ids = []
    for _, part in sorted(dates.items()):
        with np.load(path / part['filename'], allow_pickle=False) as shard:
            selected = shard['split'] == 'test'
            if selected.any():
                legs = shard['leg_id'][selected]
                starts = shard['window_start_s'][selected]
                if multiscale:
                    ids.extend(f'{leg}@{start:.6f}/{scale}' for leg, start, scale in zip(
                        legs, starts, shard['scale'][selected], strict=True))
                else:
                    ids.extend(f'{leg}@{start:.6f}' for leg, start in zip(legs, starts, strict=True))
    return ids


def prediction_rows(case_ids, logits, y, mask, thresholds, *, classes=dataset.CLASSES):
    probabilities = np.exp(-np.logaddexp(0., -logits.astype(np.float64)))
    return [dict(case_id=case_id,
                 truth={label: bool(truth) if known else None
                        for label, truth, known in zip(classes, row, observed, strict=True)},
                 probabilities=dict(zip(classes, scores.tolist(), strict=True)),
                 thresholds=thresholds)
            for case_id, row, observed, scores in zip(case_ids, y, mask, probabilities, strict=True)]


def human_examples(cases_path, reviews_path, baseline_path, seed, steps, *, channels=dataset.CHANNELS):
    cases = dataset.read_json(cases_path)
    with reviews_path.open(encoding='utf-8-sig') as stream:
        reviews = [json.loads(line) for line in stream if line.strip()]
    p26 = dataset.read_json(baseline_path)['cases']
    wanted = {case['case_id'] for case in cases}
    if len(cases) != 120 or len(wanted) != 120 or any(
        len(rows) != 120 or {row['case_id'] for row in rows} != wanted for rows in (reviews, p26)
    ):
        raise ValueError('Human cases, reviews, and p26 must match all 120 IDs')
    truth = {row['case_id']: row['label'] for row in reviews}
    baseline = {row['case_id']: row['p26_label5'] for row in p26}
    x, y, mask, base, resampled = [], [], [], [], {}
    for row in cases:
        case_id = row['case_id']
        start, end = row['judge_start_s'], row['judge_end_s']
        label = truth[case_id]
        if label not in (*dataset.HEIGHT, 'unknown') or baseline[case_id] not in (*dataset.HEIGHT, 'unknown'):
            raise ValueError(f'{case_id}: invalid five-class label')
        points = {}
        for name in ('points', 'context_before_s', 'context_after_s'):
            for point in row[name]:
                if start <= point[0] <= end:
                    points.setdefault(point[0], point)
        if len(points) < dataset.MIN_POINTS:
            raise ValueError(f'{case_id}: fewer than {dataset.MIN_POINTS} judge-window observations')
        ordered = [points[t] for t in sorted(points)]
        rng = random.Random(f'{seed}/human/{case_id}')
        kept = dataset.sample_points(ordered, rng)
        if len(kept) < dataset.MIN_POINTS:
            for attempt in range(2, 65):
                kept = dataset.sample_points(ordered, rng)
                if len(kept) >= dataset.MIN_POINTS:
                    resampled[case_id] = attempt
                    break
        if len(kept) < dataset.MIN_POINTS:
            raise ValueError(f'{case_id}: sparsification never retained {dataset.MIN_POINTS} judge-window points')
        x.append(dataset.encode_points(kept, start)[:channels])
        y.append([name == label for name in dataset.CLASSES])
        mask.append([label != 'unknown'] * len(dataset.HEIGHT) + [False, False])
        base.append([name == baseline[case_id] for name in dataset.CLASSES])
    inputs = stride_reduce(dict(x=np.asarray(x), point_y=np.zeros((len(x), len(dataset.CLASSES), dataset.STEPS), dtype=np.uint8)), steps)['x']
    return inputs, np.asarray(y), np.asarray(mask), np.asarray(base), resampled


def human_v2_inputs(x):
    """Adapt the same review observations to the nominal clock of each evaluated head."""
    inputs = {}
    for _, scale in HUMAN_V2_HEADS.values():
        if scale in inputs:
            continue
        features = x.copy()
        features[:, 0] *= dataset.TIME_SCALE_S / dataset.SCALE_WINDOWS[scale]['window_s']
        inputs[scale] = features, np.full(len(x), SCALES.index(scale), dtype=np.int64)
    return inputs


def human_v2_metrics(predictions, truth, mask, *, baseline=False):
    rows = {}
    for label in HUMAN_V2_LABELS:
        i = dataset.CLASSES.index(label)
        if label in predictions:
            rows[label] = score_class(predictions[label], truth[:, i], mask[:, i])
            rows[label]['model_class'] = label if baseline else HUMAN_V2_HEADS[label][0]
        else:
            rows[label] = dict(precision=None, recall=None, f1=None, observed=int(mask[:, i].sum()),
                               positives=int((truth[:, i] & mask[:, i]).sum()) if mask[:, i].any() else None,
                               status=('outside_paired_scope' if baseline else 'no_v2_head')
                               if label == 'monotonic' else 'unannotated')
    known = mask[:, 0] & truth[:, :len(dataset.HEIGHT)].any(axis=1)
    return dict(classes=rows, macro_f1=macro(rows.values()), hold_vs_change=binary(predictions['hold'], truth[:, 0], known))


def evaluate_human_v2(args, torch, model, device, x, y, mask, p26, thresholds):
    inputs = human_v2_inputs(x)
    by_scale = {scale: predict(torch, model, features, device, args.batch_size, scale=codes)
                for scale, (features, codes) in inputs.items()}
    indexes = {label: dataset.CLASSES_V2.index(head) for label, (head, _) in HUMAN_V2_HEADS.items()}
    logits = {label: by_scale[scale][:, indexes[label]] for label, (_, scale) in HUMAN_V2_HEADS.items()}
    limits = {label: float(thresholds[i]) for label, i in indexes.items()}
    before = human_v2_metrics({label: value >= 0 for label, value in logits.items()}, y, mask)
    after = human_v2_metrics({label: value >= threshold_logits(limits[label]) for label, value in logits.items()}, y, mask)
    baseline = human_v2_metrics({label: p26[:, dataset.CLASSES.index(label)] for label in logits}, y, mask, baseline=True)
    rows = []
    if args.save_preds:
        case_ids = [row['case_id'] for row in dataset.read_json(args.human_cases)]
        labels = tuple(logits)
        columns = [dataset.CLASSES.index(label) for label in labels]
        rows = prediction_rows(case_ids, np.column_stack(list(logits.values())), y[:, columns], mask[:, columns],
                               dict(limits, monotonic=None, orbit=None), classes=labels)
        for prediction, truth, known in zip(rows, y, mask, strict=True):
            for label in ('monotonic', 'orbit'):
                i = dataset.CLASSES.index(label)
                prediction['truth'][label] = bool(truth[i]) if known[i] else None
                prediction['probabilities'][label] = None
    return before, after, baseline, rows


def device_record(torch, requested, expected_uuid):
    if requested == 'cpu':
        return torch.device('cpu'), {'type': 'cpu'}
    if not torch.cuda.is_available():
        raise RuntimeError('CUDA is unavailable in this Python environment')
    visible = os.environ.get('CUDA_VISIBLE_DEVICES', '')
    if not visible or ',' in visible or torch.cuda.device_count() != 1:
        raise RuntimeError('Use the single GPU visibility granted by gpu claim')
    device = torch.device('cuda:0')
    props = torch.cuda.get_device_properties(device)
    uuid = str(getattr(props, 'uuid', '') or (visible if visible.startswith('GPU-') else ''))
    if not uuid:
        raise RuntimeError('Cannot verify the claimed GPU UUID')
    if expected_uuid and uuid.removeprefix('GPU-').lower() != expected_uuid.removeprefix('GPU-').lower():
        raise RuntimeError(f'Visible GPU UUID differs from the granted device: {uuid}')
    return device, dict(type='cuda', name=props.name, uuid=uuid, visible_devices=visible,
                        total_memory_bytes=props.total_memory)


def train(args, torch, meta, splits):
    from torch.utils.data import DataLoader, TensorDataset

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False
    device, info = device_record(torch, args.device, args.gpu_uuid)
    if device.type == 'cpu':
        torch.set_num_threads(min(4, os.cpu_count() or 1))
    else:
        torch.cuda.reset_peak_memory_stats(device)

    atoms = meta['schema'] == dataset.VERSION_V3
    multiscale = meta['schema'] in (dataset.VERSION_V2, dataset.VERSION_V3)
    profile = dataset.PROFILE_V3 if atoms else dataset.PROFILE_V2 if multiscale else dataset.PROFILE_V1
    classes = dataset.ATOMS if atoms else dataset.CLASSES_V2 if multiscale else dataset.CLASSES
    key_order = (*V3_INPUT_KEYS, *V3_TARGET_KEYS) if atoms else V2_TENSOR_KEYS if multiscale else TENSOR_KEYS
    training, valid = splits['train'], splits['validation']
    if multiscale and not atoms:
        training = v2_supervision(training, args.include_proxy)
    channels = training['x'].shape[1]
    pos_weights, per_class = training_weights(training['y'], training['label_mask'], args.class_weight)
    weights = torch.tensor(pos_weights, dtype=torch.float32, device=device)
    class_weights = torch.tensor(per_class, dtype=torch.float32, device=device) if args.class_weight == 'balanced' else None
    loader = DataLoader(TensorDataset(*(torch.from_numpy(training[key]) for key in key_order)),
                        batch_size=args.batch_size, shuffle=True, generator=torch.Generator().manual_seed(args.seed))
    model = model_class(multiscale=multiscale, atoms=atoms)(args.hidden, channels).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr)
    suffix = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out = args.data / f'run_{suffix}'
    out.mkdir()
    checkpoint = out / 'model.pt'
    history, best = [], -1.0
    started = perf_counter()
    thresholds = np.full(len(classes), .5)
    scale_counts = ({name: {scale: int(np.count_nonzero(part['scale'] == i)) for i, scale in enumerate(SCALES)}
                     for name, part in splits.items()} if multiscale else None)
    summary = dict(status='running', schema=meta['schema'], profile=profile, class_order=classes, scale_counts=scale_counts,
                   include_proxy=args.include_proxy, dataset_sha256=dataset.digest(args.data / 'dataset_stats.json'),
                   dataset_gates_passed=meta['gates_passed'], failures=meta.get('failures', []),
                   trainer_sha256=dataset.digest(Path(__file__)), seed=args.seed, device=info,
                   torch_version=torch.__version__, cuda_version=torch.version.cuda,
                   params=dict(channels=channels, steps=args.steps, hidden=args.hidden, epochs=args.epochs,
                               batch_size=args.batch_size, lr=args.lr),
                   training_samples=len(training['x']), history=history, checkpoint='model.pt',
                   train_positive_weights=weights.tolist(), class_weight=args.class_weight,
                   train_class_weights=dict(zip(classes, per_class.tolist(), strict=True)),
                   threshold_sweep=args.threshold_sweep,
                   thresholds=dict(zip(classes, thresholds.tolist(), strict=True)))
    if multiscale:
        summary['scale_order'] = SCALES
        summary['scale_embedding_dim'] = 8
        summary['train_positives'] = dict(zip(classes, (training['y'] * training['label_mask']).sum(axis=0).tolist(), strict=True))
    if atoms:
        summary.update(field_order=dataset.FIELDS_V3, geometry_order=dataset.GEOMETRY_V3,
                       geometry_loss_scale=V3_GEOMETRY_SCALE, human_evaluation='not_applicable',
                       loss_weights=dict(window=1., points=1., boundary=.5, geometry=.5, direction=.5),
                       head_shapes=dict(window=[len(classes)], points=[len(classes), args.steps],
                                        boundary=[len(classes), 2, args.steps], geometry=[len(classes), len(dataset.GEOMETRY_V3)],
                                        direction=[len(classes), 2]))
        print(f'V3 train={len(training["x"])} validation={len(valid["x"])} '
              f'heads={summary["head_shapes"]}', flush=True)
    else:
        summary.update(hold_vs_change_before={}, hold_vs_change_after={})
    try:
        for epoch in range(1, args.epochs + 1):
            epoch_started = perf_counter()
            model.train()
            loss_sum = samples = 0
            for data in loader:
                batch = tuple(item.to(device) for item in data)
                optimizer.zero_grad(set_to_none=True)
                if atoms:
                    loss = loss_for_v3(model(*batch[:len(V3_INPUT_KEYS)]), batch, weights, class_weights)
                elif multiscale:
                    loss = loss_for_v2(model(batch[0], batch[-1]), batch, weights, class_weights)
                else:
                    loss = loss_for(model(batch[0]), batch, weights, class_weights)
                if not torch.isfinite(loss).item():
                    raise RuntimeError(f'Non-finite loss in epoch {epoch}')
                loss.backward()
                optimizer.step()
                loss_sum += loss.item() * len(batch[0])
                samples += len(batch[0])
            if atoms:
                validation = v3_metrics(predict_v3(torch, model, valid, device, args.batch_size), valid, thresholds)
            else:
                valid_logits = predict(torch, model, valid['x'], device, args.batch_size, scale=valid.get('scale'))
                validation = (v2_metrics(valid_logits >= 0, valid, args.include_proxy) if multiscale
                              else metrics(valid_logits >= 0, valid['y'], valid['label_mask']))
            score = validation['macro_f1']
            if score is None:
                raise RuntimeError('No labeled positives in the validation partition')
            if score > best:
                best = score
                summary['best_epoch'] = epoch
                torch.save(model.state_dict(), checkpoint)
            row = dict(epoch=epoch, loss=loss_sum / samples, validation=validation, elapsed_seconds=round(perf_counter() - epoch_started, 3))
            history.append(row)
            print(f'Epoch {epoch}: loss={row["loss"]:.5f}, validation macro F1={score:.4f}, {row["elapsed_seconds"]} s', flush=True)
            atomic_json(out / 'summary.json', summary)

        model.load_state_dict(torch.load(checkpoint, map_location=device, weights_only=True))
        if atoms:
            best_valid = predict_v3(torch, model, valid, device, args.batch_size)
            if args.threshold_sweep:
                thresholds = select_thresholds(best_valid.window, valid['y'], valid['label_mask'], require_negatives=True)
                summary['thresholds'] = dict(zip(classes, thresholds.tolist(), strict=True))
            summary['validation'] = v3_metrics(best_valid, valid, thresholds)
        elif args.threshold_sweep:
            valid_logits = predict(torch, model, valid['x'], device, args.batch_size, scale=valid.get('scale'))
            valid_supervision = v2_supervision(valid, args.include_proxy) if multiscale else valid
            thresholds = select_thresholds(valid_logits, valid['y'], valid_supervision['label_mask'],
                                           require_negatives=multiscale)
            summary['thresholds'] = dict(zip(classes, thresholds.tolist(), strict=True))
        if args.save_preds:
            summary['predictions'] = {}
        if 'test' in splits:
            test = splits['test']
            if atoms:
                output = predict_v3(torch, model, test, device, args.batch_size)
                test_logits = output.window
                before = v3_metrics(output, test, np.full(len(classes), .5))
                after = v3_metrics(output, test, thresholds) if args.threshold_sweep else before
            elif multiscale:
                test_logits, test_directions = predict(torch, model, test['x'], device, args.batch_size,
                                                        scale=test['scale'], with_direction=True)
                before = v2_metrics(test_logits >= 0, test, args.include_proxy, test_directions)
                after = v2_metrics(test_logits >= threshold_logits(thresholds), test, args.include_proxy, test_directions)
            else:
                test_logits = predict(torch, model, test['x'], device, args.batch_size)
                before, after = threshold_metrics(test_logits, test['y'], test['label_mask'], thresholds)
                summary['hold_vs_change_before']['test'] = before['hold_vs_change']
                summary['hold_vs_change_after']['test'] = after['hold_vs_change']
            summary.update(test_before=before, test=after)
            if args.save_preds:
                summary['predictions']['test'] = prediction_rows(
                    test_case_ids(args.data, meta['dates'], multiscale=multiscale), test_logits, test['y'],
                    test['label_mask'], summary['thresholds'], classes=classes)
        if atoms:
            summary['status'] = 'complete'
        else:
            x, y, mask, p26, resampled = human_examples(
                args.human_cases, args.human_reviews, args.p26, meta['seed'], args.steps, channels=channels)
            if multiscale:
                before, model_metrics, p26_metrics, human_predictions = evaluate_human_v2(
                    args, torch, model, device, x, y, mask, p26, thresholds)
                if args.save_preds:
                    summary['predictions']['human'] = human_predictions
            else:
                human_logits = predict(torch, model, x, device, args.batch_size)
                before, model_metrics = threshold_metrics(human_logits, y, mask, thresholds)
                p26_metrics = metrics(p26, y, mask)
                if args.save_preds:
                    case_ids = [row['case_id'] for row in dataset.read_json(args.human_cases)]
                    summary['predictions']['human'] = prediction_rows(case_ids, human_logits, y, mask, summary['thresholds'])
            summary['hold_vs_change_before']['human'] = before['hold_vs_change']
            summary['hold_vs_change_after']['human'] = model_metrics['hold_vs_change']
            delta = model_metrics['hold_vs_change']['macro_f1'] - p26_metrics['hold_vs_change']['macro_f1']
            summary['human'] = dict(cases=len(x), sparsification_attempts_when_retried=resampled,
                                    model_before=before, model=model_metrics, p26=p26_metrics,
                                    sources_sha256={p.name: dataset.digest(p) for p in (args.human_cases, args.human_reviews, args.p26)},
                                    hold_vs_change_macro_f1_delta=delta)
            if multiscale:
                summary['human']['scale_by_head'] = {label: scale for label, (_, scale) in HUMAN_V2_HEADS.items()}
                summary['human']['interval_scope'] = 'human judge window encoded at each head scale'
            summary['status'] = 'stopped_no_gain' if not multiscale and not args.smoke and delta <= 0 else 'complete'
        summary['checkpoint_sha256'] = dataset.digest(checkpoint)
    except (OSError, ValueError, RuntimeError) as error:
        summary.update(status='failed', error=f'{type(error).__name__}: {error}')
        raise
    finally:
        summary['elapsed_seconds'] = round(perf_counter() - started, 3)
        summary['peak_gpu_allocated_bytes'] = torch.cuda.max_memory_allocated(device) if device.type == 'cuda' else None
        summary['peak_gpu_reserved_bytes'] = torch.cuda.max_memory_reserved(device) if device.type == 'cuda' else None
        atomic_json(out / 'summary.json', summary)
        print(f'Run summary: {out / "summary.json"}', flush=True)
    return 1 if summary['status'] == 'stopped_no_gain' else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=dataset.OUTPUT)
    parser.add_argument('--epochs', type=int, default=24)
    parser.add_argument('--device', choices=('cpu', 'cuda'), required=True)
    parser.add_argument('--gpu-uuid', help='verify the GPU from the lease')
    parser.add_argument('--steps', type=int, choices=(32, 64), default=64)
    parser.add_argument('--hidden', type=int, default=64)
    parser.add_argument('--batch-size', type=int, default=64)
    parser.add_argument('--lr', type=float, default=1e-3)
    parser.add_argument('--seed', type=int, default=dataset.SEED)
    parser.add_argument('--smoke', action='store_true', help='fit the real single-day smoke artifact on CPU')
    parser.add_argument('--allow-partial', action='store_true', help='accept failed dataset gates while retaining shard and split checks')
    parser.add_argument('--threshold-sweep', action='store_true', help='select per-class thresholds on validation F1')
    parser.add_argument('--include-proxy', action='store_true', help='include v2 fly-around and approach proxies in training loss')
    parser.add_argument('--class-weight', choices=('none', 'balanced'), default='none',
                        help='class-wide weighting on top of the existing positive BCE weights')
    parser.add_argument('--save-preds', action='store_true', help='include test and human probabilities in summary.json')
    parser.add_argument('--human-cases', type=Path, default=dataset.HUMAN_CASES)
    parser.add_argument('--human-reviews', type=Path, default=HUMAN_REVIEW)
    parser.add_argument('--p26', type=Path, default=P26)
    args = parser.parse_args()
    if min(args.epochs, args.batch_size, args.hidden) <= 0 or not math.isfinite(args.lr) or args.lr <= 0:
        parser.error('epochs, batch size, hidden size, and learning rate must be positive')
    if args.smoke and args.device != 'cpu':
        parser.error('--smoke uses the CPU')
    try:
        meta, splits = load_dataset(args.data, args.steps, args.smoke, allow_partial=args.allow_partial)
        if args.include_proxy and meta['schema'] != dataset.VERSION_V2:
            raise ValueError('--include-proxy requires a v2_12class dataset')
        import torch
        return train(args, torch, meta, splits)
    except (OSError, ValueError, KeyError, ImportError, RuntimeError) as error:
        parser.exit(1, f'Event training failed: {type(error).__name__}: {error}\n')


if __name__ == '__main__':
    sys.exit(main())
