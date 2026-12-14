"""结构测试：强制 docs/ARCHITECTURE.md 第 3 节声明的包依赖方向。

规则按当前实测边界定义，不是理论上的完美分层。新增包、或确实需要改变依赖方向时：
先更新本文件的 FORBIDDEN_IMPORTS 与 docs/ARCHITECTURE.md 的表格，再改代码。
"""

from __future__ import annotations

import ast
import unittest
from importlib.util import resolve_name
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "melonclaw"

# 用允许集合的补集生成禁止边。新包必须先声明，并且默认不允许被其他层使用。
_PACKAGES = frozenset({
    "core", "agent", "services", "database", "repository", "output", "memory",
    "backend", "middleware", "tool", "parsers", "storage", "api",
})
FORBIDDEN_IMPORTS: dict[str, frozenset[str]] = {
    "<top>": frozenset({"agent"}),
    "core": _PACKAGES - {"core"},
    "agent": _PACKAGES - {"agent", "core", "backend", "memory", "middleware", "tool", "output"},
    "database": _PACKAGES - {"database", "core"},
    "repository": _PACKAGES - {"repository", "core", "database"},
    "output": _PACKAGES - {"output", "core"},
    "tool": _PACKAGES - {"tool", "core"},
    "memory": _PACKAGES - {"memory", "core", "database", "repository"},
    "backend": _PACKAGES - {"backend", "core", "memory"},
    "middleware": _PACKAGES - {"middleware", "core", "memory", "output"},
    "parsers": _PACKAGES - {"parsers"},
    "services": frozenset({"api"}),
    "storage": _PACKAGES - {"storage"},
    "api": frozenset({"agent"}),
}

# 可导入 API 的 Web 入口；不是 pyproject.toml 中所有 CLI 的清单。
API_ENTRY_FILES = frozenset({"main_web.py"})

# 品味不变式：单个源文件超过该行数应先拆分职责，而不是继续堆叠。
MAX_SOURCE_LINES = 900


def _package_name(path: Path) -> str:
    """返回文件所属的顶层包；仓库根下的入口文件返回 ``<top>``。"""

    relative = path.relative_to(PACKAGE_ROOT)
    if len(relative.parts) == 1:
        return "<top>"
    return relative.parts[0]


def _iter_source_files() -> list[Path]:
    return sorted(PACKAGE_ROOT.rglob("*.py"))


def _imported_packages(path: Path) -> list[tuple[str, int]]:
    return _parse_imports(path, path.read_text(encoding="utf-8"))


def _parse_imports(path: Path, source: str) -> list[tuple[str, int]]:
    package = ".".join(("melonclaw", *path.relative_to(PACKAGE_ROOT).parts[:-1]))
    found = []
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            modules = ([f"{module}.{item.name}" for item in node.names]
                       if module == "melonclaw" else [module])
        elif isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        else:
            continue
        for module in modules:
            parts = module.split(".")
            if len(parts) > 1 and parts[0] == "melonclaw":
                found.append((parts[1], node.lineno))
    return found


@pytest.mark.parametrize("file,source,target,line", [
    ("main_web.py", "from . import agent", "agent", 1),
    ("core/__init__.py", "from melonclaw import agent as build", "agent", 1),
    ("core/sub/module.py", "from ... import database", "database", 1),
    ("core/module.py", "def f():\n    from ..tool import tools", "tool", 2),
    ("agent/chat.py", "import melonclaw.services.runtime as rt", "services", 1),
    ("agent/__init__.py", "from ..api import app", "api", 1),
    ("middleware/guard.py", "if TYPE_CHECKING:\n    from melonclaw.agent import chat", "agent", 2),
    ("output/events.py", "from ..agent.profile import BuiltAgent", "agent", 1),
    ("tool/tools.py", "from melonclaw import agent", "agent", 1),
])
def test_forbidden_import_examples(file, source, target, line):
    path = PACKAGE_ROOT / file
    assert _parse_imports(path, source) == [(target, line)]
    assert target in FORBIDDEN_IMPORTS[_package_name(path)]


def test_valid_import_examples():
    path = PACKAGE_ROOT / "agent/chat.py"
    found = _parse_imports(path, "from .. import core, tool\nfrom .profile import BuiltAgent\nimport langgraph")
    assert found == [("core", 1), ("tool", 1), ("agent", 2)]
    assert not FORBIDDEN_IMPORTS["agent"].intersection(name for name, _ in found)
    assert "agent" not in FORBIDDEN_IMPORTS["services"]


class DependencyDirectionTests(unittest.TestCase):
    def test_no_forbidden_cross_package_imports(self):
        violations: list[str] = []
        for path in _iter_source_files():
            package = _package_name(path)
            forbidden = FORBIDDEN_IMPORTS.get(package)
            if not forbidden:
                continue
            for imported, lineno in _imported_packages(path):
                if imported in forbidden:
                    violations.append(
                        f"{path.relative_to(PACKAGE_ROOT.parent.parent)}:{lineno} "
                        f"{package}/ 不允许依赖 {imported}/"
                    )
        if violations:
            self.fail(
                "发现反向依赖，请改为通过允许的中间层调用，"
                "或在 tests/test_architecture.py 与 docs/ARCHITECTURE.md 中同步调整规则：\n  "
                + "\n  ".join(violations)
            )

    def test_api_only_imported_by_entry_points(self):
        violations: list[str] = []
        for path in _iter_source_files():
            if _package_name(path) == "api" or (
                path.parent == PACKAGE_ROOT and path.name in API_ENTRY_FILES
            ):
                continue
            for imported, lineno in _imported_packages(path):
                if imported == "api":
                    violations.append(
                        f"{path.relative_to(PACKAGE_ROOT.parent.parent)}:{lineno}"
                    )
        if violations:
            self.fail(
                "api/ 只允许被 Web 入口文件导入（main_web.py）。"
                "业务代码需要复用的逻辑应下沉到 services/：\n  " + "\n  ".join(violations)
            )

    def test_rule_table_covers_all_packages(self):
        """新增包时必须显式声明规则，避免悄悄绕过依赖约束。"""

        packages = {
            _package_name(path)
            for path in _iter_source_files()
            if _package_name(path) != "<top>"
        }
        declared = set(FORBIDDEN_IMPORTS)
        self.assertEqual(packages, set(_PACKAGES))
        self.assertEqual(declared, packages | {"<top>"})

    def test_rule_targets_exist(self):
        """规则里不能引用已经删除的包。"""

        existing = {
            path.name for path in PACKAGE_ROOT.iterdir() if path.is_dir()
        }
        unknown = sorted(
            {target for targets in FORBIDDEN_IMPORTS.values() for target in targets} - existing
        )
        self.assertEqual(unknown, [], f"规则引用了不存在的包：{unknown}")

    def test_source_file_size(self):
        oversized = []
        for path in _iter_source_files():
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            if line_count > MAX_SOURCE_LINES:
                oversized.append(
                    f"{path.relative_to(PACKAGE_ROOT.parent.parent)}（{line_count} 行）"
                )
        if oversized:
            self.fail(
                f"以下源文件超过 {MAX_SOURCE_LINES} 行，请先按职责拆分"
                "（或在 tests/test_architecture.py 中显式调整上限并说明原因）：\n  "
                + "\n  ".join(oversized)
            )


def test_core_and_agent_dependency_contract():
    assert FORBIDDEN_IMPORTS["core"] == _PACKAGES - {"core"}
    assert _PACKAGES - FORBIDDEN_IMPORTS["agent"] == {
        "agent", "core", "backend", "memory", "middleware", "tool", "output",
    }
    assert {name for name, bans in FORBIDDEN_IMPORTS.items() if "agent" not in bans} == {
        "services", "agent",
    }


def test_checks_reject_new_packages_reverse_imports_and_oversize(tmp_path, monkeypatch):
    root = tmp_path / "src" / "melonclaw"
    monkeypatch.setitem(globals(), "PACKAGE_ROOT", root)
    for package in _PACKAGES:
        (root / package).mkdir(parents=True)
        (root / package / "__init__.py").touch()
    checks = DependencyDirectionTests()
    checks.test_rule_table_covers_all_packages()
    (root / "new").mkdir()
    (root / "new" / "module.py").touch()
    with pytest.raises(AssertionError, match="new"):
        checks.test_rule_table_covers_all_packages()

    (root / "core" / "bad.py").write_text("def f():\n    from .. import agent as runtime")
    (root / "agent" / "bad.py").write_text("from ..repository import x")
    with pytest.raises(AssertionError) as reverse:
        checks.test_no_forbidden_cross_package_imports()
    assert "core/bad.py:2" in str(reverse.value)
    assert "agent/bad.py:1" in str(reverse.value)
    (root / "main_web.py").write_text("from .api import app")
    checks.test_api_only_imported_by_entry_points()
    (root / "other.py").write_text("from . import api")
    with pytest.raises(AssertionError, match="other.py:1"):
        checks.test_api_only_imported_by_entry_points()

    path = root / "core" / "large.py"
    path.write_text("pass\n" * 900)
    checks.test_source_file_size()
    path.write_text("pass\n" * 901)
    with pytest.raises(AssertionError, match="901"):
        checks.test_source_file_size()


if __name__ == "__main__":
    unittest.main()
