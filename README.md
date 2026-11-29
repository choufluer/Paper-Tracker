# Paper Tracker

[English](README.en.md)

Paper Tracker 是一个可配置的 arXiv 论文追踪工具。项目根据用户定义的研究方向检索论文，通过固定规则或可选的模型复筛生成 Markdown 报告，并将推荐论文的 PDF 保存到本地。用户可以通过反馈文件记录阅读偏好，并决定是否将论文归档到 Zotero。

![Paper Tracker 手绘工作流程图](assets/workflow-handdrawn.png)

目前支持 arXiv 作为论文来源，提供手动运行和可选的每周定时运行方式。

## 环境要求与安装

- Python 3.11 或更新版本
- 使用模型复筛时，需要可用的 OpenAI 兼容 Chat Completions 服务或 Codex 运行环境
- 使用 Zotero 归档时，需要已配置的 `zotero-cli` 和可访问的 Zotero 本地库

在项目目录执行：

```powershell
python -m pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
python src/main.py --mode dry-run
```

macOS 和 Linux 用户可将第二条命令改为 `cp config.example.yaml config.yaml`。首次运行前，应先编辑 `config.yaml` 中的研究方向。`config.yaml`、反馈文件、报告、PDF 和运行状态均为本地数据，不提交到公开仓库。

## 配置研究方向

`config.example.yaml` 提供可修改的通用规则模板：

- `topic.queries` 使用 [arXiv 查询语法](https://info.arxiv.org/help/api/user-manual.html#search_query_and_id_list)确定检索范围。
- `topic.rules` 为标题和摘要中的关键词设置权重；每条规则命中后计一次分。
- `topic.required_rule_groups` 是所有筛选模式共用的硬性条件。每组至少命中一条规则，且所有组都必须满足。
- `topic.model_candidate_minimum_score` 是进入模型或 Codex 复筛的最低规则分；`topic.rules_recommend_minimum_score` 是固定规则模式的推荐门槛。
- `topic.tier_b_score` 和 `topic.tier_a_score` 定义报告中的 B、A 级分界线。A/B/C **仅表示规则相关性**，不代表论文质量，也不决定模型的最终推荐结果。

可以自行编写配置，也可以在部署时向 agent 描述研究主题、关注的方法和排除范围，由 agent 生成本地 `config.yaml`，并使用正反例检查查询及规则。修改主题配置后，下一次生产运行将使用默认检索时间窗口，不沿用旧主题的成功运行水位。

## 筛选模式

在 `config.yaml` 中设置 `review.mode`：

| 模式 | 筛选方式 | 运行要求 |
|---|---|---|
| `rules` | 固定规则直接推荐 | 无需模型服务 |
| `api` | 云端模型复筛 | 配置 OpenAI 兼容接口，并通过环境变量提供密钥 |
| `local` | 本地模型复筛 | 启动本机 OpenAI 兼容服务并配置模型名称 |
| `codex` | Codex 复筛 | 依次执行 `prepare`、人工或 Codex 审阅、`finalize` |

`api` 和 `local` 模式先评估最多 `review.max_candidates` 篇论文的标题与摘要，再对最多 `review.max_full_text` 篇高潜力论文提取部分全文进行核验。模型输出必须通过结构校验。接口超时、输出无效或全文提取失败时，候选清单保留在 `state/`，后续运行可重试；程序不会自动改用固定规则。

### API 与本地模型

在 `review.api` 或 `review.local` 中填写 `base_url` 和 `model`。API 密钥由 `review.api.api_key_env` 指定的环境变量读取。例如，示例配置使用 `PAPER_TRACKER_API_KEY`：

```powershell
$env:PAPER_TRACKER_API_KEY = '你的密钥'
python src/main.py --mode production
```

本地模式可连接 Ollama、LM Studio 等提供兼容接口的服务。定时运行 API 模式时，密钥必须对计划任务的运行账户持续可用；当前终端中临时设置的环境变量不会自动传入未来的任务。不要将密钥写入配置文件或任务命令。

### Codex 交接模式

Codex 模式由 Python 准备候选、校验复筛结果并完成报告；模型判断由 Codex 在两步命令之间执行：

```powershell
python src/main.py --mode production --phase prepare
$runFile = 'state/review_runs/run_实际文件名.json'  # 替换为 prepare 输出的候选清单路径
python src/main.py --mode production --phase inspect --run-file $runFile --inspect-id 2401.00001
python src/main.py --mode production --phase finalize --run-file $runFile
```

`prepare` 会打印候选清单和对应的 `.review.json` 路径。审阅者根据标题、摘要及按需查看的全文，为**每篇候选**写入一条决定。结果文件采用 `{"schema_version":1,"decisions":[...]}` 格式；每条决定包含 `arxiv_id`、布尔值 `recommend`、0–5 的整数 `relevance`、`evidence_level`（`abstract` 或 `full_text`），以及非空的 `rationale`、`contribution` 和 `experiments`。`finalize` 校验结果后生成报告并下载推荐 PDF。历史评分和备注仅作为偏好参考，不会自动改变检索查询或固定规则。

## 运行与输出

```powershell
python src/main.py                            # dry-run：检索、筛选并生成报告
python src/main.py --mode test --arxiv-id 2401.00001
python src/main.py --mode production
```

`--review-mode` 可临时覆盖配置中的筛选模式。`--arxiv-id` 仅用于 `test`，且论文仍须满足当前主题条件。`dry-run` 不下载推荐 PDF，也不归档 Zotero；`test` 不推进成功运行水位。生产运行遇到 arXiv 结果截断、模型失败或推荐 PDF 下载失败时，不推进成功运行水位。

报告保存在 `reports/`，推荐论文的 PDF 保存在 `papers/`。未推荐的论文以及 PDF 下载失败的论文仍可在报告中查看。

## 反馈与 Zotero 归档

仅当论文**被推荐且本地 PDF 校验成功**时，程序才会将其加入 `feedback.csv`。重复运行不会覆盖已有的评分、备注或归档决定。反馈字段的含义如下：

无需直接编辑 CSV。需要填写反馈时，在项目目录运行：

```powershell
python src/feedback_editor.py
```

Windows 用户还可在项目目录执行一次以下命令，为当前用户安装开始菜单快捷方式：

```powershell
.\install_feedback_shortcut.ps1 -Preview  # 先核对 Python 和项目路径
.\install_feedback_shortcut.ps1           # 安装；项目移动后可再次运行更新路径
```

之后按 **Win → 输入 PTF → Enter** 即可打开反馈页面，不需要记住 Python 命令。快捷方式会保留终端窗口，按 `Ctrl+C` 或关闭窗口即可停止服务；不会为定时抓取创建后台服务。需要移除快捷方式时运行 `.\install_feedback_shortcut.ps1 -Remove`。开始菜单搜索结果若未立即出现，可稍后重试或在当前用户的开始菜单“程序”目录中核对快捷方式。

命令会在本机浏览器打开反馈页面，用户可为每篇论文选择空白或 0–5 分、填写备注，并从空白、`yes`、`no` 中选择归档决定。页面仅绑定 `127.0.0.1`，按需启动即可；定时抓取时无需打开，抓取成功后的新论文会以空白反馈入表。关闭页面后，已保存的评分与备注会在下一次模型复筛中用作偏好参考，`archive=yes` 会在下一次生产运行时尝试归档。按 `Ctrl+C` 关闭编辑服务。旧 CSV 若包含非法值，页面会要求明确修正；若抓取任务在页面打开期间更新了 CSV，需刷新页面后再保存。网页未开启时，仍可手动编辑 CSV，但程序会拒绝非法值。

| 字段 | 含义 |
|---|---|
| `rating` | 0–5 分或留空；影响后续模型复筛时的偏好参考 |
| `notes` | 自由填写的偏好备注 |
| `archive` 留空 | 仅保留本地 PDF，暂不归档 Zotero |
| `archive=yes` | 下次生产运行尝试归档 Zotero |
| `archive=no` | 明确不归档；不会删除已下载的 PDF |

Zotero 默认关闭。如需启用，在本地 `config.yaml` 中配置：

```yaml
zotero:
  enabled: true
  cli_path: zotero-cli
  collection_key: your_collection_key
```

用户也可以在初始部署时提供目标 collection，让部署 agent 完成配置。归档仅处理显式标记为 `archive=yes` 的论文，并在归档前核验 `papers/` 中的 PDF。文件缺失或无效时，归档决定保留待处理状态，不会临时下载后直接写入 Zotero。已成功处理的记录保存在 `state/archived_feedback.json`，用于避免重复归档。

## 每周定时运行

部署时可选择是否启用定时运行，并指定星期几和本地时间；未设置定时任务时仍可手动运行。

Windows 上，`rules`、`api` 和 `local` 模式可使用 `schedule_windows.ps1` 创建任务计划。脚本默认只预览任务设置，添加 `-Register` 后才会注册任务：

```powershell
.\schedule_windows.ps1 -Weekday Monday -Time 09:00
.\schedule_windows.ps1 -Weekday Monday -Time 09:00 -Register
```

任务使用当前登录账户，并仅在该账户登录时运行；电脑及所需的本地模型服务应在运行时保持可用。部署 agent 应在创建后核对任务命令、工作目录、运行账户和下次运行时间，并执行一次试跑，检查报告、PDF 与运行状态。

`codex` 模式应在支持定时任务的 Codex 桌面环境中创建项目任务，由任务执行 `prepare`、复筛和 `finalize`。访问本地项目文件时，电脑和桌面应用需保持运行。如果部署环境没有创建任务的工具，部署 agent 应明确告知任务尚未创建，并提供可在界面中使用的任务指令。macOS 和 Linux 用户可自行通过 cron、launchd 或 systemd timer 配置定时运行。
