"""todo CLI 子命令定义。"""

from __future__ import annotations

import json
from typing import Any

import typer

from opscli.todo.domain.exceptions import InvalidTodoPayloadError, TodoError
from opscli.todo.domain.models import parse_int_ids
from opscli.todo.services.manager import (
    TodoManager,
    load_json_file,
    load_structured_arg,
    load_text_arg,
)

# 注意：help 文案必须与 opscli/cli.py _SUBCOMMANDS 注册表逐字一致
app = typer.Typer(help="待办任务管理（查询、创建、更新、状态流转与可指派成员检索）")


def _emit(payload: dict[str, Any], pretty: bool) -> None:
    """输出结构化 JSON（仅包含 GBK 安全字符或转义输出）。"""
    if pretty:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        typer.echo(json.dumps(payload, ensure_ascii=False))


def _ok(command: str, data: Any, pretty: bool) -> None:
    _emit({"success": True, "command": command, "data": data, "error": None}, pretty)


def _fail(command: str, exc: Exception, pretty: bool) -> None:
    if isinstance(exc, TodoError):
        error = exc.to_dict()
    else:
        error = {"code": type(exc).__name__, "message": str(exc)}
    _emit({"success": False, "command": command, "data": None, "error": error}, pretty)


@app.command("counts")
def counts(pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出")) -> None:
    """获取侧边栏 6 个视图的待办数量统计。"""
    try:
        _ok("todo counts", TodoManager().counts(), pretty)
    except Exception as exc:
        _fail("todo counts", exc, pretty)
        raise typer.Exit(1)


@app.command("stats")
def stats(
    days: int = typer.Option(7, "--days", help="即将到期统计天数（1-30）"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """获取待办整体状态统计与未来 N 天即将到期数量。"""
    try:
        _ok("todo stats", TodoManager().stats(days=days), pretty)
    except Exception as exc:
        _fail("todo stats", exc, pretty)
        raise typer.Exit(1)


@app.command("overdue")
def overdue(
    page: int = typer.Option(1, "--page", help="页码（从 1 开始）"),
    per_page: int = typer.Option(20, "--per-page", help="每页条数（1-50）"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """获取已过期的待办列表。"""
    try:
        _ok("todo overdue", TodoManager().overdue(page=page, per_page=per_page), pretty)
    except Exception as exc:
        _fail("todo overdue", exc, pretty)
        raise typer.Exit(1)


@app.command("list")
def list_todos(
    view: str = typer.Option("responsible", "--view", help="视图：all/created/responsible/assigned/followed/completed"),
    status: str | None = typer.Option(None, "--status", help="状态：all/pending/completed"),
    source: str | None = typer.Option(None, "--source", help="来源（可逗号分隔）：personal,ops_suggestion"),
    priority: str | None = typer.Option(None, "--priority", help="优先级（可逗号分隔）：low,normal,high,urgent"),
    keyword: str | None = typer.Option(None, "--keyword", help="标题模糊搜索关键词"),
    group_by: str = typer.Option("none", "--group-by", help="分组维度：none/source/creator/assignee/due_date/priority"),
    sort_by: str = typer.Option("due_date", "--sort-by", help="排序字段：due_date/updated_at/priority/completed_at"),
    sort_order: str = typer.Option("desc", "--sort-order", help="排序方向：asc/desc"),
    tag_type: str | None = typer.Option(None, "--tag-type", help="标签类型编码，如 asin/company_sku/channel_sku"),
    tag_value: str | None = typer.Option(None, "--tag-value", help="标签值精确检索"),
    tag_namespace: str | None = typer.Option(None, "--tag-namespace", help="标签命名空间（需配合 --tag-type）"),
    page: int | None = typer.Option(None, "--page", help="页码（从 1 开始）"),
    per_page: int | None = typer.Option(None, "--per-page", help="每页条数（1-50）"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """查询待办列表（支持多视图、筛选、分组与标签检索）。"""
    try:
        data = TodoManager().list_todos(
            view_type=view,
            status=status,
            source=source,
            priority=priority,
            keyword=keyword,
            group_by=group_by,
            sort_by=sort_by,
            sort_order=sort_order,
            tag_type=tag_type,
            tag_value=tag_value,
            tag_namespace=tag_namespace,
            page=page,
            per_page=per_page,
        )
        _ok("todo list", data, pretty)
    except Exception as exc:
        _fail("todo list", exc, pretty)
        raise typer.Exit(1)


@app.command("detail")
def detail(
    todo_id: int = typer.Argument(..., help="待办 ID"),
    with_logs: bool = typer.Option(False, "--with-logs", help="同时附带最新操作动态日志"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """查看指定待办的完整详情。"""
    try:
        _ok("todo detail", TodoManager().detail(todo_id, include_logs=with_logs), pretty)
    except Exception as exc:
        _fail("todo detail", exc, pretty)
        raise typer.Exit(1)


@app.command("logs")
def logs(
    todo_id: int = typer.Argument(..., help="待办 ID"),
    page: int = typer.Option(1, "--page", help="页码（从 1 开始）"),
    per_page: int = typer.Option(20, "--per-page", help="每页条数（3-50）"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """查看指定待办的操作动态日志。"""
    try:
        _ok("todo logs", TodoManager().logs(todo_id, page=page, per_page=per_page), pretty)
    except Exception as exc:
        _fail("todo logs", exc, pretty)
        raise typer.Exit(1)


@app.command("completion-detail")
def completion_detail(
    todo_id: int = typer.Argument(..., help="待办 ID"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """查看全员完成模式待办的负责人完成明细。"""
    try:
        _ok("todo completion-detail", TodoManager().completion_detail(todo_id), pretty)
    except Exception as exc:
        _fail("todo completion-detail", exc, pretty)
        raise typer.Exit(1)


@app.command("users")
def users(
    keyword: str | None = typer.Option(None, "--keyword", "-k", help="姓名或邮箱搜索关键词"),
    relation: str | None = typer.Option(
        None,
        "--relation",
        "-r",
        help="按组织关系筛选（逗号分隔）：self,same_group,subordinate,peer,supervisor",
    ),
    page: int = typer.Option(1, "--page", help="页码（从 1 开始）"),
    per_page: int = typer.Option(20, "--per-page", help="每页条数（1-50）"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """检索当前用户企微组织架构范围内允许 @（指派/关注）的人员列表。"""
    try:
        data = TodoManager().users(keyword=keyword, page=page, per_page=per_page, relation=relation)
        _ok("todo users", data, pretty)
    except Exception as exc:
        _fail("todo users", exc, pretty)
        raise typer.Exit(1)


@app.command("tag-types")
def tag_types(pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出")) -> None:
    """获取启用的标签类型字典。"""
    try:
        _ok("todo tag-types", TodoManager().tag_types(), pretty)
    except Exception as exc:
        _fail("todo tag-types", exc, pretty)
        raise typer.Exit(1)


@app.command("group-options")
def group_options(pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出")) -> None:
    """获取待办分组可选维度字典。"""
    try:
        _ok("todo group-options", TodoManager().group_options(), pretty)
    except Exception as exc:
        _fail("todo group-options", exc, pretty)
        raise typer.Exit(1)


@app.command("create")
def create(
    payload_file: str | None = typer.Option(None, "--payload-file", help="完整创建待办 JSON 文件路径"),
    title: str | None = typer.Option(None, "--title", help="待办标题（1-100 字符）"),
    desc: str | None = typer.Option(None, "--desc", help="待办描述"),
    desc_file: str | None = typer.Option(None, "--desc-file", help="待办描述 UTF-8 文本文件"),
    due_date: str | None = typer.Option(None, "--due-date", help="截止时间（YYYY-MM-DD 或 YYYY-MM-DD HH:00/30）"),
    priority: str = typer.Option("normal", "--priority", help="优先级：low/normal/high/urgent"),
    assignee: list[str] | None = typer.Option(None, "--assignee", help="负责人 OPS ID（可多次传或逗号分隔）"),
    follower: list[str] | None = typer.Option(None, "--follower", help="关注人 OPS ID（可多次传或逗号分隔）"),
    completion_mode: str = typer.Option("any", "--completion-mode", help="完成方式：any/all"),
    source: str = typer.Option("personal", "--source", help="来源：personal/ops_suggestion"),
    external_id: str | None = typer.Option(None, "--external-id", help="外部关联 ID（如运营建议 dedup_key）"),
    tags_json: str | None = typer.Option(None, "--tags", help="标签 JSON 数组字符串"),
    tags_file: str | None = typer.Option(None, "--tags-file", help="标签 JSON 数组文件"),
    markets_json: str | None = typer.Option(None, "--product-markets", help="商品市场 JSON 数组字符串"),
    markets_file: str | None = typer.Option(None, "--product-markets-file", help="商品市场 JSON 数组文件"),
    attachments_json: str | None = typer.Option(None, "--attachments", help="附件元信息 JSON 数组字符串"),
    attachments_file: str | None = typer.Option(None, "--attachments-file", help="附件元信息 JSON 数组文件"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """创建新待办（受限通道会校验负责人/关注人企微组织范围）。"""
    try:
        if payload_file:
            if any([title, desc, desc_file, due_date, assignee, follower, tags_json, tags_file, markets_json, markets_file, attachments_json, attachments_file]):
                raise InvalidTodoPayloadError("--payload-file 模式下请勿同时传其他字段参数")
            payload = load_json_file(payload_file, label="payload")
            if not isinstance(payload, dict):
                raise InvalidTodoPayloadError("--payload-file 内容必须是 JSON 对象")
        else:
            if not title:
                raise InvalidTodoPayloadError("必须提供 --title 或使用 --payload-file")
            payload = {
                "title": title,
                "priority": priority,
                "completion_mode": completion_mode,
                "source": source,
            }
            desc_val = load_text_arg(desc, desc_file, label="desc")
            if desc_val is not None:
                payload["description"] = desc_val
            if due_date is not None:
                payload["due_date"] = due_date
            if assignee:
                payload["assignee_ids"] = parse_int_ids(assignee, label="assignee")
            if follower:
                payload["follower_ids"] = parse_int_ids(follower, label="follower")
            if external_id is not None:
                payload["external_id"] = external_id
            tags_val = load_structured_arg(tags_json, tags_file, label="tags", expected_type=list)
            if tags_val is not None:
                payload["tags"] = tags_val
            markets_val = load_structured_arg(
                markets_json, markets_file, label="product-markets", expected_type=list
            )
            if markets_val is not None:
                payload["product_markets"] = markets_val
            attachments_val = load_structured_arg(
                attachments_json, attachments_file, label="attachments", expected_type=list
            )
            if attachments_val is not None:
                payload["attachments"] = attachments_val

        _ok("todo create", TodoManager().create(payload), pretty)
    except Exception as exc:
        _fail("todo create", exc, pretty)
        raise typer.Exit(1)


@app.command("update")
def update(
    todo_id: int = typer.Argument(..., help="待办 ID"),
    payload_file: str | None = typer.Option(None, "--payload-file", help="更新待办 JSON 文件路径"),
    full: bool = typer.Option(False, "--full", help="使用全字段 PUT /Todo/update/{id}（默认 PATCH quickUpdate）"),
    title: str | None = typer.Option(None, "--title", help="更新待办标题"),
    desc: str | None = typer.Option(None, "--desc", help="更新待办描述"),
    desc_file: str | None = typer.Option(None, "--desc-file", help="更新待办描述文件"),
    due_date: str | None = typer.Option(None, "--due-date", help="更新截止时间"),
    clear_due_date: bool = typer.Option(False, "--clear-due-date", help="清空截止时间"),
    priority: str | None = typer.Option(None, "--priority", help="更新优先级：low/normal/high/urgent"),
    assignee: list[str] | None = typer.Option(None, "--assignee", help="更新负责人列表（整体替换该角色名单）"),
    clear_assignees: bool = typer.Option(False, "--clear-assignees", help="清空负责人"),
    follower: list[str] | None = typer.Option(None, "--follower", help="更新关注人列表（整体替换该角色名单）"),
    clear_followers: bool = typer.Option(False, "--clear-followers", help="清空关注人"),
    completion_mode: str | None = typer.Option(None, "--completion-mode", help="更新完成方式：any/all"),
    tags_json: str | None = typer.Option(None, "--tags", help="整体替换标签 JSON 数组"),
    tags_file: str | None = typer.Option(None, "--tags-file", help="整体替换标签 JSON 文件"),
    markets_json: str | None = typer.Option(None, "--product-markets", help="整体替换商品市场 JSON 数组"),
    markets_file: str | None = typer.Option(None, "--product-markets-file", help="整体替换商品市场 JSON 文件"),
    attachments_json: str | None = typer.Option(None, "--attachments", help="整体替换附件 JSON 数组"),
    attachments_file: str | None = typer.Option(None, "--attachments-file", help="整体替换附件 JSON 文件"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """更新待办内容或成员（新增成员受企微组织范围校验）。"""
    try:
        if payload_file:
            payload = load_json_file(payload_file, label="payload")
            if not isinstance(payload, dict):
                raise InvalidTodoPayloadError("--payload-file 内容必须是 JSON 对象")
        else:
            payload: dict[str, Any] = {}
            if title is not None:
                payload["title"] = title
            desc_val = load_text_arg(desc, desc_file, label="desc")
            if desc_val is not None:
                payload["description"] = desc_val
            if clear_due_date and due_date is not None:
                raise InvalidTodoPayloadError("--due-date 与 --clear-due-date 不能同时使用")
            if clear_due_date:
                payload["due_date"] = None
            elif due_date is not None:
                payload["due_date"] = due_date
            if priority is not None:
                payload["priority"] = priority
            if clear_assignees and assignee:
                raise InvalidTodoPayloadError("--assignee 与 --clear-assignees 不能同时使用")
            if clear_assignees:
                payload["assignee_ids"] = []
            elif assignee:
                payload["assignee_ids"] = parse_int_ids(assignee, label="assignee")
            if clear_followers and follower:
                raise InvalidTodoPayloadError("--follower 与 --clear-followers 不能同时使用")
            if clear_followers:
                payload["follower_ids"] = []
            elif follower:
                payload["follower_ids"] = parse_int_ids(follower, label="follower")
            if completion_mode is not None:
                payload["completion_mode"] = completion_mode

            tags_val = load_structured_arg(tags_json, tags_file, label="tags", expected_type=list)
            if tags_val is not None:
                payload["tags"] = tags_val
            markets_val = load_structured_arg(
                markets_json, markets_file, label="product-markets", expected_type=list
            )
            if markets_val is not None:
                payload["product_markets"] = markets_val
            attachments_val = load_structured_arg(
                attachments_json, attachments_file, label="attachments", expected_type=list
            )
            if attachments_val is not None:
                payload["attachments"] = attachments_val

        _ok("todo update", TodoManager().update(todo_id, payload, full=full), pretty)
    except Exception as exc:
        _fail("todo update", exc, pretty)
        raise typer.Exit(1)


@app.command("complete")
def complete(
    todo_id: int = typer.Argument(..., help="待办 ID"),
    scope: str = typer.Option("all", "--scope", help="范围：all（整体闭环）或 self（仅完成本人部分）"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """标记待办为已完成（或全员模式下完成/切换个人进度）。"""
    try:
        _ok("todo complete", TodoManager().change_status(todo_id, status="completed", scope=scope), pretty)
    except Exception as exc:
        _fail("todo complete", exc, pretty)
        raise typer.Exit(1)


@app.command("restart")
def restart(
    todo_id: int = typer.Argument(..., help="待办 ID"),
    scope: str = typer.Option("all", "--scope", help="范围：all（重启全部）或 self（仅重启/撤回本人部分）"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """重启已完成待办，或全员模式下撤回本人完成状态。"""
    try:
        _ok("todo restart", TodoManager().change_status(todo_id, status="pending", scope=scope), pretty)
    except Exception as exc:
        _fail("todo restart", exc, pretty)
        raise typer.Exit(1)


@app.command("batch-complete")
def batch_complete(
    ids: list[str] = typer.Option(..., "--ids", help="待办 ID 列表（可逗号分隔，如 1,2,3）"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """批量将多个待办标记为已完成。"""
    try:
        parsed_ids = parse_int_ids(ids, label="ids")
        _ok("todo batch-complete", TodoManager().batch_complete(parsed_ids), pretty)
    except Exception as exc:
        _fail("todo batch-complete", exc, pretty)
        raise typer.Exit(1)


@app.command("delete")
def delete(
    todo_id: int = typer.Argument(..., help="待办 ID"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """删除待办（仅创建人可删除）。"""
    try:
        _ok("todo delete", TodoManager().delete(todo_id), pretty)
    except Exception as exc:
        _fail("todo delete", exc, pretty)
        raise typer.Exit(1)


@app.command("upload")
def upload(
    file_path: str = typer.Argument(..., help="本地附件文件路径（最大 10MB）"),
    folder: str = typer.Option("todo/attachments", "--folder", help="OSS 目标目录"),
    pretty: bool = typer.Option(False, "--pretty", help="格式化 JSON 输出"),
) -> None:
    """上传本地文件至 OSS，返回可直接传入 attachments 的元信息。"""
    try:
        _ok("todo upload", TodoManager().upload_attachment(file_path, folder=folder), pretty)
    except Exception as exc:
        _fail("todo upload", exc, pretty)
        raise typer.Exit(1)
