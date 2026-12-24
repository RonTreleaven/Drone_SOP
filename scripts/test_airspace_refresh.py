import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent))

import parse_dah_openair
import refresh_airspace_data
import extract_dah_special_zones


class DahDiscoveryTests(unittest.TestCase):
    def discover(self, now):
        return parse_dah_openair.discover_latest_dah_url(
            "https://example.test", "dah{date}.pdf", "20260514", 56, now
        )

    @patch.object(parse_dah_openair, "probe_url_exists", return_value=True)
    def test_published_next_issue_does_not_replace_current(self, _probe):
        result = self.discover(datetime(2026, 12, 23, 12, tzinfo=UTC))
        self.assertEqual(result[1], "20261029")
        self.assertEqual(result[3], "20261224")

    @patch.object(parse_dah_openair, "probe_url_exists", return_value=True)
    def test_effective_time_is_0901_utc(self, _probe):
        before = self.discover(datetime(2026, 12, 24, 9, 0, tzinfo=UTC))
        after = self.discover(datetime(2026, 12, 24, 9, 1, tzinfo=UTC))
        self.assertEqual(before[1], "20261029")
        self.assertEqual(after[1], "20261224")

    @patch.object(parse_dah_openair, "probe_url_exists", side_effect=[True, False])
    def test_unpublished_next_issue_is_not_reported(self, _probe):
        result = self.discover(datetime(2026, 12, 24, 10, tzinfo=UTC))
        self.assertEqual(result[1:], ("20261224", "", ""))

    @patch.object(parse_dah_openair, "probe_url_exists", return_value=False)
    def test_missing_current_issue_fails_instead_of_falling_back(self, _probe):
        with self.assertRaisesRegex(RuntimeError, "Currently effective DAH"):
            self.discover(datetime(2026, 12, 24, 10, tzinfo=UTC))

    @patch.object(parse_dah_openair, "urlopen")
    def test_only_not_found_is_treated_as_unpublished(self, urlopen):
        with HTTPError("https://example.test", 404, "missing", {}, None) as missing:
            urlopen.side_effect = missing
            self.assertFalse(parse_dah_openair.probe_url_exists("https://example.test"))
        with HTTPError("https://example.test", 500, "error", {}, None) as error:
            urlopen.side_effect = error
            with self.assertRaises(HTTPError):
                parse_dah_openair.probe_url_exists("https://example.test")

    @patch.object(parse_dah_openair, "discover_latest_dah_url")
    def test_stale_openair_cycle_is_rejected(self, discover):
        discover.return_value = ("https://example.test/current", "20261224", "", "")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.air"
            source.write_text("* Valid: 29 OCTOBER 2026 to 24 DECEMBER 2026\n", encoding="utf-8")
            output = root / "result.geojson"
            args = ["parse", "--input", str(source), "--output", str(output), "--discover-latest-dah-url"]
            with patch.object(sys, "argv", args), self.assertRaisesRegex(SystemExit, "does not match"):
                parse_dah_openair.main()
            self.assertFalse(output.exists())


class DahPdfTests(unittest.TestCase):
    def test_reference_update_cannot_skip_dah(self):
        args = ["refresh", "--skip-dah", "--update-dah-references"]
        with patch.object(sys, "argv", args), self.assertRaisesRegex(SystemExit, "cannot be combined"):
            refresh_airspace_data.main()

    @patch("pypdf.PdfReader")
    def test_cover_date_and_issue_must_match_openair(self, reader):
        reader.return_value.pages[0].extract_text.return_value = (
            "ISSUE NO 325\nEFFECTIVE 0901Z 24 DECEMBER 2026"
        )
        refresh_airspace_data.validate_dah_pdf(Path("test.pdf"), "20261224", "325")
        with self.assertRaisesRegex(ValueError, "issue"):
            refresh_airspace_data.validate_dah_pdf(Path("test.pdf"), "20261224", "324")
        with self.assertRaisesRegex(ValueError, "effective date"):
            refresh_airspace_data.validate_dah_pdf(Path("test.pdf"), "20261029", "325")


class OpenAirArcTests(unittest.TestCase):
    def test_arc_preserves_published_endpoints(self):
        center = (50.6836111111, -120.3352777778)
        start = (50.2811666667, -119.9662777778)
        end = (50.70325, -121.0685)
        for direction in ("+", "-"):
            points = parse_dah_openair.build_arc(center, start, end, direction)
            self.assertEqual(points[0], start)
            self.assertEqual(points[-1], end)


class SpecialZoneTests(unittest.TestCase):
    def test_incomplete_block_is_not_treated_as_a_polygon(self):
        lines = [
            "Zone marker",
            'N43°00\'00.00" W066°00\'00.00" to',
            'N43°00\'00.00" W065°00\'00.00" to',
            'N44°30\'00.00" W060°00\'00.00" to',
        ]
        self.assertEqual(extract_dah_special_zones.extract_block(lines, "Zone marker"), [])
        lines[-1] += " point of beginning"
        self.assertEqual(len(extract_dah_special_zones.extract_block(lines, "Zone marker")), 4)


class BorderApproximationTests(unittest.TestCase):
    def setUp(self):
        self.feature = {
            "type": "Feature",
            "properties": {
                "name": "Test area",
                "section": "3.4.3-6",
                "class": "E",
                "lower": "2200AGL",
                "upper": "17000MSL",
            },
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]],
            },
        }
        self.override = {
            "type": "Feature",
            "properties": {
                "name": "Test area",
                "openair_sha256": refresh_airspace_data.border_source_fingerprint(self.feature),
            },
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 0]]],
            },
        }

    def collection(self, overrides):
        return {
            "type": "FeatureCollection",
            "metadata": {"expected_names": ["Test area"]},
            "features": overrides,
        }

    def test_applies_reviewed_geometry_and_marks_it_approximate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            main, overrides = root / "main.json", root / "overrides.json"
            unaffected = {**self.feature, "properties": {**self.feature["properties"], "name": "Other"}}
            main.write_text(json.dumps({"type": "FeatureCollection", "metadata": {}, "features": [self.feature, unaffected]}))
            overrides.write_text(json.dumps(self.collection([self.override])))
            self.assertEqual(refresh_airspace_data.apply_border_approximations(main, overrides), 1)
            result = json.loads(main.read_text(encoding="utf-8"))
            self.assertEqual(result["features"][0]["geometry"], self.override["geometry"])
            self.assertTrue(result["features"][0]["properties"]["boundary_approximation"])
            self.assertEqual(result["features"][0]["properties"]["lower"], "2200AGL")
            self.assertEqual(result["features"][1], unaffected)
            self.assertEqual(result["metadata"]["border_approximation_count"], 1)

    def test_changed_source_is_rejected_without_writing(self):
        for field in ("upper", "geometry"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                main, overrides = root / "main.json", root / "overrides.json"
                changed = json.loads(json.dumps(self.feature))
                if field == "geometry":
                    changed["geometry"]["coordinates"][0][1] = [3, 0]
                else:
                    changed["properties"][field] = "18000MSL"
                original = json.dumps({"type": "FeatureCollection", "metadata": {}, "features": [changed]})
                main.write_text(original)
                overrides.write_text(json.dumps(self.collection([self.override])))
                with self.assertRaisesRegex(ValueError, "changed"):
                    refresh_airspace_data.apply_border_approximations(main, overrides)
                self.assertEqual(main.read_text(), original)

    def test_missing_and_duplicate_matches_are_rejected(self):
        cases = (
            ([], [self.override], "Expected one"),
            ([self.feature, self.feature], [self.override], "Expected one"),
            ([self.feature], [self.override, self.override], "Duplicate"),
            ([self.feature], [], "empty"),
        )
        for features, replacements, error in cases:
            with self.subTest(error=error, count=len(features)), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                main, overrides = root / "main.json", root / "overrides.json"
                original = json.dumps({"type": "FeatureCollection", "metadata": {}, "features": features})
                main.write_text(original)
                overrides.write_text(json.dumps(self.collection(replacements)))
                with self.assertRaisesRegex(ValueError, error):
                    refresh_airspace_data.apply_border_approximations(main, overrides)
                self.assertEqual(main.read_text(), original)

    def test_failed_review_does_not_replace_published_files(self):
        self.feature["properties"]["upper"] = "18000MSL"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            overrides = root / refresh_airspace_data.DEFAULT_BORDER_APPROXIMATIONS
            overrides.parent.mkdir(parents=True)
            overrides.write_text(json.dumps(self.collection([self.override])))
            output, metadata = root / "output.json", root / "metadata.json"
            output.write_text("existing output")
            metadata.write_text("existing metadata")

            def fake_parser(command):
                staged = Path(command[command.index("--output") + 1])
                staged.write_text(json.dumps({"type": "FeatureCollection", "metadata": {}, "features": [self.feature]}))

            with patch.object(refresh_airspace_data, "run_cmd", side_effect=fake_parser):
                with self.assertRaisesRegex(ValueError, "changed"):
                    refresh_airspace_data.build_dah_output(root, root / "input.air", output, metadata, False)
            self.assertEqual(output.read_text(), "existing output")
            self.assertEqual(metadata.read_text(), "existing metadata")


if __name__ == "__main__":
    unittest.main()
