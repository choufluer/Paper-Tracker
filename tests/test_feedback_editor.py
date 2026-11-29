import csv
from pathlib import Path
import re
import sys
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from feedback_editor import create_server, read_rows, save_rows, validate_submission
from review_workflow import read_feedback


PAPER_ID = "2401.00001"


def feedback(path, archive="", rating="", notes=""):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("arxiv_id", "title", "rating", "archive", "notes"))
        writer.writerow((PAPER_ID, "Example paper", rating, archive, notes))


def test_blank_yes_no_and_preferences(tmp_path):
    path = tmp_path / "feedback.csv"
    feedback(path)
    for archive in ("", "yes", "no"):
        rows, revision = read_rows(path)
        fields = {f"rating:{PAPER_ID}": ["5"], f"archive:{PAPER_ID}": [archive],
                  f"notes:{PAPER_ID}": ["Prefers real-world tests"]}
        save_rows(path, validate_submission(rows, fields), revision)
        saved = read_feedback(path)[PAPER_ID]
        assert saved["archive"] == archive
        assert saved["rating"] == "5"
        assert saved["notes"] == "Prefers real-world tests"


def test_invalid_old_value_can_be_repaired_but_not_saved_unchanged(tmp_path):
    path = tmp_path / "feedback.csv"
    feedback(path, archive="maybe", rating="9")
    rows, revision = read_rows(path)
    with pytest.raises(ValueError, match="Rating"):
        validate_submission(rows, {f"rating:{PAPER_ID}": ["9"], f"archive:{PAPER_ID}": ["yes"],
                                   f"notes:{PAPER_ID}": [""]})
    with pytest.raises(ValueError, match="Archive"):
        validate_submission(rows, {f"rating:{PAPER_ID}": ["5"], f"archive:{PAPER_ID}": ["maybe"],
                                   f"notes:{PAPER_ID}": [""]})
    fields = {f"rating:{PAPER_ID}": [""], f"archive:{PAPER_ID}": ["no"], f"notes:{PAPER_ID}": [""]}
    save_rows(path, validate_submission(rows, fields), revision)
    assert read_feedback(path)[PAPER_ID]["archive"] == "no"


def test_changed_csv_cannot_be_overwritten(tmp_path):
    path = tmp_path / "feedback.csv"
    feedback(path)
    rows, revision = read_rows(path)
    feedback(path, archive="yes", notes="newer edit")
    fields = {f"rating:{PAPER_ID}": ["5"], f"archive:{PAPER_ID}": ["no"], f"notes:{PAPER_ID}": ["stale"]}
    with pytest.raises(RuntimeError, match="changed"):
        save_rows(path, validate_submission(rows, fields), revision)
    assert read_feedback(path)[PAPER_ID]["notes"] == "newer edit"


def test_http_open_save_reopen_invalid_and_conflict(tmp_path):
    path = tmp_path / "feedback.csv"
    feedback(path)
    server = create_server(path)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/"
    try:
        html = urlopen(url).read().decode()
        assert "Example paper" in html and "Save feedback" in html
        token = re.search('name="token" value="([^"]+)"', html).group(1)
        revision = re.search('name="revision" value="([^"]+)"', html).group(1)
        fields = {"token": token, "revision": revision, f"rating:{PAPER_ID}": "4",
                  f"archive:{PAPER_ID}": "yes", f"notes:{PAPER_ID}": "Useful experiments"}
        response = urlopen(Request(url, urlencode(fields).encode()))
        assert "Feedback saved." in response.read().decode()
        reopened = urlopen(url).read().decode()
        assert "Useful experiments" in reopened
        assert read_feedback(path)[PAPER_ID]["archive"] == "yes"
        fields["revision"] = re.search('name="revision" value="([^"]+)"', reopened).group(1)
        fields[f"archive:{PAPER_ID}"] = "maybe"
        with pytest.raises(HTTPError) as error:
            urlopen(Request(url, urlencode(fields).encode()))
        assert error.value.code == 400
        fields[f"archive:{PAPER_ID}"] = "no"
        feedback(path, archive="yes", notes="updated elsewhere")
        with pytest.raises(HTTPError) as error:
            urlopen(Request(url, urlencode(fields).encode()))
        assert error.value.code == 409
        assert read_feedback(path)[PAPER_ID]["notes"] == "updated elsewhere"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_read_only_preview_does_not_allow_post(tmp_path):
    path = tmp_path / "feedback.csv"
    feedback(path)
    server = create_server(path, read_only=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/"
    try:
        assert "Read-only preview" in urlopen(url).read().decode()
        with pytest.raises(HTTPError) as error:
            urlopen(Request(url, b"token=anything"))
        assert error.value.code == 403
        assert read_feedback(path)[PAPER_ID]["archive"] == ""
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
