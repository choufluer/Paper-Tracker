from datetime import datetime, timezone
from pathlib import Path
import sys
from unittest.mock import patch

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from filter import select
from main import _run_model, validate_config
from model_review import review
from review_workflow import read_feedback
from search import Paper, SearchStats
from topic import load_topic


def config():
    return yaml.safe_load((Path(__file__).resolve().parents[1] / "config.example.yaml").read_text(encoding="utf-8"))


def paper():
    now = datetime.now(timezone.utc)
    return Paper("Robot learning", [], "Robot learning and planning method.", "2401.00001", None,
                 now, now, "arXiv", "https://arxiv.org/abs/2401.00001", "https://arxiv.org/pdf/2401.00001")


def test_independent_thresholds_and_hard_gate():
    cfg = config()
    topic = load_topic(cfg)
    item = paper()
    assert select([item], topic, 25, topic.model_candidate_minimum_score)
    cfg["topic"]["rules"][1]["terms"] = ["unmatched"]
    cfg["topic"]["rules"][2]["terms"] = ["unmatched"]
    assert select([item], load_topic(cfg), 25, 1) == []


def test_model_invalid_response_and_history(tmp_path):
    topic = load_topic(config())
    candidates = select([paper()], topic, 25, topic.model_candidate_minimum_score)
    seen = []
    def fake_chat(_settings, _mode, prompt):
        seen.append(prompt)
        return {"arxiv_id": "2401.00001", "recommend": False, "relevance": 2,
                "rationale": "Limited relevance", "contribution": "Unclear", "experiments": "Limited"}
    with patch("model_review.chat", side_effect=fake_chat):
        decisions = review(candidates, topic, {"2301.00001": {"rating": "5", "notes": "prefers real robots"}},
                           {"max_full_text": 5}, "api", tmp_path)
    assert decisions["2401.00001"].evidence_level == "abstract"
    assert "prefers real robots" in seen[0]
    with patch("model_review.chat", return_value={"arxiv_id": "2401.00001", "recommend": "yes"}):
        with pytest.raises(ValueError, match="Invalid model decision"):
            review(candidates, topic, {}, {"max_full_text": 5}, "local", tmp_path)


def test_model_failure_keeps_pending_and_no_feedback(tmp_path):
    cfg = config()
    cfg["review"]["mode"] = "api"
    validate_config(cfg)
    topic = load_topic(cfg)
    paths = {key: tmp_path / key for key in ("reports", "logs", "state", "papers", "temp")}
    class Source:
        last_stats = SearchStats("robot", 1, 1, 1, 1, False)
        def __init__(self, *_args): pass
        def fetch_recent(self, *_args): return [paper()]
    args = type("Args", (), {"mode": "production", "arxiv_id": None})()
    with patch("main.ROOT", tmp_path), patch("main.ArxivSource", Source), patch("main.model_review", side_effect=TimeoutError("timeout")):
        with pytest.raises(TimeoutError):
            _run_model(args, cfg, paths, datetime.now(timezone.utc), topic, "api")
    assert (paths["state"] / "pending_review.json").exists()
    assert not (paths["state"] / "last_success.json").exists()
    assert read_feedback(tmp_path / "feedback.csv") == {}


def test_model_rejected_paper_stays_out_of_feedback(tmp_path):
    cfg = config()
    cfg["review"]["mode"] = "local"
    topic = load_topic(cfg)
    paths = {key: tmp_path / key for key in ("reports", "logs", "state", "papers", "temp")}
    class Source:
        last_stats = SearchStats("robot", 1, 1, 1, 1, False)
        def __init__(self, *_args): pass
        def fetch_recent(self, *_args): return [paper()]
    from review_workflow import AgentDecision
    decisions = {"2401.00001": AgentDecision("2401.00001", False, 1, "abstract", "Off topic", "None", "None")}
    args = type("Args", (), {"mode": "production", "arxiv_id": None})()
    with patch("main.ROOT", tmp_path), patch("main.ArxivSource", Source), patch("main.model_review", return_value=decisions), patch("main.ensure_pdf") as download:
        assert _run_model(args, cfg, paths, datetime.now(timezone.utc), topic, "local") == 0
    download.assert_not_called()
    assert read_feedback(tmp_path / "feedback.csv") == {}
    assert "最终推荐：否" in next(paths["reports"].glob("*.md")).read_text(encoding="utf-8")


def test_recommended_pdf_failure_is_retryable_without_feedback(tmp_path):
    cfg = config()
    cfg["review"]["mode"] = "api"
    topic = load_topic(cfg)
    paths = {key: tmp_path / key for key in ("reports", "logs", "state", "papers", "temp")}
    class Source:
        last_stats = SearchStats("robot", 1, 1, 1, 1, False)
        def __init__(self, *_args): pass
        def fetch_recent(self, *_args): return [paper()]
    from review_workflow import AgentDecision
    from zotero_client import ZoteroError
    decisions = {"2401.00001": AgentDecision("2401.00001", True, 5, "abstract", "Relevant", "Novel", "Validated")}
    args = type("Args", (), {"mode": "production", "arxiv_id": None})()
    with patch("main.ROOT", tmp_path), patch("main.ArxivSource", Source), patch("main.model_review", return_value=decisions), patch("main.ensure_pdf", side_effect=ZoteroError("network")):
        assert _run_model(args, cfg, paths, datetime.now(timezone.utc), topic, "api") == 1
    assert read_feedback(tmp_path / "feedback.csv") == {}
    assert (paths["state"] / "pending_review.json").exists()
    assert not (paths["state"] / "last_success.json").exists()
