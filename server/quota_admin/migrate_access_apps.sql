-- 仅当此前已创建并使用 mcp_quota_admin_apps 时执行；未建过旧表可跳过。
-- 先执行 schema.sql 创建通用配置表，再运行本脚本，最后切换到新版后台。
-- 仅复制尚未存在的接入配置，不覆盖新表的密钥、停用状态或来源；可重复执行。
-- 不删除旧表和旧记录，不改写任何额度数据；迁移后只维护通用表。
START TRANSACTION;
INSERT INTO mcp_system_config
    (config_group, config_key, config_value, enabled, description, created_at, updated_at)
SELECT 'quota_admin.access_app', old.app_id,
    JSON_OBJECT('api_key_hash', old.api_key_hash,
                'frame_origins', JSON_EXTRACT(old.frame_origins, '$')),
    old.enabled, '旧额度后台应用迁移', old.created_at, old.updated_at
FROM mcp_quota_admin_apps old
WHERE NOT EXISTS (
    SELECT 1 FROM mcp_system_config current_config
    WHERE current_config.config_group = 'quota_admin.access_app'
      AND current_config.config_key = old.app_id
);
SELECT ROW_COUNT() AS migrated_apps;
COMMIT;
