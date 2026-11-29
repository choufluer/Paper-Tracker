"""Extensible scholarly-source clients; arXiv is the first implementation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import time
from typing import Protocol
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


@dataclass(frozen=True)
class Paper:
    title: str
    authors: list[str]
    abstract: str
    arxiv_id: str | None
    doi: str | None
    published: datetime
    updated: datetime
    source: str
    landing_url: str
    pdf_url: str | None


@dataclass(frozen=True)
class SearchStats:
    query: str
    requests: int
    raw_returned: int
    published_in_window: int
    unique_papers: int
    truncated: bool


class PaperSource(Protocol):
    def fetch_recent(self, since: datetime, limit: int) -> list[Paper]: ...


class ArxivSource:
    """Read-only arXiv Atom client with focused query, date bounds and paging."""

    endpoint = "https://export.arxiv.org/api/query"
    atom = "{http://www.w3.org/2005/Atom}"
    arxiv = "{http://arxiv.org/schemas/atom}"
    opensearch = "{http://a9.com/-/spec/opensearch/1.1/}"
    # Short queries are intentionally used instead of one giant expression: the legacy API
    # accepts AND/phrases reliably, while long nested Boolean expressions can return HTTP 500.
    def __init__(self, timeout_seconds: int = 30, retries: int = 3, page_size: int = 100,
                 queries: tuple[str, ...] = ()) -> None:
        self.timeout_seconds = timeout_seconds
        self.retries = retries
        self.page_size = page_size
        self.queries = queries
        self.last_stats: SearchStats | None = None

    def _request(self, params: dict[str, str]) -> bytes:
        url = f"{self.endpoint}?{urlencode(params)}"
        last_error: Exception | None = None
        for attempt in range(self.retries):
            try:
                request = Request(url, headers={"User-Agent": "Paper-Tracker/1.0 (literature tracking)"})
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    return response.read()
            except Exception as error:
                last_error = error
                if attempt + 1 < self.retries:
                    time.sleep(3 * (attempt + 1))
        raise RuntimeError(f"arXiv API request failed after {self.retries} attempts: {last_error}")

    @staticmethod
    def _parse_time(value: str) -> datetime:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    def _entry_to_paper(self, entry: ET.Element) -> Paper:
        published = self._parse_time(entry.findtext(f"{self.atom}published", ""))
        updated = self._parse_time(entry.findtext(f"{self.atom}updated", ""))
        identifier = entry.findtext(f"{self.atom}id", "").rsplit("/", 1)[-1]
        arxiv_id = identifier.rsplit("v", 1)[0]
        doi = entry.findtext(f"{self.arxiv}doi")
        return Paper(
            title=" ".join(entry.findtext(f"{self.atom}title", "").split()),
            authors=[author.findtext(f"{self.atom}name", "") for author in entry.findall(f"{self.atom}author")],
            abstract=" ".join(entry.findtext(f"{self.atom}summary", "").split()),
            arxiv_id=arxiv_id or None,
            doi=doi.strip() if doi else None,
            published=published,
            updated=updated,
            source="arXiv",
            landing_url=f"https://arxiv.org/abs/{arxiv_id}",
            pdf_url=f"https://arxiv.org/pdf/{arxiv_id}",
        )

    @staticmethod
    def _submitted_date_range(since: datetime) -> str:
        end = datetime.now(timezone.utc)
        # Keep literal spaces here: urlencode serializes them as '+' as required by arXiv.
        return f"submittedDate:[{since:%Y%m%d%H%M} TO {end:%Y%m%d%H%M}]"

    def fetch_recent(self, since: datetime, limit: int) -> list[Paper]:
        """Find first-version submissions in [since, now], paging up to ``limit`` unique IDs."""
        date_range = self._submitted_date_range(since)
        raw_returned = 0
        requests = 0
        papers_by_id: dict[str, Paper] = {}
        executed_queries: list[str] = []
        truncated = False
        if not self.queries:
            raise ValueError("No arXiv queries configured in topic.queries")
        for topic in self.queries:
            query = f"({topic}) AND {date_range}"
            executed_queries.append(query)
            start = 0
            while start < limit:
                requested = min(self.page_size, limit - start)
                payload = self._request({
                    "search_query": query, "sortBy": "submittedDate", "sortOrder": "descending",
                    "start": str(start), "max_results": str(requested),
                })
                requests += 1
                root = ET.fromstring(payload)
                entries = root.findall(f"{self.atom}entry")
                raw_returned += len(entries)
                for entry in entries:
                    paper = self._entry_to_paper(entry)
                    if paper.published >= since:
                        papers_by_id.setdefault(paper.arxiv_id or paper.landing_url, paper)
                total = int(root.findtext(f"{self.opensearch}totalResults", str(len(entries))))
                start += len(entries)
                if start >= limit and start < total:
                    truncated = True
                if not entries or start >= total or len(entries) < requested:
                    break
                time.sleep(3)
        papers = sorted(papers_by_id.values(), key=lambda paper: paper.published, reverse=True)[:limit]
        self.last_stats = SearchStats(" || ".join(executed_queries), requests, raw_returned, len(papers), len(papers), truncated)
        return papers

    def fetch_by_id(self, arxiv_id: str) -> Paper:
        """Fetch one exact arXiv record without applying the weekly date window."""
        normalized = arxiv_id.strip().removeprefix("arXiv:").split("v", 1)[0]
        payload = self._request({"id_list": normalized})
        root = ET.fromstring(payload)
        entries = root.findall(f"{self.atom}entry")
        if len(entries) != 1:
            raise RuntimeError(f"arXiv ID {normalized!r} returned {len(entries)} records.")
        paper = self._entry_to_paper(entries[0])
        if paper.arxiv_id != normalized:
            raise RuntimeError(f"arXiv returned unexpected ID {paper.arxiv_id!r} for {normalized!r}.")
        self.last_stats = SearchStats(f"id_list={normalized}", 1, 1, 1, 1, False)
        return paper


def week_start(days_back: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days_back)
