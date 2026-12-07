# SaaS 活跃用户日报异常诊断 Agent

输入日期，定位活跃用户日报异常。进入排查后，追溯实际产出批次，按用户明细核对清洗结果。

五步搭建流程、业务范围和实际表索引见 [后端项目搭建流程](后端项目搭建流程.md)。

## 项目目录

| 层 | 文件 | 职责 |
|---|---|---|
| 数据 | [packages/data](packages/data/) | PostgreSQL 表结构、初始化入口和样例数据 |
| 工具 | [packages/tools](packages/tools/) | 读取日报、对照各层人数、追溯批次、对比用户明细和复算清洗规则 |
| 内部取证 | [packages/evidence_service](packages/evidence_service/) | 读取业务库、复算规则及返回汇总证据 |
| 报告追问 | [packages/agent/followup](packages/agent/followup/) | 识别报告内问题、关联上一轮话题、按证据回答 |
| 诊断 | [packages/agent](packages/agent/) | LangGraph 状态、分支和诊断结果 |
| 模型 | [packages/ai](packages/ai/) | DeepSeek 接入和模型输出校验 |
| 接口 | [packages/api](packages/api/) | FastAPI 诊断入口、参数校验和响应结构 |
| 前端 | [frontend](frontend/) | 日报诊断、证据展示、历史回查和共用界面模块 |
| 命令行 | [packages/cli](packages/cli/) | 解析参数、组装诊断与可选的模型解释 |
| 测试 | [tests](tests/) | 用已知故障核对诊断结果、计数和证据缺失时的行为 |

`dq_agent/` 提供 `python -m dq_agent` 的启动入口。API 集成评测在 `packages/evals/`，模块设计与项目脚本分别在 `docs/` 和 `scripts/`。

```mermaid
flowchart LR
    A[输入待查日期] --> B[读取当天日报、历史基线和当次清洗人数]
    B -->|降幅告警、口径变化或对账有差异| C[对照原始事件、清洗层、日报]
    C --> D[追溯批次并核对清洗用户]
    D -->|名单有差异或口径变更| F[核验当次规则]
    D -->|其余情况| E
    F --> E
    B -->|没有触发详细排查| E[给出状态与原因]
```

DAU 的口径是统计日内发生过登录、创建任务或评论的去重用户数。统计日按事件发生时间归属，采集批次按入库时间归属，两者都按 UTC 自然日划分。新版日报在次日 00:00 UTC 截止收数，入库时间等于截点的事件进入新一天的采集批次。降幅达到 20% 触发固定阈值告警，达到 18% 且低于 20% 触发接近阈值告警。发现已知口径变化或当天对账发现差异也会触发详细排查。多个原因并存时合并到同一份报告。

## 本地运行

本地 PostgreSQL 使用项目内的运行时，业务演示库为 `data_quality_agent_demo`，诊断记录库为 `data_quality_agent_reports`。从项目根目录运行下列命令，启动数据库并导入合成演示数据。

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\postgres.ps1 -Action Start
.\.venv\Scripts\python.exe -m packages.cli.seed_demo
```

| 案例 | 预期诊断 |
|---|---|
| `late-arrival` | 当天发生的 40 名用户的事件在次日 03:00 UTC 入库，进入次日采集批次，诊断仍识别为当天日报的晚到 |
| `filter-loss` | 日报 60 人，实际清洗规则排除 Mobile，确认少计 40 人 |
| `filter-loss-no-rule` | 清洗少了 40 人，缺少当次规则快照，原因待确认 |
| `web-only` | 日报 60 人符合当天 Web 口径，历史双端基线需按同口径重算 |
| `report-mismatch` | 日报汇总与清洗层不一致 |
| `activity-drop` | 下降从原始层可见，仍需独立证据判断用户使用量或事件采集是否变化 |
| `healthy` | 日报与历史基线一致，结束排查 |

换一台电脑运行时，可在项目目录建立虚拟环境并安装 `requirements.txt`。运行完整测试前先启动 PostgreSQL，工作流测试使用会话临时表。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 42 天连续演示与回放

通过以下命令生成 2026-10-26 至 2026-12-06 的连续样例。前七天提供基线，后 35 天用来逐日诊断。工作日和周末人数、用户轮换、跨端活动与事件时间由固定随机种子生成。连续样例包含 18% 至 20% 的近阈值日期和低于 18% 的对照日。异常日期覆盖晚到、清洗漏计、缺规则、汇总差异、缺报、原始层下降和同日重发。缺报日保留原始事件及清洗批次。同日重发保留两次发布批次，日报表指向最后生效的版本。

```powershell
.\.venv\Scripts\python.exe -m packages.cli.seed_timeline_demo
.\.venv\Scripts\python.exe -m packages.evals.timeline_cases
```

第二版生成器使用 `data_quality_agent_timeline_v2_demo` 保存原始事件、清洗结果与日报，回放使用 `data_quality_agent_timeline_v2_reports` 保存诊断记录。第一版独立库与清单可用于对照。重复运行生成命令会复用已有数据。回放用独立的取证和诊断 API，按日期验证原因、证据和报告回查。定时巡检和日常网页仍使用各自启动时配置的数据库。 [第二版逐日评测清单](docs/demo-timeline-v2-manifest.json)

## 启动诊断 API 和内部取证服务

首次启动时，在本机 PowerShell 为两个数据库角色配置各自的随机密码，为内部接口配置令牌，并执行一次角色初始化。这三个值可以由密码管理器生成。下列命令会交互读取，输入时不会在终端显示。

```powershell
$python = '.\.venv\Scripts\python.exe'
$env:DQ_EVIDENCE_DB_PASSWORD = [pscredential]::new('local', (Read-Host '取证角色密码' -AsSecureString)).GetNetworkCredential().Password
$env:DQ_REPORT_DB_PASSWORD = [pscredential]::new('local', (Read-Host '报告角色密码' -AsSecureString)).GetNetworkCredential().Password
& $python -m packages.cli.configure_evidence --migrate-history
```

在独立的取证终端，输入取证角色密码和内部令牌，然后启动服务。旧报告迁移会筛选汇总证据并保留原诊断编号。

```powershell
$reader = [pscredential]::new('local', (Read-Host '取证角色密码' -AsSecureString)).GetNetworkCredential().Password
$env:DQ_EVIDENCE_TOKEN = [pscredential]::new('local', (Read-Host '内部取证令牌' -AsSecureString)).GetNetworkCredential().Password
$escapedReader = [uri]::EscapeDataString($reader)
$env:DQ_BUSINESS_DATABASE_URL = "postgresql://dq_evidence_reader:${escapedReader}@127.0.0.1:55434/data_quality_agent_demo"
Remove-Variable reader, escapedReader
.\.venv\Scripts\python.exe -m uvicorn packages.evidence_service.app:app --host 127.0.0.1 --port 8011
```

另开一个终端，仅为 Agent 配置同一个 `DQ_EVIDENCE_TOKEN`、报告库连接和取证地址。报告库密码使用初始化时设置的 `DQ_REPORT_DB_PASSWORD`。

```powershell
$writer = [pscredential]::new('local', (Read-Host '报告角色密码' -AsSecureString)).GetNetworkCredential().Password
$env:DQ_EVIDENCE_TOKEN = [pscredential]::new('local', (Read-Host '同一个内部取证令牌' -AsSecureString)).GetNetworkCredential().Password
$escapedWriter = [uri]::EscapeDataString($writer)
$env:DQ_REPORT_DATABASE_URL = "postgresql://dq_diagnosis_writer:${escapedWriter}@127.0.0.1:55434/data_quality_agent_reports"
Remove-Variable writer, escapedWriter
$env:DQ_EVIDENCE_URL = 'http://127.0.0.1:8011'
.\.venv\Scripts\python.exe -m uvicorn packages.api.app:app --host 127.0.0.1 --port 8000
```

本机演示验证 PostgreSQL 角色和接口的权限。实际部署时，把两个进程放到独立运行身份或容器下，分别注入凭据。业务库凭据和管理员 `.runtime/pgpass.conf` 只挂载到需要它们的运行环境。网页只连接 Agent API，内部取证端口应限制在服务网络中。

命令行诊断也使用取证接口。设置 `DQ_EVIDENCE_URL` 和 `DQ_EVIDENCE_TOKEN` 后运行：

```powershell
.\.venv\Scripts\python.exe -m dq_agent --day 2026-12-02
```

在另一个 PowerShell 发起诊断并按编号读取结果。

```powershell
$run = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/diagnoses' -ContentType 'application/json' -Body '{"day":"2026-12-02"}'
Invoke-RestMethod -Uri "http://127.0.0.1:8000/diagnoses/$($run.run_id)"
```

预期结论为 `cleaning_rule_misfilter`，前七天基线为 100 人，目标日报为 60 人，确认少计 40 人。每次按日期发起诊断会生成新的 `run_id`，输入数据和已经保存的诊断记录可以跨连接查询。接口文档位于 `http://127.0.0.1:8000/docs`。连接库缺少该日数据时记录 `missing_report`，执行异常时返回诊断编号用于查询失败状态。

## 取证失败处理

初查和详细取证各有 15 秒的总预算。遇到网络错误、超时或临时服务故障时，单次最多等待 8 秒，间隔 0.3 秒后最多再试一次。重试耗时计入总预算。令牌被拒绝、服务缺少配置、响应无法通过校验时直接结束本次诊断。

网页显示具体失败原因；报告库可用时，故障诊断按编号留存失败状态。服务日志记录阶段、错误码、实际请求次数和上游状态。取证失败时停在模型调用之前。

## 使用诊断网页

按上述步骤启动演示 API 后，打开 `http://127.0.0.1:8000/`。从落地页进入诊断台，也可以点击「诊断这个日期」预填演示日 `2026-12-02`。结果区显示前七天基线、四层人数，以及清洗漏数和采集晚到的缺失用户来源。来源人数允许跨端重叠，总人数按用户去重。「查看取证」可以展开批次、人数、来源和规则复算等汇总证据。历史列表默认显示最近 20 条，支持按待查日期筛选。选择记录或访问 `/workspace?run_id=记录编号` 可打开已保存的报告。

前端使用原生 ES Modules。落地页在 [frontend/index.html](frontend/index.html)，诊断台在 [frontend/workspace.html](frontend/workspace.html)。诊断与历史功能放在 `frontend/features/` 下，API 请求在 `frontend/api/`，共用格式和界面辅助在 `frontend/shared/`，样式在 `frontend/styles/`。浏览器和 API 使用同一个 FastAPI 服务。

落地页参考 [Mixpanel 设计分析](frontend/DESIGN.mixpanel.md)，首屏可切换四层人数、批次追溯和规则复算。字体采用规范建议的 Instrument Sans，并附 [SIL Open Font License](frontend/fonts/OFL-Instrument-Sans.txt)。诊断台的 Apple 风格参考和对应 MIT 许可分别保存在 [frontend/DESIGN.md](frontend/DESIGN.md) 和 [frontend/LICENSE.awesome-design-md](frontend/LICENSE.awesome-design-md)。

## 运行 API 集成评测

启动本地 PostgreSQL 后，从项目根目录执行以下命令。评测覆盖 DQ-01 至 DQ-12，包括多个环节同时有差异、日报降幅为零时由对账触发诊断，以及缺批次时的证据不足。每个案例在独立测试库中提交样例，调用 `POST /diagnoses`，再通过 `GET /diagnoses/{run_id}` 核对持久化结论和证据。评测结束后删除本轮创建的测试库。 [评测代码](packages/evals/api_cases.py)

```powershell
.\.venv\Scripts\python.exe -m packages.evals.api_cases -v
```

## 追问诊断报告

打开一份已完成报告，使用「追问这份报告」。支持日活与历史基线、对账、各层人数、缺失来源、名单差异、当次规则与复算、采集晚到、批次、统计口径、截点和证据缺口。网页重开后会恢复这份报告已经保存的问题、回答与处理状态。

`POST /diagnoses/{run_id}/questions` 接收 `question` 和 UUID 格式的 `request_id`，保存成功后返回 202。同一报告和提交编号只创建一条记录。请求重发时复用提交编号，用户主动再次提问时生成新编号。`GET /diagnoses/{run_id}/questions` 返回按提交顺序排列的追问。`POST /diagnoses/{run_id}/questions/{turn_id}/retry` 重新处理最新一条失败的追问。

后台按每份报告的提交顺序处理问题，通过 PostgreSQL 记录状态和 30 秒处理期限。服务重启后继续处理排队的问题，并在处理期限届满后重领中断的任务。任务最多领取两次。多轮追问沿用前一条已确认的话题，答案引用已保存的聚合证据。后端先用 [关键词表](packages/agent/followup/intent_keywords.py) 和明确句式判断意图。模糊问题交给 DeepSeek 分类，范围与证据约束继续生效。

追问保存在现有诊断记录库中。已有本地记录库可以执行 `python -m packages.cli.configure_evidence --upgrade-reports` 添加追问表，再重启诊断 API。本版每份报告共享一组对话。

| 话题 | 关键词线索 | 可直接判断的典型问法 |
|---|---|---|
| 异常与触发 | 异常、告警、触发 | 为什么判定为异常？ |
| 日活和基线 | 基线、平均、降幅 | 前七天平均日活是多少？ |
| 逐日历史 | 前七天、每天、逐日 | 过去七天每天的日活是多少？ |
| 四层人数 | 四层、原始层、清洗层 | 把四层人数分别给我看看。 |
| 人数对账 | 对账、对不上、汇总差异 | 对账差异有多大？ |
| 缺失来源 | 来源、渠道、Web、Mobile | 清洗漏掉的都来自哪个端？ |
| 名单比对 | 名单、同一批人、集合 | 复算和清洗名单一样吗？ |
| 清洗差异 | 清洗、少计、多计 | 清洗少计了多少人？ |
| 采集晚到 | 晚到、迟到、晚入库 | 采集晚到多少人？ |
| 清洗规则 | 规则、误过滤、复算 | 怎么确认是清洗规则误过滤的？ |
| 批次追溯 | 批次、上游、追溯 | 查看发布批次与入库批次。 |
| 统计口径 | 口径、有效事件、统计日活 | 当时的统计口径是什么？ |
| 报表截点 | 截点、时区、北京时间 | 日报截点是几点钟？ |
| 证据缺口 | 证据不足、待确认、补证据 | 还需要补哪些证据？ |

关键词只是线索，单独出现「清洗」或「对不上」不算精准。模型收到筛选过、数字泛化的问句和同一报告的上一轮话题，不携带报告数据。模型只返回允许的话题、要求澄清或拒绝越界。后端用当前报告中的事实生成最终答案，模型不可用时会提示说明想核对的具体内容。

## 模型接入

在网页点击「开始诊断」时，API 默认保存并展示规则结论和证据。设置 `DQ_DISABLE_LLM=0` 可以额外生成模型解释，使用进程中的 `DEEPSEEK_API_KEY`。模型解释和引用证据随同一个诊断编号保存，打开历史报告时直接读取已保存的内容。模型调用失败时，页面仍会展示规则结论和查询证据。

网络错误或超时最多再尝试一次，单次最多等待 8 秒，两次尝试加等待间隔共用 15 秒的模型调用预算。DeepSeek 返回 401 或 402 时，直接提示密钥无效或余额不足。日志和历史报告都能按诊断编号核对模型失败原因、HTTP 状态及尝试次数。

发送前用 Pydantic 校验模型报告，统一日期格式与人数类型。缺报和历史不足可以使用空值。模型只接收诊断所需的证据字段，诊断记录库存放筛选过的汇总证据。输入不合规或无法编码为 JSON 时记录 `invalid_input`，尝试次数为 0，网页继续展示规则报告。

DeepSeek 只选择本次诊断的事实编号及顺序。后端从规则报告与查询证据生成事实文字和引用，自动保留重要差异与「原因待确认」。未通过校验的输出记录为 `fact_validation_failed`，网页继续展示规则报告。没有事实记录的旧版模型解释在回查时标为未核验。

更新演示库可执行 `python -m packages.cli.seed_demo`。终端运行单次诊断时，`--llm` 仍可启用模型解释。API 回归用模拟的模型响应验证保存与回查，`packages.evals.http_latency` 单独测量规则诊断耗时。
