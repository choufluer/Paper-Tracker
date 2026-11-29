import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zotero_client import INCOMPLETE_ARCHIVE_STATUSES, ZoteroClient, ZoteroError, normalize_title
from search import Paper
from datetime import datetime, timezone


def test_normalize_title() -> None:
    assert normalize_title("Example: A Study!") == "exampleastudy"


def test_run_rejects_non_json_output() -> None:
    class Completed:
        returncode = 0
        stdout = "not json"
        stderr = ""
    with patch("zotero_client.subprocess.run", return_value=Completed()):
        try:
            ZoteroClient("zotero-cli", "ABCD1234")._run("get", "collections")
        except Exception as error:
            assert "valid JSON" in str(error)
        else:
            raise AssertionError("invalid CLI output must fail")


def test_collection_fallback_detects_a_recent_arxiv_item() -> None:
    now = datetime.now(timezone.utc)
    paper = Paper("Exact Title", [], "", "2610.16324", None, now, now, "arXiv", "https://arxiv.org/abs/2610.16324", None)
    client = ZoteroClient("zotero-cli", "ABCD1234")
    client.search = lambda _query: []
    client.collection_items = lambda: [{"key": "ABC12345", "raw": {"key": "ABC12345", "title": "Exact Title", "extra": "arXiv:2610.16324v1"}}]
    client.children = lambda _key: [{"itemType": "attachment"}]
    result = client.find_existing(paper)
    assert result is not None
    assert result.key == "ABC12345"
    assert result.source == "collection fallback"


def _paper(doi: str | None = None) -> Paper:
    now = datetime(2026, 11, 10, tzinfo=timezone.utc)
    return Paper(
        "CASCADE", ["Jinchan Kim", "Jinhee Im"], "A logical anomaly paper.",
        "2611.13820", doi, now, now, "arXiv",
        "https://arxiv.org/abs/2611.13820", "https://arxiv.org/pdf/2611.13820",
    )


def test_no_doi_parent_uses_local_csl_json() -> None:
    client = ZoteroClient("zotero-cli", "ABCD1234")
    calls: list[tuple[str, ...]] = []

    def fake_run(*args: str) -> dict:
        calls.append(args)
        return {"text": "Item key: `ABCD1234`"}

    client._run = fake_run  # type: ignore[method-assign]
    assert client._add_parent(_paper()) == "ABCD1234"

    args = calls[0]
    assert args[:3] == ("add", "csl-json", "--json")
    metadata = json.loads(args[3])
    assert metadata["title"] == "CASCADE"
    assert metadata["archive"] == "arXiv"
    assert metadata["archive_location"] == "2611.13820"
    assert metadata["URL"] == "https://arxiv.org/abs/2611.13820"
    assert "--collection" in args and "ABCD1234" in args
    assert "--if-exists" in args and "skip" in args
    assert "--attach-mode" in args and "none" in args


def test_pdf_failure_does_not_create_parent(tmp_path: Path) -> None:
    client = ZoteroClient("zotero-cli", "ABCD1234")
    client.find_existing = lambda _paper: None  # type: ignore[method-assign]
    client.download_pdf = lambda *_args: (_ for _ in ()).throw(ZoteroError("network unavailable"))  # type: ignore[method-assign]
    client._add_parent = lambda _paper: (_ for _ in ()).throw(AssertionError("must not create parent"))  # type: ignore[method-assign]

    result = client.archive(_paper(), tmp_path)

    assert result.status == "pdf_failed"
    assert result.parent_key is None
    assert result.status in INCOMPLETE_ARCHIVE_STATUSES
