"""Evidence-bearing P2 timeline built over the frozen detector (@req REQ-50)."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass
from itertools import pairwise
from typing import Iterable

from .events import PHASE_NAMES, SHAPES, detect_events
from .kinematics import Span, TrackSeries, merge_spans

STRONG_CONFIDENCE = 0.8
HEIGHT_PHASES = frozenset({"height_hold", "height_up", "height_down", "height_stair_up",
    "height_stair_down", "height_fluctuation", "enroute_climb", "enroute_descent"})
SPEED_PHASES = frozenset({"accelerate", "decelerate", "speed_hold", "speed_fluctuation"})
TIMELINE_NAMES = {**PHASE_NAMES, "straight_level": "有直线证据的平飞", "out_and_back": "往返巡航"}


def fields_for(label):
    if label in HEIGHT_PHASES:
        return ("height",)
    if label in SPEED_PHASES:
        return ("speed",)
    if label in SHAPES or label == "out_and_back":
        return ("xy",)
    return ("xy", "height", "speed")


def overlap_seconds(spans: Iterable[Span], target: Span) -> float:
    return sum(part.seconds for span in merge_spans(spans) if (part := span.intersection(target)))


@dataclass(frozen=True, slots=True)
class PhaseEvent:
    label: str
    span: Span
    detector_span: Span
    confidence: float
    source: str
    observed_intervals: tuple[Span, ...]
    sample_count: int
    onset_bracket: Span | None

    def as_dict(self):
        return {**asdict(self), "phase": TIMELINE_NAMES[self.label],
                "confidence_level": ("high" if self.confidence >= STRONG_CONFIDENCE else "low")}


class EventTimeline:
    def __init__(self, track: TrackSeries, baseline=None, additions=None):
        self.track = track
        self._observed: dict[tuple, tuple[Span, ...]] = {}
        source = detect_events(track) if baseline is None else baseline
        self.by_label = {}
        for label in TIMELINE_NAMES:
            original = [(span, "events.py") for span in source.get(label, ())]
            supplement = [(span, "coverage_recovery") for span in (additions or {}).get(label, ())]
            self.by_label[label] = tuple(sorted((self._event(label, span, producer)
                for span, producer in original + supplement), key=lambda event: (
                    event.span.start, event.span.end, event.source)))

    def observed(self, fields):
        fields = tuple(fields)
        if fields not in self._observed:
            self._observed[fields] = merge_spans(
                Span(a.t, b.t) for a, b in pairwise(self.track.samples)
                if b.t - a.t <= self.track.max_gap
                and all(getattr(a, key) is not None and getattr(b, key) is not None for key in fields))
        return self._observed[fields]

    def coverage(self, target, fields):
        if target.seconds == 0:
            return float(all(getattr(self.track.at(target.start), key) is not None for key in fields))
        if target.seconds < 0:
            return 0.0
        return min(1.0, overlap_seconds(self.observed(fields), target) / target.seconds)

    def _event(self, label, span, source):
        first = bisect_left(self.track.times, span.start)
        last = bisect_right(self.track.times, span.end)
        fields = fields_for(label)
        samples = [p for p in self.track.samples[first:last]
                   if all(getattr(p, key) is not None for key in fields)]
        intervals = tuple(part for observed in self.observed(fields) if (part := observed.intersection(span)))
        quality = min(len(samples) / (9 if label in SHAPES or label == "out_and_back" else 4), 1.0)
        confidence = self.coverage(span, fields) * quality
        onset = None
        if 0 < first < len(self.track.times) and self.track.times[first] - self.track.times[first-1] <= self.track.max_gap:
            candidate = Span(self.track.times[first-1], self.track.times[first])
            if self.coverage(candidate, fields) >= STRONG_CONFIDENCE:
                onset = candidate
        return PhaseEvent(label, span, span, round(confidence, 4), source, intervals, len(samples), onset)

    def candidates(self, label, visits=None):
        events = self.by_label.get(label, ())
        if visits is None:
            return events
        clipped = []
        for event in events:
            for visit in visits:
                if (part := event.span.intersection(visit)) is not None:
                    evidence = tuple(section for span in event.observed_intervals if (section := span.intersection(part)))
                    clipped.append(PhaseEvent(event.label, part, event.detector_span, event.confidence,
                                    event.source, evidence, event.sample_count, event.onset_bracket))
        return tuple(clipped)

    def as_dict(self):
        return {label: [event.as_dict() for event in events] for label, events in self.by_label.items() if events}
