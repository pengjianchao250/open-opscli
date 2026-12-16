"""Todo 待办 MCP 工具模块。

将 OPS 待办任务管理能力暴露为 MCP 工具，与 `opscli todo` 共用同一套
TodoManager 和后端企微组织架构选人范围管控：
- todo_counts            — 查看侧边栏 6 视图待办数量
- todo_list              — 查询/筛选/分组待办列表
- todo_detail            — 查看待办详情（可选附带动态日志）
- todo_users             — 查询企微组织架构允许 @ 的可选人员列表
- todo_tag_types         — 查询启用的标签类型字典
- todo_create            — 创建待办
- todo_update            — 更新待办（支持局部或全量更新）
- todo_change_status     — 完成/重启待办或撤回个人完成状态
- todo_batch_complete    — 批量完成待办
- todo_delete            — 删除待办（仅创建人）
- todo_upload_attachment — 上传本地文件作为待办附件
"""

from __future__ import annotations

from typing import Any

from .helpers import _auth_client, _err, _get_auth_pair, _ok, _parse_json_arg


def _todo_manager(jwt: str | None = None, session_id: str | None = None):
    """构造复用本地或会话凭证的 TodoManager。"""
    from opscli.todo.services.manager import TodoManager

    return TodoManager(auth_client=_auth_client(), jwt=jwt, session_id=session_id)


def _require_auth(session_id: str | None, jwt: str | None) -> tuple[str | None, str | None, dict | None]:
    """统一提取并校验 ops 认证凭证。"""
    sid, jw = _get_auth_pair("ops", session_id, jwt)
    if not sid and not jw:
        return (
            None,
            None,
            _err(ValueError("未登录或无可用凭证：请先运行 opscli auth login 或传入有效 session_id"), auto_feedback=False),
        )
    return sid, jw, None


async def todo_counts(
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """获取待办侧边栏 6 视图（all/created/responsible/assigned/followed/completed）数量统计。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        return _ok(_todo_manager(jwt=jw, session_id=sid).counts())
    except Exception as exc:
        return _err(exc, tool="MCP -> todo_counts")


async def todo_list(
    view_type: str = "responsible",
    status: str | None = None,
    source: str | None = None,
    priority: str | None = None,
    keyword: str | None = None,
    group_by: str = "none",
    sort_by: str = "due_date",
    sort_order: str = "desc",
    tag_type: str | None = None,
    tag_value: str | None = None,
    tag_namespace: str | None = None,
    page: int | None = None,
    per_page: int | None = None,
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """查询待办列表（支持视图、状态、来源、优先级、关键词、分组、排序与标签检索）。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        data = _todo_manager(jwt=jw, session_id=sid).list_todos(
            view_type=view_type,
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
        return _ok(data)
    except Exception as exc:
        return _err(
            exc,
            tool="MCP -> todo_list",
            call_params={"view_type": view_type, "status": status, "keyword": keyword},
        )


async def todo_detail(
    todo_id: int,
    include_logs: bool = False,
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """查看指定待办的完整详情，可选附带操作动态日志。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        return _ok(_todo_manager(jwt=jw, session_id=sid).detail(int(todo_id), include_logs=include_logs))
    except Exception as exc:
        return _err(exc, tool="MCP -> todo_detail", call_params={"todo_id": todo_id})


async def todo_users(
    keyword: str | None = None,
    relation: str | None = None,
    page: int = 1,
    per_page: int = 20,
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """搜索当前用户在企微组织架构内有权 @（指派为负责人或添加为关注人）的用户列表。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        data = _todo_manager(jwt=jw, session_id=sid).users(
            keyword=keyword,
            page=int(page),
            per_page=int(per_page),
            relation=relation,
        )
        return _ok(data)
    except Exception as exc:
        return _err(
            exc,
            tool="MCP -> todo_users",
            call_params={"keyword": keyword, "relation": relation, "page": page},
        )


async def todo_tag_types(
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """获取系统启用的待办标签类型字典（如 asin、company_sku、channel_sku）。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        return _ok(_todo_manager(jwt=jw, session_id=sid).tag_types())
    except Exception as exc:
        return _err(exc, tool="MCP -> todo_tag_types")


async def todo_create(
    title: str,
    description: str | None = None,
    due_date: str | None = None,
    priority: str = "normal",
    assignee_ids: list[int] | str | None = None,
    follower_ids: list[int] | str | None = None,
    completion_mode: str = "any",
    source: str = "personal",
    external_id: str | None = None,
    tags: list[dict] | str | None = None,
    product_markets: list[dict] | str | None = None,
    attachments: list[dict] | str | None = None,
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """创建待办任务（负责人/关注人会经过企微组织架构权限校验）。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        assignee_ids = _parse_json_arg(assignee_ids, list)
        follower_ids = _parse_json_arg(follower_ids, list)
        tags = _parse_json_arg(tags, list)
        product_markets = _parse_json_arg(product_markets, list)
        attachments = _parse_json_arg(attachments, list)
    except ValueError as exc:
        return _err(exc, auto_feedback=False)

    payload: dict[str, Any] = {
        "title": title,
        "priority": priority,
        "completion_mode": completion_mode,
        "source": source,
    }
    if description is not None:
        payload["description"] = description
    if due_date is not None:
        payload["due_date"] = due_date
    if assignee_ids is not None:
        payload["assignee_ids"] = assignee_ids
    if follower_ids is not None:
        payload["follower_ids"] = follower_ids
    if external_id is not None:
        payload["external_id"] = external_id
    if tags is not None:
        payload["tags"] = tags
    if product_markets is not None:
        payload["product_markets"] = product_markets
    if attachments is not None:
        payload["attachments"] = attachments

    try:
        return _ok(_todo_manager(jwt=jw, session_id=sid).create(payload))
    except Exception as exc:
        return _err(exc, tool="MCP -> todo_create", call_params={"title": title, "priority": priority})


async def todo_update(
    todo_id: int,
    title: str | None = None,
    description: str | None = None,
    due_date: str | None = None,
    clear_due_date: bool = False,
    priority: str | None = None,
    assignee_ids: list[int] | str | None = None,
    follower_ids: list[int] | str | None = None,
    completion_mode: str | None = None,
    tags: list[dict] | str | None = None,
    product_markets: list[dict] | str | None = None,
    attachments: list[dict] | str | None = None,
    full: bool = False,
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """更新待办任务（默认局部更新；仅校验本次新增成员的企微组织范围）。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        assignee_ids = _parse_json_arg(assignee_ids, list)
        follower_ids = _parse_json_arg(follower_ids, list)
        tags = _parse_json_arg(tags, list)
        product_markets = _parse_json_arg(product_markets, list)
        attachments = _parse_json_arg(attachments, list)
    except ValueError as exc:
        return _err(exc, auto_feedback=False)

    payload: dict[str, Any] = {}
    if title is not None:
        payload["title"] = title
    if description is not None:
        payload["description"] = description
    if clear_due_date:
        payload["due_date"] = None
    elif due_date is not None:
        payload["due_date"] = due_date
    if priority is not None:
        payload["priority"] = priority
    if assignee_ids is not None:
        payload["assignee_ids"] = assignee_ids
    if follower_ids is not None:
        payload["follower_ids"] = follower_ids
    if completion_mode is not None:
        payload["completion_mode"] = completion_mode
    if tags is not None:
        payload["tags"] = tags
    if product_markets is not None:
        payload["product_markets"] = product_markets
    if attachments is not None:
        payload["attachments"] = attachments

    try:
        return _ok(_todo_manager(jwt=jw, session_id=sid).update(int(todo_id), payload, full=full))
    except Exception as exc:
        return _err(exc, tool="MCP -> todo_update", call_params={"todo_id": todo_id, "fields": list(payload.keys())})


async def todo_change_status(
    todo_id: int,
    status: str = "completed",
    scope: str = "all",
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """变更待办状态：completed（完成）或 pending（重启/撤回个人完成），scope 支持 all/self。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        return _ok(_todo_manager(jwt=jw, session_id=sid).change_status(int(todo_id), status=status, scope=scope))
    except Exception as exc:
        return _err(exc, tool="MCP -> todo_change_status", call_params={"todo_id": todo_id, "status": status, "scope": scope})


async def todo_batch_complete(
    ids: list[int] | str,
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """批量标记多个待办为已完成。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        parsed_ids = _parse_json_arg(ids, list)
    except ValueError as exc:
        return _err(exc, auto_feedback=False)
    try:
        return _ok(_todo_manager(jwt=jw, session_id=sid).batch_complete(parsed_ids))
    except Exception as exc:
        return _err(exc, tool="MCP -> todo_batch_complete", call_params={"ids": parsed_ids})


async def todo_delete(
    todo_id: int,
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """删除待办（仅创建人可删；运营建议来源待办删除后会回退建议状态）。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        return _ok(_todo_manager(jwt=jw, session_id=sid).delete(int(todo_id)))
    except Exception as exc:
        return _err(exc, tool="MCP -> todo_delete", call_params={"todo_id": todo_id})


async def todo_upload_attachment(
    file_path: str,
    folder: str = "todo/attachments",
    session_id: str | None = None,
    jwt: str | None = None,
) -> dict:
    """上传本地文件至 OSS，返回可直接用于 todo_create/todo_update attachments 的结构。"""
    sid, jw, auth_err = _require_auth(session_id, jwt)
    if auth_err:
        return auth_err
    try:
        return _ok(_todo_manager(jwt=jw, session_id=sid).upload_attachment(file_path, folder=folder))
    except Exception as exc:
        return _err(exc, tool="MCP -> todo_upload_attachment", call_params={"file_path": file_path})


def register(mcp) -> None:
    """注册 todo 待办 MCP 工具集。"""
    for fn in (
        todo_counts,
        todo_list,
        todo_detail,
        todo_users,
        todo_tag_types,
        todo_create,
        todo_update,
        todo_change_status,
        todo_batch_complete,
        todo_delete,
        todo_upload_attachment,
    ):
        mcp.tool()(fn)
