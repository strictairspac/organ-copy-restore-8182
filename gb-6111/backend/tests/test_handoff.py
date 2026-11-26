import base64
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from domain import handoff  # noqa: E402
from domain.fixtures import BASE_RECORDS  # noqa: E402


def build(payload, designated=None, defect=None, damage=None):
    designated = list(payload["requested"]) if designated is None else list(designated)
    selected = set(designated)
    organ_ids = {row["organ_id"] for row in payload["visits"] if row["visit_id"] in selected}
    contents = {
        "organs": handoff.write_segment(handoff.COLUMNS["organs"], sorted(
            (row for row in payload["organs"] if row["organ_id"] in organ_ids),
            key=lambda row: row["organ_id"])),
        "visits": handoff.write_segment(handoff.COLUMNS["visits"], sorted(
            (row for row in payload["visits"] if row["visit_id"] in selected),
            key=lambda row: row["visit_id"])),
        "readings": handoff.write_segment(handoff.COLUMNS["readings"], sorted(
            (row for row in payload["readings"] if row["visit_id"] in selected),
            key=lambda row: row["reading_id"])),
    }
    package = handoff.build_package("CASE-T", designated, contents)
    credential = handoff.issue_credential(payload, "CASE-T")
    if damage:
        handoff.damage(package, damage)
    if defect:
        handoff.tamper(package, payload, defect)
    return package, credential, designated


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.payload = copy.deepcopy({**BASE_RECORDS, "requested": ["W-1131", "W-1138"]})

    def verify(self, package, credential, designated):
        report = handoff.verify(package, credential, designated)
        leaks = handoff.scope_violations(self.payload, designated, package)
        return report, leaks

    def test_clean_package_accepted(self):
        package, credential, designated = build(self.payload)
        report, leaks = self.verify(package, credential, designated)
        self.assertTrue(report["accepted"], report)
        self.assertEqual(report["involved_visits"], [])
        self.assertEqual(leaks, [])

    def test_damage_blocks_before_import(self):
        package, credential, designated = build(self.payload, damage="readings")
        report, _ = self.verify(package, credential, designated)
        self.assertFalse(report["accepted"])
        self.assertIn("segment_digest", [issue["kind"] for issue in report["issues"]])

    def test_missing_visit_names_work_order(self):
        package, credential, designated = build(self.payload, defect={"defect": "missing_visit", "visit_id": "W-1131"})
        report, _ = self.verify(package, credential, designated)
        self.assertFalse(report["accepted"])
        self.assertEqual(report["involved_visits"], ["W-1131"])

    def test_smuggled_visit_names_work_order_and_leaks(self):
        package, credential, designated = build(self.payload, defect={"defect": "smuggled_visit", "visit_id": "W-1126"})
        report, leaks = self.verify(package, credential, designated)
        self.assertFalse(report["accepted"])
        self.assertEqual(report["involved_visits"], ["W-1126"])
        self.assertTrue(any("W-1126" in leak["detail"] for leak in leaks))

    def test_missing_reading_names_work_order_even_when_digests_recomputed(self):
        package, credential, designated = build(
            self.payload, defect={"defect": "missing_reading", "visit_id": "W-1131", "reading_id": "D-3"})
        report = handoff.verify(package, credential, designated)
        # 段摘要被 tamper 重算自洽，拒收仍来自凭据比对。
        self.assertNotIn("segment_digest", [issue["kind"] for issue in report["issues"]])
        self.assertFalse(report["accepted"])
        self.assertIn("W-1131", report["involved_visits"])
        self.assertTrue(any(issue["kind"] == "missing_reading" for issue in report["issues"]))

    def test_substituted_visit_digest_consistent_still_rejected(self):
        package, credential, designated = build(self.payload, defect={"defect": "substituted_visit", "visit_id": "W-1138"})
        # 段摘要被 tamper 重算，交卷包自洽；拒收完全来自凭据比对。
        self.assertNotIn("segment_digest", [issue["kind"] for issue in handoff.verify(package, credential, designated)["issues"]])
        report = handoff.verify(package, credential, designated)
        self.assertFalse(report["accepted"])
        self.assertEqual(report["involved_visits"], ["W-1138"])
        self.assertIn("substituted_visit", [issue["kind"] for issue in report["issues"]])

    def test_substituted_organ_attributed_to_work_order(self):
        package, credential, designated = build(self.payload, defect={"defect": "substituted_organ", "visit_id": "W-1131"})
        report = handoff.verify(package, credential, designated)
        self.assertFalse(report["accepted"])
        self.assertEqual(report["involved_visits"], ["W-1131"])

    def test_missing_credential_cannot_self_certify(self):
        package, _, designated = build(self.payload)
        report = handoff.verify(package, None, designated)
        self.assertFalse(report["accepted"])
        self.assertEqual(report["issues"][0]["kind"], "credential")

    def test_designated_from_credential_not_package(self):
        # 交卷包声明只送 W-1131，但馆方指定两张单；以凭据侧为契约。
        package, credential, _ = build(self.payload, designated=["W-1131"])
        report = handoff.verify(package, credential)
        self.assertFalse(report["accepted"])
        self.assertIn("W-1138", report["involved_visits"])

    def test_credential_contains_no_body_text(self):
        _, credential, _ = build(self.payload)
        text = handoff.canonical_json(credential).decode()
        for fragment in ("441 Hz", "橡山礼堂管风琴", "压力读数"):
            self.assertNotIn(fragment, text)

    def test_unselected_identifiers_absent_from_package(self):
        package, _, designated = build(self.payload)
        raw = handoff.canonical_json(package).decode()
        for identifier in ("W-1126", "W-1142", "D-1", "D-5", "ORG-31"):
            self.assertNotIn(identifier, raw)

    def test_truncated_designated_subset_accepted(self):
        # 上限截断：凭据登记 3 张，本批只交前 2 张；按批次实际指定单号核对即受理。
        payload = copy.deepcopy({**BASE_RECORDS, "requested": ["W-1131", "W-1138", "W-1126"]})
        package, credential, _ = build(payload, designated=["W-1131", "W-1138"])
        report = handoff.verify(package, credential, ["W-1131", "W-1138"])
        self.assertTrue(report["accepted"], report)
        self.assertEqual(handoff.scope_violations(payload, ["W-1131", "W-1138"], package), [])

    def test_payload_changed_after_credential_rejected(self):
        package, credential, designated = build(self.payload)
        altered = copy.deepcopy(credential)
        # 源卷登记后若被改动，凭据仍指向原值；交卷包按新值生成应被识别。
        altered["visits"]["W-1138"]["digest"] = "0" * 64
        report = handoff.verify(package, altered, designated)
        self.assertFalse(report["accepted"])
        self.assertIn("W-1138", report["involved_visits"])

    def test_case_code_mismatch_rejected(self):
        package, credential, designated = build(self.payload)
        credential = copy.deepcopy(credential)
        credential["case_code"] = "CASE-OTHER"
        report = handoff.verify(package, credential, designated)
        self.assertFalse(report["accepted"])
        self.assertIn("case_mismatch", [issue["kind"] for issue in report["issues"]])

    def test_extra_reading_smuggled_under_selected_visit_rejected(self):
        # 在入选工单下多塞一条凭据里没有的测记。
        package, credential, _ = build(self.payload)
        rows = handoff.read_segment(handoff.segment_bytes(package, "readings"), handoff.COLUMNS["readings"])
        rows.append({"reading_id": "D-X", "visit_id": "W-1131", "detail": "夹带"})
        data = handoff.write_segment(handoff.COLUMNS["readings"], rows)
        package["segments"]["readings"]["content"] = base64.b64encode(data).decode()
        package["segments"]["readings"]["digest"] = handoff.digest(data)
        package["segments"]["readings"]["row_count"] = len(rows)
        report = handoff.verify(package, credential)
        self.assertFalse(report["accepted"])
        self.assertIn("W-1131", report["involved_visits"])
        self.assertIn("smuggled_reading", [issue["kind"] for issue in report["issues"]])

    def test_missing_visit_reports_single_cause(self):
        package, credential, designated = build(self.payload, defect={"defect": "missing_visit", "visit_id": "W-1138"})
        report = handoff.verify(package, credential, designated)
        self.assertEqual(report["involved_visits"], ["W-1138"])
        self.assertEqual([issue["kind"] for issue in report["issues"]], ["missing_visit"])

    def test_smuggled_visit_reports_single_cause(self):
        package, credential, designated = build(self.payload, defect={"defect": "smuggled_visit", "visit_id": "W-1126"})
        report = handoff.verify(package, credential, designated)
        self.assertEqual(report["involved_visits"], ["W-1126"])
        self.assertEqual([issue["kind"] for issue in report["issues"]], ["smuggled_visit"])

    def test_missing_organ_attributed_to_visit(self):
        package, credential, designated = build(self.payload, defect={"defect": "missing_organ", "visit_id": "W-1131"})
        report = handoff.verify(package, credential, designated)
        self.assertEqual(report["involved_visits"], ["W-1131"])
        self.assertIn("missing_organ", [issue["kind"] for issue in report["issues"]])

    def test_round_trip_restore_matches(self):
        package, credential, designated = build(self.payload)
        tables = handoff.restore_tables(package)
        self.assertEqual(len(tables["visits"]), 2)
        self.assertEqual(len(tables["readings"]), 3)
        self.assertEqual({row["organ_id"] for row in tables["organs"]}, {"ORG-17", "ORG-22"})


if __name__ == "__main__":
    unittest.main()
