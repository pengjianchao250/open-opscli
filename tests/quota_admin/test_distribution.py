"""验证独立后台不会进入 opscli 用户发行包或工具注册表。"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_setup_excludes_server_and_skill_namespaces():
    """检查 setup.py 的实际包发现参数，防止其覆盖 pyproject 的发行范围。"""
    find_packages = pytest.importorskip("setuptools").find_packages
    tree = ast.parse((ROOT / "setup.py").read_text(encoding="utf-8"))
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name) and node.func.id == "find_packages")
    options = {item.arg: ast.literal_eval(item.value) for item in call.keywords}
    packages = find_packages(where=str(ROOT), **options)
    assert "opscli.mcp" in packages
    assert "server" not in packages
    assert not any(name.startswith(("server.", "opscli.skills.templates")) for name in packages)
    assert "prune server" in (ROOT / "MANIFEST.in").read_text(encoding="utf-8")


def test_admin_not_registered_in_user_surfaces():
    """后台没有 opscli 命令或用户侧服务挂载入口。"""
    for name in ("opscli/cli.py", "opscli/mcp/server.py", "opscli/collector_mcp/server.py"):
        assert "quota_admin" not in (ROOT / name).read_text(encoding="utf-8")
