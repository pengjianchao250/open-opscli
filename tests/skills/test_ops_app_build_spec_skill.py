"""OPS 应用模板开发 Skill 契约测试。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from opscli.skills.packaging import validate_release_manifest
from opscli.skills.services.manager import SkillsManager


ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / "opscli" / "skills" / "templates" / "ops-app-build-spec"


def _read(relative_path: str) -> str:
    """按 UTF-8 读取 Skill 文件。"""
    return (SKILL_DIR / relative_path).read_text(encoding="utf-8")


def _rewrite_bundled_links(content: str, replacements: dict[str, str]) -> str:
    """只改写复制到同目录后失效的文档链接。"""
    for source, target in replacements.items():
        content = content.replace(source, target)
    return content


def test_ops_app_build_spec_has_consistent_metadata() -> None:
    """Skill 名称、版本和后端规范入口必须一致。"""
    skill = _read("SKILL.md")
    openai = _read("agents/openai.yaml")
    version = json.loads(_read("data/VERSION.json"))

    assert "name: ops-app-build-spec" in skill.split("---", 2)[1]
    assert 'display_name: "Ops App Build"' in openai
    assert version == {"name": "ops-app-build-spec", "version": "v0.0.47"}
    assert not (SKILL_DIR / "references" / "backend-standard.md").exists()


def test_ops_app_build_spec_entry_references_resolve() -> None:
    """入口引用必须随 Skill 存在，防止残留旧资产路径。"""
    references = re.findall(r"(?:references|assets)/[\w/.-]+\.(?:md|py)", _read("SKILL.md"))
    assert references
    for relative_path in references:
        assert (SKILL_DIR / relative_path).is_file(), relative_path


def test_ops_app_build_spec_requires_project_identity_for_local_preview() -> None:
    """本地预览验收不得把旧标签页或其他项目的端口响应当作当前项目。"""
    skill = _read("SKILL.md")

    for required in (
        "opscli app dev-status <project-root> --json",
        "running=true",
        "identity_verified=true",
        "单独请求健康检查得到 HTTP 200",
        "不得继续声称“保持运行”",
    ):
        assert required in skill


def test_ops_app_build_spec_routes_backend_contracts_to_redlines() -> None:
    """主入口维护阅读路由，数据细则允许放在对应参考文件中。"""
    skill = _read("SKILL.md")

    for required in (
        "references/data-access-standard.md",
        "references/deployment-standard.md",
        "references/frontend-standard.md",
        "references/migration-standard.md",
        "$ops-app-data-builder",
        "页面需要真实业务数据",
        "不选择或猜测数据集、字段、聚合、筛选、第三方场景",
        "前端不得直连 OPS、opscli REST、Keepa 或 SellerSprite",
        "docs/ops-app/data-spec.md",
        "OPSCLI_MCP_REST_API_BASE_URL",
        "/api/v1/query/simple",
        "/api/v1/query/metadata",
        "QueryCredentials",
        "https://mcp.ops.aukeyit.com",
        "UNIQUE(owner_user_id, provider, request_hash)",
        "未隔离的 viewer 数据",
        "owner_user_id",
        "pending `job_id`",
        "XLS/XLSX",
        "第一阶段不增加运行时数据 YAML",
        "以后端实现为事实源",
        "生成的 OpenAPI 和实际路由共同定义前后端合同",
        "修改前端请求、错误处理或前后端共享类型",
        "修改 FastAPI API、服务、任务或配置",
        "references/backend-redlines.md",
        "无论新项目还是已绑定项目",
        "不得用前端兼容分支掩盖后端合同漂移",
    ):
        assert required in skill

    assert "references/backend-standard.md" not in skill
    data_access = _read("references/data-access-standard.md")
    for required in (
        "OPSCLI_MCP_REST_API_BASE_URL",
        "/api/v1/*",
        "不得设置环境默认值或读取共享 API Key",
        "owner_user_id",
        "pending `job_id`",
        "XLS/XLSX",
        "第一阶段不增加运行时数据 YAML",
    ):
        assert required in data_access
    assert "OPSCLI_THIRD_PARTY_DATA_API_BASE_URL" not in skill + data_access


def test_ops_app_build_spec_enforces_real_data_delivery_gate() -> None:
    """AppHub 真实数据页面不能以未尝试或固定 blocked 冒充完成。"""
    skill = _read("SKILL.md")
    data_access = _read("references/data-access-standard.md")
    content = "\n".join((skill, data_access))

    for required in (
        "AppHub 真实取数交付门禁",
        "需求识别 → 正式查询尝试 → 合同固化 → 业务 API/页面接入",
        "不得直接交付 `blocked` 页面或固定返回 `blocked` 的 API",
        "查询成功但零行属于合同已验证",
        "`degraded`",
        "docs/ops-app/data-contracts.json",
        "scripts/validate_data_contracts.py",
        "implementation_status=verified",
        "contract_verified_only",
        "layout_only",
        "后端 API、service、Pydantic Schema、前端消费者、测试和 OpenAPI",
        "合同未验证",
        "开发诊断",
    ):
        assert required in content


def test_ops_app_build_spec_clones_detaches_and_recognizes_template() -> None:
    """新项目必须安全克隆、脱离模板 Git，再创建并初始化 AppHub 应用。"""
    skill = _read("SKILL.md")

    for required in (
        "http://120.76.218.247:3000/ops-admin/template",
        "分支：`master`",
        'opscli app clone-template "<project-directory>" --json',
        "成功后立即删除项目根目录 `.git` 并验证其不存在",
        'opscli app create "<app-name>" --path "<project-directory>" --persistent-data-isolation "<Y|N>" --json',
        'opscli app init "<project-directory>" --json',
        "clone 并脱离模板 Git 元数据、`create` 和 `init` 是开始开发前连续执行的必需步骤",
        "origin` 不指向统一模板仓库",
        "不能只根据 remote 判断",
        "app.yaml",
        "backend/app.py",
        "docs/apphub-contract.md",
        "合同缺失时读取迁移规范",
    ):
        assert required in skill

    for obsolete in ("create-vue", "assets/app.yaml", "ops-app.config"):
        assert obsolete not in skill

    assert ".opscli/app.json.app_id == app.yaml.app_id" in skill
    deployment = _read("references/deployment-standard.md")
    assert ".gitignore` 必须忽略 `.opscli/" in deployment
    assert "slug、仓库、Owner 和 Git 信息只保留在本地 binding" in deployment

    assert skill.index('opscli app clone-template "<project-directory>" --json') < skill.index(
        'opscli app create "<app-name>" --path "<project-directory>" --persistent-data-isolation "<Y|N>" --json'
    )
    assert skill.index(
        'opscli app create "<app-name>" --path "<project-directory>" --persistent-data-isolation "<Y|N>" --json'
    ) < skill.index('opscli app init "<project-directory>" --json')
    assert skill.index('opscli app init "<project-directory>" --json') < skill.index(
        "开发前读取目标项目的"
    )
    assert "创建前询问创建人" in skill


def test_ops_app_build_spec_asks_with_plain_labels_and_maps_to_y_n() -> None:
    skill = _read("SKILL.md")

    assert "创建前询问创建人" in skill
    assert "问题：看板「{站点名}」的持久化业务数据采用哪种保存方式？" in skill
    assert "按用户隔离：业务记录、快照和加工结果按访问者分别保存和读取。" in skill
    assert (
        "按站点隔离：有当前站点访问权限的成员共享这些数据，"
        "可能看到创建人基于自身 OPS 权限保存的结果；个人输入和查询历史等仍私有。【推荐】"
    ) in skill
    assert "用户可见的问题和选项不显示 Y/N" in skill
    assert "按用户隔离映射为 Y，按站点隔离映射为 N" in skill
    assert "点击“跳过”时视为选择 N" in skill
    assert "不因“跳过”额外提示默认策略" in skill
    assert "   > Y｜" not in skill
    assert "   > N｜" not in skill


def test_ops_app_build_spec_requires_git_environment_gate() -> None:
    skill = _read("SKILL.md")
    git_environment = _read("references/git-environment-standard.md")
    deployment = _read("references/deployment-standard.md")
    migration = _read("references/migration-standard.md")

    for required in (
        "opscli app ensure-git --check --json",
        "opscli app ensure-git --install --json",
        "纯规范咨询",
        "elevation_required",
        "user_confirmation_required",
        "Git 环境规范",
    ):
        assert required in skill

    for required in (
        "https://git-scm.com/install/windows",
        "Git-*-64-bit.exe",
        "Git-*-arm64.exe",
        "Authenticode",
        "Homebrew",
        "xcode-select --install",
        "不要求 AppHub 构建服务器或线上站点安装 Git",
    ):
        assert required in git_environment

    assert "git-environment-standard.md" in deployment
    assert "git-environment-standard.md" in migration


def test_ops_app_build_spec_frontend_follows_backend_contract() -> None:
    """前端只能消费后端路由、Schema 和 OpenAPI。"""
    frontend = _read("references/frontend-standard.md")

    for required in (
        "API 合同以后端为准",
        "backend-redlines.md",
        "Pydantic Schema 和生成的 OpenAPI",
        "前端不得维护第二套口径",
        "具体端点及字段仍从目标项目后端合同读取",
        "是否存在 HTTP 200 内的业务失败，只按目标项目合同判断",
        "data.inner_error.message",
        "LIMIT_TOO_LARGE",
        "先由后端更新路由、Schema、相关测试和 OpenAPI",
        "不新增前端兼容分支掩盖漂移",
        "应用代码不得读取、复制或持久化平台密钥、JWT、Cookie",
    ):
        assert required in frontend


def test_ops_app_build_spec_backend_redlines_use_current_apphub_design() -> None:
    """后端红线必须包含当前 AppHub 基线并移除旧设计。"""
    redlines = _read("references/backend-redlines.md")

    for required in (
        "普通后端开发、前后端合同变更和后端评审的强制入口",
        "backend/app.py",
        "docs/apphub-contract.md",
        "Pydantic Schema 和生成的 OpenAPI",
        "路由只做鉴权、参数校验、协议转换和事务收口",
        "单个 FastAPI 进程托管 API 和前端构建产物",
        "目标项目现有依赖清单",
        "AppHub SQLite 应用保持单写实例",
        "viewer、session 或 local 网关",
        "ThirdPartyApiClient",
        "UNIQUE(owner_user_id, provider, request_hash)",
        "用户未授权时",
        "--autogenerate",
        "alembic_version",
    ):
        assert required in redlines

    for obsolete in (
        "backend/docs/开发指南/",
        "Compose 固定单副本",
        "必须写进 `pyproject.toml`",
        "服务端一律显式传入 `session_id` / `jwt`",
        "AI开发通用规范",
    ):
        assert obsolete not in redlines


def test_ops_app_build_spec_active_references_do_not_restore_legacy_deployment() -> None:
    """强制读取的 references 不得重新引入旧双服务合同。"""
    content = "\n".join(
        _read(relative_path)
        for relative_path in (
            "references/backend-redlines.md",
            "references/frontend-standard.md",
            "references/sqlite-standard.md",
            "references/opscli-integration-standard.md",
            "references/data-access-standard.md",
            "references/deployment-standard.md",
        )
    )

    for obsolete in (
        "Compose 中 SQLite 服务固定单副本",
        "Compose 管理的持久卷",
        "app/main.py",
        "ops-app.config",
        "/ops-app/{appId}/{appName}/",
    ):
        assert obsolete not in content


def test_ops_app_build_spec_keeps_data_access_constraints() -> None:
    """真实取数必须保留后端代理和凭证隔离边界。"""
    content = _read("SKILL.md") + _read("references/data-access-standard.md")

    for required in (
        "$ops-app-data-builder",
        "前端不得直连 OPS、opscli REST、Keepa 或 SellerSprite",
        "前端不得持有 API Key、JWT、Cookie",
        "不选择或猜测数据集、字段、聚合、筛选",
        "默认按访问者实时取数",
        "由 `$ops-app-data-builder` 判定 `viewer-live`、用户私有持久化或经过批准的系统同步",
        "固定同步必须标记为 `blocked`",
        "Mock、测试替身和本地回退不得被描述成线上真实接入",
        "OPSCLI_MCP_REST_API_BASE_URL",
        "/api/v1/query/simple",
        "/api/v1/query/metadata",
        "QueryCredentials",
        "get_query_credentials()",
        "X-User-Email",
        "X-Session-Id",
        'AuthClient.build_session_headers("ops")',
        'AuthClient.build_request_auth("ops")',
        "https://ops.mcp.xenkee.com",
        "https://mcp.ops.aukeyit.com",
        "UNIQUE(owner_user_id, provider, request_hash)",
        "不兼容旧变量别名",
        "dashboard_session_get_context",
        "dashboard-tools.v2",
        "URL、路由名、页面标题",
        "普通 AppHub 仓库中的看板",
        "精确 `dataset_alias`",
        "`table_id`",
        "`field_name`",
        "关键词打分",
        "`includes`",
        "`global_alias`",
        "最相近字段",
        "`validate_fields=true`",
        "metadata 漂移",
    ):
        assert required in content

    assert "OPSCLI_THIRD_PARTY_DATA_API_KEY" not in content

    for obsolete_env in (
        "OPSCLI_" + "API_BASE_URL",
        "OPSCLI_" + "API_KEY",
        "OPSCLI_SELLER_SPRITE_" + "E2E_BASE_URL",
        "OPSCLI_SELLER_SPRITE_" + "E2E_API_KEY",
    ):
        assert obsolete_env not in content


def test_ops_app_build_spec_opscli_integration_uses_project_gateways() -> None:
    """opscli 接入必须支持项目网关并按请求隔离凭证。"""
    integration = _read("references/opscli-integration-standard.md")

    for required in (
        "viewer、session、local",
        "X-Ops-Token",
        "X-Session-Id",
        "LOCAL_AUTH_FALLBACK_ENABLED",
        "每个请求构造",
        "asyncio.to_thread",
        "跨请求缓存凭证",
        "userEmail",
        "当前上限为 `50000`",
        "extract_inner_error()",
        "OPS 请求使用了 limit=100000，超过上游最大限制 50000",
    ):
        assert required in integration

    for obsolete in ("polarisUserToken", "ops-app.config", "/ops-app/{appId}/{appName}/"):
        assert obsolete not in integration


def test_ops_app_build_spec_keeps_generic_migration_rules() -> None:
    """迁移必须统一为源码复制、最小适配并与新建流程隔离。"""
    skill = _read("SKILL.md")
    migration = _read("references/migration-standard.md")
    content = "\n".join((skill, migration))

    for required in (
        "“站点”和“看板”含义相同",
        "源码复制迁移流程",
        "完整复制源码 + 最小运行适配",
        "不拉取模板",
        "源目录只读",
        "origin_type=migration_copy",
        "migration_id",
        "不得加入 AppHub 服务端合同",
        "adaptation-manifest.json",
        "adaptation_status=ready",
        "delivery_ready=true",
        "migration_integrity",
        "dual_runtime",
        "release_gate",
        "validation-manifest.json",
        "push_on_success",
        "两个轻量冒烟",
        "--require-parity",
        "默认不跑完整 E2E",
        "不重装依赖",
        "Node-only、Python-only 和 Dockerfile 原生入口都可以成立",
        "不要求同时存在前端和后端目录",
        "`app.yaml`、`Dockerfile`、`.dockerignore` 和 `.gitignore`",
        "不要求 Nixpacks、FastAPI、`backend/app.py`、`frontend/package.json` 或 `backend.app:app`",
        "项目专属 Dockerfile",
        "证据不足时必须进入人工适配",
        "Corepack 能从该 manifest 所在目录解析 `packageManager`",
        "不得使用 `pmOnFail=ignore` 绕过版本合同",
        "opscli app migrate resume",
        "普通项目相同的 `app.yaml` 身份与 AppHub 生产门禁",
        "startup_manual_required",
        "convert-legacy",
        "普通新建项目行为",
        "普通新建项目继续使用原有模板克隆、`app create/init/push` 逻辑",
    ):
        assert required in content

    assert "推送前至少确认 `backend/app.py`、`frontend/package.json`" not in migration
    assert "前后端均识别成功：`startup_status=ready`" not in migration

    for required in (
        "## 任务分流",
        "新建看板",
        "已有合规模板看板开发",
        "源码复制迁移",
        "普通新建项目继续使用原有",
    ):
        assert required in skill

    assert "dashboard-migration-standard.md" not in skill
    assert not (SKILL_DIR / "references" / "dashboard-migration-standard.md").exists()

    for obsolete in (
        "opscli app migrate init",
        "opscli app migrate verify-ui",
        "opscli app migrate verify-data",
        "opscli app migrate verify-release",
        "opscli app migrate export",
        "coverage-matrix.json",
        "ui-blueprint.json",
    ):
        assert obsolete not in content

def test_ops_app_build_spec_requires_command_driven_migration_gates() -> None:
    """迁移必须使用源码复制、启动扫描和独立的迁移状态。"""
    skill = _read("SKILL.md")
    migration = _read("references/migration-standard.md")
    content = "\n".join((skill, migration))

    for required in (
        "opscli app migrate start",
        ".opscli/migration/current.json",
        "copy-manifest.json",
        "startup-manifest.json",
        "adaptation-manifest.json",
        "scripts/start_app.py",
        "opscli app migrate scan-startup",
        "opscli app migrate resume",
        "opscli app migrate verify",
        "opscli app migrate convert-legacy",
        "startup_manual_required",
        "origin_type=migration_copy",
        "business_source_rewritten=false",
        "`.env`、`.env.*`",
        "data/",
        "不能改变普通新建项目行为",
    ):
        assert required in content

    assert "在请求中带上 `origin_type=migration_copy`、`migration_id`" not in content

def test_ops_app_build_spec_keeps_current_deployment_contract() -> None:
    """普通新建保持模板合同，迁移改用 Dockerfile 发布合同。"""
    deployment = _read("references/deployment-standard.md")

    for required in (
        "apiVersion: apps.aukeys/v1",
        "backend/app.py",
        "uvicorn backend.app:app --host 0.0.0.0 --port 8000",
        "单应用进程合同",
        "opscli app create",
        "opscli app init",
        "opscli app push",
        "统一模板仓库的 `master` 分支",
        "HEAD:master",
        "远端 `master`",
        "整体暂存当前项目改动",
        "push 成功只表示源码到达远端",
        "推送成功；运营系统将自动部署并发布当前站点，您可以前往运营系统查看发布状态、或进行站点权限设置。",
        "返回 `pushed=false`",
        "不提供 release 命令",
        "不创建 release、不查询版本、不消费发布事件",
        "不得报告“已发布”或“部署成功”",
        "ops-feedback",
        "不重新引入已废弃的 `opscli.app.migrate`、Nginx 双服务",
        ".opscli/app.json.app_id == app.yaml.app_id",
        ".opscli/app.json` 不得被 Git 跟踪或暂存",
        "OPSCLI_MCP_REST_API_BASE_URL",
        "https://ops.mcp.xenkee.com",
        "https://mcp.ops.aukeyit.com",
        "部署配置不得注入共享 API Key",
        "普通新建及标准模板项目",
        "源码复制迁移由根目录 Dockerfile 定义生产入口",
        "不强制使用 FastAPI 或该模块路径",
        "迁移项目保留原依赖体系",
    ):
        assert required in deployment

    for obsolete in (
        "python -m opscli.app.migrate",
        "ops-app.config",
        "opscli app release",
        "services.sqlite: true",
        "runtime: fastapi",
        "entrypoint: backend/app.py",
    ):
        assert obsolete not in deployment


def test_failed_app_creation_requires_new_user_instruction_for_retry() -> None:
    skill = _read("SKILL.md")
    deployment = _read("references/deployment-standard.md")
    migration = _read("references/migration-standard.md")
    assert "不能自行加上此参数" in skill
    assert "只有用户在新的指令中明确要求重试" in skill
    assert "app create <name> --path <project> --persistent-data-isolation <Y|N> --retry-create" in skill
    assert "migrate resume --target <project> --retry-create" in skill
    assert "默认重复运行 `create` 或迁移恢复也不会重发 POST" in deployment
    assert "不得自动加参数或换目录重新创建" in migration


def test_migration_isolation_question_separates_risk_from_followup() -> None:
    skill = _read("SKILL.md")
    migration = skill.split("### 源码复制迁移门禁", 1)[1].split("### AppHub 真实取数交付门禁", 1)[0]
    risk_line = next(
        line for line in migration.splitlines()
        if "其他人员访问站点时，依赖这些数据的页面可能空白或报错" in line
    )
    assert "按用户隔离" in risk_line
    assert "（风险提醒：" in risk_line
    assert "原项目的业务 JSON 和快照" in risk_line
    assert "后续需站点创建人在Codex中结合项目实际需求，持续完善优化相关功能" in risk_line
    assert risk_line.rstrip().endswith("。）")
    assert "处理措施" not in risk_line
    assert "有当前站点访问权限的成员共享站点明确设为共享的业务记录" in migration
    assert "导入 JSON 中的数据" in migration
    assert "创建人按自身 OPS 权限保存的快照和加工结果" in migration
    assert "按用户隔离时确认每位成员的数据来源和无数据页面" in migration
    assert "按站点隔离时核对实际共享范围及个人数据" in migration
    assert "读取返回的 `user_isolation_guidance`" in migration
    assert "`manual_required` 或 `delivery_ready=false` 不是自动结束本轮迁移的理由" in migration
    assert "普通新建流程与按站点隔离迁移不返回该字段" in _read("references/migration-standard.md")
    assert "--persistent-data-isolation \"<Y|N>\"" in skill


def test_reselection_guidance_uses_current_source_and_existing_delivery() -> None:
    skill = _read("SKILL.md")
    guidance = _read("references/isolation-reselection.md")
    assert "references/isolation-reselection.md" in skill
    for required in (
        "opscli app migrate select-isolation",
        "opscli app abandon-create",
        "当前项目实际源码",
        "创建结果不明",
        "候选站点",
        "不新增独立的改选验收门禁",
        "source_runtime_changed",
    ):
        assert required in guidance


def test_ops_app_build_spec_backend_template_is_project_entry() -> None:
    """迁移用后端模板只保留项目合同和特化入口。"""
    agents = _read("assets/backend/AGENTS.md")
    claude = _read("assets/backend/CLAUDE.md")

    for required in (
        "项目规范入口：`CLAUDE.md`",
        "../docs/开发指南/FastAPI后端开发通用规范.md",
        "../docs/openapi.json",
        "docs/apphub-contract.md",
    ):
        assert required in agents

    for required in (
        "只保存 AppHub 合同和项目特有约定",
        "backend/app.py",
        "backend/main.py",
        "/__apphub_healthz",
        "APP_DB_PATH",
        "生成的 `docs/openapi.json`",
        "当前 Skill 的 `backend-redlines.md` 是跨项目强制红线",
        "前端不得单独维护另一套 API 协议",
        "viewer、session、local 或其他网关模式",
        "项目特有约定",
    ):
        assert required in claude

    for obsolete in (
        "app/main.py",
        "ops-app.config",
        "前端 Nginx",
        "Compose healthcheck",
        "uv run uvicorn app.main:app",
        "polarisUserToken",
        "docs/API规范/openapi.json",
    ):
        assert obsolete not in claude

def test_ops_app_build_spec_is_declared_and_installable(tmp_path: Path) -> None:
    """Skill 必须通过正式清单检查并完整安装。"""
    problems = validate_release_manifest(ROOT / "opscli" / "skills" / "templates")
    assert not any("ops-app-build-spec" in problem for problem in problems)

    manager = SkillsManager(registry_path=tmp_path / "registry.json")
    templates = {item["name"]: item for item in manager.list_templates()}
    assert templates["ops-app-build-spec"]["version"] == "v0.0.47"

    result = manager.install("ops-app-build-spec", skills_dir=str(tmp_path / "skills"))
    installed = Path(result.to_dict()["installed_paths"][0]["path"])
    for relative_path in (
        "SKILL.md",
        "agents/openai.yaml",
        "references/frontend-standard.md",
        "references/backend-redlines.md",
        "references/sqlite-standard.md",
        "references/opscli-integration-standard.md",
        "references/data-access-standard.md",
        "references/git-environment-standard.md",
        "references/migration-standard.md",
        "references/migration-validation-contract.md",
        "references/deployment-standard.md",
        "scripts/clone_template.py",
        "scripts/validate_frontend_contracts.py",
        "scripts/validate_migration_contract.py",
        "assets/backend/AGENTS.md",
        "assets/backend/CLAUDE.md",
    ):
        assert (installed / relative_path).exists(), relative_path

    assert not (installed / "references" / "backend-standard.md").exists()


def test_migration_follow_up_uses_chinese_assessment_and_reply_actions() -> None:
    skill = _read("SKILL.md")
    migration = _read("references/migration-standard.md")
    assert "迁移评估记录使用中文" in skill
    assert "follow_up" in skill
    assert "继续完成当前迁移项目" in skill
    assert "继续验证当前迁移项目" in skill
    assert "启动当前项目" in skill
    assert "推送当前项目" in skill
    assert "dev-status" in skill
    assert "release_ready" in migration
    assert "源码指纹" in migration
    assert "普通新建流程" in migration
    assert "MIGRATION_ASSESSMENT.md" in skill
    assert "migration-notes.md" in skill
    assert "legacy_data_choices" in skill
    assert "select-legacy-data" in skill
    assert "仅创建人继承" in skill
    assert "全部不继承" in skill
    assert "回复 `启动当前项目`" in skill
    assert "回复 `推送当前项目`" in skill


def test_ops_app_build_spec_bundled_opscli_docs_match_repo_docs() -> None:
    """Skill 内 OPSCLI 文档正文必须与仓库权威文档一致。"""
    pairs = {
        "OPSCLI_SDK调用规范.md": (
            ROOT / "docs" / "spec" / "SDK调用规范.md",
            {"../guide/SDK使用文档.md": "OPSCLI_SDK使用文档.md"},
        ),
        "OPSCLI_SDK使用文档.md": (
            ROOT / "docs" / "guide" / "SDK使用文档.md",
            {
                "CLI 用法见 [认证模块使用指南](认证模块使用指南.md)。": "CLI 用法见 opscli 仓库 `docs/guide/认证模块使用指南.md`。",
                "../spec/SDK调用规范.md": "OPSCLI_SDK调用规范.md",
            },
        ),
        "OPSCLI_API调用规范.md": (
            ROOT / "docs" / "spec" / "API调用规范.md",
            {
                "../guide/API使用文档.md": "OPSCLI_API使用文档.md",
                "SDK调用规范.md": "OPSCLI_SDK调用规范.md",
            },
        ),
        "OPSCLI_API使用文档.md": (
            ROOT / "docs" / "guide" / "API使用文档.md",
            {
                "../spec/API调用规范.md": "OPSCLI_API调用规范.md",
                "SDK使用文档.md": "OPSCLI_SDK使用文档.md",
            },
        ),
    }
    for bundled_name, (source, replacements) in pairs.items():
        bundled = _read(f"assets/backend/docs/开发指南/{bundled_name}")
        original = source.read_text(encoding="utf-8")
        assert bundled == _rewrite_bundled_links(original, replacements), bundled_name
