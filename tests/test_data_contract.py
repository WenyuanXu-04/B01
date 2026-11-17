"""Synthetic contract tests; no official sample answers are used."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from b01.data.readers import (CSV_COLUMNS, QUESTION_FILES, DataFormatError,
    iter_csv_tracks, iter_questions, make_context, read_manifest)
from b01.data.schemas import DatasetContext
from b01.data.validation import Diagnostics, inspect_stage, main, validate_trajectory


class DataContractTests(unittest.TestCase):
    """Exercise precision, provenance, malformed inputs and release isolation."""

    def setUp(self):
        """Create independent temporary inputs, never official test files."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stage = self.root / "stage1"
        (self.stage / "task1").mkdir(parents=True)
        (self.stage / "task2").mkdir()
        self.context = DatasetContext("stage1", "synthetic-version")

    def sample(self, identifier="segment-test"):
        """Return a small unlabeled question crossing a UTC date boundary."""
        return {"样本编号": identifier, "航迹数据": {
            "航迹编号": "synthetic-track", "起始时间": "2026-01-01T23:59:59.900000Z",
            "点位序列": [{"时间戳": 0.25, "经度": 118.1, "纬度": 30,
                "高度": None, "速度": 0, "航向角": 360}]},
            "文本指令": "Synthetic format test; no answer is specified."}

    def write_questions(self, kind, items):
        """Write synthetic JSONL using official field spellings."""
        path = self.stage / QUESTION_FILES[kind]
        path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in items),
                        encoding="utf-8")
        return path

    def read_one(self, item=None):
        """Read a single synthetic task-one input."""
        self.write_questions("segment", [self.sample() if item is None else item])
        return next(iter_questions(self.stage, self.context, "segment"))

    def write_csv(self, rows, header=CSV_COLUMNS):
        """Write simple synthetic records with explicit timestamp order."""
        path = self.stage / "task2/02_tracks.csv"
        path.write_text(",".join(header) + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
        return path

    def populate(self):
        """Create all required files for a miniature end-to-end inspection."""
        self.write_questions("segment", [self.sample("s")])
        self.write_questions("region", [{**self.sample("r"), "区域": []}])
        self.write_questions("retrieval", [{"样本编号": "q", "文本查询": "synthetic query",
                                           "区域": [], "top_k": 15}])
        self.write_csv(["t,2026-01-01T00:00:00Z,118,30,,0"])

    def test_exact_decimal_null_zero_and_optional_unit(self):
        """Keep a long decimal literal exact and null distinct from zero."""
        item = self.sample()
        item["航迹数据"]["点位序列"][0]["经度"] = "EXACT"
        path = self.write_questions("segment", [item])
        path.write_text(path.read_text(encoding="utf-8").replace(
            '"EXACT"', "118.1234567890123456789012345"), encoding="utf-8")
        q = next(iter_questions(self.stage, self.context, "segment"))
        point = q.trajectory.observations[0]
        self.assertEqual(point.longitude, Decimal("118.1234567890123456789012345"))
        self.assertEqual(point.validity_mask, (False, True, True))
        self.assertEqual(point.speed_mps, Decimal(0))
        self.assertEqual(q.trajectory.unit_source, "release_readme")
        self.assertEqual(q.source.line, 1)

    def test_relative_seconds_cross_day(self):
        """Do not interpret a relative offset as a local wall-clock time."""
        q = self.read_one()
        self.assertEqual(q.trajectory.time_at(q.trajectory.observations[0]).isoformat(),
                         "2026-01-02T00:00:00.150000+00:00")

    def test_submicrosecond_offset_is_not_silently_rounded(self):
        """Keep precise offsets but reject lossy datetime conversion."""
        tr = self.read_one().trajectory
        pt = replace(tr.observations[0], offset_seconds=Decimal("0.0000001"))
        with self.assertRaisesRegex(ValueError, "sub-microsecond"):
            tr.time_at(pt)

    def test_release_and_version_namespaces(self):
        """Repeated IDs from different releases never share cache keys."""
        self.assertNotEqual(self.context.key("same"),
                            DatasetContext("stage2", self.context.version).key("same"))
        self.assertNotEqual(self.context.key("same"),
                            DatasetContext("stage1", "new-version").key("same"))

    def test_query_and_polygon_aliases(self):
        """Support both PDF and release spellings without vertex-count assumptions."""
        for field in ["文本查询", "文本指令"]:
            q = {"样本编号": "q", field: "query", "top_k": 13,
                 "区域": [{"区域编号": "a", "类型": "多边形",
                           "边界": [[0, 0], [1, 0], [1, 1], [0, 1]]}]}
            self.write_questions("retrieval", [q])
            parsed = next(iter_questions(self.stage, self.context, "retrieval"))
            self.assertEqual(parsed.instruction_field, field)
            self.assertEqual(parsed.regions[0].coordinate_field, "边界")
            self.assertEqual(parsed.top_k, 13)

    def test_conflicting_query_aliases_are_rejected(self):
        """Never silently choose between two different instructions."""
        self.write_questions("retrieval", [{"样本编号": "q", "文本查询": "one",
                                           "文本指令": "two", "top_k": 10}])
        with self.assertRaisesRegex(DataFormatError, "conflicting aliases"):
            list(iter_questions(self.stage, self.context, "retrieval"))

    def test_conflicting_polygon_aliases_are_rejected(self):
        """Reject ambiguous coordinates before geometry is attempted."""
        q = self.sample()
        q["区域"] = [{"区域编号": "a", "类型": "多边形", "坐标": [[0, 0]],
                      "边界": [[1, 1]]}]
        with self.assertRaisesRegex(DataFormatError, "conflicting aliases"):
            self.read_one(q)

    def test_reject_nonstandard_and_duplicate_json(self):
        """NaN and duplicate keys must not silently alter source meaning."""
        path = self.stage / QUESTION_FILES["segment"]
        for raw in ['{"x": NaN}', '{"样本编号":"a","样本编号":"b"}']:
            with self.subTest(raw=raw):
                path.write_text(raw + "\n", encoding="utf-8")
                with self.assertRaises(DataFormatError):
                    list(iter_questions(self.stage, self.context, "segment"))

    def test_reject_bool_as_number_and_numeric_string(self):
        """Do not coerce JSON booleans or strings to observed numbers."""
        for value in [True, "118.2"]:
            q = self.sample()
            q["航迹数据"]["点位序列"][0]["经度"] = value
            with self.subTest(value=value), self.assertRaises(DataFormatError):
                self.read_one(q)

    def test_reject_naive_time_and_submicrosecond_absolute_time(self):
        """Require timezone context and avoid silent timestamp truncation."""
        for time in ["2026-01-01T00:00:00", "2026-01-01T00:00:00.0000001Z"]:
            q = self.sample()
            q["航迹数据"]["起始时间"] = time
            with self.subTest(time=time), self.assertRaises(DataFormatError):
                self.read_one(q)

    def test_reject_unsupported_unit(self):
        """Unit mismatch must be explicit rather than silently treated as m/s."""
        q = self.sample()
        q["航迹数据"]["速度单位"] = "km/h"
        with self.assertRaisesRegex(DataFormatError, "unsupported speed unit"):
            self.read_one(q)

    def test_heading_360_valid_and_negative_speed_retained(self):
        """Report a negative speed without deleting the source observation."""
        q = self.sample()
        q["航迹数据"]["点位序列"][0]["速度"] = -1
        tr = self.read_one(q).trajectory
        result = validate_trajectory(tr)
        self.assertFalse(result["diagnostics"]["errors"])
        self.assertEqual(result["statistics"]["negative_speed"], 1)
        self.assertEqual(tr.observations[0].speed_mps, Decimal(-1))

    def test_csv_stable_sort_duplicates_missing_and_source_rows(self):
        """Retain conflicting and exact duplicate points through stable sorting."""
        self.write_csv([
            "t,2026-01-01T00:00:02Z,118,30,,0",
            "t,2026-01-01T00:00:00Z,118,30,0,",
            "t,2026-01-01T00:00:02Z,118,30,,5",
            "t,2026-01-01T00:00:02Z,118,30,,5"])
        tr = next(iter_csv_tracks(self.stage, self.context))
        self.assertEqual([p.source_row for p in tr.observations], [2, 3, 4, 5])
        self.assertEqual([p.source_row for p in tr.sorted_observations], [3, 2, 4, 5])
        self.assertIsNone(tr.observations[0].altitude_m)
        self.assertIsNone(tr.observations[1].speed_mps)
        stats = validate_trajectory(tr)["statistics"]
        self.assertEqual(stats["rows"], 4)
        self.assertEqual(stats["raw_time_descents"], 1)
        self.assertEqual(stats["duplicate_timestamps"], 2)
        self.assertEqual(stats["exact_duplicate_rows"], 1)
        self.assertEqual(stats["conflicting_timestamp_rows"], 1)

    def test_csv_time_offsets_ignore_decimal_context(self):
        """CSV relative seconds retain microseconds under low caller precision."""
        self.write_csv([
            "t,2026-01-01T00:00:00Z,118,30,0,0",
            "t,2026-01-01T03:25:45.123456Z,118,30,0,0"])
        with localcontext() as ctx:
            ctx.prec = 3
            tr = next(iter_csv_tracks(self.stage, self.context))
        self.assertEqual(tr.observations[1].offset_seconds, Decimal("12345.123456"))

    def test_csv_noncontiguous_ids_fail_instead_of_split(self):
        """Explicitly reject unsupported ID grouping instead of corrupting tracks."""
        self.write_csv([f"{tid},2026-01-01T00:00:00Z,118,30,0,0" for tid in ["a", "b", "a"]])
        with self.assertRaisesRegex(DataFormatError, "noncontiguous"):
            list(iter_csv_tracks(self.stage, self.context))

    def test_csv_reject_header_row_width_and_nonfinite(self):
        """Reject malformed CSV before results can look valid."""
        for rows, header in [
            (["a,2026-01-01T00:00:00Z,118,30,0"], CSV_COLUMNS),
            (["a,2026-01-01T00:00:00Z,118,30,0,NaN"], CSV_COLUMNS),
            (["a,2026-01-01T00:00:00Z,118,30,0,0"], ("航迹编号",) * 6),
        ]:
            self.write_csv(rows, header)
            with self.assertRaises(DataFormatError):
                list(iter_csv_tracks(self.stage, self.context))

    def test_positive_top_k_is_required_and_not_fixed_at_ten(self):
        """Reject invalid counts but preserve valid per-question requested counts."""
        for count in [0, -1, True, "10"]:
            self.write_questions("retrieval", [{"样本编号": "q", "文本查询": "query", "top_k": count}])
            with self.subTest(count=count), self.assertRaises(DataFormatError):
                list(iter_questions(self.stage, self.context, "retrieval"))

    def test_manifest_version_changes_when_input_changes(self):
        """Content changes invalidate caches even within the same stage."""
        self.populate()
        before = read_manifest(self.stage)
        a = make_context("stage1", before)
        self.write_questions("segment", [self.sample("changed")])
        b = make_context("stage1", read_manifest(self.stage))
        self.assertNotEqual(a.version, b.version)

    def test_unknown_release_requires_explicit_unit_policy(self):
        """Do not silently apply stage2 conventions to an unknown release."""
        with self.assertRaises(DataFormatError):
            make_context("future", [])

    def test_inspection_is_read_only_and_does_not_load_answers(self):
        """An end-to-end report counts inputs, not answer values or predictions."""
        self.populate()
        before = read_manifest(self.stage)
        report = inspect_stage(self.stage, "stage1")
        self.assertEqual(report["question_count"], 3)
        self.assertEqual(report["tracks"]["rows"], 1)
        self.assertEqual(report["diagnostics"]["errors"], {})
        self.assertTrue(report["sources_unchanged"])
        self.assertEqual(before, read_manifest(self.stage))
        self.assertNotIn("结果", json.dumps(report, ensure_ascii=False))

    def test_duplicate_question_ids_across_task_files_are_errors(self):
        """Enforce a stage-wide output identity, not just per-file uniqueness."""
        self.populate()
        self.write_questions("region", [{**self.sample("s"), "区域": []}])
        report = inspect_stage(self.stage, "stage1")
        self.assertEqual(report["status"], "invalid")
        self.assertEqual(report["diagnostics"]["errors"]["duplicate_sample_id"], 1)

    def test_cli_refuses_output_inside_raw_root(self):
        """A mistaken output path cannot overwrite raw input files."""
        self.populate()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main(["--data-root", str(self.root), "--stage", "stage1", "--output",
                  str(self.stage / "report.json")])
        self.assertEqual(exc.exception.code, 2)
        self.assertFalse((self.stage / "report.json").exists())

    def test_cli_records_read_failures_and_nonzero_exit(self):
        """A missing source cannot produce a successful-looking report."""
        output = self.root.parent / (self.root.name + "-report.json")
        self.addCleanup(lambda: output.unlink(missing_ok=True))
        with contextlib.redirect_stderr(io.StringIO()):
            code = main(["--data-root", str(self.root), "--stage", "stage1", "--output", str(output)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["stages"]["stage1"]["status"], "read_failed")


if __name__ == "__main__":
    unittest.main()
