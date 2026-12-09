"""Check that raw evidence and negative responses survive the P17 probe (@req REQ-49)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

from b01.tools.kinematics import Sample, Span, TrackSeries

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from p17_raw_probe import _segment, decode


class RawProbeTests(unittest.TestCase):
    def test_negative_response_needs_no_invented_window(self):
        negative = {"verdict": "no", "checks": [{"item": "起始日期", "state": "no",
                                                  "windows": [], "note": "UTC 日期不同"}]}
        envelope = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(negative)}}]}
        self.assertEqual(decode(envelope), negative)

    def test_gap_preserves_missing_statistics_and_exact_time_bounds(self):
        track = TrackSeries([Sample(0, 10, 20, 4000, 50), Sample(240, 10.1, 20.1, 4300, 70)])
        self.assertEqual(_segment(track, Span(0, 240)), [0, 240, None, None, [None] * 4, None, None])


if __name__ == "__main__":
    unittest.main()
