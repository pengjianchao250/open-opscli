"""额度后台的 MySQL 查询、原子调整和幂等审计。"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from pymysql import MySQLError

from opscli.mcp.quota import BEIJING_TZ, QuotaUnavailableError
from opscli.mcp.quota_mysql import MySqlQuotaStore
from opscli.shared.collection_storage.config import MySqlSettings
from server.quota_admin.auth import Principal
from server.quota_admin.models import Adjustment, AdminError

logger = logging.getLogger(__name__)

# 已从 MCP 注册中移除的四个入口；精确排除，避免误伤未来新增工具。
_RETIRED_XIYOU_TOOLS = (
    "ext_xydc_get_asin_info", "ext_xydc_get_asin_traffic",
    "ext_xydc_get_keyword_info", "ext_xydc_get_keyword_asin_analysis",
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _decoded(value: Any) -> Any:
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def _database_error_message(exc: Exception, *, connecting: bool) -> str:
    """只使用数字错误码与固定文案诊断，禁止输出可能携带凭证的异常原文。"""
    phase = "无法连接额度数据库" if connecting else "额度数据库操作失败"
    code = exc.args[0] if exc.args and type(exc.args[0]) is int else None
    hints = {
        1040: "数据库连接数已满，请检查实例连接数和连接池",
        1044: "账号没有目标数据库的访问权限，请检查数据库授权",
        1045: "账号或密码验证失败，请检查输入密码及账号允许登录的来源地址",
        1049: "目标数据库不存在，请检查 OPSCLI_RUNTIME_MYSQL_DATABASE",
        1054: "数据库字段缺失，请核对运行库版本和增量 schema.sql",
        1129: "来源主机被数据库封锁，请联系数据库管理员检查连接错误记录",
        1130: "来源地址未获准连接，请检查 RDS IP 白名单和账号来源限制",
        1142: "账号没有所需的表操作权限，请核对后台数据库授权",
        1146: "所需表不存在，请核对目标库和 server/quota_admin/schema.sql 增量建表脚本",
        2002: "连接失败，请检查网络、地址、端口及 RDS 白名单",
        2003: "连接失败，请检查网络、地址、端口及 RDS 白名单",
        2005: "DNS 解析失败，请检查数据库域名和本机 DNS",
        2006: "数据库连接已断开，请检查网络和实例连接超时",
        2013: "数据库连接中断，请检查网络和实例状态；写入应重试原操作",
        2026: "TLS 连接或证书校验失败，请检查 OPSCLI_RUNTIME_MYSQL_SSL_CA 配置",
        3159: "数据库要求 TLS 安全连接，请配置 OPSCLI_RUNTIME_MYSQL_SSL_CA",
    }
    if code is None:
        return f"{phase}，请检查数据库配置、网络和客户端依赖"
    return f"{phase}（MySQL {code}）：{hints.get(code, '请联系数据库管理员按错误码检查连接与数据库状态')}"


class Repository:
    """复用运行库连接配置，管理入口完全独立于用户 Tool。"""

    def __init__(
        self, settings: MySqlSettings, *, grants_enabled: bool,
        connect_factory: Callable[[], Any] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        # 连接选项与实际扣额服务一致，避免后台写入另一套运行库。
        self.connect = connect_factory or MySqlQuotaStore(settings=settings)._connect
        self.grants_enabled = grants_enabled
        self.clock = clock

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        """所有业务写入与审计同事务提交，异常时一起回滚。"""
        try:
            connection = self.connect()
        except (MySQLError, OSError, QuotaUnavailableError) as exc:
            detail = _database_error_message(exc, connecting=True)
            logger.error("额度后台连接失败：%s", detail)
            raise AdminError("service_unavailable", detail, 503) from None
        try:
            with connection.cursor() as cursor:
                yield cursor
            connection.commit()
        except AdminError:
            connection.rollback()
            raise
        except (MySQLError, OSError, QuotaUnavailableError) as exc:
            connection.rollback()
            detail = _database_error_message(exc, connecting=False)
            logger.error("额度后台事务失败：%s", detail)
            raise AdminError("service_unavailable", detail, 503) from None
        finally:
            connection.close()

    def check_schema(self) -> None:
        """只检查必需表列，不在服务启动时自动执行 DDL。"""
        checks = {
            "mcp_quota_policy": "tool_name, service, daily_limit, enabled, timezone",
            "mcp_quota_bonus_daily": "service, email, bonus_daily_limit",
            "mcp_quota_daily": "service, quota_day, identity_hash, calls, failures",
            "mcp_quota_grants_daily": "service, email, quota_day, amount",
            "mcp_quota_admin_actions": "request_id, actor, payload_hash, result",
            "mcp_system_config": "config_group, config_key, config_value, enabled",
        }
        missing = []
        with self.transaction() as cursor:
            for table, columns in checks.items():
                try:
                    # 表名及字段均为程序固定值，输出不读取数据库异常原文。
                    cursor.execute(f"SELECT {columns} FROM {table} LIMIT 0")
                except MySQLError as exc:
                    if exc.args and exc.args[0] == 1146:
                        missing.append(table)
                    else:
                        raise
            if missing:
                steps = []
                if set(missing) & {"mcp_quota_policy", "mcp_quota_bonus_daily", "mcp_quota_daily"}:
                    steps.append("基础额度表缺失：先确认是否为实际扣额库，再按 docs/guide/SQLite运行库迁移MySQL操作手册.md 核对迁移，不要用空表代替现有用量")
                if set(missing) & {"mcp_quota_grants_daily", "mcp_quota_admin_actions", "mcp_system_config"}:
                    steps.append("后台增量表缺失：在确认的额度库中执行 server/quota_admin/schema.sql")
                raise AdminError("schema_incomplete", "MySQL 1146，缺少表：" + ", ".join(missing)
                                 + "。" + "；".join(steps), 503)

    def get_config(self, group: str, key: str) -> Any:
        """读取指定分组的启用配置，返回 JSON 值，缺失或停用返回 None；不缓存。"""
        with self.transaction() as cursor:
            cursor.execute("SELECT config_value FROM mcp_system_config "
                           "WHERE config_group = %s AND config_key = %s AND enabled = 1", (group, key))
            row = cursor.fetchone()
        if row is None:
            return None
        try:
            return _decoded(row["config_value"])
        except (ValueError, TypeError):
            raise AdminError("config_invalid", "后台配置格式无效，请管理员核对数据库", 503) from None

    def policies(self) -> list[dict[str, Any]]:
        """列出真实数据库中的有效工具策略，排除已废弃入口。"""
        with self.transaction() as cursor:
            cursor.execute(
                "SELECT tool_name, service, daily_limit, enabled, timezone "
                "FROM mcp_quota_policy WHERE tool_name NOT IN (%s, %s, %s, %s) "
                "ORDER BY service, tool_name", _RETIRED_XIYOU_TOOLS,
            )
            return list(cursor.fetchall())

    def quotas(
        self, *, email: str = "", service: str = "", limit: int = 50, offset: int = 0,
        extra_only: bool = False,
    ) -> dict[str, Any]:
        """分页展示用户额度，可仅看当前有长期或今日临时加额的用户服务。"""
        day = self.clock().astimezone(BEIJING_TZ).date()
        if email:
            identities = "SELECT DISTINCT service, %s AS email FROM mcp_quota_policy"
            params: tuple[Any, ...] = (email,)
        else:
            identities = """
                SELECT service, LOWER(TRIM(identity_key)) AS email FROM mcp_quota_daily
                WHERE identity_type = 'email'
                UNION SELECT service, email FROM mcp_quota_bonus_daily
                UNION SELECT service, email FROM mcp_quota_grants_daily
            """
            params = ()
        # 在计数和分页前过滤历史入口，不能先取一页再删行导致空页或错误总数。
        source = (f"FROM ({identities}) u JOIN mcp_quota_policy p ON p.service = u.service "
                  "AND p.tool_name NOT IN (%s, %s, %s, %s) "
                  "LEFT JOIN mcp_quota_bonus_daily b ON b.service = u.service AND b.email = u.email "
                  "LEFT JOIN mcp_quota_grants_daily g "
                  "ON g.service = u.service AND g.email = u.email AND g.quota_day = %s")
        params += _RETIRED_XIYOU_TOOLS + (day,)
        where = " WHERE (%s = '' OR p.service = %s)"
        if extra_only:
            # 在分页和计数前按当前设置过滤；停用临时功能不等于删除已发放记录。
            where += " AND (COALESCE(b.bonus_daily_limit, 0) > 0 OR COALESCE(g.amount, 0) > 0)"
        with self.transaction() as cursor:
            cursor.execute("SELECT COUNT(*) AS total " + source + where, params + (service, service))
            total = int(cursor.fetchone()["total"])
            cursor.execute(
                """SELECT p.tool_name, p.service, p.daily_limit, p.enabled, u.email,
                    COALESCE(b.bonus_daily_limit, 0) AS bonus,
                    COALESCE(g.amount, 0) AS temporary,
                    COALESCE(d.calls, 0) AS used, COALESCE(d.failures, 0) AS failures
                """ + source + """
                LEFT JOIN mcp_quota_daily d
                    ON d.service = u.service AND d.quota_day = %s
                    AND d.identity_hash = SHA2(CONCAT('email:', u.email), 256)
                """ + where + " ORDER BY u.email, p.service, p.tool_name LIMIT %s OFFSET %s",
                params + (day, service, service, limit, offset),
            )
            rows = list(cursor.fetchall())
        for row in rows:
            row["effective_temporary"] = row["temporary"] if self.grants_enabled else 0
            row["total"] = int(row["daily_limit"]) + int(row["bonus"]) + int(row["effective_temporary"])
            row["remaining"] = max(0, row["total"] - int(row["used"]))
        return {"items": rows, "total": total, "limit": limit, "offset": offset, "quota_day": str(day)}

    def actions(
        self, *, email: str = "", service: str = "", limit: int = 50, offset: int = 0,
    ) -> dict[str, Any]:
        """分页查询可追溯调整记录，业务记录永久保存幂等键。"""
        where = " WHERE result IS NOT NULL AND (%s = '' OR email = %s) AND (%s = '' OR service = %s)"
        params = (email, email, service, service)
        with self.transaction() as cursor:
            cursor.execute("SELECT COUNT(*) AS total FROM mcp_quota_admin_actions" + where, params)
            total = int(cursor.fetchone()["total"])
            cursor.execute(
                "SELECT request_id, actor, action, service, email, tool_name, reason, result, created_at "
                "FROM mcp_quota_admin_actions" + where
                + " ORDER BY created_at DESC, request_id DESC LIMIT %s OFFSET %s",
                params + (limit, offset),
            )
            rows = list(cursor.fetchall())
        for row in rows:
            row["result"] = _decoded(row["result"])
            row["created_at"] = str(row["created_at"]) + "Z"
        return {"items": rows, "total": total, "limit": limit, "offset": offset}

    def adjust(self, request: Adjustment, actor: Principal) -> dict[str, Any]:
        """锁定幂等键及目标规则，修改和审计不可分割，不改写真实用量。"""
        if actor.role == "viewer" or (request.action == "set_base" and actor.role != "admin"):
            raise AdminError("forbidden", "当前账号无权执行此操作", 403)
        digest = hashlib.sha256(_json(request.model_dump()).encode()).hexdigest()
        with self.transaction() as cursor:
            # 唯一主键的原子插入会等待并发同键事务提交，不能先查再插入。
            cursor.execute(
                """INSERT INTO mcp_quota_admin_actions
                    (request_id, actor, action, service, email, tool_name, reason, payload_hash, created_at)
                VALUES (%s, %s, %s, '', %s, %s, %s, %s, UTC_TIMESTAMP(6))
                ON DUPLICATE KEY UPDATE request_id = request_id""",
                (request.request_id, actor.username, request.action, request.email,
                 request.tool_name, request.reason, digest),
            )
            cursor.execute(
                "SELECT actor, payload_hash, result FROM mcp_quota_admin_actions "
                "WHERE request_id = %s FOR UPDATE", (request.request_id,),
            )
            existing = cursor.fetchone()
            if existing["actor"] != actor.username or existing["payload_hash"] != digest:
                raise AdminError("idempotency_conflict", "该请求编号已用于其他操作，请重新打开调整窗口")
            if existing["result"] is not None:
                return _decoded(existing["result"])
            # 保留历史操作的幂等查询，新请求不能借废弃入口调整共享服务额度。
            if request.tool_name in _RETIRED_XIYOU_TOOLS:
                raise AdminError("policy_retired", "此工具入口已废弃，请刷新并使用当前西柚规则", 404)
            # 已提交操作即使功能随后关闭也能确认原结果，新发放才检查开关。
            if request.action in {"grant", "refill"} and not self.grants_enabled:
                raise AdminError("daily_grants_disabled", "尚未启用今日补额，请联系管理员完成部署配置")
            cursor.execute(
                "SELECT tool_name, service, daily_limit, enabled, timezone FROM mcp_quota_policy "
                "WHERE tool_name = %s FOR UPDATE", (request.tool_name,),
            )
            policy = cursor.fetchone()
            if not policy:
                raise AdminError("policy_not_found", "未找到此工具的额度规则", 404)
            if not policy["enabled"] or policy["timezone"] != "Asia/Shanghai":
                raise AdminError("policy_not_metered", "此规则未启用或时区不受支持，不能调整")
            service = policy["service"]
            # 等待锁后再取北京时间日期，跨零点排队的补额不能写入已过期的日期。
            day = self.clock().astimezone(BEIJING_TZ).date()
            before, after = self._change(cursor, request, policy, day)
            result = {"request_id": request.request_id, "service": service,
                      "email": request.email, "action": request.action,
                      "before": before, "after": after, "quota_day": str(day)}
            cursor.execute(
                "UPDATE mcp_quota_admin_actions SET service = %s, result = %s WHERE request_id = %s",
                (service, _json(result), request.request_id),
            )
            return result

    def _change(
        self, cursor: Any, request: Adjustment, policy: dict[str, Any], day: Any,
    ) -> tuple[int, int]:
        service = policy["service"]
        if request.action == "set_base":
            before = int(policy["daily_limit"])
            self._check_original(before, request.expected_amount)
            cursor.execute(
                "UPDATE mcp_quota_policy SET daily_limit = %s WHERE tool_name = %s",
                (request.amount, request.tool_name),
            )
            return before, request.amount
        if request.action == "set_bonus":
            # 先插入零值占位，保证不存在记录时的并发修改也有同一把行锁。
            cursor.execute(
                "INSERT INTO mcp_quota_bonus_daily (service, email, bonus_daily_limit) "
                "VALUES (%s, %s, 0) ON DUPLICATE KEY UPDATE email = email",
                (service, request.email),
            )
            cursor.execute(
                "SELECT bonus_daily_limit FROM mcp_quota_bonus_daily "
                "WHERE service = %s AND email = %s FOR UPDATE", (service, request.email),
            )
            before = int(cursor.fetchone()["bonus_daily_limit"])
            self._check_original(before, request.expected_amount)
            cursor.execute(
                "UPDATE mcp_quota_bonus_daily SET bonus_daily_limit = %s WHERE service = %s AND email = %s",
                (request.amount, service, request.email),
            )
            return before, request.amount
        cursor.execute(
            "INSERT INTO mcp_quota_grants_daily (service, email, quota_day, amount) "
            "VALUES (%s, %s, %s, 0) ON DUPLICATE KEY UPDATE email = email",
            (service, request.email, day),
        )
        cursor.execute(
            "SELECT amount FROM mcp_quota_grants_daily "
            "WHERE service = %s AND email = %s AND quota_day = %s FOR UPDATE",
            (service, request.email, day),
        )
        before = int(cursor.fetchone()["amount"])
        amount = int(policy["daily_limit"]) if request.action == "refill" else request.amount
        after = before + amount
        if after > 1_000_000:
            raise AdminError("grant_limit", "同一用户同一服务的今日临时加额不能超过 100 万次")
        cursor.execute(
            "UPDATE mcp_quota_grants_daily SET amount = %s "
            "WHERE service = %s AND email = %s AND quota_day = %s",
            (after, service, request.email, day),
        )
        return before, after

    @staticmethod
    def _check_original(actual: int, expected: int | None) -> None:
        if actual != expected:
            raise AdminError("stale_value", "额度已被其他人修改，请刷新数据后重新调整")
