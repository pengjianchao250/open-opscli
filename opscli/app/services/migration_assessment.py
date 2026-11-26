"""根据迁移状态生成面向创建人的中文评估摘要。"""

from __future__ import annotations

from typing import Any


def render_migration_assessment(
    state: dict[str, Any], copy_manifest: dict[str, Any],
) -> str:
    title = str(state.get("app_name") or "当前项目")
    isolation = "按用户隔离" if state.get("persistent_data_isolation") == "Y" else "按站点隔离"
    disposition = state.get("legacy_data_disposition")
    if state.get("persistent_data_isolation") == "Y":
        legacy = {
            "creator_only": "仅创建人继承旧数据，其他成员从空数据开始。",
            "none": "所有成员从空数据开始；旧数据只保留在本地副本中，不能直接作为线上共享数据。",
        }.get(disposition, "旧数据归属待确认：仅创建人继承，或全部不继承。")
        data_work = (
            "需在目标副本按可信访问者身份隔离读写、刷新结果和公开快照，"
            "用两个不同身份验证无交叉读取。旧数据选择本身不会自动迁入个人空间。"
        )
    else:
        legacy = "按站点隔离；仍需核对明确共享的旧数据和个人数据边界。"
        data_work = "需核对站点共享范围、个人输入及查询历史，不将个人数据直接公开。"
    ready = "已通过迁移技术门禁" if state.get("delivery_ready") else "尚未通过迁移技术门禁"
    copied = copy_manifest.get("included_file_count", 0)
    return (
        f"# {title}迁移评估\n\n"
        "## 已确认事项\n\n"
        f"- 持久化业务数据策略：{isolation}。\n"
        f"- 旧数据处理：{legacy}\n"
        "- 源目录保持只读；后续修改只在迁移目标副本中进行。\n\n"
        "## 当前进度\n\n"
        f"- 源项目：`{state.get('source_root') or '待确认'}`。\n"
        f"- 目标项目：`{state.get('target_root') or '待确认'}`。\n"
        f"- 已复制文件：{copied} 个；迁移阶段：`{state.get('phase') or 'unknown'}`。\n"
        f"- 启动识别：`{state.get('startup_status') or 'unknown'}`；"
        f"适配状态：`{state.get('adaptation_status') or 'unknown'}`；{ready}。\n\n"
        "## 待核对事项\n\n"
        f"- {data_work}\n"
        "- 核对实际启动入口、发布资产和三项迁移验证合同。"
        "只有验证通过且源码指纹仍有效时才能提示推送。\n"
        "- 本文记录迁移状态与处理方向；未执行的本地预览、在线刷新和部署不视为通过。\n"
    )
