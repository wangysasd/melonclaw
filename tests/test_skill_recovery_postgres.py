"""在独立目录与真实事务上复演跨存储中断。"""
import asyncio
import os
from pathlib import Path

import pytest
from test_environment_api import environment_api
from test_skill_lifecycle import ProcessStopped, package

from melonclaw.services.skill_content import content_manifest
from melonclaw.services.skill_import import SkillImportService
from melonclaw.services.skill_operations import SkillOperations
from melonclaw.services.skill_state import evaluate_skills
from melonclaw.services.skills import SkillCatalog, SkillRoot


@pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要隔离 PostgreSQL")
@pytest.mark.parametrize("moment", ["before_swap", "after_swap", "after_commit"])
def test_skill_reconciliation(tmp_path, monkeypatch, moment):
    async def run():
        async with environment_api() as (_, repo):
            service = SkillImportService(tmp_path)
            args = dict(user_id="alice", storage=repo)
            draft = await service.prepare(**args, archive_bytes=package())
            await service.confirm(**args, draft_id=draft.draft_id)
            row = (await repo.list_skill_rows_by_name("demo"))[0]
            target = tmp_path / "skills" / row["storage_path"]
            draft = await service.prepare(**args, target_id=str(row["id"]), archive_bytes=package("新版"))
            original = repo.update_skill_row

            async def crash(skill_id, **fields):
                if moment == "after_swap" and fields["status"] == "ready":
                    raise ProcessStopped
                await original(skill_id, **fields)
                if fields["status"] == ("updating" if moment == "before_swap" else "ready"):
                    raise ProcessStopped

            with monkeypatch.context() as patch:
                patch.setattr(repo, "update_skill_row", crash)
                with pytest.raises(ProcessStopped):
                    await service.confirm(**args, draft_id=draft.draft_id)
            operations = SkillOperations(tmp_path)
            async with operations.locked():
                assert await operations.recover(repo) == [str(row["id"])]
                assert not await operations.recover(repo)
            saved = await repo.get_skill_row(str(row["id"]))
            assert saved["version"] == (2 if moment == "after_commit" else 1)
            assert saved["content_hash"] == content_manifest(target)[0]
            assert saved["status"] == "ready"
            assert ("新版" if moment == "after_commit" else "初版") in (target / "SKILL.md").read_text()
    asyncio.run(run())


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
