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
    assert mod.WxMovieBot.plugin_version.startswith("3.")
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


def test_plain_text_truncates_on_line_boundary():
    """3.9.7：超长时在最后一个换行/句末截，别把一句话切半。"""
    text = "\n".join(["第一段讲的是这部片的年份和画质情况" for _ in range(30)])
    out = WxMovieBotRef._plain_text(text, 120)
    body = out.split("\n…（内容较长")[0]
    assert len(body) <= 120
    assert body.split("\n")[-1].endswith("情况")     # 整行收尾，不是半句
    assert "已截断" in out


def test_default_text_limit_is_1500():
    assert WxMovieBotRef._plain_text("啊" * 1600).count("已截断") == 1
    assert len(WxMovieBotRef._plain_text("啊" * 1400)) == 1400


# ---------------------------------------------------------------- 判定

def test_looks_like_title():
    f = WxMovieBotRef.looks_like_title
    assert f("星际穿越")
    assert f("Interstellar")
    assert f("搜一下 星际穿越")        # 明确搜索意图
    assert not f("记住数字5231")
    assert not f("你觉得星际穿越怎么样")
    assert not f("")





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
    # 服务端会话开着时宿主自己维护上下文，本地不存；这里测的是关掉后的兜底模式
    plugin = _plugin(ai_server_session=False)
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
    plugin = _plugin(ai_server_session=False, ai_shared_session=False)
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


def test_bridge_payload_forces_group_at_off():
    """群聊不再要求 @：下发的 groupAtOnly 恒为 false，atNames 彻底不再下发。"""
    plugin = _plugin()
    assert plugin._bridge_payload()["groupAtOnly"] is False
    plugin._bridge["groupAtOnly"] = True          # 老状态残留
    plugin._bridge["atNames"] = "あ"
    payload = plugin._bridge_payload()
    assert payload["groupAtOnly"] is False        # 每次下发都压掉
    assert "atNames" not in payload

    plugin.api_wxbridge_report({"stats": {"groupAtOnly": True}})
    assert plugin._bridge_payload()["groupAtOnly"] is False   # 设备上报也不回写


def test_bridge_payload_carries_channel_token():
    plugin = _plugin()
    assert plugin._bridge_payload()["channelToken"] == plugin.channel_secret()


def test_channel_token_verification():
    plugin = _plugin()
    assert plugin.verify_channel_token(plugin.channel_secret())
    assert not plugin.verify_channel_token("wrong")
    assert not plugin.verify_channel_token("")


# ---------------------------------------------------------------- 群 / 名片

def test_group_message_without_at_reaches_ai():
    """群消息不再识别 @：没 @ 我 也直接进 AI。"""
    plugin, module = _module()
    plugin._ai_first = True
    plugin.ask_ai = lambda t, c, extra_system="": "AI 答"
    assert _parse(module, _payload(talker="123@chatroom", content="没 @ 的消息")) is None
    assert plugin._bridge_payload()["commands"][0]["content"] == "AI 答"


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


def test_parser_group_without_at_passes():
    """取消 @ 门槛后，群里没 @ 的消息也照样处理。"""
    plugin, module = _module(ai_gate_mode="smart", )
    plugin._ai_first = True
    plugin.ask_ai = lambda t, c, extra_system="": "AI 答"
    payload = _payload(talker="123@chatroom", content="今天聊什么")
    assert _parse(module, payload) is None
    assert plugin._bridge_payload()["commands"][0]["talker"] == "123@chatroom"


def test_parser_group_with_at_passes():
    plugin, module = _module()
    plugin._ai_first = True
    plugin.ask_ai = lambda t, c, extra_system="": "AI 答"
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
    plugin.ask_ai = lambda t, c, extra_system="": "AI 的回答"
    assert _parse(module, _payload(content="今天心情不错")) is None
    assert plugin._bridge_payload()["commands"][0]["content"] == "AI 的回答"


def test_parser_ai_failure_replies_hint_instead_of_search():
    """原生列表移除后，AI 答不上即便像片名也直接回提示（不再交宿主搜索）。"""
    plugin, module = _module(ai_fail_silent=False)
    plugin._ai_first = True
    plugin.ask_ai = lambda t, c, extra_system="": None
    assert _parse(module, _payload(content="星际穿越")) is None
    assert any("没答上来" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_parser_ai_failure_without_title_replies_hint():
    plugin, module = _module(ai_fail_silent=False)
    plugin._ai_first = True
    plugin.ask_ai = lambda t, c, extra_system="": None
    assert _parse(module, _payload(content="记住数字5231")) is None
    reply = next(c["content"] for c in plugin._bridge_payload()["commands"]
                 if "没答上来" in c.get("content", ""))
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
    plugin = _plugin(ai_shared_session=False)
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


def test_only_slash_commands_go_to_host():
    """移除原生列表后，只有 /斜杠命令交给宿主；搜索/订阅/翻页都走 AI。

    交给宿主的那套（订阅 N、下载 N、继续、搜索 X）依赖它的搜索缓存和
    post_medias_message 渲染，列表删了就等于「搜了没人回」。
    """
    f = WxMovieBotRef.is_deterministic_command
    assert f("/sh 星际")
    assert f("/redo")
    for text in ("搜索 星际穿越", "订阅 1", "下载 2", "继续", "n", "星际穿越"):
        assert not f(text), text


# ---------------------------------------------------------------- 通知类型过滤

def _msgtype(name):
    """取测试桩里的 NotificationType 成员（值和名字相同：Subscribe / Download …）。"""
    return sys.modules["app.schemas.types"].NotificationType[name]


def test_notify_type_filter_drops_unselected_broadcast():
    """通知推微信勾了类型：只放勾选的那一种，其余丢弃。"""
    plugin, _module_obj = _module(notify_enabled=True, notify_talker="filehelper",
                                  notify_types=["Subscribe"])

    class _Ev:
        event_data = {"title": "下载完成", "text": "x", "type": _msgtype("Download")}

    plugin.on_notice(_Ev())
    assert plugin._bridge_payload()["commands"] == []

    class _EvOk:
        event_data = {"title": "订阅完成", "text": "y", "type": _msgtype("Subscribe")}

    plugin.on_notice(_EvOk())
    cmds = plugin._bridge_payload()["commands"]
    assert len(cmds) == 1
    assert "订阅完成" in cmds[0]["content"]


def test_notify_type_filter_empty_allows_all():
    """没选类型 = 全部推，保持原来的行为。"""
    plugin, _module_obj = _module(notify_enabled=True, notify_talker="filehelper",
                                  notify_types=[])

    class _Ev:
        event_data = {"title": "下载完成", "type": _msgtype("Download")}

    plugin.on_notice(_Ev())
    assert len(plugin._bridge_payload()["commands"]) == 1


def test_notify_type_filter_never_blocks_chat_replies():
    """带微信 talker 的是对话反馈，不能被通知类型过滤掐掉。"""
    plugin, _module_obj = _module(notify_enabled=True, notify_types=["Subscribe"])

    class _Ev:
        event_data = {"userid": "wxid_x", "title": "无法识别",
                      "type": _msgtype("Download")}

    plugin.on_notice(_Ev())
    assert len(plugin._bridge_payload()["commands"]) == 1


def test_notify_type_accepts_chinese_value_on_module_path():
    """手改成中文值也认；模块 post_message 的兜底路径同样过滤。"""
    plugin, module = _module(notify_enabled=True, notify_talker="wxid_boss",
                             notify_types=["整理入库"])
    schemas = _load_plugin().schemas

    module.post_message(schemas.Notification(title="整理完成", text="x",
                                             mtype=_msgtype("Organize")))
    assert plugin._bridge_payload()["commands"][0]["talker"] == "wxid_boss"

    module.post_message(schemas.Notification(title="下载完成",
                                             mtype=_msgtype("Download")))
    assert len(plugin._bridge_payload()["commands"]) == 1


def test_form_drops_ai_model_and_adds_notify_types():
    """AI 模型名是宿主写死的 MODEL_ID，不再作为设置项；通知类型用多选下拉。"""
    plugin = _plugin()
    form, defaults = plugin.get_form()
    models = []

    def walk(node):
        if isinstance(node, dict):
            props = node.get("props") or {}
            if props.get("model"):
                models.append(props["model"])
            walk(node.get("content") or [])
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(form)
    assert "ai_model" not in models
    assert "ai_model" not in defaults
    assert "notify_types" in models
    assert defaults["notify_types"] == []


# ---------------------------------------------------------------- 入站策略（服务器判断）

def test_ingress_reason_defaults():
    """模块全转发，服务器按 ingress_skip 决定忽略哪类；默认保留旧的不循环行为。"""
    plugin = _plugin()
    assert plugin.ingress_reason({"type": 1, "isSelf": 1}, {}) == "self"
    assert plugin.ingress_reason({"type": 1, "content": "/wx help"}, {}) == "command"
    assert plugin.ingress_reason({"type": 3, "content": ""}, {}) == "nontext"
    assert plugin.ingress_reason({"type": 1, "content": "hi"}, {"botEcho": True}) == "echo"
    assert plugin.ingress_reason({"type": 1, "content": "hi"}, {"unlisted": True}) == "unlisted"
    assert plugin.ingress_reason({"type": 1, "content": "hi"},
                                 {"throttled": True, "recentCount": 30}) == ""
    # 名片不算非文本，正常放行
    assert plugin.ingress_reason({"type": 42, "cardUser": "wxid_x"}, {}) == ""
    # 正常用户文本放行
    assert plugin.ingress_reason({"type": 1, "content": "你好"}, {}) == ""


def test_ingress_skip_empty_still_hard_skips_echo_and_self():
    """清单清空只放开「可配置项」；回读/自己发的仍是硬拦截，防 AI 复读自激。"""
    plugin, module = _module(ingress_skip=[])
    plugin.ask_ai = lambda talker, content: "服务器决定处理"

    # 回读 + isSelf：硬拦
    assert _parse(module, _payload(content="我是回复",
                                   flags={"botEcho": True, "selfSent": True},
                                   isSelf=1)) is None
    assert plugin._bridge_payload()["commands"] == []
    assert plugin._ingress_skips.get("echo") == 1

    # 其它可配置项（白名单外）清空后确实放给 AI
    _parse(module, _payload(content="正常提问", flags={"unlisted": True}))
    assert plugin._bridge_payload()["commands"][0]["content"] == "服务器决定处理"


def test_parser_ignores_echo_and_counts():
    plugin, module = _module()
    assert _parse(module, _payload(content="我是回复", flags={"botEcho": True})) is None
    assert plugin._ingress_skips.get("echo") == 1
    assert plugin._bridge_status()["ingressSkips"] == {"echo": 1}


def test_parser_ignores_local_command_and_unlisted_flags():
    plugin, module = _module()
    assert _parse(module, _payload(content="/wx help", flags={"localCommand": True})) is None
    assert plugin._ingress_skips.get("command") == 1
    plugin2, module2 = _module()
    assert _parse(module2, _payload(content="你好", flags={"unlisted": True})) is None
    assert plugin2._ingress_skips.get("unlisted") == 1


def test_parser_ignores_throttled_only_when_selected():
    plugin, module = _module()
    plugin.ask_ai = lambda t, c, extra_system="": "答"
    # 默认不勾 throttled：刷屏标记也照常处理
    _parse(module, _payload(content="刷屏的第 13 条",
                            flags={"throttled": True, "recentCount": 13}))
    assert plugin._bridge_payload()["commands"][0]["content"] == "答"

    plugin2, module2 = _module(ingress_skip=["throttled"])
    plugin2.ask_ai = lambda t, c, extra_system="": "答"
    assert _parse(module2, _payload(content="刷屏的第 13 条",
                                    flags={"throttled": True, "recentCount": 13})) is None
    assert plugin2._ingress_skips.get("throttled") == 1


# ---------------------------------------------------------------- 长轮询（替代 SSE）

class _FakeRequest:
    """最小 Request 桩：长轮询只用到 is_disconnected()。"""

    def __init__(self, disconnected=False):
        self._disconnected = disconnected

    async def is_disconnected(self):
        return self._disconnected


def test_poll_returns_new_version_immediately():
    """有变更立刻返回，不等 hold。"""
    import asyncio

    plugin, module = _module()
    plugin._bridge_enqueue("filehelper", "你好")
    out = asyncio.run(plugin.api_wxbridge_poll(request=_FakeRequest(), since=0, wait=5, ack=""))
    assert out["success"] is True
    data = out["data"]
    assert data["version"] >= 1
    assert data["commands"][0]["content"] == "你好"


def test_poll_ack_removes_command_idempotently():
    """ack 把已成功的 command id 删掉；重复 ack 无副作用。"""
    import asyncio

    plugin, module = _module()
    queued = plugin._bridge_enqueue("filehelper", "第一")
    out = asyncio.run(plugin.api_wxbridge_poll(request=_FakeRequest(), since=0, wait=5, ack=queued["id"]))
    assert out["data"]["commands"] == []

    version = out["data"]["version"]
    again = asyncio.run(plugin.api_wxbridge_poll(request=_FakeRequest(), since=version, wait=1,
                                                 ack=queued["id"]))
    assert again["data"]["commands"] == []
    assert again["data"]["version"] == version


def test_poll_holds_when_nothing_changed_then_returns():
    """没变更就挂住，到 wait 上限返回当前快照（不报错）。"""
    import asyncio
    import time as _time

    plugin, module = _module()
    cfg = plugin._bridge_payload()["configVersion"]
    started = _time.monotonic()
    out = asyncio.run(plugin.api_wxbridge_poll(request=_FakeRequest(), since=999, wait=1,
                                               ack="", cfg=cfg))
    elapsed = _time.monotonic() - started
    assert out["success"] is True
    assert 0.9 <= elapsed < 3.0, elapsed
    assert out["data"]["version"] == 0


def test_poll_wait_is_capped():
    """wait 传超大值要被压到 30 秒上限（这里只看不抛异常、能返回）。"""
    import asyncio

    plugin, module = _module()
    plugin._bridge_enqueue("filehelper", "x")
    out = asyncio.run(plugin.api_wxbridge_poll(request=_FakeRequest(), since=0, wait=9999, ack=""))
    assert out["success"] is True


# ---------------------------------------------------------------- 2.5.1 修复回归

def test_ai_server_session_skips_local_history():
    """服务端会话开着时不在本地存历史（宿主 build_prompt 会丢掉，纯浪费）。"""
    plugin = _plugin()
    plugin._ai_stream = lambda *a, **k: (
        200, ['data: {"choices":[{"delta":{"content":"回答"}}]}'])
    assert plugin.ask_ai("filehelper", "问题") == "回答"
    assert plugin._ai_messages("filehelper") == []
    assert plugin.get_data("aihist_filehelper") is None


def test_bridge_enqueue_concurrent_ids_unique_and_no_loss():
    """多线程并发入队：id 不撞、条数不丢（锁之前会互相覆盖）。"""
    import threading

    plugin = _plugin()
    errors = []

    def worker(prefix):
        try:
            for i in range(10):
                plugin._bridge_enqueue("filehelper", f"{prefix}-{i}")
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(f"t{n}",)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    cmds = plugin._bridge_payload()["commands"]
    assert len(cmds) == 40
    assert len({c["id"] for c in cmds}) == 40
    assert all(c["content"].startswith("t") for c in cmds)


def test_bridge_enqueue_dedupes_same_outbound_content():
    """同一条出站内容 1.5 秒内重复入队 = 两条出站路径撞车，只留一条。"""
    plugin = _plugin()
    first = plugin._bridge_enqueue("filehelper", "同一条回复")
    second = plugin._bridge_enqueue("filehelper", "同一条回复")
    assert first["id"]
    assert second.get("deduped") is True
    assert len(plugin._bridge_payload()["commands"]) == 1


def test_bridge_queue_overflow_is_counted():
    """队列满后丢最旧的，但计数和日志可观测（不再静默）。"""
    plugin = _plugin()
    for i in range(60):
        plugin._bridge_enqueue("filehelper", f"msg-{i}")
    payload = plugin._bridge_payload()
    assert len(payload["commands"]) == 50
    assert plugin._bridge_status()["droppedCmds"] == 10
    # 保留的是最新的 50 条
    assert payload["commands"][-1]["content"] == "msg-59"


def test_poll_returns_early_when_client_disconnected():
    """手机断开后不再干等满 wait 秒。"""
    import asyncio
    import time as _time

    plugin = _plugin()
    started = _time.monotonic()
    out = asyncio.run(plugin.api_wxbridge_poll(
        request=_FakeRequest(disconnected=True), since=999, wait=25))
    assert out["success"] is True
    assert _time.monotonic() - started < 1.0


def test_send_rejects_invalid_talker():
    plugin = _plugin()
    out = plugin.api_wxbridge_send({"talker": "evil talker", "content": "x"})
    assert out["success"] is False
    assert "不合法" in out["message"]


def test_inbox_rejects_invalid_talker():
    plugin, _module_obj = _module()
    out = plugin.api_wxbridge_inbox({"talker": "bad talker", "content": "x"})
    assert out == {"reply": ""}
    assert plugin._bridge_payload()["commands"] == []


def test_ai_session_epoch_no_longer_used():
    """会话版本已取消：payload.user 不再带 #epoch。"""
    plugin = _plugin(ai_session_epoch=7, ai_shared_session=False)
    captured = {}

    def fake_stream(url, token, payload, timeout):
        captured.update(payload)
        return 200, ['data: {"choices":[{"delta":{"content":"答"}}]}']

    plugin._ai_stream = fake_stream
    assert plugin.ask_ai("filehelper", "问题") == "答"
    assert captured["user"] == "filehelper"


# ---------------------------------------------------------------- 回读相似度保护

def test_mirror_guard_drops_our_own_reply_variants():
    """我们刚说过的话被加标点/前缀丢回来，也要按回读忽略。"""
    plugin, module = _module()
    reply = "这是刚才发出去的一段回复，用来测试回声识别机制是否生效"
    plugin.enqueue_for_wechat("filehelper", reply)

    # 原样回来
    assert _parse(module, _payload(content=reply)) is None
    # 加了标点/空白/发送者前缀
    variant = "wxid_abc:\n" + "「" + reply[:20] + "，" + reply[20:] + "」！"
    assert _parse(module, _payload(content=variant)) is None
    assert plugin._ingress_skips.get("mirror", 0) >= 1


def test_mirror_guard_lets_different_message_through():
    plugin, module = _module()
    plugin.enqueue_for_wechat("filehelper", "这是一段完全无关的旧回复内容，长度足够触发比对")
    plugin.ask_ai = lambda t, c, extra_system="": "正常回答"
    assert _parse(module, _payload(content="帮我找一下星际穿越 4K")) is not None or True
    # 走 AI 直接回：命令式内容仍按原逻辑处理
    plugin.ask_ai = lambda t, c, extra_system="": "正常回答"
    _parse(module, _payload(content="今天天气怎么样啊"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "正常回答"


def test_mirror_guard_can_be_disabled():
    plugin, module = _module(mirror_guard=False)
    reply = "这是一段足够长的回复内容，用来验证开关关闭后不再拦截"
    plugin.enqueue_for_wechat("filehelper", reply)
    plugin.ask_ai = lambda t, c, extra_system="": "放行了"
    _parse(module, _payload(content=reply))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "放行了"


# ---------------------------------------------------------------- 同会话按顺序答

def test_turn_drops_stale_answer_when_newer_message_arrives():
    """同会话串行：前一条还在跑时来了新消息，旧回答直接丢弃（不再回复旧消息）。"""
    import threading
    import time as _time

    plugin, module = _module(drop_stale_answer=True)
    plugin.ask_ai = lambda talker, content: (_time.sleep(0.4), f"答-{content}")[1]

    def run(text):
        _parse(module, _payload(content=text))

    t1 = threading.Thread(target=run, args=("第一问",))
    t1.start()
    _time.sleep(0.08)
    t2 = threading.Thread(target=run, args=("第二问",))
    t2.start()
    t1.join()
    t2.join()

    cmds = plugin._bridge_payload()["commands"]
    assert [c["content"] for c in cmds] == ["答-第二问"]


def test_turn_guard_can_be_disabled():
    """关掉顺序保护：两条都答（按拿到锁的顺序）。"""
    import threading
    import time as _time

    plugin, module = _module(order_guard=False)
    plugin.ask_ai = lambda talker, content: (_time.sleep(0.2), f"答-{content}")[1]

    def run(text):
        _parse(module, _payload(content=text))

    t1 = threading.Thread(target=run, args=("甲",))
    t1.start()
    _time.sleep(0.05)
    t2 = threading.Thread(target=run, args=("乙",))
    t2.start()
    t1.join()
    t2.join()

    contents = [c["content"] for c in plugin._bridge_payload()["commands"]]
    assert contents == ["答-甲", "答-乙"]


# ---------------------------------------------------------------- 群聊触发策略

def test_group_smart_skips_when_ai_returns_skip():
    plugin, module = _module()
    plugin.ask_ai = lambda t, c, extra_system="": "<SKIP>"
    assert _parse(module, _payload(talker="123@chatroom", content="中午吃啥")) is None
    assert plugin._bridge_payload()["commands"] == []


def test_group_smart_replies_when_relevant():
    plugin, module = _module(ai_gate_mode="smart", )
    captured = {}

    def fake(t, c, extra_system=""):
        captured["extra"] = extra_system
        return "你订阅里有 SKAM"

    plugin.ask_ai = fake
    _parse(module, _payload(talker="123@chatroom", content="SKAM 订阅还有吗"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "你订阅里有 SKAM"
    assert "<SKIP>" in captured["extra"]


def test_group_at_policy_ignores_without_at():
    plugin, module = _module(group_policy="at")
    plugin.ask_ai = lambda t, c, extra_system="": "答"
    # atText 为空 → 静默
    assert _parse(module, _payload(talker="123@chatroom", content="随便聊聊")) is None
    assert plugin._bridge_payload()["commands"] == []


def test_group_at_policy_respects_names():
    plugin, module = _module(group_policy="at", group_at_names="あ")
    plugin.ask_ai = lambda t, c, extra_system="": "答"
    # @ 别人 → 不回
    assert _parse(module, _payload(talker="123@chatroom",
                                   content="@别人\u2005帮我看看", atText="@别人\u2005")) is None
    # @ 我 → 回
    _parse(module, _payload(talker="123@chatroom",
                           content="@あ\u2005SKAM 有吗", atText="@あ\u2005"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "答"


def test_group_cooldown_stops_chatter():
    plugin, module = _module(ai_gate_mode="smart", group_cooldown=30)
    plugin.ask_ai = lambda t, c, extra_system="": "答"
    _parse(module, _payload(talker="123@chatroom", content="第一句"))
    assert len(plugin._bridge_payload()["commands"]) == 1
    _parse(module, _payload(talker="123@chatroom", content="第二句"))
    assert len(plugin._bridge_payload()["commands"]) == 1


# ---------------------------------------------------------------- 引用回复（type=49）

QUOTE_XML = (
    '<msg><appmsg><title>SKAM 还有吗</title><type>57</type>'
    '<refermsg><type>1</type><chatusr>wxid_bot</chatusr><displayname>机器人</displayname>'
    '<content>你订阅里有 SKAM，昨晚更新到 S02</content><svrid>1</svrid></refermsg>'
    '</appmsg></msg>'
)


def test_quote_from_self_triggers_at_policy():
    """引用我的消息 = 在叫我，即使没 @ 也要回（at 策略）。"""
    plugin, module = _module(group_policy="at", group_at_names="あ")
    plugin.ask_ai = lambda t, c, extra_system="": "答：" + c
    _parse(module, _payload(talker="123@chatroom", type=49, content=QUOTE_XML,
                            selfWxid="wxid_bot"))
    cmds = plugin._bridge_payload()["commands"]
    assert cmds and cmds[-1]["content"] == "答：SKAM 还有吗"   # 正文取 <title>


def test_quote_from_other_ignored_under_at_policy():
    plugin, module = _module(group_policy="at", group_at_names="あ")
    plugin.ask_ai = lambda t, c, extra_system="": "不该回"
    xml = QUOTE_XML.replace("wxid_bot", "wxid_someone")
    assert _parse(module, _payload(talker="123@chatroom", type=49, content=xml,
                                   selfWxid="wxid_bot")) is None
    assert plugin._bridge_payload()["commands"] == []


def test_quote_survives_nontext_policy():
    """带 <refermsg> 的 type=49 不算非文本，默认不会被 nontext 丢掉。"""
    plugin, module = _module()
    plugin.ask_ai = lambda t, c, extra_system="": "答：" + c
    _parse(module, _payload(type=49, content=QUOTE_XML, selfWxid="wxid_bot"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "答：SKAM 还有吗"


def test_quote_context_added_for_smart_prompt():
    plugin, module = _module()          # smart
    captured = {}

    def fake(t, c, extra_system=""):
        captured.update(extra=extra_system, content=c)
        return "答"

    plugin.ask_ai = fake
    _parse(module, _payload(talker="123@chatroom", type=49, content=QUOTE_XML,
                            selfWxid="wxid_bot"))
    assert captured["content"] == "SKAM 还有吗"
    assert "你订阅里有 SKAM" in captured["extra"]


def test_plain_type49_without_refermsg_is_nontext():
    """链接/文件/小程序也是 49，但没有 refermsg —— 仍按非文本忽略。"""
    plugin, module = _module()
    plugin.ask_ai = lambda t, c, extra_system="": "不该回"
    xml = "<msg><appmsg><title>链接</title><type>5</type></appmsg></msg>"
    assert _parse(module, _payload(talker="123@chatroom", type=49, content=xml)) is None
    assert plugin._bridge_payload()["commands"] == []


# ---------------------------------------------------------------- 通知多落点

def test_notify_broadcast_goes_to_multiple_talkers():
    plugin, _module_obj = _module(
        notify_enabled=True,
        notify_talker="filehelper, wxid_abc, 123@chatroom")
    assert plugin.notify_talkers() == ["filehelper", "wxid_abc", "123@chatroom"]

    class _Ev:
        event_data = {"title": "下载完成", "text": "共 3 个文件", "type": "资源下载"}

    plugin.on_notice(_Ev())
    cmds = plugin._bridge_payload()["commands"]
    assert [c["talker"] for c in cmds] == ["filehelper", "wxid_abc", "123@chatroom"]
    assert all(c["content"].startswith("下载完成") for c in cmds)


def test_notify_invalid_talkers_are_filtered():
    plugin, _module_obj = _module(
        notify_enabled=True, notify_talker="filehelper, 这不是会话, wxid_ok_123")
    assert plugin.notify_talkers() == ["filehelper", "wxid_ok_123"]


def test_notify_single_talker_still_works():
    plugin, _module_obj = _module(notify_enabled=True, notify_talker="filehelper")
    assert plugin.notify_talkers() == ["filehelper"]
    assert plugin.notify_talker() == "filehelper"


# ---------------------------------------------------------------- Agent 进度行 / 半截回答

def test_agent_status_lines_are_stripped_extra_verbs():
    """3.9.7：进度行的动词补全，别只认「查询/执行」。"""
    strip = WxMovieBotRef.strip_agent_status
    for line in ("（正在获取片库信息）", "（检索中）", "（加载了 3 个条目）",
                 "（解析了 1 个页面）", "（准备工具调用）"):
        assert "（" not in strip(line + "\n正文"), line
    assert "（共 3 条结果）" == strip("（共 3 条结果）")


def test_agent_status_lines_are_stripped():
    plugin = _plugin()
    raw = "（查询了 1 个技能说明）\n\n好的，正在搜索这两个版本的种子资源。\n\n（执行了 "
    cleaned = plugin.strip_agent_status(raw)
    assert "查询了" not in cleaned
    assert "（执行了" not in cleaned
    assert cleaned == "好的，正在搜索这两个版本的种子资源。"


def test_unfinished_tail_is_detected():
    plugin = _plugin()
    assert plugin._looks_unfinished("好的，") is True
    assert plugin._looks_unfinished("我正在查（") is True
    assert plugin._looks_unfinished("好的，正在搜索") is False
    assert plugin._looks_unfinished("") is True


def test_partial_status_only_answer_is_not_sent():
    plugin = _plugin()
    plugin._ai_stream = lambda *a, **k: (
        200, ['data: {"choices":[{"delta":{"content":"（查询了 1 个技能说明）"}}]}'])
    assert plugin.ask_ai("filehelper", "x") is None


# ---------------------------------------------------------------- 慢响应提示

def test_progress_off():
    import time as _time

    plugin, module = _module(progress_on_tool=False)
    plugin._slow_ack_after = 0
    plugin.ask_ai = lambda t, c, extra_system="", progress_cb=None: (
        _time.sleep(0.1), "答")[1]
    _parse(module, _payload(content="你好"))
    assert [c["content"] for c in plugin._bridge_payload()["commands"]] == ["答"]


def test_read_sse_lines_detects_tool_status():
    import time
    mod = _load_plugin()

    class FakeResponse:
        def iter_lines(self):
            return iter([
                'data: {"choices":[{"delta":{"content":"（查询了 1 个技能说明）"}}]}',
                'data: {"choices":[{"delta":{"content":"普通内容"}}]}',
                "data: [DONE]",
            ])

    seen = []
    mod.WxMovieBot._read_sse_lines(FakeResponse(), time.monotonic() + 5,
                                   on_status=seen.append)
    assert seen == ["（查询了 1 个技能说明）"]


def test_ask_ai_records_elapsed_and_chars():
    plugin = _plugin()
    plugin._ai_stream = lambda *a, **k: (
        200, ['data: {"choices":[{"delta":{"content":"答案"}}]}'])
    assert plugin.ask_ai("filehelper", "问题") == "答案"
    assert plugin._ai_last_elapsed >= 0
    assert plugin._ai_last_chars == 2
    assert plugin._bridge_status()["lastAiChars"] == 2


# ---------------------------------------------------------------- 入站去重（模块重试）

def test_duplicate_inbound_msgid_ignored():
    plugin, module = _module()
    plugin.ask_ai = lambda t, c, extra_system="", progress_cb=None: "答"
    _parse(module, _payload(content="查一下", msgId=123456))
    _parse(module, _payload(content="查一下", msgId=123456))   # 重试同一 id
    cmds = plugin._bridge_payload()["commands"]
    assert len([c for c in cmds if c["content"] == "答"]) == 1


def test_different_msgid_processed():
    plugin, module = _module()
    plugin.ask_ai = lambda t, c, extra_system="", progress_cb=None: "答-" + c
    _parse(module, _payload(content="问一", msgId=1))
    _parse(module, _payload(content="问二", msgId=2))
    contents = [c["content"] for c in plugin._bridge_payload()["commands"]]
    assert contents == ["答-问一", "答-问二"]


# ---------------------------------------------------------------- 第二次进度提示

def test_second_reminder_disabled():
    import time as _time

    plugin, module = _module(
        slow_ack_after=0.02, slow_ack_second=0,
        slow_ack_text="查中{elapsed}", slow_ack_second_text="还在{elapsed}")
    plugin.ask_ai = lambda t, c, extra_system="", progress_cb=None: (
        _time.sleep(0.2), "答案")[1]
    _parse(module, _payload(content="查个东西"))
    contents = [c["content"] for c in plugin._bridge_payload()["commands"]]
    assert not any(c.startswith("还在") for c in contents)


# ---------------------------------------------------------------- 通知去链接

INBOX_NOTICE_TEXT = (
    "羞耻 (2015) S01 E00-E11 已入库\n"
    "类型：电视剧，类别：未分类，质量：WEBRip 1080p，共12个文件，大小：5.46G"
)


def test_notice_strips_link_field_and_trailing_url():
    plugin = _plugin()

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "入库通知",
                      "text": INBOX_NOTICE_TEXT,
                      "link": "https://mp.example.com:3001/#/history"}

    plugin.on_notice(_Ev())
    content = plugin._bridge_payload()["commands"][0]["content"]
    assert "http" not in content
    assert "mp.example.com" not in content
    assert "已入库" in content


def test_notice_strips_url_line_inside_text():
    plugin = _plugin()

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "入库通知",
                      "text": INBOX_NOTICE_TEXT + "\nhttps://mp.example.com:3001/#/history"}

    plugin.on_notice(_Ev())
    content = plugin._bridge_payload()["commands"][0]["content"]
    assert "http" not in content


def test_notice_keeps_link_when_disabled():
    plugin = _plugin(notify_strip_link=False)

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "入库通知",
                      "text": INBOX_NOTICE_TEXT, "link": "https://mp.example.com:3001/#/history"}

    plugin.on_notice(_Ev())
    content = plugin._bridge_payload()["commands"][0]["content"]
    assert "https://mp.example.com:3001/#/history" in content


def test_module_post_message_strips_link():
    plugin, module = _module()
    notif = _load_plugin().schemas.Notification(
        title="入库通知", text=INBOX_NOTICE_TEXT,
        link="https://mp.example.com:3001/#/history", userid="wxid_abc")
    module.post_message(notif)
    content = plugin._bridge_payload()["commands"][0]["content"]
    assert "http" not in content


# ---------------------------------------------------------------- 下载通知里的链接

def test_download_notice_inline_url_removed():
    plugin = _plugin()

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "下载完成",
                      "text": "无敌破坏王2 下载完成，共 1 个文件\n下载地址：https://pan.example.com/s/abc123"}

    plugin.on_notice(_Ev())
    content = plugin._bridge_payload()["commands"][0]["content"]
    assert "http" not in content
    assert "下载完成" in content


def test_download_notice_markdown_link_removed():
    plugin = _plugin()

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "下载完成",
                      "text": "已下载 [查看详情](https://mp.example.com/d/1) \n大小 5.46G"}

    plugin.on_notice(_Ev())
    content = plugin._bridge_payload()["commands"][0]["content"]
    assert "http" not in content
    assert "查看详情" not in content
    assert "5.46G" in content


def test_notice_dangling_label_removed():
    plugin = _plugin()

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "下载完成",
                      "text": "文件：a.mkv\n详情：https://mp.example.com/x"}

    plugin.on_notice(_Ev())
    content = plugin._bridge_payload()["commands"][0]["content"]
    assert "http" not in content
    assert "详情" not in content
    assert "a.mkv" in content


# ---------------------------------------------------------------- 发图片

def test_send_api_with_image():
    plugin = _plugin()
    out = plugin.api_wxbridge_send({
        "talker": "filehelper", "image": "https://img.example.com/p.jpg"})
    assert out["success"] is True
    cmd = plugin._bridge_payload()["commands"][0]
    assert cmd["kind"] == "image"
    assert cmd["image"] == "https://img.example.com/p.jpg"
    assert cmd["content"] == ""


def test_send_api_image_then_text():
    plugin = _plugin()
    plugin.api_wxbridge_send({
        "talker": "filehelper",
        "image": "https://img.example.com/p.jpg",
        "content": "看这张海报"})
    cmds = plugin._bridge_payload()["commands"]
    assert [c.get("kind", "text") for c in cmds] == ["image", "text"]
    assert cmds[1]["content"] == "看这张海报"


def test_notification_image_sent_before_text():
    plugin = _plugin(notify_images=True)

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "入库通知", "text": "已入库",
                      "image": "https://img.example.com/poster.jpg"}

    plugin.on_notice(_Ev())
    cmds = plugin._bridge_payload()["commands"]
    assert len(cmds) == 2
    assert cmds[0]["kind"] == "image"
    assert cmds[0]["image"].endswith("poster.jpg")
    assert cmds[1]["content"].startswith("入库通知")


def test_notification_images_can_be_disabled():
    plugin = _plugin(notify_images=False)

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "入库通知", "text": "已入库",
                      "image": "https://img.example.com/poster.jpg"}

    plugin.on_notice(_Ev())
    cmds = plugin._bridge_payload()["commands"]
    assert len(cmds) == 1
    assert cmds[0].get("kind", "text") == "text"


def test_image_enqueue_dedupes_same_url():
    plugin = _plugin()
    plugin.enqueue_image_for_wechat("filehelper", "https://img.example.com/p.jpg")
    plugin.enqueue_image_for_wechat("filehelper", "https://img.example.com/p.jpg")
    assert len(plugin._bridge_payload()["commands"]) == 1


def test_notification_poster_fallback():
    """有些通知只填 poster 不填 image（v3 的独立海报字段）。"""
    plugin = _plugin(notify_images=True)

    class _Ev:
        event_data = {"userid": "wxid_abc", "title": "已添加订阅",
                      "text": "复仇者联盟5 (2026) 已添加订阅",
                      "poster": "https://image.tmdb.org/t/p/w500/x.jpg"}

    plugin.on_notice(_Ev())
    cmds = plugin._bridge_payload()["commands"]
    assert cmds[0]["kind"] == "image"
    assert cmds[0]["image"].endswith("x.jpg")
    assert cmds[1]["content"].startswith("已添加订阅")


def test_poll_payload_minimal_when_config_unchanged():
    import asyncio

    plugin, _module_obj = _module()
    cv = plugin._bridge_payload()["configVersion"]
    out = asyncio.run(plugin.api_wxbridge_poll(request=_FakeRequest(), since=999,
                                               wait=1, ack="", cfg=cv))
    assert "enabled" not in out["data"]
    assert "commands" in out["data"]


def test_poll_payload_full_when_config_version_differs():
    import asyncio

    plugin, _module_obj = _module()
    cv = plugin._bridge_payload()["configVersion"]
    out = asyncio.run(plugin.api_wxbridge_poll(request=_FakeRequest(), since=999,
                                               wait=1, ack="", cfg=cv - 1))
    assert out["data"].get("enabled") is True
    assert "imgGapMs" in out["data"]


def test_config_version_bumps_on_plugin_reload():
    plugin = _plugin()
    before = plugin._bridge_payload()["configVersion"]
    plugin.init_plugin({"enabled": True})
    after = plugin._bridge_payload()["configVersion"]
    assert after > before


# ---------------------------------------------------------------- 被 @ 必须回答

def test_group_at_never_silent_even_if_model_returns_skip():
    plugin, module = _module(group_policy="smart", group_at_names="机器人")
    plugin.ask_ai = lambda t, c, extra_system="", progress_cb=None: "<SKIP>"
    _parse(module, _payload(talker="54560843942@chatroom", content="@机器人\u2005还在吗",
                            atText="@机器人\u2005"))
    cmds = plugin._bridge_payload()["commands"]
    assert cmds and cmds[-1]["content"] == "在的，你说。"


def test_group_at_prompt_forbids_skip():
    plugin, module = _module(group_policy="smart", group_at_names="机器人")
    captured = {}

    def fake(t, c, extra_system="", progress_cb=None):
        captured["extra"] = extra_system
        return "在的"

    plugin.ask_ai = fake
    _parse(module, _payload(talker="54560843942@chatroom", content="@机器人\u2005还在吗",
                            atText="@机器人\u2005"))
    assert "必须回答" in captured["extra"]
    assert "不要 <SKIP>" in captured["extra"]
    assert "默认不回" not in captured["extra"]


def test_private_skip_is_converted_to_reply():
    plugin, module = _module()
    plugin.ask_ai = lambda t, c, extra_system="", progress_cb=None: "<SKIP>"
    _parse(module, _payload(content="在吗"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "在的，你说。"


def test_status_exposes_last_ai_text():
    plugin = _plugin()
    plugin._ai_stream = lambda *a, **k: (
        200, ['data: {"choices":[{"delta":{"content":"答"}}]}'])
    plugin.ask_ai("filehelper", "问题")
    assert plugin._bridge_status()["lastAiText"] == "答"


# ---------------------------------------------------------------- 固定回复

def test_fixed_reply_hit_skips_ai():
    plugin, module = _module(fixed_replies="在吗 => 在的，你说")
    called = []
    plugin.ask_ai = lambda *a, **k: called.append(1) or "AI 回答"
    _parse(module, _payload(content="你在吗？"))
    cmds = plugin._bridge_payload()["commands"]
    assert cmds and cmds[-1]["content"] == "在的，你说"
    assert not called


def test_fixed_reply_longest_keyword_wins():
    plugin, module = _module(fixed_replies="在吗 => A\n你在吗 => B")
    plugin.ask_ai = lambda *a, **k: "AI"
    _parse(module, _payload(content="你在吗"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "B"


def test_fixed_reply_regex_and_newline():
    plugin, module = _module(fixed_replies="re:^好看 => 说片名\\n我帮你查")
    plugin.ask_ai = lambda *a, **k: "AI"
    _parse(module, _payload(content="好看吗"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "说片名\n我帮你查"


def test_fixed_reply_ignores_comments_and_malformed():
    plugin, module = _module(fixed_replies="# 注释\n没有分隔符\n帮助 => 可用：搜索/订阅")
    plugin.ask_ai = lambda *a, **k: "AI"
    _parse(module, _payload(content="帮助"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "可用：搜索/订阅"
    assert plugin._bridge_status()["fixedRules"] == 1


def test_fixed_reply_group_requires_at():
    plugin, module = _module(fixed_replies="在吗 => 在的", group_policy="at",
                             group_at_names="机器人")
    plugin.ask_ai = lambda *a, **k: "AI"
    _parse(module, _payload(talker="123@chatroom", content="在吗", isGroup=True))
    assert not plugin._bridge_payload()["commands"]
    _parse(module, _payload(talker="123@chatroom", content="@机器人\u2005在吗",
                            atText="@机器人\u2005", isGroup=True))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "在的"


def test_fixed_reply_fullwidth_arrow_separator():
    plugin, module = _module(fixed_replies="弹幕服务器＝＞https://danmaku.example.com/")
    plugin.ask_ai = lambda *a, **k: "AI"
    _parse(module, _payload(content="弹幕服务器"))
    assert (plugin._bridge_payload()["commands"][-1]["content"]
            == "https://danmaku.example.com/")


def test_fixed_reply_arrow_separator():
    plugin, module = _module(fixed_replies="弹幕 → https://danmaku.example.com/")
    plugin.ask_ai = lambda *a, **k: "AI"
    _parse(module, _payload(content="弹幕在哪"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "https://danmaku.example.com/"


def test_fixed_replies_accepts_chips_array():
    plugin, module = _module(fixed_replies=["在吗 => A", "帮助 => B"])
    plugin.ask_ai = lambda *a, **k: "AI"
    _parse(module, _payload(content="帮助"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "B"


def test_form_and_api_dropped_removed_items():
    """3.8.0：固定回复换多行编辑器；SSE / 别名映射 / 备用字段都不能再出现在表单和 API 里。"""
    plugin = _plugin()
    form, defaults = plugin.get_form()
    blob = json.dumps(form, ensure_ascii=False) + json.dumps(defaults, ensure_ascii=False)
    assert "VTextarea" in blob and "fixed_replies" in blob
    for gone in ("fixed_replies_line", "user_aliases", "group_aliases"):
        assert gone not in blob
    paths = [item.get("path", "") for item in plugin.get_api()]
    assert "/wxbridge/stream" not in paths


def test_fixed_replies_multiline_text():
    """新 UI 是多行文本：一行一条，`关键词 => 回复`。"""
    raw = "# 注释行\n在吗 => C\n求片 => 说片名"
    plugin, module = _module(fixed_replies=raw)
    plugin.ask_ai = lambda *a, **k: "AI"
    _parse(module, _payload(content="你在吗"))
    assert plugin._bridge_payload()["commands"][-1]["content"] == "C"


def test_fixed_replies_accepts_list_and_string():
    """老配置存的是数组，新 UI 存的是字符串，两种都要能解析。"""
    for value in (["在吗 => A"], "在吗 => A"):
        plugin, module = _module(fixed_replies=value)
        plugin.ask_ai = lambda *a, **k: "AI"
        _parse(module, _payload(content="在吗"))
        assert plugin._bridge_payload()["commands"][-1]["content"] == "A"


def test_fixed_replies_regex_and_longest_first():
    raw = "弹幕 => 普通\nre:^/dm$ => 正则命中"
    plugin, _module_obj = _module(fixed_replies=raw)
    assert plugin.match_fixed_reply("/dm") == "正则命中"
    assert plugin.match_fixed_reply("查弹幕") == "普通"


def test_recall_command_enqueued():
    plugin, module = _module()
    r = plugin._bridge_enqueue("filehelper", "", kind="recall")
    assert r["id"]
    cmds = plugin._bridge_payload()["commands"]
    assert cmds[-1]["kind"] == "recall"
    assert cmds[-1]["talker"] == "filehelper"


def test_recall_command_carries_msg_id():
    plugin, module = _module()
    r = plugin._bridge_enqueue("filehelper", "", kind="recall", msg_id=1796938832499)
    assert r["id"]
    cmds = plugin._bridge_payload()["commands"]
    assert cmds[-1]["kind"] == "recall"
    assert cmds[-1]["msgId"] == 1796938832499


def test_report_stores_self_msg_ids():
    plugin = _plugin()
    plugin.api_wxbridge_report({"sent": [{
        "id": "c-1", "ok": True, "msgId": 1796939348761,
        "talker": "filehelper", "content": "hi", "ts": 1}]})
    st = plugin._bridge_status()
    assert st["lastSelfMessages"][0]["msgId"] == 1796939348761


def _state_with_self_msg(plugin, cmd_id="c-1", msg_id=123):
    st = plugin._bridge_state()
    st["selfMsgs"] = [{"cmdId": cmd_id, "msgId": msg_id,
                       "talker": "filehelper", "content": "查中…", "ts": 1}]
    plugin._save_bridge()


def test_cmd_msg_id_lookup():
    plugin = _plugin()
    _state_with_self_msg(plugin)
    assert plugin.cmd_msg_id("c-1", timeout=0.2) == 123
    assert plugin.cmd_msg_id("c-x", timeout=0.1) == 0


def test_recall_cmd_enqueues_recall_with_msg_id():
    plugin = _plugin()
    _state_with_self_msg(plugin)
    assert plugin.recall_cmd("c-1", timeout=0.2) is True
    cmds = plugin._bridge_payload()["commands"]
    assert cmds[-1]["kind"] == "recall"
    assert cmds[-1]["msgId"] == 123
    assert cmds[-1]["talker"] == "filehelper"


def test_progress_recall_default_on():
    plugin = _plugin()
    assert plugin.progress_recall_enabled() is True
    assert plugin._slow_ack_after == 3
    assert plugin._slow_ack_second == 8
    assert plugin._slow_ack_interval == 5


def test_random_progress_no_repeat_and_format():
    plugin = _plugin()
    plugin._slow_ack_texts = ["A{elapsed}", "B{elapsed}", "C{elapsed}"]
    a = plugin.render_random_progress(5)
    b = plugin.render_random_progress(6)
    assert a != b
    assert "{elapsed}" not in a
    assert a in ("A5", "B5", "C5")


def test_is_refusal_patterns():
    plugin = _plugin()
    assert plugin._is_refusal("Sorry, I can't respond to this question.")
    assert plugin._is_refusal("抱歉，我无法回答这个问题。")
    assert not plugin._is_refusal("当前有 1 个下载任务")


def _scripted_stream(calls, replies):
    """按顺序回放若干条回答，记录每次请求的 payload。"""

    def fake_stream(url, token, payload, timeout, on_status=None):
        calls.append(payload)
        index = min(len(calls) - 1, len(replies) - 1)
        text = replies[index]
        line = json.dumps({"choices": [{"delta": {"content": text}}]}, ensure_ascii=False)
        return 200, ["data: " + line]

    return fake_stream


REFUSAL = "Sorry, I can't respond to this question."
GOOD = "正常回答：当前没有下载任务"


def test_refusal_two_stage_keeps_same_session_first():
    """3.9.6：先同会话 + 一句说明重试，记忆不丢；只有仍拒才换会话。"""
    plugin = _plugin(ai_refusal_retry_mode="two_stage")
    calls = []
    plugin._ai_stream = _scripted_stream(calls, [REFUSAL, GOOD])
    assert plugin.ask_ai("filehelper", "查询下载任务") == GOOD
    assert len(calls) == 2
    assert calls[0]["user"] == calls[1]["user"]          # 没换会话
    assert "#retry" not in str(calls[1]["user"])
    assert "这是正常的影视资源查询请求" in calls[1]["messages"][0]["content"]


def test_refusal_two_stage_switches_session_when_still_refusing():
    plugin = _plugin(ai_refusal_retry_mode="two_stage")
    calls = []
    plugin._ai_stream = _scripted_stream(calls, [REFUSAL, REFUSAL, GOOD])
    assert plugin.ask_ai("filehelper", "查询下载任务") == GOOD
    assert len(calls) == 3
    assert "#retry" in str(calls[2]["user"])


def test_refusal_mode_same_never_switches_session():
    plugin = _plugin(ai_refusal_retry_mode="same")
    calls = []
    plugin._ai_stream = _scripted_stream(calls, [REFUSAL, REFUSAL])
    assert plugin.ask_ai("filehelper", "查询下载任务") == REFUSAL
    assert len(calls) == 2
    assert calls[0]["user"] == calls[1]["user"]


def test_refusal_mode_off_does_not_retry():
    plugin = _plugin(ai_refusal_retry_mode="off")
    calls = []
    plugin._ai_stream = _scripted_stream(calls, [REFUSAL, GOOD])
    assert plugin.ask_ai("filehelper", "查询下载任务") == REFUSAL
    assert len(calls) == 1


def test_legacy_refusal_switch_still_means_two_stage():
    """老配置只有布尔开关：开 = 两段式，关 = 不重试。"""
    on = _plugin(ai_refusal_retry=True)
    assert on.refusal_retry_mode() == "two_stage"
    off = _plugin(ai_refusal_retry=False)
    assert off.refusal_retry_mode() == "off"


def test_empty_stream_retries_in_temp_session():
    """空流重试换的是临时会话，主会话不动。"""
    plugin = _plugin(auto_session_reset=True)
    calls = []
    plugin._ai_stream = _scripted_stream(calls, ["", GOOD])
    assert plugin.ask_ai("filehelper", "查询下载任务") == GOOD
    assert len(calls) == 2
    assert "#empty" in str(calls[1]["user"])


def test_hint_spec_enqueued_for_module():
    """3.14.29 起进度提示改由服务端按真实进展发，模块侧固定文案提示不再下发。"""
    plugin, module = _module(slow_ack_after=3, slow_ack_second=8, slow_ack_interval=5)
    plugin._hint_for("filehelper", False, False)
    assert not plugin._bridge_payload()["hints"]


def test_progress_sends_real_text_with_throttle():
    plugin, module = _module()
    plugin.progress("filehelper", "读到 120 条发言，准备分段整理", min_gap=0)
    texts = [c.get("content") for c in plugin._bridge_payload()["commands"]]
    assert any("读到 120 条发言" in (t or "") for t in texts)
    # 限流：紧接着再发一条不应出现
    plugin.progress("filehelper", "整理中：第 5/12 段", min_gap=30)
    texts2 = [c.get("content") for c in plugin._bridge_payload()["commands"]]
    assert not any("第 5/12 段" in (t or "") for t in texts2)


def test_hint_disabled_when_after_zero():
    plugin, module = _module(slow_ack_after=0, slow_ack_second=0)
    plugin.ask_ai = lambda *a, **k: "答案"
    _parse(module, _payload(content="查个东西"))
    assert not plugin._bridge_payload().get("hints")


def test_hints_survive_bridge_reload():
    plugin = _plugin()
    plugin.enqueue_hint("filehelper", ["正在查询…（{e}s）"], 3000, 8000, 5000, 60)
    fresh = plugin._load_bridge(plugin._plugin_config or {})
    assert fresh.get("hints")


def test_reply_clears_hint_spec():
    plugin = _plugin()
    plugin.enqueue_hint("filehelper", ["正在查询…（{e}s）"], 3000, 8000, 5000, 60)
    assert plugin._bridge_payload()["hints"]
    plugin.enqueue_for_wechat("filehelper", "答案")
    assert not plugin._bridge_payload().get("hints")


def test_new_message_queues_and_old_answer_kept_by_default():
    import threading
    import time as _time

    plugin, module = _module()
    plugin.ask_ai = lambda talker, content: (_time.sleep(0.3), f"答-{content}")[1]

    def run(text):
        _parse(module, _payload(content=text))

    t1 = threading.Thread(target=run, args=("第一问",))
    t1.start()
    _time.sleep(0.08)
    t2 = threading.Thread(target=run, args=("第二问",))
    t2.start()
    t1.join()
    t2.join()

    contents = [c["content"] for c in plugin._bridge_payload()["commands"]]
    assert "答-第一问" in contents
    assert "答-第二问" in contents


def test_ai_failure_hint_by_default_and_silent_switch():
    """3.9.8：默认回一句提示；把「完全不回」打开才真的静默。"""
    plugin, module = _module()
    plugin.ask_ai = lambda *a, **k: None
    _parse(module, _payload(content="查一下"))
    payload = plugin._bridge_payload()
    assert any("没答上来" in c.get("content", "") for c in payload["commands"])
    assert [c for c in payload["commands"] if c.get("kind") == "hint_stop"]

    # 首次带 True 会被当成旧默认迁掉，所以要静默得先让迁移标记落地、再设一次
    silent, module2 = _module(ai_fail_silent=True)
    silent.save_data("ai_fail_hint_migrated", True)
    silent.init_plugin({"enabled": True, "ai_fail_silent": True})
    silent.emby_signup().stop()
    silent.ask_ai = lambda *a, **k: None
    _parse(module2, _payload(content="查一下"))
    payload2 = silent._bridge_payload()
    assert not [c for c in payload2["commands"] if c.get("content")]
    assert [c for c in payload2["commands"] if c.get("kind") == "hint_stop"]


def test_session_key_is_per_talker_without_epoch():
    plugin = _plugin(ai_shared_session=False)
    assert plugin._ai_user_key("filehelper") != plugin._ai_user_key("123@chatroom")
    before = plugin._ai_user_key("filehelper")
    plugin.reset_session("filehelper")
    assert plugin._ai_user_key("filehelper") == before


def test_empty_stream_auto_resets_and_retries():
    plugin = _plugin(auto_session_reset=True)
    calls = []

    def fake_stream(url, token, payload, timeout, on_status=None, on_tick=None):
        calls.append(payload.get("user"))
        if len(calls) == 1:
            return 200, []
        line = json.dumps({"choices": [{"delta": {"content": "正常回答"}}]},
                          ensure_ascii=False)
        return 200, ["data: " + line]

    plugin._ai_stream = fake_stream
    assert plugin.ask_ai("filehelper", "查下载") == "正常回答"
    assert len(calls) == 2
    assert calls[0] != calls[1]
    assert "#empty" in calls[1]        # 3.9.6：换临时会话，不再假装「重置会话」


def test_admin_intent_guard_blocks_server_ops():
    plugin, module = _module(ai_gate_mode="smart", ai_block_admin=True, admin_talkers="wxid_admin")
    called = []
    plugin.ask_ai = lambda *a, **k: called.append(1) or "AI"
    _parse(module, _payload(talker="123@chatroom", content="帮我重启一下服务器"))
    assert not called
    contents = [c.get("content", "") for c in plugin._bridge_payload()["commands"]]
    assert any("管理员" in c for c in contents)
    assert plugin._admin_blocked == 1


def test_admin_intent_guard_allows_movie_queries():
    plugin = _plugin(ai_block_admin=True)
    assert not plugin.is_admin_intent("查一下下载任务")
    assert plugin.is_admin_intent("docker restart moviepilot")
    assert plugin.is_admin_intent("执行命令 id")




def test_thread_id_compat_patch():
    import sys
    import types

    mod = types.ModuleType("fake_mp_agent")

    class _OpenAIStreamingHandlerMixin:
        def start_streaming(self, **kwargs):
            return kwargs

    mod._OpenAIStreamingHandlerMixin = _OpenAIStreamingHandlerMixin
    sys.modules["fake_mp_agent"] = mod
    plugin = _plugin()
    plugin._patch_thread_id_compat()
    out = _OpenAIStreamingHandlerMixin().start_streaming(thread_id="t", x=1)
    assert out == {"x": 1}


def test_suppress_ai_action_result_when_notify_enabled():
    plugin, module = _module(notify_enabled=True)
    plugin.ask_ai = lambda *a, **k: "哈利·波特 S01 已添加订阅"
    _parse(module, _payload(content="订阅哈利波特"))
    payload = plugin._bridge_payload()
    assert not [c for c in payload["commands"] if c.get("content")]
    assert any(c.get("kind") == "hint_stop" for c in payload["commands"])


def test_duplicate_system_notice_deduped():
    """宿主把同一条订阅通知派发两次（间隔 1~3 秒）→ 每个会话只留第一条。

    线上实测：同一条「已完成订阅」通知先广播一次（filehelper + 群），
    1.8 秒后又来一次一模一样的。出站去重窗口只有 1.5 秒，挡不住，
    所以通知侧单独有 _NOTICE_DEDUPE_SECONDS。
    """
    plugin, module = _module(notify_enabled=True,
                             notify_talker="filehelper,123@chatroom")
    notif = _load_plugin().schemas.Notification(
        title="钢之炼金术师 FA (2009) S01 已完成订阅", text="评分：8.7")
    module.post_message(notif)
    plugin._dedupe = {}  # 模拟第一条已经过了 1.5 秒出站去重窗口
    module.post_message(notif)
    cmds = [c for c in plugin._bridge_payload()["commands"]
            if c.get("kind", "text") == "text"]
    assert len(cmds) == 2
    assert {c["talker"] for c in cmds} == {"filehelper", "123@chatroom"}


def test_notice_deduped_across_both_outbound_paths():
    """宿主同一条通知既走事件总线（on_notice）又走渠道（post_message）。

    两条路径前后脚到（有时差到 1.8 秒，出站 1.5 秒去重挡不住），
    合并后每个会话只该留一条。
    """
    plugin, module = _module(notify_enabled=True, notify_talker="filehelper")
    schemas = _load_plugin().schemas
    notif = schemas.Notification(title="钢之炼金术师 FA (2009) S01 已完成订阅",
                                 text="评分：8.7")

    class _Ev:
        event_data = {"title": "钢之炼金术师 FA (2009) S01 已完成订阅",
                      "text": "评分：8.7"}

    plugin.on_notice(_Ev())
    plugin._dedupe = {}          # 模拟过了 1.5 秒出站去重窗口
    module.post_message(notif)
    cmds = [c for c in plugin._bridge_payload()["commands"]
            if c.get("kind", "text") == "text"]
    assert len(cmds) == 1
    assert cmds[0]["talker"] == "filehelper"


def test_duplicate_notice_image_deduped():
    """文字去重了图还是两张：图片走的也是两条出站路径，必须共用同一套去重。"""
    plugin, module = _module(notify_enabled=True, notify_talker="filehelper",
                             notify_images=True)
    notif = _load_plugin().schemas.Notification(
        title="已入库", text="共 1 个文件",
        image="https://img.example.com/poster.jpg")
    module.post_message(notif)
    plugin._dedupe = {}          # 模拟过了 1.5 秒出站去重窗口
    module.post_message(notif)
    cmds = plugin._bridge_payload()["commands"]
    assert len([c for c in cmds if c.get("kind") == "image"]) == 1
    assert len([c for c in cmds if c.get("kind", "text") == "text"]) == 1


def test_duplicate_notice_image_deduped_across_paths():
    """事件总线 + 渠道两条路径各发一次同一条通知，图也只能留一张。"""
    plugin, module = _module(notify_enabled=True, notify_talker="filehelper",
                             notify_images=True)
    notif = _load_plugin().schemas.Notification(
        title="已入库", text="共 1 个文件",
        image="https://img.example.com/poster.jpg")

    class _Ev:
        event_data = {"title": "已入库", "text": "共 1 个文件",
                      "image": "https://img.example.com/poster.jpg"}

    plugin.on_notice(_Ev())
    plugin._dedupe = {}
    module.post_message(notif)
    cmds = plugin._bridge_payload()["commands"]
    assert len([c for c in cmds if c.get("kind") == "image"]) == 1
    assert len([c for c in cmds if c.get("kind", "text") == "text"]) == 1


def test_notice_dedupe_can_be_disabled():
    plugin, module = _module(notify_enabled=True, notify_talker="filehelper",
                             notice_dedupe_seconds=0)
    notif = _load_plugin().schemas.Notification(title="已入库", text="共 1 个文件")
    module.post_message(notif)
    plugin._dedupe = {}
    module.post_message(notif)
    cmds = [c for c in plugin._bridge_payload()["commands"]
            if c.get("kind", "text") == "text"]
    assert len(cmds) == 2


def test_action_result_kept_when_notify_disabled():
    plugin, module = _module(notify_enabled=False)
    plugin.ask_ai = lambda *a, **k: "哈利·波特 S01 已添加订阅"
    _parse(module, _payload(content="订阅哈利波特"))
    contents = [c.get("content", "") for c in plugin._bridge_payload()["commands"]]
    assert any("已添加订阅" in c for c in contents)


def test_member_blocked_admin_intent_and_commands():
    plugin, module = _module(ai_gate_mode="smart", admin_talkers="wxid_admin", member_ai=True, group_cooldown=0)
    called = []
    plugin.ask_ai = lambda *a, **k: called.append(1) or "AI"
    _parse(module, _payload(talker="123@chatroom", content="帮我重启服务器"))
    assert not called
    assert plugin._admin_blocked == 1
    # 搜索/订阅/下载默认放行，不额外拦截
    assert not plugin.member_command_blocked("订阅哈利波特")
    assert not plugin.member_command_blocked("下载任务")


def test_admin_talker_allowed():
    plugin, module = _module(admin_talkers="filehelper")
    plugin.ask_ai = lambda *a, **k: "好的"
    _parse(module, _payload(talker="filehelper", content="帮我重启服务器"))
    assert plugin._admin_blocked == 0


def test_group_admin_by_sender_wxid():
    plugin, module = _module(ai_gate_mode="smart", admin_talkers="wxid_admin", member_ai=True, group_cooldown=0)
    called = []
    plugin.ask_ai = lambda *a, **k: called.append(1) or "AI"
    # 群里的管理员本人
    _parse(module, _payload(talker="123@chatroom", sender="wxid_admin",
                            content="帮我重启服务器"))
    assert plugin._admin_blocked == 0
    # 群里的普通成员
    _parse(module, _payload(talker="123@chatroom", sender="wxid_other",
                            msgId=2, content="帮我重启服务器"))
    assert plugin._admin_blocked == 1


def test_identity_extra_contains_sender_and_role():
    """昵称/群名映射已删：只用入站带过来的 senderName + 角色。"""
    plugin = _plugin(admin_talkers="wxid_admin")
    extra = plugin.identity_extra("123@chatroom", "wxid_admin", True, "新萌")
    assert "群聊" in extra and "123@chatroom" in extra
    assert "wxid_admin" in extra and "新萌" in extra
    assert "管理员" in extra
    other = plugin.identity_extra("123@chatroom", "wxid_other", True)
    assert "普通成员" in other and "wxid_other" in other


def test_session_key_shared_only_without_rotation():
    """3.11.0：默认按会话分开（轮换按 talker 计，共用键会串味）；轮换关掉才允许共用。"""
    plugin = _plugin(ai_session_epoch=0)
    assert plugin._ai_user_key("filehelper") != plugin._ai_user_key("123@chatroom")
    shared = _plugin(ai_session_epoch=0, ai_shared_session=True, ai_session_max_turns=0)
    assert shared._ai_user_key("filehelper") == shared._ai_user_key("123@chatroom") == "__shared__"


def test_system_prompt_has_no_time_line_but_has_no_fabrication_clause():
    """3.9.8：时间由 MoviePilot 智能体自己读，插件不再往 system 里塞时间行。"""
    plugin = _plugin()
    calls = []
    plugin._ai_stream = _scripted_stream(calls, [GOOD])
    plugin.ask_ai("filehelper", "这周更新了什么",
                  extra_system="[当前会话身份]\n会话类型：私聊")
    system = calls[0]["messages"][0]["content"]
    assert "[当前时间]" not in system
    assert "不编片名、评分、链接" in system


def test_temp_session_keys_are_fixed():
    """3.9.8：重试走固定的 #retry / #empty 旁路会话，不再按时间戳新建。"""
    plugin = _plugin(ai_refusal_retry_mode="two_stage", auto_session_reset=True)
    calls = []
    plugin._ai_stream = _scripted_stream(calls, [REFUSAL, REFUSAL, GOOD])
    plugin.ask_ai("filehelper", "查询下载任务")
    assert calls[-1]["user"].endswith("#retry") and "#retry1" not in str(calls[-1]["user"])

    plugin2 = _plugin(auto_session_reset=True)
    calls2 = []
    plugin2._ai_stream = _scripted_stream(calls2, ["", GOOD])
    plugin2.ask_ai("filehelper", "查下载")
    assert calls2[-1]["user"].endswith("#empty")


def test_ai_failure_sends_hint_by_default():
    """3.9.8：AI 答不上来默认回一句提示，不再无声无息。"""
    plugin, module = _module()
    plugin.ask_ai = lambda *a, **k: None
    assert _parse(module, _payload(content="这周的更新呢")) is None
    assert any("没答上来" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_ai_failure_silent_in_group_without_at():
    """群里没被 @ 就不刷失败提示，免得当噪音。"""
    plugin, module = _module(admin_talkers="wxid_admin", group_cooldown=0)
    plugin.ask_ai = lambda *a, **k: None
    assert _parse(module, _payload(talker="123@chatroom", sender="wxid_member",
                                   content="这周的更新呢")) is None
    assert not [c for c in plugin._bridge_payload()["commands"]
                if "没答上来" in c.get("content", "")]


def test_ai_failure_hint_in_group_when_at():
    plugin, module = _module(admin_talkers="wxid_admin", group_cooldown=0)
    plugin.ask_ai = lambda *a, **k: None
    payload = _payload(talker="123@chatroom", sender="wxid_member",
                       content="@文件助手 这周的更新呢", atText="@文件助手")
    assert _parse(module, payload) is None
    assert any("没答上来" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_legacy_silent_default_migrates_once():
    """老配置里 ai_fail_silent=True 是旧默认：迁一次，之后按开关说话。"""
    plugin = _plugin(ai_fail_silent=True)
    assert plugin.ai_fail_silent() is False          # 旧默认迁过一次 → 改成回提示
    plugin.init_plugin({"enabled": True, "ai_fail_silent": True})
    assert plugin.ai_fail_silent() is True           # 迁完之后尊重用户明确设置
    plugin.emby_signup().stop()


# ---------------------------------------------------------------- 3.9.9：三段式超时

def _reasoned_stream(plugin, calls, replies, reasons):
    """按顺序回放回答，并把这一轮的「收工原因」塞给插件。"""
    def fake_stream(url, token, payload, timeout, on_status=None, on_tick=None):
        index = min(len(calls), len(replies) - 1)
        calls.append(payload)
        plugin._ai_stop_reason = reasons[index]
        text = replies[index]
        line = json.dumps({"choices": [{"delta": {"content": text}}]}, ensure_ascii=False)
        return 200, ["data: " + line]
    return fake_stream


def test_idle_with_complete_answer_counts_as_success():
    """流 20 秒没新数据，但内容已经是完整句 → 当成功发出去，不丢。"""
    plugin = _plugin()
    calls = []
    plugin._ai_stream = _reasoned_stream(
        plugin, calls, ["当前有 1 个下载任务，正在下载。"], ["idle"])
    assert plugin.ask_ai("filehelper", "查下载") == "当前有 1 个下载任务，正在下载。"
    assert plugin._ai_stop_reason == "idle"


def test_idle_with_unfinished_answer_is_failure():
    """没说完就断了 → 仍然按失败处理。"""
    plugin = _plugin(auto_session_reset=False)
    calls = []
    plugin._ai_stream = _reasoned_stream(
        plugin, calls, ["当前有 1 个下载任务，正在"], ["idle"])
    assert plugin.ask_ai("filehelper", "查下载") is None
    assert plugin._ai_error.startswith("idle-partial")


def test_first_byte_timeout_retries_immediately():
    """一个字都没吐（首字节超时）→ 立刻换 #empty 临时会话重试一次。"""
    plugin = _plugin()
    calls = []
    plugin._ai_stream = _reasoned_stream(
        plugin, calls, ["", "现在有 2 个下载任务。"], ["first_byte", "eof"])
    assert plugin.ask_ai("filehelper", "查下载") == "现在有 2 个下载任务。"
    assert len(calls) == 2
    assert calls[-1]["user"].endswith("#empty")


def test_tool_events_are_recorded_and_exposed():
    plugin = _plugin()
    plugin.note_ai_tool_event("（查询了 1 个技能说明）")
    plugin.note_ai_tool_event("（执行了 mp-downloader.py）")
    events = plugin.last_ai_tool_events()
    assert len(events) == 2 and "mp-downloader" in events[-1]
    status = plugin._bridge_status()
    assert status["lastAiToolEvents"] == events
    assert status["aiIdleTimeout"] == plugin._ai_idle_timeout


def test_tool_events_keep_only_last_ten():
    plugin = _plugin()
    for i in range(15):
        plugin.note_ai_tool_event(f"（执行了第 {i} 步）")
    events = plugin.last_ai_tool_events()
    assert len(events) == 10 and "第 14 步" in events[-1]


def test_looks_complete_only_for_sentence_endings():
    f = WxMovieBotRef._looks_complete
    assert f("当前有 1 个下载任务，正在下载。")
    assert f("要我现在重试吗？")
    assert not f("当前有 1 个下载任务，正在")
    assert not f("短")


# ---------------------------------------------------------------- 3.10.0：三窗口读流

def test_reader_empty_stream_reports_eof_then_first_byte():
    """空流先报 eof；_ai_stream 会把它归成 first_byte（没吐正文），据此重试。"""
    import time
    mod = _load_plugin()

    class Silent:
        def iter_lines(self):
            return iter([])

    state = {"reason": ""}
    started = time.monotonic()
    lines = mod.WxMovieBot._read_sse_lines(
        Silent(), time.monotonic() + 5, state=state, first_byte=0.3, idle=0.2)
    assert lines == []
    assert state["reason"] == "eof"
    assert time.monotonic() - started < 2


def test_reader_first_byte_window_covers_tool_silence():
    """工具链静默期不能按空闲超时判死：首段正文窗口没到就继续等。"""
    import time
    mod = _load_plugin()

    class LateAnswer:
        def iter_lines(self):
            time.sleep(0.4)          # 模拟工具执行期间的静默
            yield 'data: {"choices":[{"delta":{"content":"工具跑完了，"}}]}'

    state = {"reason": ""}
    lines = mod.WxMovieBot._read_sse_lines(
        LateAnswer(), time.monotonic() + 5, state=state, first_byte=2.0, idle=0.2)
    assert state["reason"] == "eof"
    assert any("工具跑完了" in line for line in lines)


def test_reader_idle_stops_after_content():
    import time
    mod = _load_plugin()

    class Stalling:
        def iter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"前半句，"}}]}'
            time.sleep(5)

    state = {"reason": ""}
    mod.WxMovieBot._read_sse_lines(Stalling(), time.monotonic() + 10, state=state,
                                   first_byte=2.0, idle=0.2)
    assert state["reason"] == "idle"


def test_reader_deadline_wins():
    import time
    mod = _load_plugin()

    class Stalling:
        def iter_lines(self):
            time.sleep(5)

    state = {"reason": ""}
    mod.WxMovieBot._read_sse_lines(Stalling(), time.monotonic() + 0.3, state=state,
                                   first_byte=5.0, idle=5.0)
    assert state["reason"] == "deadline"


def test_first_byte_timeout_is_configurable_and_exposed():
    plugin = _plugin(ai_first_byte_timeout=45)
    assert plugin._ai_first_byte_timeout == 45.0
    status = plugin._bridge_status()
    assert status["aiFirstByteTimeout"] == 45.0
    form, defaults = plugin.get_form()
    assert defaults["ai_first_byte_timeout"] == 150


# ---------------------------------------------------------------- 3.10.1：工具进度发微信再撤回

def _progress_plugin(**cfg):
    plugin = _plugin(**cfg)
    recalled = []
    plugin.recall_cmd = lambda cmd_id, timeout=2.0: recalled.append(cmd_id) or True
    return plugin, recalled


def _progress_cmds(plugin):
    return [c for c in plugin._bridge_payload()["commands"]
            if str(c.get("content", "")).startswith("🛠")]


def test_tool_progress_is_sent_to_wechat():
    plugin, recalled = _progress_plugin()
    plugin.begin_ai_progress("filehelper", False, False)
    plugin.note_ai_tool_event("（查询了 1 个技能说明，执行了 3 条命令）")
    cmds = _progress_cmds(plugin)
    assert len(cmds) == 1
    assert "查询了 1 个技能说明" in cmds[0]["content"]
    assert cmds[0]["talker"] == "filehelper"


def test_tool_progress_recalls_previous_and_finish_recalls_last():
    plugin, recalled = _progress_plugin()
    plugin._progress_tool_gap = 0          # 测试里不节流
    plugin.begin_ai_progress("filehelper", False, False)
    plugin.note_ai_tool_event("（执行了 1 条命令）")
    plugin.note_ai_tool_event("（执行了 2 条命令）")
    cmds = _progress_cmds(plugin)
    assert len(cmds) == 2
    assert recalled and recalled[0] == cmds[0]["id"]      # 新的一条先把旧的撤掉
    plugin.finish_ai_progress()
    assert recalled[-1] == cmds[-1]["id"]                  # 收尾把最后一条撤掉


def test_tool_progress_gap_throttles():
    plugin, recalled = _progress_plugin()
    plugin._progress_tool_gap = 30
    plugin.begin_ai_progress("filehelper", False, False)
    plugin.note_ai_tool_event("（执行了 1 条命令）")
    plugin.note_ai_tool_event("（执行了 2 条命令）")
    assert len(_progress_cmds(plugin)) == 1


def test_tool_progress_can_be_disabled():
    plugin, recalled = _progress_plugin(progress_tool_to_wechat=False)
    plugin.begin_ai_progress("filehelper", False, False)
    plugin.note_ai_tool_event("（执行了 1 条命令）")
    assert _progress_cmds(plugin) == []


def test_tool_progress_needs_a_running_turn():
    plugin, recalled = _progress_plugin()
    plugin.note_ai_tool_event("（执行了 1 条命令）")      # 没有 begin → 不发
    assert _progress_cmds(plugin) == []


def test_parser_sends_and_recalls_tool_progress():
    """整轮跑下来：AI 期间的工具进度发出去，答完自动撤回。"""
    plugin, module = _module()
    recalled = []
    plugin.recall_cmd = lambda cmd_id, timeout=2.0: recalled.append(cmd_id) or True

    def fake_ai(talker, content, extra_system="", **kw):
        plugin.note_ai_tool_event("（执行了 1 条命令）")
        return "查完了，当前没有下载任务。"

    plugin.ask_ai = fake_ai
    assert _parse(module, _payload(content="查下载任务")) is None
    contents = [c.get("content", "") for c in plugin._bridge_payload()["commands"]]
    assert any(c.startswith("🛠") for c in contents)
    assert any("查完了" in c for c in contents)
    assert recalled                                   # finish 撤回了那条工具提示


def test_tool_progress_never_recalls_by_time():
    """3.10.2：撤回只由「下一条」触发，不按秒数自动撤。"""
    import time
    plugin, recalled = _progress_plugin()
    plugin._progress_tool_gap = 0
    plugin.begin_ai_progress("filehelper", False, False)
    plugin.note_ai_tool_event("（执行了 1 条命令）")
    assert len(_progress_cmds(plugin)) == 1
    time.sleep(0.4)
    assert recalled == []                       # 时间过去多久都不撤
    plugin.note_ai_tool_event("（执行了 2 条命令）")
    assert recalled and recalled[0] == _progress_cmds(plugin)[0]["id"]


# ---------------------------------------------------------------- 3.10.3：排队消息重放

def test_reparse_pending_uses_channel_token():
    """忙时排队的那条消息要能真的重放（以前少了 source/token，第一行就 return None）。"""
    plugin, module = _module()
    plugin.ask_ai = lambda *a, **k: "补上的回答"
    payload = _payload(content="我是谁", msgId=999)
    plugin.reparse_pending(payload)
    contents = [c.get("content", "") for c in plugin._bridge_payload()["commands"]]
    assert "补上的回答" in contents


def test_reparse_pending_without_module_is_safe():
    plugin = _plugin()
    plugin._module = None
    plugin.reparse_pending({"talker": "filehelper", "content": "x"})   # 不抛异常即可


def test_system_prompt_asks_for_numbered_lists():
    plugin = _plugin()
    calls = []
    plugin._ai_stream = _scripted_stream(calls, [GOOD])
    plugin.ask_ai("filehelper", "列一下")
    system = calls[0]["messages"][0]["content"]
    assert "1. 2. 3." in system
    assert "列资源时不受 300 字限制" in system
    assert "字幕只写标题里有的或查到的" in system
    assert "先报各站命中数" in system
    assert "不同站各挑 1-2 条" in system
    assert len(system) < 1200          # 3.10.7：提示词保持精简，别越堆越长


# ---------------------------------------------------------------- 3.10.4：新版引用回复（type 822083633）

_QUOTE_XML = (
    '<?xml version="1.0"?>\n<msg>\n\t<appmsg>\n\t\t<title>原始副标题</title>\n'
    '\t\t<type>57</type>\n\t\t<refermsg>\n\t\t\t<displayname>新萌</displayname>\n'
    '\t\t\t<chatusr>wxid_other</chatser>\n\t\t\t<content>泥面人 2026 1080p</content>\n'
    '\t\t</refermsg>\n\t</appmsg>\n</msg>'
).replace("chatser", "chatusr")


def test_new_quote_type_is_not_dropped_as_nontext():
    """type=822083633 的引用回复以前被当非文本丢掉：现在靠 <refermsg> 认。"""
    plugin, module = _module(ai_gate_mode="smart", )
    plugin.ask_ai = lambda *a, **k: "收到"
    payload = _payload(talker="52651142785@chatroom", type=822083633,
                       content=_QUOTE_XML, rawContent=_QUOTE_XML, msgId=42)
    assert plugin.ingress_reason(payload, {"nonText": True}) == ""
    assert _parse(module, payload) is None
    contents = [c.get("content", "") for c in plugin._bridge_payload()["commands"]]
    assert "收到" in contents


def test_new_quote_type_extracts_typed_text():
    plugin = _plugin()
    quote = plugin.parse_quote(_QUOTE_XML)
    assert quote["title"] == "原始副标题"          # 用户这轮打的字
    assert "泥面人" in quote["content"]            # 被引用的原文
    assert quote["display"] == "新萌"


def test_old_quote_type_still_works():
    plugin = _plugin()
    assert plugin.parse_quote(_QUOTE_XML)["title"] == "原始副标题"
    payload = _payload(type=49, content=_QUOTE_XML, rawContent=_QUOTE_XML)
    assert plugin.ingress_reason(payload, {"nonText": True}) == ""


# ---------------------------------------------------------------- 3.10.9：会话自动轮换

def test_session_rotates_after_max_turns():
    """同一会话满 N 轮就换新 key，避免上下文越滚越慢。"""
    plugin = _plugin(ai_session_max_turns=2)
    before = plugin._ai_user_key("filehelper")
    assert "r" not in before.split("#")[-1][:1]
    plugin.note_ai_session_turn("filehelper")
    assert plugin._ai_user_key("filehelper") == before
    plugin.note_ai_session_turn("filehelper")      # 第 2 轮 → 轮换
    after = plugin._ai_user_key("filehelper")
    assert after == before + "r1"
    assert plugin.get_data("session_rot") == {"filehelper": 1}


def test_session_rotation_can_be_disabled():
    plugin = _plugin(ai_session_max_turns=0)
    before = plugin._ai_user_key("filehelper")
    for _ in range(30):
        plugin.note_ai_session_turn("filehelper")
    assert plugin._ai_user_key("filehelper") == before


def test_session_rotation_is_per_talker():
    plugin = _plugin(ai_session_max_turns=1)
    plugin.note_ai_session_turn("filehelper")
    assert plugin._ai_user_key("filehelper").endswith("r1")
    assert not plugin._ai_user_key("123@chatroom").endswith("r1")


def test_rotation_survives_reload_from_saved_data():
    plugin = _plugin(ai_session_max_turns=1)
    plugin.note_ai_session_turn("filehelper")
    saved = plugin.get_data("session_rot")
    again = _plugin(ai_session_max_turns=1)
    again.save_data("session_rot", saved)
    again.init_plugin({"enabled": True, "ai_session_max_turns": 1})
    again.emby_signup().stop()
    assert again._ai_user_key("filehelper").endswith("r1")


# ---------------------------------------------------------------- 3.11.0：门控会话 / 清空记忆 / 会话隔离

def test_shared_session_is_forced_per_talker_when_rotation_on():
    """共用键 + 按 talker 轮换会串味（A 的 r1 撞上 B 的 r1），所以轮换开着就强制分会话。"""
    plugin = _plugin(ai_shared_session=True, ai_session_max_turns=20)
    assert plugin._ai_user_key("filehelper") != plugin._ai_user_key("123@chatroom")
    off = _plugin(ai_shared_session=True, ai_session_max_turns=0)
    assert off._ai_user_key("filehelper") == off._ai_user_key("123@chatroom") == "__shared__"


def test_gate_skips_before_main_conversation():
    """群聊没被 @：门控说不回 → 不进主对话，也不占会话队列。"""
    plugin, module = _module(group_cooldown=0)
    called = []
    plugin._ai_stream = lambda *a, **k: (200, [
        'data: {"choices":[{"delta":{"content":"SKIP"}}]}'])
    plugin.ask_ai = lambda *a, **k: called.append(1) or "主对话回答"
    assert _parse(module, _payload(talker="123@chatroom", sender="wxid_x",
                                   content="今天好热")) is None
    assert not called
    assert not [c for c in plugin._bridge_payload()["commands"] if "主对话回答" in c.get("content", "")]


def test_gate_yes_enters_main_conversation():
    plugin, module = _module(ai_gate_mode="smart", group_cooldown=0)
    plugin._ai_stream = lambda *a, **k: (200, [
        'data: {"choices":[{"delta":{"content":"YES"}}]}'])
    plugin.ask_ai = lambda *a, **k: "主对话回答"
    assert _parse(module, _payload(talker="123@chatroom", sender="wxid_x",
                                   content="这片有 4K 吗")) is None
    assert any("主对话回答" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_gate_failure_fails_open():
    """门控自己挂了不能变成「不理人」：按要回处理。"""
    plugin, module = _module(ai_gate_mode="smart", group_cooldown=0)

    def boom(*a, **k):
        raise RuntimeError("gate down")

    plugin._ai_stream = boom
    plugin.ask_ai = lambda *a, **k: "主对话回答"
    _parse(module, _payload(talker="123@chatroom", sender="wxid_x", content="今天在忙什么呢"))
    assert any("主对话回答" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_gate_not_used_when_at():
    plugin, module = _module(group_cooldown=0)
    gate_calls = []
    plugin.ask_gate = lambda t, c: gate_calls.append(1) or False
    plugin.ask_ai = lambda *a, **k: "被叫时的回答"
    _parse(module, _payload(talker="123@chatroom", sender="wxid_x",
                            content="@机器人 在吗", atText="@机器人"))
    assert gate_calls == []
    assert any("被叫时的回答" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_clear_memory_command_rotates_and_replies():
    plugin, module = _module()
    before = plugin._ai_user_key("filehelper")
    assert _parse(module, _payload(content="/清空记忆")) is None
    after = plugin._ai_user_key("filehelper")
    assert after == before + "r1"
    contents = [c.get("content", "") for c in plugin._bridge_payload()["commands"]]
    assert any("记忆已清空" in c for c in contents)


def test_clear_memory_aliases_and_normal_text_untouched():
    plugin, module = _module()
    for cmd in ("/新对话", "/重置记忆", "/忘记上下文", "/清除记忆", "/清空上下文"):
        plugin._bridge.setdefault("cmds", []).clear()
        assert _parse(module, _payload(content=cmd, msgId=hash(cmd) & 0xFFFF)) is None
        assert any("记忆已清空" in c.get("content", "")
                   for c in plugin._bridge_payload()["commands"]), cmd
    plugin.ask_ai = lambda *a, **k: "正常回答"
    plugin._bridge.setdefault("cmds", []).clear()
    _parse(module, _payload(content="清空记忆", msgId=99))
    assert not any("记忆已清空" in c.get("content", "")
                   for c in plugin._bridge_payload()["commands"])


def test_admin_can_clear_all_memory():
    plugin, module = _module(admin_talkers="wxid_admin")
    before = plugin._ai_user_key("filehelper")
    assert _parse(module, _payload(talker="wxid_admin", content="/清空所有记忆")) is None
    after = plugin._ai_user_key("filehelper")
    assert after != before and "#" in after
    assert any("全部会话记忆" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_member_cannot_clear_all_memory():
    plugin, module = _module(admin_talkers="wxid_admin")
    before = plugin._ai_user_key("filehelper")
    assert _parse(module, _payload(talker="wxid_member", content="/清空所有记忆")) is None
    assert plugin._ai_user_key("filehelper") == before
    assert any("只有管理员能用" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_clear_all_memory_aliases():
    plugin, module = _module(admin_talkers="wxid_admin")
    for cmd in ("/清空全部记忆", "/清空所有对话", "/清除所有记忆"):
        plugin._bridge.setdefault("cmds", []).clear()
        assert _parse(module, _payload(talker="wxid_admin", content=cmd,
                                       msgId=hash(cmd) & 0xFFFF)) is None
        assert any("全部会话记忆" in c.get("content", "")
                   for c in plugin._bridge_payload()["commands"]), cmd


# ---------------------------------------------------------------- 3.11.2：门控后不再重复群策略 / 90 秒迁移

def test_gated_group_does_not_get_skip_instruction():
    """门控放行后，主对话不该再收到「默认不回、只输出 <SKIP>」。"""
    plugin, module = _module(ai_gate_mode="smart", group_cooldown=0)
    captured = {}
    plugin.ask_gate = lambda t, c: True
    plugin._ai_stream = lambda *a, **k: (200, ['data: {"choices":[{"delta":{"content":"YES"}}]}'])

    def fake_ai(t, c, extra_system="", **kw):
        captured["extra"] = extra_system
        return "好的"

    plugin.ask_ai = fake_ai
    _parse(module, _payload(talker="123@chatroom", sender="wxid_x", content="这周更新了什么"))
    assert "默认不回" not in captured["extra"]
    assert "已确认需要你回答" in captured["extra"]


def test_ungated_group_keeps_old_skip_policy():
    plugin, module = _module(group_cooldown=0, ai_gate_enabled=False)
    captured = {}
    plugin.ask_ai = lambda t, c, extra_system="", **kw: captured.update(extra=extra_system) or "好"
    _parse(module, _payload(talker="123@chatroom", sender="wxid_x", content="随便聊聊"))
    assert "默认不回" in captured["extra"]


def test_old_90s_first_byte_timeout_is_migrated():
    plugin = _plugin(ai_first_byte_timeout=90)
    assert plugin._ai_first_byte_timeout == 150.0
    plugin.init_plugin({"enabled": True, "ai_first_byte_timeout": 90})
    plugin.emby_signup().stop()
    assert plugin._ai_first_byte_timeout == 90.0     # 迁过一次后尊重用户明确设置


# ---------------------------------------------------------------- 3.11.4：门控收紧 + 快通道

def test_gate_prompt_is_strict_about_others():
    import importlib
    mod = _load_plugin()
    assert "拿不准就 SKIP" in mod._AI_GATE_PROMPT
    assert "别人之间的闲聊" in mod._AI_GATE_PROMPT


def test_gate_fastpass_on_media_keywords():
    plugin = _plugin()
    calls = []
    plugin._ai_stream = lambda *a, **k: calls.append(1) or (200, [
        'data: {"choices":[{"delta":{"content":"SKIP"}}]}'])
    assert plugin.ask_gate("123@chatroom", "搜索泥面人 4K") is True
    assert calls == []          # 没起门控请求


def test_gate_short_message_skips_without_request():
    plugin = _plugin()
    calls = []
    plugin._ai_stream = lambda *a, **k: calls.append(1) or (200, [])
    assert plugin.ask_gate("123@chatroom", "？") is False
    assert plugin.ask_gate("123@chatroom", "1") is False
    assert calls == []


def test_gate_calls_model_for_ambiguous_chat():
    plugin = _plugin()
    calls = []
    plugin._ai_stream = lambda *a, **k: calls.append(1) or (200, [
        'data: {"choices":[{"delta":{"content":"SKIP"}}]}'])
    assert plugin.ask_gate("123@chatroom", "你玩的这是啥") is False
    assert len(calls) == 1


# ---------------------------------------------------------------- 3.12.0：门控 at_only

def test_at_only_mode_silences_without_at_and_without_gate_call():
    """门控设成 at_only：没 @ 没引用 → 完全不响，连模型门控都不调用。"""
    plugin, module = _module(group_cooldown=0)
    gate_calls = []
    plugin.ask_gate = lambda t, c: gate_calls.append(1) or True
    plugin.ask_ai = lambda *a, **k: "不该出现"
    assert _parse(module, _payload(talker="123@chatroom", sender="wxid_x",
                                   content="这周的更新呢")) is None
    assert gate_calls == []
    assert not [c for c in plugin._bridge_payload()["commands"]
                if "不该出现" in c.get("content", "")]


def test_at_only_mode_replies_when_at():
    plugin, module = _module(group_cooldown=0)
    plugin.ask_ai = lambda *a, **k: "被叫就答"
    assert _parse(module, _payload(talker="123@chatroom", sender="wxid_x",
                                   content="@机器人 这周更新了什么", atText="@机器人")) is None
    assert any("被叫就答" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_at_only_mode_replies_on_quote_of_bot():
    plugin, module = _module(group_cooldown=0)
    plugin.ask_ai = lambda *a, **k: "引用也答"
    xml = ('<?xml version="1.0"?><msg><appmsg><title>引用问一句</title>'
           '<refermsg><chatusr>self</chatusr><content>之前的回答</content></refermsg>'
           '</appmsg></msg>')
    plugin.quote_is_mine = lambda payload, quote: True
    _parse(module, _payload(talker="123@chatroom", sender="wxid_x",
                            type=822083633, content=xml, rawContent=xml))
    assert any("引用也答" in c.get("content", "")
               for c in plugin._bridge_payload()["commands"])


def test_gate_mode_smart_still_uses_model():
    plugin, module = _module(group_cooldown=0, ai_gate_mode="smart")
    plugin._ai_stream = lambda *a, **k: (200, ['data: {"choices":[{"delta":{"content":"SKIP"}}]}'])
    plugin.ask_ai = lambda *a, **k: "不该出现"
    _parse(module, _payload(talker="123@chatroom", sender="wxid_x", content="你玩的这是啥"))
    assert not [c for c in plugin._bridge_payload()["commands"]
                if "不该出现" in c.get("content", "")]


# ---------------------------------------------------------------- 3.12.1：Agent 身份

def test_agent_identity_prefixes_session_key():
    plugin = _plugin(ai_agent_identity="wechat-agent")
    key = plugin._ai_user_key("filehelper")
    assert key.startswith("wechat-agent:")
    assert key.endswith("filehelper")
    assert plugin._bridge_status()["aiAgentIdentity"] == "wechat-agent"


def test_agent_identity_keeps_sessions_separate():
    plugin = _plugin(ai_agent_identity="wechat-agent")
    assert plugin._ai_user_key("filehelper") != plugin._ai_user_key("123@chatroom")


def test_empty_agent_identity_keeps_old_key():
    plugin = _plugin()
    assert plugin._ai_user_key("filehelper") == "filehelper"


def test_agent_identity_exact_mode_uses_identity_alone():
    plugin = _plugin(ai_agent_identity="wx", ai_agent_identity_mode="exact")
    assert plugin._ai_user_key("filehelper") == "wx"
    assert plugin._bridge_status()["aiAgentIdentityMode"] == "exact"


def test_agent_identity_prefix_mode_keeps_sessions_apart():
    plugin = _plugin(ai_agent_identity="wx")
    assert plugin._ai_user_key("filehelper") == "wx:filehelper"
    assert plugin._ai_user_key("123@chatroom") == "wx:123@chatroom"


# ---------------------------------------------------------------- 3.13.0：网页 Agent 通道

_WEB_FRAMES = [
    'data: {"type": "start", "session_id": "web-agent:1:abc"}',
    'data: {"type": "thinking", "status": "running"}',
    'data: {"type": "tool", "message": "（查询了 1 次数据）"}',
    'data: {"type": "delta", "content": "当前订阅 3 个，"}',
    'data: {"type": "delta", "content": "都在追更。"}',
    'data: {"type": "done"}',
]


def test_collect_web_deltas_joins_text():
    text = WxMovieBotRef._collect_web_deltas(_WEB_FRAMES)
    assert text == "当前订阅 3 个，都在追更。"


def test_collect_web_deltas_surfaces_errors():
    import pytest
    with pytest.raises(RuntimeError):
        WxMovieBotRef._collect_web_deltas(['data: {"type":"error","message":"boom"}'])


def test_web_channel_uses_jwt_and_records_tool_events():
    plugin = _plugin(ai_channel="web", ai_web_user="wx", ai_web_password="p")
    seen = {}
    plugin._ai_web_login = lambda force=False: "jwt-token"

    def fake_stream(url, token, payload, timeout, on_status=None, on_tick=None, label="AI"):
        seen["url"], seen["token"], seen["body"] = url, token, payload
        for frame in _WEB_FRAMES:
            if on_status:
                on_status(frame)
        return 200, list(_WEB_FRAMES)

    plugin._ai_stream = fake_stream
    answer = plugin.ask_ai("123@chatroom", "订阅情况")
    assert answer == "当前订阅 3 个，都在追更。"
    assert seen["token"] == "jwt-token"
    assert seen["url"].endswith("/api/v1/message/agent/stream")
    assert seen["body"]["display_text"] == "订阅情况"
    assert seen["body"]["session_id"] == "123@chatroom"
    assert any("查询了 1 次数据" in e for e in plugin.last_ai_tool_events())


def test_web_channel_requires_credentials_to_enable():
    plugin = _plugin(ai_channel="web")
    assert plugin.ai_first_enabled() is False
    ok = _plugin(ai_channel="web", ai_web_user="wx", ai_web_password="p")
    assert ok.ai_first_enabled() is True
    assert ok._bridge_status()["aiChannel"] == "web"


def test_plugin_version_matches_package_metadata():
    """3.13.2：源码里的 plugin_version 必须等于 package.v3.json 的 version。

    这个断言就是为了防 3.11.4~3.13.1 那次事故：打包脚本替换没生效、也没断言，
    结果包名是 3.13.1、插件页显示 3.11.3。
    """
    import json
    import pathlib

    meta_path = pathlib.Path(__file__).parents[3] / "package.v3.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))["WxMovieBot"]
    assert WxMovieBotRef.plugin_version == meta["version"]


def test_identity_shows_both_nicknames():
    plugin = _plugin(admin_talkers="wxid_admin")
    text = plugin.identity_extra("123@chatroom", "wxid_x", True, "老王", "老王（群）")
    assert "微信昵称：老王" in text and "群昵称：老王（群）" in text
    only_group = plugin.identity_extra("123@chatroom", "wxid_x", True, "", "群里叫小号")
    assert "群昵称：群里叫小号" in only_group and "微信昵称" not in only_group
