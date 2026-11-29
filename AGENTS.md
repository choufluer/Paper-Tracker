## Paper Tracker deployment

When a user describes a research direction, create or edit only local, Git-ignored `config.yaml` from `config.example.yaml`. Set `topic.name`, arXiv `topic.queries`, weighted `topic.rules`, required groups and both independent thresholds. Queries control recall; required groups are the hard gate for every mode. Explain that A/B/C is rule relevance, not quality. Keep the public example neutral. Validate configuration and inspect a dry-run report with positive and negative examples. Never commit local config, feedback, reports, logs, state, PDFs or keys.

Ask the user to choose `review.mode`: `rules`, `api`, `local`, or `codex`. For API mode, use only an environment variable for the key and verify it is available to the scheduled account. For local mode, verify the loopback model service and exact model. Do not enable Zotero unless the user requests it and supplies the destination collection. For `codex`, run `python src/main.py --mode production --phase prepare`, read the emitted manifest, inspect at most `review.max_full_text` promising PDFs via `--phase inspect`, write a complete `.review.json` with the schema documented in README, then run `--phase finalize --run-file ...`. Ground each decision in abstract or full-text evidence. Read historical ratings and notes as preferences only. If any step fails, report it and retain pending state; never switch silently to rules.

At deployment, ask whether weekly scheduling is wanted and request weekday and local time. On Windows for rules/api/local, preview `schedule_windows.ps1`, register only after the user has selected a time, inspect the task user, command, working directory and next run, then execute a test and inspect report/PDF/state. For codex, discover and use a supported Codex automation tool to create a project task whose prompt performs the prepare/review/finalize handoff; test it. If such a tool is unavailable, explicitly say no task was created and provide the exact prompt and schedule for UI creation. Local Codex tasks require the machine and desktop app running. On macOS/Linux, provide manual scheduler instructions.

<!-- BEGIN zotero-cli skill (managed by `zotero-mcp install-skill`) -->

## Zotero library access

Read and write a Zotero library from the shell with the `zotero-cli` command - search papers by keyword or meaning, read PDF full text and page ranges, get and set metadata, manage collections, tags, notes and annotations, add items by DOI/URL/ISBN, and export bibliographies. Use whenever the user asks about their Zotero library, references, citations, papers they have saved, or their reading notes.

Read `.agents/skills/zotero-cli/SKILL.md` before using it. Prefer it over the Zotero MCP server when you have shell access: the MCP tool schemas cost ~13k tokens of context on every request, this costs only what you run.

Quick check that it is set up: `zotero-cli config`. Pass `--json` whenever you will parse the output.

<!-- END zotero-cli skill -->
