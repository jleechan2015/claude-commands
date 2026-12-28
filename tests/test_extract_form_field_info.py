"""Offline stdlib unit tests for .claude/skills/pdf/scripts/extract_form_field_info.py."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / ".claude" / "skills" / "pdf" / "scripts" / "extract_form_field_info.py"


def _load_module():
    fake_pypdf = types.ModuleType("pypdf")
    fake_pypdf.PdfReader = object
    spec = importlib.util.spec_from_file_location("extract_form_field_info", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"pypdf": fake_pypdf}):
        spec.loader.exec_module(module)
    return module


mod = _load_module()


class _FakeReader:
    def __init__(self, fields, pages):
        self._fields = fields
        self.pages = pages

    def get_fields(self):
        return self._fields


class TestGetFullAnnotationFieldId(unittest.TestCase):
    def test_single_field(self):
        self.assertEqual(mod.get_full_annotation_field_id({"/T": "first_name"}), "first_name")

    def test_nested_parents(self):
        ann = {
            "/T": "zip",
            "/Parent": {
                "/T": "address",
                "/Parent": {"/T": "applicant"},
            },
        }
        self.assertEqual(mod.get_full_annotation_field_id(ann), "applicant.address.zip")

    def test_skips_missing_intermediate_name(self):
        ann = {
            "/T": "city",
            "/Parent": {
                "/Parent": {"/T": "applicant"},
            },
        }
        self.assertEqual(mod.get_full_annotation_field_id(ann), "applicant.city")

    def test_empty_or_none(self):
        self.assertIsNone(mod.get_full_annotation_field_id({}))
        self.assertIsNone(mod.get_full_annotation_field_id(None))


class TestMakeFieldDict(unittest.TestCase):
    def test_text_field(self):
        result = mod.make_field_dict({"/FT": "/Tx"}, "name")
        self.assertEqual(result, {"field_id": "name", "type": "text"})

    def test_checkbox_with_off_second(self):
        result = mod.make_field_dict({"/FT": "/Btn", "/_States_": ["/Yes", "/Off"]}, "agree")
        self.assertEqual(
            result,
            {
                "field_id": "agree",
                "type": "checkbox",
                "checked_value": "/Yes",
                "unchecked_value": "/Off",
            },
        )

    def test_checkbox_with_off_first(self):
        result = mod.make_field_dict({"/FT": "/Btn", "/_States_": ["/Off", "/On"]}, "opt_in")
        self.assertEqual(result["checked_value"], "/On")
        self.assertEqual(result["unchecked_value"], "/Off")

    def test_checkbox_without_off_warns(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = mod.make_field_dict({"/FT": "/Btn", "/_States_": ["/A", "/B"]}, "weird_cb")
        self.assertEqual(result["checked_value"], "/A")
        self.assertEqual(result["unchecked_value"], "/B")
        self.assertIn("Unexpected state values", buf.getvalue())
        self.assertIn("weird_cb", buf.getvalue())

    def test_checkbox_with_unexpected_state_count(self):
        result = mod.make_field_dict({"/FT": "/Btn", "/_States_": ["/Only"]}, "single")
        self.assertEqual(result, {"field_id": "single", "type": "checkbox"})

    def test_choice_field(self):
        field = {"/FT": "/Ch", "/_States_": [("CA", "California"), ("NY", "New York")]}
        result = mod.make_field_dict(field, "state")
        self.assertEqual(
            result,
            {
                "field_id": "state",
                "type": "choice",
                "choice_options": [
                    {"value": "CA", "text": "California"},
                    {"value": "NY", "text": "New York"},
                ],
            },
        )

    def test_unknown_field_type(self):
        self.assertEqual(
            mod.make_field_dict({"/FT": "/Sig"}, "sig"),
            {"field_id": "sig", "type": "unknown (/Sig)"},
        )
        self.assertEqual(
            mod.make_field_dict({}, "missing_ft"),
            {"field_id": "missing_ft", "type": "unknown (None)"},
        )


class TestGetFieldInfo(unittest.TestCase):
    def test_empty_fields(self):
        reader = _FakeReader({}, [])
        self.assertEqual(mod.get_field_info(reader), [])

    def test_mixed_fields_sorted_by_page_top_to_bottom_left_to_right(self):
        fields = {
            "bottom_left": {"/FT": "/Tx"},
            "top_right": {"/FT": "/Tx"},
            "top_left": {"/FT": "/Btn", "/_States_": ["/Yes", "/Off"]},
            "page2_field": {"/FT": "/Ch", "/_States_": [("1", "One")]},
            "unplaced": {"/FT": "/Tx"},
            "container_non_btn": {"/FT": "/Tx", "/Kids": [{}]},
            "color": {"/FT": "/Btn", "/Kids": [{}, {}]},
        }
        pages = [
            {
                "/Annots": [
                    {"/T": "bottom_left", "/Rect": [10, 100, 100, 120]},
                    {"/T": "top_right", "/Rect": [200, 500, 300, 520]},
                    {"/T": "top_left", "/Rect": [10, 500, 30, 520]},
                    {"/T": "color", "/Rect": [50, 300, 60, 310], "/AP": {"/N": {"/Red": 1, "/Off": 0}}},
                    {"/T": "color", "/Rect": [90, 300, 100, 310], "/AP": {"/N": {"/Blue": 1, "/Off": 0}}},
                    # Missing /AP -> skipped
                    {"/T": "color", "/Rect": [120, 300, 130, 310]},
                    # Multiple non-/Off values -> skipped
                    {"/T": "color", "/Rect": [150, 300, 160, 310], "/AP": {"/N": {"/A": 1, "/B": 1, "/Off": 0}}},
                ]
            },
            {
                "/Annots": [
                    {"/T": "page2_field", "/Rect": [20, 700, 120, 720]},
                ]
            },
        ]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = mod.get_field_info(_FakeReader(fields, pages))

        self.assertEqual(
            [f["field_id"] for f in result],
            ["top_left", "top_right", "color", "bottom_left", "page2_field"],
        )
        self.assertIn("Unable to determine location for field id: unplaced", buf.getvalue())

        radio = result[2]
        self.assertEqual(radio["type"], "radio_group")
        self.assertEqual(radio["page"], 1)
        self.assertEqual(
            [opt["value"] for opt in radio["radio_options"]],
            ["/Red", "/Blue"],
        )
        self.assertEqual(result[4]["page"], 2)

    def test_missing_rect_defaults_to_origin_in_sort(self):
        fields = {
            "no_rect": {"/FT": "/Tx"},
            "upper": {"/FT": "/Tx"},
        }
        pages = [
            {
                "/Annots": [
                    {"/T": "no_rect"},
                    {"/T": "upper", "/Rect": [10, 200, 50, 220]},
                ]
            }
        ]
        result = mod.get_field_info(_FakeReader(fields, pages))
        self.assertEqual([f["field_id"] for f in result], ["upper", "no_rect"])


class TestWriteFieldInfo(unittest.TestCase):
    def test_writes_json_output_file(self):
        fake_reader = _FakeReader(
            {"username": {"/FT": "/Tx"}},
            [{"/Annots": [{"/T": "username", "/Rect": [10, 20, 100, 40]}]}],
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "fields.json"
            buf = io.StringIO()
            with mock.patch.object(mod, "PdfReader", return_value=fake_reader) as mock_reader:
                with contextlib.redirect_stdout(buf):
                    mod.write_field_info("sample.pdf", str(out_path))
            mock_reader.assert_called_once_with("sample.pdf")
            data = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(
                data,
                [
                    {
                        "field_id": "username",
                        "type": "text",
                        "page": 1,
                        "rect": [10, 20, 100, 40],
                    }
                ],
            )
            self.assertIn("Wrote 1 fields", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
