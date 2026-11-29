"""Weekly Markdown report generation."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from filter import ScoredPaper
from zotero_client import ArchiveResult


def _link(label: str, url: str | None) -> str:
    return f"[{label}]({url})" if url else "未提供"


def write_report(path: Path, since: datetime, retrieved: int, selected: list[ScoredPaper], results: list[ArchiveResult],
                 mode: str, topic_name: str, zotero_enabled: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    result_by_id = {item.paper.arxiv_id or item.paper.title: item for item in results}
    lines = [
        f"# {topic_name} 文献报告 — {datetime.now().date().isoformat()}", "",
        f"- 运行模式：`{mode}`", "- A/B/C 仅表示规则相关性，不表示论文质量。", f"- 检索时间范围（UTC）：{since.isoformat()} 至 {datetime.now().astimezone().isoformat()}",
        f"- 检索到论文：{retrieved}", f"- 筛选后论文：{len(selected)}",
        f"- 实际新增到 Zotero：{sum(item.status == 'archived' for item in results)}",
        f"- 已存在而跳过：{sum(item.status == 'skipped_existing' for item in results)}", "",
        "## Zotero 归档结果", "",
    ]
    if results:
        lines += ["| 论文 | 状态 | 父条目 | 附件 | 说明 |", "|---|---|---|---|---|"]
        for item in results:
            lines.append(f"| {item.paper.title} | {item.status} | {item.parent_key or '—'} | {item.attachment_key or '—'} | {item.detail} |")
    else:
        lines.append("本轮未发生 Zotero 归档；仅反馈文件中 archive=yes 的论文在下次生产运行时尝试归档。")
    for tier in ("A", "B", "C"):
        lines += ["", f"## 规则相关性 {tier} 级论文"]
        tier_items = [item for item in selected if item.tier == tier]
        if not tier_items:
            lines.append("无。")
        for item in tier_items:
            paper = item.paper
            status = result_by_id.get(paper.arxiv_id or paper.title)
            lines += [
                "", f"### {paper.title}",
                f"- 作者：{', '.join(paper.authors)}", f"- 日期：{paper.published.date().isoformat()}（更新：{paper.updated.date().isoformat()}）",
                f"- 链接：{_link('arXiv', paper.landing_url)}；{_link('DOI', 'https://doi.org/' + paper.doi if paper.doi else None)}",
                f"- 研究问题：{item.research_problem}", f"- 核心方法：{item.core_method}",
                f"- 相较已有研究的主要变化：{item.change_from_prior}", f"- 论文局限：{item.limitation}",
                f"- 推荐阅读理由：{item.recommendation}",
            ]
            if status:
                lines.append(f"- 归档状态：{status.status} — {status.detail}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
