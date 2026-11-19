-- 在额度库执行 schema.sql 后，修改以下三项，在同一连接整段执行本脚本。
-- 密钥需为 32～256 个无空白 ASCII 字符，推荐 secrets.token_urlsafe(48) 生成。
-- 本文件只作模板，不要将真实密钥提交到 Git；数据库仅保存 SHA-256 摘要。
SET @quota_admin_app_id = 'ops';
SET @quota_admin_api_key = 'REPLACE_WITH_A_RANDOM_KEY_AT_LEAST_32_CHARACTERS';
SET @quota_admin_frame_origins = JSON_ARRAY('https://ops.example.com');

-- 先明确校验结果，避免执行成功但插入 0 行时无法分辨原因；不回显输入密钥。
SET @quota_admin_validation_error = CASE
    WHEN @quota_admin_app_id IS NULL OR @quota_admin_api_key IS NULL
        THEN '缺少应用标识或密钥，请在同一连接整段执行脚本'
    WHEN @quota_admin_api_key = 'REPLACE_WITH_A_RANDOM_KEY_AT_LEAST_32_CHARACTERS'
        THEN '尚未替换示例密钥：请修改脚本开头的 @quota_admin_api_key'
    WHEN CHAR_LENGTH(@quota_admin_api_key) NOT BETWEEN 32 AND 256
        THEN '密钥长度必须为 32～256 个字符'
    WHEN @quota_admin_api_key REGEXP '[^!-~]'
        THEN '密钥不能包含空白或非 ASCII 字符'
    WHEN @quota_admin_app_id NOT REGEXP '^[A-Za-z0-9_-]{1,64}$'
        THEN '应用标识必须为 1～64 位英文字母、数字、下划线或连字符'
    WHEN @quota_admin_frame_origins IS NULL OR NOT JSON_VALID(@quota_admin_frame_origins)
        THEN '来源配置必须为合法 JSON 数组'
    WHEN JSON_TYPE(@quota_admin_frame_origins) <> 'ARRAY'
        THEN '来源配置必须为 JSON 数组'
    ELSE NULL
END;

-- 同一应用重复执行会更新约定密钥、来源并重新启用，下次请求生效。
-- 未修改示例密钥时不写入，避免意外启用公开占位密钥。
START TRANSACTION;
INSERT INTO mcp_system_config (config_group, config_key, config_value, enabled, description)
SELECT 'quota_admin.access_app', @quota_admin_app_id,
    JSON_OBJECT('api_key_hash', SHA2(@quota_admin_api_key, 256),
                'frame_origins', JSON_EXTRACT(@quota_admin_frame_origins, '$')),
    1, '额度后台 iframe 应用接入'
WHERE @quota_admin_validation_error IS NULL
  AND @quota_admin_app_id IS NOT NULL AND @quota_admin_api_key IS NOT NULL
ON DUPLICATE KEY UPDATE
    config_value = JSON_OBJECT('api_key_hash', SHA2(@quota_admin_api_key, 256),
                               'frame_origins', JSON_EXTRACT(@quota_admin_frame_origins, '$')),
    enabled = 1;
SET @quota_admin_affected_rows = ROW_COUNT();
COMMIT;

-- 重复写入相同配置时 changed_rows 可以为 0；configured_rows=1 表示记录实际存在。
SELECT
    CASE WHEN @quota_admin_validation_error IS NULL AND COUNT(*) = 1
        THEN 'configured' ELSE 'not_configured' END AS status,
    CASE WHEN @quota_admin_validation_error IS NOT NULL THEN @quota_admin_validation_error
        WHEN COUNT(*) = 1 THEN '配置已保存并提交'
        ELSE '未找到配置，请确认目标库正确并在同一连接整段执行脚本' END AS message,
    DATABASE() AS database_name,
    @quota_admin_app_id AS app_id,
    @quota_admin_affected_rows AS changed_rows,
    COUNT(*) AS configured_rows
FROM mcp_system_config
WHERE config_group = 'quota_admin.access_app' AND config_key = @quota_admin_app_id;

-- 不回显密钥，清除当前数据库连接中的临时变量。
SET @quota_admin_api_key = NULL;
SET @quota_admin_app_id = NULL;
SET @quota_admin_frame_origins = NULL;
SET @quota_admin_validation_error = NULL;
SET @quota_admin_affected_rows = NULL;
