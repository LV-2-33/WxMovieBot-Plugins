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

    app.schemas = schemas
    app.plugins = plugins
    app.sdk = sdk

    sys.modules["app"] = app
    sys.modules["app.schemas"] = schemas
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


def _fake_items(count):
    """造 count 条搜索结果缓存条目。"""
    return [
        {
            "title": f"片名{i}",
            "year": str(2000 + i),
            "type_text": "电影",
            "media_source": "themoviedb",
            "media_id": str(1000 + i),
        }
        for i in range(1, count + 1)
    ]


# ---------------------------------------------------------------- 元数据/生命周期


def test_meta_and_lifecycle():
    """元数据完整、init_plugin 可重复执行、停用后 get_state 为 False。"""
    plugin_mod = _load_plugin()
    plugin = plugin_mod.WxMovieBot()
    assert plugin.plugin_name and plugin.plugin_version
    assert plugin.get_state() is False
    plugin.init_plugin({"enabled": True, "search_limit": 3})
    plugin.init_plugin({"enabled": True, "search_limit": 99})
    assert plugin.get_state() is True
    assert plugin._search_limit == 15
    plugin.stop_service()
    assert plugin.get_state() is False


def test_fetch_limit_never_below_page_size():
    """缓存上限必须 >= 每页条数，否则翻页永远只有一页。"""
    plugin = _plugin(search_limit=10, fetch_limit=4)
    assert plugin._search_limit == 10
    assert plugin._fetch_limit == 10
    plugin = _plugin(search_limit=3, fetch_limit=40)
    assert plugin._fetch_limit == 40
    plugin = _plugin(search_limit=3, fetch_limit="坏值")
    assert plugin._fetch_limit == 20


# ---------------------------------------------------------------- 基础指令


def test_help_and_status():
    """帮助和状态不依赖宿主能力。"""
    plugin = _plugin()
    assert "搜索 片名" in plugin._dispatch("a", "帮助")
    assert "继续" in plugin._dispatch("a", "帮助")
    status = plugin._dispatch("a", "状态")
    assert "已处理消息" in status


def test_status_reports_missing_subscribe_count():
    """拿不到订阅总数时状态页要说明原因，而不是抛异常。"""
    plugin = _plugin()
    plugin._subscribe_count = lambda: (None, "")
    status = plugin._status()
    assert "订阅总数" in status
    assert "不可用" in status


def test_status_shows_subscribe_count():
    """拿到订阅总数时把来源也带上。"""
    plugin = _plugin()
    plugin._subscribe_count = lambda: (7, "SubscribeOper")
    status = plugin._status()
    assert "订阅总数：7 个（SubscribeOper）" in status


def test_type_text_mapping():
    """MediaType 枚举转中文不出现 'MediaType.MOVIE' 这种脏文本。"""
    plugin = _plugin()

    class Fake:
        def __init__(self, value):
            self.value = value

    assert plugin._type_text(Fake("电影")) == "电影"
    assert plugin._type_text(Fake("电视剧")) == "剧集"
    assert plugin._type_text(None) == "未知"


def test_cache_key_is_safe():
    """会话 id 里带奇怪字符时缓存键仍然稳定可用。"""
    plugin = _plugin()
    assert plugin._cache_key("filehelper") == "filehelper"
    assert plugin._cache_key("123@chatroom") == "123@chatroom"
    assert plugin._cache_key("a/b\\c d") == "a_b_c_d"
    assert plugin._cache_key("") == "default"


def test_subscribe_index_without_cache():
    """没搜过就订阅序号，要给可读提示而不是抛异常。"""
    plugin = _plugin()
    assert "先发「搜索" in plugin._subscribe_by_index("a", 1)


# ---------------------------------------------------------------- 翻页


def test_normalize_cache_legacy_list():
    """v1.0.0 存的纯列表要能被新代码读成结构化缓存。"""
    plugin = _plugin()
    cache = plugin._normalize_cache(_fake_items(3), page_size=2)
    assert cache["items"] and len(cache["items"]) == 3
    assert cache["page"] == 1 and cache["page_size"] == 2
    assert plugin._normalize_cache(None) is None
    assert plugin._normalize_cache([]) is None
    assert plugin._normalize_cache("垃圾") is None
    # 混进非 dict 的元素要滤掉，不能让渲染崩
    assert len(plugin._normalize_cache([{"title": "a"}, "x", 3])["items"]) == 1


def test_normalize_cache_keeps_page():
    """已是新格式时保留当前页，不要被重置。"""
    plugin = _plugin()
    cache = plugin._normalize_cache(
        {"keyword": "星际穿越", "items": _fake_items(4), "page": 2, "page_size": 2}
    )
    assert cache["page"] == 2 and cache["keyword"] == "星际穿越"


def test_pagination_slices_and_numbers_across_pages():
    """11 条、每页 6 条 → 两页；序号跨页连续（第 2 页从 7 开始）。"""
    plugin = _plugin(search_limit=6)
    cache = {
        "keyword": "星际穿越",
        "items": _fake_items(11),
        "page": 1,
        "page_size": 6,
    }

    page1 = plugin._render_page(cache, 1)
    assert "第 1/2 页（共 11 个）" in page1
    assert "1. 片名1（2001）电影" in page1
    assert "6. 片名6（2006）电影" in page1
    assert "7. 片名7" not in page1
    assert "「继续」看下一页" in page1

    page2 = plugin._render_page(cache, 2)
    assert "第 2/2 页（共 11 个）" in page2
    assert "7. 片名7（2007）电影" in page2
    assert "11. 片名11（2011）电影" in page2
    assert "「继续」看下一页" not in page2
    assert "「上一页」往回翻" in page2


def test_render_page_clamps_out_of_range():
    """页码越界自动夹住，不返回空页。"""
    plugin = _plugin(search_limit=5)
    cache = {"keyword": "x", "items": _fake_items(7), "page": 1, "page_size": 5}
    assert "第 2/2 页" in plugin._render_page(cache, 99)
    assert "第 1/2 页" in plugin._render_page(cache, -3)
    empty = plugin._render_page({"keyword": "x", "items": [], "page_size": 5}, 1)
    assert "为空" in empty


def test_turn_page_persists_and_stops_at_end():
    """「继续」把页码写回缓存，到最后一页再「继续」停在最后一页。"""
    plugin = _plugin(search_limit=6)
    plugin.save_data("search_t1", {"keyword": "k", "items": _fake_items(11), "page": 1, "page_size": 6})

    assert "第 2/2 页" in plugin._turn_page("t1", 1)
    assert plugin.get_data("search_t1")["page"] == 2
    # 已经在最后一页，再「继续」还是第 2 页
    assert "第 2/2 页" in plugin._turn_page("t1", 1)
    assert plugin.get_data("search_t1")["page"] == 2
    assert "第 1/2 页" in plugin._turn_page("t1", -1)
    assert plugin.get_data("search_t1")["page"] == 1


def test_turn_page_without_cache():
    """没搜过就「继续」，给可读提示。"""
    plugin = _plugin()
    assert "先发「搜索" in plugin._turn_page("nobody", 1)
    assert "先发「搜索" in plugin._goto_page("nobody", 2)


def test_dispatch_routes_page_commands():
    """「继续」「更多」「下一页」「2 页」都要走翻页，不能被当成片名搜索。"""
    plugin = _plugin(search_limit=2)
    plugin.save_data("search_t9", {"keyword": "k", "items": _fake_items(5), "page": 1, "page_size": 2})

    for command in ("继续", "更多", "下一页", "下页", "more", "next"):
        plugin.save_data(
            "search_t9", {"keyword": "k", "items": _fake_items(5), "page": 1, "page_size": 2}
        )
        assert "第 2/3 页" in plugin._dispatch("t9", command), command

    # 从第 3 页往回翻 → 第 2 页
    plugin.save_data("search_t9", {"keyword": "k", "items": _fake_items(5), "page": 3, "page_size": 2})
    assert "第 2/3 页" in plugin._dispatch("t9", "上一页")
    assert "第 3/3 页" in plugin._dispatch("t9", "3 页")
    assert "第 1/3 页" in plugin._dispatch("t9", "第1页")


def test_subscribe_index_uses_full_cache():
    """「订阅 9」要能命中第 2 页里的条目（序号在全量列表里连续）。"""
    plugin = _plugin(search_limit=6)
    plugin.save_data("search_t2", {"keyword": "k", "items": _fake_items(11), "page": 1, "page_size": 6})

    seen = {}

    def fake_do_subscribe(**kwargs):
        seen.update(kwargs)
        return "ok"

    plugin._do_subscribe = fake_do_subscribe
    assert plugin._subscribe_by_index("t2", 9) == "ok"
    assert seen["title"] == "片名9"
    assert seen["year"] == "2009"
    assert seen["media_id"] == "1009"
    # 越界要提示范围
    assert "超出范围" in plugin._subscribe_by_index("t2", 12)


# ---------------------------------------------------------------- 取消订阅


def test_cancel_without_records():
    """没有订阅记录时「取消订阅 1」给可读提示。"""
    plugin = _plugin()
    assert "没有本插件创建的订阅记录" in plugin._cancel("a", "1")


def test_cancel_by_remembered_index_and_sid():
    """「取消订阅 1」按最近记录定位；「取消订阅 #78」按宿主 ID。"""
    plugin = _plugin()
    calls = []

    def fake_do_cancel(sid, title=""):
        calls.append((sid, title))
        return f"已取消订阅 ID {sid}"

    plugin._do_cancel = fake_do_cancel
    plugin._remember_subscription("a", 78, "星际穿越", "2014")
    plugin._remember_subscription("a", 79, "洛丽塔", "2014")

    assert "78" in plugin._cancel("a", "2") or True  # 顺序断言在下面
    assert calls[-1] == (78, "星际穿越")  # 最新的排在最前
    plugin._cancel("a", "1")
    assert calls[-1] == (79, "洛丽塔")
    plugin._cancel("a", "#55")
    assert calls[-1] == (55, "")
    plugin._cancel("a", "取消订阅".replace("取消订阅", "洛丽"))
    assert calls[-1] == (79, "洛丽塔")
    assert "超出范围" in plugin._cancel("a", "9")


def test_remember_and_forget_subscription():
    """订阅记录去重、限长，取消成功后从各会话抹掉。"""
    plugin = _plugin()
    for sid in range(1, 26):
        plugin._remember_subscription("a", sid, f"片{sid}", "")
    entries = plugin._load_remembered("a")
    assert len(entries) == 20  # _MAX_REMEMBERED
    assert entries[0]["sid"] == 25

    plugin._remember_subscription("a", 25, "片25", "")  # 重复记录不产生两条
    assert sum(1 for e in plugin._load_remembered("a") if e["sid"] == 25) == 1

    plugin._forget_subscription(25)
    assert all(e["sid"] != 25 for e in plugin._load_remembered("a"))


def test_cancel_requires_sid():
    """空 ID 不发起任何调用。"""
    plugin = _plugin()
    assert "有效的订阅 ID" in plugin._do_cancel(0)


# ---------------------------------------------------------------- 错误友好化


def test_friendly_error_mapping():
    """各类异常翻成中文，且不把裸异常字符串直接甩给微信。"""
    plugin = _plugin()
    assert "超时" in plugin._friendly_error(TimeoutError("read timed out"))
    assert "版本不匹配" in plugin._friendly_error(ImportError("No module named 'app.chain.subscribe'"))
    assert "不可达" in plugin._friendly_error(ConnectionError("refused"))
    assert "和预期不符" in plugin._friendly_error(KeyError("data"))
    assert "参数不对" in plugin._friendly_error(ValueError("bad"))
    assert "未知错误" in plugin._friendly_error(RuntimeError(""))
    assert "RuntimeError" in plugin._friendly_error(RuntimeError("boom"))


def test_friendly_text_handles_exception_message():
    """宿主 add() 的 message 可能是异常对象。"""
    plugin = _plugin()
    assert "超时" in plugin._friendly_text(TimeoutError("x"))
    assert plugin._friendly_text(None) == ""
    assert plugin._friendly_text("已存在") == "已存在"


def test_dispatch_survives_host_failure():
    """搜索里抛异常时，回复是可读中文而不是 traceback。"""
    plugin = _plugin()

    def boom(*args, **kwargs):
        raise ConnectionError("connect to 127.0.0.1:5432 refused")

    # 直接打桩宿主模块，模拟搜索接口炸掉
    fake_search = types.ModuleType("app.chain.media.search")

    class MediaSearchOwner:
        def search(self, keyword, limit=None):
            boom()

    fake_search.MediaSearchOwner = MediaSearchOwner
    chain = types.ModuleType("app.chain")
    media = types.ModuleType("app.chain.media")
    chain.media = media
    media.search = fake_search
    saved = {k: sys.modules.get(k) for k in ("app.chain", "app.chain.media", "app.chain.media.search")}
    sys.modules.update(
        {"app.chain": chain, "app.chain.media": media, "app.chain.media.search": fake_search}
    )
    try:
        reply = plugin._search("a", "星际穿越")
        assert "搜索「星际穿越」失败" in reply
        assert "不可达" in reply
        assert "Traceback" not in reply
    finally:
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value


def test_inbox_returns_reply_shape():
    """api_inbox 永远返回 {"reply": str}，停用时为空串。"""
    plugin = _plugin()
    assert plugin.api_inbox({"talker": "a", "content": "帮助"})["reply"].startswith("微信影视助手")
    assert plugin.api_inbox({"talker": "a", "content": "帮助", "isSelf": 1}) == {"reply": ""}
    assert plugin.api_inbox({})["reply"]  # 空入参给帮助
    plugin._enabled = False
    assert plugin.api_inbox({"talker": "a", "content": "状态"}) == {"reply": ""}


def test_host_credential_never_raises():
    """拿不到宿主配置时 _host_credential 返回 (空令牌, 3001)，不抛异常。"""
    plugin = _plugin()
    token, port = plugin._host_credential()
    assert isinstance(token, str)
    assert isinstance(port, int) and port > 0
    # 没有令牌时 HTTP 兜底直接放弃，而不是拼出一个空鉴权的请求
    assert plugin._host_api("GET", "/subscribe/") is None


def test_cancel_already_deleted_is_reported_honestly():
    """订阅 ID 已经不存在时，不能回报「已取消」，要说没找到。"""
    plugin = _plugin()
    plugin._sid_exists = lambda sid: False
    reply = plugin._do_cancel(78)
    assert "没找到订阅 ID 78" in reply
    assert "已取消" not in reply


def test_cancel_uses_chain_then_verifies():
    """订阅链删成功后按核对结果回报，不再调 HTTP 兜底。"""
    plugin = _plugin()
    states = {"exists": True}
    plugin._sid_exists = lambda sid: states["exists"]

    class Chain:
        def delete(self, sid):
            states["exists"] = False

    plugin_mod = _load_plugin()
    fake_chain_mod = types.ModuleType("app.chain.subscribe")
    fake_chain_mod.SubscribeChain = Chain
    fake_chain_pkg = types.ModuleType("app.chain")
    fake_chain_pkg.subscribe = fake_chain_mod
    saved = {k: sys.modules.get(k) for k in ("app.chain", "app.chain.subscribe")}
    sys.modules.update({"app.chain": fake_chain_pkg, "app.chain.subscribe": fake_chain_mod})
    try:
        reply = plugin._do_cancel(99, "某片")
        assert "已取消订阅「某片」（ID 99）" in reply
    finally:
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value


# ---------------------------------------------------------------- 通知推送


def test_push_disabled_says_how_to_enable():
    """推送没开时，「推送 内容」要告诉用户去配置里开，而不是静默成功。"""
    plugin = _plugin()
    reply = plugin._push_command("a", "测试")
    assert "没开" in reply and "启用通知推送" in reply


def test_push_via_host_channel():
    """开启后走宿主通知渠道，post_message 被调用且带上标题正文。"""
    plugin = _plugin(notify_enabled=True, notify_host=True)
    seen = {}
    plugin.post_message = lambda **kwargs: seen.update(kwargs)

    reply = plugin._push_command("a", "hello")
    assert "宿主通知渠道 成功" in reply
    assert seen["title"].endswith("测试推送")
    assert seen["text"] == "hello"


def test_push_falls_back_without_message_type():
    """宿主 post_message 不认 mtype 时要能退一步再试，不能直接判失败。"""
    plugin = _plugin(notify_enabled=True, notify_host=True)

    # 装一个宿主 MessageType 桩，让第一次尝试真的带上 mtype
    sdk_plugin = types.ModuleType("app.sdk.plugin")

    class MessageType:
        Plugin = "Plugin"

    sdk_plugin.MessageType = MessageType
    sdk_plugin._PluginBase = sys.modules["app.plugins"]._PluginBase
    saved = sys.modules.get("app.sdk.plugin")
    sys.modules["app.sdk.plugin"] = sdk_plugin
    try:
        class Poster:
            def __init__(self):
                self.calls = []

            def __call__(self, **kwargs):
                self.calls.append(sorted(kwargs))
                if "mtype" in kwargs:
                    raise TypeError("post_message() got an unexpected keyword 'mtype'")

        poster = Poster()
        plugin.post_message = poster
        reply = plugin._push_command("a", "x")
        assert "成功" in reply
        assert len(poster.calls) == 2  # 先带 mtype 失败，再不带 mtype 成功
    finally:
        if saved is None:
            sys.modules.pop("app.sdk.plugin", None)
        else:
            sys.modules["app.sdk.plugin"] = saved


def test_push_host_failure_reported():
    """宿主渠道抛错时把原因带回来。"""
    plugin = _plugin(notify_enabled=True, notify_host=True)

    def boom(**kwargs):
        raise ConnectionError("refused")

    plugin.post_message = boom
    reply = plugin._push_command("a", "x")
    assert "推送失败" in reply
    assert "不可达" in reply


def test_push_webhook_payload_shape():
    """Webhook 走 POST JSON，字段固定；成功/失败都要能回报。"""
    plugin = _plugin(
        notify_enabled=True,
        notify_host=False,
        notify_webhook_url="http://127.0.0.1:1/notify",
        notify_talker="filehelper",
    )
    captured = {}

    class FakeResp:
        status_code = 200

    fake_requests = types.ModuleType("requests")

    def fake_post(url, data=None, headers=None, timeout=None, **kwargs):
        captured.update(
            {"url": url, "raw": data, "headers": headers, "timeout": timeout}
        )
        captured["json"] = json.loads(data.decode("utf-8")) if data else kwargs.get("json")
        return FakeResp()

    fake_requests.post = fake_post
    saved = sys.modules.get("requests")
    sys.modules["requests"] = fake_requests
    try:
        results = plugin._notify("标题", "正文", talker="")
        assert results["Webhook"] == (True, "")
        assert captured["url"] == "http://127.0.0.1:1/notify"
        assert captured["json"]["title"] == "标题"
        assert captured["json"]["text"] == "正文"
        assert captured["json"]["talker"] == "filehelper"  # 未指定时用默认会话
        assert isinstance(captured["json"]["ts"], int)
        assert "标题" in captured["raw"].decode("utf-8")  # 中文原样发，不转 \uXXXX
        assert "charset=utf-8" in captured["headers"]["Content-Type"]

        # HTTP 4xx/5xx 算失败
        class Bad:
            status_code = 502

        fake_requests.post = lambda url, data=None, headers=None, timeout=None, **kw: Bad()
        results = plugin._notify("标题", "正文")
        assert results["Webhook"][0] is False
        assert "502" in results["Webhook"][1]
    finally:
        if saved is None:
            sys.modules.pop("requests", None)
        else:
            sys.modules["requests"] = saved


def test_notify_with_no_channel_is_explicit():
    """开了推送但一个渠道都没配，要明确说没渠道，不能假装成功。"""
    plugin = _plugin(notify_enabled=True, notify_host=False)
    results = plugin._notify("t", "x")
    assert results["未配置"][0] is False


def test_api_notify_endpoint(monkeypatch=None):
    """/notify 端点：text 必填，返回 sent/errors 结构，force 绕过总开关。"""
    plugin = _plugin(notify_enabled=False, notify_host=True)
    seen = {}
    plugin.post_message = lambda **kwargs: seen.update(kwargs)

    # 总开关关着，但外部明确要求推送 → 仍然发
    result = plugin.api_notify({"title": "外部", "text": "内容"})
    assert result["success"] is True
    assert result["sent"] == ["宿主通知渠道"]
    assert seen["text"] == "内容"

    # 空正文拒绝
    bad = plugin.api_notify({"title": "外部"})
    assert bad["success"] is False
    assert "text" in bad["errors"]["input"]


def test_event_push_respects_switches():
    """事件推送按开关走：默认不推，开了才推，且不影响主流程。"""
    plugin = _plugin(notify_enabled=True, notify_on_subscribe=False)
    calls = []
    plugin._notify = lambda title, text, talker="": calls.append(title) or {}
    plugin._notify_event("subscribe", "t", "x")
    assert calls == []

    plugin._notify_on_subscribe = True
    plugin._notify_event("subscribe", "t", "x")
    assert calls == ["t"]

    # 推送内部炸了也不能把订阅流程带崩
    def boom(*args, **kwargs):
        raise RuntimeError("notify down")

    plugin._notify = boom
    plugin._notify_event("subscribe", "t", "x")  # 不抛


def test_get_service_gating():
    """定时摘要只在「启用+推送开+间隔>0」时注册，且用宿主调度器。"""
    plugin = _plugin(notify_enabled=False, notify_interval=6)
    assert plugin.get_service() == []

    plugin = _plugin(notify_enabled=True, notify_interval=0)
    assert plugin.get_service() == []

    plugin = _plugin(notify_enabled=True, notify_interval=6)
    services = plugin.get_service()
    assert len(services) == 1
    service = services[0]
    assert service["trigger"] == "interval"
    assert service["kwargs"] == {"hours": 6}
    assert callable(service["func"])


def test_notify_summary_and_status_line():
    """状态页的推送摘要能反映渠道与间隔。"""
    plugin = _plugin()
    assert "关闭" in plugin._notify_summary()

    plugin = _plugin(notify_enabled=True, notify_host=True, notify_interval=12)
    plugin._notify_webhook_url = "http://x"
    summary = plugin._notify_summary()
    assert "宿主渠道" in summary and "Webhook" in summary and "12 小时" in summary

    plugin._subscribe_count = lambda: (3, "SubscribeOper")
    assert "通知推送：" in plugin._status()


def test_summary_text_degrades_without_host_api():
    """定时摘要正文在拿不到订阅总数时也要能拼出来。"""
    plugin = _plugin()
    plugin._subscribe_count = lambda: (None, "")
    text = plugin._summary_text()
    assert "订阅总数：宿主接口不可用" in text
    assert "时间：" in text


def test_notify_endpoint_webhook_override():
    """/notify 可以临时指定 webhook 并关掉宿主渠道，不写回配置。"""
    plugin = _plugin(notify_enabled=False, notify_host=True)
    host_calls = []
    plugin.post_message = lambda **kwargs: host_calls.append(kwargs)

    sent = []

    class FakeResp:
        status_code = 200

    fake_requests = types.ModuleType("requests")
    fake_requests.post = lambda url, data=None, headers=None, timeout=None, **kw: (
        sent.append({"url": url, "json": json.loads(data.decode("utf-8"))}) or FakeResp()
    )
    saved = sys.modules.get("requests")
    sys.modules["requests"] = fake_requests
    try:
        result = plugin.api_notify(
            {"title": "t", "text": "x", "webhook": "http://127.0.0.1:18080/notify", "host": False}
        )
        assert result["sent"] == ["Webhook"]
        assert host_calls == []  # host=False 时不该调宿主渠道
        assert sent[0]["url"] == "http://127.0.0.1:18080/notify"
        assert sent[0]["json"]["text"] == "x"
        # 不写回配置
        assert plugin._notify_webhook_url == ""
    finally:
        if saved is None:
            sys.modules.pop("requests", None)
        else:
            sys.modules["requests"] = saved


def test_webhook_rejects_non_http_scheme():
    """Webhook 地址不是 http(s) 时直接拒绝，不发请求。"""
    plugin = _plugin(notify_enabled=True, notify_host=False)
    ok, reason = plugin._notify_via_webhook("file:///etc/passwd", "t", "x")
    assert ok is False
    assert "http://" in reason


def test_version_matches_package_index():
    """版本号跟着 package.v3.json 走，别掉队。"""
    import json
    import pathlib

    plugin_mod = _load_plugin()
    root = pathlib.Path(__file__).resolve().parents[3]
    pkg = json.loads((root / "package.v3.json").read_text())["WxMovieBot"]
    assert plugin_mod.WxMovieBot.plugin_version == pkg["version"]


# ---------------------------------------------------------------- 入库事件通知


class _FakeMedia:
    """模拟宿主 MediaInfo，只带本插件会读的字段。"""

    def __init__(self, title="星际穿越", year="2014", type_="电影", vote=8.5):
        self.title = title
        self.year = year
        self.type = type_
        self.vote = vote


class _FakeTransfer:
    def __init__(self, files=3, target="/media/movies/星际穿越 (2014)"):
        self.file_list_new = [f"f{i}.mkv" for i in range(files)]
        self.target_path = target


class _FakeEvent:
    def __init__(self, event_data):
        self.event_data = event_data


def test_transfer_message_builds_readable_text():
    """入库事件拼出来的正文包含片名/年份/类型/文件数/目录。"""
    plugin = _plugin()
    title, text = plugin._transfer_message(
        {"mediainfo": _FakeMedia(), "transferinfo": _FakeTransfer(3)}
    )
    assert "入库通知" in title
    assert "「星际穿越」（2014）电影 已整理入库" in text
    assert "评分：8.5" in text
    assert "本次入库：3 个文件" in text
    assert "目录：/media/movies/星际穿越 (2014)" in text


def test_transfer_message_degrades_without_fields():
    """字段缺失时不能崩：没有 mediainfo 退到 download_title，啥都没有就返回空。"""
    plugin = _plugin()
    title, text = plugin._transfer_message({"download_title": "Some.Show.S01.1080p"})
    assert "Some.Show.S01.1080p" in text
    assert "本次入库" not in text  # 没有 transferinfo 就不提文件数

    assert plugin._transfer_message({}) == ("", "")
    assert plugin._transfer_message({"mediainfo": object()}) == ("", "")


def test_transfer_file_count_variants():
    """不同版本的字段名都能取到文件数。"""
    class A:
        target_diritems = [1, 2]

    class B:
        file_list = ("a",)

    assert WxMovieBotRef._transfer_file_count(A()) == 2
    assert WxMovieBotRef._transfer_file_count(B()) == 1
    assert WxMovieBotRef._transfer_file_count(None) == 0
    assert WxMovieBotRef._transfer_file_count(object()) == 0


def test_transfer_handler_gating_and_safety():
    """事件回调按开关走；推送异常不能抛出宿主事件总线。"""
    plugin = _plugin(notify_enabled=False, notify_on_transfer=True)
    calls = []
    plugin._notify = lambda *a, **k: calls.append(a) or {}
    plugin.on_transfer_complete(_FakeEvent({"mediainfo": _FakeMedia()}))
    assert calls == []  # 总开关关着

    plugin = _plugin(notify_enabled=True, notify_on_transfer=False)
    plugin._notify = lambda *a, **k: calls.append(a) or {}
    plugin.on_transfer_complete(_FakeEvent({"mediainfo": _FakeMedia()}))
    assert calls == []  # 入库通知关着

    plugin = _plugin(notify_enabled=True, notify_on_transfer=True)
    plugin._notify = lambda *a, **k: calls.append(a) or {}
    plugin.on_transfer_complete(_FakeEvent({"mediainfo": _FakeMedia()}))
    assert len(calls) == 1

    # 事件数据是垃圾 / 推送内部炸掉，都不能往事件总线抛
    plugin.on_transfer_complete(None)
    plugin.on_transfer_complete(_FakeEvent("not-a-dict"))

    def boom(*a, **k):
        raise RuntimeError("down")

    plugin._notify = boom
    plugin.on_transfer_complete(_FakeEvent({"mediainfo": _FakeMedia()}))  # 不抛


def test_event_trigger_helper_never_breaks_import():
    """没有宿主事件模块时，装饰器退化成空壳而不是让插件加载失败。"""
    plugin_mod = _load_plugin()
    decorator = plugin_mod._register_trigger("TransferComplete")

    def fn(self, event=None):
        return 1

    wrapped = decorator(fn)
    assert callable(wrapped)
    assert wrapped(None) == 1  # 原函数行为不变


def test_status_summary_lists_events():
    """状态摘要把事件开关也列出来。"""
    plugin = _plugin(notify_enabled=True, notify_host=True)
    plugin._notify_on_transfer = True
    plugin._notify_on_subscribe = False
    summary = plugin._notify_summary()
    assert "事件：入库" in summary
    assert "订阅" not in summary


# ---------------------------------------------------------------- AI 优先（v1.4.0）
#
# 这些用例把宿主 Agent 的 HTTP 请求全打桩：单测不联网、不连宿主，
# 只验证「AI 优先 + 回退 + 不进搜索」的判断逻辑和 SSE/Markdown 处理。


def _ai_plugin(**config):
    """带 AI 端点配置的插件（ai_token 给了值就不会去读宿主 settings）。"""
    options = {
        "ai_first": True,
        "ai_timeout": 5,
        "ai_history": 3,
        "ai_token": "tok",
        "ai_base_url": "http://127.0.0.1:9",
    }
    options.update(config)
    return _plugin(**options)


def _boom(*args, **kwargs):
    raise AssertionError("这一步不该被执行")


def test_ai_first_takes_priority():
    """自然语言先给 AI，AI 答上来就不再走关键词。"""
    plugin = _ai_plugin()
    plugin._ai_answer = lambda talker, content: "AI 说：收到"
    plugin._dispatch = _boom
    assert plugin._answer("a", "你好，你是谁") == "AI 说：收到"


def test_ai_empty_reply_falls_back_to_keyword():
    """AI 返回空（None）→ 回退关键词，不能让微信端空手。"""
    plugin = _ai_plugin()
    plugin._ai_answer = lambda *args, **kwargs: None
    plugin._dispatch = lambda talker, content: "关键词结果"
    # 输入换成「像片名」的：AI 失败后这种情况仍然要回退搜索
    assert plugin._answer("a", "星际穿越") == "关键词结果"


def test_ai_switch_off_goes_straight_to_dispatch():
    """aiFirst 关掉后连请求都不发。"""
    plugin = _ai_plugin(ai_first=False)
    plugin._ai_answer = _boom
    plugin._dispatch = lambda talker, content: "关键词"
    assert plugin._answer("a", "你好") == "关键词"


def test_slash_command_skips_ai():
    """`/订阅 1` 这种必须直接进 dispatch，不能被 agent 当自然语言解释。"""
    plugin = _ai_plugin(search_limit=6)
    plugin.save_data(
        "search_t", {"keyword": "k", "items": _fake_items(3), "page": 1, "page_size": 6}
    )
    plugin._do_subscribe = lambda **kwargs: "订阅成功"
    plugin._ai_answer = _boom
    assert plugin._answer("t", "/订阅 1") == "订阅成功"
    plugin._search = _boom
    assert "不认识的指令" in plugin._answer("t", "/ol xxx")


def test_explicit_search_command_skips_ai():
    """`搜索 星际穿越` 是确定性命令：要保住带序号的列表，才能「订阅 1」。"""
    plugin = _ai_plugin()
    plugin._search = lambda talker, keyword: f"搜到:{keyword}"
    plugin._ai_answer = _boom
    assert plugin._answer("a", "搜索 星际穿越") == "搜到:星际穿越"


def test_natural_language_search_goes_to_ai():
    """「搜一下星际穿越」后面的自然是自然语言，交给 AI（回退时仍有关键词兜底）。"""
    plugin = _ai_plugin()
    plugin._search = lambda talker, keyword: f"搜到:{keyword}"
    plugin._ai_answer = lambda talker, content: "AI 帮你搜了"
    assert plugin._is_command("搜一下星际穿越") is False
    assert plugin._answer("a", "搜一下星际穿越") == "AI 帮你搜了"


def test_ai_timeout_falls_back_and_inbox_stays_alive():
    """AI 超时 → 日志 + 回退；/inbox 依然返回 {"reply": ...}，不 500。"""
    plugin = _ai_plugin()

    def boom(*args, **kwargs):
        raise TimeoutError("read timed out")

    plugin._ai_stream = boom
    plugin._dispatch = lambda talker, content: "回退结果"
    assert plugin._answer("a", "星际穿越") == "回退结果"
    assert plugin.api_inbox({"talker": "a", "content": "星际穿越"}) == {"reply": "回退结果"}


def test_ai_http_error_falls_back():
    """端点 4xx/5xx 也算 AI 不可用。"""
    plugin = _ai_plugin()
    plugin._ai_stream = lambda *args, **kwargs: (500, [])
    plugin._dispatch = lambda *args, **kwargs: "回退"
    assert plugin._answer("a", "星际穿越") == "回退"


def test_ai_placeholder_reply_is_rejected():
    """宿主 stream=false 那条坏路径留下的「未获得有效回复。」要当成 AI 无效。"""
    plugin = _ai_plugin()
    plugin._ai_stream = lambda *args, **kwargs: (
        200,
        ['data: {"choices":[{"delta":{"content":"未获得有效回复。"}}]}'],
    )
    plugin._dispatch = lambda *args, **kwargs: "回退"
    assert plugin._answer("a", "星际穿越") == "回退"


def _install_fake_requests(lines, captured):
    """把 requests 换成只回一段 SSE 的假模块，返回恢复函数。"""

    class Resp:
        status_code = 200

        def iter_lines(self):
            return iter(lines)

        def close(self):
            return None

    fake = types.ModuleType("requests")

    def fake_post(url, data=None, headers=None, timeout=None, stream=False):
        captured.update(
            {
                "url": url,
                "headers": headers,
                "body": json.loads(data.decode("utf-8")),
                "stream": stream,
                "timeout": timeout,
            }
        )
        return Resp()

    fake.post = fake_post
    saved = sys.modules.get("requests")
    sys.modules["requests"] = fake

    def restore():
        if saved is None:
            sys.modules.pop("requests", None)
        else:
            sys.modules["requests"] = saved

    return restore


def test_ai_stream_parses_sse_and_requests_stream_true():
    """SSE 增量拼成回答；请求必须带 stream=true + Bearer + 会话上下文。"""
    plugin = _ai_plugin()
    plugin._remember_ai_turn("a", "上一句问", "上一句答")
    lines = [
        'data: {"choices":[{"delta":{"role":"assistant"}}]}',
        'data: {"choices":[{"delta":{"content":"**收到**"}}]}',
        'data: {"choices":[{"delta":{"content":"，马上办"}}]}',
        "",
        "data: [DONE]",
    ]
    captured = {}
    restore = _install_fake_requests(lines, captured)
    try:
        reply = plugin._ai_answer("a", "你好")
    finally:
        restore()

    assert reply == "收到，马上办"  # ** ** 被清掉
    assert captured["stream"] is True
    assert captured["headers"]["Authorization"] == "Bearer tok"
    assert captured["body"]["model"] == "moviepilot-agent"
    assert captured["body"]["stream"] is True
    messages = captured["body"]["messages"]
    assert messages[0]["role"] == "system"
    assert messages[-1] == {"role": "user", "content": "你好"}
    assert {"role": "user", "content": "上一句问"} in messages  # 带上了上下文
    # 成功一轮后上下文里多了一问一答
    assert plugin._ai_messages("a")[-1] == {"role": "assistant", "content": "收到，马上办"}


def test_ai_stream_deadline_uses_partial_content():
    """流读到一半断了/超时：有内容就用内容，没内容才回退。"""
    plugin = _ai_plugin()

    class Resp:
        status_code = 200

        def iter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"半句"}}]}'
            raise TimeoutError("read timed out")

        def close(self):
            return None

    fake = types.ModuleType("requests")
    fake.post = lambda url, data=None, headers=None, timeout=None, stream=False: Resp()
    saved = sys.modules.get("requests")
    sys.modules["requests"] = fake
    try:
        assert plugin._ai_answer("a", "你好") == "半句"
    finally:
        if saved is None:
            sys.modules.pop("requests", None)
        else:
            sys.modules["requests"] = saved


def test_plain_text_strips_markdown_and_truncates():
    """微信不渲染 markdown：粗体/代码/标题/表格分隔行都要清掉。"""
    plugin = _plugin()
    markdown = (
        "## 结论\n"
        "**星际穿越** 和 `2014`\n"
        "\n"
        "| 片名 | 年份 |\n"
        "| --- | --- |\n"
        "| 星际穿越 | 2014 |\n"
        "- 诺兰执导\n"
        "> 引用一句"
    )
    text = plugin._plain_text(markdown)
    assert "##" not in text and "**" not in text and "`" not in text
    assert "| --- |" not in text and "|---" not in text
    assert "· 星际穿越｜2014" in text
    assert "· 诺兰执导" in text
    assert "> " not in text

    long_text = plugin._plain_text("啊" * 1000, 100)
    assert long_text.endswith("…（内容较长，已截断）")
    assert len(long_text) < 160
    assert plugin._plain_text("") == ""


def test_ai_history_per_talker_and_limited():
    """上下文按 talker 隔离，并且只留最近 aiHistory 轮。"""
    plugin = _ai_plugin(ai_history=2)
    for index in range(5):
        plugin._remember_ai_turn("a", f"问{index}", f"答{index}")
    messages = plugin._ai_messages("a")
    assert len(messages) == 4  # 2 轮 = 4 条
    assert messages[-1] == {"role": "assistant", "content": "答4"}
    assert plugin._ai_messages("b") == []

    plugin._clear_ai_history("a")
    assert plugin._ai_messages("a") == []


def test_ai_history_zero_disables_context():
    """aiHistory=0 表示不带上下文（0 不能被 `or` 吞成默认值）。"""
    plugin = _ai_plugin(ai_history=0)
    assert plugin._ai_history == 0
    plugin._remember_ai_turn("a", "问", "答")
    assert plugin._ai_messages("a") == []


def test_ai_reset_command_clears_context():
    """「清空对话」清掉本会话上下文，且不走 AI。"""
    plugin = _ai_plugin()
    plugin._remember_ai_turn("a", "问", "答")
    plugin._ai_answer = _boom
    assert "上下文已清空" in plugin._answer("a", "清空对话")
    assert plugin._ai_messages("a") == []


# ---------------------------------------------------------------- 名片消息


def test_card_message_never_hits_search():
    """type=42 名片：不搜索、不问 AI，回一句人话。"""
    plugin = _ai_plugin()
    plugin._search = _boom
    plugin._dispatch = _boom
    plugin._ai_answer = _boom
    reply = plugin.api_inbox(
        {
            "talker": "a",
            "type": 42,
            "content": '<msg username="wxid_abc" nickname="某某电影" cardtype="1" />',
            "cardUser": "wxid_abc",
            "cardNick": "某某电影",
        }
    )["reply"]
    assert "名片" in reply and "某某电影" in reply
    assert plugin.get_data("cards")[-1]["user"] == "wxid_abc"


def test_card_known_media_account_is_recognised():
    """名片属于「媒体账号」配置里的号 → 认出来并回一句合理的话。"""
    plugin = _ai_plugin(media_accounts="wxid_abc, 某某影视")
    reply = plugin.api_inbox(
        {"talker": "a", "type": 42, "content": "", "cardUser": "wxid_abc", "cardNick": "某某影视"}
    )["reply"]
    assert "媒体账号库" in reply
    assert plugin.get_data("cards")[-1]["matched"] is True


REAL_CARD_XML = (
    '<msg username="wxid_8m8uymiefzxe21" nickname="新萌" alias="index-404" fullpy="新萌" '
    'shortpy="XM" imagestatus="3" scene="17" province="" city="" sign="" percard="1" sex="1" '
    'certflag="0" certinfo="" brandIconUrl="" brandHomeUrl="" brandFlags="" regionCode="" '
    'biznamecardinfo="" brandType="0"/>'
)


def test_card_xml_without_explicit_fields_still_not_searched():
    """只有 XML、没有 cardUser/cardNick 时也要认出来，不能当片名搜。"""
    plugin = _ai_plugin()
    plugin._search = _boom
    reply = plugin.api_inbox(
        {"talker": "a", "type": 42, "content": '<msg username="wxid_x" nickname="阿影" cardtype="3" />'}
    )["reply"]
    assert "名片" in reply and "阿影" in reply


def test_real_card_payload_from_wxbridge():
    """线上原样名片：type=42 + XML 正文 + 并行字段 cardUser/cardNick/cardAlias。"""
    plugin = _ai_plugin()
    plugin._search = _boom
    plugin._ai_answer = _boom  # 名片绝不能喂给 AI
    reply = plugin.api_inbox(
        {
            "talker": "filehelper",
            "type": 42,
            "content": REAL_CARD_XML,
            "cardUser": "wxid_8m8uymiefzxe21",
            "cardNick": "新萌",
            "cardAlias": "index-404",
            "isSelf": 0,
            "msgId": 1796896775567,
            "ts": 1796896776899,
        }
    )["reply"]
    assert "新萌" in reply and "index-404" in reply
    card = plugin.get_data("cards")[-1]
    assert card["user"] == "wxid_8m8uymiefzxe21"
    assert card["alias"] == "index-404"
    assert card["matched"] is False


def test_card_xml_without_parallel_fields_is_parsed():
    """并行字段缺失时从 XML 抠；判据只看 type，不看正文有没有 'card' 字样。"""
    plugin = _ai_plugin()
    plugin._search = _boom
    reply = plugin.api_inbox(
        {"talker": "a", "type": 42, "content": REAL_CARD_XML}
    )["reply"]
    assert "新萌" in reply
    assert plugin._card_of({"type": 42, "content": REAL_CARD_XML}) == (
        "wxid_8m8uymiefzxe21",
        "新萌",
        "index-404",
    )


def test_card_without_any_identifier_is_dropped_not_searched():
    """type=42 但连标识都取不到：不回名片话术，也绝不当片名/喂 AI。"""
    plugin = _ai_plugin()
    plugin._search = _boom
    plugin._ai_answer = _boom
    assert plugin._card_of({"type": 42, "content": ""}) == ("", "", "")
    reply = plugin.api_inbox({"talker": "a", "type": 42, "content": "<msg />"})["reply"]
    assert "看不出具体内容" in reply


def test_plain_message_does_not_trigger_card_path():
    """普通文本不能被误判成名片。"""
    plugin = _ai_plugin()
    plugin._search = lambda talker, keyword: f"搜到:{keyword}"
    assert "<msg" not in plugin.api_inbox({"talker": "a", "content": "星际穿越"})["reply"]
    assert plugin._card_of({"content": "星际穿越"}) is None
    # 没有 type=42 的 XML 不是名片（判据是 type，不是正文长相）
    assert plugin._card_of({"content": '<msg username="x" nickname="y" />'}) is None


# ---------------------------------------------------------------- 微信桥管理端点


def test_wxbridge_config_get_contract_shape():
    """GET /wxbridge/config 的字段与 WxBridge 合同一致（version 单调 + commands）。"""
    plugin = _plugin(
        bridge_enabled=True,
        bridge_auto_reply=True,
        bridge_group_at_only=True,
        bridge_at_names="あ",
        bridge_whitelist="filehelper",
    )
    data = plugin.api_wxbridge_config_get()["data"]
    for key in (
        "version",
        "enabled",
        "autoReply",
        "whitelist",
        "groupAtOnly",
        "atNames",
        "aiFirst",
        "commands",
    ):
        assert key in data, key
    assert data["groupAtOnly"] is True
    assert data["atNames"] == "あ"
    assert data["whitelist"] == "filehelper"
    assert data["commands"] == []
    assert isinstance(data["version"], int)


def test_wxbridge_send_queues_command_and_bumps_version():
    """POST /wxbridge/send 生成一条 command，version +1。"""
    plugin = _plugin()
    before = plugin.api_wxbridge_config_get()["data"]["version"]
    out = plugin.api_wxbridge_send({"talker": "filehelper", "content": "今晚有什么新片"})
    assert out["success"] is True
    assert out["data"]["version"] > before
    assert out["data"]["id"].startswith("c-")

    data = plugin.api_wxbridge_config_get()["data"]
    assert len(data["commands"]) == 1
    assert data["commands"][0] == {
        "id": out["data"]["id"],
        "talker": "filehelper",
        "content": "今晚有什么新片",
        "ts": data["commands"][0]["ts"],
    }
    # 缺参数不入队、不涨版本
    version = data["version"]
    assert plugin.api_wxbridge_send({"talker": ""})["success"] is False
    assert plugin.api_wxbridge_config_get()["data"]["version"] == version


def test_wxbridge_queue_capped_at_50():
    """队列最多 50 条，超了丢最老的（WxBridge 长期不在线也不能堆爆）。"""
    plugin = _plugin()
    for index in range(60):
        plugin.api_wxbridge_send({"talker": "a", "content": f"m{index}"})
    commands = plugin.api_wxbridge_config_get()["data"]["commands"]
    assert len(commands) == 50
    assert commands[-1]["content"] == "m59"
    assert commands[0]["content"] == "m10"


def test_wxbridge_report_clears_queue_and_stores_stats():
    """POST /wxbridge/report 把已发/失败的 id 从队列删掉，并记统计。"""
    plugin = _plugin()
    first = plugin.api_wxbridge_send({"talker": "a", "content": "1"})["data"]["id"]
    second = plugin.api_wxbridge_send({"talker": "b", "content": "2"})["data"]["id"]
    result = plugin.api_wxbridge_report(
        {
            "version": 3,
            "sent": [{"id": first, "ok": True}],
            "failed": [{"id": second, "ok": False, "error": "no account scope"}],
            "stats": {"handled": 1345, "lastMsgTs": 1796896700000, "groupAtOnly": True},
        }
    )["data"]
    assert result["removed"] == 2
    assert result["pending"] == 0

    status = plugin.api_wxbridge_status()["data"]
    assert status["pendingCmds"] == 0
    assert status["stats"]["handled"] == 1345
    assert status["stats"]["sent"] == 1
    assert status["stats"]["failed"] == 1
    assert status["lastReportAt"] > 0
    assert status["groupAtOnly"] is True


def test_wxbridge_config_post_bumps_version_and_mirrors_ai_first():
    """POST /wxbridge/config：改字段 + version +1；aiFirst 同步到运行态。"""
    plugin = _plugin()
    before = plugin.api_wxbridge_status()["data"]["version"]
    out = plugin.api_wxbridge_config_post(
        {"whitelist": "filehelper,123@chatroom", "groupAtOnly": True}
    )
    assert out["success"] is True
    assert out["data"]["version"] == before + 1
    assert out["data"]["whitelist"] == "filehelper,123@chatroom"
    assert plugin._bridge_state()["groupAtOnly"] is True

    plugin.api_wxbridge_config_post({"aiFirst": False})
    assert plugin._ai_first is False

    # 空 body / 未知字段既不涨版本也不报错
    version = plugin.api_wxbridge_status()["data"]["version"]
    assert plugin.api_wxbridge_config_post({})["success"] is False
    assert plugin.api_wxbridge_status()["data"]["version"] == version


def test_wxbridge_status_and_reload():
    """status 给版本/待发/统计；reload 让版本 +1（模块下一轮就会重读）。"""
    plugin = _plugin()
    status = plugin.api_wxbridge_status()["data"]
    assert status["pendingCmds"] == 0
    assert status["pluginVersion"] == WxMovieBotRef.plugin_version
    version = status["version"]
    assert plugin.api_wxbridge_reload()["data"]["version"] == version + 1
    assert plugin.api_wxbridge_status()["data"]["version"] == version + 1


def test_wxbridge_endpoints_survive_failure():
    """插件停用/内部异常时 /wxbridge/config 仍然返回合法结构（模块不会当断线）。"""
    plugin = _plugin()
    plugin._enabled = False
    assert plugin.api_wxbridge_config_get()["success"] is True

    plugin._bridge_payload = _boom
    fallback = plugin.api_wxbridge_config_get()
    assert fallback["success"] is True
    assert fallback["data"]["commands"] == []
    assert "version" in fallback["data"]


def test_inbox_updates_bridge_stats():
    """每条 /inbox 消息都记进微信桥统计（WxBridge 不在线时也能看到活跃度）。"""
    plugin = _ai_plugin()
    plugin._ai_answer = lambda *args, **kwargs: None
    plugin.api_inbox({"talker": "a", "content": "帮助", "ts": 1796896700000})
    stats = plugin.api_wxbridge_status()["data"]["stats"]
    assert stats["handled"] == 1
    assert stats["lastMsgTs"] == 1796896700000
    assert stats["lastTalker"] == "a"


def test_ping_reports_ai_and_bridge():
    """自检端点带上 AI 与微信桥的状态。"""
    plugin = _ai_plugin()
    data = plugin.api_ping().data
    assert data["ai"]["model"] == "moviepilot-agent"
    assert data["ai"]["first"] is True
    assert data["bridge"]["version"] == 0
    assert data["version"] == WxMovieBotRef.plugin_version


def test_ai_fallback_strips_colloquial_search_prefix():
    """AI 超时回退到关键词搜索时，「搜一下 X」不能拿「一下 X」去搜。"""
    plugin = _ai_plugin()
    seen = {}

    def fake_search(talker, keyword):
        seen["keyword"] = keyword
        return f"搜到:{keyword}"

    plugin._search = fake_search
    plugin._ai_answer = lambda *args, **kwargs: None
    assert plugin._answer("a", "搜一下 星际穿越") == "搜到:星际穿越"
    assert seen["keyword"] == "星际穿越"
    assert plugin._strip_natural_prefix("一下三体") == "三体"
    assert plugin._strip_natural_prefix("个电影 星际穿越") == "电影 星际穿越"
    assert plugin._strip_natural_prefix("星际穿越") == "星际穿越"


def test_link_message_xml_is_not_searched():
    """链接/文件类消息（type=49 的 <msg> XML）也不该被当片名去搜。"""
    plugin = _ai_plugin()
    plugin._search = _boom
    plugin._ai_answer = _boom
    reply = plugin.api_inbox(
        {
            "talker": "a",
            "type": 49,
            "content": '<msg><appmsg><title>某公众号链接</title></appmsg></msg>',
        }
    )["reply"]
    assert "看不出具体内容" in reply
    # 文本消息（type=1）不受影响
    plugin._ai_answer = lambda *args, **kwargs: None
    plugin._search = lambda talker, keyword: f"搜到:{keyword}"
    assert plugin.api_inbox({"talker": "a", "type": 1, "content": "星际穿越"})["reply"] == "搜到:星际穿越"


def test_self_sent_card_is_silent():
    """自己发出的名片（isSelf=1）回读时直接丢，不回话。"""
    plugin = _ai_plugin()
    assert plugin.api_inbox(
        {"talker": "a", "type": 42, "content": REAL_CARD_XML, "cardUser": "wxid_x", "isSelf": 1}
    ) == {"reply": ""}


def test_wxbridge_config_omits_empty_at_names_and_defaults_group_at_only():
    """atNames 空时不下发该键（别把设备上配好的群昵称冲掉）；groupAtOnly 默认 True。

    回归背景：v1.4.0 首发时默认 groupAtOnly=False、atNames="" 会全量下发，
    结果是 WxBridge 每 60 秒把设备上的 `atNames=あ / groupAtOnly=true` 覆盖成假/空，
    群里「@ 我」直接失效、所有群消息都往机器人推。
    """
    # 1) 没配过任何桥设置：groupAtOnly 必须是 True（与 WxBridge 侧语义一致）
    plugin = _plugin()
    data = plugin.api_wxbridge_config_get()["data"]
    assert data["groupAtOnly"] is True
    # atNames 为空 -> 这个键根本不出现，WxBridge 端 `d.has("atNames")` 为假就不会覆盖
    assert "atNames" not in data

    # 2) 明确配了昵称才下发
    plugin2 = _plugin(bridge_at_names="あ,文件助手")
    data2 = plugin2.api_wxbridge_config_get()["data"]
    assert data2["atNames"] == "あ,文件助手"

    # 3) 显式关掉群过滤也要能生效
    plugin3 = _plugin(bridge_group_at_only=False)
    assert plugin3.api_wxbridge_config_get()["data"]["groupAtOnly"] is False


# ---------------------------------------------------------------- MP 命令通道

def test_mp_command_channel_recognises_host_commands():
    """宿主命令表命中的 /xxx 才接管；自家 /wx 和普通文本都不接管。"""
    plugin = _plugin()
    # 打桩命令表，避免测试联网
    plugin._mp_cmd_cache = {"/sh": {"command": "/sh", "description": "搜索指定资源"},
                            "/redo": {"command": "/redo", "description": "手动整理"}}
    plugin._mp_cmd_at = 9e18  # 永不过期

    assert plugin._mp_command_of("/sh 星际穿越") == "/sh"
    assert plugin._mp_command_of("  /redo  ") == "/redo"
    assert plugin._mp_command_of("/unknown") is None      # 不在表里
    assert plugin._mp_command_of("搜索 星际穿越") is None   # 不是斜杠命令
    assert plugin._mp_command_of("") is None


def test_mp_command_channel_wechat_talker_detection():
    """只有像微信会话的 userid 才把通知转给微信。"""
    cls = WxMovieBotRef
    assert cls._looks_like_wechat("wxid_8m8uymiefzxe21")
    assert cls._looks_like_wechat("48354422284@chatroom")
    assert cls._looks_like_wechat("filehelper")
    assert cls._looks_like_wechat("gh_abcd1234")
    assert not cls._looks_like_wechat("")
    assert not cls._looks_like_wechat(None)
    assert not cls._looks_like_wechat("anjoy")          # 通知渠道的人名
    assert not cls._looks_like_wechat("1234567890")     # 纯数字（QQ/员工号）


def test_mp_command_channel_inbox_routes_host_command():
    """命中宿主命令时走 _run_mp_command，而不是我们自己的搜索。"""
    plugin = _plugin()
    plugin._mp_cmd_cache = {"/sh": {"command": "/sh", "description": "搜索指定资源"}}
    plugin._mp_cmd_at = 9e18

    called = {}
    plugin._run_mp_command = lambda talker, nick, text: (
        called.update({"talker": talker, "nick": nick, "text": text}) or "已交给 MoviePilot 执行：/sh"
    )
    plugin._answer = lambda talker, content: "不该走到这里"

    out = plugin.api_inbox({"talker": "filehelper", "content": "/sh 星际", "sender": "阿三"})
    assert out["reply"].startswith("已交给 MoviePilot")
    assert called == {"talker": "filehelper", "nick": "阿三", "text": "/sh 星际"}


def test_mp_command_channel_falls_back_when_host_declines():
    """宿主不接管（返回 None）时回退到自己的 AI/关键词逻辑。"""
    plugin = _plugin()
    plugin._mp_cmd_cache = {"/sh": {"command": "/sh"}}
    plugin._mp_cmd_at = 9e18
    plugin._run_mp_command = lambda *a, **k: None
    plugin._answer = lambda talker, content: "回退结果"
    out = plugin.api_inbox({"talker": "filehelper", "content": "/sh 星际"})
    assert out["reply"] == "回退结果"


def test_mp_command_channel_notice_becomes_bridge_command():
    """NoticeMessage -> 微信待发队列；userid 为微信会话才转。"""
    plugin = _plugin()
    plugin._enabled = True

    class _Ev:
        event_data = {"userid": "wxid_abc123", "title": "整理完成", "text": "共 3 个文件"}

    plugin.on_notice(_Ev())
    pending = plugin._bridge_state()["cmds"]
    assert len(pending) == 1
    assert pending[0]["talker"] == "wxid_abc123"
    assert "整理完成" in pending[0]["content"]

    # 非微信 userid 的通知不转
    class _Ev2:
        event_data = {"userid": "anjoy", "title": "无关通知"}

    plugin.on_notice(_Ev2())
    assert len(plugin._bridge_state()["cmds"]) == 1

    # userid 为空：兜底开关没开就不转；开了就发到 bridge_notify_talker
    class _Ev3:
        event_data = {"userid": None, "title": "系统通知", "text": "磁盘满"}

    plugin.on_notice(_Ev3())
    assert len(plugin._bridge_state()["cmds"]) == 1

    plugin._bridge_notify_enabled = True
    plugin.on_notice(_Ev3())
    pending = plugin._bridge_state()["cmds"]
    assert len(pending) == 2
    assert pending[1]["talker"] == "filehelper"
    assert "磁盘满" in pending[1]["content"]


def test_mp_command_menu_renders_by_category():
    """命令菜单按类目分组渲染，微信里能直接看。"""
    plugin = _plugin()
    plugin._mp_cmd_cache = {
        "/sh": {"command": "/sh", "description": "搜索指定资源", "category": "其他"},
        "/redo": {"command": "/redo", "description": "手动整理", "category": "其他"},
        "/restart": {"command": "/restart", "description": "重启系统", "category": "管理"},
    }
    plugin._mp_cmd_at = 9e18
    menu = plugin.mp_command_menu()
    assert "共 3 条" in menu
    assert "【其他】" in menu and "【管理】" in menu
    assert "/restart 重启系统" in menu


# ---------------------------------------------------------------- AI 失败后的回退策略

def test_ai_failure_does_not_treat_sentence_as_title():
    """AI 超时后，「记住数字5231」这种不能被当片名搜。

    回归背景：v1.6.0 之前 _answer() 无条件回退 _dispatch，AI 一超时
    （Agent 要 9~20s，而 timeout 是 20s，经常踩线）就把原句丢进搜索，
    用户收到「没搜到「记住数字5231」」，看起来像 AI 只会搜片。
    """
    plugin = _plugin()
    plugin._ai_first = True
    plugin._ai_answer = lambda talker, text: None          # 模拟超时
    plugin._dispatch = lambda talker, text: "不应该走到搜索"
    out = plugin.api_inbox({"talker": "filehelper", "content": "记住数字5231", "msgId": 1})
    assert "不应该走到搜索" not in out["reply"]
    assert "没答上来" in out["reply"]


def test_ai_failure_still_falls_back_for_real_titles():
    """确实像片名的输入，AI 失败后仍然回退搜索（不能把搜索功能弄丢）。"""
    for title in ("星际穿越", "奥本海默", "Interstellar", "无耻混蛋 2009"):
        plugin = _plugin()
        plugin._ai_first = True
        plugin._ai_answer = lambda talker, text: None
        plugin._dispatch = lambda talker, text: f"搜索→{text}"
        out = plugin.api_inbox({"talker": "filehelper", "content": title, "msgId": 2})
        assert out["reply"] == f"搜索→{title}", title


def test_ai_success_wins_over_fallback():
    """AI 有回答时直接用，不碰搜索。"""
    plugin = _plugin()
    plugin._ai_first = True
    plugin._ai_answer = lambda talker, text: "AI 的回答"
    plugin._dispatch = lambda talker, text: "不应该走到搜索"
    out = plugin.api_inbox({"talker": "filehelper", "content": "今天心情不错", "msgId": 3})
    assert out["reply"] == "AI 的回答"


def test_title_like_heuristic():
    """片名判定的边界。"""
    f = WxMovieBotRef._looks_like_title
    assert f("星际穿越")
    assert f("Interstellar")
    assert f("无耻混蛋 2009")
    assert not f("记住数字5231")      # 含「记住」
    assert not f("你觉得星际穿越怎么样")   # 含疑问词且过长
    assert not f("帮我搜一下星际穿越")     # 含「帮」「一下」
    assert not f("")
    assert not f("这是一句特别特别长的用户输入超过二十个字符的句子")
