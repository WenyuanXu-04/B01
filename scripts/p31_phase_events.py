"""Deterministic phase and shape evidence from a continuous track (@req REQ-58)."""

from __future__ import annotations

from collections import Counter
from itertools import combinations
from math import isfinite
from typing import NamedTuple

import numpy as np

import p31_predicates as v1


CRITERIA = dict(
    max_gap_s=30., straight_max_heading_rate_deg_s=1., straight_max_heading_span_deg=20.,
    straight_min_duration_s=30., straight_min_displacement_m=10., cruise_min_duration_s=60.,
    cruise_altitude_half_band_m=30., cruise_speed_half_band_mps=2.,
    vertical_min_abs_rate_mps=1.5, vertical_min_duration_s=30., takeoff_climb_deadline_s=120.,
    turn_min_abs_rate_deg_s=.1, turn_max_pause_s=30., racetrack_min_turn_deg=150.,
    racetrack_max_axis_difference_deg=30., racetrack_min_duration_s=300., racetrack_max_join_s=30.,
    figure_eight_min_turn_deg=180., figure_eight_max_switch_s=60.,
    parallel_return_min_heading_difference_deg=135., parallel_return_max_separation_km=5.,
    parallel_return_min_straight_s=60.,
    speed_stair_min_platform_s=20., speed_stair_half_band_mps=2., speed_stair_min_step_mps=5.,
    speed_stair_max_transition_s=60., speed_stair_max_platform_slope_mps2=.05,
)
CLASSES = frozenset(('straight', 'cruise', 'climb', 'descent', 'takeoff', 'racetrack', 'figure_eight',
                     'parallel_return', 'speed_staircase', 'ground'))
HEIGHT_STAGE_CRITERIA = dict(max_gap_s=45., smoothing_s=15., vertical_rate_mps=1.5,
                             min_duration_s=CRITERIA['vertical_min_duration_s'], level_band_m=60.)


class Bounds(NamedTuple):
    first: int
    last: int


class Turn(NamedTuple):
    bounds: Bounds
    signed_deg: float


def criteria_with(overrides=None):
    """Validate a partial JSON override and freeze the effective criteria for a run."""
    if overrides is None:
        return dict(CRITERIA)
    if not isinstance(overrides, dict) or overrides.keys() - CRITERIA.keys():
        raise ValueError('Phase criteria must be an object with recognized threshold names')
    values = CRITERIA | overrides
    if any(type(v) not in (int, float) or not isfinite(v) or v <= 0 for v in values.values()):
        raise ValueError('Phase criteria must be finite positive numbers')
    if any(values[k] >= 180 for k in ('straight_max_heading_span_deg', 'parallel_return_min_heading_difference_deg',
                                     'racetrack_max_axis_difference_deg')):
        raise ValueError('Heading-span, axis and return-angle criteria must be below 180 degrees')
    return values


def signed_angle(degrees):
    """Compute the shortest signed change, including headings crossing north."""
    return (degrees + 180) % 360 - 180


def contiguous(mask, links=None):
    """Return inclusive index ranges without bridging a missing value or link."""
    indices = np.flatnonzero(mask)
    if not len(indices):
        return
    breaks = np.diff(indices) != 1
    if links is not None:
        breaks |= ~links[indices[:-1]]
    for group in np.split(indices, np.flatnonzero(breaks) + 1):
        yield Bounds(int(group[0]), int(group[-1]))


def band_runs(bounds, values, widths):
    """Partition a continuous run at the first observation outside any value band."""
    widths = np.asarray(widths) + 1e-9
    first = bounds.first
    low = high = values[first]
    for i in range(first + 1, bounds.last + 1):
        next_low, next_high = np.minimum(low, values[i]), np.maximum(high, values[i])
        if np.any(next_high - next_low > widths):
            yield Bounds(first, i - 1)
            first = i - 1
            low = np.minimum(values[first], values[i])
            high = np.maximum(values[first], values[i])
            if np.any(high - low > widths):
                first, low, high = i, values[i], values[i]
        else:
            low, high = next_low, next_high
    yield Bounds(first, bounds.last)


def duration(t, bounds):
    return float(t[bounds.last] - t[bounds.first])


def height_partition(signal):
    """Partition observed altitude edges, including explicit unknown edges."""
    t, h = signal.t, signal.alt
    if len(t) < 2:
        return []
    rules = HEIGHT_STAGE_CRITERIA
    dt = np.diff(t)
    valid = ((dt > 0) & (dt <= rules['max_gap_s']) & np.isfinite(h[:-1]) & np.isfinite(h[1:])
             & (signal.ground[:-1] != 1) & (signal.ground[1:] != 1) & (np.diff(signal.flags & 8) == 0))
    slopes = np.full(len(dt), np.nan)
    labels = np.full(len(dt), 'unknown', dtype='U7')
    half = rules['smoothing_s'] / 2
    for first, last in contiguous(valid):
        clock = t[first:last + 2]
        height = h[first:last + 2]
        mid = (clock[:-1] + clock[1:]) / 2
        lo, hi = np.maximum(clock[0], mid - half), np.minimum(clock[-1], mid + half)
        smooth = (np.interp(hi, clock, height) - np.interp(lo, clock, height)) / (hi - lo)
        slopes[first:last + 1] = smooth
        rate = rules['vertical_rate_mps']
        labels[first:last + 1] = np.where(smooth >= rate, 'climb', np.where(smooth <= -rate, 'descent', 'level'))

    rows = []
    bounds_indices = np.r_[0, np.flatnonzero(labels[:-1] != labels[1:]) + 1, len(labels)]
    for a, b in zip(bounds_indices[:-1], bounds_indices[1:], strict=True):
        label = str(labels[a])
        row = dict(label=label, span_s=(float(t[a]), float(t[b])), supports=[])
        if label == 'unknown':
            row['reason'] = 'missing_or_discontinuous_height'
        else:
            bounds = Bounds(a, b)
            supports = band_runs(bounds, h, rules['level_band_m']) if label == 'level' else (bounds,)
            for start, end in supports:
                if t[end] - t[start] < rules['min_duration_s']:
                    continue
                strict_spans = [(float(t[start + i]), float(t[start + j + 1]))
                                for i, j in contiguous(dt[start:end] <= v1.CONTINUITY_GAP)]
                row['supports'].append(dict(span_s=(float(t[start]), float(t[end])), counter_spans_s=strict_spans,
                                            altitude_range_m=(float(h[start:end + 1].min()), float(h[start:end + 1].max())),
                                            mean_vertical_rate_mps=float((h[end] - h[start]) / (t[end] - t[start])),
                                            smoothed_rate_range_mps=(float(slopes[start:end].min()),
                                                                     float(slopes[start:end].max()))))
        rows.append(row)
    return rows


def straight_events(t, heading, angular_rate, valid_links, xy, rules):
    """Trace low-turn-rate phase spans with bounded heading drift and real motion."""
    mask = valid_links & (np.abs(angular_rate) <= rules['straight_max_heading_rate_deg_s'])
    for first, last in contiguous(mask):
        bounds = Bounds(first, last + 1)
        for run in band_runs(bounds, heading, rules['straight_max_heading_span_deg']):
            if (duration(t, run) >= rules['straight_min_duration_s']
                    and np.linalg.norm(xy[run.last] - xy[run.first]) >= rules['straight_min_displacement_m']):
                yield run


def turn_events(heading_part, angular_rate, heading_delta, t, rules):
    """Collect consecutive same-direction turns with short pauses and no sign reversals."""
    start = end = heading_part.first
    direction, angle = 0, 0.
    for edge in range(heading_part.first, heading_part.last):
        if abs(angular_rate[edge]) < rules['turn_min_abs_rate_deg_s']:
            continue
        sign = 1 if heading_delta[edge] > 0 else -1
        if direction and (sign != direction or t[edge] - t[end] > rules['turn_max_pause_s']):
            yield Turn(Bounds(start, end), angle)
            direction = 0
        if not direction:
            start, direction, angle = edge, sign, 0.
        end = edge + 1
        angle += float(heading_delta[edge])
    if direction:
        yield Turn(Bounds(start, end), angle)


def best_straight(straights, lo, hi, t, rules, *, join_left, join_right):
    """Find an observed straight leg joining the required turn endpoints."""
    matches = []
    for original in straights:
        bounds = Bounds(max(lo, original.first), min(hi, original.last))
        if bounds.first >= bounds.last or duration(t, bounds) < rules['straight_min_duration_s']:
            continue
        if join_left and t[bounds.first] - t[lo] > rules['racetrack_max_join_s']:
            continue
        if join_right and t[hi] - t[bounds.last] > rules['racetrack_max_join_s']:
            continue
        matches.append(bounds)
    return max(matches, key=lambda bounds: duration(t, bounds), default=None)


def line_metrics(bounds, heading, xy, t):
    path = xy[bounds.first:bounds.last + 1]
    direct_m = float(np.linalg.norm(path[-1] - path[0]))
    path_m = float(np.linalg.norm(np.diff(path, axis=0), axis=1).sum())
    degrees = heading[bounds.first:bounds.last + 1]
    return dict(span_s=[float(t[bounds.first]), float(t[bounds.last])], duration_s=duration(t, bounds),
                mean_heading_deg=v1.circular_mean(degrees), heading_span_deg=float(np.ptp(degrees)),
                displacement_km=direct_m / 1000, path_km=path_m / 1000, straightness=direct_m / path_m if path_m else 0.)


def parallel_separation(left, right, xy):
    """Measure lateral separation where the two observed leg chords overlap along track."""
    a, b = xy[left.first], xy[left.last]
    c, d = xy[right.first], xy[right.last]
    axis = b - a
    length = np.linalg.norm(axis)
    if not length:
        return None
    axis /= length
    normal = np.array([-axis[1], axis[0]])
    projection = np.stack((c - a, d - a))
    u, v = projection @ axis, projection @ normal
    lo, hi = max(0., min(u)), min(length, max(u))
    if hi <= lo:
        return None
    across = v[0] + (v[1] - v[0]) * (np.array([lo, hi]) - u[0]) / (u[1] - u[0])
    return float(np.abs(across).max() / 1000), float((hi - lo) / 1000)


def speed_staircases(t, speed, links, rules):
    """Find same-direction cascades of observed, stable ground-speed platforms."""
    for continuous in contiguous(np.isfinite(speed), links):
        platforms = []
        width = 2 * rules['speed_stair_half_band_mps']
        for bounds in band_runs(continuous, speed, width):
            if duration(t, bounds) < rules['speed_stair_min_platform_s']:
                continue
            section = slice(bounds.first, bounds.last + 1)
            times, values = t[section], speed[section]
            moments = v1.Moments(times, values)
            best = None
            best_duration = 0.
            # A ramp sample can be inside the value band. Find a stable subinterval
            # before rejecting the platforms that bracket that transition.
            for first, time in enumerate(times):
                if times[-1] - time <= best_duration:
                    break
                last_min = times.searchsorted(time + rules['speed_stair_min_platform_s'])
                ends = np.arange(last_min, len(times))
                slopes, _ = moments.fit(first, ends)
                valid = np.flatnonzero(np.abs(slopes) <= rules['speed_stair_max_platform_slope_mps2'])
                if valid.size:
                    chosen = valid[-1]
                    last = ends[chosen]
                    if times[last] - time > best_duration:
                        best_duration = times[last] - time
                        best = first, last, float(slopes[chosen])
            if best is not None:
                first, last, slope = best
                levels = values[first:last+1]
                support = Bounds(bounds.first + int(first), bounds.first + int(last))
                platforms.append((support, float(np.median(levels)), slope, float(np.ptp(levels))))
        chain = []
        direction = None
        for before, after in zip(platforms, platforms[1:] + [None]):
            delta = after[1] - before[1] if after is not None else 0.
            valid = (after is not None and abs(delta) >= rules['speed_stair_min_step_mps']
                     and t[after[0].first] - t[before[0].last] <= rules['speed_stair_max_transition_s'])
            sign = int(delta > 0)
            if chain and (not valid or sign != direction):
                yield chain, direction
                chain = []
            if valid:
                if not chain:
                    chain = [before]
                    direction = sign
                chain.append(after)


def detect(points, criteria=None, *, racetrack_audit=None):
    """Return observed phase and shape candidates with inclusive interval evidence."""
    if len(points) < 2:
        return []
    rules = criteria_with(criteria)
    s = v1.Signals(points)
    t, ground, heading, alt, speed = s.t, s.ground, s.trk, s.alt, s.gs
    dt = np.diff(t)
    connected = (dt > 0) & (dt <= rules['max_gap_s'])
    air = ground != 1
    air_links = connected & air[:-1] & air[1:]
    heading_delta = signed_angle(np.diff(heading))
    angular_rate = np.divide(heading_delta, dt, out=np.full_like(dt, np.nan), where=air_links)
    stable_source = np.diff(s.flags & 8) == 0
    vertical_rate = np.divide(np.diff(alt), dt, out=np.full_like(dt, np.nan), where=air_links & stable_source)
    wrapped_lon = signed_angle(s.lon - s.lon[0])
    xy = v1.xy_metres(s.lat, wrapped_lon)
    events = []

    def add(label, bounds, **measurements):
        first, last = bounds
        detail = dict(measurements, observation_count=last-first+1,
                      unknown_ground_points=int(np.count_nonzero(ground[first:last+1] == -1)),
                      max_observation_gap_s=float(dt[first:last].max()))
        events.append({'class': label, 'start_s': float(t[first]), 'end_s': float(t[last]), 'confidence': 1.,
                       'confidence_basis': 'deterministic_observation_rule', 'criteria': rules, 'evidence': detail})

    for bounds in contiguous(ground == 1, connected):
        if bounds.first < bounds.last:
            add('ground', bounds, ground_state='observed')
    for chain, direction in speed_staircases(t, speed, connected, rules):
        bounds = Bounds(chain[0][0].first, chain[-1][0].last)
        platforms = [dict(span_s=[float(t[b.first]), float(t[b.last])], median_speed_mps=level,
                          slope_mps2=slope, speed_span_mps=width) for b, level, slope, width in chain]
        add('speed_staircase', bounds, platforms=platforms,
            step_changes_mps=[b[1] - a[1] for a, b in zip(chain, chain[1:])])
        events[-1]['direction'] = direction

    straights = []
    parts = list(contiguous(air & np.isfinite(heading), connected))
    if racetrack_audit is not None:
        racetrack_audit.update(continuous_parts=len(parts), turns=[], straights=[], stage_counts=Counter())
    unwrapped = heading.copy()
    for part in parts:
        heading_slice = slice(part.first, part.last + 1)
        unwrapped[heading_slice] = np.degrees(np.unwrap(np.radians(heading[heading_slice])))
    for straight in straight_events(t, unwrapped, angular_rate, air_links, xy, rules):
        straights.append(straight)
        add('straight', straight, **line_metrics(straight, unwrapped, xy, t),
            max_heading_rate_deg_s=float(np.abs(angular_rate[straight.first:straight.last]).max()))
        indices = np.arange(straight.first, straight.last + 1)
        valid = np.isfinite(alt[indices]) & np.isfinite(speed[indices])
        links = stable_source[straight.first:straight.last]
        for a, b in contiguous(valid, links):
            runs = band_runs(Bounds(a, b), np.column_stack((alt[indices], speed[indices])),
                             (2 * rules['cruise_altitude_half_band_m'], 2 * rules['cruise_speed_half_band_mps']))
            for lo, hi in runs:
                bounds = Bounds(straight.first + lo, straight.first + hi)
                if duration(t, bounds) < rules['cruise_min_duration_s']:
                    continue
                selection = slice(bounds.first, bounds.last + 1)
                heights, speeds = alt[selection], speed[selection]
                add('cruise', bounds, **line_metrics(bounds, unwrapped, xy, t),
                    altitude_range_m=[float(heights.min()), float(heights.max())],
                    speed_range_mps=[float(speeds.min()), float(speeds.max())])

    climbing = []
    for label, direction in (('climb', 1), ('descent', -1)):
        for first, last in contiguous(direction * vertical_rate >= rules['vertical_min_abs_rate_mps']):
            bounds = Bounds(first, last + 1)
            span = duration(t, bounds)
            if span < rules['vertical_min_duration_s']:
                continue
            rates = vertical_rate[first:last + 1]
            add(label, bounds, mean_vertical_rate_mps=float((alt[last+1] - alt[first]) / span),
                min_vertical_rate_mps=float(rates.min()), max_vertical_rate_mps=float(rates.max()),
                altitude_change_m=float(alt[last+1] - alt[first]),
                altitude_source='geometric' if s.flags[first] & 8 else 'barometric_or_single_input_source')
            if direction > 0:
                climbing.append(bounds)

    for edge in np.flatnonzero(connected & (ground[:-1] == 1) & (ground[1:] == 0)):
        first_air = int(edge + 1)
        deadline = t[first_air] + rules['takeoff_climb_deadline_s']
        for climb in climbing:
            first = max(first_air, climb.first)
            last = climb.first + int(np.searchsorted(t[climb.first:climb.last+1], deadline, side='right')) - 1
            if first >= last or t[last] - t[first] < rules['vertical_min_duration_s']:
                continue
            if not np.all(connected[first_air:last]) or not np.all(ground[first_air:last+1] == 0):
                break
            add('takeoff', Bounds(int(edge), last), ground_to_air_bracket_s=[float(t[edge]), float(t[first_air])],
                climb_span_s=[float(t[first]), float(t[last])], climb_altitude_gain_m=float(alt[last] - alt[first]))
            break

    for part in parts:
        local_straights = [leg for leg in straights if part.first <= leg.first < leg.last <= part.last]
        turns = list(turn_events(part, angular_rate, heading_delta, t, rules))
        if racetrack_audit is not None:
            racetrack_audit['turns'].extend(
                dict(span_s=(float(t[turn.bounds.first]), float(t[turn.bounds.last])), signed_angle_deg=turn.signed_deg)
                for turn in turns)
            racetrack_audit['straights'].extend(line_metrics(leg, unwrapped, xy, t) for leg in local_straights)
        eight_turns = [turn for turn in turns if abs(turn.signed_deg) >= rules['figure_eight_min_turn_deg']]
        for a, b in zip(eight_turns, eight_turns[1:]):
            switch = float(t[b.bounds.first] - t[a.bounds.last])
            if a.signed_deg * b.signed_deg < 0 and switch <= rules['figure_eight_max_switch_s']:
                add('figure_eight', Bounds(a.bounds.first, b.bounds.last), turn_angles_deg=[a.signed_deg, b.signed_deg],
                    turn_spans_s=[[float(t[turn.bounds.first]), float(t[turn.bounds.last])] for turn in (a, b)], switch_gap_s=switch)

        big_turns = [turn for turn in turns if abs(turn.signed_deg) >= rules['racetrack_min_turn_deg']]
        counts = racetrack_audit['stage_counts'] if racetrack_audit is not None else Counter()
        counts['turns_passing_min_angle'] += len(big_turns)
        counts['turns_with_half_circle_angle'] += sum(abs(turn.signed_deg) <= 210. for turn in big_turns)
        for a, b in zip(big_turns, big_turns[1:]):
            counts['adjacent_turn_pairs'] += 1
            if a.signed_deg * b.signed_deg <= 0:
                continue
            counts['same_direction_pairs'] += 1
            middle = best_straight(local_straights, a.bounds.last, b.bounds.first, t, rules, join_left=True, join_right=True)
            if middle is None:
                continue
            counts['pairs_with_middle_straight'] += 1
            outside = (best_straight(local_straights, part.first, a.bounds.first, t, rules, join_left=False, join_right=True),
                       best_straight(local_straights, b.bounds.last, part.last, t, rules, join_left=True, join_right=False))
            for leg in outside:
                if leg is None:
                    continue
                counts['combinations_with_two_straights'] += 1
                support = Bounds(min(a.bounds.first, leg.first), max(b.bounds.last, leg.last))
                straight_pair = [line_metrics(bounds, unwrapped, xy, t) for bounds in sorted((leg, middle))]
                delta = float(abs(signed_angle(straight_pair[1]['mean_heading_deg'] - straight_pair[0]['mean_heading_deg'])))
                axis_difference = 180 - delta
                if axis_difference < rules['racetrack_max_axis_difference_deg']:
                    counts['combinations_with_parallel_axes'] += 1
                if duration(t, support) >= rules['racetrack_min_duration_s'] and axis_difference < rules['racetrack_max_axis_difference_deg']:
                    counts['raw_shapes'] += 1
                    counts['shapes_with_half_circle_angles'] += int(max(abs(a.signed_deg), abs(b.signed_deg)) <= 210.)
                    add('racetrack', support, straights=straight_pair, turn_angles_deg=[a.signed_deg, b.signed_deg],
                        turn_spans_s=[[float(t[turn.bounds.first]), float(t[turn.bounds.last])] for turn in (a, b)],
                        directed_heading_difference_deg=delta, axis_difference_deg=axis_difference)

        long_straights = [leg for leg in local_straights if duration(t, leg) >= rules['parallel_return_min_straight_s']]
        descriptors = {leg: line_metrics(leg, unwrapped, xy, t) for leg in long_straights}
        for a, b in combinations(long_straights, 2):
            first, second = descriptors[a], descriptors[b]
            delta = float(abs(signed_angle(second['mean_heading_deg'] - first['mean_heading_deg'])))
            if delta <= rules['parallel_return_min_heading_difference_deg']:
                continue
            distances = parallel_separation(a, b, xy)
            if distances is not None and distances[0] < rules['parallel_return_max_separation_km']:
                add('parallel_return', Bounds(a.first, b.last), straights=[first, second], heading_difference_deg=delta,
                    lateral_separation_km=distances[0], along_track_overlap_km=distances[1])
    return sorted(events, key=lambda event: (event['start_s'], event['end_s'], event['class']))
