---
name: ops-todo
description: 管理 OPS/BI 在线待办任务：查询多视图与逾期待办、按 ASIN/SKU 标签检索、新建与更新待办、状态完成/重启/批量完成、删除及上传附件。内含企微组织架构受限选人规则，适用于用户要求查看待办、派发任务、跟进协作或修改待办；不用于本地日记、代码 TODO 或日历日程。
---

# ops-todo

通过正式 `opscli todo ...` CLI 命令或已连接的 `todo_*` MCP 工具管理 OPS 在线待办任务。所有远端请求均由 `opscli` 统一鉴权与转发，**禁止**通过 `curl` 或手写 HTTP 请求直连后端接口。

## 执行入口与前置认证

1. 有终端可用时，优先执行 `opscli todo <子命令>`，均返回统一 JSON 信封（`{"success": true/false, "command": "...", "data": ..., "error": ...}`）。
2. 无终端仅提供 MCP 工具时，使用对应的 `todo_*` 工具（如 `todo_counts`、`todo_list`、`todo_users`、`todo_create`、`todo_update`、`todo_change_status`、`todo_delete`、`todo_upload_attachment`）。
3. 返回未登录、Token 失效或 HTTP 407 时，引导用户按 `ops-auth` 完成 `opscli auth login`，禁止索取或展示密码与 Token明文。

## 企微组织架构选人（`@` 负责人 / 关注人）铁律

在 `opscli` / MCP 通道下，后端强制开启企微组织架构范围校验（与 Web 端全员可选不同）：

- **上级（非叶子部门）**：可 `@` 本部门直属成员、直接父部门的直属领导（向上穿透空壳父部门但在集团根节点前停止），以及本部门向下全部子孙部门成员。
- **普通员工（最末级叶子部门）**：可 `@` 本组同事、直接领导，以及同部门级父节点下的相邻兄弟组同事（不会越界到其他事业部/中心）。
- **特批账号**：仅在服务端配置了全公司角色或白名单的账号可 `@` 全公司。
- **未绑定企微账号**：fail-closed，仅能指派/关注本人。

**强制操作流程**：

1. **派发或添加人员前必先查询**：必须先执行 `opscli todo users --keyword <姓名或邮箱>`（或 `todo_users`）获取真实 OPS `id`。
2. **严禁猜测或编造 ID**：查无结果时明确告知用户「在您当前企微组织架构允许 `@` 的范围内未找到匹配人员」，不得借用全员通讯录或要求改传未知 ID。
3. **重名消歧**：命中多条同名用户时，同时展示 `id`、`name`、`wechat_department`、`email` 与 `relations`，请用户确认后再写入。
4. **组织关系定向筛选**：可使用 `--relation`（`self` / `same_group` / `subordinate` / `peer` / `supervisor`）精确筛选直属上级或管理下属。
5. **保留历史跨部门成员**：编辑现有待办时，服务端自动豁免同角色已有的历史跨部门成员，不要因为展示范围不同而擅自清空现有成员；只有**新增成员**或**将关注人升级为负责人**时会校验范围，越权返回 `TODO_PERMISSION_DENIED`（403）时停止并向用户说明。

## 参数约束与安全确认红线

1. **截止时间（`--due-date`）**：支持 `YYYY-MM-DD`、`YYYY-MM-DD HH:MM`、`YYYY-MM-DD HH:MM:SS`；**带时间时分钟数只能为 `00` 或 `30`**（如「下午两点半」应规整为 `14:30`，不得传 `14:15`）。
2. **默认局部更新**：编辑待办优先使用 `opscli todo update <id>`（默认走 `PATCH /Todo/quickUpdate/{id}`），只传需要修改的字段；仅在需全量覆盖时加 `--full`。
3. **高影响操作须二次确认**：
   - `opscli todo delete <id>`：先调用 `detail` 核对标题与来源并请用户确认；特别注意 `source=ops_suggestion` 的待办删除后会回退运营建议状态。
   - `opscli todo batch-complete --ids ...`：先展示目标待办清单并请用户确认，禁止直接把模糊搜索结果全部批量完结。
   - 全员完成模式（`completion_mode=all`）下执行 `complete` / `restart`：向用户确认是仅操作自己（`--scope self`）还是操作全体（`--scope all`）。

## 命令速查表

完整参数枚举与 JSON 结构示例见 [命令与参数参考](references/commands.md)。

| 命令 | 对应 MCP 工具 | 作用 |
| --- | --- | --- |
| `opscli todo counts` | `todo_counts` | 获取 6 个侧边栏视图待办角标计数 |
| `opscli todo stats [--days 7]` | — | 获取整体状态统计与未来 N 天即将到期数 |
| `opscli todo overdue [--page 1 --per-page 20]` | — | 查询已过期待办列表 |
| `opscli todo list [筛选参数]` | `todo_list` | 查询/筛选/分组/按标签检索待办列表 |
| `opscli todo detail <id> [--with-logs]` | `todo_detail` | 查看待办详情、成员、标签、`product_markets` 与可执行 `actions` |
| `opscli todo logs <id> [--page 1 --per-page 20]` | — | 查看待办操作动态日志 |
| `opscli todo completion-detail <id>` | — | 查看全员完成模式下各负责人完成明细 |
| `opscli todo users [--keyword ... --relation ...]` | `todo_users` | 在企微组织允许范围内检索可选负责人/关注人 |
| `opscli todo tag-types` | `todo_tag_types` | 查询系统启用的标签类型字典 |
| `opscli todo group-options` | — | 查询列表分组维度字典 |
| `opscli todo create [参数]` | `todo_create` | 新建待办（含标题、描述、截止时间、成员、标签、商品市场、附件） |
| `opscli todo update <id> [参数]` | `todo_update` | 更新待办内容或成员（默认局部更新，加 `--full` 走全量） |
| `opscli todo complete <id> [--scope all\|self]` | `todo_change_status` | 标记完成（或全员模式下完成个人部分） |
| `opscli todo restart <id> [--scope all\|self]` | `todo_change_status` | 重启已完成待办或撤回个人完成状态 |
| `opscli todo batch-complete --ids 1,2,3` | `todo_batch_complete` | 批量标记多个待办为已完成 |
| `opscli todo delete <id>` | `todo_delete` | 删除待办（仅创建人） |
| `opscli todo upload <file_path>` | `todo_upload_attachment` | 上传本地文件至 OSS，返回可直接用于 `attachments` 的元信息 |

## 典型工作流

### 1. 每日待办盘点与逾期检查
1. 运行 `opscli todo counts` 掌握各视图待处理与已完成数量。
2. 运行 `opscli todo overdue` 列出已逾期事项。
3. 运行 `opscli todo list --view responsible --status pending --group-by due_date` 按逾期/今天/明天/未来 7 天查看本人负责的待办，区分 `pending` 与 `self_completed`（本人已完成但他人未完）。

### 2. 创建并派发待办给同事
1. 调用 `opscli todo users --keyword <姓名>` 检索候选人，确认唯一的 OPS `id`（若仅需直属上级或管理下属可加 `--relation supervisor` 或 `--relation subordinate`）。
2. 若有本地文件需附带，先执行 `opscli todo upload ./说明.pdf`，取返回的 JSON 对象组成 `--attachments` 数组。
3. 将相对日期规整为 `YYYY-MM-DD HH:00/30` 后执行：
   ```bash
   opscli todo create --title "核对黑五广告预算" --due-date "2026-12-18 14:30" --priority high --assignee 42 --follower 10 --pretty
   ```

### 3. 按 ASIN / SKU 标签检索与关联待办
1. 调用 `opscli todo tag-types` 确认当前支持的标签编码（如 `asin`、`company_sku`、`channel_sku`）。
2. 按标签检索相关历史或进行中待办：
   ```bash
   opscli todo list --view all --status all --tag-type asin --tag-value B0EXAMPLE1 --pretty
   ```
3. 创建带关联标识集（`linked`）与商品市场的待办时，先将结构写入 JSON 文件再通过 `--tags-file` / `--product-markets-file` 或 `--payload-file` 提交。

### 4. 多人协作（`all` 模式）进度跟踪与打卡
1. 通过 `opscli todo detail <id>` 和 `opscli todo completion-detail <id>` 查看 `completion_mode` 与各负责人进度。
2. 若为本人名下未完成事项，执行 `opscli todo complete <id> --scope self` 仅完成本人部分；若创建人需直接整体收口，经用户确认后执行 `opscli todo complete <id> --scope all`。

## 失败处理与反馈规则

- 正常查询与成功写入仅保留本地执行摘要，**不要**提交远端反馈。
- 若遇到 `opscli todo` 同一报错指纹在当前会话内累计第 3 次硬失败（排除登录未授权与用户取消），按 `ops-feedback` Skill 规范提交结构化反馈并继续降级处理或向用户说明。
