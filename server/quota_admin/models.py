"""额度后台的请求合同与边界校验。"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Adjustment(BaseModel):
    """一次有原因、有幂等标识的额度调整意图。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str
    action: Literal["grant", "refill", "set_bonus", "set_base"]
    tool_name: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_]+$")
    email: str = Field(default="", max_length=254)
    amount: int | None = Field(default=None, ge=0, le=1_000_000)
    expected_amount: int | None = Field(default=None, ge=0)
    reason: str = Field(min_length=2, max_length=500)

    @field_validator("request_id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        """规范化 UUID，限制幂等键长度和字符范围。"""
        return str(UUID(value))

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        """邮箱与运行时采用相同的小写、去首尾空白规则。"""
        value = value.strip().lower()
        if value and (value.count("@") != 1 or any(c.isspace() for c in value)
                      or not all(value.split("@"))):
            raise ValueError("请输入有效的用户邮箱")
        return value

    @field_validator("reason")
    @classmethod
    def valid_reason(cls, value: str) -> str:
        """拒绝空白原因，保证操作记录可追溯。"""
        if len(value.strip()) < 2:
            raise ValueError("请填写至少两个字符的调整原因")
        return value.strip()

    @model_validator(mode="after")
    def valid_action(self) -> Adjustment:
        """不同操作只接受对应字段，避免同名按钮产生歧义。"""
        if self.action != "set_base" and not self.email:
            raise ValueError("用户调整必须填写邮箱")
        if self.action == "set_base" and self.email:
            raise ValueError("基础规则调整不接受用户邮箱")
        if self.action == "refill":
            if self.amount is not None or self.expected_amount is not None:
                raise ValueError("补发数量由服务端按当前基础规则计算")
        elif self.amount is None:
            raise ValueError("请填写调整次数")
        if self.action in {"grant", "set_base"} and self.amount == 0:
            raise ValueError("次数必须大于零")
        if self.action in {"set_base", "set_bonus"} and self.expected_amount is None:
            raise ValueError("修改规则必须提供原值，防止覆盖其他运营的调整")
        if self.action == "grant" and self.expected_amount is not None:
            raise ValueError("临时补额不接受原值")
        return self


class AdminError(Exception):
    """可以安全向运营展示的业务异常。"""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
