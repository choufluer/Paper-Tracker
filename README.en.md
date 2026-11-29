# Paper Tracker

[简体中文](README.md)

Paper Tracker is a configurable arXiv paper tracking tool. It searches for papers in a user-defined research area, generates Markdown reports using fixed rules or optional model-based review, and saves PDFs of recommended papers locally. Users can record their reading preferences in a feedback file and decide whether to archive papers in Zotero.

![Hand-drawn Paper Tracker workflow](assets/workflow-handdrawn-en.png)

The project currently supports arXiv as its paper source and can be run manually or on an optional weekly schedule.

## Requirements and Installation

- Python 3.11 or later
- For model-based review, an available OpenAI-compatible Chat Completions service or a Codex environment
- For Zotero archiving, a configured `zotero-cli` and an accessible local Zotero library

Run the following commands from the project directory:

```powershell
python -m pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
python src/main.py --mode dry-run
```

On macOS and Linux, replace the second command with `cp config.example.yaml config.yaml`. Before the first run, edit the research area in `config.yaml`. The `config.yaml` file, feedback, reports, PDFs, and run state are local data and should not be committed to a public repository.

## Configure a Research Area

`config.example.yaml` provides a general-purpose rules template that you can customize:

- `topic.queries` defines the search scope using [arXiv query syntax](https://info.arxiv.org/help/api/user-manual.html#search_query_and_id_list).
- `topic.rules` assigns weights to keywords found in paper titles and abstracts; each matching rule contributes its weight once.
- `topic.required_rule_groups` defines hard requirements shared by all review modes. At least one rule in each group must match, and every group must be satisfied.
- `topic.model_candidate_minimum_score` is the minimum rule score for model or Codex review; `topic.rules_recommend_minimum_score` is the recommendation threshold in fixed-rule mode.
- `topic.tier_b_score` and `topic.tier_a_score` define the B and A boundaries in reports. A/B/C indicate **rule-based relevance only**; they do not represent paper quality or determine a model's final recommendation.

You can write the configuration yourself or describe your research topic, preferred methods, and exclusions to a deployment agent, which can generate a local `config.yaml` and check the queries and rules against positive and negative examples. After the topic configuration changes, the next production run uses the default search window instead of the previous topic's successful-run watermark.

## Review Modes

Set `review.mode` in `config.yaml`:

| Mode | Selection method | Requirements |
|---|---|---|
| `rules` | Recommend directly from fixed rules | No model service required |
| `api` | Review with a cloud model | Configure an OpenAI-compatible endpoint and provide the API key through an environment variable |
| `local` | Review with a local model | Start a local OpenAI-compatible service and configure the model name |
| `codex` | Review with Codex | Run `prepare`, review with a person or Codex, then run `finalize` |

The `api` and `local` modes first evaluate the titles and abstracts of up to `review.max_candidates` papers. They then extract part of the full text from up to `review.max_full_text` high-potential papers for verification. Model output must pass structural validation. If the endpoint times out, returns invalid output, or full-text extraction fails, the candidate list remains in `state/` for a later retry; the program does not automatically fall back to fixed rules.

### API and Local Models

Set `base_url` and `model` under `review.api` or `review.local`. The API key is read from the environment variable specified by `review.api.api_key_env`. For example, the sample configuration uses `PAPER_TRACKER_API_KEY`:

```powershell
$env:PAPER_TRACKER_API_KEY = 'your-api-key'
python src/main.py --mode production
```

Local mode can connect to services such as Ollama and LM Studio that expose a compatible endpoint. For scheduled API runs, the key must remain available to the account running the scheduled task; an environment variable set temporarily in the current terminal will not automatically be available to future runs. Do not put the key in the configuration file or scheduled-task command.

### Codex Handoff Mode

In Codex mode, Python prepares candidates, validates review results, and completes the report. Codex makes the review decisions between the two commands:

```powershell
python src/main.py --mode production --phase prepare
$runFile = 'state/review_runs/run_actual_filename.json'  # Replace with the manifest path printed by prepare
python src/main.py --mode production --phase inspect --run-file $runFile --inspect-id 2401.00001
python src/main.py --mode production --phase finalize --run-file $runFile
```

`prepare` prints the candidate manifest path and the path of its corresponding `.review.json` file. Based on titles, abstracts, and full text inspected when needed, the reviewer writes one decision for **every candidate**. The result file uses the format `{"schema_version":1,"decisions":[...]}`. Each decision contains `arxiv_id`, a Boolean `recommend`, an integer `relevance` from 0 to 5, `evidence_level` (`abstract` or `full_text`), and nonempty `rationale`, `contribution`, and `experiments` fields. `finalize` validates the results, generates the report, and downloads recommended PDFs. Historical ratings and notes serve only as preference references; they do not automatically change search queries or fixed rules.

## Running the Tracker and Viewing Output

```powershell
python src/main.py                            # dry-run: search, filter, and generate a report
python src/main.py --mode test --arxiv-id 2401.00001
python src/main.py --mode production
```

`--review-mode` can temporarily override the configured review mode. `--arxiv-id` is available only in `test` mode, and the paper must still meet the current topic requirements. A `dry-run` does not download recommended PDFs or archive papers in Zotero; `test` does not advance the successful-run watermark. If a production run encounters truncated arXiv results, a model failure, or a failed recommended-PDF download, it does not advance the watermark.

Reports are saved in `reports/`, and recommended papers' PDFs are saved in `papers/`. Papers that were not recommended and papers whose PDFs could not be downloaded can still be viewed in the report.

## Feedback and Zotero Archiving

The program adds a paper to `feedback.csv` only when it is **recommended and its local PDF passes validation**. Repeated runs do not overwrite existing ratings, notes, or archiving decisions. The feedback fields work as follows:

You can edit feedback without changing the CSV directly. Run this command from the project directory when you want to provide feedback:

```powershell
python src/feedback_editor.py
```

On Windows, you can install a Start Menu shortcut for the current user once from the project directory:

```powershell
.\install_feedback_shortcut.ps1 -Preview  # Check the Python and project paths first
.\install_feedback_shortcut.ps1           # Install; run again after moving the project
```

Then press **Win → type PTF → Enter** to open the feedback page without remembering the Python command. The shortcut keeps a terminal window open; press `Ctrl+C` or close the window to stop the editor. It does not create a background service for scheduled tracking. To remove the shortcut, run `.\install_feedback_shortcut.ps1 -Remove`. If it does not appear in Start Menu search immediately, try again later or check the current user's Start Menu Programs folder.

The command opens a local browser page where you can choose a blank rating or a score from 0 to 5, enter notes, and select a blank, `yes`, or `no` archiving decision for each paper. The page binds only to `127.0.0.1` and runs on demand; it does not need to be open during scheduled tracking. Newly downloaded and validated recommendations enter the feedback file with blank values. Saved ratings and notes inform the next model review, while `archive=yes` is processed on the next production run. Press `Ctrl+C` to stop the editor. If an older CSV contains invalid values, the page requires you to correct them explicitly. If a tracking run changes the CSV while the page is open, refresh before saving. You may still edit the CSV manually when the page is closed, but the program rejects invalid values.

| Field | Meaning |
|---|---|
| `rating` | A score from 0 to 5, or blank; used as a preference reference in later model reviews |
| `notes` | Free-form preference notes |
| blank `archive` | Keep only the local PDF; do not archive in Zotero yet |
| `archive=yes` | Attempt Zotero archiving on the next production run |
| `archive=no` | Explicitly decline archiving; the downloaded PDF is not deleted |

Zotero is disabled by default. To enable it, add the following to your local `config.yaml`:

```yaml
zotero:
  enabled: true
  cli_path: zotero-cli
  collection_key: your_collection_key
```

You can also provide the target collection during initial deployment and have the deployment agent configure it. Archiving processes only papers explicitly marked `archive=yes` and verifies the corresponding PDF in `papers/` before archiving. If the file is missing or invalid, the archiving decision remains pending; the program does not download a replacement and immediately write it to Zotero. Successfully processed records are stored in `state/archived_feedback.json` to prevent duplicate archiving.

## Weekly Scheduling

During deployment, you can choose whether to enable scheduled runs and specify a day of the week and local time. Manual runs remain available if no schedule is configured.

On Windows, `rules`, `api`, and `local` modes can use `schedule_windows.ps1` to create a Task Scheduler task. By default, the script only previews the task settings; adding `-Register` registers the task:

```powershell
.\schedule_windows.ps1 -Weekday Monday -Time 09:00
.\schedule_windows.ps1 -Weekday Monday -Time 09:00 -Register
```

The task uses the currently signed-in account and runs only while that account is signed in; the computer and any required local model service must be available when it runs. After creating the task, the deployment agent should verify its command, working directory, account, and next run time, then perform a test run and inspect the report, PDFs, and run state.

The `codex` mode should use a project task created in a Codex desktop environment that supports scheduled tasks. That task performs `prepare`, review, and `finalize`. The computer and desktop application must remain running for access to local project files. If the deployment environment has no task-creation tool, the deployment agent should state clearly that no task was created and provide instructions that can be used in the interface. macOS and Linux users can configure scheduled runs themselves with cron, launchd, or a systemd timer.
