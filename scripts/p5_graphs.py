"""Compile retrieval text into the existing P1 relation schema (@req REQ-39)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone


DATE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
CLOCK = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})")
PERIODS = {"凌晨": (0, 6), "上午": (6, 12), "中午": (11, 14), "下午": (12, 18),
           "黄昏": (17, 20), "夜间": (18, 30), "深夜": (22, 30)}
PHASE_PATTERNS = (
    ("complex_motion", r"其他复杂机动"), ("figure_eight", r"[8８八]字(?:形)?(?:机动|绕飞)?"),
    ("racetrack", r"跑道(?:形(?:机动)?|巡逻)"), ("orbit", r"盘旋(?:机动|绕飞)?"),
    ("cruise", r"(?:航路)?巡航"), ("takeoff", r"起飞"), ("approach", r"进近"), ("taxi", r"滑行"),
    ("landing", r"着陆"), ("height_stair_up", r"阶梯型上升"), ("height_stair_down", r"阶梯型下降"),
    ("speed_stair_up", r"阶梯型加速"), ("speed_stair_down", r"阶梯型减速"),
    ("enroute_climb", r"(?:航路)?爬升"), ("enroute_descent", r"航路下降"),
    ("height_up", r"高度(?:持续)?上升"), ("height_down", r"高度(?:持续)?下降|骤降下降"),
    ("height_hold", r"高度(?:保持)?稳定"), ("height_fluctuation", r"高度(?:上下|周期)波动"),
    ("speed_fluctuation", r"速度(?:反复|周期)波动"), ("speed_hold", r"速度(?:保持)?稳定|稳速"),
    ("accelerate", r"(?:持续)?加速"), ("decelerate", r"(?:持续)?减速"),
    ("slow_motion", r"龟速范围|低速移动"),
)
PHASE_RE = re.compile("|".join(f"(?P<{key}>{pattern})" for key, pattern in PHASE_PATTERNS))
MINUTES = re.compile(r"(?:不少于|不低于|至少(?:维持)?|持续达|连续达|时长不低于)\s*(\d+(?:\.\d+)?)\s*分钟")
NUMBER = r"-?\d+(?:\.\d+)?"
RANGE = {
    field: re.compile(rf"{name}[^\d\n，。；-]{{0,13}}({NUMBER})\s*([a-zA-Z/]+|千米/小时|米)?\s*"
                      rf"(?:至|到|[~～—–])\s*({NUMBER})\s*([a-zA-Z/]+|千米/小时|米)?")
    for field, name in (("height", "高度"), ("speed", "速度"))
}


def time_bounds(text):
    if not (date := DATE.search(text)):
        return (), None
    start = datetime(*(int(n) for n in date.groups()), tzinfo=timezone.utc)
    rest = text[date.end():]
    clocks = list(CLOCK.finditer(rest))
    if len(clocks) >= 2:
        times = [start + timedelta(hours=int(m[1]), minutes=int(m[2]), seconds=int(m[3])) for m in clocks[:2]]
        if times[1] < times[0]:
            times[1] += timedelta(days=1)
    else:
        hours = next((bounds for word, bounds in PERIODS.items() if rest.startswith(word)), (0, 24))
        times = [start + timedelta(hours=hour) for hour in hours]
    before_date = text[:date.start()]
    anchor = "takeoff" if re.search(r"起飞时间(?:为|在)?$", before_date) else None
    return tuple(t.isoformat() for t in times), anchor


def compile_graph(question):
    text = question.instruction
    events, relations, exclusions, covered, notes = {}, [], [], [], []
    start, anchor = time_bounds(text)
    if start and not CLOCK.search(text):
        notes.append("中文时段为 UTC 近似窗")
    phases = {}
    mentions = list(PHASE_RE.finditer(text))
    for i, match in enumerate(mentions):
        label = match.lastgroup
        if label in phases:
            continue
        key = phases[label] = f"e{len(phases) + 1}"
        previous = mentions[i - 1].end() if i else 0
        prefix = text[max(previous, match.start() - 26):match.start()].rsplit("，", 1)[-1]
        durations = list(MINUTES.finditer(prefix))
        minimum = 60 * float(durations[-1][1]) if durations else 0
        if re.match(r"\s*至少(?:维持)?\s*\d+", text[match.end():]):
            suffix = MINUTES.search(text[match.end():match.end()+20])
            if suffix:
                minimum = 60 * float(suffix[1])
        events[key] = [label, minimum]
        if covered:
            left, prior = covered[-1]
            bridge = text[prior.end():match.start()]
            if re.search(r"直接转为|随后直接|直接转入", bridge):
                relations.append(["direct", left, key, 75])
            elif re.search(r"随后|接着|再进行|最后|(?:依次|先).*(?:再|后)", bridge):
                relations.append(["after", key, left])
        covered.append((key, match))
    active = []
    for index, region in enumerate(question.regions, 1):
        name = region.identifier
        marker = re.compile(rf"区域\s*{re.escape(name[-1])}(?![A-Za-z])", re.I)
        uses = list(marker.finditer(text))
        if not uses:
            continue
        if any(re.search(r"不(?:满足[“\"]?|经过)\s*(?:经过\s*)?$", text[max(0,m.start()-13):m.start()])
               for m in uses):
            exclusions.append(name)
        else:
            key = f"r{index}"
            active.append(key)
            events[key] = ["region", 0, name]
    relevant = [key for key, _ in covered]
    if active and relevant:
        motion = relevant[-1]
        for region in active:
            if "起飞后" in text and "takeoff" in phases:
                relations.append(["after", region, phases["takeoff"]])
            elif "完全处于" in text or "全程处于" in text:
                target = phases.get("complex_motion", motion)
                relations.append(["contains", region, target])
            elif len(relevant) == 1 or "重叠" in text or "重合" in text:
                minimum = re.search(r"(?:重叠|重合)[^\d，。；]{0,12}(\d+)分钟", text)
                relations.append(["coincide", [region, motion], 60 * int(minimum[1]) if minimum else 0])
    for field, pattern in RANGE.items():
        if match := pattern.search(text):
            unit = (match[4] or match[2] or "").lower()
            scale = 1 / 3.6 if field == "speed" and unit in ("km/h", "千米/小时") else 1.0
            low, high = float(match[1]) * scale, float(match[3]) * scale
            if "始终" in text and relevant:
                relations.append(["band_on", [relevant[0]], field, low, high])
            else:
                events[field] = ["band", 0, field, low, high]
                if relevant:
                    relations.append(["coincide", [relevant[0], field], 0])
    if "complex_motion" in phases:
        notes.append("其他复杂机动缺少专用检测，候选保留相关形态作参考")
    if "slow_motion" in phases:
        notes.append("低速定性约束用 0–20m/s 候选带辅助")
    if any(label.startswith("speed_stair") for label in phases):
        notes.append("速度阶梯按增减速与稳速平台组成，原文的程度词交给模型")
    if not events:
        notes.append("仅有时间或未解析条件，使用原查询复核")
    return {"sample_id": question.identifier, "events": events, "relations": relations,
            "start_utc": start, "time_anchor": anchor, "negative_regions": exclusions, "notes": notes}
