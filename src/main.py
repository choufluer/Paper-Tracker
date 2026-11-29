"""Command-line entry point. Defaults to read-only dry-run."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sys
from typing import Any

import yaml

from filter import score, select
from model_review import review as model_review
from report import write_report
from search import ArxivSource
from review_workflow import (append_feedback, append_review_report, create_manifest, ensure_pdf,
                             load_decisions, paper_from_json, paper_id, process_approved, read_feedback, valid_pdf)
from topic import Topic, load_topic
from zotero_client import ArchiveResult, INCOMPLETE_ARCHIVE_STATUSES, ZoteroClient, ZoteroError


ROOT = Path(__file__).resolve().parents[1]


class RunLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = None

    def __enter__(self) -> "RunLock":
        try:
            self.handle = self.path.open("x", encoding="utf-8")
            self.handle.write(str(datetime.now()))
            self.handle.flush()
        except FileExistsError as error:
            logging.getLogger(__name__).error(
                "Another tracker run is active (or its lock is stale): %s", self.path
            )
            raise RuntimeError(f"Another tracker run appears active ({self.path}). Remove only after confirming it is stale.") from error
        return self

    def __exit__(self, *_: object) -> None:
        if self.handle:
            self.handle.close()
        self.path.unlink(missing_ok=True)


def load_config(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream)
    if not isinstance(config, dict):
        raise ValueError("config.yaml must contain a mapping")
    return config


def validate_config(config: dict[str, Any]) -> None:
    for section in ("search", "filter", "paths", "review"):
        if not isinstance(config.get(section), dict):
            raise ValueError(f"{section} must be a mapping")
    for key in ("days_back", "max_arxiv_results", "page_size", "request_timeout_seconds", "request_retries"):
        if type(config["search"].get(key)) is not int or config["search"][key] < 1:
            raise ValueError(f"search.{key} must be a positive integer")
    if type(config["filter"].get("max_archive_per_run")) is not int or config["filter"]["max_archive_per_run"] < 1:
        raise ValueError("filter.max_archive_per_run must be a positive integer")
    for key in ("reports", "logs", "temp", "state", "papers"):
        if not isinstance(config["paths"].get(key), str) or not config["paths"][key].strip():
            raise ValueError(f"paths.{key} must be a nonempty path")
    for key in ("max_candidates", "max_full_text"):
        if type(config["review"].get(key)) is not int or config["review"][key] < 1:
            raise ValueError(f"review.{key} must be a positive integer")
    zotero = config.get("zotero", {})
    if not isinstance(zotero, dict) or type(zotero.get("enabled", False)) is not bool:
        raise ValueError("zotero.enabled must be true or false")
    if zotero.get("enabled"):
        for key in ("cli_path", "collection_key"):
            if not isinstance(zotero.get(key), str) or not zotero[key].strip():
                raise ValueError(f"zotero.{key} is required when enabled")
    mode = config["review"].get("mode")
    if mode not in ("rules", "api", "local", "codex"):
        raise ValueError("review.mode must be rules, api, local, or codex")
    if mode in ("api", "local"):
        settings = config["review"].get(mode)
        if not isinstance(settings, dict) or not all(isinstance(settings.get(key), str) and settings[key].strip() for key in ("base_url", "model")):
            raise ValueError(f"review.{mode}.base_url and model are required")
        if mode == "api" and not settings.get("api_key_env"):
            raise ValueError("review.api.api_key_env is required")
        if mode == "local" and not settings["base_url"].startswith(("http://127.0.0.1:", "http://localhost:")):
            raise ValueError("review.local.base_url must be loopback")


def configure_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(log_dir / f"weekly_{datetime.now():%Y-%m-%d}.log", encoding="utf-8"), logging.StreamHandler()],
    )


def last_successful_run(state_path: Path, now: datetime, topic_fingerprint: str | None = None) -> datetime | None:
    """Return the persisted completion time, ignoring malformed or future state."""
    if not state_path.exists():
        return None
    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        if topic_fingerprint is not None and payload.get("topic_fingerprint") != topic_fingerprint:
            return None
        completed = datetime.fromisoformat(payload["last_success_utc"].replace("Z", "+00:00"))
        if completed.tzinfo is None:
            raise ValueError("timestamp has no timezone")
        completed = completed.astimezone(timezone.utc)
        if completed > now:
            raise ValueError("timestamp is in the future")
        return completed
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        logging.warning("Ignoring invalid last-success state %s: %s", state_path, error)
        return None


def search_window_start(search_settings: dict[str, Any], state_path: Path, now: datetime,
                        topic_fingerprint: str | None = None) -> datetime:
    """Use a successful-run watermark plus overlap; fall back to the normal window."""
    fallback = now - timedelta(days=int(search_settings["days_back"]))
    previous = last_successful_run(state_path, now, topic_fingerprint)
    if previous is None:
        logging.info("No usable last-success state; using default %d-day window.", int(search_settings["days_back"]))
        return fallback
    overlap = timedelta(hours=int(search_settings.get("missed_run_overlap_hours", 24)))
    since = previous - overlap
    logging.info("Resuming from last successful run %s with %s overlap.", previous.isoformat(), overlap)
    return since


def save_successful_run(state_path: Path, completed_at: datetime, topic_fingerprint: str | None = None) -> None:
    """Atomically advance the watermark only after the whole run has succeeded."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = state_path.with_suffix(".tmp")
    payload = {"last_success_utc": completed_at.astimezone(timezone.utc).isoformat(),
               "topic_fingerprint": topic_fingerprint}
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(state_path)


def has_incomplete_archives(results: list[ArchiveResult]) -> bool:
    """A failed or partial archive must not advance the production watermark."""
    return any(item.status in INCOMPLETE_ARCHIVE_STATUSES for item in results)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Configurable arXiv Paper Tracker")
    parser.add_argument("--mode", choices=("dry-run", "test", "production"), default="dry-run")
    parser.add_argument("--arxiv-id", help="Exact test-only arXiv ID; cannot be used with dry-run or production")
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    parser.add_argument("--review-mode", choices=("rules", "api", "local", "codex"), help="Override review.mode from config")
    parser.add_argument("--phase", choices=("run", "prepare", "finalize", "inspect"), default="run")
    parser.add_argument("--run-file", type=Path, help="Candidate manifest for agent finalize or inspect")
    parser.add_argument("--inspect-id", help="Candidate arXiv ID to extract PDF text for agent review")
    parser.add_argument("--page-start", type=int, default=1, help="First PDF page to inspect (1-based)")
    parser.add_argument("--page-count", type=int, default=5, help="Number of PDF pages to inspect")
    return parser


def main() -> int:
    started_at = datetime.now(timezone.utc)
    parser = build_parser()
    args = parser.parse_args()
    if args.arxiv_id and args.mode != "test":
        parser.error("--arxiv-id is allowed only with --mode test")
    if args.phase in ("finalize", "inspect") and not args.run_file:
        parser.error("--run-file is required for finalize and inspect")
    if args.phase == "inspect" and not args.inspect_id:
        parser.error("--inspect-id is required for inspect")
    if args.page_start < 1 or not 1 <= args.page_count <= 10:
        parser.error("--page-start must be >= 1 and --page-count must be between 1 and 10")
    try:
        config = load_config(args.config.resolve())
        topic = load_topic(config)
        validation_config = {**config, "review": {**config.get("review", {}),
                                               "mode": args.review_mode or config.get("review", {}).get("mode")}}
        validate_config(validation_config)
    except (OSError, ValueError, KeyError) as error:
        parser.error(f"Configuration error: {error}")
    review_mode = args.review_mode or config.get("review", {}).get("mode", "rules")
    if review_mode not in ("rules", "api", "local", "codex"):
        parser.error("review.mode must be rules, api, local, or codex")
    if review_mode == "codex" and args.phase == "run" and args.mode != "dry-run":
        parser.error("codex mode requires --phase prepare, finalize, or inspect")
    if review_mode != "codex" and args.phase != "run":
        parser.error("prepare, finalize and inspect require --review-mode codex")
    if args.phase in ("prepare", "finalize") and args.mode != "production":
        parser.error("codex prepare/finalize require --mode production")
    paths = {name: ROOT / value for name, value in config["paths"].items()}
    configure_logging(paths["logs"])
    logging.info("Tracker started: mode=%s, started_at_utc=%s", args.mode, started_at.isoformat())
    try:
        with RunLock(paths["logs"] / ".weekly_tracker.lock"):
            if review_mode == "codex":
                if args.phase == "run":
                    return _run_model(args, config, paths, started_at, topic, "codex")
                return _run_agent(args, config, paths, started_at, topic)
            if review_mode in ("api", "local"):
                return _run_model(args, config, paths, started_at, topic, review_mode)
            return _run_tracker(args, config, paths, started_at, topic)
    except (RuntimeError, ZoteroError, OSError, ValueError) as error:
        ended_at = datetime.now(timezone.utc)
        logging.exception("Tracker failed: ended_at_utc=%s, elapsed=%s, reason=%s", ended_at.isoformat(), ended_at - started_at, error)
        return 1


def _approved(args, config, paths, source):
    if args.mode != "production":
        return [], True
    feedback_path = ROOT / config["review"].get("feedback_file", "feedback.csv")
    rows = read_feedback(feedback_path)
    if any(row["archive"] == "yes" for row in rows.values()) and not config.get("zotero", {}).get("enabled"):
        raise ValueError("feedback.csv has archive=yes; enable zotero or change the approval")
    if not config.get("zotero", {}).get("enabled"):
        return [], True
    return process_approved(feedback_path, paths["state"] / "archived_feedback.json", paths["papers"],
                            paths["temp"], source, config["zotero"])


def _run_tracker(args: argparse.Namespace, config: dict[str, Any], paths: dict[str, Path], started_at: datetime,
                 topic: Topic) -> int:
    try:
        search_settings = config["search"]
        source = ArxivSource(int(search_settings["request_timeout_seconds"]), int(search_settings["request_retries"]), int(search_settings["page_size"]), topic.queries)
        feedback_path = ROOT / config.get("review", {}).get("feedback_file", "feedback.csv")
        archive_outcomes: list[dict[str, str]] = []
        if args.mode == "production":
            archive_outcomes, archive_ok = _approved(args, config, paths, source)
            if not archive_ok:
                logging.error("Approved Zotero archive failed; new search was not started.")
                return 1
        now = datetime.now(timezone.utc)
        since = search_window_start(search_settings, paths["state"] / "last_success.json", now, topic.fingerprint)
        if args.arxiv_id:
            paper = source.fetch_by_id(args.arxiv_id)
            exact = select([paper], topic, 1)
            if not exact:
                raise ValueError(f"Exact arXiv ID {args.arxiv_id} is outside the configured research scope.")
            retrieved, selected = [paper], exact
        else:
            retrieved = source.fetch_recent(since, int(search_settings["max_arxiv_results"]))
            limit = 1 if args.mode == "test" else int(config["filter"]["max_archive_per_run"])
            selected = select(retrieved, topic, limit)
        logging.info("Retrieved %d papers; selected %d", len(retrieved), len(selected))
        if args.mode == "production" and source.last_stats and source.last_stats.truncated:
            raise RuntimeError("arXiv result limit reached; watermark was not advanced")
        pdf_status: dict[str, str] = {}
        download_ok = True
        if args.mode != "dry-run":
            downloaded = []
            for item in selected:
                key = paper_id(item.paper)
                try:
                    pdf = ensure_pdf(item.paper, paths["papers"])
                    if not valid_pdf(pdf):
                        raise ZoteroError(f"Downloaded PDF is invalid: {pdf}")
                    pdf_status[key] = str(pdf)
                    downloaded.append(item.paper)
                except ZoteroError as error:
                    pdf_status[key] = f"下载失败：{error}"
                    download_ok = False
            append_feedback(feedback_path, downloaded)
        else:
            logging.info("dry-run: no PDF downloaded or Zotero write performed.")
        report_name = (f"test_report_{args.arxiv_id}_{datetime.now():%Y-%m-%d_%H%M%S}.md" if args.arxiv_id
                       else f"weekly_report_{datetime.now():%Y-%m-%d}.md")
        report_path = paths["reports"] / report_name
        write_report(report_path, since, len(retrieved), selected, [], args.mode, topic.name,
                     bool(config.get("zotero", {}).get("enabled")))
        append_review_report(report_path, selected, {paper_id(item.paper) for item in selected},
                             None, pdf_status, archive_outcomes, feedback_path)
        completed_at = datetime.now(timezone.utc)
        if not download_ok:
            logging.error("PDF download incomplete; watermark was not advanced.")
            return 1
        if args.mode == "production":
            save_successful_run(paths["state"] / "last_success.json", completed_at, topic.fingerprint)
        logging.info("Tracker completed successfully: ended_at_utc=%s, elapsed=%s, report=%s", completed_at.isoformat(), completed_at - started_at, report_path)
        return 0
    except (RuntimeError, ZoteroError, OSError, ValueError) as error:
        ended_at = datetime.now(timezone.utc)
        logging.exception("Tracker failed: ended_at_utc=%s, elapsed=%s, reason=%s", ended_at.isoformat(), ended_at - started_at, error)
        return 1


def _run_agent(args: argparse.Namespace, config: dict[str, Any], paths: dict[str, Path], started_at: datetime,
               topic: Topic) -> int:
    """Two-command handoff: Codex reviews a manifest between prepare and finalize."""
    search_settings = config["search"]
    source = ArxivSource(int(search_settings["request_timeout_seconds"]),
                         int(search_settings["request_retries"]), int(search_settings["page_size"]), topic.queries)
    feedback_path = ROOT / config.get("review", {}).get("feedback_file", "feedback.csv")
    pending_path = paths["state"] / "pending_review.json"
    if args.phase == "prepare":
        if pending_path.exists():
            raise RuntimeError(f"Complete or inspect the pending review first: {pending_path}")
        archive_outcomes, archive_ok = _approved(args, config, paths, source)
        if not archive_ok:
            raise RuntimeError(f"Approved Zotero archive failed: {archive_outcomes}")
        now = datetime.now(timezone.utc)
        since = search_window_start(search_settings, paths["state"] / "last_success.json", now, topic.fingerprint)
        retrieved = source.fetch_recent(since, int(search_settings["max_arxiv_results"]))
        if source.last_stats and source.last_stats.truncated:
            raise RuntimeError("arXiv result limit reached; review not prepared")
        limit = int(config.get("review", {}).get("max_candidates", 25))
        if limit < 1:
            raise ValueError("review.max_candidates must be positive")
        candidates = select(retrieved, topic, limit, topic.model_candidate_minimum_score)
        run_file = paths["state"] / "review_runs" / f"run_{now:%Y%m%d_%H%M%S_%f}.json"
        create_manifest(run_file, since, len(retrieved), False, candidates, read_feedback(feedback_path))
        data = json.loads(run_file.read_text(encoding="utf-8"))
        data["archive_outcomes"] = archive_outcomes
        data["topic_fingerprint"] = topic.fingerprint
        run_file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending_path.parent.mkdir(parents=True, exist_ok=True)
        pending_path.write_text(json.dumps({"run_file": str(run_file.resolve())}) + "\n", encoding="utf-8")
        print(f"Prepared {len(candidates)} candidates: {run_file}")
        print(f"Agent review output: {run_file.with_suffix('.review.json')}")
        return 0

    run_file = args.run_file.resolve()
    if not pending_path.exists() or json.loads(pending_path.read_text(encoding="utf-8")).get("run_file") != str(run_file):
        raise ValueError("Run file does not match the pending agent review")
    data = json.loads(run_file.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError("Unsupported candidate manifest schema")
    if data.get("topic_fingerprint") != topic.fingerprint:
        raise ValueError("Topic changed while review was pending")
    candidates = []
    for entry in data["candidates"]:
        paper = paper_from_json(entry["paper"])
        item = score(paper, topic)
        if item is None or item.score != entry["rule_score"] or item.score < topic.model_candidate_minimum_score:
            raise ValueError("Filtering rules changed while agent review was pending")
        candidates.append(item)
    if args.phase == "inspect":
        match = next((item.paper for item in candidates if paper_id(item.paper) == args.inspect_id), None)
        if match is None:
            raise ValueError("inspect-id is not in the pending candidates")
        from PyPDF2 import PdfReader
        pdf = ZoteroClient._pdf_path(match, paths["temp"])
        if not valid_pdf(pdf):
            pdf = ZoteroClient.download_pdf(match, paths["temp"])
        reader = PdfReader(pdf)
        start = args.page_start - 1
        if start >= len(reader.pages):
            raise ValueError(f"PDF has only {len(reader.pages)} pages")
        excerpt = "\n".join(page.extract_text() or "" for page in reader.pages[start:start + args.page_count])[:18000]
        print(json.dumps({"arxiv_id": args.inspect_id, "pages": len(reader.pages),
                          "page_start": args.page_start, "page_count": min(args.page_count, len(reader.pages) - start),
                          "text": excerpt}, ensure_ascii=False))
        return 0

    decisions = load_decisions(run_file.with_suffix(".review.json"), candidates)
    recommended = {key for key, decision in decisions.items() if decision.recommend}
    if len(recommended) > int(config["filter"]["max_archive_per_run"]):
        raise ValueError("Agent recommended more than filter.max_archive_per_run papers")
    pdf_status: dict[str, str] = {}
    download_ok = True
    downloaded = []
    for item in candidates:
        key = paper_id(item.paper)
        if key in recommended:
            try:
                pdf = ensure_pdf(item.paper, paths["papers"])
                if not valid_pdf(pdf):
                    raise ZoteroError(f"Downloaded PDF is invalid: {pdf}")
                pdf_status[key] = str(pdf)
                downloaded.append(item.paper)
            except ZoteroError as error:
                pdf_status[key] = f"下载失败：{error}"
                download_ok = False
    append_feedback(feedback_path, downloaded)
    since = datetime.fromisoformat(data["since_utc"])
    report_path = paths["reports"] / f"weekly_report_{datetime.now():%Y-%m-%d}.md"
    selected = [item for item in candidates if paper_id(item.paper) in recommended]
    write_report(report_path, since, int(data["retrieved"]), selected, [], "codex", topic.name,
                 bool(config.get("zotero", {}).get("enabled")))
    append_review_report(report_path, candidates, recommended, decisions, pdf_status,
                         data.get("archive_outcomes", []), feedback_path)
    if not download_ok:
        logging.error("Recommended PDF download incomplete; pending review retained for retry.")
        return 1
    save_successful_run(paths["state"] / "last_success.json", datetime.now(timezone.utc), topic.fingerprint)
    pending_path.unlink()
    logging.info("Agent review completed: %s", report_path)
    return 0


def _run_model(args: argparse.Namespace, config: dict[str, Any], paths: dict[str, Path], started_at: datetime,
               topic: Topic, mode: str) -> int:
    """Persist candidates before the first model request so a failure can retry them."""
    settings = config["search"]
    source = ArxivSource(settings["request_timeout_seconds"], settings["request_retries"],
                         settings["page_size"], topic.queries)
    feedback_path = ROOT / config["review"].get("feedback_file", "feedback.csv")
    pending = paths["state"] / "pending_review.json"
    if pending.exists() and args.mode != "production":
        raise ValueError(f"Complete pending production review first: {pending}")
    if pending.exists():
        data = json.loads(pending.read_text(encoding="utf-8"))
        run_file = Path(data["run_file"])
        manifest = json.loads(run_file.read_text(encoding="utf-8"))
        if manifest.get("topic_fingerprint") != topic.fingerprint or manifest.get("review_mode") != mode:
            raise ValueError("Pending review belongs to another topic or mode")
        candidates = []
        for entry in manifest["candidates"]:
            item = score(paper_from_json(entry["paper"]), topic)
            if item is None or item.score != entry["rule_score"]:
                raise ValueError("Rules changed while review was pending")
            candidates.append(item)
    else:
        outcomes, archive_ok = _approved(args, config, paths, source)
        if not archive_ok:
            raise RuntimeError(f"Approved archive failed: {outcomes}")
        now = datetime.now(timezone.utc)
        since = search_window_start(settings, paths["state"] / "last_success.json", now, topic.fingerprint)
        retrieved = [source.fetch_by_id(args.arxiv_id)] if args.arxiv_id else source.fetch_recent(since, settings["max_arxiv_results"])
        if args.mode == "production" and source.last_stats and source.last_stats.truncated:
            raise RuntimeError("arXiv result limit reached; watermark unchanged")
        limit = 1 if args.mode == "test" else config["review"]["max_candidates"]
        candidates = select(retrieved, topic, limit, topic.model_candidate_minimum_score)
        if args.arxiv_id and not candidates:
            raise ValueError("Exact arXiv ID is outside the configured research scope")
        run_file = paths["state"] / "review_runs" / f"run_{now:%Y%m%d_%H%M%S_%f}.json"
        create_manifest(run_file, since, len(retrieved), False, candidates, read_feedback(feedback_path))
        manifest = json.loads(run_file.read_text(encoding="utf-8"))
        manifest.update(topic_fingerprint=topic.fingerprint, review_mode=mode, archive_outcomes=outcomes)
        run_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.mode != "dry-run":
            pending.parent.mkdir(parents=True, exist_ok=True)
            pending.write_text(json.dumps({"run_file": str(run_file.resolve())}) + "\n", encoding="utf-8")
    if args.mode == "dry-run":
        report_path = paths["reports"] / f"weekly_report_{datetime.now():%Y-%m-%d}.md"
        write_report(report_path, datetime.fromisoformat(manifest["since_utc"]), manifest["retrieved"],
                     candidates, [], "dry-run", topic.name, bool(config.get("zotero", {}).get("enabled")))
        append_review_report(report_path, candidates, {paper_id(item.paper) for item in candidates}, None,
                             {}, manifest.get("archive_outcomes", []), feedback_path)
        print(f"Model candidates: {run_file}")
        return 0
    decision_file = run_file.with_suffix(".review.json")
    if decision_file.exists():
        decisions = load_decisions(decision_file, candidates)
    else:
        decisions = model_review(candidates, topic, read_feedback(feedback_path), config["review"], mode, paths["temp"])
        decision_file.write_text(json.dumps({"schema_version": 1, "decisions": [decision.__dict__ for decision in decisions.values()]},
                                            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    recommended = {key for key, decision in decisions.items() if decision.recommend}
    if len(recommended) > config["filter"]["max_archive_per_run"]:
        raise ValueError("Model recommended more than filter.max_archive_per_run papers")
    downloaded = []
    pdf_status = {}
    download_ok = True
    for item in candidates:
        key = paper_id(item.paper)
        if key in recommended:
            try:
                pdf = ensure_pdf(item.paper, paths["papers"])
                if not valid_pdf(pdf):
                    raise ZoteroError(f"Invalid downloaded PDF: {pdf}")
                pdf_status[key] = str(pdf)
                downloaded.append(item.paper)
            except (OSError, ZoteroError) as error:
                pdf_status[key] = f"下载失败：{error}"
                download_ok = False
    append_feedback(feedback_path, downloaded)
    report_path = paths["reports"] / (f"test_report_{args.arxiv_id}_{datetime.now():%Y-%m-%d_%H%M%S}.md" if args.arxiv_id
                                      else f"weekly_report_{datetime.now():%Y-%m-%d}.md")
    selected = [item for item in candidates if paper_id(item.paper) in recommended]
    write_report(report_path, datetime.fromisoformat(manifest["since_utc"]), manifest["retrieved"], selected,
                 [], mode, topic.name, bool(config.get("zotero", {}).get("enabled")))
    append_review_report(report_path, candidates, recommended, decisions, pdf_status,
                         manifest.get("archive_outcomes", []), feedback_path)
    if not download_ok:
        logging.error("PDF download incomplete; pending review retained")
        return 1
    if args.mode == "production":
        save_successful_run(paths["state"] / "last_success.json", datetime.now(timezone.utc), topic.fingerprint)
        pending.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
