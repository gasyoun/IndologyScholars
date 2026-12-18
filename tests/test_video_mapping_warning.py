import contextlib
import csv
import io
import json
import sqlite3
import unittest
from unittest.mock import patch

from pipeline import verification

CASES = (
    ("OldCase0001", "XLIV Зографские чтения, 24.05.2023, fixture", "auto"),
    ("NewCase0002", "XLVII Зографские чтения, 24.05.2026", "auto"),
    ("AnyCase0003", "General presentation about 2023", "auto"),
    ("ManCase0004", "XLIV Зографские чтения, 24.05.2023", "manual_confirmed"),
    ("BadCase0005", "XLIV Зографские чтения, 29.02.2023", "auto"),
)
MAPPING_PATH = "analytics_output/video_presentation_mapping.csv"


class VideoMappingWarningTest(unittest.TestCase):
    def _run_ingest(self):
        mapping = io.StringIO()
        writer = csv.writer(mapping)
        writer.writerow(("video_id", "video_url", "video_title", "year",
                         "title_hint", "speaker_hint", "status"))
        for vid, title, status in CASES:
            writer.writerow((vid, f"https://example.invalid/{vid}", title, 2026,
                             "Fixture title", "Fixture speaker", status))
        mapping.seek(0)

        db = sqlite3.connect(":memory:")
        try:
            db.executescript("""
                CREATE TABLE presentation(presentation_id,title,session_id);
                INSERT INTO presentation VALUES('P1','Fixture title',1);
                CREATE TABLE session(session_id,event_day_venue_id);
                INSERT INTO session VALUES(1,1);
                CREATE TABLE event_day_venue(event_day_venue_id,event_day_id);
                INSERT INTO event_day_venue VALUES(1,1);
                CREATE TABLE event_day(event_day_id,event_id);
                INSERT INTO event_day VALUES(1,1);
                CREATE TABLE event(event_id,event_series_id,year);
                INSERT INTO event VALUES(1,1,2026);
                CREATE TABLE presentation_person(presentation_id,person_id);
                INSERT INTO presentation_person VALUES('P1',1);
                CREATE TABLE person(person_id,display_name);
                INSERT INTO person VALUES(1,'Fixture speaker');
                CREATE TABLE media(media_id,attached_to_type,attached_to_id,media_type,
                                   url,title,mime,src,note);
            """)
            with patch("builtins.open", return_value=mapping) as opened, contextlib.redirect_stdout(io.StringIO()):
                verification.ingest_video_media(db)
            opened.assert_called_once_with(MAPPING_PATH, "r", encoding="utf-8")
            return db.execute("SELECT * FROM media ORDER BY media_id").fetchall()
        finally:
            db.close()

    def test_warning_for_unambiguous_automatic_conflict_without_changing_media(self):
        with self.assertLogs(verification.__name__, level="WARNING") as emitted:
            actual = self._run_ingest()

        self.assertEqual(emitted.output, [
            "WARNING:pipeline.verification:YouTube OldCase0001: "
            "title event year 2023 differs from mapping year 2026"
        ])
        expected = sorted(
            (f"YT_{vid}", "presentation", "P1", "video", f"https://example.invalid/{vid}",
             title, "video/youtube", f"https://example.invalid/{vid}",
             f"hint-matched at build time (ratio=1.00, status={status})")
            for vid, title, status in CASES
        )
        self.assertEqual(json.dumps(actual, ensure_ascii=False).encode("utf-8"),
                         json.dumps(expected, ensure_ascii=False).encode("utf-8"))
