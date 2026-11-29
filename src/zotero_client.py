"""Strict wrapper around the verified zotero-cli JSON interface."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.request import Request, urlopen

from search import Paper


class ZoteroError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExistingItem:
    key: str
    source: str
    has_attachment: bool


@dataclass(frozen=True)
class ArchiveResult:
    paper: Paper
    parent_key: str | None
    attachment_key: str | None
    status: str
    detail: str


INCOMPLETE_ARCHIVE_STATUSES = frozenset({"parent_failed", "partial_parent_only", "pdf_failed"})


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", title.lower())


class ZoteroClient:
    def __init__(self, cli_path: str, collection_key: str, timeout_seconds: int = 120) -> None:
        self.cli_path = cli_path
        self.collection_key = collection_key
        self.timeout_seconds = timeout_seconds

    def _run(self, *args: str) -> dict:
        executable = shutil.which(self.cli_path) or self.cli_path
        try:
            completed = subprocess.run(
                [executable, "--json", *args], capture_output=True, text=True,
                timeout=self.timeout_seconds, check=False,
            )
        except FileNotFoundError as error:
            raise ZoteroError("zotero-cli not found; install it or correct zotero.cli_path.") from error
        except subprocess.TimeoutExpired as error:
            raise ZoteroError(f"zotero-cli timed out: {' '.join(args)}") from error
        if completed.returncode != 0:
            raise ZoteroError(f"zotero-cli failed ({completed.returncode}): {completed.stderr.strip() or completed.stdout.strip()}")
        try:
            # JSON is specified to be stdout; retain the last nonempty line for defensive parsing.
            envelope = json.loads([line for line in completed.stdout.splitlines() if line.strip()][-1])
        except (IndexError, json.JSONDecodeError) as error:
            raise ZoteroError(f"zotero-cli did not return valid JSON: {completed.stdout!r}") from error
        if not envelope.get("ok"):
            message = envelope.get("error", {}).get("message", "unknown Zotero error")
            raise ZoteroError(message)
        return envelope["data"]

    def health_check(self) -> None:
        # A real read confirms the local API and configured destination are available.
        self._run("get", "collection-items", self.collection_key, "--limit", "1")

    def search(self, query: str) -> list[dict]:
        data = self._run("search", query, "--qmode", "everything", "--detail", "full", "--limit", "20")
        return data.get("items", [])

    def children(self, parent_key: str) -> list[dict]:
        return self._run("get", "children", parent_key).get("items", [])

    def collection_items(self) -> list[dict]:
        """Read every target-collection item as an index-lag-safe dedupe fallback."""
        offset = 0
        limit = 100
        items: list[dict] = []
        while True:
            data = self._run("get", "collection-items", self.collection_key, "--detail", "full",
                             "--limit", str(limit), "--offset", str(offset))
            page = data.get("items", [])
            items.extend(page)
            if len(page) < limit:
                return items
            offset += len(page)

    @staticmethod
    def _match_item(item: dict, paper: Paper, expected_title: str) -> bool:
        raw = item.get("raw", item)
        doi_match = paper.doi and raw.get("DOI", "").lower() == paper.doi.lower()
        arxiv_text = " ".join(str(raw.get(name, "")) for name in ("archiveID", "extra", "url"))
        arxiv_match = paper.arxiv_id and paper.arxiv_id in arxiv_text
        title_match = normalize_title(raw.get("title", item.get("title", ""))) == expected_title
        return bool(doi_match or arxiv_match or title_match)

    def find_existing(self, paper: Paper) -> ExistingItem | None:
        """DOI → arXiv → normalized title, accepting only an explicit key match."""
        candidates: list[tuple[str, str]] = []
        if paper.doi:
            candidates.append(("DOI", paper.doi))
        if paper.arxiv_id:
            candidates.append(("arXiv", paper.arxiv_id))
        candidates.append(("title", paper.title))
        expected_title = normalize_title(paper.title)
        seen_keys: set[str] = set()
        for kind, query in candidates:
            # Empty results are trusted only after _run has validated process status and JSON ok.
            for item in self.search(query):
                if self._match_item(item, paper, expected_title):
                    raw = item.get("raw", item)
                    key = item.get("key") or raw.get("key")
                    if key:
                        seen_keys.add(key)
                        children = self.children(key)
                        has_attachment = any(child.get("itemType") == "attachment" for child in children)
                        return ExistingItem(key=key, source=kind, has_attachment=has_attachment)
        # zotero-cli search can temporarily lag behind a just-created item. Scan only the
        # configured destination collection, never create or mutate it, before allowing a write.
        for item in self.collection_items():
            key = item.get("key") or item.get("raw", {}).get("key")
            if key and key not in seen_keys and self._match_item(item, paper, expected_title):
                children = self.children(key)
                has_attachment = any(child.get("itemType") == "attachment" for child in children)
                return ExistingItem(key=key, source="collection fallback", has_attachment=has_attachment)
        return None

    @staticmethod
    def _pdf_path(paper: Paper, temp_dir: Path) -> Path:
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", paper.arxiv_id or paper.title)[:80]
        return temp_dir / f"{safe_id}.pdf"

    @staticmethod
    def download_pdf(paper: Paper, temp_dir: Path, timeout: int = 45, retries: int = 3) -> Path:
        if not paper.pdf_url:
            raise ZoteroError("No public PDF URL supplied by the source.")
        temp_dir.mkdir(parents=True, exist_ok=True)
        target = ZoteroClient._pdf_path(paper, temp_dir)
        for attempt in range(retries):
            try:
                request = Request(paper.pdf_url, headers={"User-Agent": "Paper-Tracker/1.0"})
                with urlopen(request, timeout=timeout) as response, target.open("wb") as output:
                    shutil.copyfileobj(response, output)
                if target.stat().st_size < 1024 or target.read_bytes()[:5] != b"%PDF-":
                    raise ZoteroError("Downloaded content is not a plausible PDF.")
                return target
            except Exception as error:
                target.unlink(missing_ok=True)
                if attempt + 1 == retries:
                    raise ZoteroError(f"PDF download failed: {error}") from error
                time.sleep(2**attempt)
        raise AssertionError("unreachable")

    def _add_parent(self, paper: Paper) -> str:
        if paper.doi:
            data = self._run("add", "doi", paper.doi, "--collection", self.collection_key,
                             "--if-exists", "skip", "--attach-mode", "none")
        else:
            # CSL-JSON uses the metadata already returned by arXiv and avoids a second
            # network request by Zotero's URL translator.
            csl_json = {
                "type": "article-journal",
                "title": paper.title,
                "author": [{"literal": author} for author in paper.authors],
                "abstract": paper.abstract,
                "issued": {"date-parts": [[paper.published.year, paper.published.month, paper.published.day]]},
                "URL": paper.landing_url,
                "archive": "arXiv",
                "archive_location": paper.arxiv_id,
            }
            data = self._run("add", "csl-json", "--json", json.dumps(csl_json), "--collection", self.collection_key,
                             "--if-exists", "skip", "--attach-mode", "none")
        match = re.search(r"Item key:\s*`([A-Z0-9]{8})`", data.get("text", ""))
        if not match:
            raise ZoteroError(f"Could not obtain created Item Key: {data.get('text', '')}")
        return match.group(1)

    def archive(self, paper: Paper, temp_dir: Path, pdf_path: Path | None = None) -> ArchiveResult:
        existing = self.find_existing(paper)
        if existing and existing.has_attachment:
            return ArchiveResult(paper, existing.key, None, "skipped_existing", f"Existing match by {existing.source} already has an attachment.")
        try:
            # Download before creating a new parent so a network failure cannot leave
            # an otherwise-empty Zotero entry behind.
            pdf = pdf_path if pdf_path is not None else self.download_pdf(paper, temp_dir)
            if not pdf.exists() or pdf.stat().st_size < 1024:
                raise ZoteroError("Local PDF is missing or invalid.")
            with pdf.open("rb") as stream:
                header = stream.read(5)
            if header != b"%PDF-":
                raise ZoteroError("Local PDF is missing or invalid.")
        except ZoteroError as error:
            return ArchiveResult(paper, existing.key if existing else None, None, "pdf_failed", str(error))
        try:
            parent_key = existing.key if existing else self._add_parent(paper)
        except ZoteroError as error:
            return ArchiveResult(paper, existing.key if existing else None, None, "parent_failed", str(error))
        try:
            data = self._run("attach", parent_key, "--file", str(pdf.resolve()))
            match = re.search(r"key `([A-Z0-9]{8})`", data.get("text", ""))
            if not match:
                raise ZoteroError(f"Could not obtain attachment key: {data.get('text', '')}")
            attachment_key = match.group(1)
            child_keys = {child.get("key") for child in self.children(parent_key)}
            if attachment_key not in child_keys:
                raise ZoteroError("Attachment key is not a child of its parent.")
            path_data = self._run("path", attachment_key)
            local_match = re.search(r"Local path: `([^`]+)`", path_data.get("text", ""))
            if not local_match or not Path(local_match.group(1)).exists():
                raise ZoteroError("Zotero did not report an existing local attachment path.")
            return ArchiveResult(paper, parent_key, attachment_key, "archived", "Parent and local PDF attachment verified.")
        except ZoteroError as error:
            return ArchiveResult(paper, parent_key, None, "partial_parent_only", str(error))
