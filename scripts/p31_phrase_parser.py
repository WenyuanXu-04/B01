"""Compile Task 1 option phrases into source-aligned assertion graphs (@req REQ-58)."""

from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from p1_assertions import CLOCK, NUMERIC, RELATIVE_WINDOW, _read_unit, anchors_for, local_scope

NUMBER = r'[+-]?\d+(?:\.\d+)?'
AREA = re.compile(r'区域\s*([A-Za-z]|\d+|[甲乙丙丁])')
COORDS = re.compile(rf'(?:坐标|参考点|参照点|中心点)\s*(?:为|在|:)?\s*[（(\[]?\s*({NUMBER})\s*[,，]\s*({NUMBER})\s*[）)\]]?')
LAT_LON = re.compile(rf'(?:纬度\s*({NUMBER})\s*[,，、 ]*经度\s*({NUMBER})|经度\s*({NUMBER})\s*[,，、 ]*纬度\s*({NUMBER}))')
DISTANCE = re.compile(rf'(?:距离|相距|距区域\s*[A-Za-z0-9甲乙丙丁]|距(?:参照点|参考点))\s*(?:为|是)?\s*'
                      rf'(不超过|不大于|不小于|以内|至少|约|≤|≥|<|>)?\s*({NUMBER})\s*(千米|公里|km|米)'
                      r'\s*(以内|之内|以上)?', re.I)
STAGE = r'阶段\s*[一二三四五六七八九十\d]+'
ORDER = re.compile(rf'{STAGE}|随后|其后|然后|接着|接下来|继而|之后|最后|最终|转入|(?<!前)后(?=再|进入)|[→—–-]')
FIRST = re.compile(r'(?<!率)首先|先(?!前|后)|起初|最先|开始时')
LAST = re.compile(r'最后|最终|末段|终点前')
OR = re.compile(r'或者|或(?:者)?')
SEPARATE = re.compile(r'[;；。]')
NEGATIVE = re.compile(r'(?:没有|并未|未曾|未|无)(?:发生|出现|经历|观察到)?(?:明显)?\s*$')
COMPLETE = re.compile(r'分段序列|完整(?:阶段|序列|顺序)|依次包含')
REFERENCE_WORD = re.compile(r'参照点|参考点|中心点|目标点|指定区域|起降点|指定对象|围绕|绕过')
TURN = re.compile(r'逆时针|顺时针|左转|右转|左向|右向')
HEADING = re.compile(r'向(?:正)?(东北|东南|西南|西北|北|东|南|西)(?!偏)')
COUNTS = re.compile(r'(?<![\d.])(\d+(?:\.\d+)?|[一二两三四五六七八九十])\s*(圈|次扫掠|趟)')
CN_COUNT = dict(zip('一二两三四五六七八九十', (1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10)))

# Ordered alternatives give complete aliases precedence over morphemes at the same offset.
RULES = (
    ('circuit', r'五边(?:起[落降]航线|飞行|航线)?|起[落降]航线'),
    ('parallel_return', r'平行(?:的)?(?:地面)?往返(?:扫掠)?'),
    ('return_cruise', r'往返巡航'),
    ('racetrack', r'跑道(?:形|型)(?:机动|飞行|巡逻)?|跑道巡逻'),
    ('figure_eight', r'(?:八|8)\s*字(?:形)?(?:绕飞|机动)?'),
    ('speed_step', r'(?:地速|速度)(?:呈|表现为)?阶梯(?:型|式)?(?:加速|减速|升速|降速|变化|回落|上升|下降)?|'
                   r'阶梯(?:型|式)?(?:加速|减速|升速|降速)'),
    ('alt_step', r'(?:(?:高度|海拔)(?:呈|表现为)?)?阶梯(?:型|式)?(?:上升|下降|爬升|升高|降低|变化)'),
    ('step', r'阶梯(?:型|式)?'),
    ('speed_fluctuation', r'(?:地速|速度)(?:周期|反复|上下|小幅)*波动'),
    ('alt_fluctuation', r'(?:高度|海拔)(?:周期|反复|上下|小幅)*波动'),
    ('fluctuation', r'(?:周期|反复|上下|小幅)*波动'),
    ('cruise', r'平飞巡航|(?:航路)?巡航(?:保持)?'),
    ('steady', r'(?:地速|速度)(?:保持(?:稳定)?|稳定|维持)|保持(?:地速|速度)|稳速|定速|匀速'),
    ('hold_event', r'(?:高度|海拔)(?:保持(?:稳定)?|稳定|维持)|保持(?:高度|海拔)|定高'),
    ('flat', r'平飞'),
    ('straight', r'直线(?:飞行|航段|段)?|平直飞行|直飞'),
    ('orbit', r'(?:闭合环形|环形)?盘旋(?:绕飞|机动)?'),
    ('referenced_arc', r'绕飞|环绕'),
    ('out_and_back', r'(?:闭合)?往返'),
    ('approach', r'(?:终端|最后)?进近'),
    ('touchdown', r'接地|触地|(?<!着陆)落地|着陆(?!滑跑)'),
    ('parked', r'(?:地面|静止)?停放'),
    ('taxi', r'滑行'),
    ('ground', r'地面状态|处于地面|地面阶段'),
    ('ground_roll', r'(?:起飞|着陆)?滑跑'),
    ('takeoff', r'离地|起飞'),
    ('accel', r'(?:地速|速度)(?:上升|增加|升高)|加速'),
    ('decel', r'(?:地速|速度)(?:下降|降低|减少)|减速'),
    ('climb', r'(?:航路)?爬升|上升'),
    ('descent', r'(?:航路)?下降|缓降'),
    ('turn', r'左转|右转|转弯|转向|掉头'),
)
PHRASE = re.compile('|'.join(f'(?P<{name}>{pattern})' for name, pattern in RULES))
DURATION = {'level': 30, 'straight': 30, 'climb': 30, 'descent': 30, 'steady': 180, 'hold_event': 180,
            'racetrack': 300, 'alt_step': 180, 'speed_step': 40, 'taxi': 60, 'parked': 120}
SPEED = {'steady', 'accel', 'decel', 'speed_step', 'speed_fluctuation'}
HEIGHT = {'level', 'hold_event', 'climb', 'descent', 'alt_step', 'alt_fluctuation'}
GEOMETRY = {'straight', 'turn', 'orbit', 'racetrack', 'figure_eight', 'out_and_back'}
FILLER = re.compile(
    rf'{STAGE}|随后|其后|然后|接着|接下来|继而|直接|之后|最后|最终|首先|起初|最先|先|依次|依序|再|'
    r'同时|边|或者|或|并|后|前|该航迹|航空器|飞机|目标|阶段|状态|过程|期间|其间|其中|转入|进入|开始|'
    r'进行|经历|处于|持续|始终|全程|贯穿|出现|观察到|发生|完成|形成|呈现|保持|没有|并未|未曾|未|无|'
    r'高度|地速|速度|航向|半径|位移|历时|大约|约|至少|至多|不超过|不低于|不小于|范围内|以上|以下|'
    r'以内|之内|内|间|附近|左右|近似|明显|保持在|维持在|由|到|从|至|在|于|以|的|了|和|及|与|'
    r'[\s:：.。→—–,，;；、()[\]-]+')


def reference_for(text):
    """Read one named area or one explicitly ordered coordinate pair."""
    areas = {match[1].casefold() for match in AREA.finditer(text)}
    points = set()
    for match in LAT_LON.finditer(text):
        a, b = (match[1], match[2]) if match[1] is not None else (match[4], match[3])
        points.add((float(a), float(b)))
    for match in COORDS.finditer(text):
        a, b = map(float, match.groups())
        if abs(a) <= 90 < abs(b) <= 180:
            points.add((a, b))
        elif abs(b) <= 90 < abs(a) <= 180:
            points.add((b, a))
        else:
            return {'problem': 'ambiguous_coordinate_order'}
    if any(abs(lat) > 90 or abs(lon) > 180 for lat, lon in points):
        return {'problem': 'invalid_reference_coordinates'}
    if len(areas) + len(points) > 1:
        return {'problem': 'multiple_references_in_clause'}
    if not areas and not points:
        return None
    matches = list(DISTANCE.finditer(text))
    if len(matches) > 1:
        return {'problem': 'multiple_reference_distances'}
    distance = None
    if matches:
        match = matches[0]
        km = float(match[2]) * (.001 if match[3] == '米' else 1.)
        if km < 0:
            return {'problem': 'negative_reference_distance'}
        mode = ('minimum' if match[1] in ('不小于', '至少', '≥', '>') or match[4] == '以上' else
                'approximate' if match[1] in (None, '约') and match[4] is None else 'maximum')
        distance = dict(mode=mode, km=km, text=match[0])
    return dict(region=next(iter(areas), None), point=next(iter(points), None), distance=distance)


def modifiers(clause, start, used, label):
    """Keep quantities, qualifiers and their exact normalized spans for subsequent binding."""
    found = {}
    for name, pattern in (('turn_direction', TURN), ('heading', HEADING), ('count', COUNTS)):
        matches = [m for m in pattern.finditer(clause) if not any(used[start+m.start():start+m.end()])]
        if len(matches) == 1:
            match = matches[0]
            found[name] = (float(CN_COUNT.get(match[1], match[1])), match[2]) if name == 'count' else match[0]
            used[start+match.start():start+match.end()] = [True] * (match.end()-match.start())
    numeric = []
    for match in NUMERIC.finditer(clause):
        a, b = start + match.start(), start + match.end()
        if any(used[a:b]):
            continue
        pre, post = clause[:match.start()], clause[match.end():]
        kind, scale = _read_unit(match['unit'], pre[-24:])
        if kind == 'heading' and label in ('turn', 'orbit') and '航向' not in pre[-12:]:
            kind = 'turn_angle'
        if re.search(r'半径[^，,;；]{0,8}$', pre) and match['unit'] in ('米', 'm', '公里', '千米', 'km'):
            kind, scale = 'radius', (1. if match['unit'] in ('米', 'm') else 1000.)
        values = [float(value) * scale for value in (match['a'], match['b']) if value is not None]
        approximate = bool(re.search(r'约\s*$', pre) or re.match(r'左右|附近', post))
        bound = ('minimum' if re.search(r'(?:至少|不少于|不低于|超过|大于)\s*(?:约)?\s*$', pre) or post.startswith('以上')
                 else 'maximum' if re.search(r'(?:至多|不超过|不高于|低于|小于)\s*(?:约)?\s*$', pre) or post.startswith('以下')
                 else 'band' if len(values) == 2 else 'close')
        measure = ('endpoints' if len(values) == 2 and re.search(r'(?:从|由)\s*约?\s*$', pre)
                   else 'change' if re.search(r'(?:增加|降低|下降|爬升|升高|减小|提高)了?\s*约?\s*$', pre)
                   else 'first' if re.search(r'(?:从|由)\s*约?\s*$', pre)
                   else 'last' if re.search(r'(?:降至|升至|达到|增至|减至)\s*约?\s*$', pre)
                   else 'range' if len(values) == 2 else 'typical')
        if measure == 'endpoints':
            bound = 'close'
        numeric.append(dict(kind=kind, values=values, bound=bound, approximate=approximate,
                            measure=measure, normalized_span=[a, b]))
        used[a:b] = [True] * (b-a)
    if numeric:
        found['numeric'] = numeric
    for flag, pattern in (('closed', r'闭合(?:环形)?'), ('self_crossing', r'(?:中心)?自交(?:叉)?'),
                          ('periodic', r'周期'), ('continuous', r'全程|持续|始终|贯穿')):
        for match in re.finditer(pattern, clause):
            found[flag] = True
            used[start+match.start():start+match.end()] = [True] * (match.end()-match.start())
    return found


class Graph:
    def __init__(self, original, positions):
        self.original, self.positions = original, positions
        self.nodes, self.edges = [], []

    def source(self, a, b):
        lo = self.positions[a] if a < len(self.positions) else len(self.original)
        hi = self.positions[b-1] + 1 if b > a else lo
        return dict(source_span=[lo, hi], text=self.original[lo:hi])

    def add(self, kind, label, a, b, **fields):
        node = dict(id=f'n{len(self.nodes)+1}', kind=kind, label=label, **self.source(a, b), **fields)
        self.nodes.append(node)
        return node

    def edge(self, relation, source, target, a, b, **fields):
        self.edges.append(dict(id=f'r{len(self.edges)+1}', relation=relation, source=source, target=target,
                               **self.source(a, b), **fields))

    def formula(self, label, a, b, window, mods, negative=False):
        """Expand lexical phrases while keeping the atom on which each modifier depends."""
        atoms = {'cruise': ('AND', ('straight', 'level', 'steady'), 60),
                 'flat': ('AND', ('straight', 'level'), 30),
                 'return_cruise': ('AND', ('out_and_back', 'straight', 'level', 'steady'), 0),
                 'circuit': ('AND', ('racetrack', 'runway_pattern', 'near_ground'), 0),
                 'approach': ('AND', ('descent', 'reference_convergence', 'near_ground'), 30),
                 'ground_roll': ('AND', ('ground', 'ground_motion'), 0),
                 'fluctuation': ('OR', ('alt_fluctuation', 'speed_fluctuation'), 0),
                 'step': ('OR', ('alt_step', 'speed_step'), 0)}
        if label not in atoms:
            fields = dict(mods)
            if label in ('parallel_return', 'referenced_arc'):
                fields['subtype'] = 'parallel' if label == 'parallel_return' else 'referenced_arc'
                label = 'out_and_back' if label == 'parallel_return' else 'orbit'
            if label == 'orbit' and fields.get('reference') and not fields.get('subtype'):
                fields['subtype'] = 'referenced_orbit'
            return self.add('atom', label, a, b, window_s=window, modifiers=fields,
                            negative=negative, min_duration_s=DURATION.get(label, 0))['id']
        op, labels, duration = atoms[label]
        node = self.add('formula', label, a, b, window_s=window, modifiers=mods, negative=negative,
                        min_duration_s=duration)
        for atom in labels:
            shared_mods = {k: v for k, v in mods.items() if k in ('periodic', 'continuous')}
            child = self.formula(atom, a, b, None, shared_mods)
            if atom == 'steady' and label in ('cruise', 'return_cruise'):
                self.nodes[-1]['min_duration_s'] = 60
                self.nodes[-1]['modifiers']['profile'] = 'short_band'
            self.edge(op, child, node['id'], a, b)
        return node['id']


def parse_option(text, start, span, stem='', *, height_staging=True):
    """Return the phrase graph, top-level stages and source-aligned residuals."""
    pieces = [unicodedata.normalize('NFKC', char) for char in text]
    normalized = ''.join(pieces)
    graph = Graph(text, [i for i, piece in enumerate(pieces) for _ in piece])
    used = [False] * len(normalized)
    errors = []
    try:
        anchors = anchors_for(normalized, start, span)
    except ValueError:
        anchors = []
        errors.append(dict(kind='unparsed', reason='invalid_time_anchor', **graph.source(0, len(normalized))))
    for pattern in (CLOCK, RELATIVE_WINDOW):
        for hit in pattern.finditer(normalized):
            used[hit.start():hit.end()] = [True] * len(hit[0])
    hits = list(PHRASE.finditer(normalized))
    for hit in hits:
        used[hit.start():hit.end()] = [True] * len(hit[0])
    bridges = [normalized[a.end():b.start()] for a, b in zip(hits, hits[1:])]
    structural = [''.join(' ' if used[i] else normalized[i] for i in range(a.end(), b.start()))
                  for a, b in zip(hits, hits[1:])]
    transitions = [next(iter(ORDER.finditer(bridge)), None) for bridge in structural]
    height_context = bool(height_staging and re.search(r'高度层|各阶段的高度|高度变化|高度分段|高度阶段', stem)
                          and not re.search(r'平面|航向|速度', stem))
    references = ('orbit', 'referenced_arc', 'approach', 'circuit', 'ground_roll')
    tokens, connectors, markers = [], [], []
    for i, hit in enumerate(hits):
        prev_end = hits[i-1].end() if i else 0
        next_start = hits[i+1].start() if i+1 < len(hits) else len(normalized)
        prev_bridge = bridges[i-1] if i else normalized[:hit.start()]
        next_bridge = bridges[i] if i+1 < len(hits) else normalized[hit.end():]
        separators = list(re.finditer(rf'{ORDER.pattern}|{SEPARATE.pattern}|{OR.pattern}', prev_bridge))
        left = prev_end + (separators[-1].end() if separators else 0)
        boundary = re.search(rf'{ORDER.pattern}|{SEPARATE.pattern}|{OR.pattern}',
                             structural[i] if i+1 < len(hits) else next_bridge)
        right = hit.end() + (boundary.start() if boundary else len(next_bridge))
        clause = normalized[left:right]
        label = hit.lastgroup
        height_hold = height_context and label == 'cruise' and hit[0].endswith('巡航保持')
        if height_hold:
            label = 'level'
        ref = reference_for(clause) if label in references else None
        if ref:
            for pattern in (AREA, LAT_LON, COORDS, DISTANCE):
                for m in pattern.finditer(clause):
                    used[left+m.start():left+m.end()] = [True] * len(m[0])
        mods = modifiers(clause, left, used, label)
        # Qualifiers may be inside a matched alias rather than in the unconsumed text.
        if label == 'turn' and TURN.fullmatch(hit[0]):
            mods['turn_direction'] = hit[0]
        if label == 'parallel_return' and '地面' in hit[0]:
            mods['ground_only'] = True
        if label in ('speed_step', 'alt_step'):
            if re.search(r'上升|升速|升高|爬升|加速', hit[0]):
                mods['step_direction'] = 1
            elif re.search(r'下降|降速|降低|回落|减速', hit[0]):
                mods['step_direction'] = 0
        if label in references:
            if ref:
                mods['reference'] = ref
            elif label == 'referenced_arc' or REFERENCE_WORD.search(clause):
                mods['reference'] = {'problem': 'missing_reference'}
        if label == 'ground_roll' and hit[0] != '滑跑':
            mods['roll_phase'] = 'outbound' if hit[0].startswith('起飞') else 'arrival'
        if label == 'touchdown' and hit[0] == '着陆':
            mods['landing_phase'] = True
        scope = local_scope(normalized, hit, anchors, None)
        if scope is None and re.search(r'全程|贯穿|始终', clause):
            scope = span
        window = [scope.start, scope.end] if scope else None
        for item in mods.get('numeric', ()):
            a,b = item.pop('normalized_span')
            item.update(graph.source(a,b))
        root = graph.formula(label, hit.start(), hit.end(), window, mods,
                             negative=bool(NEGATIVE.search(normalized[left:hit.start()])))
        if height_hold:
            graph.nodes[-1]['min_duration_s'] = 60
        if i:
            trans = transitions[i-1]
            if trans or (FIRST.search(normalized[:hits[0].start()]) and re.search(r'(?<!前)后\s*$', prev_bridge)):
                connector = 'BEFORE'
            elif SEPARATE.search(prev_bridge) or (',' in prev_bridge and any(
                    a.first >= prev_end and a.last <= hit.start() for a in anchors)):
                connector = 'SEPARATE'
            else:
                connector = 'OR' if OR.search(prev_bridge) else 'AND'
            connectors.append(connector)
        tokens.append((root, hit.start(), hit.end()))
        if FIRST.search(prev_bridge) or re.search(r'阶段\s*[一1](?!\d)', prev_bridge):
            markers.append(('FIRST', root, prev_end, hit.start()))
        if LAST.search(prev_bridge):
            markers.append(('LAST', root, prev_end, hit.start()))
    roots, links = join_stages(graph, tokens, connectors)
    parent = {edge['source']: edge['target'] for edge in graph.edges if edge['relation'] in ('AND', 'OR')}
    def stage(node):
        while node in parent:
            node = parent[node]
        return node

    for a, b, lo, hi in links:
        graph.edge('BEFORE', stage(a), stage(b), lo, hi)
    complete = bool(links and (COMPLETE.search(stem) or re.search(STAGE, normalized)))
    if complete:
        markers.extend((rel, node, 0, 0) for rel, node in (('FIRST', roots[0]), ('LAST', roots[-1])))
    seen = set()
    for rel, node, lo, hi in markers:
        key = rel, stage(node)
        if key not in seen:
            graph.edge(rel, key[1], None, lo, hi)
            seen.add(key)
    remainder = ''.join(' ' if mark else char for char, mark in zip(normalized, used, strict=True))
    last = 0
    for filler in list(FILLER.finditer(remainder)) + [None]:
        stop = filler.start() if filler else len(remainder)
        if remainder[last:stop].strip():
            errors.append(dict(kind='unparsed', reason='unsupported_option_text', **graph.source(last, stop)))
        last = filler.end() if filler else stop
    if not hits and not errors:
        errors.append(dict(kind='unparsed', reason='no_recognized_behavior', **graph.source(0, len(normalized))))
    result = dict(nodes=graph.nodes, edges=graph.edges, roots=roots, complete=complete, unparsed=errors)
    if height_context and links and all(node['label'] in ('climb', 'descent', 'level')
                                        for node in graph.nodes if node['id'] in roots):
        result['height_sequence'] = True
    return result


def join_stages(graph, tokens, connectors):
    """Reduce same-stage conjunctions before alternatives, then connect stages."""
    def group(parts, relation):
        if len(parts) == 1:
            return parts[0]
        a,b = parts[0][1],parts[-1][2]
        node = graph.add('formula', 'alternative' if relation=='OR' else 'simultaneous', a,b,
                         window_s=None, modifiers={}, negative=False, min_duration_s=0)
        for key,lo,hi in parts:
            graph.edge(relation,key,node['id'],lo,hi)
        return node['id'],a,b

    if not tokens:
        return [],[]
    stages, bridges, conjunction, alternatives = [], [], [tokens[0]], []
    for operator, token in zip([*connectors, 'END'], [*tokens[1:], None], strict=True):
        if operator == 'AND':
            conjunction.append(token)
            continue
        alternatives.append(group(conjunction,'AND'))
        conjunction = [token]
        if operator != 'OR':
            stages.append(group(alternatives,'OR'))
            alternatives = []
            if operator != 'END':
                bridges.append(operator)
    links = [(a[0],b[0],a[2],b[1]) for op,a,b in zip(bridges,stages,stages[1:]) if op=='BEFORE']
    return [item[0] for item in stages], links
