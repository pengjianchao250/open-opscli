"""todo 模块枚举常量与本地入参校验。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re

from opscli.todo.domain.exceptions import InvalidTodoPayloadError

# 视图类型（与后端 TodoController::list 校验一致）
VIEW_TYPES: tuple[str, ...] = ("all", "created", "responsible", "assigned", "followed", "completed")
# 状态过滤
STATUS_FILTERS: tuple[str, ...] = ("all", "pending", "completed")
# 优先级
PRIORITIES: tuple[str, ...] = ("low", "normal", "high", "urgent")
# 来源类型
SOURCES: tuple[str, ...] = ("personal", "ops_suggestion")
# 分组维度
GROUP_BY_OPTIONS: tuple[str, ...] = ("none", "source", "creator", "assignee", "due_date", "priority")
# 排序字段
SORT_BY_OPTIONS: tuple[str, ...] = ("due_date", "updated_at", "priority", "completed_at")
# 排序方向
SORT_ORDERS: tuple[str, ...] = ("asc", "desc")
# 完成方式
COMPLETION_MODES: tuple[str, ...] = ("any", "all")
# 状态变更范围
STATUS_SCOPES: tuple[str, ...] = ("all", "self")
# 企微组织关系筛选枚举
USER_RELATIONS: tuple[str, ...] = ("self", "same_group", "subordinate", "peer", "supervisor")

# 标题最大字符数（与后端 mb_strlen <= 100 对齐）
MAX_TITLE_CHARS = 100
# 单附件最大字节数（10MB）
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
# 允许的截止日期格式
_DUE_DATE_FORMATS: tuple[str, ...] = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")


def validate_choice(value: str, allowed: tuple[str, ...], *, label: str) -> str:
    """校验单个枚举参数是否在允许列表中。"""
    normalized = value.strip()
    if normalized not in allowed:
        raise InvalidTodoPayloadError(f"{label} 无效: {value}，可选值: {', '.join(allowed)}")
    return normalized


def validate_multi_choices(value: str, allowed: tuple[str, ...], *, label: str) -> str:
    """校验逗号分隔的多选枚举参数（允许单独传 all）。"""
    parts = [p.strip() for p in value.split(",") if p.strip()]
    if not parts:
        raise InvalidTodoPayloadError(f"{label} 不能为空")
    for part in parts:
        if part != "all" and part not in allowed:
            raise InvalidTodoPayloadError(f"{label} 包含无效值: {part}，可选值: {', '.join(allowed)}")
    return ",".join(parts)


def validate_relations(value: str) -> str:
    """校验企微组织关系过滤参数。"""
    parts = [p.strip() for p in value.split(",") if p.strip()]
    if not parts:
        raise InvalidTodoPayloadError("relation 不能为空")
    for part in parts:
        if part not in USER_RELATIONS:
            raise InvalidTodoPayloadError(
                f"relation 包含无效值: {part}，可选值: {', '.join(USER_RELATIONS)}"
            )
    return ",".join(dict.fromkeys(parts))


def validate_title(title: str) -> str:
    """校验待办标题长度（1~100 字符）。"""
    cleaned = title.strip()
    if not cleaned:
        raise InvalidTodoPayloadError("待办标题不能为空")
    if len(cleaned) > MAX_TITLE_CHARS:
        raise InvalidTodoPayloadError(f"待办标题不能超过 {MAX_TITLE_CHARS} 个字符")
    return cleaned


def validate_due_date(due_date: str) -> str:
    """校验待办截止时间格式及 30 分钟步长约束。

    后端要求：
    - 纯日期：YYYY-MM-DD
    - 带时间：YYYY-MM-DD HH:MM 或 YYYY-MM-DD HH:MM:SS，且分钟必须为 00 或 30
    """
    cleaned = due_date.strip()
    if not cleaned:
        raise InvalidTodoPayloadError("截止时间不能为空字符串")

    parsed: datetime | None = None
    matched_fmt: str | None = None
    for fmt in _DUE_DATE_FORMATS:
        try:
            parsed = datetime.strptime(cleaned, fmt)
            matched_fmt = fmt
            break
        except ValueError:
            continue

    if parsed is None or matched_fmt is None:
        raise InvalidTodoPayloadError(
            "截止时间格式不正确，支持 YYYY-MM-DD、YYYY-MM-DD HH:MM 或 YYYY-MM-DD HH:MM:SS"
        )

    # 带时间格式要求分钟数只能为 00 或 30（与后端 dueDateValidationRule 一致）
    if matched_fmt != "%Y-%m-%d" and parsed.minute not in (0, 30):
        raise InvalidTodoPayloadError("截止时间的分钟数必须为 00 或 30（例如 14:00 或 14:30）")

    return cleaned


def parse_int_ids(raw_items: list[str] | str | None, *, label: str) -> list[int]:
    """解析逗号分隔或多次传入的正整数 ID 列表，去重并保留顺序。"""
    if raw_items is None:
        return []
    tokens: list[str] = []
    if isinstance(raw_items, str):
        tokens.extend(raw_items.split(","))
    else:
        for item in raw_items:
            tokens.extend(str(item).split(","))

    result: list[int] = []
    seen: set[int] = set()
    for token in tokens:
        text = token.strip()
        if not text:
            continue
        if not re.fullmatch(r"[1-9]\d*", text):
            raise InvalidTodoPayloadError(f"{label} 必须是正整数（发现非法值: {text}）")
        val = int(text)
        if val not in seen:
            seen.add(val)
            result.append(val)
    return result


def validate_upload_file(file_path: str | Path) -> Path:
    """校验待上传本地附件是否存在且不超过 10MB。"""
    path = Path(file_path).expanduser()
    if not path.is_file():
        raise InvalidTodoPayloadError(f"附件文件不存在或不是普通文件: {path}")
    size = path.stat().st_size
    if size <= 0:
        raise InvalidTodoPayloadError(f"附件文件为空: {path}")
    if size > MAX_ATTACHMENT_BYTES:
        raise InvalidTodoPayloadError("单个附件大小不能超过 10MB")
    return path
