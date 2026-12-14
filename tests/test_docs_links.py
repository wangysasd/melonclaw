"""检查正式文档、操作手册和可选草稿中的仓内链接。"""

from __future__ import annotations

import re
import subprocess
import unittest
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
OPTIONAL_DOCS = (Path("note/note.md"),)
TRACKED_DOCS = (Path("AGENTS.md"), Path("README.md"))
REQUIRED_ENTRIES = {
    "docs/ARCHITECTURE.md", "docs/QUALITY_SCORE.md", "docs/FRONTEND.md",
    "docs/exec-plans/README.md", "docs/design-docs/index.md", "docs/deployment.md",
}
LINK_PATTERN = re.compile(r"""!?\[[^\]]*\]\(([^)]+)\)|<img\b[^>]*\bsrc=["']([^"']+)["']""", re.I)


def _documentation_files() -> list[Path]:
    files = [REPO_ROOT / name for name in TRACKED_DOCS]
    for folder in ("docs", "ops"):
        files.extend(sorted((REPO_ROOT / folder).rglob("*.md")))
    files.extend(REPO_ROOT / name for name in OPTIONAL_DOCS if (REPO_ROOT / name).is_file())
    return files


def _prose(text):
    return re.sub(r"^ *(\x60{3,}|~{3,})[^\n]*\n.*?^ *\1 *$", "", text, flags=re.M | re.S)


def _links(text):
    prose = re.sub(r"(`+).+?\1", "", _prose(text))
    for markdown, image in LINK_PATTERN.findall(prose):
        yield re.split(r"""\s+["']""", markdown or image)[0].strip("<> ")


def _anchors(text):
    anchors = set()
    for title in re.findall(r"^#{1,6}\s+(.+)$", _prose(text), flags=re.M):
        title = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", title)
        slug = re.sub(r"[^\w -]", "", title.strip().lower()).replace(" ", "-")
        name = slug
        i = 0
        while name in anchors:
            i += 1
            name = f"{slug}-{i}"
        anchors.add(name)
    return anchors


def _broken(document):
    for raw in _links(document.read_text(encoding="utf-8")):
        link = urlsplit(raw)
        if link.scheme or link.netloc or "${" in raw:
            continue
        target = (document.parent / unquote(link.path)).resolve() if link.path else document
        if not target.exists():
            if document.relative_to(REPO_ROOT) in OPTIONAL_DOCS:
                ignored = subprocess.run(
                    ["git", "check-ignore", "--no-index", "--quiet", str(target)], cwd=REPO_ROOT,
                )
                if ignored.returncode == 0:
                    continue
            yield raw
        elif link.fragment and target.suffix == ".md" and target.is_file():
            if unquote(link.fragment) not in _anchors(target.read_text(encoding="utf-8")):
                yield raw


def _missing_entries(text):
    section = text.partition("## 知识地图\n")[2].partition("\n## ")[0]
    return REQUIRED_ENTRIES.difference(_links(section))


class DocumentationLinkTests(unittest.TestCase):
    def test_relative_links_resolve(self):
        broken = [
            f"{document.relative_to(REPO_ROOT)} → {link}"
            for document in _documentation_files() for link in _broken(document)
        ]
        self.assertFalse(broken, "\n".join(broken))

    def test_agents_map_entries_exist(self):
        content = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(_missing_entries(content), set())
        for required in REQUIRED_ENTRIES:
            self.assertTrue((REPO_ROOT / required).is_file(), required)

    def test_each_design_has_one_entry(self):
        root = REPO_ROOT / "docs/design-docs"
        index = root / "index.md"
        entries = Counter(
            (root / link).resolve() for link in _links(index.read_text(encoding="utf-8"))
            if link.endswith(".md") and not link.startswith("../")
        )
        self.assertEqual(entries, Counter(set(root.rglob("*.md")) - {index}))


def test_broken_examples_and_duplicate_headings(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "REPO_ROOT", tmp_path)
    page = tmp_path / "index.md"
    (tmp_path / "a b.md").write_text("## A 中文！\n## A 中文！\n")
    page.write_text(
        "## 示例\n[这里](#示例) [跳转](a%20b.md#a-中文-1) [错](a%20b.md#a-中文-2)\n"
        "![图](none.png) <img src='gone.svg'> [迁移](old.md) [错](#无)\n"
        "`[样例](skip.md)`\n```md\n[链接](skip.md)\n```\n"
    )
    assert list(_broken(page)) == ["a%20b.md#a-中文-2", "none.png", "gone.svg", "old.md", "#无"]


def test_required_entries_must_be_links_in_the_map():
    content = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for required in REQUIRED_ENTRIES:
        moved = content.replace(f"]({required})", "](README.md)") + f"\n## 附录\n[补充]({required})"
        assert required in _missing_entries(moved)
