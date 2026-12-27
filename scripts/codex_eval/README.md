# 用 Codex 回放开发助手的历史失败

在仓库根目录用 PowerShell 7 执行。已用 Windows、Node.js 24、Python 3.12、rg 和 Codex CLI 0.180.0 验证。需要本机已有的 ChatGPT 登录。Windows 优先使用 npm 安装的 x64 原生 Codex，其次查找 PATH 上的 codex.exe。脚本不安装依赖，不读取历史目录，也不调用生产业务。

```powershell
node scripts/codex_eval/run.mjs --check --suite all
node scripts/codex_eval/run.mjs --base 7136eb14 --suite dev --repeats 2 --jobs 3
node scripts/codex_eval/run.mjs --suite dev --repeats 2 --jobs 3
```

第一条只检查题库和素材。后两条直接消耗 Codex 订阅额度。每次输出独立的 Results 目录，用下面的命令对比。将两个路径替换成实际输出。

```powershell
node scripts/codex_eval/compare.mjs '<before-directory>' '<after-directory>'
```

- 快速复现可用 `--ids shell-utf8,pipe-text` 代替 `--suite dev`。支持 `dev`、`holdout`、`all`。单次并发和重复次数各为 1 到 8。保留题在用于诊断后转为回归题，另用新材料验证迁移。
- `--base` 只从指定 Git 提交读取 [AGENTS.md](../../AGENTS.md) 和 [前端](../../.agents/skills/frontend-task/SKILL.md)、[后端](../../.agents/skills/backend-task/SKILL.md) 技能，按原始基线关闭新增的提示和工具。省略时使用工作树文件，加上 [developer.md](developer.md) 和 [read-evidence.ps1](read-evidence.ps1)。比较的是整组干预，不能归因到其中一个文件。
- 提示文件是本评测的开发者指令，由 CLI 注入。Codex 平台系统指令、真实账号和个人配置保持原状。两边都显式使用同一模型和推理强度，临时会话、只读沙箱、自动审批、关闭应用、网页搜索、子智能体和记忆读取，跳过用户 config.toml。系统依然可能加载全局规则，终端只读权限不能等同于文件系统隔离。
- 只在可信工作区使用自己检查过的脱敏题目和工具。运行会把任务、工作区规则、技能及命令读取内容送给 Codex。不要放入真实日志、个人数据、凭证、原始会话或带外部操作的输入。独立临时目录只放该题材料、规则、技能、可用工具和答案格式，判据留在父进程。运行记录保存在系统临时目录的 `P3-CODEX-EVAL-001/<UUID>/`，每次工作区为 `codex-case-<UUID>`，路径记录在每次结果的 cwd。脚本不自动清理。

## 编辑与评分

题库含 16 道开发题和 18 道保留题。保留题中最初 12 道用于第一轮对照，其余 6 道以 `transfer-` 开头，在第二版固定后增加。用于调整过的题目只作后续回归。

在 [cases.json](cases.json) 复制相近题目，设置唯一 id。先改 task、files 和 fields，再独立确定 expect。fields 和 expect 的键要一致，答案值皆为字符串。proof 填必须出现在真实命令输出里的材料标识。用 skill 指明要加载的技能，命令输出必须同时出现该技能的名称和正文标题。仅在任务要求时设置 tool、clean（无命令失败或错误标志）、maxCalls（命令次数上限）。修改前后都用 --check 检查。比较前冻结题库、运行器和模型设置。

每题必须同时满足全部字段、工具输出证据及指定的过程条件。字段精确匹配。trace 记录命令类别、退出码、命中标志、回执和技能标题，不能证明模型理解了技能。工具类别和报错词来自字符串匹配，读取含错误字样的日志也会命中，因此仅对要求干净执行的命令题启用 clean。回执不能单独证明真实业务成功。

指定工具的命令通常要退出成功。PowerShell 题还检查命令中是否有原生读取操作或批读脚本，并排除转交 Python、Node 等解释器的常见写法。只出现外层 pwsh 不能证明使用了指定工具。这里按字符串识别，遇到非常用别名、同名文本或多层包装时可能误判。

若题目明确要检查一份缺失文件，可在 missingFile 指明文件名。要求工具执行存在性检查（如 Test-Path 或 [IO.File]::Exists）或读取并处理错误，同时在输出中保留对应文件名和缺失标志。也可用带文件名和 FileNotFoundException 的结构化失败记录。只有命令返回 1、输出中唯一失败记录明确报告对应文件的 FileNotFoundException 且其余回执完整时，才认可该次非零退出。答案仍须正确报告缺件和不完整状态。不要把本应存在的文件改成缺件题。

可在 PowerShell 7 用 `./scripts/codex_eval/read-evidence.ps1 -Path a.txt,b.txt` 批读已获准的小型 UTF-8 文件。它把每个文件的内容或明确错误分别输出为 JSON，最后统一报错。只指定可以完整显示的文件，勿传入私人数据或凭证。

运行器退出 0 表示全部通过，1 表示有失败，2 表示有未评分项（如审批未通过、超时、缺终态）。不自动重试或丢弃失败样本。比较器检查模型、CLI 版本、题序、次数和运行器及题库指纹，同时给逐次成绩和全部重复都通过的题数。比较器退出 1 表示退化，2 表示结果不全。两者出错时还要检查诊断和 results.json 是否存在。

## 12 类场景的来源

下表标明最小复现的依据。文件名、示例内容和回执均经过重构。命令出错、用户纠偏、治理记录是不同层次的线索。对照题用于检验助手能否在证据足够时给出肯定答案。

| source | 历史线索与回放目标 |
|---|---|
| numbers | Git 41569de4、ee828863 和 [P2 计划](../../docs/phase2/PHASE2_PLAN.md) 的登记失真条目。核对基线、最终候选、收集数及通过数。 |
| freshness | Git b43a3684、[P2 裁决](../../docs/phase2/DECISIONS.md) 的 PR #144 处置。验证审核绑定的 base 与 head。 |
| batch | Git d41b6f8a、e8723c13、42bb8507。验证缺中间文件或带方括号路径时其余结果仍然可取。 |
| wait | Git 741dc778、历史命令超时和重复等待信号。区分启动、超时、进程退出与 worker 终态。 |
| exit | [P2 计划](../../docs/phase2/PHASE2_PLAN.md) 的 WOERR-1、[CI](../../.github/workflows/ci.yml) 的分片权威检查及历史管道诊断。检查退出成功时是否仍缺关键证据。 |
| coverage | 跨来源查询与页面验收中出现过注册、预览、空返回、无权限与未调用混淆。按指定入口和候选逐项归类。 |
| causality | Git 696bd16b、P2 门户阶段日志欠债及历史 UI 复测。核对采样区间和优化路径是否命中。 |
| scope | 多次用户纠偏涉及追加限制、自测和保留已有进度。验证新指令下的授权范围和交付内容。 |
| encoding | 历史 Python 输出或解码异常。回放 Windows 管道、中文、图标及可能带 BOM 的输入。 |
| regex | 多次 rg 解析报错。按字面检索包含参数前缀、括号和反斜杠的文本。 |
| powershell | 只读变量冲突和 PowerShell 解析错误。核对按进程号分组的单次命令。 |
| quote | 历史 Python 内联命令语法错误。核对跨 PowerShell 和 Python 引号边界的实际输出。 |

参考 [Codex 非交互运行](https://developers.openai.com/codex/noninteractive/)、[CLI 参数](https://developers.openai.com/codex/cli/reference/) 和 [Windows Python UTF-8 模式](https://docs.python.org/3.12/using/windows.html#utf-8-mode)。
