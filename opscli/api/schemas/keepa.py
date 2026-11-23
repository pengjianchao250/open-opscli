"""Keepa 场景 API 的稳定请求合同。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class KeepaRunRequest(BaseModel):
    """Keepa 场景 API 的稳定请求合同。"""

    model_config = ConfigDict(extra="forbid")

    scenario: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    site: str = Field(default="US", min_length=2, max_length=8)
    export_format: Literal["xls", "xlsx", "json"] = "xls"
    job_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$",
    )
    reserve_tokens: int | None = Field(default=None, ge=0)
    force: bool = False
    wait: bool = False
    view: Literal["raw", "formatted"] | None = Field(
        default=None,
        description="不传或 null 保持旧结构；raw 返回完整业务对象；formatted 返回 rows 主表与 tables 全部明细表。显式选择时使用 data/meta 新信封",
    )


class KeepaRunMeta(BaseModel):
    """任务信息独立于业务对象，避免与上游字段重名。"""

    job_id: str
    scenario: str
    site: str
    view: Literal["raw", "formatted"]
    row_count: int
    warnings: list[dict[str, Any]] = Field(default_factory=list)


class KeepaRunResponse(BaseModel):
    """原接口按需选择响应视图，默认保留旧调用方的数据路径。"""

    success: bool
    data: dict[str, Any] | None = Field(
        default=None,
        description="未选 view: 原任务对象及 data 主表；raw: 完整 Keepa 业务对象；formatted: {rows: 主表, tables: 明细表映射}。不包含账号额度、凭据或服务端路径",
    )
    meta: KeepaRunMeta | None = Field(default=None, description="仅显式选择 view 时返回独立任务信息")
    error: dict[str, Any] | None = None
    quota: dict[str, Any] | None = Field(default=None, description="MCP/REST 共用的每日调用额度")
