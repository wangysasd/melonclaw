"""服务集成测试提取帧载荷，强制检查新执行信封。"""


def payload(frame):
    if frame["type"] == "done":
        return frame
    assert frame["type"] == "execution" and frame["event_id"] and frame["sequence"] > 0
    assert frame["payload"]["type"] == frame["kind"]
    return frame["payload"]
