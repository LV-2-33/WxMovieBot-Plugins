"""WxMovieBot 的纯逻辑测试：不连宿主、不联网，只测指令解析和文本拼装。

宿主侧完整回归请用 MoviePilot 的 venv 跑：
    ../MoviePilot/.venv/bin/python -m pytest tests/v3/wxmoviebot
"""

import importlib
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
    logging_mod.logger = types.SimpleNamespace(info=print, warning=print, error=print)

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


def test_meta_and_lifecycle():
    """元数据完整、init_plugin 可重复执行、停用后 get_state 为 False。"""
    plugin_mod = _load_plugin()
    plugin = plugin_mod.WxMovieBot()
    assert plugin.plugin_name and plugin.plugin_version == "1.0.0"
    assert plugin.get_state() is False
    plugin.init_plugin({"enabled": True, "search_limit": 3})
    plugin.init_plugin({"enabled": True, "search_limit": 99})
    assert plugin.get_state() is True
    assert plugin._search_limit == 15
    plugin.stop_service()
    assert plugin.get_state() is False


def test_help_and_status():
    """帮助和状态不依赖宿主能力。"""
    plugin_mod = _load_plugin()
    plugin = plugin_mod.WxMovieBot()
    plugin.init_plugin({"enabled": True})
    assert "搜索 片名" in plugin._dispatch("a", "帮助")
    status = plugin._dispatch("a", "状态")
    assert "已处理消息" in status


def test_type_text_mapping():
    """MediaType 枚举转中文不出现 'MediaType.MOVIE' 这种脏文本。"""
    plugin_mod = _load_plugin()
    plugin = plugin_mod.WxMovieBot()

    class Fake:
        def __init__(self, value):
            self.value = value

    assert plugin._type_text(Fake("电影")) == "电影"
    assert plugin._type_text(Fake("电视剧")) == "剧集"
    assert plugin._type_text(None) == "未知"


def test_cache_key_is_safe():
    """会话 id 里带奇怪字符时缓存键仍然稳定可用。"""
    plugin_mod = _load_plugin()
    plugin = plugin_mod.WxMovieBot()
    assert plugin._cache_key("filehelper") == "filehelper"
    assert plugin._cache_key("123@chatroom") == "123@chatroom"
    assert plugin._cache_key("a/b\\c d") == "a_b_c_d"
    assert plugin._cache_key("") == "default"


def test_subscribe_index_without_cache():
    """没搜过就订阅序号，要给可读提示而不是抛异常。"""
    plugin_mod = _load_plugin()
    plugin = plugin_mod.WxMovieBot()
    plugin.init_plugin({"enabled": True})
    assert "先发「搜索" in plugin._subscribe_by_index("a", 1)
