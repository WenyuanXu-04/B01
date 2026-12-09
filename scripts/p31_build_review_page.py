"""Generate an offline P31 review page from a list or a document with a cases list."""

# @req REQ-55
import argparse
from html import escape
import json
import math
from pathlib import Path
import re


TEMPLATE = Path(__file__).with_name('p31_review_page.html')
REVIEW_VERSION = 2


def is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def public_cases(document):
    cases = document.get('cases') if isinstance(document, dict) else document
    if not isinstance(cases, list) or not cases:
        raise ValueError('Expected a nonempty case list')

    seen = set()
    public = []
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError('Case entries must be objects')
        case_id = case.get('case_id')
        if not isinstance(case_id, str) or not case_id.strip() or case_id in seen:
            raise ValueError('Case IDs must be nonempty and unique')
        seen.add(case_id)
        start, end = case.get('judge_start_s'), case.get('judge_end_s')
        if not is_number(start) or not is_number(end) or not math.isclose(end - start, 180, rel_tol=0, abs_tol=1e-8):
            raise ValueError(f'Invalid judge interval for {case_id}')

        points = {}
        for name in ('points', 'context_before_s', 'context_after_s'):
            rows = case.get(name, [])
            if not isinstance(rows, list) or (name == 'points' and not rows):
                raise ValueError(f'Invalid {name} list for {case_id}')
            for row in rows:
                if not isinstance(row, list) or len(row) < 5:
                    raise ValueError(f'Invalid point in {case_id} ({name})')
                t, alt, speed = row[0], row[3], row[4]
                if not is_number(t) or any(value is not None and not is_number(value) for value in (alt, speed)):
                    raise ValueError(f'Invalid time, altitude, or speed in {case_id} ({name})')
                # Main-window observations take precedence where context overlaps.
                points.setdefault(t, [t, alt, speed])
        public.append({
            'case_id': case_id,
            'judge_start_s': start,
            'judge_end_s': end,
            'points': [points[t] for t in sorted(points)],
        })
    return public


def script_json(value):
    return json.dumps(value, separators=(',', ':'), allow_nan=False).replace('<', r'\u003c')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True, help='new .html path')
    parser.add_argument('--title', required=True)
    parser.add_argument('--storage-key', required=True, help='browser storage key for this review batch')
    args = parser.parse_args()
    if args.out.suffix.lower() != '.html' or not args.title.strip() or not args.storage_key.strip():
        parser.error('Provide an .html output path, a nonempty title and a nonempty storage key')

    try:
        cases = public_cases(json.loads(args.cases.read_text(encoding='utf-8-sig')))
        substitutions = {
            'TITLE': escape(args.title, quote=False),
            'CASES': script_json(cases),
            'STORAGE_KEY': script_json(args.storage_key),
            'VERSION': str(REVIEW_VERSION),
        }
        template = TEMPLATE.read_text(encoding='utf-8')
        page = re.sub(r'@@(TITLE|CASES|STORAGE_KEY|VERSION)@@', lambda match: substitutions[match[1]], template)
        if any(word in page.lower() for word in ('auto', 'strata', 'icao', 'http')):
            raise ValueError('Rendered page contains a forbidden token')
        args.out.parent.mkdir(parents=True, exist_ok=True)
        output = args.out.open('x', encoding='utf-8', newline='\n')
        try:
            with output:
                output.write(page)
        except OSError:
            args.out.unlink(missing_ok=True)
            raise
    except (OSError, ValueError, OverflowError) as error:
        parser.exit(1, f'Page generation failed: {error}\n')

    print(f'{len(cases)} cases | {args.out.stat().st_size} bytes | {args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
