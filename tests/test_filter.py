from datetime import datetime, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from filter import score
from search import Paper
from topic import load_topic


def paper(title: str, abstract: str) -> Paper:
    now = datetime.now(timezone.utc)
    return Paper(title, [], abstract, "2401.00001", None, now, now, "arXiv", "https://arxiv.org/abs/2401.00001", None)


def topic(name: str, anchor: str):
    return load_topic({"topic": {"name": name, "queries": [f"all:{anchor}"],
        "rules": [{"name": "subject", "weight": 5, "terms": [anchor]},
                  {"name": "method", "weight": 3, "terms": ["learning"]}],
        "required_rule_groups": [["subject"]], "model_candidate_minimum_score": 5,
        "rules_recommend_minimum_score": 8,
        "tier_b_score": 7, "tier_a_score": 8}})


def test_two_topics_select_different_papers() -> None:
    robotics = topic("Robotics", "robot")
    astronomy = topic("Astronomy", "galaxy")
    robot = paper("Robot learning", "We propose a method.")
    galaxy = paper("Galaxy learning", "We present a survey.")
    assert score(robot, robotics).tier == "A"
    assert score(robot, astronomy) is None
    assert score(galaxy, astronomy).tier == "A"
    assert score(galaxy, robotics) is None


def test_invalid_rule_reference_is_rejected() -> None:
    from pytest import raises
    with raises(ValueError, match="unknown rule"):
        load_topic({"topic": {"name": "X", "queries": ["all:x"],
            "rules": [{"name": "x", "weight": 1, "terms": ["x"]}],
            "required_rule_groups": [["missing"]], "model_candidate_minimum_score": 1,
            "rules_recommend_minimum_score": 1,
            "tier_b_score": 1, "tier_a_score": 1}})
