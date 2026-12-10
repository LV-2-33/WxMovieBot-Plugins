"""
WxBridge 渠道模块 —— 让手机上的 WxBridge 成为 MoviePilot 的**正式消息渠道**。

## 为什么要有这个文件

之前插件是「自建 HTTP 通道」：WxBridge POST `/inbox`，插件自己解析、自己搜、自己回。
代价是拿不到 MoviePilot 的任何原生能力 —— 媒体列表、种子列表、命令菜单、通知类型开关，全要重写。

走 `_ModuleBase` 之后这些白拿：

```
微信 ──POST /api/v1/message/?source=wxbridge──> MoviePilot
                                                 │
                            MessageChain.process │
                                                 ▼
                                    遍历所有模块 → message_parser()
                                                 │ 返回 CommingMessage
                                                 ▼
                                    handle_message()：/命令、序号、搜索
                                                 │
                                        post_medias_message()
                                                 ▼
                                    本模块渲染成微信文本 → 待发队列
                                                 │
                                    WxBridge SSE 拉到 → 发回微信
```

## 借位说明

`MessageChannel` 是固定枚举（Wechat / Telegram / Slack / SynologyChat / VoceChat / Web / WebPush），
插件没法注册新渠道。这里借 **VoceChat** 的位置：

- 这台 MP 没装 VoceChat 插件，内建 `app/modules/vocechat` 也没配 token → 不会运行、不抢消息
- 比借 Telegram 安全（Telegram 是常用渠道，会双发）
- 用户以后真配了 VoceChat，就要换一个位（改 `CHANNEL` / `CHANNEL_NAME` / `init_setting` 三处）

`checkMessage(CHANNEL)` 会过滤掉别的渠道的通知；`channel` 为空的通知（广播）仍然会进来，
这是 MoviePilot 的设计。

## 和插件的分工

- 本模块：入站解析、AI 优先判定、出站渲染、命令菜单
- 插件（`__init__.py`）：配置页、注入/摘除本模块、WxBridge 的 HTTP 契约（配置下发/回报/SSE）
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from app.log import logger
from app.modules import _ModuleBase, checkMessage
from app.schemas import CommingMessage, Notification
from app.schemas.types import MessageChannel

# 入站请求必须带这个 source，避免把 MoviePilot 其它渠道的消息截胡
SOURCE_TAG = "wxbridge"

# 微信会话 id 形态：私聊 wxid_*、群 *@chatroom、公众号 gh_*、文件传输助手
_RE_WECHAT_TALKER = re.compile(
    r"^(?:wxid_[0-9a-zA-Z_-]+|gh_[0-9a-zA-Z_-]+|\d+@chatroom|filehelper|weixin)$"
)
# 群消息正文前缀：`wxid_xxx:\n内容`
_RE_SENDER_PREFIX = re.compile(r"^((?:wxid_|gh_)[0-9a-zA-Z_-]{4,}):\n?(.+)$", re.DOTALL)
# 微信群里 @ 人的结束符是 4-per-em SPACE，普通文本不会出现
AT_END = "\u2005"

# 一句话能塞多少给微信，超了截断（微信单条太长阅读体验很差）
_MAX_TEXT = 1200
_MAX_LIST_ITEMS = 10


class WxBridgeModule(_ModuleBase):
    """把 WxBridge 接进 MoviePilot 渠道体系。"""

    # 借用的渠道位（要改就和 CHANNEL_NAME / init_setting 一起改）
    CHANNEL = MessageChannel.VoceChat
    CHANNEL_NAME = "VoceChat"
    SETTING_KEY = ("MESSAGER", "vocechat")

    def __init__(self, plugin: Any = None) -> None:
        # plugin 是 WxMovieBot 实例，用来读写待发队列和配置
        self._plugin = plugin

    # ------------------------------------------------------------------ 契约

    def init_module(self) -> None:
        """无参初始化（不破基类契约；参数一律从插件配置读）。"""
        logger.info("WxBridge 渠道模块已初始化")

    def init_setting(self) -> Tuple[str, Any]:
        """声明自己是「消息渠道」，并占住 borrowed 的开关位。"""
        return self.SETTING_KEY

    @classmethod
    def get_name(cls) -> str:
        return cls.CHANNEL_NAME

    def stop(self) -> None:
        self._plugin = None

    def test(self) -> Tuple[bool, str]:
        if self._plugin is None:
            return False, "插件未注入，模块未就绪"
        return True, ""

    # ------------------------------------------------------------------ 入站

    def message_parser(self, body: Any, form: Any, args: Any) -> Optional[CommingMessage]:
        """
        MoviePilot 消息入口（``POST /api/v1/message/?source=wxbridge``）会把请求体丢给所有模块，
        谁的 ``message_parser`` 先返回非 None 就用谁的。

        这里的处理顺序：
          1. 只认 ``source=wxbridge``，别的渠道的请求原样放行（返回 None）
          2. 校验渠道令牌（不用宿主的 API_TOKEN，插件自己发一个）
          3. 解析载荷 → 过滤（自己发的 / 群消息没 @）
          4. ``/命令`` → 返回 CommingMessage，交给 MoviePilot 执行
          5. 其它 → 先问 AI；AI 有答案就直接回，没有才让 MoviePilot 去搜
        """
        plugin = self._plugin
        if plugin is None:
            return None

        query = args or {}
        if str(query.get("source") or "") != SOURCE_TAG:
            # 不是发给我们的请求，交给别的模块
            return None

        if not plugin.verify_channel_token(query.get("channel_token")):
            logger.warning("WxBridge 入站请求令牌不对，丢弃")
            return None

        payload = self._decode(body, form)
        if not payload:
            return None

        talker = str(payload.get("talker") or "").strip()
        content = str(payload.get("content") or "").strip()
        if not talker or not content:
            return None

        # 自己发出去的消息回读：不处理
        try:
            if int(payload.get("isSelf") or 0) == 1:
                return None
        except (TypeError, ValueError):
            pass

        msg_type = payload.get("type")
        nickname = str(payload.get("sender") or payload.get("cardNick") or "").strip() or talker

        # ---- 名片（type=42）：单独成句，不能进搜索也不能喂给 AI
        if msg_type == 42 or payload.get("cardUser"):
            return self._handle_card(plugin, talker, payload)

        # ---- 群消息：只有 @ 我才处理
        if not self._pass_group_filter(plugin, payload, talker):
            return None

        # ---- 宿主斜杠命令：直接交给 MoviePilot（/sh /redo /p115_checkin …）
        if content.startswith("/") and not content.startswith("/wx"):
            logger.info(f"WxBridge 入站命令 {content!r} -> MoviePilot")
            return CommingMessage(
                channel=self.CHANNEL,
                userid=talker,
                username=nickname,
                text=content,
            )

        # ---- 其余：AI 优先，失败才回退给 MoviePilot 搜索
        plugin.note_incoming(talker, content)
        if plugin.ai_first_enabled() and not plugin.is_deterministic_command(content):
            answer = plugin.ask_ai(talker, content)
            if answer:
                # 直接回微信，不再进 MessageChain
                self._reply(talker, answer)
                return None
            if not plugin.looks_like_title(content):
                self._reply(talker, plugin.ai_failed_reply())
                return None
            logger.info(f"WxBridge AI 未命中且像片名，交给 MoviePilot 搜索：{content!r}")

        # 交给 MoviePilot：搜索/翻页/订阅都会走原生渲染
        return CommingMessage(
            channel=self.CHANNEL,
            userid=talker,
            username=nickname,
            text=content,
        )

    # ------------------------------------------------------------------ 出站

    @checkMessage(MessageChannel.VoceChat)
    def post_message(self, message: Notification) -> None:
        """普通通知 → 微信待发队列。"""
        plugin = self._plugin
        if plugin is None or not self._enabled():
            return
        talker = self._target_of(plugin, message)
        if not talker:
            return
        text = self._compose(message.title, message.text, message.link)
        if not text:
            return
        plugin.enqueue_for_wechat(talker, text)

    @checkMessage(MessageChannel.VoceChat)
    def post_medias_message(self, message: Notification, medias: List[Any]) -> Optional[bool]:
        """
        媒体选择列表 —— 这条路最值钱的地方：MoviePilot 帮你排好序号、年份、类型、评分，
        我们只负责渲染成微信能读的纯文本。
        """
        plugin = self._plugin
        if plugin is None or not self._enabled():
            return None
        talker = self._target_of(plugin, message)
        if not talker:
            return None

        lines: List[str] = []
        if message.title:
            lines.append(str(message.title).strip())
        for index, media in enumerate(list(medias or [])[:_MAX_LIST_ITEMS], start=1):
            title = str(getattr(media, "title", "") or "未知").strip()
            year = str(getattr(media, "year", "") or "").strip()
            seg = f"{index}. {title}" + (f"（{year}）" if year else "")
            meta: List[str] = []
            media_type = getattr(media, "type", None)
            type_text = getattr(media_type, "value", "") if media_type is not None else ""
            if type_text:
                meta.append(str(type_text))
            vote = getattr(media, "vote", None)
            if vote:
                meta.append(f"评分 {vote}")
            if meta:
                seg += "｜" + " / ".join(meta)
            lines.append(seg)
        if message.text:
            lines.append("")
            lines.append(str(message.text).strip())
        lines.append("")
        lines.append("发序号订阅，比如「订阅 1」")

        plugin.enqueue_for_wechat(talker, "\n".join(lines))
        return True

    @checkMessage(MessageChannel.VoceChat)
    def post_torrents_message(self, message: Notification, torrents: List[Any]) -> Optional[bool]:
        """种子选择列表 → 微信文本（站点 / 大小 / 做种 / 免费）。"""
        plugin = self._plugin
        if plugin is None or not self._enabled():
            return None
        talker = self._target_of(plugin, message)
        if not talker:
            return None

        lines: List[str] = []
        if message.title:
            lines.append(str(message.title).strip())
        for index, context in enumerate(list(torrents or [])[:_MAX_LIST_ITEMS], start=1):
            info = getattr(context, "torrent_info", None)
            if info is None:
                continue
            parts: List[str] = []
            site = str(getattr(info, "site_name", "") or "").strip()
            if site:
                parts.append(f"【{site}】")
            desc = " ".join(
                str(getattr(info, key, "") or "").strip()
                for key in ("season_episode", "resource_type", "resource_team", "title")
            ).strip()
            parts.append(desc or "资源")
            size = str(getattr(info, "size", "") or "").strip()
            if size:
                parts.append(size)
            if getattr(info, "free", False):
                parts.append("免费")
            seeders = getattr(info, "seeders", None)
            if seeders:
                parts.append(f"{seeders}↑")
            lines.append(f"{index}. " + " ".join(part for part in parts if part))
        if message.text:
            lines.append("")
            lines.append(str(message.text).strip())
        lines.append("")
        lines.append("发「下载 序号」下载")

        plugin.enqueue_for_wechat(talker, "\n".join(lines))
        return True

    # ------------------------------------------------------------------ 命令菜单

    def register_commands(self, commands: Dict[str, dict]) -> None:
        """
        宿主把当前全部命令菜单递过来（同一个 dict 引用，可读可改）。

        我们不裁剪，只把键记到插件里 —— WxBridge 侧「/cmds」用它渲染菜单，
        顺便解决了插件以前拉不到命令表的问题。
        """
        plugin = self._plugin
        if plugin is None:
            return
        try:
            plugin.remember_commands(list((commands or {}).keys()))
        except Exception as error:  # noqa: BLE001 - 不能因为记菜单把宿主搞崩
            logger.debug(f"WxBridge 记录命令菜单失败：{error!r}")

    # ------------------------------------------------------------------ 内部

    @staticmethod
    def _decode(body: Any, form: Any) -> Optional[Dict[str, Any]]:
        """请求体既可能是 JSON bytes/str，也可能塞在 form 里。"""
        raw: Any = body
        if isinstance(raw, (bytes, bytearray)):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                return None
        if isinstance(raw, str) and raw.strip():
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                data = None
            if isinstance(data, dict):
                return data
        if isinstance(form, dict) and form:
            return dict(form)
        return None

    def _enabled(self) -> bool:
        plugin = self._plugin
        return bool(plugin is not None and plugin.is_enabled())

    def _target_of(self, plugin: Any, message: Notification) -> str:
        """
        这条通知该发到哪个微信会话。

        ``userid`` 是会话就用它；为空时按配置的兜底会话（默认 filehelper）。
        """
        userid = str(getattr(message, "userid", "") or "").strip()
        if userid and _RE_WECHAT_TALKER.match(userid):
            return userid
        if not userid:
            fallback = plugin.notify_talker()
            if plugin.notify_enabled() and fallback:
                return fallback
        return ""

    def _compose(self, title: Any, text: Any, link: Any) -> str:
        """title + text + link 拼成一条微信文本，洗掉 markdown。"""
        plugin = self._plugin
        parts: List[str] = []
        title_text = str(title or "").strip()
        body = str(text or "").strip()
        if title_text:
            parts.append(title_text)
        if body:
            parts.append(body)
        url = str(link or "").strip()
        if url:
            parts.append(url)
        if not parts:
            return ""
        merged = "\n".join(parts)
        if plugin is not None:
            merged = plugin.plain_text(merged, _MAX_TEXT)
        return merged[:_MAX_TEXT]

    def _reply(self, talker: str, text: str) -> None:
        """直接回一条（AI 回答 / 失败提示），不经过 MessageChain。"""
        plugin = self._plugin
        if plugin is None or not text:
            return
        plugin.enqueue_for_wechat(talker, text[:_MAX_TEXT])

    def _handle_card(self, plugin: Any, talker: str, payload: Dict[str, Any]) -> Optional[CommingMessage]:
        """
        名片消息（type=42）：不是文本，不进搜索，也不喂给 AI —— 交给插件判断一句话回什么。
        """
        notice = plugin.describe_card(payload)
        if notice:
            self._reply(talker, notice)
        return None

    @staticmethod
    def _pass_group_filter(plugin: Any, payload: Dict[str, Any], talker: str) -> bool:
        """群消息只在被 @ 时放行；私聊直接过。"""
        if not (talker or "").endswith("@chatroom"):
            return True
        if not plugin.group_at_only():
            return True
        return plugin.is_at_me(payload)
