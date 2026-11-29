"""Validated, user-defined research topics."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any


@dataclass(frozen=True)
class Rule:
    name: str
    weight: int
    terms: tuple[str, ...]


@dataclass(frozen=True)
class Topic:
    name: str
    queries: tuple[str, ...]
    rules: tuple[Rule, ...]
    required_rule_groups: tuple[tuple[str, ...], ...]
    model_candidate_minimum_score: int
    rules_recommend_minimum_score: int
    tier_a_score: int
    tier_b_score: int

    @property
    def fingerprint(self) -> str:
        payload = (self.queries, tuple((r.name, r.weight, r.terms) for r in self.rules),
                   self.required_rule_groups, self.model_candidate_minimum_score,
                   self.rules_recommend_minimum_score, self.tier_a_score, self.tier_b_score)
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()[:16]


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a nonempty string")
    return value.strip()


def _strings(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must be a nonempty list")
    return tuple(_text(item, f"{label} item") for item in value)


def _integer(value: Any, label: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def load_topic(config: dict[str, Any]) -> Topic:
    raw = config.get("topic")
    if not isinstance(raw, dict):
        raise ValueError("topic is required; copy config.example.yaml and define your research direction")
    name = _text(raw.get("name"), "topic.name")
    queries = _strings(raw.get("queries"), "topic.queries")
    raw_rules = raw.get("rules")
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ValueError("topic.rules must be a nonempty list")
    rules = []
    for index, item in enumerate(raw_rules):
        if not isinstance(item, dict):
            raise ValueError(f"topic.rules[{index}] must be a mapping")
        rules.append(Rule(_text(item.get("name"), f"topic.rules[{index}].name"),
                          _integer(item.get("weight"), f"topic.rules[{index}].weight"),
                          _strings(item.get("terms"), f"topic.rules[{index}].terms")))
    names = {rule.name for rule in rules}
    if len(names) != len(rules):
        raise ValueError("topic.rules names must be unique")
    groups = raw.get("required_rule_groups", [])
    if not isinstance(groups, list):
        raise ValueError("topic.required_rule_groups must be a list of rule-name lists")
    required = tuple(_strings(group, "topic.required_rule_groups entry") for group in groups)
    if any(name not in names for group in required for name in group):
        raise ValueError("topic.required_rule_groups references an unknown rule name")
    model_minimum = _integer(raw.get("model_candidate_minimum_score"), "topic.model_candidate_minimum_score")
    rules_minimum = _integer(raw.get("rules_recommend_minimum_score"), "topic.rules_recommend_minimum_score")
    b = _integer(raw.get("tier_b_score"), "topic.tier_b_score")
    a = _integer(raw.get("tier_a_score"), "topic.tier_a_score")
    if not b <= a:
        raise ValueError("topic score labels must satisfy tier_b_score <= tier_a_score")
    return Topic(name, queries, tuple(rules), required, model_minimum, rules_minimum, a, b)
