from datetime import datetime


def test_test_report_name_includes_a_timestamp() -> None:
    arxiv_id = "2610.16324"
    now = datetime(2026, 10, 17, 17, 48, 1)
    name = f"test_report_{arxiv_id}_{now:%Y-%m-%d_%H%M%S}.md"
    assert name == "test_report_2610.16324_2026-10-17_174801.md"
