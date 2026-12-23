# 知识库互联配置指南（v2.1）

licai-guardian 的每次查验（基金体检 / 经理背调 / 话术分析 / 理财编码核验 / 风险画像 / 初筛池）
都会自动写入本地 SQLite 查验历史库；在此之上可以把查验结果同步到 11 类知识库目标，
并支持读回与搜索。**知识库层零第三方依赖**（Python 标准库实现），不配置任何目标也不影响本地功能。

## 1. 数据落在哪

| 内容 | 位置 | 环境变量覆盖 |
|---|---|---|
| 查验历史库 | `~/.licai-guardian/db/check_history.db` | `LICAI_DB_PATH`（整个路径） |
| 知识库目标状态 | `~/.licai-guardian/kb_state.json` | `LICAI_STATE_DIR`（目录） |
| 天天基金响应缓存 | `~/.licai-guardian/cache/` | `LICAI_CACHE_TTL`（秒，0=关闭） |

数据库表：`check_runs`（每次查验一条，含红黄旗计数）/ `findings`（逐条发现）/
`products`（产品档案汇总）/ `talk_events`（话术红旗事件）/ `screen_pool`（初筛池）。
同日同对象重跑 = 替换（幂等），不产生重复行。任何 .db/.json 都在用户目录，
不会进入 skill 交付包。

## 2. 登记目标（add-target）

```bash
python scripts/kb_cli.py add-target --name 名称 --type 类型 [--path 路径] [--option k=v ...]
```

| 类型 | 需要 | 说明 |
|---|---|---|
| markdown | `--path 目录` | 通用 Markdown 目录树（查验卡/日报/MOC），语雀/飞书/印象笔记均可导入 |
| obsidian | `--path vault目录` | 同 markdown（MOC 含双链），Logseq 同样可读 |
| sqlite | `--path 文件.db` | 结构化入库（= check_store），可被任何 BI 工具查询 |
| json | `--path 目录` | `check_bundle.json` 交换包，任意系统二次导入 |
| csv | `--path 目录` | `checks.csv` / `findings.csv` / `screen_pool.csv`（Excel/WPS） |
| ima | 无 | 腾讯 ima 个人笔记；`--option kb_id=...` 可挂到知识库，`--option notebook_id=...` 指定笔记夹 |
| dify | `DIFY_API_KEY` + `--option dataset_id=xxx`（或 `dataset=数据集名` 自动检索） | 私有化部署设 `DIFY_BASE_URL` |
| notion | `NOTION_TOKEN` + `--option database_id=xxx` | 集成需授权该库；只写不读 |
| yuque | `YUQUE_TOKEN` + `--option repo=用户名/知识库` | slug 稳定映射，原地更新 |
| siyuan | `--option notebook=笔记本ID` | 本地 API（默认 127.0.0.1:6806），`SIYUAN_TOKEN`/`--option token` 可选 |
| flomo | `FLOMO_WEBHOOK` 或 `--option webhook=...` | 只推日报+MOC 摘要卡，防刷屏；只写不读 |

删除目标：`remove-target --name 名称`；查看：`list-targets`。

## 3. 写入（write）

```bash
python scripts/kb_cli.py write                    # 今日全部查验 → 所有目标
python scripts/kb_cli.py write --date 2026-09-01  # 指定日期
python scripts/kb_cli.py write --target ima笔记   # 只推某目标
python scripts/kb_cli.py write --what checks,digest  # 子集（也可只写 --what moc 补推索引）
```

每次推送产出三类笔记：
- **查验卡**（每对象一张）：frontmatter（类型/代码/结论/红黄旗数）+ 发现清单表 + 与上次对比 + 三笔账/收益质量；
- **查验日报**（每天一篇）：当日查验一览表 + 当日红旗清单；
- **MOC 索引**：最近查验日期 + 查过的产品清单（obsidian 双链）。

幂等语义：内容 md5 未变 → `unchanged` 跳过；变了 → dify/语雀/思源/**Notion**（v2.2 改 PATCH 原地更新，
不再重复建行）原地更新，ima 因无更新接口追加「🔄 更新」段（历史可追溯）；本地类型整覆写。
建页后拿不到 `page_id`/`doc_id` 会**直接报错**而不是存一个空映射——空映射等于下次必然多建一行，
静默重复是刷屏的根源。
**失败隔离**：单目标异常只记入失败清单，不拖垮其它目标；但失败一定会说出来（退出码 2 + `❌ 原因`），
不会把"没写进去"混进"已同步"。

## 4. 读取与搜索（read / search）

```bash
python scripts/kb_cli.py read --code 005827            # 读回查验卡（--target 可选）
python scripts/kb_cli.py read --date 2026-09-01        # 读回日报
python scripts/kb_cli.py search --query 蓝筹           # markdown/obsidian: 内容 grep
python scripts/kb_cli.py search --query 005827         # sqlite/csv: 精确字段
python scripts/kb_cli.py search --query 规模迷你 --target dify库   # Dify retrieve 语义检索
python scripts/kb_cli.py search --query 基金 --target ima笔记      # ima 标题搜索
```

notion / flomo 不支持读回（块结构 / 无读取 API），调用时会明确提示。
联网读取优先走 `kb_state.json` 里的幂等映射（note_id/doc_id/slug），
映射失效时退化到搜索（ima 标题搜索 / dify retrieve）。

## 5. 查验历史与复查对比（本地库，无需登记目标）

```bash
python scripts/kb_cli.py query --code 005827           # 某对象查验记录（--kind/--date 可过滤）
python scripts/kb_cli.py history --code 005827         # 单产品时间线
python scripts/kb_cli.py compare --code 005827         # 与上次体检对比：新增/消失/连续红旗
python scripts/kb_cli.py stats                         # 总览 + 高频红旗 + 高频话术
python scripts/kb_cli.py purge --days 180              # 保留策略：清理 180 天前数据
```

`compare` 也可在 `redflag_scan.py` 报告中自动出现：同一基金第二次体检起，
报告自动带「与上次体检对比」段。语音会话说「复查 005827」「查验统计」等同能力。

## 6. ima 凭证配置

1. 到 ima.qq.com/agent-interface 申请 OpenAPI 凭证；
2. 设置环境变量 `IMA_OPENAPI_CLIENTID` / `IMA_OPENAPI_APIKEY`
   （或 `IMA_CLIENT_ID` / `IMA_API_KEY`，或写入 `~/.config/ima/{client_id,api_key}`）；
3. 连通性探针：`python scripts/ima_client.py probe 基金`。
4. **主机白名单**（v2.2 加固）：`IMA_BASE_URL` 只接受 https 且主机为 `ima.qq.com`，
   否则在读凭证之前就报错——一个手滑或被劫持的变量值等于把 `client_id`/`api_key` 寄给别人，
   `ima.qq.com.evil.com` 这类后缀伪装同样拦下。确需连私有部署才显式加白
   `IMA_TRUSTED_HOSTS=域名[,域名2]`，用官方服务不需要设这一项。

注意事项（与官方 skill 一致）：笔记写入限频（内置 0.35s/次节流，`LICAI_IMA_PACE` 可调）；
单次写入超限自动分块；订阅库正文不可拉取，读取端会退化为标题搜索。
**部分挂载失败会说话**：若 N 篇里有几篇没进知识库，`write` 直接把 "N/M 篇没挂进知识库 + 前三条原因"
报出来并把该目标记为失败（退出码 2），不会假装全部成功；已建的笔记映射仍保留，重跑只补挂载不重建。

## 7. 测试与数据保留

- 全部知识库层测试为离线测试（HTTP 用假注入），不会写真实知识库；
- `purge` 同时清理 check_runs/findings/screen_pool/talk_events 与孤儿产品档案；
- 查验数据只存本机（用户目录），推送到云端知识库前请自行确认内容可外发。
