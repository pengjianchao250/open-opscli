"""从源码启动服务端额度后台，不创建 opscli 子命令或 MCP Tool。"""

import argparse
import os
from dataclasses import replace
from getpass import getpass

import uvicorn

from opscli.mcp.quota_mysql import daily_grants_enabled
from opscli.shared.runtime_mysql import load_runtime_mysql_settings
from server.quota_admin.app import create_app
from server.quota_admin.local import enable_local_gateway
from server.quota_admin.repository import Repository


def main() -> None:
    """启动独立 MySQL 后台，正式接入从数据库鉴权，本地模式隐藏输入数据库密码。"""
    parser = argparse.ArgumentParser(description="Quota Admin server")
    parser.add_argument("--local", action="store_true", help="Loopback-only local MySQL test; prompts for password")
    args = parser.parse_args()
    if os.environ.get("OPSCLI_MCP_QUOTA_BACKEND", "mysql").strip().lower() != "mysql":
        raise SystemExit("Quota Admin requires the MySQL quota backend")
    settings = load_runtime_mysql_settings()
    if args.local:
        # 密码不进入命令历史、环境变量或文件；每次本地启动由操作者隐藏输入。
        settings = replace(settings, password=getpass("MySQL password: "))
    if not settings.configured:
        raise SystemExit("Runtime MySQL settings are incomplete")
    repository = Repository(settings, grants_enabled=daily_grants_enabled())
    app = create_app(repository)
    if args.local:
        enable_local_gateway(app)
        print("Local MySQL mode: http://127.0.0.1:" + os.environ.get("QUOTA_ADMIN_PORT", "8790"))
        print("Adjustments on this page write to the configured MySQL database. Ctrl+C to stop.")
    uvicorn.run(
        app, host="127.0.0.1" if args.local else os.environ.get("QUOTA_ADMIN_HOST", "127.0.0.1"),
        port=int(os.environ.get("QUOTA_ADMIN_PORT", "8790")), proxy_headers=not args.local,
        forwarded_allow_ips=os.environ.get("QUOTA_ADMIN_TRUSTED_PROXIES", "127.0.0.1"),
        # 首屏 URL 含凭证，关闭 Uvicorn 原始 URL 访问日志；代理层同样只记录路径。
        access_log=False,
    )


if __name__ == "__main__":
    main()
