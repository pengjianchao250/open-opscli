---
name: ops-keepa
description: Use when the user asks to query or export Keepa data through the public `opscli keepa` CLI or the remote Keepa MCP flow, especially product lookup, product search, product finder, category lookup, seller lookup, best sellers, deals, or lightning deals.
---

# ops-keepa

用于把 Keepa 自然语言需求映射成正式 `opscli keepa ...` 命令，并沿着“本地 CLI -> 远端 MCP 配置 -> 远端 `keepa_*` tool”这条公开链路完成查询和导出。

当前对用户公开的正式 CLI 入口是 `opscli keepa ...`。
该入口默认通过本机 CLI 登录态获取远端 MCP 配置，再调用远端 `keepa_*` tool；普通用户不需要直接接触 API Key、远端 URL 或内部调试目录。
正式 CLI 依赖本机已完成 OPS 授权；若本机未登录或登录态过期，先完成 `opscli auth login` 再继续。

## 快速规则

1. 正式命令面默认只讲 `opscli keepa ...`，不要向用户暴露内部调试命令、本地落盘目录或调试入口。
2. 先识别场景，再构造 `scenario + site + params`；不确定时先看 `opscli keepa scenarios`。
3. 默认 `site=US`，默认导出 `xls`；公开 CLI 支持 `xls/xlsx/json`，其中 `xls/xlsx` 最终都会生成用户可读的 `.xlsx`。
4. `params` 必须是 JSON 对象字符串；不要把数组、裸字符串或半结构化文本直接塞给 `--params`。
5. `product` 至少提供 `asin/asins` 或 `code/codes` 之一，不能同时传两类标识。
6. `product-search`、`category-search` 缺少关键词时先补关键词；`seller` 缺少 seller id、`category-lookup` 缺少 category id、`bestsellers` 缺少 `category` 或 `productGroup` 时先澄清。
7. 不向用户暴露 Keepa token 余额、账号来源、`params.json`、`raw.json`、本地导出路径等内部信息；MCP 每日调用额度按本 Skill 的回复规则展示。
8. 如果当前宿主是远端 MCP 直连而不是 CLI 代理，继续看 [SKILL_MCP.md](SKILL_MCP.md)。
9. 若远端 MCP 直连时提示 `无 session_id：请完成授权登录，或传入有效的 session_id` 等授权类错误，先执行 `auth_mcp_login`；不要先把问题归因为 Keepa 场景、参数或导出格式。

## AppHub REST 接入（仅数据层构建场景）

当任务来自 `$ops-app-data-builder`，目标是为 AppHub 站点生成或维护后端数据层时，使用本节合同；普通用户查询仍按本文件既有 CLI/MCP 流程执行。

### 请求合同

- 调用 `POST /api/v1/keepa/run`，地址由 `OPSCLI_MCP_REST_API_BASE_URL` 与固定路径拼接，不在项目中硬编码环境域名。
- AppHub 页面请求固定发送顶层 `view="raw"`、`export_format="json"`，并发送当前业务的 `scenario`、`site`、`params`；商品场景的 `params` 在未显式指定时默认补 `aplus=true`。这些内部选项由后端构造，不要求页面用户填写。`wait`、`job_id`、`force`、`reserve_tokens` 仅在正式 REST 合同和业务需要时传入。
- `params` 必须是当前场景合同中的业务对象。页面字段必须先映射到场景参数，不能把页面表单对象或 `marketplace` 等未声明字段直接放到 REST 顶层。
- 不得向请求体加入 `session_id`、`jwt`、`output_dir`、Cookie、API Key 或本地路径等内部字段。

### 自然语言映射与响应

- “查询指定 ASIN 的商品当前信息”映射为 `scenario="product"`、`site` 和 `params.asin`；除非用户明确要求历史数据，不默认加入 `history=true`。
- “查询价格历史”才在 `product` 场景中显式加入 `history`、`stats`、`days` 等已验证参数；不能用页面上的“时间范围”字段替代 Keepa 场景参数。
- “关键词搜索商品”映射为 `product-search` 和 `params.keyword`/`params.term`；“从 ASIN 找竞品”不能自动伪装成 `product` 查询，需按竞品发现流程澄清或转交相应 Skill。
- HTTP 状态、响应 `success` 和 `error.code` 必须同时检查；HTTP 200 且 `success=false` 仍为失败。
- `view="raw"` 的同步成功业务对象读取 `body.data`，任务信息读取 `body.meta`；商品场景的记录路径为 `body.data.products`。其他场景按已验证的上游结构读取，不能统一回退到旧主表 `body.data.data`。原始业务对象应完整保留，页面字段投影单独生成；AppHub JSON 数据不读取 CLI/MCP 的 `export.url`，也不把 `data_preview` 当作完整结果。
- `view="raw"` 保留 Keepa 已返回的业务字段，但不自动请求所有可选内容。A+ 由商品场景默认请求；历史和 Offer 等参数须由具体数据产品确定取数范围。原始 Keepa 数值不能当作 `currentAmazonPrice` 等格式化派生字段直接使用。
- 场景、站点或参数无法从正式合同确认时，停止生成该数据产品并标记 `blocked`，不得凭相似字段或页面字段猜测。

本节为追加式 AppHub 适配规则，不改变本文件既有 CLI、MCP、导出和额度处理逻辑。

## 导出格式选择

| 任务目的 | 推荐格式 | 执行规则 |
| --- | --- | --- |
| 单个任务，用户要打开、下载或留档 | `xls` | 显式传 `--export-format xls`；最终文件为 `.xlsx` |
| 多个任务，Skill/Agent 要汇总、计算或生成报告 | `json` | 每个任务显式传 `--export-format json`，完成后再合并分析 |
| 用户明确指定格式 | 用户指定格式 | 不用默认推荐覆盖用户选择 |

JSON 与 XLSX 使用不同的详情合同。读取 JSON 时：

1. 校验 `schema_version="2.0"`，并读取顶层 `scenario`、`site` 和 `response`。
2. `response` 保留 Keepa 原始业务字段、数组和嵌套对象；直接按对象字段遍历，不按 `columns + rows` 重建。
3. 公开 JSON 会移除 `tokensLeft`、`tokensConsumed`、`refillIn`、`refillRate`、`tokenFlowReduction` 等账号额度字段。
4. 多任务分析时保留 `job_id + scenario + site` 来源，再按各场景的响应主字段合并。
5. MCP `data_preview` 只用于快速确认结果，最多含少量白名单字段；完整详情必须读取 `export.url` 对应的 JSON/XLSX 文件。
6. 不要把内部 `raw.json`、`result.json` 或服务端路径作为用户导出文件返回；需要核对请求、状态和完整内部响应包装时仍以 `raw.json` 为准。

示例：

```powershell
# 单任务给用户查看
opscli keepa run product --site US --params '{"asin":"B0088PUEPK"}' --export-format xls

# 多任务或后续分析报告
opscli keepa run product-search --site US --params '{"keyword":"flashlight"}' --export-format json
```

## 链路区分

- 本地 CLI 代理链路：默认指 `opscli keepa ...`。这条链路依赖本机 `opscli auth login` 已完成，必要时由 CLI 显式透传本机 OPS `session_id`。
- 远端 MCP 直连链路：宿主拿远端 MCP `api_key` 连接 `keepa_*` tools 后即可执行 `keepa_run`；Keepa 账号由后端 MySQL 凭据池统一领取。

## 正式链路

- 本地 CLI 代理链路：`opscli keepa ...`
- 远端 MCP tools：`keepa_scenarios`、`keepa_quota_status`、`keepa_run`、`keepa_job_status`、`keepa_export`、`keepa_history`
- 可选前置：需要 OPS 文件上传链接时确认 `opscli auth login` 已完成且登录态仍有效

说明：

- 正式 CLI 会自动拉取远端 MCP HTTP 配置并转发，不需要用户手写远端地址。
- Keepa 额度和账号由后端 MySQL 凭据池统一管理；`OPSCLI_KEEPA_API_KEY` 只作为服务端本地调试兜底，不属于普通用户需要操作的内容。

## 命令面

1. 查看场景

```powershell
opscli keepa scenarios
```

2. 查询每日额度

```powershell
opscli keepa quota-status
```

该命令只读取当前用户的 MCP 每日调用额度，不消耗调用次数，也不展示 Keepa 账号级 token 余额。

3. 执行场景

```powershell
opscli keepa run <scenario> --site US --params '{"asin":"B0088PUEPK"}'
```

可用参数：

- `scenario`：场景 ID，如 `product`、`product-search`
- `--site`：站点，默认 `US`
- `--params`：JSON 对象字符串
- `--job-id`：自定义任务 ID
- `--export-format`：`xls` / `xlsx` / `json`
- `--reserve-tokens`：预留 token 阈值
- `--force`：忽略 token 预检查提醒继续执行
- `--wait`：token 不足时等待一次 refill 后再执行

4. 查任务结果

```powershell
opscli keepa job-status <job_id>
```

5. 查导出文件

```powershell
opscli keepa export <job_id>
```

## 最小工作流

1. 用自然语言判断场景；拿不准时先跑 `opscli keepa scenarios`
2. 只补当前场景缺失的必填参数
3. 组织 `scenario + site + params`，执行 `opscli keepa run ...`
4. 用户执行前想确认今天还能查几次时，使用 `opscli keepa quota-status`
5. 如果用户要续查任务或只要导出文件，再用 `job-status` / `export`
6. 如果用户要读取已经沉淀的历史数据，按任务 ID 或 `scenario/site/params/time` 条件使用 `keepa_history`；只列任务时传 `include_records=false`，读取数据明细时按需使用 `dataset_code + record_offset + record_limit` 分页

## 场景速查

| 用户意图 | scenario | 必填参数 | 常用可选参数 |
| --- | --- | --- | --- |
| 查商品详情、查 ASIN、查价格历史 | `product` | `asin/asins` 或 `code/codes` | `stats`, `history`, `offers`（20-100）, `buybox`, `rating`, `days`, `update`, `code_limit`, `historical_variations` |
| 关键词搜商品 | `product-search` | `keyword` 或 `term` | `stats`, `history`, `update`, `rating`, `asins_only` |
| 按条件筛商品 | `product-finder` | `selection` 或至少 1 个筛选字段 | `stats` |
| 查类目关键词 | `category-search` | `keyword` 或 `term` | 无 |
| 查类目详情 | `category-lookup` | `category/categories` | `parents` |
| 查卖家/店铺 | `seller` | `seller/sellers` | `storefront` |
| 按条件筛卖家 | `seller-finder` | `selection` 或至少 1 个筛选字段 | `selection.perPage`, `selection.sort` |
| 查头部卖家 | `top-seller` | 无 | 无 |
| 查热销榜 | `bestsellers` | `category` 或 `productGroup` | `range`, `month`+`year`, `variations`, `sublist` |
| 查近期价格/排名变化商品 | `deals` | `selection.priceTypes`，且只能有 1 个索引 | `selection` 的筛选、排序和分页字段 |
| 查秒杀 | `lightning-deals` | 无 | `asin`, `state` |

## 常用示例

商品详情：

```powershell
opscli keepa run product --site US --params '{"asin":"B0088PUEPK","stats":30,"history":true}'
```

关键词搜索：

```powershell
opscli keepa run product-search --site US --params '{"keyword":"flashlight","rating":true}'
```

只导出 ASIN 列表：

```powershell
opscli keepa run product-search --site US --params '{"keyword":"flashlight","asins_only":true}'
```

查卖家：

```powershell
opscli keepa run seller --site US --params '{"seller":"A2L77EE7U53NWQ","storefront":true}'
```

查热销榜：

```powershell
opscli keepa run bestsellers --site US --params '{"category":"172282"}'
```

查询 Buy Box 价格变化商品：

```powershell
opscli keepa run deals --site US --params '{"selection":{"priceTypes":[18],"page":0}}'
```

## 回复规则

- 成功时只保留：场景、站点、查询对象、`job_id`、`row_count`、导出文件
- 若 `keepa_run` 响应顶层存在 `quota`，在最终回复末尾补一句：
  - `今日额度：已用 used / limit，剩余 remaining，重置时间 reset_at`
- `keepa_scenarios`、`keepa_quota_status`、`keepa_job_status`、`keepa_export`、`keepa_history` 不消耗额度；只有 `keepa_run` 消耗次数。
- `job_status` 和 `export` 默认不重复提示额度，避免轮询阶段重复刷屏。
- 如果 `row_count=0`，明确告诉用户无匹配结果，并提醒核对站点、ASIN、关键词或筛选条件
- 用户问“字段准不准”时，说明 JSON 保留 Keepa 原始业务结构，XLSX 在相同响应基础上生成中文字段、可读派生值和多 Tab 明细；口径以 Keepa 原始响应和官方文档为准
- 不要主动打印 Keepa token 消耗、token 余额、服务器本地路径或内部原始 JSON
