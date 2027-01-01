# Phase 3 总目标、范围与任务 DAG

本文件写 P3 的目标、范围、现役 DAG 和 **P3 期间新增的欠债**。P2 转入的活欠债仍在 [P2 PLAN](../phase2/PHASE2_PLAN.md) 原行维护：那里不再新增条目，状态变化（关闭、改指向）在原行更新。裁决以 [P3 DECISIONS](DECISIONS.md) 和仍有效的 [P2 DECISIONS](../phase2/DECISIONS.md)（`docs/phase2/DECISIONS.md`）为准。当前状态与下一棒指针只见 [STATUS](STATUS.md)。

## 1. P3 总目标与收口标准

P3 在 P2 已收口的部门试点基础上，补上**系统代为提交的低风险写入**，并让对话能跨重启延续、记住本人偏好。依据：[P3 DECISIONS 2026-11-20「P3 范围与文档建立」](DECISIONS.md#2026-11-20--裁决p3-范围与文档建立)。

**必达**（全部达成即收口）：

| # | 内容 | 承接 |
|---|---|---|
| 1 | 系统代提交 OA 待办「审批同意」，经确认卡授权、受版本绑定保护；覆盖它的 Golden（含负向与边界） | `P2-LOW-RISK-WRITE-001`（BLOCKED 于 OA 审批提交接口结构）→ `P2-GOLDEN-002` |
| 2 | 对话历史持久化（侧栏重开、重启续聊、本人删除）与个人记忆（自动记住偏好与工作背景，本人可查改删） | `P2-CHAT-HISTORY-PERSIST-001` → `P2-MEMORY-001`，**均已于 2026-11-20 合并，达成** |

**机会**（不阻塞收口）：知识库（个人/部门两级资料空间）；下表其余任务；P2 转入的真实验收欠债。

**排除**：IM 正式环境；问一问 / RAG；DB Gateway；Memory 六层的后四层；Skill CI/CD 完整生命周期；原生业务客户端；卡片多密度渲染；`WorkCandidate` 链路。

> 必达第 1 项仍取决于项目外的输入（OA 审批提交接口结构）。拿到前不猜 endpoint、字段、错误码或回滚语义。

## 2. 未到位的外部输入

| 阻塞项 | 必需外部输入 | 对收口的影响 |
|---|---|---|
| `P2-LOW-RISK-WRITE-001` | OA 审批提交动作的协议结构 | 必达阻塞；未落地则 `P2-GOLDEN-002` 无题可冻 |
| `P2-HIKVISION-ADAPTER-001` | 具体只读用例、现场版本、API/SDK、测试环境、部门共享账号与设备/区域范围 | 机会层 |
| `P2-FEEDBACK-LOOP-001` | 获批的 Scope | 机会层 |

## 3. 现役 DAG

P2 转入的任务保留原编号；详细边界见 P2 PLAN 原行（[现役 DAG](../phase2/PHASE2_PLAN.md#现役-dag未完成任务已完成视觉棒与本次合并关闭的原两行保留为承接说明)）。

| task_id | 层 | 预判档位 | 现状 / BLOCKED |
|---|---|---|---|
| `P2-LOW-RISK-WRITE-001` | 必达 | A | BLOCKED：OA 审批提交接口结构 |
| `P2-GOLDEN-002` | 必达 | A | 依赖上一项 |
| `P2-CHAT-HISTORY-PERSIST-001` | 必达 | A（高风险） | 已完成：2026-11-20 合并（PR #307） |
| `P2-MEMORY-001` | 必达 | A（高风险） | 已完成：2026-11-20 合并（PR #308） |
| `P3-IDENTITY-SWITCH-001` | 机会 | A（高风险） | 已完成：2026-11-21 合并（PR #310） |
| `P3-CHAT-HISTORY-FIX-001` | 机会 | B（高风险） | 已完成：2026-11-22 合并（PR #311） |
| `P3-EMOBILE-BROWSER-INTEROP-001` | 机会 | A（高风险） | 内网试点已确认 HTTP＋WS，验证文字收发及指定旧群发言人。后续由统一会话接续。 |
| `P3-EMOBILE-UNIFIED-CHAT-001` | 机会 | A（高风险） | 已在试点验证原消息页文字收发、回复、插槽开关、部分头像及历史分页。首次联系和更早的历史留存仍缺证据。 |
| `P3-EMOBILE-BROWSER-MEDIA-001` | 机会 | A（高风险） | 已接认证取件，内网试点验证了获准群图片。双向媒体实收及组合发送、重试待验收。 |
| `P3-HOME-CARDS-001` | 机会 | A（高风险） | 已完成：2026-12-08 合并（PR #326），经 `5173` 实测验收通过（正式库 `desk_memos` 建表升级与门禁明细角色收口登记为欠债） |
| `P3-CHAT-DATA-001` | 机会 | A（高风险） | 已完成：2026-12-09 合并（PR #327），`5173` 普通中文对话可用数据集实测完成 **58/58**，补齐纯 HTTP 内网与浏览器技能兼容；业务 MCP 9 项按授权本期免测 |
| `P3-COMMAND-MENJIN-001` | 机会 | A（高风险） | 已完成：2026-12-10 合并（PR #328），接入指挥中心 7 项只读能力与首页双卡、优化智能门禁 50 人并发批查与临时态汇总表，经 `5173` 实测通过 |
| `P3-TIJIAN-001` | 机会 | B（普通） | 已完成：2026-12-10 合并（PR #329），接入职工体检只读数据、首页卡片与 4 项对话问数能力及历史隐私脱敏，经 `5173` 实测通过 |
| `P3-ERP-PRODUCTION-001` | 机会 | A（普通） | 已完成：2026-12-11 合并（PR #331），接入 ERP 生产管理看板双卡、全屏大屏、头像代理、9 项对话问数能力及统一 Chat 底部操作栏与动效美化，经 `5173` 实测通过 |
| `P3-SHEET-FILL-GENERAL-001` | 机会 | B（普通） | 已完成：2026-12-11 合并（PR #333），放开通用只读数据源自动填表（`dataset` `append`/`lookup`）并经 `5173` 线上 Worker 与真机浏览器联调实测通过 |
| `P3-CHAT-TO-DISPATCH-001` | 机会 | B（高风险严谨度验收） | 已完成：2026-12-11 合并（PR #330），实现 Chat 统一操作栏（含活会话门禁 50 人汇总）与 `ReportJobCard` 一键带 Excel 转交办/督办令草稿并经 `5173` 联调实测通过 |
| `P3-AI-SCHEDULED-CHECK-001` | 机会 | A（高风险） | 已完成：2026-12-11 合并（PR #332），实现 AI 定时巡检与主动提醒并完成 `5173` 迁移、新 Worker 上线与手工/定时巡检真机实测（正式库迁移与 Zulip 单聊/外部源实景补验登记为欠债） |
| `P3-CHAT-COMPOSER-FIX-001` | 机会 | C（普通） | 已完成：2026-12-11 合并（PR #334），发送与切会话自动收起附件栏并加大对话底部留白防遮挡，经 `5173` 真实浏览器零遮挡复验通过 |
| `P3-CHAT-QA-SUCCESS-001` | 机会 | B（普通） | 已完成：2026-12-24 合并（PR #380），明确目标工具首轮曝光、统一 `zhyw.get_summary` 有效投影与 `work.list_assigned` 最值核对，经 `5173` 3 轮真机对照 8/24→23/24、核心靶心 0/15→15/15、回归 5/5（白天非空业务时段复测登记为欠债） |
| `P3-SHEET-REFACTOR-A-CORE-001` | 机会 | A（高风险） | 已完成：2026-12-24 合并（PR #381），按 [12-24 裁决](DECISIONS.md#2026-12-24--裁决通用智能填表采用扁平-json-工具--宿主隔离子进程fallback与旧路径无删解耦) 合入 `sheet_kit` 纯内核、`inspect_child --grid` 网格读表与宿主 `python -I` `verify_child` 核验器，5 表 15 问真内网 `glm-4.7` JSON Spike 首轮 15/15（100%，中位 2.30s）通过 |
| `P3-SHEET-REFACTOR-B-001` | 机会 | A（高风险） | 已完成：2026-12-24 合并（PR #382），接入会话工作簿指针、3 扁平 JSON 填表工具（`fill_table` 含 `group_by+$count`、`lookup_fill`、`pivot_fill`）、宿主 `python -I` 子进程、`ChatWorkbookBar` 与精简结果卡，并修复 `qwen3.8-27b` 畸形 `"{"` 参数规范化与 `model_error` 上下文回滚；经 `5173` 5 形态样表 + 安全护栏 + `export_dataset_xlsx` 零回归全通（前端 R2 2 项非阻塞体验优化登记为欠债） |
| `P3-SHEET-REFACTOR-C-001` | 机会 | B（普通） | 已完成：2026-12-24 合并（PR #383），抽离 `app/turn_datasets.py` 保护无样表 `export_dataset_xlsx` 零回归并断开旧 `propose_sheet_fill` 生产入口，严守删除红线 0 文件物理删除，经 `5173` 零回归验收通过（3 项退役旧文件物理删除清单登记为欠债） |
| `P3-SQA-PRE-001` | 机会 | C（普通） | 已完成：2026-12-25 合并（PR #386），修复体检 `quota <= 0` 语义、落地通用 `is_partial_coverage` 与前后端分页 `partial` 保持及幂等提示 |
| `P3-SQA-BASE-001` | 机会 | A（普通） | 已完成：2026-12-25 合并（PR #387），建立纯领域 `app/semantics/` 基础骨架、六边形导入守卫（零 `app.infra`/`agentscope` 导入）、`ETERNALAI_SEMANTIC_QA` 开关与 `reconcile_semantic_packs()` |
| `P3-SQA-GATE-002` | 机会 | A（高风险） | 已完成：2026-12-25 合并（PR #388），落地 `zhyw`/`menjin` 语义包、子句绑定否定优先受限明细准入、单调 `temporary` 时机、`mask_phone()` 与 `menjin.search_access` 工作簿导出移出 |
| `P3-SQA-PLAN-003` | 机会 | A（普通） | 已完成：2026-12-26 合并（PR #389），落地快慢分流（`fast`/`graph`）、轻量无工具 JSON `QuestionPlan`、28 项冻结 Golden 能力旁路、`question_ref` 统一编译与 `TurnClock` 统一 |
| `P3-SQA-FACTS-004` | 机会 | A（普通） | 已完成：2026-12-26 合并（PR #390），落地统一事实计算核 `kernel.py` 与跨页覆盖证明 `coverage.py`、并列保留排名、ERP 只读目录发现（零写库）与两跳 `Q1→Q2` 依赖解锁 |
| `P3-SQA-ANSWER-005` | 机会 | A（普通） | 已完成：2026-12-26 合并（PR #391），落地紧凑事实视图与同轮 FRA 渲染验证 `render.py`；`5173` 真机 `qwen3.8-27b` 36 题核心全集（排除 3 题 U8 验证码阻塞的有效业务日 33 题）达 `32/33 = 96.97%`（较阶段 0 基线 `36.4%` 跃升）、10/10 零容忍红线清零、工具字节压降 `-85.94%` |
| `P3-SQA-CUTOVER-006` | 机会 | A（高风险） | 已完成：2026-12-26 合并（PR #392），按 [12-26 裁决](DECISIONS.md#2026-12-26--裁决语义化问答默认启用跳过可选阶段-6-与现役运行时预算同步) 补齐 `u8` 语义包实现 8 域 39 能力全域收编（`tijian`/`erp`/`zhzx`/`zhyw`/`menjin`/`work`/`oa`/`u8`）、核心层去硬编码、15 核心文件零改动新系统接入演练通过、修复唯一残余 `B06`（有效 33 题闭环）、生产默认切换 `ETERNALAI_SEMANTIC_QA="on"`（保留 `"off"` 快速回退），4 轮 `on/off × agentscope/legacy` Golden 门禁 0 失败 / 0 跳过、`5173` 默认 `on` 真机复测 16/16 全绿并正式留驻；跳过可选阶段 6，待审旧文件删除清单与外部环境欠债登记于第 4 节 |
| `P3-XPA-FOUNDATION-001` | 机会 | A（高风险） | 已完成：2027-01-01 合并（PR #413），落地小平安重构 W1 底座——单一正交本轮策略契约（`TurnExecutionPolicy`）、独立声明式知识库与版本管理及 S3a 两表迁移 `20270101_010000`、纯领域证据信封/核心大表计算/声明式披露检查与 Redis 共享状态、统一 Trace 体系内 L1 终态游标翻页/三层对账/批注与 L2 默认关闭 S3b 五表迁移 `20270101_020000`、统一 LLM 出站守卫与配置开关，并同步前端 `admin-trace` OpenAPI/Orval 客户端 |
| `P3-XPA-ADMIN-UI-001` | 机会 | B（普通） | 已完成：2027-01-01 合并（PR #414），新增管理端业务知识库 `/admin/knowledge`（草稿/差异/发布/回滚）并升级调用记录复查 `/admin/tasks`（游标翻页/三层对账/批注/L2 授权只读复查） |
| `P3-XPA-MEMORY-001` | 机会 | A（高风险） | 已完成：2027-01-01 合并（PR #415），落地 W2 个人记忆冲突自动更新、同用户串行队列、S3c 迁移 `20270101_030000` 与实验四点隔离 |
| `P3-XPA-EVIDENCE-ADAPTERS-001` | 机会 | A（高风险） | 已完成：2027-01-01 合并（PR #416），落地 W3 尝试级证据旁路、四维覆盖、指挥中心单日与读工具保真，闭合 W1 底座证据侧运行时接线 |
| `P3-XPA-FRONTEND-001` | 机会 | A（普通） | 已完成：2027-01-01 合并（PR #417），落地 W5 聊天主界面混合轮同屏双显、全出口留存隔离、日报四维覆盖渲染与 `chat_progress_v2` |
| `P3-XPA-MAIN-LOOP-001` | 机会 | A（高风险） | 已完成：2027-01-02 合并（PR #418），落地 W4 单一主助手 V2 决策循环、前置正交策略方案 B、冷恢复、两道跨进程披露与 `chat_progress_v2` 三态原子终态，闭合 W1 底座主循环运行时接线；当前默认仍为 `legacy_sqa`、`ETERNALAI_TRACE_L2_ENABLED=False`、`ETERNALAI_HARD_READONLY_EXPERIMENT=False`，Alembic 单 head 为 `20270101_030000`，冻结契约 `SourceReadView`/`SourceCoverage`/`LOCAL_READS`（72 项摘要）零改动 |
| `P3-XPA-STAGE-A-ACCEPT-001` | 机会 | A（高风险） | 待开棒（下一棒，W6）：阶段 A 固定现役模型合同真实内网环境对照验收（三个核心业务闭环 + 33 题历史业务集 + 管理端/聊天前端浏览器联调）、S3a/S3b/S3c 迁移与授权、S4 出站白名单启用、高敏披露指标清单配置与 L2 受控单次启用/销毁验证，达标后切换默认 `v2` |
| `P3-KNOWLEDGE-SPACE-001` | 机会 | A（预判） | 待开棒：先出方案（个人/部门两级、权限、文档入库），开棒前与雨爷确认范围 |
| `P2-WORK-DISPATCH-LEADER-ROSTER-001` | 机会 | B（高风险） | 名单管理功能已完成：2026-10-26 合并（只在专用测试库建表）；现场名单与唯一负责人资料、真实目录联动验收（P2 PLAN X01 行）、负责人岗位代码集合迁表（P2 PLAN 同名行）、真实库升级（另行确认）仍未完成 |
| `P2-ORGDIR-OA-SOURCE-001` | 机会 | B（高风险） | 限定单位的真实 OA 只读取数与隔离库首次入库已验证；全单位覆盖复核、生产定时同步与实际派发验收仍待完成 |
| `P2-SKILL-CANDIDATE-001` | 机会 | A（预判） | 可开工；只允许人工登记 |
| `P2-TENANT-IDENTITY-001` S2/S3 | 机会 | A | S1 已合并；分段待分配；第二租户禁止启用 |
| `P2-HIKVISION-ADAPTER-001` | 机会 | A | BLOCKED：外部输入 |
| `P2-FEEDBACK-LOOP-001` | 机会 | A（预判） | BLOCKED：Scope 未定 |
| `P2-SEARCH-QUERY-EXPOSURE-001` | 机会 | A（预判） | 只剩核查部署侧访问日志 |
| `P2-RUNTIME-DIRECT-ANSWER-001` | 机会 | A | 独立设计聊天回退终态 |

## 4. P3 新增欠债

### 工作台兼容 E-Mobile 文字消息 `P3-EMOBILE-BROWSER-INTEROP-001`

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 内网身份映射、历史语义与实收验收 | 交接包给出接口，现场目录查询键、唯一人员字段、会话日期和历史语义待维护人员确认 | 无 | 获准试点输入后续接本棒 | 工作台与原客户端在授权会话双向实收，通过原群、双标签、历史和换号验证 | [内网试点连接进程](../../scripts/emobile/README.md) |

### 工作台统一会话 `P3-EMOBILE-UNIFIED-CHAT-001`

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 仅旧端人员的真人头像 | SDK 0.2.6 已实测认证取图与本机解码，工作台按当前账号可见的旧端单聊联系人自动取图 | 无 | `P3-EMOBILE-UNIFIED-CHAT-001` 试点现场验收 | 已知有照片且当前人有权的仅旧端联系人，其照片在原头像位实际解码 | SDK 0.2.6 外层验收记录，工作台接线见[内网试点连接进程](../../scripts/emobile/README.md) |
| E-Mobile 验证码入口 | 后端保留挑战，现有本人认证入口未接同一次挑战的提交 | 无 | 出现要求验证码的已授权试点时 | 本人在已有认证入口完成同一次挑战并回到工作台收发 | [内网试点连接进程](../../scripts/emobile/README.md) |

### 工作台 E-Mobile 媒体互通 `P3-EMOBILE-BROWSER-MEDIA-001`

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 私聊媒体发送与实收 | 站点私聊文件分享判据待核实，独立原厂客户端的双向样件未验收 | 无 | 站点判据与独立原厂试点就绪后续接本棒 | 双向图片、文件与已支持表情各实收一次，核对预览和原件，组合发送与中断重试无重复 | [内网试点连接进程](../../scripts/emobile/README.md)，脱敏验收摘要随 PR |

### 旧 IM 未读 `P3-EMOBILE-IM-CLOSEOUT-001`

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 首次会话列表与实时来信重叠 | 旧端用总数返回未读统计，取样期间已计入总数的实时来信可能再次计入角标 | 无 | 上游提供可与实时消息对齐的未读位置时续接本棒 | 首次加载期间收到来信，每条可见来信只计一次 | [连接器未读基线说明](../../scripts/emobile/README.md) |

### 旧 IM 逐条已读与系统、协同通知 `P3-EMOBILE-READ-NOTIFICATIONS-001`

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 单聊逐条阅读状态补验 | 5173 已配本站已读开关和阅读名单命名空间，指定双端回执与历史名单尚缺逐项实测记录 | 无 | 本人及对端使用获准的账号复测时 | 旧端单聊收发文字和媒体消息下方显示有依据的「已读」「未读」，批回执、会话重开和重连后的名单一致 | [单聊逐条已读接入说明](../../scripts/emobile/README.md#单聊逐条已读) |
| 系统及协同通知历史 | 5173 三个应用来源均有最新摘要。用应用 ID 查询类型 `111` 和兼容类型 `0`，此次样本的首屏均返回零条历史 | 无 | 获准通知来源有可核对的历史记录时 | 「系统消息」加载通知正文与来源，支持续页，实时通知与历史记录去重，未读角标正确 | [系统与协同应用通知接入说明](../../scripts/emobile/README.md#系统与协同应用通知) |
| 系统消息详情链接 | 5173 的通知摘要未返回可直接跳转的地址。原版需要换取临时详情地址的通知尚未接通 | 无 | 系统消息详情后续任务待排 | 从「系统消息」打开获准样本中原版可打开的详情，按当前用户鉴权并保护临时票据 | [系统与协同应用通知接入说明](../../scripts/emobile/README.md#系统与协同应用通知)，脱敏验收结果随 PR |

### 聊天总览绑定提示 `P2-OA-OVERVIEW-BINDING-HINT-001`（2026-11-20，PR #303）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 总览三类身份阻断提示未真实实测 | OA 账号登录会写入 OA 会话，已登录用户自然走不到未绑定；已撤销需撤真实绑定；需选范围需多绑定，环境没有。只有定向测试、Golden（GT-012）与静态评审证据 | 无 | 出现未绑定、撤销或多绑定的真实样本时 | 三类情况分别显示绑定卡（带「去绑定」）或多绑定澄清 | PR #303；仓库外 `overview-binding-hint-20261120/acc/ACC_r1.md` |

### 「我的功能」指定调用按名称核对 `P2-READONLY-SKILL-003`（2026-11-20，PR #305）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 改名互换后手输旧名先撤标而非改标 | 新名单里旧名已属于另一功能时，先按「原功能已改名」撤标，没有直接改标；不执行错功能，用户需重选 | 无 | 「我的功能」后续批次 | 该情形直接改标为新功能并拦一次 | 仓库外 `readonly-skill-003-20261120/acc/ACC_r2.md` S1 |
| 输入期标签显示瑕疵 r8 P1-01～04 未修 | 发送核对与服务端名称把关已保证不执行错功能，输入过程中标签显示仍可能短暂不准 | 无 | 「我的功能」后续批次 | 输入期标签与正文一致，或裁定不修 | 仓库外 `readonly-skill-phase2-20261118/review/CODE_REVIEW_astra_r8.md` |

### 对话历史持久化 `P2-CHAT-HISTORY-PERSIST-001`（2026-11-20，PR #307）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 历史存储不可用（503）时恢复草稿未真实实测 | 需让历史存储不可用，会影响开发库上的其他工作 | 无 | 对话历史后续批次 | 历史存储不可用时发送被拒，草稿、附件、所选功能原样放回 | 仓库外 `chat-history-memory-20261120/acc/ACC_H_r3.md` |
| 结果卡凭据遮蔽未真实实测 | 现有环境没有含中文凭据的「我的功能」结果卡样本，只做了函数探针 | 无 | 出现可用样本时 | 真实轮次的结果卡入库后凭据值被遮蔽 | PR #307 验证结果 |
| 评审第 3、4 轮 P2 共 6 项未修（已关闭，2026-11-22 PR #311；历史 503、迟到回包、确认回调跨登录世代三类只有静态评审，未实测） | 只读旧行删除后不转新对话；同一会话重开后迟到的上传或 IM 来源可能回填；确认回调未核对登录世代；可续聊 UUID 判定前后端不一致；历史存储不可用后重发时，手输的功能标签被当成已从列表选择；浮窗未处理历史 503 与已删会话 404。均为边缘时序或提示问题，不串用户 | 无 | `P3-CHAT-HISTORY-FIX-001` | 按评审建议修复，或裁定不修 | 仓库外 `chat-history-memory-20261120/H_REVIEW_astra_r3.md`、`H_REVIEW_astra_r4.md` 的 P2 |
| 部分轮次不入历史 | `/action` 确认结果、IM 来源轮次、浏览器运行事件与中间态不入库；旧 Runtime 不做冷恢复；浮窗轮次没有幂等键 | 无 | 对话历史后续批次 | 按需求补入，或裁定维持 | 仓库外 `chat-history-memory-20261120/PLAN.v2.md` §2.3、§4 |
| 恢复的用户消息只有文字 | 附件不入库；回复正文为空时恢复为空文字 | 无 | 对话历史后续批次 | 按需求补，或裁定维持 | 仓库外 `chat-history-memory-20261120/H_FE_REPORT.md` |

### 个人记忆 `P2-MEMORY-001`（2026-11-20，PR #308）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 多标签页换号时旧页可能短暂显示上一身份的记忆（已关闭，2026-11-21 PR #310；退出路径按「退出请求发出后」口径，见 PR 验证结果） | 换号广播早于登录完成，旧页的身份复核可能先读到旧身份；暂停前排队的列表重试不受暂停约束。只影响同一浏览器换号的那个人，服务端改删始终按租户加本人校验 | 无 | `P3-IDENTITY-SWITCH-001` | 换号期间旧页不显示上一身份的内容，暂停时取消在途查询；实测不退出直接换号时旧页的提示 | 仓库外 `chat-history-memory-20261120/M_REVIEW_astra_r4.md`、`acc/ACC_M_r2.md` R4 |
| 冲突偏好不会自动更新（代码已于 2027-01-01 PR #415 `P3-XPA-MEMORY-001` 合入实现，待真机验收关闭） | 原只按文字归一化去重，先后说「简短」「详细点」可能两条并存；PR #415 已合入冲突更新与同用户串行队列实现，待目标库完成 S3c 迁移 `20270101_030000` 并在真实内网环境验收 | 无 | `P3-XPA-STAGE-A-ACCEPT-001` | 提取时把本人已有记忆交给模型决定新增、更新或不变，并在真实内网环境通过冲突偏好覆盖验收 | [11-20 裁决第 3 项](DECISIONS.md#2026-11-20--裁决对话历史与个人记忆合并时的处置)、PR #415 |
| `PIN1234` 这种 PIN 紧接数字的写法不拦 | 改动前同样不拦，不是回退；「PIN 码是 1234」等常见写法可拦 | 无 | 个人记忆后续批次 | 按需补规则，或裁定不修 | PR #308 欠债 |
| 多进程并发同一句可能各调一次模型（同用户串行队列已于 2027-01-01 PR #415 `P3-XPA-MEMORY-001` 合入实现，待真机验收关闭） | 原实现写入在锁内去重但并发提取可能多调一次模型；PR #415 已合入 S3c 同用户串行队列（迁移 `20270101_030000`），待目标库迁移后真机复验 | 无 | `P3-XPA-STAGE-A-ACCEPT-001` | 目标库完成 S3c 迁移并在多请求/多进程场景下按同用户串行队列收敛提取 | 仓库外 `chat-history-memory-20261120/M_REVIEW_astra_r2.md`、[20270101_030000_xpa_memory_concurrency.py](../../alembic/versions/20270101_030000_xpa_memory_concurrency.py) |

### 多标签页换号 `P3-IDENTITY-SWITCH-001`（2026-11-21，PR #310）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 未登录的标签页不跟随别页登录 | 停在登录页的标签收到别页登录后不自动进入（只有 IM 桥阻断时跟随）；启动确认中途收到的旧 401 也会让该页停在登录页。不显示上一身份内容，只是需要本人刷新或重新登录 | 无 | 待分配 | 别页登录后，未登录页按锁后确认的结果自动进入，或裁定维持 | PR #310 评审 r1 P1；仓库外 `identity-switch-20261121/CODE_REVIEW_sol_r1.md` |
| 别页登录失败或耗时超过等锁上限时旧页遮罩不自动解除 | 旧页复核等锁 10 秒、锁内读取 8 秒后按失败处理，遮罩保持并给出「重新核对」；本人切回该页或点按钮即恢复。实测别页两次 OA 认证失败期间旧页遮罩约 2 分钟 | 无 | 待分配 | 别页登录失败后旧页自动复核解除，或裁定维持 | 仓库外 `identity-switch-20261121/acc/ACC_r2.md` V1 |
| 退出失败与已有待确认交错时可能不收敛 | 退出失败后 `loggingOut` 不结束是既有行为，此时复核被跳过；遮罩期间本页无法点击退出，只在先发起退出、随后别页换号时出现（推断，未实测） | 无 | 待分配 | 退出失败后恢复复核，或裁定维持 | 仓库外 `identity-switch-20261121/CODE_REVIEW_sol_r1.md` P1 |
| 浮窗与浏览器只读技能的换号未实测 | 验收环境聊天页没有浮窗入口，浏览器只读技能不可用；静态评审与既有定向测试覆盖 | 无 | 出现可用环境时 | 换号期间浮窗被遮罩、发送被拦，同一人恢复后浏览器任务可继续 | 仓库外 `identity-switch-20261121/acc/ACC_r2.md` 未实测 |

### 工作台首页卡片与门禁/备忘录接入 `P3-HOME-CARDS-001`

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 正式库 `desk_memos` 建表与生产门禁配置 | 本棒仅在 `5173` 私有测试库执行 `20261207_190000_desk_memos` 建表与授权；正式库迁移及生产环境门禁服务账号、TLS 证书指纹固定需随部署专项审批 | 无 | 正式环境部署批次 | 正式库完成 `20261207_190000_desk_memos` 迁移与应用账号 DML 授权，生产配置注入并完成门禁与备忘录冒烟 | 迁移脚本 `alembic/versions/20261207_190000_desk_memos.py`；脱敏验收结果随 PR |
| 门禁人员进出明细按角色/名单收口 | 当前单租户内网试点经用户明确确认全员可用（共享门禁服务账号、校验平台登录与 CSRF），暂未按角色或白名单限制查询范围 | 无 | 生产推广或权限细化批次 | 服务端按批准的角色/白名单策略限制门禁人员进出明细访问并完成跨账号权限验收，或正式裁定维持单租户全员可读 | 用户当次明确裁决；`app/api/v1/desk.py` 与 `app/infra/adapters/menjin/desk_menjin.py` |
| 备忘录「清理已划掉」跨标签页状态校验 | 同账号双标签页中若另一页将已划掉备忘恢复为待办，旧页仍按缓存发起删除；单人低频场景留作后续优化 | 无 | 首页工作台后续体验批次 | 批量清理在服务端删除条件限定 `done = true` 并通过同账号双标签页实测保留已恢复待办 | `web/src/features/desk/DeskMemoCard.tsx` 与 `app/infra/persistence/desk_memos.py` |


### 普通对话数据接入 `P3-CHAT-DATA-001`

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 业务 MCP 发布与连接 | 5173 有一个持久配置和七个活动读登记，现役进程未恢复 MCP 服务（9 项 `mcp.*` 本期按授权免测）。六个写外层和内叶未发布，且各自缺批准输出合同和所需恢复或确认条件 | 无 | MCP 服务恢复且固定读配置批准后验读；六写按公司专项签收后逐项决定 | 九项读同账号通路验证通过；六写分别验证可发现、预览、确认和独立授权的执行 | [固定读档案](../../app/infra/adapters/business_mcp/fixed_read_profile.py)、[公司确认台账](../dev/mcp_company_questions.md) |
| 未覆盖的独立脚本及旧端内容 | 无可定位的独立脚本发布项与真实执行器。E-Mobile 仅有有界正文页匹配、通知原卡和获许可导航 | 无 | 获准的脚本发布清单或旧端正式接口具备时 | 逐项登记真实执行器和授权合同，验证旧端实际返回及页边界 | [旧 IM 连接器](../../scripts/emobile/connector.mjs) |
| HTTPS 工作台 + HTTP 老系统混合域名真机复测 | 本地 `5173` 为纯 HTTP 环境，无本地 TLS 反向代理；混合协议退出与 `im_mixed_content_blocked` 已通过静态评审与隔离单测，待具备 TLS 反代环境实测 | 无 | 具备 HTTPS 工作台反代 + HTTP 老系统试点环境时 | 在真实 HTTPS 工作台下验证退出解阻提示、跨页重登恢复及内网 HTTP 链接打开 | [logout.ts](../../web/src/app/logout.ts)、[hostBridge.ts](../../web/src/features/messages/hostBridge.ts)、[identity.ts](../../web/src/app/identity.ts) |

### 指挥中心接入与智能门禁 50 人批查 `P3-COMMAND-MENJIN-001`（2026-12-10，PR #328）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 正式/试点库 `20261210_003000` 迁移与全量 desk capability 同步 | 本棒新增迁移扩展 `capabilities.ck_capabilities_target_system` 允许 `'zhzx'`，且 `SourceAction.kind` 新增 `'bind_zhzx'` 变更共享 `SourceReadView` 输出契约；目前仅在 `5173` 测试库完成升级与全量对齐 | 无 | 后续试点/生产部署窗口 | 目标库完成 `20261210_003000` 迁移并同步全部 desk capability（漂移数为 0），实测 1 次既有 desk 与 1 次指挥中心查询通过 | PR #328 验证结果；迁移脚本 [20261210_003000_zhzx_read_target.py](../../alembic/versions/20261210_003000_zhzx_read_target.py) |
| 指挥中心混合取数正式测试环境复验 | 日报人数为 null，改从本人原生展板读取；候选仅做静态检查 | P3-ZHZX-DASH-001 | 雨爷批准合并、更新 5173 及真实登录后 | 核对首页双卡、昨日对比、单位明细、七日走势与 Chat 周汇总，确认值班巡检原口径 | PR #328、P3-ZHZX-DASH-001 验证结果 |

### 职工体检接入 `P3-TIJIAN-001`（2026-12-10，PR #329）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 正式/试点库 4 项 `tijian.*` 能力激活与体检配置 | 本棒仅在本地 `5173` 试点库激活 4 项 `tijian.*` 只读能力并注入 `TIJIAN_AI_TOKEN` / `TIJIAN_BASE_URL` | 无 | 后续试点/生产部署窗口 | 目标库激活 4 项 `tijian.*` 且配置体检只读接口后完成工作台卡片与对话问数冒烟 | PR #329 验证结果；[desk_tijian.py](../../app/infra/adapters/tijian/desk_tijian.py) |

### ERP 生产管理只读接入 `P3-ERP-PRODUCTION-001`（2026-12-11，PR #331）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 正式/试点库 9 项 `erp.*` 能力登记与只读 MySQL / 头像代理配置 | 本棒无 DB schema 迁移，目前仅在 `5173` 试点库登记全部 9 项 `erp.*` capability 并配置只读 MySQL 与头像代理 | 无 | 后续试点/生产部署窗口 | 目标库登记 9 项 `erp.*` 并配置 ERP 只读源后，实测 1 次看板与 1 次 Chat ERP 问数通过 | PR #331 验证结果；[reader.py](../../app/infra/adapters/erp/reader.py) |

### AI 回复与导出 Excel 一键转交办 `P3-CHAT-TO-DISPATCH-001`（2026-12-11，PR #330）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| `from-artifact` 端点纳入 OpenAPI 生成客户端（可选） | 本棒沿用 `uploadWorkAttachment` 手写客户端风格调用 `POST /api/v1/work-objects/attachments/from-artifact`，未改动 `web/openapi/work-objects.openapi.json`；`5173` 端到端实测已通过 | 无 | 后续独立 OpenAPI 同步批次 | 同步生成客户端并维持 `test:openapi` 通过，或裁定继续与 `uploadWorkAttachment` 保持手写 | PR #330 验证结果；[dispatchApi.ts](../../web/src/features/work-dispatch/dispatchApi.ts) |

### AI 定时巡检与主动提醒 `P3-AI-SCHEDULED-CHECK-001`（2026-12-11，PR #332）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 正式/试点库 `20261211_010000` 迁移与运行时角色授权 | `5173` 私有库已于 2026-12-11 完成 `20261211_010000` 建表与应用角色 `SELECT/INSERT/UPDATE/DELETE` 授权，并实测通过交办进度手工/定时巡检、站内确认与跨账号 404 隔离；正式库尚未执行迁移 | 正式库部署窗口与迁移专项授权 | 后续正式环境部署批次 | 正式库完成 `20261211_010000` 迁移、角色授权与 Worker 升级并完成 1 次巡检冒烟 | 迁移脚本 [20261211_010000_ai_scheduled_tasks.py](../../alembic/versions/20261211_010000_ai_scheduled_tasks.py)；PR #332 与 `5173` 联调实测 |
| 真实 Zulip 1 对 1 单聊、指挥中心与 OA 技能巡检实景补验 | `5173` 联调实测采用 `work_dispatch_progress` + 仅站内提醒（不向同事误发 IM）；授权 Zulip 单聊固定脱敏文本、指挥中心值班巡检与 OA「我的功能」后台巡检尚未在真实绑定账号下全量点验 | 获准真实单聊收件测试账号与对应外部系统绑定 | 后续巡检实景补验批次 | 在授权测试账号间实测 1 次 Zulip 单聊提醒、1 次指挥中心巡检与 1 次 OA 只读技能巡检通过 | PR #332 本地端到端验证 S0–S8 与 `5173` 交办巡检实测 |

### 通用自动填表填前整理（第 1 档） `P3-SHEET-FILL-TRANSFORM-001`（2026-12-12）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 第 2 档企业级完整表格整理引擎 | 第 1 档覆盖单个数据集的分组汇总、透视和排序 | 无 | 企业级表格整理引擎后续批次（待立项） | 实测多源 Join、占比或差值等派生计算列及复杂条件筛选，确认卡可查看整理规则和前几行预览 | [数据集分组、透视与排序实现](../../app/turn_datasets.py) |

### 组织功能广场（一期） `P3-USER-SKILL-PLAZA-001`（2026-12-12）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| `5173` 试点库与正式库 `20261212_010000` 迁移及双账号真机验收 | 开发阶段 `5173` 正式测试环境正在执行其他任务，本棒暂未切流或对试点/正式库执行 `org_shared_skills` 建表迁移 | `5173` 正式测试环境空闲并获准更新部署 | `P3-USER-SKILL-PLAZA-001` 上线切流与后续正式部署批次 | 目标库完成 `20261212_010000_org_shared_skills` 迁移与 DML 授权，并经双账号实机验通分享、本人权限运行、导出 Excel、越权拦截与管理员审计下架 | 迁移脚本 [20261212_010000_org_shared_skills.py](../../alembic/versions/20261212_010000_org_shared_skills.py)；[共享路由](../../app/api/v1/shared_skills.py) |
| 组织功能广场二期：「复制到我的功能」与 `/chat` `$` 提及联动 | 一期按裁决聚焦 `/apps` 软件中心功能广场即点即用与导出闭环，暂不将跨作者定义引入他人自动路由工具目录或改动 Runtime OpenAPI | 无 | `P3-USER-SKILL-PLAZA-002`（待立项） | 实现经复制者确认的独立副本创建及 `/chat` 零 Prompt 注入 `$` 显式点名（含冷历史中性摘要、401 重登恢复与 OpenAPI 同步）并通过双账号实测 | 仓库外 `P3-USER-SKILL-PLAZA-001/plan_v2.md` 第七节 |

### 普通对话问答成功率优化 `P3-CHAT-QA-SUCCESS-001`（2026-12-24，PR #380）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 白天非空业务时段复测 `zhzx/situation` 各单位非空对比与 `work/list_assigned` 未来 7 日非零峰值 | 凌晨基线验收时段真实源数据为空（`zhzx/situation` 返回 `units=[]` 且 `duty_police=None`，`work.week[]` 未来 7 日全 0），非空对比与非零峰值核对尚未在真实非空业务数据下完成真机复测 | 无 | 后续白天非空业务时段 `5173` 复测窗口 | 在白天真实源数据非空时段，于 `5173` 实测确认 `zhzx/situation` 各单位非空对比与 `work/list_assigned` 未来 7 日非零峰值核对准确无误 | PR #380 验证结果；[read_goals.py](../../app/infra/orchestration/agentscope_runtime/read_goals.py)、[source_results.py](../../app/infra/orchestration/agentscope_runtime/source_results.py) |

### 智能填表重构全链路接入（Phase B） `P3-SHEET-REFACTOR-B-001`（2026-12-24，PR #382）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 临时来源填表被拒时折叠区外摘要按临时来源规则匹配剥离 | 前端 R2 静态审阅记录的非阻塞 P2 体验优化项：临时来源查询后发起填表被拒时，折叠区外摘要尚未按临时来源规则匹配剥离 | 无 | 智能填表后续体验优化批次 | 临时来源查询后填表被拒时，前端折叠区外摘要按临时来源规则准确匹配剥离，并通过前端单测与真机验证 | PR #382 验证结果；[sheetFillResult.ts](../../web/src/contracts/sheetFillResult.ts)、[multiSourceResult.ts](../../web/src/contracts/multiSourceResult.ts) |
| 多次纠错历史 `report_job_ids` 排除同回合已替代中间失败 job ID | 前端 R2 静态审阅记录的非阻塞 P2 体验优化项：自动纠错多次尝试后，历史 `report_job_ids` 仍可能包含已被同回合最终结果替代的中间失败 job ID | 无 | 智能填表后续体验优化批次 | 同回合多次自动纠错后，历史 `report_job_ids` 仅保留最终有效结果对应 ID 并排除已替代中间失败 job ID，通过历史回放回归验证 | PR #382 验证结果；[chat_history.py](../../app/infra/persistence/chat_history.py)、[SheetFillResultCard.tsx](../../web/src/features/sheet-workbench/SheetFillResultCard.tsx) |

### 智能填表旧路径无删解耦（Phase C） `P3-SHEET-REFACTOR-C-001`（2026-12-24，PR #383）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 3 项退役旧文件物理删除清单（已关闭，`P3-LEGACY-CLEANUP-001`） | Phase C 已抽离共享数据集并断开旧填表提案入口 | 无 | `P3-LEGACY-CLEANUP-001` | 经专项批准删除 `app/infra/jobs/sheet_fill.py`、`app/infra/spreadsheets/fill_child.py`、`app/sheet_fill.py`，移除旧作业注册、提案工具及镜像放行项，保留历史已完成卡片与现役填表、导出接线 | [Worker](../../app/worker.py)、[共享数据集](../../app/turn_datasets.py)、[历史卡片](../../app/infra/persistence/chat_history.py) |

### 语义化问答重构与生产默认切换 `P3-CHAT-SEMANTIC-QA-001` / `P3-SQA-CUTOVER-006`（2026-12-26，PR #386～#392）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 零引用门禁旧文件物理删除（已关闭，`P3-LEGACY-CLEANUP-001`） | 门禁语义逻辑已迁入语义包 | 无 | `P3-LEGACY-CLEANUP-001` | 经专项批准删除 `app/infra/orchestration/agentscope_runtime/menjin_goals.py` 及镜像放行项，保留 `off` 回退函数 | [门禁语义包](../../app/semantics/packs/menjin.py)、[Dockerfile.production.dockerignore](../../infra/docker/browser-runtime/Dockerfile.production.dockerignore) |
| 未来 `ETERNALAI_SEMANTIC_QA=off` 退役后的旧意图/旧分析回退函数清理 | 当前保留 `ETERNALAI_SEMANTIC_QA="off"` 快速回退链，未删除 `read_goals.py`、`fact_analysis.py`、`source_results.py` 对应旧回退函数；未来确认退役 `off` 开关后再逐函数复核清理，并须保留 `is_partial_coverage`、隐私守卫、来源投影等现役共享逻辑 | 雨爷确认退役 `ETERNALAI_SEMANTIC_QA=off` 回退链与清理审批 | `ETERNALAI_SEMANTIC_QA=off` 退役清理批次（待立项） | 确认退役 `off` 回退链并获批后，清理旧意图/旧分析回退函数同时完整保留现役共享逻辑，通过 CI 与 Golden 门禁 | PR #392 验证结果；仓库外 `P3-SQA-EXEC/stage5/deletion_inventory.md`；[read_goals.py](../../app/infra/orchestration/agentscope_runtime/read_goals.py)、[fact_analysis.py](../../app/infra/orchestration/agentscope_runtime/fact_analysis.py)、[source_results.py](../../app/infra/orchestration/agentscope_runtime/source_results.py) |
| U8 线上会话刷新后补测实时活明细 | 线上 U8 会话处于 `stale_captcha_required`，严禁绕过验证码红线；`5173` 核心 36 题中 3 题受此外部阻塞，PR #392 已实测验证线上诚实返回 `blocked/none` 且离线对账与合成验证通过，待人工刷新登录态后补测实时活明细 | 雨爷人工完成 U8 验证码登录刷新 | 后续 U8 实时活会话常规复测窗口 | U8 线上登录态恢复有效后，在 `5173` 实测通过 U8 实时活明细问答（含元/万元换算、执行率与负结余超支口径） | PR #391、PR #392 验证结果；[u8.py](../../app/semantics/packs/u8.py) |
| `5173` 生产库 `capabilities` 表补 seed `erp.list_depts`（可选） | 全系列严格遵守零写库原则，暂未向 `5173` 生产库 `capabilities` 表写入 `erp.list_depts`；当前已通过授权只读通道正常运行并经真机 13 家分公司实测通过 | 生产库数据变更审批（可选，非阻塞） | 后续生产库能力目录同步批次（可选） | 如获批按变更审批在目标库补 seed `erp.list_depts` 并核对 `reconcile_semantic_packs()` 漂移为 0，或正式裁定继续维持只读通道运行 | PR #390、PR #392 验证结果；[erp.py](../../app/semantics/packs/erp.py) |

### 组织业务语义层与自然语言组织群体 IM 群发 `P3-ORG-SEMANTICS-001`（2026-12-29）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| 正式/试点库 `20261229_010000` 迁移与 OA 目录全量 `job_title_name` 同步 | 本棒仅在 `5173` 测试库（`eternalai_test`）完成 `20261229_010000` 建列与真实 OA 目录同步（`snapshot_version 20 -> 21`，覆盖 `1,435 / 1,435 = 100%`、0 冲突）；正式/试点库升级待正式上线迁移审批 | 正式/试点库上线迁移专项审批 | 后续正式环境部署批次 | 目标库完成 `20261229_010000` 迁移与全量 OA 目录同步并核对 `job_title_name` 非空覆盖与零冲突 | 迁移脚本 [20261229_010000_organization_job_title_name.py](../../alembic/versions/20261229_010000_organization_job_title_name.py)；[ADR-P2-OA-DIRECTORY-001](../adr/phase2/ADR-P2-OA-DIRECTORY-001-readonly-directory-contract.md) |
| 无新版绑定纯 `old_directory_ref` 独立测试老号实发及非空单位领导名册真机隔离补验 | `5173` 已验通 72 人 `directoryPeer`（144/144 HTTP 200）核验与获准单人真发，因该测试号存在新版绑定实际走 `peer+send`；纯无新版绑定老号实发及非空单位领导名册真机默认未勾选隔离，待具备对应独立测试号与名册样本时补验 | 独立无新版绑定旧端测试号与非空单位领导名册样本 | 后续组织群发真机补验批次 | 在独立无新版绑定旧端测试号上完成 `old_directory_ref` 预检与实发，并在非空单位领导名册下真机验通默认未勾选、切路由不误勾及手动勾选可发 | [ChatBroadcastCard.tsx](../../web/src/features/messages/im/ChatBroadcastCard.tsx)、[broadcastEngine.ts](../../web/src/features/messages/im/broadcastEngine.ts) |
| 超 80 人跨轮分批与动态组织语义规则配置 | 一期按裁决对超过 80 人群体强制窄化澄清重提，默认岗位语义规则集中定义于 `app/semantics/org/default_rules.py`，暂不提供跨轮分批或后台动态规则配置 | 无 | 后续问数/业务知识模块或组织群发二期（待立项） | 按业务需要落地超 80 人跨轮分批或可配置组织语义规则，并保持共享 `app/semantics/org/` 零 `app.infra`/`agentscope` 依赖守卫 | [default_rules.py](../../app/semantics/org/default_rules.py) |

### 小平安重构 W1～W5 与管理端 `P3-XPA-FOUNDATION-001` ～ `P3-XPA-MAIN-LOOP-001`（2027-01-01～01-02，PR #413～#418）

| 项目 | reason | blocked_by_task_id | activation_task_id | expiry_condition | evidence |
|---|---|---|---|---|---|
| W1 底座运行时接线（已关闭，2027-01-01～01-02 W3 PR #416 与 W4 PR #418 合入完成） | W1 阶段仅交付底座契约、存储与守卫模块；W3（`P3-XPA-EVIDENCE-ADAPTERS-001`，PR #416）已完成尝试级证据旁路、四维覆盖与读工具保真接线，W4（`P3-XPA-MAIN-LOOP-001`，PR #418）已完成单一主助手 V2 主循环、前置正交策略、冷恢复、两道披露与 `chat_progress_v2` 运行时接线 | 无 | 已于 W3/W4 合入完成（PR #416、PR #418） | 证据旁路与主循环运行路径均已接入生产主干并通过 required CI 与跨模型静态 Review | [attempt.py](../../app/evidence/attempt.py)、[loop.py](../../app/infra/orchestration/main_assistant/loop.py)、[policy.py](../../app/infra/orchestration/main_assistant/policy.py) |
| 前端业务知识库编辑页与调用记录复查批注页（已关闭，2027-01-01 PR #414 `P3-XPA-ADMIN-UI-001` 合入完成；浏览器真机联调归入 `P3-XPA-STAGE-A-ACCEPT-001`） | W1 阶段暂未交付管理端界面；PR #414 已合入 `/admin/knowledge` 业务知识库管理页与 `/admin/tasks` 调用记录游标翻页/三层对账/批注/L2 只读复查页，并经 required CI 与跨模型静态 Review | 无 | 已于 PR #414 合入完成；真机联调见 `P3-XPA-STAGE-A-ACCEPT-001` | 交付业务知识库草稿/差异/发布/回滚编辑页及调用记录复查页，真机浏览器联调在阶段 A 验收闭合 | [KnowledgePage.tsx](../../web/src/features/admin-knowledge/KnowledgePage.tsx)、[TraceReviewWorkspace.tsx](../../web/src/features/admin-trace-review/TraceReviewWorkspace.tsx) |
| S3a（`20270101_010000`）、S3b（`20270101_020000`）、S3c（`20270101_030000`）试点/正式库迁移与角色授权 | W1/W2 已交付三份 Alembic 迁移（当前单 head 为 `20270101_030000`）并经隔离验证，尚未对 `5173` 试点库或正式库执行迁移与运行时角色 DML 授权 | 试点/正式库迁移与角色授权专项审批 | `P3-XPA-STAGE-A-ACCEPT-001` | 目标库依次升级至 `20270101_030000` 并完成应用角色 DML 授权，实测知识库版本读写、Trace 终态分页/三层对账与个人记忆串行队列正常 | [20270101_010000_xpa_knowledge_base.py](../../alembic/versions/20270101_010000_xpa_knowledge_base.py)、[20270101_020000_xpa_trace_l1_l2.py](../../alembic/versions/20270101_020000_xpa_trace_l1_l2.py)、[20270101_030000_xpa_memory_concurrency.py](../../alembic/versions/20270101_030000_xpa_memory_concurrency.py) |
| S4 内网模型出站白名单目的地核准与实网配置启用 | 统一 LLM 出站守卫与 `ETERNALAI_LLM_APPROVED_ENDPOINTS` 已合入，默认空配置保持零破坏兼容；试点/正式环境尚未核准并写入内网 `URL\|model` 白名单 | 获准内网 LLM 目的地清单与部署配置变更 | `P3-XPA-STAGE-A-ACCEPT-001` | 在目标环境配置 `ETERNALAI_LLM_APPROVED_ENDPOINTS` 并实测获准目的地放行、未授权目的地与 HTTP 重定向拦截 | [egress_guard.py](../../app/infra/llm/egress_guard.py)、[config.py](../../app/config.py) |
| 试点受保护高敏披露指标业务清单配置与 L2 受控单次启用/销毁验证 | 两道跨进程披露守卫与 `ETERNALAI_DISCLOSURE_RULES` 配置已合入但试点业务高敏指标清单尚未落配；L2 默认关闭（`ETERNALAI_TRACE_L2_ENABLED=False`），尚未在真实试点库执行受控单次启用与 Worker 到期销毁验证 | 业务高敏披露指标清单确认；目标库完成 `20270101_020000` 迁移、配置 32 字节 `ETERNALAI_TRACE_L2_KEY_B64` 并获准单次开启 | `P3-XPA-STAGE-A-ACCEPT-001` | 目标环境注入试点高敏披露规则并通过跨进程拦截验证；获准单次开启 L2 实测授权创建、受权读取、撤销拦截与 Worker 到期销毁并核实 `verified_zero_remaining=true` 审计后恢复默认关闭 | [disclosure_gate.py](../../app/evidence/disclosure_gate.py)、[disclosure_state.py](../../app/infra/disclosure_state.py)、[trace_l2.py](../../app/infra/observability/trace_l2.py)、[worker.py](../../app/worker.py) |
| 阶段 A 固定现役模型合同真实内网对照验收与达标后切默认 `v2` | W1～W5 与管理端 6 棒均已完成代码合入与静态/单元/CI 门禁，运行默认仍保持 `ETERNALAI_CHAT_DECISION_ENGINE="legacy_sqa"`、`ETERNALAI_HARD_READONLY_EXPERIMENT=False`；尚未在 `5173` 真实内网环境完成固定现役模型合同下的对照实测与默认切换 | 上述 S3a/S3b/S3c 迁移授权与试点环境部署就绪 | `P3-XPA-STAGE-A-ACCEPT-001` | 在真实内网环境固定现役模型合同完成三个核心业务闭环 + 33 题历史业务集对照及管理端（`/admin/knowledge`、`/admin/tasks`）/聊天前端（混合轮双显、全出口留存隔离、日报四维覆盖、`chat_progress_v2`）浏览器联调达标，经审批切换默认 `v2` | [loop.py](../../app/infra/orchestration/main_assistant/loop.py)、[MultiSourceResultCard.tsx](../../web/src/features/chat-progress/MultiSourceResultCard.tsx)、[ChatProgressPanel.tsx](../../web/src/features/chat-progress/ChatProgressPanel.tsx) |
