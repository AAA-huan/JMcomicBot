"""事件处理器测试：消息分发、@检测、权限拒绝与自身 ID 学习。"""

import pytest

from src.event.handler import EventHandler


class _Recorder:
    """记录权限检查与命令分发调用的替身。"""

    def __init__(self, deny: bool = False) -> None:
        """deny 为 True 时权限检查抛出 ValueError。"""
        self.deny = deny
        self.permission_calls: list = []
        self.command_calls: list = []

    def check_permission(self, user_id, group_id, private, **kwargs) -> None:
        """记录权限检查调用，可按配置拒绝。"""
        self.permission_calls.append((user_id, group_id, private, kwargs))
        if self.deny:
            raise ValueError("权限不足")

    def handle_command(self, user_id, message, group_id, private) -> None:
        """记录命令分发调用。"""
        self.command_calls.append((user_id, message, group_id, private))


@pytest.fixture()
def recorder() -> _Recorder:
    """记录权限检查与命令分发的替身。"""
    return _Recorder()


@pytest.fixture()
def handler(recorder) -> EventHandler:
    """绑定替身的标准事件处理器，self_id 固定为 10000。"""
    return EventHandler(
        command_handler=recorder.handle_command,
        permission_checker=recorder.check_permission,
        self_id_getter=lambda: "10000",
    )


def _group_event(message: str, **overrides) -> dict:
    data = {
        "post_type": "message",
        "message_type": "group",
        "self_id": 10000,
        "group_id": "20001",
        "user_id": "10001",
        "raw_message": message,
        "sender": {"nickname": "小明", "card": "群名片甲"},
        "group_name": "测试群",
    }
    data.update(overrides)
    return data


def _private_event(message: str, **overrides) -> dict:
    data = {
        "post_type": "message",
        "message_type": "private",
        "self_id": 10000,
        "user_id": "10001",
        "raw_message": message,
        "sender": {"nickname": "小明"},
    }
    data.update(overrides)
    return data


def test_meta_event_is_ignored_but_learns_self_id(handler, recorder) -> None:
    """心跳等元事件不分发命令，但会学习自身 ID。"""
    handler.handle_event(
        {"post_type": "meta_event", "meta_event_type": "heartbeat", "self_id": 10000}
    )

    assert recorder.command_calls == []
    # self_id 以事件中的原始类型存储（JSON 数字）
    assert handler.get_self_id() == 10000


def test_self_id_is_learned_from_any_event(handler) -> None:
    """任意事件携带的 self_id 都应被记录。"""
    handler.handle_event(
        {"post_type": "message", "message_type": "private", "self_id": 10000}
    )

    assert handler.get_self_id() == 10000


def test_private_message_dispatches_directly(handler, recorder) -> None:
    """私聊消息通过权限检查后直接分发。"""
    handler.handle_event(_private_event("漫画下载 350234"))

    assert recorder.permission_calls == [
        ("10001", None, True, {"user_display": "[小明]"})
    ]
    assert recorder.command_calls == [("10001", "漫画下载 350234", None, True)]


def test_private_message_without_at_is_not_required(handler, recorder) -> None:
    """私聊无需 @，直接分发。"""
    handler.handle_event(_private_event("漫画帮助"))

    assert len(recorder.command_calls) == 1


def test_private_message_missing_fields_is_ignored(handler, recorder) -> None:
    """私聊消息缺少用户或内容时忽略，不触发权限检查。"""
    handler.handle_event(_private_event(""))
    handler.handle_event({"post_type": "message", "message_type": "private"})

    assert recorder.command_calls == []
    assert recorder.permission_calls == []


def test_private_permission_denied_skips_command(handler, recorder) -> None:
    """私聊权限被拒时不再分发命令。"""
    recorder.deny = True

    handler.handle_event(_private_event("漫画下载 350234"))

    assert recorder.command_calls == []


def test_group_message_without_at_is_ignored(handler, recorder) -> None:
    """群聊未 @ 机器人时即使权限通过也不分发。"""
    handler.handle_event(_group_event("漫画下载 350234"))

    assert len(recorder.permission_calls) == 1
    assert recorder.command_calls == []


def test_group_message_with_cq_at_dispatches_stripped_command(
    handler, recorder
) -> None:
    """CQ:at 形式的 @ 应剥离后分发，且显示名群名片优先。"""
    handler.handle_event(_group_event("[CQ:at,qq=10000] 漫画下载 350234"))

    assert recorder.command_calls == [("10001", "漫画下载 350234", "20001", False)]
    # 群名片优先于昵称作为显示名
    assert recorder.permission_calls[0][3] == {
        "user_display": "[群名片甲]",
        "group_display": "[测试群]",
    }


def test_group_message_with_plain_at_dispatches(handler, recorder) -> None:
    """文本形式的 @10000 同样视为被 @。"""
    handler.handle_event(_group_event("@10000 漫画帮助"))

    assert recorder.command_calls == [("10001", "漫画帮助", "20001", False)]


def test_group_reply_mention_combo_keeps_at_detection(handler, recorder) -> None:
    """引用回复 + @ 组合仍应识别并分发清洗后命令。"""
    handler.handle_event(_group_event("[CQ:reply,id=12345][CQ:at,qq=10000] 漫画帮助"))

    assert recorder.command_calls == [("10001", "漫画帮助", "20001", False)]


def test_group_message_without_at_detection_when_self_id_unknown(
    recorder,
) -> None:
    """self_id 未知时无法识别 @，群消息一律不分发命令。"""
    handler = EventHandler(
        command_handler=recorder.handle_command,
        permission_checker=recorder.check_permission,
        self_id_getter=lambda: None,
    )

    # 事件不携带 self_id，机器人无法识别 @ 是否指向自己
    handler.handle_event(_group_event("[CQ:at,qq=10000] 漫画帮助", self_id=None))

    # 权限检查先于 @ 检测执行；self_id 未知时 @ 检测失败，命令不分发
    assert len(recorder.permission_calls) == 1
    assert recorder.command_calls == []


def test_group_message_missing_fields_is_ignored(handler, recorder) -> None:
    """群消息缺少群号/用户/内容时忽略。"""
    handler.handle_event(_group_event("", group_id="20001"))
    handler.handle_event({"post_type": "message", "message_type": "group"})

    assert recorder.command_calls == []
    assert recorder.permission_calls == []


def test_group_permission_denied_skips_command(handler, recorder) -> None:
    """群聊权限被拒时不再分发命令。"""
    recorder.deny = True

    handler.handle_event(_group_event("[CQ:at,qq=10000] 漫画下载 350234"))

    assert recorder.command_calls == []


def test_non_message_post_types_are_ignored(handler, recorder) -> None:
    """非 message 事件（request/notice）不分发命令。"""
    handler.handle_event({"post_type": "request"})
    handler.handle_event({"post_type": "notice"})

    assert recorder.command_calls == []
    assert recorder.permission_calls == []


def test_malformed_event_data_raises_value_error(handler) -> None:
    """事件数据不是字典时包装为 ValueError 完整抛出，不静默吞掉。"""
    with pytest.raises(ValueError, match="处理事件时出错"):
        handler.handle_event(None)  # type: ignore[arg-type]
