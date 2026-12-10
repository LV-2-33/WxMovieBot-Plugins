"""
微信影视助手（WxMovieBot）

把「微信桥（WxBridge）」转发过来的微信消息，变成 MoviePilot 里的搜索 / 订阅 / 状态查询，
再把结果作为 `{"reply": "..."}` 同步返回，由 WxBridge 发回原来的微信会话。

链路：

    微信消息 ──WxBridge──▶ POST /api/v1/plugin/WxMovieBot/inbox
                              │
                              ▼
                        MediaSearchOwner().search()  /  SubscribeChain().add()
                              │
                              ▼
                        {"reply": "…"} ──WxBridge──▶ 微信会话

设计取向：

- 只用 V3 稳定入口（``app.sdk`` / ``app.chain.media.search`` / ``app.chain.subscribe``），
  不碰宿主 ORM 和内部会话。
- 不做多轮状态机（那套 ``MediaInteractionChain`` 要配通知渠道和按钮回调，微信侧给不了），
  改为「搜索结果按会话缓存 → 回复序号订阅」，一条消息一轮，微信里读起来也干净。
- 端点同步返回，不排队、不起后台线程；搜索本身是宿主同步方法，超时由 WxBridge 侧 15s 兜底。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Body

from app import schemas

# V3 稳定入口在 app.sdk.plugin，旧包根 app.plugins 只在宿主挂了兼容层时才可用。
# 两种都试一遍，避免因为一行 import 让整个插件加载失败。
try:
    from app.sdk.plugin import _PluginBase
except ImportError:  # pragma: no cover - 兼容旧宿主
    from app.plugins import _PluginBase

try:
    from app.sdk.logging import logger
except ImportError:  # pragma: no cover - 兼容极早期 V3 快照
    try:
        from app.log import logger
    except ImportError:
        import logging

        logger = logging.getLogger("wxmoviebot")


# 指令正则：允许「订阅 1」「dy 1」「订阅 片名 2014」这些写法
_RE_SUB_INDEX = re.compile(r"^(?:订阅|dy|sub)\s*(\d{1,2})$", re.IGNORECASE)
_RE_SUB_TEXT = re.compile(r"^(?:订阅|dy|sub)\s+(.+)$", re.IGNORECASE)
_RE_SEARCH = re.compile(r"^(?:搜索|找|搜|s|search)\s*(.+)$", re.IGNORECASE)
_RE_YEAR = re.compile(r"^(.*?)[\s（(]+((?:19|20)\d{2})[)）]?$")

HELP_TEXT = (
    "微信影视助手\n"
    "· 搜索 片名 —— 搜电影/剧集\n"
    "· 订阅 1 —— 订阅上次搜索的第 1 条\n"
    "· 订阅 片名 2014 —— 直接按片名+年份订阅\n"
    "· 状态 —— 看插件状态\n"
    "· 帮助 —— 看这份说明"
)


class WxMovieBot(_PluginBase):
    """接收微信消息并在 MoviePilot 中执行搜索/订阅的桥接插件。"""

    # ---- 插件元数据 ----
    plugin_name = "微信影视助手"
    plugin_desc = "接收微信桥（WxBridge）推送的微信消息，自动搜索/订阅影视，并把结果回给微信"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "1.0.0"
    plugin_author = "YG"
    author_url = "https://github.com/"
    plugin_config_prefix = "wxmoviebot_"
    plugin_order = 20
    auth_level = 1

    # ---- 运行时状态（init_plugin 重建，stop_service 释放）----
    _enabled: bool = False
    _search_limit: int = 6
    _allow_subscribe: bool = True
    _message_count: int = 0

    # ------------------------------------------------------------------ 生命周期

    def init_plugin(self, config: dict | None = None) -> None:
        """读取配置并重建运行状态；必须可重复调用。"""
        config = config or {}
        self._enabled = bool(config.get("enabled"))
        try:
            self._search_limit = max(1, min(15, int(config.get("search_limit") or 6)))
        except (TypeError, ValueError):
            self._search_limit = 6
        self._allow_subscribe = bool(config.get("allow_subscribe", True))
        # 消息计数放插件数据里，重启后仍然可读
        try:
            self._message_count = int(self.get_data("message_count") or 0)
        except (TypeError, ValueError):
            self._message_count = 0
        logger.info(
            f"{self.plugin_name} 初始化：enabled={self._enabled} "
            f"limit={self._search_limit} allow_subscribe={self._allow_subscribe}"
        )

    def get_state(self) -> bool:
        """插件是否启用。"""
        return self._enabled

    def stop_service(self) -> None:
        """没有后台线程/连接，停用只需要落一下计数。"""
        self._enabled = False
        try:
            self.save_data("message_count", self._message_count)
        except Exception as error:  # noqa: BLE001 - 停用阶段不抛
            logger.warning(f"{self.plugin_name} 停用时保存计数失败：{error}")

    # ------------------------------------------------------------------ 配置页/详情页

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """Vuetify JSON 配置页。"""
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "enabled",
                                            "label": "启用插件",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "allow_subscribe",
                                            "label": "允许通过微信添加订阅",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [
                                    {
                                        "component": "VSlider",
                                        "props": {
                                            "model": "search_limit",
                                            "label": "搜索结果条数",
                                            "min": 1,
                                            "max": 15,
                                            "step": 1,
                                            "thumb-label": True,
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "component": "VAlert",
                        "props": {
                            "type": "info",
                            "variant": "tonal",
                            "text": (
                                "微信侧把 WxBridge 的 botUrl 指向：\n"
                                "http://<MoviePilot地址>:3001/api/v1/plugin/WxMovieBot/inbox\n"
                                "token 填 MoviePilot 的 API_TOKEN"
                            ),
                        },
                    },
                ],
            }
        ], {
            "enabled": False,
            "allow_subscribe": True,
            "search_limit": 6,
        }

    def get_page(self) -> List[dict]:
        """详情页：给一段使用说明和当前状态。"""
        return [
            {
                "component": "VAlert",
                "props": {
                    "type": "success" if self._enabled else "warning",
                    "variant": "tonal",
                    "text": f"插件{'已启用' if self._enabled else '未启用'}，累计处理 {self._message_count} 条消息",
                },
            },
            {
                "component": "VCard",
                "props": {"variant": "tonal"},
                "content": [
                    {
                        "component": "VCardText",
                        "props": {"text": HELP_TEXT},
                    }
                ],
            },
        ]

    # ------------------------------------------------------------------ API

    def get_api(self) -> List[Dict[str, Any]]:
        """注册给 WxBridge 用的两个端点。"""
        return [
            {
                "path": "/inbox",
                "endpoint": self.api_inbox,
                "methods": ["POST"],
                "auth": "apikey",
                "summary": "接收微信桥推送的消息并返回回复文本",
            },
            {
                "path": "/ping",
                "endpoint": self.api_ping,
                "methods": ["GET"],
                "auth": "apikey",
                "summary": "自检：插件是否就绪",
            },
        ]

    def api_ping(self) -> schemas.Response:
        """自检端点，确认插件启用、依赖可用。"""
        return schemas.Response(
            success=True,
            data={
                "plugin": self.plugin_name,
                "version": self.plugin_version,
                "enabled": self._enabled,
                "handled": self._message_count,
            },
        )

    def api_inbox(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """
        微信桥入口。

        入参（WxBridge 侧固定格式）::

            {"talker": "filehelper", "content": "搜索 星际穿越", "type": 1,
             "isSelf": 0, "msgId": 123, "ts": 1700000000000}

        返回::

            {"reply": "要发回该会话的文本"}    # 空回复表示不发
        """
        data = payload or {}
        talker = str(data.get("talker") or "").strip()
        content = str(data.get("content") or "").strip()

        if not self._enabled:
            # 插件停用时静默，避免 WxBridge 每次都要等超时
            return {"reply": ""}
        if not talker or not content:
            return {"reply": HELP_TEXT}

        # 自己发出的消息不回（WxBridge 一般已经过滤，这里再兜一层，防自激）
        try:
            if int(data.get("isSelf") or 0) == 1:
                return {"reply": ""}
        except (TypeError, ValueError):
            pass

        self._message_count += 1
        if self._message_count % 10 == 0:
            self.save_data("message_count", self._message_count)

        try:
            reply = self._dispatch(talker, content)
        except Exception as error:  # noqa: BLE001 - 任何异常都要变成可读回复，不能让微信端空等
            logger.error(f"{self.plugin_name} 处理消息失败：content={content!r} error={error}")
            reply = f"处理失败：{error}"

        logger.info(f"{self.plugin_name} [{talker}] {content!r} -> {reply[:60]!r}")
        return {"reply": reply or ""}

    # ------------------------------------------------------------------ 指令分发

    def _dispatch(self, talker: str, content: str) -> str:
        """把一条微信文本路由到具体动作。"""
        lowered = content.lower()

        if lowered in ("帮助", "help", "?", "？", "菜单"):
            return HELP_TEXT

        if lowered in ("状态", "status", "stat", "情况"):
            return self._status()

        match = _RE_SUB_INDEX.match(content)
        if match:
            return self._subscribe_by_index(talker, int(match.group(1)))

        match = _RE_SUB_TEXT.match(content)
        if match:
            return self._subscribe_by_text(match.group(1).strip())

        match = _RE_SEARCH.match(content)
        if match:
            return self._search(talker, match.group(1).strip())

        # 没有指令前缀：当成直接搜索，微信里少打几个字
        return self._search(talker, content)

    # ------------------------------------------------------------------ 具体动作

    def _search(self, talker: str, keyword: str) -> str:
        """搜索媒体，并把结果按会话缓存起来支持「订阅 N」。"""
        keyword = (keyword or "").strip()
        if not keyword:
            return HELP_TEXT

        try:
            from app.chain.media.search import MediaSearchOwner

            _, medias = MediaSearchOwner().search(keyword, limit=self._search_limit)
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 搜索失败：{keyword!r} error={error}")
            return f"搜索「{keyword}」失败：{error}"

        if not medias:
            return f"没搜到「{keyword}」。换个更短的片名，或者加上年份再试。"

        cache: List[Dict[str, Any]] = []
        lines = [f"「{keyword}」找到 {len(medias)} 个："]
        for index, media in enumerate(medias[: self._search_limit], start=1):
            title = getattr(media, "title", None) or "未知"
            year = getattr(media, "year", None) or ""
            type_text = self._type_text(getattr(media, "type", None))
            lines.append(f"{index}. {title}（{year}）{type_text}".replace("（）", ""))
            cache.append(
                {
                    "title": title,
                    "year": str(year),
                    "media_source": self._str_of(getattr(media, "media_source", None)),
                    "media_id": self._str_of(getattr(media, "media_id", None)),
                }
            )

        self.save_data(f"search_{self._cache_key(talker)}", cache)
        if self._allow_subscribe:
            lines.append("回复「订阅 序号」即可订阅")
        return "\n".join(lines)

    def _subscribe_by_index(self, talker: str, index: int) -> str:
        """按上次搜索结果的序号订阅。"""
        if not self._allow_subscribe:
            return "本插件未开放微信订阅"

        cache = self.get_data(f"search_{self._cache_key(talker)}") or []
        if not isinstance(cache, list) or not cache:
            return "还没有搜索记录，先发「搜索 片名」"
        if index < 1 or index > len(cache):
            return f"序号超出范围（1-{len(cache)}）"

        item = cache[index - 1]
        return self._do_subscribe(
            title=item.get("title") or "",
            year=item.get("year") or "",
            media_source=item.get("media_source") or None,
            media_id=item.get("media_id") or None,
        )

    def _subscribe_by_text(self, text: str) -> str:
        """直接按「片名 年份」订阅。"""
        if not self._allow_subscribe:
            return "本插件未开放微信订阅"

        title, year = text, ""
        match = _RE_YEAR.match(text)
        if match:
            title, year = match.group(1).strip(), match.group(2)
        return self._do_subscribe(title=title, year=year)

    def _do_subscribe(
        self,
        title: str,
        year: str = "",
        media_source: Optional[str] = None,
        media_id: Optional[str] = None,
    ) -> str:
        """调用宿主的订阅链。"""
        if not title:
            return "订阅需要一个片名"
        try:
            from app.chain.subscribe import SubscribeChain
            from app.schemas.types import MediaSource

            source_enum = None
            if media_source:
                try:
                    source_enum = MediaSource(media_source)
                except (ValueError, KeyError):
                    source_enum = None

            sid, message = SubscribeChain().add(
                title=title,
                year=str(year or ""),
                media_source=source_enum,
                media_id=media_id or None,
                exist_ok=True,
            )
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 订阅失败：{title!r} error={error}")
            return f"订阅「{title}」失败：{error}"

        if sid:
            return f"已订阅「{title}」{('（' + year + '）') if year else ''}，订阅 ID {sid}"
        return f"订阅「{title}」未成功：{message or '未知原因'}"

    def _status(self) -> str:
        """轻量状态：不碰宿主 ORM，避免版本差异。"""
        return "\n".join(
            [
                f"插件：{self.plugin_name} v{self.plugin_version}",
                f"状态：{'启用' if self._enabled else '停用'}",
                f"已处理消息：{self._message_count} 条",
                f"搜索条数上限：{self._search_limit}",
                f"微信订阅：{'允许' if self._allow_subscribe else '关闭'}",
            ]
        )

    # ------------------------------------------------------------------ 小工具

    @staticmethod
    def _cache_key(talker: str) -> str:
        """会话 id 可能带特殊字符，做个稳定短键。"""
        return re.sub(r"[^0-9A-Za-z_@.-]", "_", talker)[:80] or "default"

    @staticmethod
    def _str_of(value: Any) -> str:
        """枚举/None 统一转字符串（枚举取 .value，避免拼出 'MediaSource.TMDB'）。"""
        if value is None:
            return ""
        inner = getattr(value, "value", None)
        if isinstance(inner, str):
            return inner
        return str(value)

    @staticmethod
    def _type_text(media_type: Any) -> str:
        """把 MediaType 变成「电影 / 剧集」。"""
        text = WxMovieBot._str_of(media_type)
        if "电影" in text or text.upper() == "MOVIE":
            return "电影"
        if "电视剧" in text or text.upper() in ("TV", "TV_SERIES"):
            return "剧集"
        if "音乐" in text:
            return "音乐"
        return text or "未知"
