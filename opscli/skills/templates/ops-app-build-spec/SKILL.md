---
name: ops-app-build-spec
description: AppHub 模板看板项目的开发规范。创建、开发、排错、评审、源码复制迁移或推送源码时使用，约束前端维护、项目边界和源码交付；按任务读取相关后端与数据规范。
---

# OPS 应用模板开发

统一模板仓库：`http://120.76.218.247:3000/ops-admin/template`，分支：`master`。模板提供应用代码和发布资产，Skill 维护跨项目开发规则；不另建脚手架。

本 Skill 中“站点”和“看板”含义相同，均指完整的 AppHub 应用项目；正文统一优先使用“看板”。“新建”继续使用模板克隆流程；“迁移”专指源码复制迁移流程，不复制模板、不执行完整重构、不在源目录修改业务源码。迁移目标必须是与源目录隔离的新目录，迁移后的源码尽可能保持原样，仅在目标副本建立本地迁移状态和最小 AppHub 适配层。

## Git 基础门禁

调用本 Skill 后第一步执行 `opscli app ensure-git --check --json`，在读取、创建或修改业务项目之前确认 Git 路径、版本、系统和原生架构。Git 正常时静默继续。

- 纯规范咨询、方案讨论和不访问本地项目的任务只检测，不安装软件或申请权限。
- 新建、源码复制迁移、模板克隆、仓库初始化、Git 状态或历史读取、提交和推送任务在 `ready=false` 时读取 [Git 环境规范](references/git-environment-standard.md)，执行 `opscli app ensure-git --install --json`。
- `elevation_required` 时由当前宿主申请权限后重试；`user_confirmation_required` 时等待用户完成系统安装界面后重新检测。不得由脚本绕过 UAC、Apple 系统许可或宿主审批。
- Git 门禁未通过时停止，不创建目录、AppHub 应用或 binding，不修改业务源码。

## 规范归属与读取

- 具体应用以后端实现为事实源：目标项目的 `backend/CLAUDE.md`、`docs/apphub-contract.md`、生成的 OpenAPI 和实际路由共同定义前后端合同。前端不得另行定义协议。
- 目录、依赖、命令和辅助函数以目标项目实际代码为准。发现 Skill、项目文档与代码冲突时列出证据和影响，不静默覆盖配置或用兼容分支掩盖漂移。
- 项目可补充业务约定；通用规则只在 Skill 维护，平台运行合同只在项目合同维护，避免多份文档重复。

| 本轮任务                                   | 读取                                                                                     |
| ------------------------------------------ | ---------------------------------------------------------------------------------------- |
| 前端页面、组件、样式或状态                 | [前端规范](references/frontend-standard.md)                                              |
| 修改前端请求、错误处理或前后端共享类型     | [前端规范](references/frontend-standard.md)、[后端红线](references/backend-redlines.md)  |
| 修改 FastAPI API、服务、任务或配置         | [后端红线](references/backend-redlines.md)                                               |
| SQLite 模型、事务、迁移或备份              | [SQLite 规范](references/sqlite-standard.md)                                             |
| 后端调用 opscli SDK 或 REST                | [opscli 接入规范](references/opscli-integration-standard.md)                             |
| 页面需要真实业务数据                       | [数据访问规范](references/data-access-standard.md)，按其要求使用 `$ops-app-data-builder` |
| Git 检测、安装、权限申请或环境排错         | [Git 环境规范](references/git-environment-standard.md)                                   |
| 源码复制迁移或迁移后补齐运行规范           | [迁移规范](references/migration-standard.md)、[迁移验证合同](references/migration-validation-contract.md) |
| 创建应用、绑定仓库、提交源码或检查交付条件 | [源码交付规范](references/deployment-standard.md)                                        |

首次接手或相关文件变化时，读取项目 `AGENTS.md`、`README.md` 和 `docs/apphub-contract.md`；进入子目录时读取适用的项目规则。后端改动与接口变化再核对 `backend/CLAUDE.md`、受影响路由、Pydantic Schema 和 OpenAPI；纯样式改动不额外读取后端全文。普通开发不读取 `assets/backend/` 中的全文规范。

## 任务分流

- **新建看板**：目标目录不存在或为空，按“新项目”流程完成模板拉取、Git 脱离、应用创建和业务仓库初始化，之后再开发业务。
- **已有合规模板看板开发**：项目已满足当前模板合同，直接在现有项目开发，不重复拉取模板、创建应用或初始化仓库。
- **源码复制迁移**：用户表达迁移、搬迁或复制已有项目意图时，必须读取 [迁移规范](references/migration-standard.md)，使用独立目标目录执行源码复制迁移；不得自动切换到新建模板流程，也不得在源目录或目标目录执行完整重构。

### 源码复制迁移门禁

1. 明确源项目目录和迁移目标根目录，并从源项目真实文档、包脚本和启动入口记录本地运行基线、可复用依赖环境与风险触发项；包内存在多个入口时以 README、DEPLOY 和入口脚本确定真实业务入口，已有编排器时复用编排器；源目录只读。执行 `migrate start` 前询问创建人选择持久化业务数据保存方式。用户可见选项不显示 Y/N，不在选项中写具体处理措施；选择后按 [隔离改选与项目处理指引](references/isolation-reselection.md) 盘点源项目和目标副本的数据及页面依赖，按用户隔离时确认每位成员的数据来源和无数据页面，按站点隔离时核对实际共享范围及个人数据；无法从代码判断的归属继续向用户确认，在迁移目标副本中完善并验证相关功能，不能把选定策略视为迁移改造完成。点击“跳过”视为 N；关闭、取消或问询失败时暂停迁移：

   > 问题：迁移后的看板「{站点名}」的持久化业务数据采用哪种保存方式？
   >
   > 按用户隔离：业务记录、快照和加工结果按访问者分别保存和读取。（风险提醒：原项目的业务 JSON 和快照不会自动生成其他成员的专属数据；其他人员访问站点时，依赖这些数据的页面可能空白或报错；公开文件不会自动隔离。后续需站点创建人在Codex中结合项目实际需求，持续完善优化相关功能。）
   >
   > 按站点隔离：有当前站点访问权限的成员共享站点明确设为共享的业务记录、导入 JSON 中的数据，以及创建人按自身 OPS 权限保存的快照和加工结果；个人输入和查询历史仍私有。【推荐】

2. 执行 `opscli app migrate start --source "<source-project>" [--target-root "<target-root>"] --persistent-data-isolation "<Y|N>" --json`，内部按用户隔离映射 Y、按站点隔离及跳过映射 N；命令复制源码、保存选择与迁移标识、建立最小适配层，恢复时沿用已保存选择。只有启动与适配证据明确时才继续普通 AppHub create 和 Git init。
3. 通过 `opscli app migrate status --target "<target-project>" --json` 查看状态；通过 `opscli app migrate verify --target "<target-project>" --json` 验证源目录未变更、目标隔离、复制/启动/适配清单、`app.yaml` 身份、Git 和 binding。按用户隔离时读取返回的 `user_isolation_guidance`，结合项目真实代码逐项处理；`manual_required` 或 `delivery_ready=false` 不是自动结束本轮迁移的理由，继续在原目标目录修复并复验，不重新执行 `migrate start`。读取 `follow_up` 作为最终回复的可选操作依据，不能凭 `delivery_ready=true` 自行宣称可推送。若状态返回 `legacy_data_choices`，按返回的 `legacy_data_question` 只给创建人“仅创建人继承”和“全部不继承”两项；不要添加“指定成员”或“所有成员继承”选项。用户通过自由输入提出特殊分配时另行核对数据与权限，不默认要求邮箱。取得选择后执行 `opscli app migrate select-legacy-data --target "<target-project>" --disposition "<creator_only|none>" --json`；跳过或关闭问询不推断归属，旧数据归属待确认时不得推送。
4. 按 [迁移验证合同](references/migration-validation-contract.md) 执行 `migration_integrity`、`dual_runtime`、`release_gate` 三项合同。`dual_runtime` 默认仅执行原本地入口和 AppHub 薄适配入口两个轻量冒烟；只有修改业务/API 语义、公共路径、SPA/WebSocket、存储、后台任务、进程模型或业务执行链路时，才启用 `--require-parity` 定向检查业务一致性。缺少发布资产时不得进入 push。
5. 验证阶段优先复用已有 `.venv`、`node_modules`、pnpm store 和构建缓存；锁文件与依赖声明未变化时不重装依赖，生产构建同一轮最多一次，相同命令复用结果，默认不跑完整 E2E。任一合同失败时只修改目标副本并定向复验，直到 `release_ready=true`；已确认归属的按用户隔离读写改造属于迁移任务，继续实现和验证。需要业务重写、删除数据、改变用户已确认的权限边界或遇到外部阻塞时才暂停并说明具体决策点。
6. 前后端启动方式变更或未识别时执行 `opscli app migrate scan-startup --target "<target-project>" --json`；人工补齐后执行 `opscli app migrate resume --target "<target-project>" --json`，不得手工伪造状态。
7. 发现旧的模板重构迁移状态时，先执行 `opscli app migrate convert-legacy --target "<target-project>" --json`，命令只备份并转换状态，不修改业务源码。
8. 用户已在本轮授权 `push_on_success` 且最终文件范围未变化时，`release_ready=true` 后执行 `opscli app push --wait --json`；未授权时停在验证通过状态。按本次提交 SHA 等待发布结果。
9. 上述入口识别、启动模式、清单、验证器和 push 前指纹门禁只适用于 `origin_type=migration_copy`；普通新建项目继续使用原有模板克隆、`app create/init/push` 逻辑，不扫描业务入口，不生成也不读取迁移验证清单。

迁移评估记录使用中文：迁移服务会在状态中返回 `assessment_path`，并在该路径生成中文 `MIGRATION_ASSESSMENT.md`；同名源文件存在时使用带迁移 ID 的独立文件，保留源文件。Codex 在此基础上补充项目级证据，不创建另一份英文评估。所有迁移说明，包括 `MIGRATION_ASSESSMENT.md`、`docs/ops-app/assessment.md` 和 `docs/ops-app/migration-notes.md`，标题、表头、正文、结论、风险和后续操作均用中文；命令、字段、路径及错误码保留原文。已有人为修改时 CLI 不覆盖文档，Codex 需根据 `assessment_needs_update` 核对并更新。将内部诊断与用户需决策的事项分开记录。缺 Docker、本轮未做线上刷新或运行数据尚未导入等事实，应由 Codex 继续核查其影响；确实会使页面不可用的数据缺口必须处理或明确说明创建人需要决定什么。
### AppHub 真实取数交付门禁

页面需要 OPS、Keepa 或 SellerSprite 数据时，必须委托 `$ops-app-data-builder` 完成“需求识别 → 正式查询尝试 → 合同固化 → 业务 API/页面接入”的闭环。业务范围已经足够明确时，不得因为用户没有提供 dataset、field、scenario 或轮询参数而停止；这些技术细节由对应查询 Skill 验证并回填。

- 没有真实查询尝试的产品只能保持 `candidate`，不得直接交付 `blocked` 页面或固定返回 `blocked` 的 API。
- 查询成功但零行属于合同已验证，页面显示“暂无数据”，不显示“待接入”或“尚未完成在线验证”。
- 认证外的临时服务异常、超时和上游不可用属于 `degraded`；按 `ops-feedback` 规则处理后继续其他模块，不把临时故障解释成正式能力缺失。
- 只有正式能力不支持、权限缺失、业务口径无法确认或运行时硬前置缺失才允许 `blocked`，并必须提供结构化阻塞证据。
- 交付前检查项目的 `docs/ops-app/data-contracts.json`，运行 `ops-app-data-builder` 提供的 `scripts/validate_data_contracts.py <contract-file> --mode delivery --project-root <project-directory>`；校验失败时不能把项目报告为真实取数完成。
- 合同 `verified` 只表示上游数据集、字段、参数和响应已确认；项目还必须记录 `implementation_status=verified`，并提供后端 API、service、Pydantic Schema、前端消费者、测试和 OpenAPI 工件。`contract_verified_only`、`layout_only`、`not_started`、`in_progress` 都不是交付完成。
- 一个数据产品合同验证成功后继续处理全部未阻塞动态项，不得停在首个成功产品；局部 `degraded`、`blocked` 或 `deferred_attachment` 只影响对应项，但会使整体 `delivery_ready=false`。
- 页面仅展示业务可理解的失败提示；“合同未验证”“字段尚未补齐”等内部诊断保留在 data-spec、合同凭证、日志和交付报告。

旧看板目录和目标看板目录不得混用。目录身份、模板合同或迁移目标无法确认时先停止，不猜测、不覆盖。

## 新项目

1. 确认 Git 基础门禁已通过，再确认应用展示名称和目标目录不存在或为空。创建前询问创建人选择持久化业务数据的保存方式。用户可见的问题和选项不显示 Y/N，也不添加共同说明；选项名称后直接附对应说明，按站点隔离的说明末尾保留“【推荐】”。内部按用户隔离映射为 Y，按站点隔离映射为 N；点击“跳过”时视为选择 N，不因“跳过”额外提示默认策略。关闭提问、取消或工具失败不视为“跳过”，未取得选择或跳过结果时暂停建站：

   > 问题：看板「{站点名}」的持久化业务数据采用哪种保存方式？
   >
   > 按用户隔离：业务记录、快照和加工结果按访问者分别保存和读取。
   >
   > 按站点隔离：有当前站点访问权限的成员共享这些数据，可能看到创建人基于自身 OPS 权限保存的结果；个人输入和查询历史等仍私有。【推荐】

2. 使用 `opscli` 正式命令克隆模板；Git 检测、模板 clone 和模板根 `.git` 清理均由 `opscli` 自身运行时完成：

   ```bash
   opscli app clone-template "<project-directory>" --json
   ```

   命令直接 clone 到目标目录，成功后立即删除项目根目录 `.git` 并验证其不存在；保留 `.gitignore` 和原有项目说明，不使用临时目录。任一步失败都停止，禁止手动跳过清理继续开发。

3. 模板准备成功后立即创建 AppHub 应用并写入本地 binding。按上述内部映射显式传入 Y 或 N，不得省略该参数：

   ```bash
   opscli app create "<app-name>" --path "<project-directory>" --persistent-data-isolation "<Y|N>" --json
   ```

4. `create` 成功后立即初始化全新 Git 仓库并绑定业务仓库：

   ```bash
   opscli app init "<project-directory>" --json
   ```

5. 核对独立 Git 根、`master` 分支和 `origin`，确认 `origin` 不指向统一模板仓库；首次绑定目标远端必须已有 `git-bind-preflight` 成功证据，正常后续 push 不重复执行空仓库预检。确认 `.opscli/app.json.app_id == app.yaml.app_id`，并按部署规范检查 binding。
6. 开发前读取目标项目的规则与本轮参考文件，再实现业务需求。

普通新建不生成迁移评估文件；若业务开发需要新增评估或项目说明，面向创建人的标题、表头、正文和结论均用中文，技术标识保留原文。

clone 并脱离模板 Git 元数据、`create` 和 `init` 是开始开发前连续执行的必需步骤。`create/init` 不负责获取模板。任何一步失败都停止后续开发，业务代码不得推回模板仓库。不得运行项目生成器、手写替代脚手架，或从 Skill 复制应用代码与发布资产。

## 数据隔离改选

用户在新建、迁移进行中或完成后要求改选时，读取 [隔离改选与项目处理指引](references/isolation-reselection.md)。按当前项目的真实创建与发布状态展示目标选项的括号风险提醒；选定后继续盘点并处理具体项目的代码、数据和配置。已登记应用不能通过重复 `app create` 或修改本地标记原地换策略。

## 已有看板与项目约定

应用唯一身份是严格匹配 `^[0-9A-Za-z]{5}$`、区分大小写的 `app_id`。只接受 schema v4 的 `.opscli/app.json`；v1、v2、v3、`site_name/site_id/created_by` 旧字段、非法 ID 或缺失环境标识时立即停止，不迁移、不备份替换。仅在目录完全没有 binding 时，核对平台应用 ID 后执行 `opscli app init "<project-directory>" --app-id "<app_id>" --json`。`--app` 仅核对 slug，不能查询、选择、恢复或创建应用。

创建超时或失败后立即停止创建流程，报告错误码、`request_id` 和核对方式。AppHub 可能已登记应用；同一账号和 slug 的再次 POST 可能产生新的 `app_id`，不得依据服务端或客户端“幂等重试”提示自行重跑 `create`、`migrate resume`，也不得换目录重跑 `migrate start`。先在 AppHub 核对是否已有 `app_id`；已有应用优先用明确 ID 恢复。只有用户在新的指令中明确要求重试，且原目标目录存在未完成创建记录时，才在原目录以原 Y/N 选择执行一次 `opscli app create <name> --path <project> --persistent-data-isolation <Y|N> --retry-create`，或 `opscli app migrate resume --target <project> --retry-create`；不能自行加上此参数，也不能因为一次人工重试失败就继续自动重试。创建意图 UUID 只在本地用于防重复，不作为 `Idempotency-Key` 发送。真实 `app_id` 同时写入 `app.yaml` 和本地 binding；仓库地址只使用平台返回的 `repo_url`。

用户在结果不明后要求改选时，列表暂时查不到应用不等于平台确认未创建。只有取得平台明确的未登记结论，才在原目录执行 `opscli app abandon-create <name> --path <project> --confirmed-not-created --json` 归档本地意图；迁移目标随后执行 `opscli app migrate select-isolation --target <project> --persistent-data-isolation <Y|N> --json`，再 `migrate resume`。若平台已有应用，按其 app_id 恢复后走独立候选站点流程；未查明结果时保留创建保护。

Git 凭据由 `app init` 和 `app push` 自动恢复：现有凭据探测成功时直接复用；明确属于认证失败时，平台未绑定凭据则首次签发，平台已绑定凭据则自动请求服务端轮换。非认证类 Git 失败不得触发凭据刷新，用户无需操作或理解轮换参数。

业务项目绑定自己的远端后，不能只根据 remote 判断模板身份。根目录应有 `app.yaml`、`AGENTS.md`、`docs/apphub-contract.md`、`frontend/`、`backend/app.py` 和 `backend/CLAUDE.md`，运行入口与项目合同一致。合同缺失时读取迁移规范，不在旧看板目录重新初始化、继续扩建旧框架或批量覆盖。

无论新项目还是已绑定项目，都沿用实际项目规则：

- Skill 的安装和调用入口由模板项目维护，本 Skill 不注入项目规则或宿主钩子。
- `AGENTS.md` 保持简短，只放项目约束和规范入口；保留原有业务说明与其他工具规则。开发命令继续维护在 `README.md`，不为普通需求强制生成另一套 `project-spec/development/deployment` 文档。
- 只有新增长期有效的业务约定、维护限制或验证方式时，才更新对应项目文档，并引用实际源码或测试。数据层需要的 `docs/ops-app/data-spec.md` 等文档仍按数据访问规范维护。
- 迁移项目缺少后端规范时，可按迁移规范从 `assets/backend/` 补齐；这些资产只有规范，不含构建或发布脚手架。

## 开发纪律

- 动手前查现有实现和调用方。较大改动简要说明目标、涉及模块及可观察的验收结果；小改动直接处理，不强制任务目录、PRD、多 Agent 或重复确认。
- 技术事实从代码、测试和配置查证；只向用户确认项目无法回答的业务口径、范围或验收行为。不让非开发用户选择实现框架。
- 优先复用项目已有能力和依赖。仅实现当前需求；不提前设计插件系统、万能组件、配置驱动框架或未使用的扩展点。
- 同一业务概念需要一起变化时再抽取公共能力；外观相似或字面量相同不构成抽象理由。文件按职责拆分，不追求最少文件或固定行数。
- 只修改当前需求相关代码，保留用户已有修改；清理本次产生的无用代码，不顺手格式化或重构无关模块。简短注释说明业务规则与特殊处理的原因。
- 改公共组件、请求函数或状态字段时搜索全部调用方，检查影响；修复行为实际所属位置，避免调用处层层补丁。不得用前端兼容分支掩盖后端合同漂移。
- 页面涉及真实数据时按数据规范交给数据 Skill；本 Skill 不选择或猜测数据集、字段、聚合、筛选、第三方场景或运行时签名。前端不得直连 OPS、opscli REST、Keepa 或 SellerSprite。
- 不读取、输出或提交真实密钥、本地运行数据库和业务数据文件。已初始化的空白模板库按项目合同保留。
- 执行沿用用户已明确授权的范围和宿主权限。范围内的检查、修复不重复求确认；提交、推送、部署和真实数据写入须有相应授权，加载本 Skill 不授予这些权限。

- 无论新项目还是已绑定项目，开发前都先读取目标项目的 `AGENTS.md`、`backend/CLAUDE.md`、`docs/apphub-contract.md` 和 `README.md`。
- 修改前端、后端、SQLite 或 opscli 接入时读取对应规范，只执行与当前改动相关的条款。
- 前端请求或共享类型变化时，先确认后端路由、Schema 和 OpenAPI，再改前端；不得用前端兼容分支掩盖后端合同漂移。
- 页面需要真实业务数据时必须读取取数规范并使用 `$ops-app-data-builder`；不选择或猜测数据集、字段、聚合、筛选、第三方场景、凭证、SDK 签名或运行时入口。
- 本 Skill 所称看板是 AppHub 应用项目。只有当前会话同时提供 `dashboard_session_get_context` 和 `dashboard-tools.v2`、页面上下文返回运营系统中的真实平台仪表盘配置对象且用户目标是直接编辑该对象时，才使用 Dashboard 专用 Skill；URL、路由名、页面标题或“Dashboard/看板”字样不能作为判断依据。AppHub 仓库中的看板源码仍按本 Skill 和真实数据流程处理。
- 前端不得直连 OPS、opscli REST、Keepa 或 SellerSprite；所有线上取数都经过当前站点 FastAPI `/api`。
- 只修改当前业务需要的代码，保留用户已有修改和模板基础能力。
- 不读取、输出或提交真实密钥、本地数据库和业务数据文件。
- 用户未授权时，不安装依赖、启动服务、执行数据库写入、提交、推送或部署。
- 源码复制迁移开始前按迁移规范确认源/目标目录、迁移标识、复制清单、启动扫描和预计元数据变更；不建立模板重构覆盖矩阵。
- 涉及真实数据时记录数据用途、现有数据源、调用路径、前端直连或凭证风险，以及第三方原始数据、异步任务和用户私有加工结果的分层情况。
## 验证与源码交付

## 本地开发预览

- 用户明确提出“本地启动当前项目”“本地预览”“启动开发环境”或“边改边看”等请求时，视为已授权启动本地服务，统一调用 `opscli app dev <project-root>`。
- 迁移状态提示 `启动当前项目` 时也视为上述本地启动请求；仅在 `follow_up` 包含该操作时对创建人展示。启动后继续用 `dev-status` 核对项目归属与实际 URL。
- 不得绕过 `opscli app dev` 直接调用 `uvicorn`、`npm run dev` 或 `pnpm dev`；模板项目由该命令生成和校验 `.env`、准备依赖、启动后端 reload 与前端 Vite 热更新，并在失败时阻止服务继续启动。
- 源码复制迁移项目按迁移清单分流：已有 FastAPI 迁移流程保持不变；无 backend 的 Node 单服务项目复用已记录的 dev 脚本、包管理器和工作目录，不要求补造 backend/frontend、拉取模板或创建 Python 环境。已有 node_modules 时不重装，不执行生产 build；不支持或已漂移的入口按错误提示重新扫描，不擅自改写清单或业务源码。
- 默认启动由命令从后端 `8035`、前端 `5173` 起自动选择空闲端口；不得为释放默认端口而停止、重启或干扰其他项目，也不得在命令正常工作时手动猜测端口。用户显式指定端口时遵循命令的严格校验结果。
- Node 单服务默认从 `5173` 起选择空闲端口，只报告一个实际访问地址；`--frontend-port` 和 `--backend-port` 是该服务端口的别名，同时指定时必须一致。单服务状态使用 schema 2，`frontend_url` 与 `app_url` 相同、`backend_url=null`；模板及已有 FastAPI 迁移状态继续兼容 schema 1。
- 启动成功后向用户报告命令实际输出的前后端 URL，不得仍按默认端口回复。
- 启动器输出 URL 后，必须另行执行 `opscli app dev-status <project-root> --json` 验证归属；只有 `success=true`、`running=true`、`identity_verified=true` 且 `project_root` 与当前项目解析后的绝对路径一致时，才能报告“当前项目正在运行”。
- 单独请求健康检查得到 HTTP 200、发现端口可连接、看到浏览器已有页面或复用旧标签页，都不能证明服务属于当前项目；不得据此把其他项目或后来复用同一端口的进程认领为当前项目。
- `opscli app dev` 所在命令会话退出、失败或被宿主回收后，必须重新执行 `dev-status`；结果不是 `running` 时明确报告服务已停止，不得继续声称“保持运行”。浏览器只打开 `dev-status` 返回的 `frontend_url`。
- 开发模式使用 Vite 按需编译和热更新，不要求先执行生产版前端构建；一次构建后启动仍使用项目已有的 `scripts/start.ps1` 或 `scripts/start.sh`。
- `opscli app dev` 是纯本地编排命令，不创建、修改或推送 AppHub 应用，不改变 `app.yaml`、Dockerfile、Nixpacks 或生产端口合同。

- 完成后检查实际 diff，包括新增文件和已有暂存改动，确认没有无关重构、重复基础设施、调试残留或通过关闭规则绕过检查。
- 真实 OPS 数据交付还必须确认正式查询使用在线验证后的精确 `dataset_alias`、`table_id` 和 `field_name`，不存在关键词打分、`includes`、子串搜索、`global_alias` 查询回退或最相近字段替换；相似字段、字段缺失和 metadata 漂移测试已经覆盖。
- 按改动运行相关行为测试；Bug 修复应有能复现问题的验证。文案、间距等低风险改动不机械新增测试。已有无关失败要说明，不删测试以换取通过。
- 源码交付前按部署规范执行前端测试、生产构建及项目合同要求的检查；命令取实际项目，不能编造尚不存在的 `lint/typecheck`。
- 页面主流程、布局、真实联调、平台环境分别需要对应证据；构建通过不能代替浏览器或线上验收。
- 提交前重新读取部署规范，确认本次完整文件范围、binding 与目标仓库。用户明确授权后执行 `opscli app push "<project-directory>" --message "<summary>" --wait --json`；不绕过它直接 Push，不创建第二条 release。
- push 成功只表示源码到达远端。线上构建、发布、健康状态和回滚由 AppHub 处理，没有平台证据时不得报告已部署。
- `pushed=true` 后先提示正在等待本次提交的发布结果；每 15 秒的同阶段查询不逐条向对话发消息。只有本次 SHA 为当前线上 healthy 版本时，最终回复使用 `预览地址：[完整 entry_url](完整 entry_url)`，链接文字和目标均为完整 URL。
- 本次发布失败时给出错误码、简短摘要和 SHA，并分别返回可点击的“查看完整构建日志”和“查看发布诊断”文件链接。只链接结果中实际存在的 `build_log_attachment`、`diagnosis_attachment` 绝对路径；部署前未生成构建日志，或任一附件不可用时明确说明，不伪造链接。超时不判失败，提示用户在运营系统“应用 → 我的应用管理”查看，或运行 `opscli app deployment wait <project-root> --commit <sha> --json` 再等 20 分钟。
- 查询错误、被后续提交覆盖或本次 healthy 但已非当前版本时，说明实际状态和 SHA；不返回可能指向其他版本的应用链接。
- `opscli app push` 返回 `pushed=false` 时，说明远端源码已是最新版本；按命令结果说明无需重复推送，不使用上述成功提示。

## 错误与输出

模板克隆或 Git 清理失败时保留原始错误并停止新建流程；合同无法核实时保留已验证部分，不伪造实现。源码复制迁移无法完成复制、身份、启动或 Git 门禁时保留源目录只读，报告失败状态，不改写业务源码。

`opscli` CLI 或相关 MCP 工具的同一报错指纹在本会话出现第 3 次时，按 `ops-feedback` 规范提交结构化反馈并返回 `feedback_uuid`；预期认证状态、用户取消和已反馈的重复错误除外。

先判断用户意图是新建、已有项目开发还是源码复制迁移。源码复制迁移时读取唯一的迁移规范，在独立目标目录复制源码并最小适配；源目录保持只读，不自动重构业务源码。

## 提交与部署

首次源码交付或后续推送时读取部署规范。Skill 负责配置校验、当前 opscli 命令边界和提交前检查；源码推送后的构建、自动 release、健康状态和回滚由线上 AppHub 处理。Skill 不绕过 `opscli app push` 直接 Push，也不调用 release 创建接口生成第二条 release。

发布态固定为一个 FastAPI 进程托管 Vite 构建产物、API 和健康检查：

```text
frontend/
backend/
migrations/
tests/
docs/ops-app/
app.yaml
requirements.txt
nixpacks.toml
Dockerfile
.dockerignore
.gitignore
```

只创建实际使用的目录和功能。全新 opscli app 必须在模板项目上改造，不自行初始化空项目或生成第二套脚手架；已有项目按支持结论补齐必要结构。任何项目都不得生成虚假业务接口、业务表或示例生产数据。

生成或更新：

- `docs/ops-app/project-spec.md`：当前技术栈、目录、命令、路由、接口、数据和约束。
- 有真实数据需求时生成 `docs/ops-app/data-spec.md`：数据产品、真实合同、执行模式、站点 API、加工、SQLite、安全、测试和阻塞项。
- 第一阶段不增加运行时数据 YAML，避免形成第二套配置权威源。
- `docs/ops-app/development.md`：本地开发、环境变量和联调方式。
- `docs/ops-app/deployment.md`：构建、持久化、发布检查和回滚说明。
- 根目录 `AGENTS.md`：只写简短受管区块，引用上述规范；已有文件时保留其他内容。

保留现有前端包管理器及唯一锁文件。依赖安装、服务启动、数据库迁移和发布仍遵守当前宿主的授权要求。

### 5. 唯一发布声明

根目录 `app.yaml` 是应用发布声明的唯一来源。模板中的 `app_id/title` 是示例身份；执行 `opscli app create` 后，以 AppHub 返回的真实 `app_id` 和创建时确认的展示名称回填 `app.yaml.app_id/title`。顶层 `name` 已废弃，不得补回；slug 只存在于 AppHub 与 `.opscli/app.json`。其他运行时、入口、服务、数据集和可见范围字段按项目实际需求维护；保持：

```yaml
apiVersion: apps.aukeys/v1
app_id: Ab123
title: 示例应用
database:
  kind: sqlite
  path: /data/app.db
```

禁止在应用代码、环境文件、构建文件或前端配置中重复维护平台身份、公开前缀或发布地址。`app.yaml` 必须位于独立 Git 仓库根目录，发布分支必须为 `master`；模板源目录嵌套在另一个仓库中时先迁出并初始化独立仓库。

首次源码交付前确认根目录存在 schema v4 的 `.opscli/app.json`，binding 和 `app.yaml` 中的 `app_id` 均严格匹配 `^[0-9A-Za-z]{5}$`、大小写完全一致，`default_branch` 固定为 `master`，且 `app.yaml` 不含顶层 `name`。slug、仓库、Owner 和 Git 信息只保留在本地 binding；`.gitignore` 必须忽略 `.opscli/`。

新建或标准模板项目缺少以下根级资产时报告模板问题，不静默复制另一套基线；源码复制迁移不因该模板资产清单改写原业务源码：

- `assets/nixpacks.toml` → `nixpacks.toml`
- `assets/Dockerfile` → `Dockerfile`
- `assets/requirements.txt` → `requirements.txt`
- `assets/.dockerignore` → `.dockerignore`

### 6. 运行合同

当前路由合同为 `root-v1`。浏览器公开前缀由平台在鉴权后移除，应用只接收根路径请求。以下 FastAPI、Vite 和 SQLite 约定属于普通新建及标准模板项目；源码复制迁移只继承平台通用合同，不因这些模板约定强制改造成 FastAPI 或前后端标准目录：

- Vite 固定 `base: './'`，路由、静态资源、Axios 和 WebSocket 使用相对 URL。
- FastAPI 先注册 `/__apphub_healthz`、`/api/*` 和 WebSocket，再挂载静态资源，SPA fallback 最后注册。
- FastAPI 不读取公开前缀，不设置框架子路径参数。
- Vite `dist` 由同一个 FastAPI 进程托管，不启动第二个生产 Web 进程。
- SQLite 只读取 `SQLITE_PATH`；模板库为 `data/app.db`，本地运行库为已忽略的 `.data/app.db`，容器运行库为 `/data/app.db`。平台只把命名卷挂到 `/data`，不注入数据库路径变量。

### 7. 构建与源码交付

普通新建及标准模板项目继续沿用现有 Nixpacks、FastAPI 和目录约定，不改变既有创建、开发与 push 行为：

- `nixpacks.toml` 分别在 `install` 与 `python:install` 使用 `...` 保留 Node/Python provider 计划；平台 SDK 导入门禁追加到 `python:install`，Vite 构建显式依赖两个安装阶段，并以平台同款命令启动 FastAPI。
- 根目录 `requirements.txt` 中普通第三方依赖使用 `==` 精确锁定；平台 SDK 使用真实包 `aukeys-opscli>=0.0.129`，并在构建阶段验证 `import opscli.app`。若索引中尚无兼容正式版本，停止源码交付并联系 IT，不得用本地同名包绕过。
- 禁止创建本地 `opscli/` 包、同名模块或路径依赖来绕过真实包安装。
- 对普通新建及标准模板项目，`Dockerfile` 继续用于本地、CI 和可复现构建，不改变其既有 Nixpacks 合同。
- 启动命令为 `uvicorn backend.app:app --host 0.0.0.0 --port 8000`，数据库初始化和迁移遵循项目合同与 AppHub 运行时能力，不调用已废弃的项目侧部署命令。
- 平台健康检查固定为 `/__apphub_healthz`，必须快速返回 200，且不依赖业务查询。

源码复制迁移使用薄适配合同：AppHub 生产构建由根目录 `Dockerfile` 定义，迁移门禁只校验当前 AppHub 实际要求的 `app.yaml`、Docker 启动命令、端口 8000、`/__apphub_healthz`、忽略规则及按需的 `compose.apphub.yaml`。迁移项目不强制提供 Nixpacks、FastAPI、`backend/app.py`、`frontend/package.json` 或 `backend.app:app`；只要仓库证据能确定一个可用于生产的运行时即可继续，无法可靠识别时进入人工适配，不自动猜测。

普通新建及标准模板项目源码交付前必须确认：

- `app.yaml` 能通过当前 schema，入口文件存在，Git 根独立且当前分支为 `master`。
- `requirements.txt` 的普通依赖全部精确锁定，真实 `aukeys-opscli` 通过兼容模块导入检查。
- 前端合同检查、前端测试和生产构建、后端测试、健康检查通过。
- 已运行 `scripts/validate_frontend_contracts.py <project-root>`，前端不存在字符串组件模板、`Vue.compile` 或从 `vue` 导入运行时 `compile`。
- Nixpacks 与 Dockerfile 的构建产物、启动模块、端口和健康路径一致。
- 构建产物使用相对 URL，根路径页面、静态资源、SPA 刷新、API 和 WebSocket 可用。
- `.data/` 和 SQLite 文件不进入源码或构建产物。
- 根目录 `.gitignore` 忽略 `.opscli/`，`.opscli/app.json` 未被跟踪或暂存；`app.yaml` 必须保留在源码中。
- 根目录 `.dockerignore` 排除依赖目录、构建缓存、本地数据库、环境文件和密钥，同时保留 `app.yaml`、锁文件、源码和必要构建资产。
- Dockerfile 使用精确 `COPY` 分层和 BuildKit 缓存；禁止无边界 `COPY . .`，但必须复制依赖清单、锁文件、源码和必要配置。
- 后端依赖统一使用 `uv`、`pyproject.toml`、`uv.lock`；项目不得自行派生 AppHub 公开路径、Compose service 名或线上镜像名。
- 模板项目开发只要求 Node.js 主版本大于 22；补丁版本 engine 警告允许记录到评估文档，不作为构建或测试的阻断条件。
- 前后端构建、测试和健康检查通过。
- 构建产物引用部署前缀，本地开发仍使用根路径。
- SPA 嵌套路由刷新、API 访问和容器重启后的数据持久化通过。
- 前端只调用当前站点 `/api`，没有直连 OPS、opscli REST、Keepa 或 SellerSprite。
- `VITE_*`、源码、构建产物、日志和 SQLite 中没有 API Key、JWT、Cookie 或完整鉴权头。
- OPS viewer 运行时使用 `OPSCLI_MCP_REST_API_BASE_URL` 对应的 opscli-mcp REST 接口：查询固定为 `POST /api/v1/query/simple`，元数据固定为 `GET /api/v1/query/metadata`；不得生成 `/v1/data-metrics/viewer/*` 或让前端直连该服务。
- OPS 使用实际项目中经过批准的应用运行时身份适配器，未隔离的 viewer 数据没有写入共享 SQLite。
- Keepa 页面运行时只使用正式 `POST /api/v1/keepa/run`，请求级 `ThirdPartyApiClient` 复用模板 `get_query_credentials()` 解析出的 `viewer/session/local` 身份。
- SellerSprite 使用正式异步 jobs 或 Listing Analysis 接口，按当前 `owner_user_id` 持久化并复用 pending `job_id`，成功 JSON 结果只进入当前用户私有快照。
- OPS、Keepa 和 SellerSprite 只共用 `OPSCLI_MCP_REST_API_BASE_URL`；生产注入 `https://ops.mcp.xenkee.com`，预发布注入 `https://mcp.ops.aukeyit.com`，不得设置默认环境、读取共享 API Key 或旧变量别名。该地址只用于 `/api/v1/*` REST，不用于 `/mcp` 或 `/sse`。
- 第三方调用只从已校验的 `QueryCredentials` 重建允许的 Header，不盲目透传浏览器 Header，不把凭证写入请求体、前端、日志、SQLite 或源码，也不在三种模式间回退。
- `third_party_source_snapshot` 和 `third_party_async_job` 都使用 `UNIQUE(owner_user_id, provider, request_hash)`；XLS/XLSX 和临时下载 URL 不写入 SQLite。
- `docs/ops-app/data-spec.md` 与实际 Pydantic Schema、前端类型、迁移和运行时能力一致。
- 具备浏览器条件时已检查业务模块正文和控制台 Vue warning；生产构建成功不能替代运行时验收。

源码复制迁移的交付检查改读 [迁移规范](references/migration-standard.md) 和 [迁移验证合同](references/migration-validation-contract.md)，不得把本节模板资产清单重新施加到迁移目标。

未获得启动服务许可时，只执行静态检查、测试和构建，不启动容器。

源码交付获得用户确认后，由 Codex 执行 `opscli app push <root> --message <summary> --wait --json`。Git 推送和构建发布分别判断，按前述发布结果样式回复用户。
应用发布、构建排队、版本状态、线上 URL、健康检查和回滚由 AppHub 或其他发布平台负责，本 Skill 不调用或指导调用 `opscli app` 发布命令。
没有线上平台证据时，不得把 push、构建或镜像生成报告成已发布或已部署。

## 错误处理

- 模板克隆或 `.git` 清理验证失败：保留原始错误并停止，不退回旧脚手架，不执行 `create/init`。
- 模板合同冲突：列出证据和影响，不猜测。
- 迁移无法保持业务行为：停止迁移，保留源实现和失败证据。
- `opscli` CLI 或 MCP 工具失败：按 `ops-feedback` 规范立即提交结构化反馈；认证未授权和用户取消除外。
- 数据合同无法验证、OPS 运行时适配器缺失、第三方场景未验证或结果格式不支持目标数据产品：保留已验证部分，在 data-spec 标记阻塞，不伪造调用代码。

## 输出

简要报告修改文件、实际验证、交付状态和阻塞项。迁移任务必须以 `opscli app migrate status` 的 `delivery_ready` 为最终表述依据；`delivery_ready=false` 时明确写“阶段性预览，尚未交付”，并说明已完成什么、Codex 下一步将在原目标目录执行什么、哪些决定确实需要用户提供，不能只输出状态或笼统要求用户“人工补齐”。按用户隔离的 CLI 技术门禁不能代替跨用户业务隔离验收。未执行的测试、构建、浏览器验收或线上部署不得写成通过。

迁移任务最终回复必须在最后一次改动后重新调用 `opscli app migrate status --target "<target-project>" --json` 并读取 `follow_up.actions`。`follow_up.stage=needs_legacy_decision` 时先询问返回的两项旧数据归属选择，不提示推送。收到推送口令后，复核目标文件范围、数据归属与按用户隔离的跨用户业务行为，再执行 `opscli app push --wait --json`；AppHub 自动构建发布，最终按本次 SHA 报告结果。不要将提交、安装 Docker、线上 OPS/Keepa/SellerSprite 刷新或导入数据卷笼统列为创建人必须自行完成的步骤；真实数据阻塞应说明影响和需要的业务决定。

最终回复中，把每个可直接发送的口令单独写成 Markdown 行内代码，不加引号，使其显示为灰底标签；标签只是可复制的提示词，不暗示可以点击。按 `follow_up.actions` 只展示当前可用项，并紧跟一句说明执行后会发生什么。可用时写成“本地预览：回复 `启动当前项目`，启动后返回实际地址供本地预览调试。”以及“线上发布：回复 `推送当前项目`，推送成功后 AppHub 自动构建发布。”待继续时写“回复 `继续完成当前迁移项目`”或“回复 `继续验证当前迁移项目`”。技术字段和门禁细节放在简要状态或评估记录中，不与用户操作口令混排。
