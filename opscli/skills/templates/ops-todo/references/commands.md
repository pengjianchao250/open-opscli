# ops-todo 命令与参数参考

## CLI 全局约定

- 所有子命令均支持 `--pretty` 格式化输出 JSON。
- 返回结构固定为：
  ```json
  {
    "success": true,
    "command": "todo list",
    "data": {},
    "error": null
  }
  ```

## 查询类命令详情

### `opscli todo list`

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--view` | string | `responsible` | `all` / `created` / `responsible` / `assigned` / `followed` / `completed` |
| `--status` | string | — | `all` / `pending` / `completed` |
| `--source` | string | — | 逗号分隔：`personal`、`ops_suggestion` |
| `--priority` | string | — | 逗号分隔：`low`、`normal`、`high`、`urgent` |
| `--keyword` | string | — | 标题模糊搜索，最多 100 字符 |
| `--group-by` | string | `none` | `none` / `source` / `creator` / `assignee` / `due_date` / `priority` |
| `--sort-by` | string | `due_date` | `due_date` / `updated_at` / `priority` / `completed_at` |
| `--sort-order` | string | `desc` | `asc` / `desc` |
| `--tag-type` | string | — | 标签类型编码，如 `asin`、`company_sku`、`channel_sku` |
| `--tag-value` | string | — | 标签值精确匹配（不传 `--tag-type` 时跨类型匹配） |
| `--tag-namespace` | string | — | 命名空间（必须配合 `--tag-type` 使用） |
| `--page` | int | — | 页码（从 1 开始） |
| `--per-page` | int | — | 每页条数（1-50） |

### `opscli todo users`

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--keyword`, `-k` | string | — | 姓名或邮箱模糊搜索 |
| `--relation`, `-r` | string | — | 逗号分隔：`self`、`same_group`、`subordinate`、`peer`、`supervisor` |
| `--page` | int | `1` | 页码 |
| `--per-page` | int | `20` | 每页条数（1-50） |

返回示例：
```json
{
  "list": [
    {
      "id": 2,
      "name": "陈本立",
      "email": "chenbenli@aukeys.com",
      "department": "",
      "wechat_department": "支持中心 / 平台数据分析部",
      "relations": ["supervisor"]
    }
  ],
  "total": 1,
  "scope_mode": "org_scoped",
  "page": 1,
  "per_page": 20
}
```

## 写入类命令详情

### `opscli todo create`

常用参数：`--title`、`--desc` / `--desc-file`、`--due-date`、`--priority`（`low`/`normal`/`high`/`urgent`）、`--assignee`（可重复或逗号分隔）、`--follower`、`--completion-mode`（`any`/`all`）、`--source`（`personal`/`ops_suggestion`）、`--external-id`、`--tags` / `--tags-file`、`--product-markets` / `--product-markets-file`、`--attachments` / `--attachments-file`、`--payload-file`。

复杂 JSON 结构示例（`payload.json`）：
```json
{
  "title": "复核 US 站重点 ASIN 广告转化",
  "description": "重点检查最近 7 天 ACOS 异常项",
  "due_date": "2026-12-18 15:30",
  "priority": "high",
  "assignee_ids": [42],
  "follower_ids": [2],
  "completion_mode": "all",
  "tags": [
    {
      "linked": [
        {"type": "asin", "value": "B0EXAMPLE1"},
        {"type": "company_sku", "value": "SKU-001"},
        {"type": "channel_sku", "value": "AMZ-001", "namespace": "amazon_us"}
      ]
    }
  ],
  "product_markets": [
    {"asin": "B0EXAMPLE1", "country_code": "US", "platform_name": "Amazon"}
  ],
  "attachments": [
    {
      "name": "report.pdf",
      "url": "https://bucket.oss-cn-hangzhou.aliyuncs.com/todo/attachments/2026/12/report.pdf",
      "size": 12345,
      "type": "application/pdf"
    }
  ]
}
```

### `opscli todo update <id>`

- 默认走 `PATCH /Todo/quickUpdate/{id}`（仅更新传入字段）；加 `--full` 时走 `PUT /Todo/update/{id}`。
- 支持 `--clear-due-date` 清空截止时间，`--clear-assignees` / `--clear-followers` 清空对应成员角色。
- 新增成员与角色升级会经服务端企微组织范围校验，越权返回 `TODO_PERMISSION_DENIED`（HTTP 403）。

### `opscli todo complete <id>` / `opscli todo restart <id>`

- `--scope all`：整体完成或整体重启；
- `--scope self`：全员完成模式（`completion_mode=all`）下仅完成或撤回个人进度。

### `opscli todo upload <file_path>`

上传本地附件（最大 10MB）到 OSS `todo/attachments` 目录，返回 `{name, url, size, type, oss_key}`，可直接用于 `create`/`update` 的 `attachments` 数组。
