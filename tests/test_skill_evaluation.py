"""技能索引文件读取次数。"""
from pathlib import Path

from melonclaw.services.skill_state import evaluate_skills
from melonclaw.services.skills import SkillCatalog, SkillRoot


def test_evaluate_reads_each_indexed_file_once(tmp_path, monkeypatch):
    shared = tmp_path / "skills/shared"
    directory = shared / "demo"
    directory.mkdir(parents=True)
    main = directory / "SKILL.md"
    main.write_text("---\nname: demo\ndescription: demo\n---\n# Example\n")
    extra = directory / "example.txt"
    extra.write_text("example")
    row = dict(id="demo", scope="global", name="demo", enabled=True, user_enabled=None,
               status="ready", version=1, storage_path="shared/demo")
    reads = []
    original = Path.open

    def counted(path, *args, **kwargs):
        reads.append(path.name)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted)
    catalog = SkillCatalog([SkillRoot("global", "/skills/", shared)])
    assert evaluate_skills([row], catalog, shared.parent)[0].effective_enabled
    assert sorted(reads) == ["SKILL.md", "example.txt"]
