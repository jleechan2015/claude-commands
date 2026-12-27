"""Offline stdlib unit tests for .claude/skills/pdf/scripts/check_bounding_boxes.py."""

import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT_PATH = (
    Path(__file__).resolve().parent.parent
    / ".claude"
    / "skills"
    / "pdf"
    / "scripts"
    / "check_bounding_boxes.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("check_bounding_boxes", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stream(fields: list[dict]) -> io.StringIO:
    return io.StringIO(json.dumps({"form_fields": fields}))


def _make_field(
    description: str,
    label_box: list[float],
    entry_box: list[float],
    page_number: int = 1,
    entry_text: dict | None = None,
) -> dict:
    field = {
        "description": description,
        "page_number": page_number,
        "label_bounding_box": label_box,
        "entry_bounding_box": entry_box,
    }
    if entry_text is not None:
        field["entry_text"] = entry_text
    return field


class CheckBoundingBoxesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_module()

    def test_empty_form_fields_succeeds(self) -> None:
        messages = self.mod.get_bounding_box_messages(_stream([]))
        self.assertEqual(
            messages,
            ["Read 0 fields", "SUCCESS: All bounding boxes are valid"],
        )

    def test_valid_non_overlapping_field_succeeds(self) -> None:
        fields = [
            _make_field(
                "Full Name",
                label_box=[10, 10, 100, 30],
                entry_box=[110, 10, 300, 30],
                entry_text={"font_size": 12},
            )
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(messages[0], "Read 1 fields")
        self.assertEqual(messages[-1], "SUCCESS: All bounding boxes are valid")

    def test_touching_horizontal_and_vertical_edges_are_disjoint(self) -> None:
        fields = [
            _make_field(
                "First",
                label_box=[0, 0, 50, 20],
                entry_box=[50, 0, 150, 20],
            ),
            _make_field(
                "Second",
                label_box=[0, 20, 50, 40],
                entry_box=[50, 20, 150, 40],
            ),
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(
            messages,
            ["Read 2 fields", "SUCCESS: All bounding boxes are valid"],
        )

    def test_same_field_label_and_entry_intersection_fails(self) -> None:
        fields = [
            _make_field(
                "Signature",
                label_box=[10, 10, 100, 30],
                entry_box=[90, 10, 200, 30],
            )
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(len(messages), 2)
        self.assertIn(
            "FAILURE: intersection between label and entry bounding boxes for `Signature`",
            messages[1],
        )

    def test_cross_field_intersection_same_page_fails(self) -> None:
        fields = [
            _make_field(
                "City",
                label_box=[10, 10, 60, 30],
                entry_box=[70, 10, 160, 30],
            ),
            _make_field(
                "State",
                label_box=[150, 15, 200, 35],
                entry_box=[210, 15, 260, 35],
            ),
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(len(messages), 2)
        self.assertIn(
            "FAILURE: intersection between entry bounding box for `City`",
            messages[1],
        )
        self.assertIn("label bounding box for `State`", messages[1])

    def test_overlapping_coordinates_on_different_pages_succeed(self) -> None:
        fields = [
            _make_field("Page 1 Name", [10, 10, 50, 30], [60, 10, 200, 30], page_number=1),
            _make_field("Page 2 Name", [10, 10, 50, 30], [60, 10, 200, 30], page_number=2),
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(
            messages,
            ["Read 2 fields", "SUCCESS: All bounding boxes are valid"],
        )

    def test_entry_height_below_explicit_font_size_fails(self) -> None:
        fields = [
            _make_field(
                "Zip",
                label_box=[10, 10, 50, 30],
                entry_box=[60, 10, 120, 20],
                entry_text={"font_size": 12},
            )
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(len(messages), 2)
        self.assertIn(
            "FAILURE: entry bounding box height (10) for `Zip` is too short",
            messages[1],
        )
        self.assertIn("font size: 12", messages[1])

    def test_entry_height_equal_to_font_size_succeeds(self) -> None:
        fields = [
            _make_field(
                "Exact",
                label_box=[10, 10, 50, 30],
                entry_box=[60, 10, 120, 22],
                entry_text={"font_size": 12},
            )
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(
            messages,
            ["Read 1 fields", "SUCCESS: All bounding boxes are valid"],
        )

    def test_default_font_size_is_14_when_omitted_from_entry_text(self) -> None:
        fields = [
            _make_field(
                "DefaultFont",
                label_box=[10, 10, 50, 30],
                entry_box=[60, 10, 120, 23],
                entry_text={},
            )
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(len(messages), 2)
        self.assertIn("height (13)", messages[1])
        self.assertIn("font size: 14", messages[1])

    def test_entry_without_entry_text_skips_height_check(self) -> None:
        fields = [
            _make_field(
                "NoText",
                label_box=[10, 10, 50, 30],
                entry_box=[60, 10, 120, 12],
            )
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(
            messages,
            ["Read 1 fields", "SUCCESS: All bounding boxes are valid"],
        )

    def test_aborts_after_20_messages_on_intersections(self) -> None:
        # 25 identical fields produce far more than 20 pairwise intersection failures.
        fields = [
            _make_field(f"Overlap{i}", [0, 0, 100, 20], [0, 0, 100, 20])
            for i in range(25)
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(len(messages), 21)
        self.assertEqual(
            messages[-1],
            "Aborting further checks; fix bounding boxes and try again",
        )

    def test_aborts_after_20_messages_on_short_entries(self) -> None:
        fields = [
            _make_field(
                f"Short{i}",
                label_box=[0, i * 30, 40, i * 30 + 20],
                entry_box=[50, i * 30, 150, i * 30 + 5],
                entry_text={"font_size": 12},
            )
            for i in range(22)
        ]
        messages = self.mod.get_bounding_box_messages(_stream(fields))
        self.assertEqual(len(messages), 21)
        self.assertEqual(
            messages[-1],
            "Aborting further checks; fix bounding boxes and try again",
        )

    def test_cli_usage_and_valid_file(self) -> None:
        bad = subprocess.run(
            [sys.executable, str(SCRIPT_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad.returncode, 1)
        self.assertIn("Usage: check_bounding_boxes.py [fields.json]", bad.stdout)

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tmp:
            json.dump(
                {
                    "form_fields": [
                        _make_field("Email", [0, 0, 40, 20], [50, 0, 200, 20])
                    ]
                },
                tmp,
            )
            tmp_path = Path(tmp.name)
        try:
            good = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), str(tmp_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(good.returncode, 0)
            self.assertIn("Read 1 fields", good.stdout)
            self.assertIn("SUCCESS: All bounding boxes are valid", good.stdout)
        finally:
            tmp_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
