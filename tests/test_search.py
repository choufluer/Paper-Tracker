import sys
from pathlib import Path
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from search import ArxivSource


def test_queries_are_supplied_by_topic() -> None:
    source = ArxivSource(queries=("all:robot", "all:galaxy"))
    assert source.queries == ("all:robot", "all:galaxy")


def test_arxiv_entry_uses_normalized_https_links() -> None:
    entry = ET.fromstring("""
        <entry xmlns="http://www.w3.org/2005/Atom">
          <id>http://arxiv.org/abs/2611.13820v1</id>
          <published>2026-11-10T00:00:00Z</published>
          <updated>2026-11-10T00:00:00Z</updated>
          <title>CASCADE</title><summary>Abstract</summary>
          <author><name>Test Author</name></author>
        </entry>
    """)
    paper = ArxivSource()._entry_to_paper(entry)
    assert paper.landing_url == "https://arxiv.org/abs/2611.13820"
    assert paper.pdf_url == "https://arxiv.org/pdf/2611.13820"
