"""Explainable, topic-driven relevance scoring."""
from __future__ import annotations

from dataclasses import dataclass
import re

from search import Paper
from topic import Topic


@dataclass(frozen=True)
class ScoredPaper:
    paper: Paper
    score: int
    tier: str
    matched_rules: tuple[str, ...]
    research_problem: str
    core_method: str
    change_from_prior: str
    limitation: str
    recommendation: str


def _sentences(text: str) -> list[str]:
    return [sentence.strip() for sentence in re.split(r"(?<=[.!?])\s+", text) if sentence.strip()]


def _best_sentence(abstract: str, terms: tuple[str, ...], fallback: str) -> str:
    for sentence in _sentences(abstract):
        if any(term in sentence.lower() for term in terms):
            return sentence
    return fallback


def score(paper: Paper, topic: Topic) -> ScoredPaper | None:
    text = f"{paper.title}\n{paper.abstract}".casefold()
    matched = tuple(rule.name for rule in topic.rules if any(term.casefold() in text for term in rule.terms))
    if any(not set(group).intersection(matched) for group in topic.required_rule_groups):
        return None
    total = sum(rule.weight for rule in topic.rules if rule.name in matched)
    tier = "A" if total >= topic.tier_a_score else "B" if total >= topic.tier_b_score else "C"
    fallback = "需要阅读全文验证。"
    return ScoredPaper(
        paper, total, tier, matched,
        f"基于摘要：{_best_sentence(paper.abstract, ('address', 'problem', 'challenge'), fallback)}",
        f"基于摘要：{_best_sentence(paper.abstract, ('propose', 'introduce', 'present', 'method', 'framework'), fallback)}",
        f"基于摘要：{_best_sentence(paper.abstract, ('unlike', 'novel', 'new', 'improve', 'instead'), fallback)}",
        fallback, f"命中规则：{', '.join(matched)}；可解释相关性得分 {total}。",
    )


def select(papers: list[Paper], topic: Topic, maximum: int, minimum_score: int | None = None) -> list[ScoredPaper]:
    threshold = topic.rules_recommend_minimum_score if minimum_score is None else minimum_score
    scored = [result for paper in papers if (result := score(paper, topic)) and result.score >= threshold]
    return sorted(scored, key=lambda item: (-item.score, -item.paper.updated.timestamp(), item.paper.title))[:maximum]
