"""Review exchange files, user feedback, and local PDF handling."""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any

from filter import ScoredPaper
from search import Paper
from zotero_client import ZoteroClient, ZoteroError


FEEDBACK_FIELDS = ("arxiv_id", "title", "rating", "archive", "notes")


def paper_id(paper: Paper) -> str:
    if not paper.arxiv_id or not re.fullmatch(r"\d{4}\.\d{4,5}|[a-zA-Z.-]+/\d{7}", paper.arxiv_id):
        raise ValueError("A valid arXiv ID is required for review and feedback")
    return paper.arxiv_id


def paper_to_json(paper: Paper) -> dict[str, Any]:
    item = asdict(paper)
    item["published"] = paper.published.isoformat()
    item["updated"] = paper.updated.isoformat()
    return item


def paper_from_json(item: dict[str, Any]) -> Paper:
    return Paper(**{**item, "published": datetime.fromisoformat(item["published"]),
                    "updated": datetime.fromisoformat(item["updated"])})


def read_feedback(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != list(FEEDBACK_FIELDS):
            raise ValueError(f"{path} must have columns: {', '.join(FEEDBACK_FIELDS)}")
        rows: dict[str, dict[str, str]] = {}
        for line_number, row in enumerate(reader, start=2):
            key = (row.get("arxiv_id") or "").strip()
            if not key or key in rows:
                raise ValueError(f"{path}:{line_number} contains a blank or duplicate arXiv ID")
            rating = (row.get("rating") or "").strip()
            archive = (row.get("archive") or "").strip().lower()
            if rating and (not rating.isdigit() or int(rating) > 5):
                raise ValueError(f"Invalid rating in {path}:{line_number} for {key}: use 0–5 or blank; edit feedback in the local page")
            if archive not in ("", "yes", "no"):
                raise ValueError(f"Invalid archive in {path}:{line_number} for {key}: use yes, no, or blank; edit feedback in the local page")
            rows[key] = {name: (row.get(name) or "") for name in FEEDBACK_FIELDS}
            rows[key]["archive"] = archive
    return rows


def append_feedback(path: Path, papers: list[Paper]) -> None:
    rows = read_feedback(path)
    changed = False
    for paper in papers:
        key = paper_id(paper)
        if key not in rows:
            rows[key] = {"arxiv_id": key, "title": paper.title, "rating": "", "archive": "", "notes": ""}
            changed = True
    if not changed and path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FEEDBACK_FIELDS)
        writer.writeheader()
        writer.writerows(rows.values())
    temporary.replace(path)


def valid_pdf(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 1024:
        return False
    with path.open("rb") as stream:
        return stream.read(5) == b"%PDF-"


def local_pdf_path(paper: Paper, paper_dir: Path) -> Path:
    return paper_dir / f"{paper_id(paper).replace('/', '_')}.pdf"


def ensure_pdf(paper: Paper, paper_dir: Path) -> Path:
    target = local_pdf_path(paper, paper_dir)
    if valid_pdf(target):
        return target
    if target.exists():
        target.unlink()
    return ZoteroClient.download_pdf(paper, paper_dir)


def create_manifest(path: Path, since: datetime, retrieved: int, truncated: bool,
                    candidates: list[ScoredPaper], feedback: dict[str, dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1, "since_utc": since.isoformat(), "retrieved": retrieved, "truncated": truncated,
        "candidates": [{"paper": paper_to_json(item.paper), "rule_score": item.score,
                        "rule_tier": item.tier, "matched_rules": list(item.matched_rules)} for item in candidates],
        "feedback": [{"arxiv_id": key, "title": row["title"], "rating": row["rating"],
                      "notes": row["notes"]} for key, row in feedback.items() if row["rating"].strip() or row["notes"].strip()],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class AgentDecision:
    arxiv_id: str
    recommend: bool
    relevance: int
    evidence_level: str
    rationale: str
    contribution: str
    experiments: str


def load_decisions(path: Path, candidates: list[ScoredPaper]) -> dict[str, AgentDecision]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("decisions"), list):
        raise ValueError("Agent review must contain schema_version=1 and a decisions list")
    expected = {paper_id(item.paper) for item in candidates}
    decisions: dict[str, AgentDecision] = {}
    for raw in data["decisions"]:
        if not isinstance(raw, dict):
            raise ValueError("Each agent decision must be an object")
        key = raw.get("arxiv_id")
        if key not in expected or key in decisions:
            raise ValueError(f"Unknown or duplicate agent decision: {key}")
        if type(raw.get("recommend")) is not bool or type(raw.get("relevance")) is not int or not 0 <= raw["relevance"] <= 5:
            raise ValueError(f"Invalid recommendation or relevance for {key}")
        if raw.get("evidence_level") not in ("abstract", "full_text"):
            raise ValueError(f"Invalid evidence_level for {key}")
        for name in ("rationale", "contribution", "experiments"):
            if not isinstance(raw.get(name), str) or not raw[name].strip():
                raise ValueError(f"Missing {name} for {key}")
        decisions[key] = AgentDecision(**{name: raw[name] for name in AgentDecision.__dataclass_fields__})
    if set(decisions) != expected:
        raise ValueError(f"Agent review is missing decisions for: {', '.join(sorted(expected - set(decisions)))}")
    return decisions


def process_approved(feedback_path: Path, state_path: Path, paper_dir: Path, temp_dir: Path,
                     source: Any, zotero_settings: dict[str, str]) -> tuple[list[dict[str, str]], bool]:
    """Archive only explicit yes rows; persist each success before continuing."""
    feedback = read_feedback(feedback_path)
    completed = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    pending = [key for key, row in feedback.items() if row["archive"] == "yes" and key not in completed]
    if not pending:
        return [], True
    client: ZoteroClient | None = None
    outcomes: list[dict[str, str]] = []
    all_ok = True
    for key in pending:
        try:
            if not re.fullmatch(r"\d{4}\.\d{4,5}|[a-zA-Z.-]+/\d{7}", key):
                raise ValueError(f"Invalid arXiv ID in feedback: {key}")
            pdf = paper_dir / f"{key.replace('/', '_')}.pdf"
            if not valid_pdf(pdf):
                raise ZoteroError(f"Local PDF is missing or invalid: {pdf}. Archive remains pending.")
            paper = source.fetch_by_id(key)
            if client is None:
                client = ZoteroClient(zotero_settings["cli_path"], zotero_settings["collection_key"])
                client.health_check()
            result = client.archive(paper, temp_dir, pdf)
            outcomes.append({"arxiv_id": key, "status": result.status, "detail": result.detail})
            if result.status in ("archived", "skipped_existing"):
                completed[key] = {"status": result.status, "zotero_key": result.parent_key}
                state_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = state_path.with_suffix(".tmp")
                temporary.write_text(json.dumps(completed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                temporary.replace(state_path)
            else:
                all_ok = False
        except (OSError, RuntimeError, ValueError, ZoteroError) as error:
            outcomes.append({"arxiv_id": key, "status": "failed", "detail": str(error)})
            all_ok = False
    return outcomes, all_ok


def append_review_report(path: Path, candidates: list[ScoredPaper], recommended: set[str],
                         decisions: dict[str, AgentDecision] | None, pdf_status: dict[str, str],
                         archive_outcomes: list[dict[str, str]], feedback_path: Path) -> None:
    lines = ["", "## 复筛与本地 PDF", "",
             f"反馈文件：`{feedback_path}`。仅推荐且 PDF 成功保存的论文进入反馈；`rating` 填 0–5，`archive` 空白只保留 PDF、`yes` 下次归档 Zotero、`no` 明确不归档。", ""]
    if archive_outcomes:
        lines.extend(["### 本次处理的已确认归档", ""])
        for result in archive_outcomes:
            lines.append(f"- {result['arxiv_id']}：{result['status']}；{result['detail']}")
    for item in candidates:
        key = paper_id(item.paper)
        decision = decisions.get(key) if decisions is not None else None
        lines.extend(["", f"### {item.paper.title}（{key}）",
                      f"- 固定规则相关性：{item.score} 分 / {item.tier} 级；命中 {', '.join(item.matched_rules)}",
                      f"- 最终推荐：{'是' if key in recommended else '否'}"])
        if decision:
            lines.extend([f"- Agent 相关性：{decision.relevance}/5；依据：{decision.evidence_level}",
                          f"- Agent 理由：{decision.rationale}",
                          f"- 贡献依据：{decision.contribution}",
                          f"- 实验依据：{decision.experiments}"])
        if key in recommended:
            lines.append(f"- PDF：{pdf_status.get(key, '未处理')}")
    path.write_text(path.read_text(encoding="utf-8") + "\n".join(lines) + "\n", encoding="utf-8")
