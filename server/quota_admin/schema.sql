-- 在现有 Quota MySQL 数据库执行；不改写历史额度和用量。
-- 通用配置以分组和键定位；业务配置结构保存在 JSON 值中，避免新增配置时反复改表。
CREATE TABLE IF NOT EXISTS mcp_system_config (
    config_group VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    config_key VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    config_value JSON NOT NULL,
    enabled TINYINT UNSIGNED NOT NULL DEFAULT 1,
    description VARCHAR(255) NOT NULL DEFAULT '',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (config_group, config_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS mcp_quota_grants_daily (
    service VARCHAR(64) NOT NULL,
    email VARCHAR(254) NOT NULL,
    quota_day DATE NOT NULL COMMENT 'Asia/Shanghai business day',
    amount BIGINT UNSIGNED NOT NULL DEFAULT 0,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (service, email, quota_day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 请求占位、业务修改和最终结果在同一事务中提交，唯一键保证重试不重复加额。
CREATE TABLE IF NOT EXISTS mcp_quota_admin_actions (
    request_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
    actor VARCHAR(128) NOT NULL,
    action VARCHAR(32) NOT NULL,
    service VARCHAR(64) NOT NULL,
    email VARCHAR(254) NOT NULL DEFAULT '',
    tool_name VARCHAR(128) NOT NULL,
    reason VARCHAR(500) NOT NULL,
    payload_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    result JSON NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    KEY ix_quota_admin_actions_time (created_at, request_id),
    KEY ix_quota_admin_actions_user (email, service, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
