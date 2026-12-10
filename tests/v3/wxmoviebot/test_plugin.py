"""WxMovieBot 的纯逻辑测试：不连宿主、不联网，只测指令解析和文本拼装。

宿主侧完整回归请用 MoviePilot 的 venv 跑：
    ../MoviePilot/.venv/bin/python -m pytest tests/v3/wxmoviebot
"""

import importlib
import json
import sys
import types


def _install_host_stubs() -> None:
    """把宿主里本例用到的几块最小化打桩，让插件模块能在无宿主环境导入。"""
    if "fastapi" not in sys.modules:
        # 只为让 `from fastapi import Body` 在无宿主环境下也能导入
        fastapi = types.ModuleType("fastapi")

        def _body(default=None, **kwargs):
            return default

        fastapi.Body = _body
        # 插件还用到 Request（SSE 端点签名）和 StreamingResponse（SSE 响应体），
        # 宿主里这两个都是 FastAPI 标准件，这里只补最小桩
        fastapi.Request = type("Request", (), {})

        responses = types.ModuleType("fastapi.responses")

        class _StreamingResponse:  # noqa: D401 - 桩
            def __init__(self, content=None, media_type=None, headers=None):
                self.body_iterator = content
                self.media_type = media_type
                self.headers = headers or {}

        responses.StreamingResponse = _StreamingResponse
        fastapi.responses = responses
        sys.modules["fastapi.responses"] = responses

        sys.modules["fastapi"] = fastapi

    if "app" in sys.modules:
        return

    app = types.ModuleType("app")
    schemas = types.ModuleType("app.schemas")

    class Response:  # noqa: D401 - 桩
        def __init__(self, success=True, data=None, message=""):
            self.success = success
            self.data = data
            self.message = message

    schemas.Response = Response

    class _PluginBase:  # noqa: D401 - 桩
        def __init__(self):
            self._store = {}

        def get_data(self, key):
            return self._store.get(key)

        def save_data(self, key, value):
            self._store[key] = value

        def update_config(self, config):
            return True

        def post_message(self, *args, **kwargs):
            return None

        def get_data_path(self):
            import pathlib

            return pathlib.Path("/tmp/wxmoviebot")

    plugins = types.ModuleType("app.plugins")
    plugins._PluginBase = _PluginBase

    sdk = types.ModuleType("app.sdk")
    logging_mod = types.ModuleType("app.sdk.logging")
    logging_mod.logger = types.SimpleNamespace(
        info=print, warning=print, error=print, debug=lambda *a, **k: None
    )

    # app.log
    log_mod = types.ModuleType("app.log")
    log_mod.logger = logging_mod.logger

    # app.schemas.types -> MessageChannel
    schemas_types = types.ModuleType("app.schemas.types")
    import enum as _enum

    class MessageChannel(_enum.Enum):
        Wechat = "微信"
        Telegram = "Telegram"
        Slack = "Slack"
        SynologyChat = "SynologyChat"
        VoceChat = "VoceChat"
        Web = "Web"
        WebPush = "WebPush"

    schemas_types.MessageChannel = MessageChannel
    schemas_types.NotificationType = _enum.Enum(
        "NotificationType", {name: name for name in ("Subscribe", "Download", "Organize", "Plugin")}
    )
    schemas.MessageChannel = MessageChannel

    class CommingMessage:  # 桩
        def __init__(self, userid=None, username=None, channel=None, text=None, date=None, action=0):
            self.userid, self.username = userid, username
            self.channel, self.text, self.date, self.action = channel, text, date, action

    class Notification:  # 桩
        def __init__(self, channel=None, mtype=None, title=None, text=None,
                     image=None, link=None, userid=None, date=None, action=1):
            self.channel, self.mtype = channel, mtype
            self.title, self.text, self.image, self.link = title, text, image, link
            self.userid, self.date, self.action = userid, date, action

    schemas.CommingMessage = CommingMessage
    schemas.Notification = Notification

    # app.modules -> _ModuleBase / checkMessage
    modules_mod = types.ModuleType("app.modules")

    class _ModuleBase:  # 桩
        def init_module(self): ...
        def init_setting(self): ...
        @staticmethod
        def get_name(): return ""
        def stop(self): ...
        def test(self): return True, ""

    def checkMessage(channel_type):
        def decorator(func):
            return func
        return decorator

    modules_mod._ModuleBase = _ModuleBase
    modules_mod.checkMessage = checkMessage

    # app.core.config.settings（AI 端点拼装要用）
    core = types.ModuleType("app.core")
    core_config = types.ModuleType("app.core.config")

    class _Settings:  # 桩
        API_TOKEN = "test-token"
        PORT = 3001

    core_config.settings = _Settings()
    core_module = types.ModuleType("app.core.module")

    class ModuleManager:  # 桩：单例
        _instance = None
        def __new__(cls):
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._modules = {}
                cls._instance._running_modules = {}
            return cls._instance

    core_module.ModuleManager = ModuleManager
    core.config = core_config
    core.module = core_module

    app.schemas = schemas
    app.plugins = plugins
    app.sdk = sdk
    app.log = log_mod
    app.modules = modules_mod
    app.core = core

    sys.modules["app"] = app
    sys.modules["app.schemas"] = schemas
    sys.modules["app.schemas.types"] = schemas_types
    sys.modules["app.log"] = log_mod
    sys.modules["app.modules"] = modules_mod
    sys.modules["app.sdk.logging"] = logging_mod
    sys.modules["app.core"] = core
    sys.modules["app.core.config"] = core_config
    sys.modules["app.core.module"] = core_module
    sys.modules["app.plugins"] = plugins
    sys.modules["app.sdk"] = sdk
    sys.modules["app.sdk.logging"] = logging_mod


def _load_plugin():
    _install_host_stubs()
    sys.modules.pop("wxmoviebot", None)
    return importlib.import_module("wxmoviebot")


def _plugin(**config):
    """造一个启用状态、带 search_limit 的插件实例。"""
    plugin_mod = _load_plugin()
    plugin = plugin_mod.WxMovieBot()
    plugin.init_plugin({"enabled": True, **config})
    return plugin


def _plugin_class():
    return _load_plugin().WxMovieBot


WxMovieBotRef = _plugin_class()


def _module(config=None, **cfg):
    """造一个插件 + 渠道模块的组合。"""
    plugin = _plugin(**(config or {}), **cfg)
    return plugin, _load_plugin().WxBridgeModule(plugin)


def _payload(**over):
    base = {"talker": "filehelper", "content": "搜一下星际穿越",
            "type": 1, "isSelf": 0, "msgId": 1}
    base.update(over)
    return base


def _parse(module, payload, source="wxbridge", token=None):
    plugin = module._plugin
    query = {"source": source}
    if token is None:
        token = plugin.channel_secret()
    query["channel_token"] = token
    # 和宿主真实调用一致：run_module("message_parser", body=, form=, args=)
    return module.message_parser(
        body=json.dumps(payload).encode("utf-8"), form={}, args=query)


# ---------------------------------------------------------------- 元信息

def test_plugin_meta():
    mod = _load_plugin()
    assert mod.WxMovieBot.plugin_name
    assert mod.WxMovieBot.plugin_version.startswith("2.")
    assert mod.WxMovieBot.plugin_config_prefix


def test_module_borrows_a_free_channel_slot():
    """必须借一个没人用的渠道位，否则会和真渠道抢通知。"""
    mod = _load_plugin()
    assert mod.WxBridgeModule.CHANNEL.value == "VoceChat"


# ---------------------------------------------------------------- 文本清洗

def test_plain_text_strips_markdown():
    f = WxMovieBotRef._plain_text
    assert f("**粗**") == "粗"
    assert f("`code`") == "code"
    assert f("## 标题") == "标题"
    assert f("> 引用") == "引用"
    # 表格：分隔行丢掉，数据行转「· a｜b」
    assert f("|片名|年份|\n|---|---|\n|星际穿越|2014|") == "· 片名｜年份\n· 星际穿越｜2014"


def test_plain_text_truncates():
    out = WxMovieBotRef._plain_text("啊" * 2000, 100)
    assert len(out) < 200
    assert "已截断" in out


# ---------------------------------------------------------------- 判定

def test_looks_like_title():
    f = WxMovieBotRef.looks_like_title
    assert f("星际穿越")
    assert f("Interstellar")
    assert f("搜一下 星际穿越")        # 明确搜索意图
    assert not f("记住数字5231")
    assert not f("你觉得星际穿越怎么样")
    assert not f("")


def test_deterministic_commands():
    f = WxMovieBotRef.is_deterministic_command
    for cmd in ("/sh", "订阅 1", "搜索 星际", "下载 2", "继续", "n"):
        assert f(cmd), cmd
    for text in ("今天天气不错", "记住数字5231", "有没有诺兰的片子"):
        assert not f(text), text


# ---------------------------------------------------------------- AI

def test_ai_collect_parses_sse_delta():
    lines = [
        'data: {"choices":[{"delta":{"role":"assistant"}}]}',
        'data: {"choices":[{"delta":{"content":"你好"}}]}',
        'data: {"choices":[{"delta":{"content":"世界"}}]}',
        "data: [DONE]",
    ]
    assert WxMovieBotRef._ai_collect(lines) == "你好世界"


def test_ai_collect_accepts_message_content():
    lines = ['data: {"choices":[{"message":{"content":"整段"}}]}']
    assert WxMovieBotRef._ai_collect(lines) == "整段"


def test_ask_ai_success_stores_context():
    plugin = _plugin()
    plugin._ai_stream = lambda *a, **k: (
        200, ['data: {"choices":[{"delta":{"content":"回答"}}]}'])
    assert plugin.ask_ai("filehelper", "问题") == "回答"
    assert len(plugin._ai_messages("filehelper")) == 2


def test_ask_ai_rejects_placeholder():
    plugin = _plugin()
    plugin._ai_stream = lambda *a, **k: (
        200, ['data: {"choices":[{"delta":{"content":"未获得有效回复。"}}]}'])
    assert plugin.ask_ai("filehelper", "问题") is None


def test_ask_ai_handles_http_error_and_timeout():
    plugin = _plugin()
    plugin._ai_stream = lambda *a, **k: (500, [])
    assert plugin.ask_ai("filehelper", "问题") is None

    def boom(*a, **k):
        raise TimeoutError("read timed out")
    plugin._ai_stream = boom
    assert plugin.ask_ai("filehelper", "问题") is None


def test_ai_history_isolated_per_talker():
    plugin = _plugin()
    plugin._ai_stream = lambda *a, **k: (
        200, ['data: {"choices":[{"delta":{"content":"A"}}]}'])
    plugin.ask_ai("filehelper", "q1")
    plugin.ask_ai("wxid_abc", "q2")
    assert len(plugin._ai_messages("filehelper")) == 2
    assert len(plugin._ai_messages("wxid_abc")) == 2
    assert plugin._ai_messages("filehelper")[0]["content"] == "q1"


# ---------------------------------------------------------------- 微信桥

def test_bridge_enqueue_and_report():
    plugin = _plugin()
    before = plugin._bridge_payload()["version"]
    queued = plugin._bridge_enqueue("filehelper", "hello")
    assert queued["pending"] == 1
    payload = plugin._bridge_payload()
    assert payload["version"] == before + 1
    assert payload["commands"][0]["content"] == "hello"

    plugin.api_wxbridge_report({"sent": [{"id": queued["id"], "ok": True}]})
    assert plugin._bridge_payload()["commands"] == []


def test_bridge_payload_omits_empty_at_names():
    """atNames 空时不下发，避免把设备上的群昵称冲掉。"""
    plugin = _plugin()
    assert "atNames" not in plugin._bridge_payload()
    plugin._bridge["atNames"] = "あ"
    assert plugin._bridge_payload()["atNames"] == "あ"


def test_bridge_payload_carries_channel_token():
    plugin = _plugin()
    assert plugin._bridge_payload()["channelToken"] == plugin.channel_secret()


def test_channel_token_verification():
    plugin = _plugin()
    assert plugin.verify_channel_token(plugin.channel_secret())
    assert not plugin.verify_channel_token("wrong")
    assert not plugin.verify_channel_token("")


def test_sse_frame_format():
    frame = WxMovieBotRef._sse_frame("snapshot", {"a": 1})
    assert frame.startswith("event: snapshot\ndata: ")
    assert frame.endswith("\n\n")


# ---------------------------------------------------------------- 群 / 名片

def test_group_at_detection():
    plugin = _plugin()
    plugin._bridge["atNames"] = "あ"
    assert plugin.is_at_me({"content": "@あ\u2005正文"})
    assert not plugin.is_at_me({"content": "@别人\u2005正文"})
    assert plugin.is_at_me({"content": "@所有人\u2005通知"})

    plugin._bridge["atNames"] = ""
    assert plugin.is_at_me({"content": "@任何人\u2005正文"})   # 宽松模式
    assert not plugin.is_at_me({"content": "没有 at 标记"})


def test_describe_card():
    plugin = _plugin()
    text = plugin.describe_card({"cardUser": "wxid_x", "cardNick": "新萌", "cardAlias": "abc"})
    assert "新萌" in text and "abc" in text


# ---------------------------------------------------------------- 模块入站

def test_parser_rejects_foreign_source():
    _, module = _module()
    assert _parse(module, _payload(), source="telegram") is None


def test_parser_rejects_bad_token():
    _, module = _module()
    assert _parse(module, _payload(), token="bad") is None


def test_parser_drops_self_messages():
    _, module = _module()
    assert _parse(module, _payload(isSelf=1)) is None


def test_parser_group_without_at_is_dropped():
    plugin, module = _module()
    plugin._bridge["atNames"] = "あ"
    payload = _payload(talker="123@chatroom", content="没 @ 的消息")
    assert _parse(module, payload) is None


def test_parser_group_with_at_passes():
    plugin, module = _module()
    plugin._bridge["atNames"] = "あ"
    plugin._ai_first = True
    plugin.ask_ai = lambda t, c: "AI 答"
    payload = _payload(talker="123@chatroom", content="@あ\u2005今天聊什么")
    assert _parse(module, payload) is None       # AI 直接回了，不交给宿主
    assert plugin._bridge_payload()["commands"][0]["content"] == "AI 答"


def test_parser_slash_command_goes_to_moviepilot():
    plugin, module = _module()
    msg = _parse(module, _payload(content="/sh 星际"))
    assert msg is not None
    assert msg.text == "/sh 星际"
    assert msg.userid == "filehelper"


def test_parser_ai_success_replies_directly():
    plugin, module = _module()
    plugin._ai_first = True
    plugin.ask_ai = lambda t, c: "AI 的回答"
    assert _parse(module, _payload(content="今天心情不错")) is None
    assert plugin._bridge_payload()["commands"][0]["content"] == "AI 的回答"


def test_parser_ai_failure_with_title_goes_to_search():
    plugin, module = _module()
    plugin._ai_first = True
    plugin.ask_ai = lambda t, c: None
    msg = _parse(module, _payload(content="星际穿越"))
    assert msg is not None and msg.text == "星际穿越"


def test_parser_ai_failure_without_title_replies_hint():
    plugin, module = _module()
    plugin._ai_first = True
    plugin.ask_ai = lambda t, c: None
    assert _parse(module, _payload(content="记住数字5231")) is None
    reply = plugin._bridge_payload()["commands"][0]["content"]
    assert "没答上来" in reply


def test_parser_card_does_not_reach_search_or_ai():
    plugin, module = _module()
    called = {"ai": False}

    def _ai(talker, content):
        called["ai"] = True
        return "不该被调用"

    plugin.ask_ai = _ai
    payload = _payload(type=42, content="<msg username=\"wxid_x\"/>",
                       cardUser="wxid_x", cardNick="新萌")
    assert _parse(module, payload) is None
    assert called["ai"] is False
    assert "新萌" in plugin._bridge_payload()["commands"][0]["content"]


# ---------------------------------------------------------------- 模块出站

class _FakeMedia:
    def __init__(self, title, year, vote=None):
        self.title, self.year, self.vote = title, year, vote
        self.type = types.SimpleNamespace(value="电影")


def test_post_medias_message_renders_list():
    plugin, module = _module()
    notif = _load_plugin().schemas.Notification(userid="filehelper", title="星际穿越")
    medias = [_FakeMedia("星际穿越", "2014", 8.5), _FakeMedia("走进星际穿越", "2015")]
    assert module.post_medias_message(notif, medias) is True
    text = plugin._bridge_payload()["commands"][0]["content"]
    assert "1. 星际穿越（2014）｜电影 / 评分 8.5" in text
    assert "2. 走进星际穿越（2015）" in text
    assert "订阅 1" in text


def test_post_message_uses_notify_fallback_talker():
    plugin, module = _module(notify_enabled=True, notify_talker="wxid_boss")
    notif = _load_plugin().schemas.Notification(title="下载完成", text="共 3 个文件")
    module.post_message(notif)
    queued = plugin._bridge_payload()["commands"]
    assert queued and queued[0]["talker"] == "wxid_boss"


def test_register_commands_records_menu():
    plugin, module = _module()
    module.register_commands({"/sh": {}, "/redo": {}})
    assert plugin.command_menu() == ["/sh", "/redo"]
    assert plugin._bridge_status()["mpCommands"] == 2


def test_module_injection_registers_and_removes():
    plugin = _plugin()
    plugin.register_module()
    assert plugin._module is not None
    plugin.unregister_module()
    assert plugin._module is None


def test_notice_becomes_wechat_command():
    """NoticeMessage -> 待发队列（文本回复的唯一出口）。"""
    plugin = _plugin()

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "无法识别", "text": "输入内容"}

    plugin.on_notice(_Ev())
    cmds = plugin._bridge_payload()["commands"]
    assert len(cmds) == 1
    assert cmds[0]["talker"] == "wxid_abc"
    assert "无法识别" in cmds[0]["content"]

    # 非微信 userid 且通知落点没开 -> 丢弃
    class _Ev2:
        event_data = {"userid": "someone", "title": "x"}

    plugin.on_notice(_Ev2())
    assert len(plugin._bridge_payload()["commands"]) == 1


def test_ask_ai_carries_user_for_server_session():
    """payload 必须带 user —— MoviePilot 用它做 session_key 续接服务端会话。

    不带 user 时宿主走 session_key = uuid4()，且 cleanup_session=True，
    请求结束就清会话 —— 表现就是「每次都是新开对话」。
    """
    plugin = _plugin()
    captured = {}

    def fake_stream(url, token, payload, timeout):
        captured.update(payload)
        return 200, ['data: {"choices":[{"delta":{"content":"答"}}]}']

    plugin._ai_stream = fake_stream
    assert plugin.ask_ai("wxid_abc", "问题") == "答"
    assert captured.get("user") == "wxid_abc"
    assert captured.get("stream") is True


def test_ask_ai_can_fall_back_to_client_history():
    """关掉服务端会话时，不带 user（退回自己拼历史）。"""
    plugin = _plugin(ai_server_session=False)
    captured = {}

    def fake_stream(url, token, payload, timeout):
        captured.update(payload)
        return 200, ['data: {"choices":[{"delta":{"content":"答"}}]}']

    plugin._ai_stream = fake_stream
    plugin.ask_ai("wxid_abc", "问题")
    assert "user" not in captured
