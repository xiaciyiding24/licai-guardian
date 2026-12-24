# licai-guardian · 小白理财防坑顾问

<a id="top"></a>

![封面：小白理财防坑顾问 — Licai Guardian](assets/cover.png)

> **中文** · 小白理财防坑顾问：买前查产品底细、经理背景与 27 条销售话术红旗，算保险 IRR、A/C 费率与持仓体检；只做核验，不荐股。
>
> **English** · Licai Guardian: pre-purchase checks on products, manager backgrounds and 27 sales-talk red flags, plus insurance IRR, A/C fee break-even and portfolio checkups.

**Start here / 从这里开始** · [⚡ Quickstart / 30 秒上手](#quickstart) · [中文能力地图](#capability-map-zh) · [English capability map](#capability-map-en) · [English](#english) · [Download ZIP / 下载](https://github.com/xiaciyiding24/licai-guardian/releases/latest/download/licai-guardian.zip) · [All 29 Skills / 全部合集](https://github.com/xiaciyiding24/xiaciyiding24)

**配图与描述对应 / Images ↔ descriptions**

| 内容 | 配图 |
|---|---|
| 双语封面（版本与关键数字） | [`assets/cover.png`](assets/cover.png) |
| 中文说明 · 中文能力地图 | [`assets/overview-zh.png`](assets/overview-zh.png) |
| English description · English capability map | [`assets/overview-en.png`](assets/overview-en.png) |

---

<a id="quickstart"></a>
## ⚡ 30 秒上手 · 30-second quickstart

**让 Agent 自己装（推荐）**：把仓库链接发给支持 `SKILL.md` 的 Agent（Claude Code / Codex / WorkBuddy 等），然后直接说：

> 帮我安装这个 Skill：https://github.com/xiaciyiding24/licai-guardian 。请先读 SKILL.md 并安装依赖，然后用 `talk_analyzer.py` 扫描这段客户经理话术：「保本保息，稳赚不赔」，逐条告诉我销售说了什么、真实含义是什么、下一步该问什么、去哪官方核验。

**Install with your agent** — send the repo URL to a `SKILL.md`-compatible agent and say:

> Install this skill: https://github.com/xiaciyiding24/licai-guardian . Read SKILL.md and install its dependencies. Then use talk_analyzer.py to scan this manager pitch — “保本保息，稳赚不赔” (guaranteed principal and interest, no loss) — and explain each hit: what the salesperson said, what it really means, what to ask next, and where to verify officially.

[![Download ZIP](https://img.shields.io/badge/Download_ZIP-2ea44f?style=for-the-badge&logo=github&logoColor=white)](https://github.com/xiaciyiding24/licai-guardian/releases/latest/download/licai-guardian.zip) [![All_29_Skills](https://img.shields.io/badge/All_29_Skills-0969da?style=for-the-badge&logo=github&logoColor=white)](https://github.com/xiaciyiding24/xiaciyiding24)

⭐ [喜欢就点个 Star / Star this repo](https://github.com/xiaciyiding24/licai-guardian/stargazers) — 你的 Star 会帮助更多人发现这个 Skill。/ Your star helps more people discover it.

**手动安装 / Manual install**：

```bash
# 一条命令安装（推荐，自动识别 SKILL.md）/ one-command install via skills CLI
npx skills@latest add xiaciyiding24/licai-guardian
# 或者 / or clone the repo
git clone https://github.com/xiaciyiding24/licai-guardian.git
cd licai-guardian
python -m pip install -r requirements.txt

# 第一件事：让话术扫描器拆穿“保本保息，稳赚不赔”
python scripts/talk_analyzer.py --text "经理说保本保息，稳赚不赔"
```

**环境 / Requires**：Python 3.8+ · 必需依赖只有 `requests>=2.28`（见 `requirements.txt`）· 可选语音扩展 `pyttsx3`、`speech_recognition`，不装也能用，自动降级为打字 / 系统 TTS / 打印 · 联网体检与公开数据查询需访问天天基金公开接口；MCP 与保险 IRR / A/C 费率 / 持仓体检（`--offline`）可离线运行 · 官方核验是**手动**入口，脚本只做编码格式校验与公开数据体检。

---

<a id="capability-map-zh"></a>
## 中文说明

![小白理财防坑顾问能力地图（中文）：对话防忽悠、产品核验、经理背调与风险画像、真实收益测算、档案与知识库](assets/overview-zh.png)

> 上图与本节中文描述一一对应：**27 条话术红旗**（红线 15：15 条 / 误导 12：12 条）、**11 类金融产品**、基金 **5 类红旗 + 7 类黄旗**、六题问卷 R1–R5、**11 类知识库**、**20 个离线 MCP 工具**。

在购买理财产品**之前**做独立查验：识破银行/券商客户经理的忽悠话术，查清产品、经理、发行方靠不靠谱；没有目标产品时，按你的年龄/金额/风险承受力配一个简单的组合。v2.0 起支持**全部金融产品品类**（存款/基金/理财/保险/股票/债券/私募/信托/黄金/养老/期货衍生品），并新增**语音/对话防忽悠**：把客户经理的录音或聊天记录丢进来，逐条对照话术红旗。v2.1 起每次查验**自动存档**（SQLite 查验历史），支持把查验结果**写入/读回 ima、Dify、Notion、语雀、思源、Obsidian 等 11 类知识库**，并对同一产品做**复查对比**（新增/消失/连续红旗）。v2.2 起把“听起来很划算”换算成数字：**保险真实 IRR、A/C 份额费率临界点、持仓集中度体检**，话术规则扩到 27 条，并提供 **MCP 工具服务**给宿主 Agent 直接调用。v2.5 起做了一轮审计驱动的修复：补齐 MCP 持仓体检落库、指数基金回撤红旗、保险实测低于保证利率的错绿灯，统一再平衡文案口径、档案对象指纹与 Windows 查验卡文件名。v2.6 起把**语言一致性**设为最高优先级输出约束。

### 语言一致性（v2.6）

- **自动检测**：每轮静默识别用户当前输入的语言，排除代码、路径、编码和行业缩写。
- **严格同语言**：正文、标题、表格、澄清、错误说明、报告与免责声明统一使用用户语言；简体与繁体保持原书写体系。
- **混合语言**：仅在多种语言承担独立语义时判定为混合，按用户相同的混合模式回复；借用术语不触发语言切换。
- **边界处理**：明确语言切换、翻译、外文资料、工具报错、代码、模糊短输入和多轮对话均有固定规则。
- **输出自检**：模板只提供结构，不主动添加双语副本；引用和代码保留原文，解释必须同语言。

完整执行规则与示例见 `SKILL.md` 的「核心目标：语言一致性（最高优先级）」。

### 它解决什么问题

| 你的处境 | 它做的事 |
|---|---|
| 客户经理说了一堆，听不懂但感觉不对劲（v2.0） | `talk_analyzer.py` 扫对话文本/录音转写，27 条话术红旗命中即输出「销售说X→实际含义Y→反制动作」；`voice_interface.py` 语音会话可说可打字 |
| 不知道这个产品属于什么类、去哪核验（v2.0） | `product_router.py` 全品类路由（11 类）：门槛红线+买前核验清单+官方入口；识别不出品类本身就是红旗（结论自动落库） |
| 客户经理推荐了一只基金，说得天花乱坠 | `redflag_scan.py` 自动体检：**5 类红旗**（成立<1年/规模迷你/现任经理从业<2年/回撤与你的档位不匹配/任期长期跑输同类）+ **7 类黄旗**（规模偏小/规模持续缩水/高波动/经理不足3年/一拖多/机构占比过高/查不到经理数据）；v2.1 加**收益质量**（年化/波动/收益波动比/最差一年）与 `--amount` **三笔账**换算，出 Markdown 报告 |
| 上个月查过的基金，现在想再看一眼（v2.1） | 体检自动落库；`kb_cli.py compare --code` 或说「复查 005827」→ 与上次体检对比：新增/消失/连续红旗 |
| 想把查验档案沉淀到我的知识库（v2.1） | `kb_cli.py add-target` 登记 ima/Dify/Obsidian/语雀/思源/Notion/本地 md/SQLite/CSV/JSON/flomo 目标，`write` 一键推送查验卡+日报+MOC；`read`/`search` 读回 |
| 担心银行理财是“飞单” | `check_wmp_code.py` 校验 Z 开头登记编码，给出中国理财网三步核验 + 飞单话术红旗清单 |
| “这个基金经理业绩特别好” | `query_manager.py` 背调任职年限/在管基金任期年化/五维评分 → 白话风格画像（“长期持有不择时，跌市抗跌”） |
| 我完全不懂，想买点理财 | 六题问卷定 R1-R5 → 三笔钱框架 → `fund_screener.py` 初选池 → 逐只体检（v2.1 支持多只并行） → 推荐附“最坏亏多少/流动性/成本”三笔账 |
| 群里老师带单、保本高息 | 防骗红线拦截：荐股群/配资/代客理财/非同名账户转账特征核对 |
| “这张增额终身寿第 10 年能拿回 40 万，相当于年化 4%”（v2.2） | `insurance_irr.py` 按你贴的《现金价值表》现金流实测 IRR，把“演示利率”和“保证利率”分开，给回本年数 + 保险红旗清单（存单变保单/犹豫期/前两年现金价值低于本金） |
| “买 A 类还是 C 类？C 类不要申购费”（v2.2） | `fee_compare.py` 算出费率临界持有天数、各期限总成本表与推荐份额；C 类销售服务费按天计提，拿过临界点反而更贵 |
| “我手里七八只基金，到底算分散还是算集中”（v2.2） | `portfolio_check.py` 离线读持仓串：三类占比/单一产品与单一经理集中度/与目标档位偏差/活钱是否够 3-6 个月开支，并给出下一步调整动作（只挪一档，不择时） |
| 想让 Agent 直接调用这些能力，不用复制粘贴命令行（v2.2） | `mcp_server.py` 零依赖 stdio MCP 服务，把话术分析/品类路由/编码核验/IRR/费率对比/持仓体检/历史复查/知识库读写暴露成工具；工具清单不写死，`--list-tools` 现场反查 |

### 快速上手

```bash
pip install requests

# 0) 防忽悠（v2.0）：把客户经理的话丢进来扫红旗（语音会话 / 文本 / 录音）
python scripts/voice_interface.py                      # 语音/文字会话（可说可打字）
python scripts/talk_analyzer.py --text "经理说保本保息稳赚不赔"
python scripts/talk_analyzer.py --audio 录音.wav     # 需 pip install speech_recognition
python scripts/product_router.py "平安鑫享分红险"  # 全品类路由（11 类），定位官方核验入口

# 1) 测测自己风险等级（R1-R5 + 配置框架）
python scripts/risk_profile.py

# 2) 有目标产品：买前体检（以易方达蓝筹精选为例）
python scripts/query_fund.py --code 005827
python scripts/redflag_scan.py 005827 --risk R2 --out 体检报告.md

# 3) 查基金经理靠不靠谱
python scripts/query_manager.py --code 005827 --out 经理报告.md

# 4) 没目标：按类型生成初选池（债券型为例），再逐只体检（可多只并行）
python scripts/fund_screener.py --type zq --min-years 3
python scripts/redflag_scan.py 005827 161725 --risk R2 --amount 10000

# 5) 银行理财：登记编码核验
python scripts/check_wmp_code.py Z7002824000062 --note 产品名 --channel 招行APP

# 6) 知识库互联（v2.1）：登记目标 → 推送 → 读回/搜索；本地历史复查对比
python scripts/kb_cli.py add-target --name 本地库 --type markdown --path "D:/kb/理财查验"
python scripts/kb_cli.py add-target --name dify库 --type dify --option dataset_id=xxx
python scripts/kb_cli.py add-target --name ima笔记 --type ima
python scripts/kb_cli.py write                       # 把今天的查验推送到全部目标
python scripts/kb_cli.py read --code 005827          # 从知识库读回查验卡
python scripts/kb_cli.py compare --code 005827       # 与上次体检对比
python scripts/kb_cli.py stats                       # 查验历史总览 + 高频红旗

# 7) 真实收益测算（v2.2）：把“听起来很划算”换算成数字
python scripts/insurance_irr.py --product 示例增额终身寿 --pay 10000 --pay-years 3 \
       --table "1:8000,3:29000,5:30500,10:35000" --guaranteed 2.5 --demo 4.5   # 实测 IRR vs 演示利率
python scripts/insurance_irr.py --cash-value-file 现金价值表.txt --pay 10000 --pay-years 3       # 整段贴合同表格
python scripts/fee_compare.py --amount 50000 --a 0.15/1.50/0.50 --c 0/0.50/0.20 --hold-days 730  # A/C 临界与成本
python scripts/portfolio_check.py "005827:20000" "161725:1万" --risk R3 --monthly-expense 5000 --offline  # 持仓体检

# 8) MCP 工具服务（v2.2）：宿主 Agent 直接调用，不经过命令行
python scripts/mcp_server.py --list-tools            # 现场反查工具清单（文档不手写工具数）
python scripts/mcp_server.py                         # stdio 启动（日志走 stderr，stdout 只有协议帧）
```

### 目录结构

```
licai-guardian/
├── SKILL.md                     # Agent 使用手册（语言一致性 + 流程零~五 + 输出规范 + 红线）
├── README.md                    # 中英文说明 + 能力地图 + 快速上手
├── assets/                      # README 配图：cover.png / overview-zh.png / overview-en.png
├── scripts/                     # 24 个模块，除 requests 外零第三方依赖
│   ├── voice_interface.py       # 语音/文字防忽悠会话（v2.0；v2.1 复查/统计；v2.2 会话内答完六题问卷）
│   ├── talk_analyzer.py         # 话术红旗规则引擎（27 条，文本/录音转写，v2.0）
│   ├── product_router.py        # 全品类路由：11 大类 + 核验清单（v2.0；v2.2 结论落库）
│   ├── em_api.py                # 天天基金公开数据封装（v2.1 磁盘缓存/Session复用/收益质量）
│   ├── risk_profile.py          # 六题风险画像问卷（R1-R5 + 配置框架）
│   ├── query_fund.py            # 基金搜索 + 档案卡
│   ├── query_manager.py         # 基金经理背景调查
│   ├── redflag_scan.py          # 基金红旗扫描（核心；v2.1 收益质量/三笔账/多只并行/落库）
│   ├── fund_screener.py         # 按类型/年限初筛
│   ├── check_wmp_code.py        # 银行理财登记编码核验
│   ├── insurance_irr.py         # 储蓄型保险真实 IRR：现金价值表 vs 演示利率（v2.2）
│   ├── fee_compare.py           # A/C 份额费率临界天数与各期限真实成本（v2.2）
│   ├── portfolio_check.py       # 持仓体检：集中度/同一经理/档位偏差/活钱缺口（v2.2）
│   ├── pytext.py                # Windows 控制台编码统一降级（只在 main() 里改道，导入期不动 stdout）
│   ├── mcp_server.py            # stdio MCP 工具服务（v2.2；行分隔 JSON-RPC，日志只走 stderr）
│   ├── kb_cli.py                # 知识库/数据库交互 CLI（v2.1）
│   ├── kb_http.py               # 零依赖 HTTP JSON（头键名原样发送）
│   ├── ima_client.py            # 腾讯 ima OpenAPI 客户端（幂等/分块/限频/域白名单）
│   ├── check_store.py           # SQLite 查验历史库（复查对比/统计/保留策略）
│   ├── kb_render.py             # 查验结果 → 知识库 Markdown（渲染=读取契约）
│   ├── kb_adapters.py           # 11 类目标适配器（md/obsidian/sqlite/json/csv/
│   │                            # ima/dify/notion/yuque/siyuan/flomo）
│   ├── kb_sync.py               # 目标管理 + bundle 构建 + 失败隔离同步
│   └── kb_reader.py             # 从知识库读回（查验卡/日报 + 搜索）
├── references/                  # 防坑知识库（11 篇）
│   ├── talk-rules.md            # 话术红旗规则库（与 talk_analyzer 同源，发布闸门逐条对账）
│   ├── knowledge-base.md        # 知识库互联配置指南（v2.1）
│   ├── redflags-fund.md         # 基金红旗+销售话术对照
│   ├── redflags-bank-wmp.md     # 银行理财/飞单识别
│   ├── redflags-insurance.md    # 保险(存单变保单/IRR/犹豫期)
│   ├── redflags-stock-broker.md # 股票/券商(杀猪盘/配资/代客理财)
│   ├── channels.md              # 渠道可信度与利益冲突
│   ├── data-sources.md          # 官方核验入口与交叉验证流程
│   ├── first-run-walkthrough.md # 七步上手 + 真实命令输出与读法（v2.3）
│   ├── faq-and-antipatterns.md  # 症状索引 + 12 条反模式 + 已知局限（v2.3）
│   └── portfolio-basics.md      # 三笔钱配置框架
├── templates/
│   ├── due-diligence-report.md  # 查验报告模板
│   └── profile-interview.md     # 小白访谈模板
├── outputs/                     # 三份样例报告（基金体检/经理背调/保险 IRR），仅示范输出格式
└── tests/                       # runtests.py 离线/在线自测 + pytest 套件（test_*.py）
```

### MCP 接入

```json
{"mcpServers": {"licai-guardian": {"command": "python", "args": ["scripts/mcp_server.py"], "cwd": "<本技能目录的绝对路径>"}}}
```

在技能根目录启动时可省略 `cwd`；`python` 换成你的 Python 解释器（Python 3.8+）。工具清单不写死在文档里，现场反查：`python scripts/mcp_server.py --list-tools`（当前 20 个离线工具）。

### 设计原则

1. **语言一致优先**：自动检测并严格使用用户当前输入的语言；混合输入保持相同混合模式，优先于其他所有输出考虑。
2. **结论先行 + 有理有据**：每个判断都引用具体数据（编码、回撤、任职年限）和官方核验入口（中国理财网/AMAC/保险协会/证券业协会/巨潮）。
3. **数据权威序**：官方登记系统 > 协会公示 > 聚合平台 > 销售人员口述；关键事实必让用户二次核验。
4. **小白零门槛**：术语必带白话解释，数字换算成“1 万元最惨亏 X 元”，每轮以“结论+依据+下一步”收尾。
5. **不构成投资建议**：只做购买前核对与教育，私募/高风险衍生品一律劝退。

## 版本

- v2.6.0（2026-12-23）：**语言一致性成为最高优先级输出约束**。SKILL.md 新增「核心目标：语言一致性（最高优先级）」：每轮自动检测用户语言，严格统一所有用户可见输出，混合语言按相同混合模式回复；补齐明确切换、翻译、外文资料、引用指令、工具报错、代码标识符、多轮对话、模糊短输入、地域变体与双语请求的边界规则，给出 12 个正例与发送前自检。README、元数据与版本链同步升级，发布守卫新增语言规则完整性检查。
- v2.5.0（2026-12-22）：**审计驱动的十项静默错误修复 + 交付测试环境隔离**，结论可信度与档案完整性补完（新增 `tests/test_v250.py` 回归套件）。①结论级：指数/ETF 基金的权益口径与 `portfolio_check._classify` 统一，「回撤与承受力不匹配」红旗不再对指数基金整类漏判；保险实测 IRR 低于合同保证利率改为 🔴 并给「核对保证现金价值列」的反制动作，不再出现「实测 3.42% 不低于保证 4.00%」的 ✅ 绿灯；W06 不再把「分红险/基金分红」中性术语误判为返佣，仍命中返佣/回扣/私下返利；再平衡报告与控制台文案改回与 v2.4 代码一致的「按已核验资金计算」，删掉误导性的「买入金额是上限」。②档案级：MCP `portfolio_check_analyze` 的 `plan` 曾顶掉 `db_path` 导致异常被两层吞掉、工具出结果却零档案，现 `store_result(res, plan=None, db_path=None)` + 关键字传参 + 落库失败写 stderr；固定 code 的 profile/portfolio 追加稳定对象指纹，同日多份问卷/多个组合不再互相覆盖，同时移出 `COMPARE_KINDS` 避免跨组合算「新增/消失红旗」；语音会话的编码核验补落库，「体检 代码」真带上会话内测出的 R1-R5 档位。③工程级：MCP `risk_profile_score` 的 `show_questions=true` 不再被前置 answers 校验挡死；查验卡标题统一走 `kb_render.safe_filename`，Windows 非法字符不再让 markdown/obsidian 目标整体写入失败；`write --what moc` 单独补推索引不再是死命令；MCP 子进程测试脚手架新增 `_child_env()` 隔离父解释器的 `PYTHONHOME`/`PYTHONPATH`（本机 LibreOffice 内置 Python 泄漏会让 `py -3.14` 加载 3.13 stdlib 并在首帧前退出），17 例基线失败归零。④版本链五处同步 2.5.0；全量 400 例测试通过，交付守卫继续反查所有文档数字。
- v2.4.0（2026-12-10）：**结论可信度与档案完整性全面提升**（审计驱动，10 项真实缺陷修复）。①结论级：话术收益率嗅探改为取全段最高承诺（原先先出现 7% 再出现 10% 会把红线降级为黄旗）；风险画像的「1 年内要用 / 60 岁以上」从只写警示改为真正覆盖档位与配置（原测评档位保留在 `原始等级`，避免「1 年内用钱仍配 70% 权益」的自相矛盾）；基金查不到/取数失败不再抛 traceback，统一降级为「查不到即红旗」结论，批量体检单只失败不再中断整批。②计算口径：A/C 费率完全相同时不再产生虚假的 1 天临界点（改走「费用曲线重合，按流动性选」）；保险 IRR 新增「最差一年」字段与报告行（长期结论口径不变，补齐前期退保损失）；`total_premium` 覆盖值同步摊回逐年累计已缴与 IRR 现金流；再平衡目标金额改按已核验资金计算，消除「未核验部分凭空净买入」；`--risk` 接受 r2/2 等写法并对非法值给出提示，不再静默关闭回撤红旗。③工程：`talk_analyzer --file` 支持 UTF-8-BOM/UTF-8/GBK 降级；MCP 的分析类工具全部自动落库（此前只有命令行落库，经 Agent 查验后 history 查不到记录，复查对比失效）。④版本链五处同步 2.4.0。全量测试通过，交付守卫继续反查所有文档数字。
- v2.3.0（2026-10-29）：**评测口径补强 + 元数据修复**。①文档层补齐四件：`references/faq-and-antipatterns.md`（症状索引 + 12 条反模式 + 已知局限，报错先查这里）、`references/first-run-walkthrough.md`（七步上手，每步附 2026-10-29 实测的真实命令输出与读法，含联网体检的真实红旗输出）、SKILL.md 新增「能力边界」表（能做/不能做：不预测涨跌、不替代官方核验、MCP 首轮不含联网工具、测评绝不猜档）与「参考文档」分层索引（按需读，渐进披露）；②修复 `_meta.json`：v2.2 及以前文件名是 `.json`、内容却是 YAML（`version: 2.2.0`），任何按扩展名 `json.load` 的解析器第一行就抛错——v2.3 改为严格 JSON，`test_meta_json_parses` 改为钉"真 JSON + 字段齐全"，版本链测试同步改走 JSON 解析；③版本链五处同步 2.3.0（SKILL.md / _meta.json / README 头条 / `mcp_server.SERVER_VERSION` / `scripts.__init__` 次版本）。全量 367 例测试全绿；上传合规复核：包内全部为 `.py/.md/.json/.ini/.txt` 文本，零二进制、零无扩展名文件。
- v2.2.0（2026-10-23）：**真实收益测算 + MCP 工具服务 + 规则库扩容 + 缺陷修复**。①测算三件套（全离线）：`insurance_irr.py` 按保费现金流与合同《现金价值表》实测 IRR，把演示利率与保证利率分档对比、给回本年数与保险红旗；`fee_compare.py` 算同一只基金 A/C 份额的费率临界持有天数与各期限真实总成本；`portfolio_check.py` 持仓体检——三类占比、单只/单一经理集中度、与 R1-R5 目标档位偏差、3-6 个月活钱缺口与再平衡动作（`--offline` 跳过联网补数据）。②MCP：新增 `scripts/mcp_server.py`（零依赖 stdio，行分隔 JSON-RPC 2.0，协议 2024-11-05），把话术分析/品类路由/编码核验/三项测算/风险打分/口语解析/历史复查/知识库读写共 **20 个工具**暴露给宿主 Agent；工具数由 `TOOLS` 反查（`--list-tools`/`selfcheck`），文档不手抄；帧经 `sys.stdout.buffer` 显式 utf-8 写出、日志只走 stderr，业务模块懒加载（单个兄弟模块坏了只降级那一个工具而不是整个服务）；联网类入口暂未暴露，`selfcheck.excluded_network_tools` 有记录。③规则与品类：话术红旗 24→**27 条**（红线 15 / 误导 12，`RULE_STATS` 与 `references/talk-rules.md` 逐条对账）；品类路由 10→**11 类**（补「期货/衍生品」，匹配顺序刻意排在黄金/债券/公募基金之前，防止"股指期货/黄金期权"被抢走，并有顺序不变量测试）。④缺陷修复（审计驱动）：Notion 目标重复建行（改 PATCH 原地更新、空 `page_id` 不再静默映射成新行）、ima 部分挂载失败被吞（改为汇总 `N/M 篇没挂进知识库` 并计入失败目标）、思源更新异常范围过窄（补 `HttpError`/`OSError` 才走重建）、ima `base_url` 主机锁定（https + 精确域名白名单，`IMA_TRUSTED_HOSTS` 为逃生口）、只说「体检」不给代码会拿空代码联网、整句停用词的品类路由返回"没能识别"、会话内六题问卷未真正作答与落库、「复查」不带代码不回清单、`portfolio_check` 代码与文字粘连、再平衡买入金额是上限却未标注。⑤工程一致性：导入期不再改道 stdout/stderr（`pytext.setup()` 统一在各 `main()` 内调用，为 MCP 帧通道让路）、路由结论落库（`kind=route`，无代码类用内容哈希保证幂等）、`__init__.py`/`_meta.json`/文档版本链对齐，测试 **128→367 例**全绿（新增规则/语音/测算/数据修复/知识库/MCP 六个 v2.2 套件，全离线 + `tmp_path` 隔离）；
`tests/runtests.py` 无 pytest 也能跑（离线 27 项 / `--online` 35 项，2026-10-23 实测全绿）；
交付守卫会把文档里的每个数字（话术 27 条·红线 15/误导 12、品类 11 类、适配器 11 类、体检 5 红+7 黄、
模块 24 个、MCP 工具数、版本号与日期）与代码逐一对照，写成旧值直接红。
- v2.1.0（2026-09-01）：**知识库互联 + 查验历史 + 专业增强 + 运行优化**。①数据库交互：新增 `scripts/` 下 8 个知识库模块（零第三方依赖）与 `kb_cli.py`——`check_store.py` SQLite 查验历史库（体检/背调/话术/编码核验/画像/初筛池全部自动落库，`~/.licai-guardian/db`，`LICAI_DB_PATH` 可覆盖，同日重跑幂等），支持复查对比（新增/消失/连续红旗）、红旗统计、数据保留策略；②知识库写入/读取：11 类适配器（markdown/obsidian/sqlite/json/csv/腾讯 ima/Dify/Notion/语雀/思源/flomo），联网目标幂等（md5 映射，ima 变更追加更新段、dify/语雀/思源原地更新）+ 单目标失败隔离，读取端支持读回查验卡/日报与搜索（ima 标题搜索、Dify retrieve 语义检索）；③专业增强：`redflag_scan` 收益质量指标（年化收益/年化波动/收益波动比/最差一年，附白话解读）+ `--amount` 三笔账金额换算 + 报告内嵌「与上次体检对比」+ 多只并行体检；④运行优化：`em_api` 磁盘缓存（TTL 1800s，`LICAI_CACHE_TTL` 可调/0 关闭）+ requests Session 复用；⑤语音会话新增「复查 + 代码」「查验统计」口令，体检/背调/话术结论自动存档。测试 48→128 例全绿（新增 `test_v210.py` 48 例，全离线，临时目录隔离）。
- v2.0.0（2026-08-29）：**语音交互 + 全品类支持**。新增 `talk_analyzer.py`（16+3 条话术红旗规则引擎，支持文本/聊天记录/录音转写，命中即出「销售说X→实际含义Y→反制动作」）、`voice_interface.py`（语音/文字会话：8 类口语指令，TTS 三级降级 pyttsx3→Windows SAPI→打印，STT 三级降级 speech_recognition→SAPI 听写→打字，中文数字读法转代码，无麦克风照样能用）、`product_router.py`（10 大品类路由：存款/基金/理财/保险/股票/债券/私募/信托/黄金/养老，含门槛红线+核验清单+官方入口，未知品类即红旗）；新增知识库 `references/talk-rules.md`；SKILL.md 新增「流程零：语音/对话防忽悠」。顺修 `product_router.py` 7 处 `warn=` 缺开括号的语法错误。
- v1.1.0（2026-08-28）：测试优化完善。修复 3 个真 bug：①天天基金规模变动接口改新结构（扁平点序列）导致“规模缩水”红旗检查对全部基金失效，`series_last` 兼容新旧两种结构；②机构持有比例 0-1 小数口径下黄旗永不触发，改归一化后再判阈值；③经理背调姓名提取只切全角冒号，而页面实际用半角冒号导致“经理”字段带出整句简历（新增 `extract_name`）。健壮性：`fund_screener._isodate` 容忍 None/非法值；`query_manager` 五维评分非法数值不再崩溃（新增 `score_map`）；问卷繁体字“結果”改简体。新增 pytest 套件（`py -3.11 -m pytest tests -q`，45 例：修复回归+核心离线逻辑+交付守卫），全脚本补 `sys.dont_write_bytecode` 字节码防护，根 conftest 启动清理 + `-p no:cacheprovider`。
- v1.0.0（2026-08-28）：首发。四品类防坑知识库 + 7 个脚本 + 查验报告模板；数据源经实测（天天基金公开接口 2026-08-27 数据）。

<a id="english"></a>
## English

![Licai Guardian capability map (English): talk analyzer, product check, manager & risk profile, real-return calculators, archive & knowledge base](assets/overview-en.png)

> The image above matches this English description one-to-one: **27 sales-talk red flags** (15 red / 12 misleading), **11 product categories**, **5 red flags + 7 yellow flags** for funds, the six-question R1–R5 profile, **11 knowledge-base targets**, and **20 offline MCP tools**.

<a id="capability-map-en"></a>
### What it is

**Licai Guardian is an independent pre-purchase check for financial products sold in China.** It does not pick products for you, forecast prices or promise returns. It helps you test the sales pitch, the product, the manager and your own risk tolerance *before* you pay, with cited data and a concrete next step. From v2.6, **language consistency is the top-priority output rule**: every reply is written in the user's current language, and mixed-language input is mirrored rather than flattened.

### Who it is for

- **First-time buyers** who have been sent a fund, bank wealth-management product or insurance illustration and want to know what to ask before paying.
- **Anyone shown a "guaranteed return" pitch** who wants a line-by-line reading of what the salesperson actually claimed.
- **Fund investors** who want a repeatable fund health check and manager review; **families** comparing an insurance cash-value table or two share classes of the same fund.
- **Agents** that need a structured workflow: the skill ships a [SKILL.md](SKILL.md) playbook and a stdio MCP server.

### Core capabilities

- **Talk analyzer.** 27 sales-talk red-flag rules (15 red / 12 misleading) match phrases such as “保本保息，稳赚不赔” and return *what the salesperson said → what it really means → what to ask or do next*. It accepts pasted text, transcript files and audio (optional `speech_recognition`); a text/voice session handles follow-up questions.
- **Product check.** Routes an input into 11 product categories (insurance, pension products, bank wealth management, trust, private funds, futures/derivatives, gold, bonds, public funds, stocks/brokers, deposits) and returns thresholds, a pre-purchase checklist and official verification entry points. For public funds, `redflag_scan.py` reports 5 red flags, 7 yellow flags, return quality and a three-bill cost view. Bank wealth-management registration codes are checked for format only; a valid format is not proof of registration.
- **Manager investigation.** `query_manager.py` reports tenure, funds under management, a five-dimension score and a plain-language style profile.
- **Risk profile and allocation.** Six questions map to R1–R5 and a three-bucket framework; a one-year horizon or age 60+ overrides the suggested allocation. `fund_screener.py` offers a shortlist by fund type.
- **Real-return calculators.** Offline insurance IRR from the cash-value table (longest-horizon result plus the worst year), A/C share-class fee break-even by holding period, and a portfolio check for concentration, overlapping managers, risk mismatch, 3–6 months of living cash and rebalancing amounts.
- **Archive and knowledge base.** Checks are stored in local SQLite (`~/.licai-guardian/db/check_history.db`, override with `LICAI_DB_PATH`) so you can re-check and compare. 11 targets: markdown, Obsidian, SQLite, JSON, CSV, ima, Dify, Notion, Yuque, SiYuan and flomo.
- **MCP.** `scripts/mcp_server.py` exposes 20 offline tools over stdio JSON-RPC 2.0; `--list-tools` prints the live catalog. Network-dependent tools (`redflag_scan`, `query_fund`, `query_manager`, `em_api`) are not exposed there — use the CLI. Analysis tools called over MCP also archive their results.

### Quick start

```bash
git clone https://github.com/xiaciyiding24/licai-guardian.git
cd licai-guardian
python -m pip install -r requirements.txt
python scripts/talk_analyzer.py --text "经理说保本保息，稳赚不赔"
python scripts/product_router.py "平安鑫享分红险"
python scripts/risk_profile.py
python scripts/insurance_irr.py --pay 100000 --pay-years 3 \
  --table "5:210000,20:460000" --demo 3.5 --guaranteed 2.5
python scripts/fee_compare.py --amount 50000 --a 0.15/1.50/0.50 --c 0/0.50/0.20 --hold-days 730
python scripts/portfolio_check.py "005827:20000" "161725:1万" --risk R3 --monthly-expense 5000 --offline
```

### Requirements and installation

Requires Python 3.8+ and `requests>=2.28`, the only mandatory package in `requirements.txt`. Optional speech extras `pyttsx3` and `speech_recognition` add nicer TTS and audio transcription; without them the voice session falls back to typing and plain output. Public-data checks need network access. The calculations and MCP server run offline; `portfolio_check.py` skips its default fund-data lookup with `--offline`. For MCP, point your client at `python scripts/mcp_server.py`.

### Safety boundaries and limitations

- Public data comes from Eastmoney/TianTianFund endpoints and is a **T-1 snapshot**, not live NAV. Always show the data date.
- Official verification is **manual**. The code checks a bank wealth-management code's format and prints checklists; it does not query official registries. Confirm at ChinaWealth (中国理财网), AMAC, the insurance association, SAC, CFIA/CFMMC and the other official entry points listed in the skill.
- Missing data is treated as a red flag, not a clean bill of health. Non-public products cannot be verified and are treated as red flags.
- The skill does not forecast prices, promise returns or recommend private funds/trusts to ordinary investors. Outputs are educational pre-purchase checks, **not financial advice**.

### Tests

The suite has 401 pytest cases covering red-flag rules, product routing, calculators, archive/knowledge-base adapters, the MCP server and documentation guards (numbers in the docs are cross-checked against code). Run it with `python -m pytest tests -q` (or `python tests/runtests.py` for the built-in offline runner).

---

## 使用边界 / Usage boundaries

- **中文**：请先阅读 `SKILL.md` 与仓库内的 `references/`；核验输入、来源、假设与输出，再用于实际决策。涉及外部发送、提交、付款、投资或隐私数据时，最终操作由用户确认。
- **English**: Read `SKILL.md` and the repository references first. Verify inputs, sources, assumptions and outputs before acting. For external messages, submissions, payments, investments or private data, the user should make the final decision.

## License / 许可

MIT License © 2026 xiaciyiding24 · 可自由使用、复制、修改、合并、发布、分发、再许可及销售，须保留版权与许可声明。见 [LICENSE](LICENSE)。

<p align="right"><sub><a href="#top">↑ 中文 / Back to top</a></sub></p>
