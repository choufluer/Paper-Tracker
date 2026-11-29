from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from main import build_parser, has_incomplete_archives, last_successful_run, save_successful_run, search_window_start, validate_config, _run_tracker
from topic import load_topic
import yaml
import argparse
from unittest.mock import patch
from search import Paper, SearchStats
from zotero_client import INCOMPLETE_ARCHIVE_STATUSES


def test_exact_arxiv_id_argument_is_available() -> None:
    args = build_parser().parse_args(["--mode", "test", "--arxiv-id", "2610.16324"])
    assert args.mode == "test"
    assert args.arxiv_id == "2610.16324"


def test_search_window_uses_success_state_with_overlap(tmp_path: Path) -> None:
    now = datetime(2026, 10, 19, 1, 0, tzinfo=timezone.utc)
    state = tmp_path / "last_success.json"
    save_successful_run(state, now - timedelta(days=10))

    since = search_window_start(
        {"days_back": 7, "missed_run_overlap_hours": 24}, state, now
    )

    assert since == now - timedelta(days=11)
    assert last_successful_run(state, now) == now - timedelta(days=10)


def test_search_window_falls_back_when_no_success_state(tmp_path: Path) -> None:
    now = datetime(2026, 10, 19, 1, 0, tzinfo=timezone.utc)
    since = search_window_start({"days_back": 7}, tmp_path / "missing.json", now)
    assert since == now - timedelta(days=7)


def test_pdf_failure_is_incomplete_and_cannot_advance_success_state() -> None:
    assert "pdf_failed" in INCOMPLETE_ARCHIVE_STATUSES
    failed = type("Result", (), {"status": "pdf_failed"})()
    successful = type("Result", (), {"status": "archived"})()
    assert has_incomplete_archives([failed])
    assert not has_incomplete_archives([successful])


def test_example_config_is_valid_and_zotero_is_optional() -> None:
    example = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.example.yaml").read_text(encoding="utf-8"))
    validate_config(example)
    assert load_topic(example).queries
    example["zotero"] = {"enabled": True}
    try:
        validate_config(example)
    except ValueError as error:
        assert "zotero.cli_path" in str(error)
    else:
        raise AssertionError("enabled Zotero requires a CLI path")


def test_topic_change_ignores_old_watermark(tmp_path: Path) -> None:
    now = datetime(2026, 11, 28, tzinfo=timezone.utc)
    state = tmp_path / "last_success.json"
    save_successful_run(state, now - timedelta(days=10), "old-topic")
    settings = {"days_back": 7, "missed_run_overlap_hours": 24}
    assert search_window_start(settings, state, now, "new-topic") == now - timedelta(days=7)


def test_report_generation_without_zotero(tmp_path: Path) -> None:
    config = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.example.yaml").read_text(encoding="utf-8"))
    topic = load_topic(config)
    paths = {name: tmp_path / name for name in ("reports", "logs", "temp", "state", "papers")}
    now = datetime.now(timezone.utc)
    paper = Paper("Robot learning", [], "We propose robot learning.", "2401.00001", None,
                  now, now, "arXiv", "https://arxiv.org/abs/2401.00001", None)

    class FakeSource:
        last_stats = SearchStats("all:robot", 1, 1, 1, 1, False)
        def __init__(self, *_args):
            pass
        def fetch_recent(self, _since, _limit):
            return [paper]

    with patch("main.ROOT", tmp_path), patch("main.ArxivSource", FakeSource), patch("main.ZoteroClient") as zotero, patch("main.ensure_pdf") as download, patch("main.valid_pdf", return_value=True):
        download.return_value = paths["papers"] / "2401.00001.pdf"
        result = _run_tracker(argparse.Namespace(mode="production", arxiv_id=None), config, paths, now, topic)
    assert result == 0
    zotero.assert_not_called()
    report = next(paths["reports"].glob("*.md")).read_text(encoding="utf-8")
    assert "Robotics research" in report
    assert "archive=yes" in report
    assert last_successful_run(paths["state"] / "last_success.json", datetime.now(timezone.utc), topic.fingerprint)
    from review_workflow import read_feedback
    row = read_feedback(tmp_path / "feedback.csv")["2401.00001"]
    assert row["rating"] == row["archive"] == row["notes"] == ""
