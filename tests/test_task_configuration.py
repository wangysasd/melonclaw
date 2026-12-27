"""对话配置工具的参数与权限边界。"""


import pytest

from melonclaw.core.interpreter import INTERPRETER_PTC_TOOLS
from melonclaw.core.task_configuration import TaskChanges
from melonclaw.tool.task_configuration import build_task_configuration_tool


def test_tool_schema_hides_runtime_and_rejects_foreign_identifiers():
    tool = build_task_configuration_tool(None)
    schema = tool.tool_call_schema.model_json_schema()
    assert set(schema["properties"]) == {"action", "changes", "expected_version"}
    assert "runtime" not in schema["properties"]
    assert "configure_task" not in INTERPRETER_PTC_TOOLS
    with pytest.raises(ValueError):
        TaskChanges.model_validate({"user_id": "admin", "name": "越权"})
