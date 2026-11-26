# 源码提交与交付规范

`opscli app` 负责创建应用、初始化 Git、推送源码及按本次提交查询发布结果；线上构建、发布、健康检查和回滚由 AppHub 处理。本文件维护交付检查，具体构建方式、依赖版本和存储配置以项目 `docs/apphub-contract.md` 及实际发布文件为准。

执行仓库初始化、状态核对、提交或推送前，必须先通过 [Git 本地环境规范](git-environment-standard.md) 门禁；Git 未就绪时不得创建或修改 binding、提交记录和远端状态。

## 提交前配置检查

- 使用 OPS viewer、Keepa 或 SellerSprite 时，后端只读取 `OPSCLI_MCP_REST_API_BASE_URL`；生产环境显式注入 `https://ops.mcp.xenkee.com`，预发布环境显式注入 `https://mcp.ops.aukeyit.com`。
- `OPSCLI_MCP_REST_API_BASE_URL` 必须是纯 origin，不含 `/api`、接口路径、查询参数或末尾 `/`；只允许拼接 `/api/v1/*` REST 路径，不得用于 `/mcp`、`/sse`，不得设置代码默认值、按鉴权模式推断环境或拆分 provider 专属变量。
- 第三方数据鉴权来自每个请求已校验的 `QueryCredentials`，部署配置不得注入共享 API Key、JWT、Session、Cookie 或 viewer ticket。
- 独立仓库根存在 `app.yaml`，保持 `apiVersion: apps.aukeys/v1`；`app_id`、标题、数据集和可见范围按真实应用维护，且不得包含已废弃的顶层 `name`。应用清单字段以当前模板和平台 schema 为准，不补回旧版运行时声明。
- 根目录存在 schema v4 的本地 binding `.opscli/app.json`；binding 和 `app.yaml` 中的 `app_id` 均严格匹配 `^[0-9A-Za-z]{5}$`、保留大小写，并满足 `.opscli/app.json.app_id == app.yaml.app_id`，`default_branch` 只能是 `master`。禁止使用 slug、`id`、`site_id`、目录名或旧 `app.yaml.name` 回退身份；slug、仓库、Owner 和 Git 信息只保留在本地 binding。
- `.gitignore` 必须忽略 `.opscli/`，`.opscli/app.json` 不得被 Git 跟踪或暂存；`app.yaml` 留在源码中。
- 使用 SQLite 时保留 `database.kind: sqlite`、`database.path: /data/app.db`。应用只使用 `SQLITE_PATH`；模板库、本地运行库、容器运行库依次为 `data/app.db`、`.data/app.db`、`/data/app.db`。
- 已初始化的空白 `data/app.db` 是必要模板资产，可以进入 Git 和镜像；本地运行库、真实业务数据、SQLite 伴生文件、`.env`、密钥和本地 binding 不得进入 Git 或构建上下文。不得把写入业务数据后的库当空白模板提交。
- 普通新建及标准模板项目保留模板入口 `backend/app.py`、依赖清单、唯一前端锁文件、`Dockerfile`、`nixpacks.toml`、忽略规则和项目实际使用的 `compose.apphub.yaml`；缺少必需资产时报告模板问题，不从 Skill 复制旧配置或生成替代文件。源码复制迁移改按迁移发布门禁检查，不强制补齐这些模板目录和 Nixpacks 资产。

## 构建与运行边界

- 普通新建及标准模板项目保持单应用进程合同：`uvicorn backend.app:app --host 0.0.0.0 --port 8000`，同一应用托管前端构建产物、API 和 `/__apphub_healthz`。健康检查须快速返回 200，不依赖业务取数。源码复制迁移由根目录 Dockerfile 定义生产入口，不强制使用 FastAPI 或该模块路径。
- 前端资源与 API 沿用模板相对地址、hash 路由和 Vite base，不硬编码 AppHub 公开前缀、appId、slug 或部署域名。
- 不重新引入已废弃的 `opscli.app.migrate`、Nginx 双服务或项目侧公开路径拼接。
- 普通业务开发不改平台端口、路由、网络、身份、存储挂载或保留变量。使用 `compose.apphub.yaml` 的项目保留平台校验结构与 `SQLITE_PATH` 注入；本地 `compose.yaml` 不替代平台配置。
- 标准模板的 Node 版本读取 `frontend/package.json` 的 `engines`，包管理器读取 `packageManager`；安装使用已有锁文件。不得通过忽略 engine 错误、删除锁文件或更换包管理器完成构建。迁移项目从自身 manifest 和锁文件读取对应约束，不要求存在 `frontend/package.json`。
- 普通新建及标准模板的依赖安装分工沿用实际模板。当前模板由 `requirements-app.txt` 声明业务依赖，`requirements.txt` 供本地与 Nixpacks 使用；Docker 的 SDK 由基础镜像提供。不要为满足旧文档再生成一套依赖清单或钉死 SDK 版本。迁移项目保留原依赖体系。
- 普通新建及标准模板的 Dockerfile 和 Nixpacks 保持相同应用入口、前端产物、端口与健康路径；源码复制迁移以 Dockerfile 为 AppHub 生产入口，Nixpacks 仅在源项目原本使用时保留。两类项目都应保留精确 COPY 和构建缓存，必要构建资产不能被忽略。

## 交付验证

1. 从 `README.md`、`frontend/package.json` 和项目合同读取实际检查命令，执行前端测试、生产构建及项目要求的后端测试、健康检查；不虚构 lint/typecheck，也不通过删测试或关闭规则绕过失败。
2. 前端主流程验证加载、空数据、失败、提交与结果刷新；路由或资源路径改动还要检查页面刷新和资源加载。涉及 WebSocket 才检查 WebSocket，不为普通页面新增它。
3. 部署或持久化配置变化时补充相应构建、启动、重启持久化验证，遵守已有授权和宿主权限；日常文案改动不反复启动容器。未验证项与无关既有失败必须列明，不能宣称检查全部通过。
4. 使用真实数据的应用再执行 `data-access-standard.md` 的发布检查，确认前端没有直连取数服务或持有凭证；不在本文件重复维护第三方接口清单。
5. 检查 Git 已跟踪、已暂存及未跟踪文件，而不只看普通 diff；确认源码中没有本地运行数据、密钥、依赖目录和构建产物。

源码复制迁移项目还必须执行 [迁移验证合同](migration-validation-contract.md)，并在 push 前确认三项合同全部通过、验证清单未因源码变化而过期。普通新建项目不读取该清单，继续使用本文件既有交付检查。

## 当前 opscli 流程

新项目按主 Skill 从统一模板仓库的 `master` 分支安全 clone、清理模板 Git，随后连续执行 `opscli app create`、`opscli app init`。已有正确绑定的项目不重复初始化。空远端首次初始化允许尚无 `master` 或本地 HEAD。

应用只以 `app_id` 区分；该 ID 固定五位 Base62、大小写敏感。目录完全缺少 binding 时使用 `opscli app init "<project-directory>" --app-id "<app_id>"` 显式恢复，不按 slug 自动选择。v1、v2、v3 或含旧字段的 binding 直接停止，不自动迁移、修复或替换。绑定中的 `apphub_url` 限定控制面环境，环境不匹配时先切回原环境；另一环境使用独立目录。

创建请求发送前将本地操作 UUID、请求摘要和账号/环境摘要保存到 `.opscli/creation.json`，并按环境、账号和 slug 在本机配置目录建立跨目录保护；该 UUID 不作为 AppHub `Idempotency-Key`。502、超时或其他结果不明的失败后保留保护，默认重复运行 `create` 或迁移恢复也不会重发 POST。先核对 `request_id` 和 AppHub 中的应用；只有用户新的明确重试指令才在原目录使用 `--retry-create` 放行一次，人工重试也可能产生另一个 `app_id`。迁移项目使用 `opscli app migrate resume --target <project> --retry-create`，不得换目录重新 `migrate start`。`.opscli/` 中的记录与 binding 一起受忽略规则保护，不进入源码。

结果不明时如需改选，必须先取得平台明确的未登记结论；只有“应用列表未查到”不足以证明未登记。此时在原目录使用 `opscli app abandon-create <name> --path <project> --confirmed-not-created --json` 归档本地创建意图并释放创建保护，再重新选择。已有应用时恢复绑定后从当前源码创建独立候选站点，不在原应用上修改只读隔离标记。

首次绑定目标 `origin` 前必须取得 `GET /api/v1/apps/{app_id}/git-bind-preflight` 的 `{"repository_empty": true}` 成功证据；远端非空由平台返回 409。正常后续 push 不重复执行空仓库预检。Git 凭据探测成功时直接复用；明确属于认证失败时由 `app init` 或 `app push` 自动首次签发或轮换，网络、仓库状态和历史冲突等非认证错误不得触发凭据刷新。

`opscli app push "<project-directory>" --message "<summary>" --wait --json` 会整体暂存、提交并普通推送 `HEAD:master`，然后按本次完整 SHA 等待自动发布；不执行强制推送。`--message` 必填，用于存在修改时创建 commit。

推送前展示：

- 本次完整文件范围，包括既有暂存内容；说明该命令会整体暂存当前项目改动。
- 准确 app_id、origin、binding 对应的业务仓库与目标分支 `master`。
- 已执行检查、未验证项和仍然存在的失败。

用户已明确授权本次源码提交且范围一致时继续执行，不重复询问；范围含未授权的其他改动时停止，不通过删除或隐藏他人改动来凑出可推送状态。

不得把业务代码推回统一模板仓库；origin 与 binding 不一致时停止核对。clone、Git 清理或 create/init 失败时，停止后续开发。

推送结果提示遵循以下合同：

- 返回 `pushed=true` 后，先提示正在等待本次提交的发布结果。每 15 秒查询一次，同阶段查询不逐条刷屏。
- `deployment.status=healthy` 且 `is_current_release=true` 时，返回 `预览地址：[完整 entry_url](完整 entry_url)`，链接文字和目标相同，不放入代码块。
- `deployment.status=failed` 时，返回错误码、简短摘要、SHA，以及指向实际存在的完整 UTF-8 `.log` 文件的 `[查看完整构建日志](<绝对路径>)`。无 deployment 或日志不可用时不伪造附件。
- `unknown_timeout` 不代表构建失败；提示登录运营系统“应用 → 我的应用管理”查看，或执行 `opscli app deployment wait <project-root> --commit <sha> --json` 重新等待最多 20 分钟。
- `query_error`、`superseded` 和 `healthy_not_current` 只报告本次提交的事实与 SHA；不把旧版本仍可访问当成本次成功。
- 返回 `pushed=false` 时，说明远端 `master` 已是最新源码，应说明无需重复推送，不使用成功提示。

## 职责结束边界

- push 成功只表示源码到达远端 `master`；`--wait` 查询本次 SHA 的发布结果，不创建第二条 release。
- `opscli app` 不提供 release 命令；Skill 不绕过 push 另行创建 AppHub release。
- 没有线上平台状态或运行证据时，不得报告“已发布”或“部署成功”；本地构建、镜像或 Compose 验证不能代替平台验收。
- `opscli` CLI 或相关 MCP 工具的同一报错指纹在本会话出现第 3 次时，按 `ops-feedback` 规范提交结构化反馈并返回 `feedback_uuid`；预期认证状态、用户取消和已反馈的重复错误除外。
