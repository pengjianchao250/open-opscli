-- 手动执行前确认已选中实际扣额库，并导出下列 SELECT 返回的完整策略行用于回滚。
-- 仅清理已废弃的四条西柚策略；不修改共享用量、加额、审计或迁移历史。
-- 本脚本不会由服务启动自动执行；可重复执行。
SELECT * FROM mcp_quota_policy
WHERE service = 'xiyou'
  AND tool_name IN (
    'ext_xydc_get_asin_info',
    'ext_xydc_get_asin_traffic',
    'ext_xydc_get_keyword_info',
    'ext_xydc_get_keyword_asin_analysis'
  );

START TRANSACTION;
DELETE FROM mcp_quota_policy
WHERE service = 'xiyou'
  AND tool_name IN (
    'ext_xydc_get_asin_info',
    'ext_xydc_get_asin_traffic',
    'ext_xydc_get_keyword_info',
    'ext_xydc_get_keyword_asin_analysis'
  );
SELECT ROW_COUNT() AS deleted_legacy_policies;
COMMIT;
