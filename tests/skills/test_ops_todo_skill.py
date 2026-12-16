"""ops-todo Skill 模板与发布清单契约测试。"""

from __future__ import annotations

import json
from pathlib import Path

from opscli.skills.manager import SkillsManager
from opscli.skills.packaging import selected_skill_names, validate_release_manifest

TEMPLATES_DIR = Path("opscli/skills/templates")
SKILL_DIR = TEMPLATES_DIR / "ops-todo"


def test_ops_todo_skill_structure_and_frontmatter():
    skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    version_data = json.loads((SKILL_DIR / "data" / "VERSION.json").read_text(encoding="utf-8"))
    ref_md = (SKILL_DIR / "references" / "commands.md").read_text(encoding="utf-8")

    assert skill_md.startswith("---\nname: ops-todo\n")
    assert version_data == {"name": "ops-todo", "version": "v1.0.0"}
    assert "opscli todo users" in skill_md
    assert "opscli todo create" in skill_md
    assert "典型工作流" in skill_md
    assert "python scripts/" not in skill_md
    assert "todo_upload_attachment" in skill_md
    assert "opscli todo list" in ref_md


def test_ops_todo_registered_in_manifest_and_valid():
    manifest = json.loads((TEMPLATES_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert "ops-todo" in manifest["skills"]
    assert validate_release_manifest(TEMPLATES_DIR) == []
    assert "ops-todo" in selected_skill_names(
        profile="python-release",
        artifact="wheel",
        templates_dir=TEMPLATES_DIR,
    )


def test_ops_todo_can_install_to_tmp_dir(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    manager = SkillsManager(registry_path=tmp_path / "registry.json")
    result = manager.install("ops-todo", skills_dir=str(skills_dir), force=False)

    assert result.name == "ops-todo"
    assert result.to_dict()["version"] == "v1.0.0"
    assert (skills_dir / "ops-todo" / "SKILL.md").is_file()
    assert (skills_dir / "ops-todo" / "references" / "commands.md").is_file()
