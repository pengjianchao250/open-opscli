"""用本地 SQLite 执行管理事务测试，适配有限的 MySQL SQL 方言。"""

import hashlib
import json
import sqlite3
from datetime import UTC, date, datetime

from opscli.shared.collection_storage.config import MySqlSettings
from server.quota_admin.auth import Auth
from server.quota_admin.repository import Repository


class Cursor:
    """仅转换测试覆盖的占位符、幂等插入和行锁语法。"""

    def __init__(self, connection):
        self.raw = connection.cursor()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.raw.close()

    def execute(self, sql, params=()):
        sql = sql.replace("%s", "?").replace(" FOR UPDATE", "").replace("UTC_TIMESTAMP(6)", "CURRENT_TIMESTAMP")
        for clause in ("request_id = request_id", "email = email"):
            sql = sql.replace("ON DUPLICATE KEY UPDATE " + clause, "ON CONFLICT DO NOTHING")
        params = tuple(value.isoformat() if isinstance(value, date) else value
                       for value in params)
        self.raw.execute(sql, params)

    def fetchone(self):
        row = self.raw.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        return [dict(row) for row in self.raw.fetchall()]


class Connection:
    """SQLite 事务锁模拟管理操作的串行提交，不声称验证 MySQL 行锁。"""

    def __init__(self, path):
        self.raw = sqlite3.connect(path, timeout=10)
        self.raw.row_factory = sqlite3.Row
        self.raw.create_function("CONCAT", -1, lambda *args: "".join(args))
        self.raw.create_function("SHA2", 2, self.sha2)
        self.raw.execute("BEGIN IMMEDIATE")

    @staticmethod
    def sha2(value, _bits):
        """实现测试查询用到的身份哈希。"""
        import hashlib
        return hashlib.sha256(value.encode()).hexdigest()

    def cursor(self):
        return Cursor(self.raw)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


def make_repository(path):
    """初始化隔离的用量、规则、临时加额和审计表。"""
    raw = sqlite3.connect(path)
    raw.executescript("""
        CREATE TABLE IF NOT EXISTS mcp_quota_policy (
            tool_name TEXT PRIMARY KEY, service TEXT, daily_limit INTEGER,
            enabled INTEGER DEFAULT 1, timezone TEXT DEFAULT 'Asia/Shanghai');
        CREATE TABLE IF NOT EXISTS mcp_quota_bonus_daily (
            service TEXT, email TEXT, bonus_daily_limit INTEGER,
            PRIMARY KEY(service,email));
        CREATE TABLE IF NOT EXISTS mcp_quota_daily (
            service TEXT, quota_day TEXT, identity_hash TEXT, identity_key TEXT,
            identity_type TEXT, calls INTEGER, failures INTEGER,
            PRIMARY KEY(service,quota_day,identity_hash));
        CREATE TABLE IF NOT EXISTS mcp_quota_grants_daily (
            service TEXT, email TEXT, quota_day TEXT, amount INTEGER,
            PRIMARY KEY(service,email,quota_day));
        CREATE TABLE IF NOT EXISTS mcp_quota_admin_actions (
            request_id TEXT PRIMARY KEY, actor TEXT, action TEXT, service TEXT,
            email TEXT, tool_name TEXT, reason TEXT, payload_hash TEXT, result TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS mcp_system_config (
            config_group TEXT, config_key TEXT, config_value TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1, description TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(config_group,config_key));
        INSERT OR IGNORE INTO mcp_quota_policy(tool_name,service,daily_limit) VALUES
            ('seller_sprite_run','seller_sprite',100),
            ('seller_sprite_listing_analysis_submit','seller_sprite',5),
            ('keepa_run','keepa',200), ('ext_xydc_openapi_call','xiyou',10);
    """)
    raw.execute("INSERT OR IGNORE INTO mcp_system_config(config_group,config_key,config_value) "
                "VALUES ('quota_admin.access_app','operator',?)", (json.dumps({
                    "api_key_hash": hashlib.sha256(b"test-quota-admin-key-32-characters-long").hexdigest(),
                    "frame_origins": [],
                }),))
    raw.commit()
    raw.close()
    return Repository(
        MySqlSettings(), grants_enabled=True, connect_factory=lambda: Connection(path),
        clock=lambda: datetime(2026, 11, 17, 4, tzinfo=UTC),
    )


def make_auth(repository):
    """使用隔离数据库中的测试应用配置进行真实鉴权。"""
    return Auth(lambda app_id: repository.get_config("quota_admin.access_app", app_id))


def configure_app(repository, app_id="operator", api_key="test-quota-admin-key-32-characters-long",
                  origins=(), enabled=1):
    """在隔离测试库中写入完整接入配置，便于验证动态更新。"""
    payload = json.dumps({"api_key_hash": hashlib.sha256(api_key.encode()).hexdigest(),
                          "frame_origins": origins})
    with repository.transaction() as cursor:
        cursor.execute("REPLACE INTO mcp_system_config(config_group,config_key,config_value,enabled) "
                       "VALUES ('quota_admin.access_app',%s,%s,%s)", (app_id, payload, enabled))
