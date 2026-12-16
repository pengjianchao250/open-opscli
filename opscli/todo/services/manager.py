"""todo 模块业务编排服务。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from opscli.auth import AuthClient
from opscli.todo.domain.exceptions import InvalidTodoPayloadError
from opscli.todo.domain.models import (
    COMPLETION_MODES,
    GROUP_BY_OPTIONS,
    PRIORITIES,
    SORT_BY_OPTIONS,
    SORT_ORDERS,
    SOURCES,
    STATUS_FILTERS,
    STATUS_SCOPES,
    VIEW_TYPES,
    parse_int_ids,
    validate_choice,
    validate_due_date,
    validate_multi_choices,
    validate_relations,
    validate_title,
)
from opscli.todo.transport.client import TodoClient


def load_json_arg(raw: str, *, label: str) -> Any:
    """解析命令行传入的 JSON 字符串。"""
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InvalidTodoPayloadError(f"--{label} 不是合法 JSON: {exc}") from exc


def load_json_file(file_path: str | Path, *, label: str) -> Any:
    """从 UTF-8 文件（兼容 BOM）加载 JSON。"""
    path = Path(file_path).expanduser()
    if not path.is_file():
        raise InvalidTodoPayloadError(f"--{label}-file 文件不存在: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise InvalidTodoPayloadError(f"--{label}-file 内容不是合法 JSON: {exc}") from exc


def load_text_arg(inline_text: str | None, file_path: str | None, *, label: str) -> str | None:
    """合并文本直接参数与文件参数（两者互斥）。"""
    if inline_text is not None and file_path is not None:
        raise InvalidTodoPayloadError(f"--{label} 和 --{label}-file 只能使用一种")
    if file_path is not None:
        path = Path(file_path).expanduser()
        if not path.is_file():
            raise InvalidTodoPayloadError(f"--{label}-file 文件不存在: {path}")
        return path.read_text(encoding="utf-8-sig")
    return inline_text


def load_structured_arg(inline_json: str | None, file_path: str | None, *, label: str, expected_type: type) -> Any:
    """合并内联 JSON 与文件 JSON（两者互斥）并校验类型。"""
    if inline_json is not None and file_path is not None:
        raise InvalidTodoPayloadError(f"--{label} 和 --{label}-file 只能使用一种")
    if inline_json is None and file_path is None:
        return None
    parsed = load_json_arg(inline_json, label=label) if inline_json is not None else load_json_file(file_path, label=label)
    if not isinstance(parsed, expected_type):
        raise InvalidTodoPayloadError(f"--{label} 必须是 {expected_type.__name__} 类型")
    return parsed


class TodoManager:
    """待办模块核心编排器，供 CLI 与 MCP 工具复用。"""

    def __init__(
        self,
        auth_client: AuthClient | None = None,
        jwt: str | None = None,
        session_id: str | None = None,
        client: TodoClient | None = None,
    ) -> None:
        self.client = client or TodoClient(auth_client=auth_client, jwt=jwt, session_id=session_id)

    @staticmethod
    def _unwrap(resp: dict[str, Any]) -> Any:
        return resp.get("data") if "data" in resp else resp

    def counts(self) -> dict[str, Any]:
        """获取侧边栏 6 视图待办数量。"""
        return self._unwrap(self.client.sidebar_counts())

    def stats(self, *, days: int = 7) -> dict[str, Any]:
        """聚合获取状态统计与未来 N 天即将到期待办数。"""
        if not (1 <= days <= 30):
            raise InvalidTodoPayloadError("days 必须在 1 到 30 之间")
        statistics = self._unwrap(self.client.statistics())
        upcoming = self._unwrap(self.client.upcoming(days=days))
        return {"statistics": statistics, "upcoming": upcoming}

    def overdue(self, *, page: int = 1, per_page: int = 20) -> dict[str, Any]:
        """获取已过期待办列表。"""
        if page < 1 or not (1 <= per_page <= 50):
            raise InvalidTodoPayloadError("page 须 >= 1 且 per_page 必须在 1 到 50 之间")
        return self._unwrap(self.client.overdue(page=page, per_page=per_page))

    def list_todos(
        self,
        *,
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
    ) -> dict[str, Any]:
        """查询待办列表。"""
        params: dict[str, Any] = {
            "view_type": validate_choice(view_type, VIEW_TYPES, label="view"),
            "group_by": validate_choice(group_by, GROUP_BY_OPTIONS, label="group-by"),
            "sort_by": validate_choice(sort_by, SORT_BY_OPTIONS, label="sort-by"),
            "sort_order": validate_choice(sort_order, SORT_ORDERS, label="sort-order"),
        }
        if status is not None:
            params["status"] = validate_choice(status, STATUS_FILTERS, label="status")
        if source is not None:
            params["source"] = validate_multi_choices(source, SOURCES, label="source")
        if priority is not None:
            params["priority"] = validate_multi_choices(priority, PRIORITIES, label="priority")
        if keyword is not None and keyword.strip() != "":
            if len(keyword.strip()) > 100:
                raise InvalidTodoPayloadError("keyword 不能超过 100 个字符")
            params["keyword"] = keyword.strip()

        if tag_namespace is not None and tag_namespace.strip() != "" and not (tag_type and tag_type.strip()):
            raise InvalidTodoPayloadError("tag-namespace 只能与 tag-type 搭配使用")
        if tag_type is not None and tag_type.strip() != "":
            params["tag_type"] = tag_type.strip()
        if tag_value is not None and tag_value.strip() != "":
            params["tag_value"] = tag_value.strip()
        if tag_namespace is not None and tag_namespace.strip() != "":
            params["tag_namespace"] = tag_namespace.strip()

        if page is not None:
            if page < 1:
                raise InvalidTodoPayloadError("page 必须 >= 1")
            params["page"] = page
        if per_page is not None:
            if not (1 <= per_page <= 50):
                raise InvalidTodoPayloadError("per-page 必须在 1 到 50 之间")
            params["per_page"] = per_page

        return self._unwrap(self.client.list_todos(params))

    def detail(self, todo_id: int, *, include_logs: bool = False) -> dict[str, Any]:
        """获取待办详情（可选附带动态日志）。"""
        if todo_id <= 0:
            raise InvalidTodoPayloadError("todo_id 必须是正整数")
        data = self._unwrap(self.client.detail(todo_id))
        if include_logs and isinstance(data, dict):
            logs_data = self._unwrap(self.client.logs(todo_id, page=1, per_page=20))
            data = dict(data)
            data["logs"] = logs_data
        return data

    def logs(self, todo_id: int, *, page: int = 1, per_page: int = 20) -> dict[str, Any]:
        """获取待办操作动态日志。"""
        if todo_id <= 0:
            raise InvalidTodoPayloadError("todo_id 必须是正整数")
        if page < 1 or not (3 <= per_page <= 50):
            raise InvalidTodoPayloadError("page 须 >= 1 且 per-page 必须在 3 到 50 之间")
        return self._unwrap(self.client.logs(todo_id, page=page, per_page=per_page))

    def completion_detail(self, todo_id: int) -> dict[str, Any]:
        """获取全员完成模式下的负责人进度明细。"""
        if todo_id <= 0:
            raise InvalidTodoPayloadError("todo_id 必须是正整数")
        return self._unwrap(self.client.completion_detail(todo_id))

    def users(
        self,
        *,
        keyword: str | None = None,
        page: int = 1,
        per_page: int = 20,
        relation: str | None = None,
    ) -> dict[str, Any]:
        """检索当前用户企微组织架构范围内允许 @ 的成员。"""
        if page < 1 or not (1 <= per_page <= 50):
            raise InvalidTodoPayloadError("page 须 >= 1 且 per-page 必须在 1 到 50 之间")
        normalized_rel = validate_relations(relation) if (relation is not None and relation.strip() != "") else None
        kw = keyword.strip() if keyword is not None else None
        if kw and len(kw) > 100:
            raise InvalidTodoPayloadError("keyword 不能超过 100 个字符")
        return self._unwrap(
            self.client.search_users(keyword=kw, page=page, per_page=per_page, relation=normalized_rel)
        )

    def tag_types(self) -> Any:
        """获取标签类型字典。"""
        return self._unwrap(self.client.tag_types())

    def group_options(self) -> Any:
        """获取分组选项字典。"""
        return self._unwrap(self.client.group_options())

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """校验载荷并创建待办。"""
        if not isinstance(payload, dict):
            raise InvalidTodoPayloadError("创建待办载荷必须是 JSON 对象")
        cleaned = dict(payload)
        if "title" not in cleaned or not isinstance(cleaned["title"], str):
            raise InvalidTodoPayloadError("创建待办必须提供 title")
        cleaned["title"] = validate_title(cleaned["title"])

        if cleaned.get("due_date"):
            cleaned["due_date"] = validate_due_date(str(cleaned["due_date"]))
        if "priority" in cleaned and cleaned["priority"] is not None:
            cleaned["priority"] = validate_choice(str(cleaned["priority"]), PRIORITIES, label="priority")
        if "completion_mode" in cleaned and cleaned["completion_mode"] is not None:
            cleaned["completion_mode"] = validate_choice(
                str(cleaned["completion_mode"]), COMPLETION_MODES, label="completion-mode"
            )
        if "source" in cleaned and cleaned["source"] is not None:
            cleaned["source"] = validate_choice(str(cleaned["source"]), SOURCES, label="source")
        if "assignee_ids" in cleaned and cleaned["assignee_ids"] is not None:
            cleaned["assignee_ids"] = parse_int_ids(cleaned["assignee_ids"], label="assignee_ids")
        if "follower_ids" in cleaned and cleaned["follower_ids"] is not None:
            cleaned["follower_ids"] = parse_int_ids(cleaned["follower_ids"], label="follower_ids")

        return self._unwrap(self.client.create(cleaned))

    def update(self, todo_id: int, payload: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
        """校验载荷并更新待办（默认走 PATCH quickUpdate，full=True 走 PUT update）。"""
        if todo_id <= 0:
            raise InvalidTodoPayloadError("todo_id 必须是正整数")
        if not isinstance(payload, dict) or not payload:
            raise InvalidTodoPayloadError("更新待办至少需要提供一个字段")

        cleaned = dict(payload)
        if "title" in cleaned and cleaned["title"] is not None:
            cleaned["title"] = validate_title(str(cleaned["title"]))
        if "due_date" in cleaned and cleaned["due_date"] not in (None, ""):
            cleaned["due_date"] = validate_due_date(str(cleaned["due_date"]))
        if "priority" in cleaned and cleaned["priority"] is not None:
            cleaned["priority"] = validate_choice(str(cleaned["priority"]), PRIORITIES, label="priority")
        if "completion_mode" in cleaned and cleaned["completion_mode"] is not None:
            cleaned["completion_mode"] = validate_choice(
                str(cleaned["completion_mode"]), COMPLETION_MODES, label="completion-mode"
            )
        if "assignee_ids" in cleaned and cleaned["assignee_ids"] is not None:
            cleaned["assignee_ids"] = parse_int_ids(cleaned["assignee_ids"], label="assignee_ids")
        if "follower_ids" in cleaned and cleaned["follower_ids"] is not None:
            cleaned["follower_ids"] = parse_int_ids(cleaned["follower_ids"], label="follower_ids")

        resp = self.client.update(todo_id, cleaned) if full else self.client.quick_update(todo_id, cleaned)
        return self._unwrap(resp)

    def change_status(self, todo_id: int, *, status: str, scope: str = "all") -> dict[str, Any]:
        """变更待办状态（completed 或 pending）。"""
        if todo_id <= 0:
            raise InvalidTodoPayloadError("todo_id 必须是正整数")
        normalized_status = validate_choice(status, ("completed", "pending"), label="status")
        normalized_scope = validate_choice(scope, STATUS_SCOPES, label="scope")
        return self._unwrap(self.client.change_status(todo_id, normalized_status, normalized_scope))

    def batch_complete(self, ids: list[int] | str) -> dict[str, Any]:
        """批量完成待办。"""
        parsed_ids = parse_int_ids(ids, label="ids")
        if not parsed_ids:
            raise InvalidTodoPayloadError("ids 不能为空")
        return self._unwrap(self.client.batch_complete(parsed_ids))

    def delete(self, todo_id: int) -> dict[str, Any]:
        """删除待办（仅创建人可删除）。"""
        if todo_id <= 0:
            raise InvalidTodoPayloadError("todo_id 必须是正整数")
        self.client.delete(todo_id)
        return {"id": todo_id, "deleted": True}

    def upload_attachment(self, file_path: str | Path, *, folder: str = "todo/attachments") -> dict[str, Any]:
        """上传本地文件作为待办附件，返回 {name, url, size, type, oss_key}。"""
        return self.client.upload_attachment(file_path, folder=folder)
