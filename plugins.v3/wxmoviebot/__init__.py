"""
WxMovieBot —— 把手机上的微信桥（WxBridge）接成 MoviePilot 的正式消息渠道。

## 这一版和以前完全不同

以前是「自建 HTTP 通道」：WxBridge POST 插件自己的 `/inbox`，插件自己解析、自己搜片、自己订阅、
自己翻页、自己渲染列表。等于把 MoviePilot 已经写好的东西又抄了一遍，还抄不全。

现在改成 **`_ModuleBase` 内建模块**（`wxbridge_module.py`）：

```
微信 ─→ WxBridge ─POST /api/v1/message/?source=wxbridge─→ MoviePilot
                                                          │ MessageChain.process
                                                          ▼
                                                 本模块 message_parser
                                                          │ 返回 CommingMessage
                                                          ▼
                                    MoviePilot 自己执行：/命令、搜索、数字选序号、订阅、下载
                                                          │
                                        post_medias_message / post_torrents_message
                                                          ▼
                                                  本模块渲染成微信文本
                                                          ▼
                                    WxBridge 的 SSE 长连接拉走 ─→ 发回微信
```

白拿的东西：原生媒体列表（序号/年份/类型/评分）、原生种子列表（站点/大小/做种/免费）、
`订阅 N` / `洗版 N` / `搜索 X` / `下载 N` / 自动下载、全部系统通知、通知类型开关、命令菜单。

## 插件自己只剩四件事

1. 配置页
2. 把 `WxBridgeModule` 注入 / 摘除 `ModuleManager`
3. WxBridge 的 HTTP 契约（配置下发、结果回报、待发队列、SSE 推送）
4. **AI 优先判定** —— 这块 MoviePilot 做不了：它的 `handle_message` 只把「词数 > 10 / 带问号」
   之类当聊天，像「记住数字5231」会被它当片名去搜。所以由我们抢先问一次 AI，
   答上就直接回，答不上再交给 MoviePilot 去搜。
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hmac
import html
import json
import os
import re
import secrets
import ssl
import threading
import string
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

_RE_HISTORY = re.compile(r"\[\[HISTORY:(\d{1,3})\]\]")
# 群 id（xxx@chatroom）与群名问题识别，用于给 AI 预查询群名上下文
_RE_CHATROOM_ID = re.compile(r"[A-Za-z0-9_-]{3,}@chatroom", re.I)
_RE_ROOM_NAME_ASK = re.compile(
    r"(?:哪个群|什么群|啥群|群名|群名称|群昵称|群叫什么|这个群叫|叫什么群)")

# 系统提示类噪声：撤回、拍一拍、入群、改群名——不进 AI 上下文
_RE_NOISE = re.compile(
    r"^(你?撤回了一条消息|.*拍了拍.*|.*加入了群聊|.*邀请.*加入了?群聊|.*修改群名为.*)$")
_RE_VOICE_TOOL = re.compile(r"\[\[\s*VOICE\s*[:：]\s*([^\]]{1,300}?)\s*\]\]", re.I)
_RE_VIDEO_TOOL = re.compile(r"\[\[\s*VIDEO\s*[:：]\s*([^\]]{1,300}?)\s*\]\]", re.I)
_RE_IMAGE_TOOL = re.compile(r"\[\[\s*IMAGE\s*[:：]\s*([^\]]{1,300}?)\s*\]\]", re.I)
_RE_MEMBER_TOOL = re.compile(r"\[\[\s*MEMBER\s*[:：]\s*([^\]#\s]{1,24})\s*(?:#\s*(\d{1,4}))?\s*\]\]", re.I)
_RE_GROUP_TOOL = re.compile(r"\[\[\s*GROUP\s*(?:[:：]\s*)?(\d{1,4})?\s*\]\]", re.I)
_RE_STATS_TOOL = re.compile(r"\[\[\s*STATS\s*[:：]?\s*(\d{1,4})?\s*\]\]", re.I)
_RE_RESOLVE_TOOL = re.compile(r"\[\[\s*RESOLVE\s*[:：]\s*([^\]\s]{1,24})\s*\]\]", re.I)
_RE_NAMES_TOOL = re.compile(r"\[\[\s*ROOMNAMES\s*\]\]", re.I)
_RE_ANY_TOOL = re.compile(
    r"\[\[\s*(?:HISTORY|SQL|STATS|RESOLVE|ROOMNAMES|MEMBER|GROUP|VIDEO|IMAGE|VOICE|"
    r"SENDTEXT|SENDVOICE|FORWARDQUOTE|HISTORYOF|SUMMARYOF|FORWARDFILE|FILEVOICE|VOICEMP3|MP3|FORWARDMSG)\b", re.I)
_RE_SENDTEXT_TOOL = re.compile(r"\[\[\s*SENDTEXT\s*[:：]\s*([^#\]\s]{1,40})\s*#\s*([^\]]{1,2000}?)\s*\]\]", re.I | re.S)
_RE_SENDVOICE_TOOL = re.compile(r"\[\[\s*SENDVOICE\s*[:：]\s*([^#\]\s]{1,40})\s*#\s*([^\]]{1,300}?)\s*\]\]", re.I)
_RE_FORWARDQ_TOOL = re.compile(r"\[\[\s*FORWARDQUOTE\s*[:：]\s*([^\]\s]{1,40})\s*\]\]", re.I)
_RE_HISTORYOF_TOOL = re.compile(r"\[\[\s*HISTORYOF\s*[:：]\s*([^#\]\s]{1,40})\s*(?:#\s*(\d{1,3}))?\s*\]\]", re.I)
_RE_SUMMARYOF_TOOL = re.compile(r"\[\[\s*SUMMARYOF\s*[:：]\s*([^#\]\s]{1,40})\s*(?:#\s*(\d{1,4}))?\s*\]\]", re.I)
_RE_FORWARDFILE_TOOL = re.compile(r"\[\[\s*FORWARDFILE\s*[:：]\s*([^\]\s]{1,40})\s*\]\]", re.I)
_RE_FILEVOICE_TOOL = re.compile(r"\[\[\s*FILEVOICE\s*[:：]\s*([^\]\s]{1,40})\s*\]\]", re.I)
_RE_MP3_TOOL = re.compile(r"\[\[\s*(?:VOICEMP3|MP3)\s*[:：]\s*([^#\]\s]{1,40})(?:\s*#\s*(\d{1,25}))?\s*\]\]", re.I)
_RE_FORWARDMSG_TOOL = re.compile(r"\[\[\s*FORWARDMSG\s*[:：]\s*([^#\]\s]{1,40})\s*#\s*(\d{1,25})\s*\]\]", re.I)
_RE_DIRECT_FWD = re.compile(
    r"^\s*(?:(?:请帮我|请帮忙|请帮|帮忙|请|帮我|麻烦你?)\s*)*(?:把\s*)?"
    r"(?:这条(?:消息|语音|文件)?|这个|它|该消息|该语音|该文件|"
    r"第一条(?:语音|文件)?|第\s*\d+\s*条(?:语音|文件)?)?\s*"
    r"(?:原样)?(?:转发|转|发)(?:送)?(?:到|给)\s*"
    r"([^\s，。！？!?]{1,40})\s*[。！？!?]?\s*$", re.I)
_RE_SQL = re.compile(r"[\[［]{2}\s*SQL\s*[:：](.+?)[\]］]{2}", re.S | re.I)

# ---- 分享口令解析（抖音 / B站 / 快手）：695402 优先，dyjx 兜底 ----
_RE_SHARE_MOVIE = re.compile(r"\[movie\](.+?)\[/movie\]", re.I | re.S)
_RE_SHARE_URL = re.compile(r"https?://[^\s|<>\"'\]\[（）)，。；、]+")
_RE_SHARE_BV = re.compile(r"BV[0-9A-Za-z]{10}")
_RE_SHARE_BILI = re.compile(
    r"(?:https?://(?:www\.|m\.)?bilibili\.com/video/(BV[0-9A-Za-z]{10})"
    r"|https?://(?:b23\.tv|bili2233\.cn)/[0-9A-Za-z]+)")
_RE_SHARE_DY = re.compile(
    r"(?:https?://v\.douyin\.com/[0-9A-Za-z_\-]+/?"
    r"|https?://(?:www\.)?douyin\.com/video/\d+"
    r"|https?://(?:www\.)?iesdouyin\.com/share/video/\d+)")
_RE_SHARE_DY_PLAY = re.compile(r"https?://[^\s|\]\[）)，。；、]*(?:aweme|amemv)[^\s|\]\[）)，。；、]*")
_RE_RED_PACKET_WORDS = ("wxhb_personalreceive", "mmpayhb", "微信红包",
                        "<wcpayinfo", "sendid=", "wxpay", "wxhb")


def is_red_packet_content(text: str) -> bool:
    """红包/转账/支付类消息：绝不能当分享链接去解析。"""
    raw = str(text or "")
    return any(w in raw for w in _RE_RED_PACKET_WORDS)


_RE_SHARE_KS = re.compile(r"https?://v\.kuaishou\.com/[0-9A-Za-z_\-]+/?")

_BROWSER_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/122.0 Mobile Safari/537.36")
# 695402：B站 / 抖音
_EP_695_BILI = "https://v.695402.xyz/bilizl"
_EP_695_DY = "https://v.695402.xyz/dyzl"
# dyjx：抖音 / 快手（GET，支持整段口令）
_EP_DYJX_DY = "https://dyjx.qdqqd.com/api/douyin?path=dyjx&url={}"
_EP_DYJX_KS = "https://dyjx.qdqqd.com/api/kuaishou?path=ksjx&url={}"
# 分享口令去重窗口（秒）
_SHARE_DEDUPE_SECONDS = 600


_RE_XML_TITLE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
_RE_BILI_TEXT_TITLE = re.compile(r"【(.+?)-哔哩哔哩】")


def _share_card_title(text: str) -> str:
    """分享卡片自带的作品名：appmsg 的 ``<title>`` 或文本里的 ``【…-哔哩哔哩】``。"""
    raw = str(text or "")
    m = _RE_XML_TITLE.search(raw)
    if m:
        title = html.unescape(m.group(1)).strip()
        if title:
            return title
    m = _RE_BILI_TEXT_TITLE.search(raw)
    if m:
        title = m.group(1).strip()
        if title:
            return title
    return ""


_RE_QUOTED_SENDER_PREFIX = re.compile(r"^\s*wxid_[A-Za-z0-9_\-]+:\s*", re.S)


def _strip_quoted_sender_prefix(text: str) -> str:
    """群里引用内容的 refermsg 常带 'wxid_xxx:\n' 前缀；剥掉后再认 XML。"""
    raw = str(text or "")
    return _RE_QUOTED_SENDER_PREFIX.sub("", raw, count=1).lstrip()


_RE_QUOTED_XML_MSG = re.compile(
    r"^\s*(?:<\?xml[^>]*\?>\s*)?<(msg|voicemsg|appmsg|img|videomsg|emoji|location|map|card|voipmsg)\b",
    re.I | re.S)
_QUOTED_XML_KIND = {
    "msg": "消息", "voicemsg": "语音", "appmsg": "卡片/文件/链接", "img": "图片",
    "videomsg": "视频", "emoji": "表情", "location": "位置", "map": "位置",
    "card": "名片", "voipmsg": "通话",
}


def _quoted_xml_kind(text: str) -> str:
    """引用内容如果是微信消息 XML，返回类型中文名；否则空串。"""
    raw = _strip_quoted_sender_prefix(str(text or ""))
    m = _RE_QUOTED_XML_MSG.match(raw)
    if not m:
        return ""
    tag = m.group(1).lower()
    if tag == "msg":
        inner = raw.lower()
        for t, name in (("voicemsg", "语音"), ("videomsg", "视频"), ("appmsg", "卡片/文件/链接"),
                        ("img", "图片"), ("emoji", "表情"), ("location", "位置")):
            if "<" + t in inner:
                return name
    return _QUOTED_XML_KIND.get(tag, "消息")


_FILE_ACK_RE = re.compile(r"收到[「『]([^」』]{1,120})[」』]文件")
_RE_APPMSG_SUBTYPE = re.compile(r"<type>\s*(\d+)\s*</type>")


def _appmsg_file_info(content: str) -> Optional[Dict[str, str]]:
    """appmsg 文件消息（<type>6</type>）→ {name, size}；不是文件返回 None。"""
    raw = _strip_quoted_sender_prefix(str(content or ""))
    if "<appmsg" not in raw:
        return None
    m = _RE_APPMSG_SUBTYPE.search(raw)
    if not m or m.group(1) != "6":
        return None
    name = ""
    for tm in re.finditer(r"<title>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</title>", raw, re.S):
        val = html.unescape(tm.group(1)).strip()
        if val:
            name = val
            break
    size = ""
    sm = re.search(r"<totallen>\s*(\d+)\s*</totallen>", raw)
    if sm:
        size = sm.group(1)
    return {"name": name or "文件", "size": size}


# ---- 聊天控制台：消息类型识别、可读文本补充、会话列表 SQL ----
_CHAT_MSG_TYPE_NAMES = {
    1: "text", 3: "image", 34: "voice", 37: "contact", 42: "card",
    43: "video", 47: "emoji", 48: "location", 49: "appmsg", 50: "call",
    51: "status", 62: "video", 10000: "system",
}
_CHAT_KIND_LABELS = {
    "text": "文本", "image": "图片", "voice": "语音", "video": "视频",
    "file": "文件", "quote": "引用", "link": "链接", "emoji": "表情",
    "card": "名片", "location": "位置", "system": "系统消息", "call": "通话",
    "contact": "名片", "chatrecord": "聊天记录", "miniprogram": "小程序",
    "transfer": "转账", "redpacket": "红包", "appmsg": "卡片消息",
    "music": "音乐", "live": "直播", "forwardmsg": "转发消息",
}
_RE_CHAT_SENDER_PREFIX = re.compile(r"^\s*(wxid_[0-9A-Za-z_\-]+)\s*[:：]\s*", re.S)
_RE_CHAT_GROUP_NAME_PREFIX = re.compile(r"^\s*([^\s：:\n]{1,24})：\s*(\S.*)$", re.S)
_RE_CHAT_PERCENT_PREFIX = re.compile(r"^\s*%s\s*[:：]\s*", re.I)
_RE_CHAT_TAG = re.compile(r"<[^>]*>", re.S)
_RE_CHAT_XML_START = re.compile(
    r"<\?xml[^>]*\?>\s*|<(?:msg|appmsg|voicemsg|img|emoji|videomsg|location|map)\b",
    re.I)


def _chat_base_type(msg_type: Any) -> int:
    """微信消息 type：高位可能带标志（如 822083633 = 49|标志位），低字节是基础类型。"""
    try:
        n = int(str(msg_type).strip())
    except (TypeError, ValueError):
        return 0
    if n > 255:
        n &= 0xFF
    return n


def _chat_as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y")
    return bool(value)


def _chat_xml_between(xml: str, tag: str) -> str:
    m = re.search(rf"<{re.escape(tag)}\b[^>]*>(.*?)</{re.escape(tag)}>",
                  str(xml or ""), re.I | re.S)
    return m.group(1) if m else ""


def _chat_xml_snippet(raw: Any) -> str:
    """从 content 里取出微信 XML 原文（可能带 ``wxid:`` 前缀或被截断）。"""
    text = str(raw or "")
    if not text:
        return ""
    m = _RE_CHAT_XML_START.search(text)
    if not m:
        return ""
    snippet = text[m.start():].strip()
    if snippet.lower().startswith("<?xml"):
        k = snippet.find("<")
        k2 = snippet.find("<", k + 1)
        if k2 > 0 and snippet[k:k + 5].lower() == "<?xml":
            snippet = snippet[k2:]
    return snippet


def _chat_quoted_clean(raw: Any) -> str:
    """引用块内容：解实体、XML 抽标题/类型占位、压空白、限长（对齐模块 normalizeContent）。"""
    text = html.unescape(str(raw or "")).strip()
    text = _strip_quoted_sender_prefix(text)
    if _chat_xml_snippet(text):
        title = html.unescape(_chat_xml_between(text, "title")).strip()
        if title:
            text = title
        else:
            app_type = _chat_xml_between(text, "type").strip()
            text = {
                "3": "[图片]", "6": "[文件]", "8": "[表情/贴图]",
                "19": "[聊天记录]", "33": "[小程序]", "36": "[小程序]",
                "57": "[引用消息]",
            }.get(app_type, "[卡片消息]")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:40] + ("…" if len(text) > 40 else "")


def _chat_kind_of(content: Any, msg_type: Any = 0) -> str:
    """返回消息种类（text/image/voice/video/file/quote/link/...）。"""
    raw = str(content or "").strip()
    base = _chat_base_type(msg_type)
    try:
        if int(float(str(msg_type).strip())) == 1090519089:
            return "file"
    except (TypeError, ValueError):
        pass
    xml = _chat_xml_snippet(raw)
    if xml:
        low = xml.lower()
        if "<refermsg>" in low:
            return "quote"
        if "<img" in low:
            return "image"
        if "<emoji" in low:
            return "emoji"
        if "<videomsg" in low:
            return "video"
        if "<voicemsg" in low:
            return "voice"
        if "<location" in low or "<map" in low:
            return "location"
        app_type = _chat_xml_between(xml, "type").strip()
        app_kinds = {
            "3": "music", "4": "video", "5": "link", "6": "file", "8": "emoji",
            "19": "chatrecord", "33": "miniprogram", "36": "miniprogram",
            "57": "quote", "2000": "transfer", "2001": "redpacket",
        }
        if app_type in app_kinds:
            return app_kinds[app_type]
        return "appmsg" if base == 49 or "<appmsg" in low else "text"
    if base == 1:
        return "text"
    if base == 49:
        # 模块 history 已经归一化成可读文本，这里按占位前缀反推类型
        for prefix, kind in (
                ("[文件]", "file"), ("[引用", "quote"), ("[链接]", "link"),
                ("[小程序", "miniprogram"), ("[聊天记录", "chatrecord"),
                ("[转账", "transfer"), ("[红包", "redpacket"), ("[表情", "emoji"),
                ("[图片]", "image"), ("[语音]", "voice"), ("[视频]", "video")):
            if raw.startswith(prefix) or (prefix == "[引用" and "（引用：" in raw):
                return kind
        if "（引用：" in raw:
            return "quote"
        return "appmsg"
    return _CHAT_MSG_TYPE_NAMES.get(base, f"type_{base}" if base else "unknown")


def _chat_readable_text(content: Any, msg_type: Any = 0) -> str:
    """把非文本/XML 内容转成可读文本；文本原样压空白返回。"""
    raw = str(content or "").strip()
    base = _chat_base_type(msg_type)
    by_type = {
        3: "[图片]", 34: "[语音]", 43: "[视频]", 62: "[视频]",
        47: "[表情]", 42: "[名片]", 48: "[位置]",
    }
    if base == 10000:
        sys_text = html.unescape(raw.replace("&nbsp;", " ")).replace("&nbsp;", " ")
        sys_text = re.sub(r"\s+", " ", _RE_CHAT_TAG.sub(" ", sys_text)).strip()
        return sys_text or "[系统消息]"
    if not raw:
        return by_type.get(base, "[非文本消息]" if base else "")
    xml = _chat_xml_snippet(raw)
    if not xml and "&lt;" in raw:
        decoded = html.unescape(raw)
        xml = _chat_xml_snippet(decoded)
        if xml:
            raw = decoded
    if xml:
        low = xml.lower()
        if "<refermsg>" in low:
            ref = _chat_xml_between(xml, "refermsg")
            ref_content = _chat_xml_between(ref, "content")
            title = html.unescape(_chat_xml_between(xml, "title")).strip()
            head = title or "[引用消息]"
            # 引用原文由前端单独的引用块展示，不拼在回复正文/人物名后面
            return head
        if "<img" in low:
            return "[图片]"
        if "<emoji" in low:
            return "[表情]"
        if "<videomsg" in low:
            return "[视频]"
        if "<voicemsg" in low:
            return "[语音]"
        if "<location" in low or "<map" in low:
            return "[位置]"
        app_type = _chat_xml_between(xml, "type").strip()
        title = html.unescape(_chat_xml_between(xml, "title")).strip()
        if app_type == "6":
            info = _appmsg_file_info(xml) or {}
            name = info.get("name") or title or "文件"
            size = str(info.get("size") or "")
            return "[文件] " + name + (f" ({size}B)" if size else "")
        if title:
            label = {
                "5": "[链接] ", "33": "[小程序] ", "36": "[小程序] ",
                "19": "[聊天记录] ", "57": "[引用] ", "2000": "[转账] ",
                "2001": "[红包] ", "8": "[表情] ", "4": "[视频] ",
            }.get(app_type, "")
            return label + title
        des = html.unescape(_chat_xml_between(xml, "des")).strip()
        if des:
            return des[:300]
        plain = re.sub(r"\s+", " ", html.unescape(_RE_CHAT_TAG.sub(" ", xml))).strip()
        return plain[:200] or by_type.get(base, "[非文本消息]")
    if "<a " in raw or "<br" in raw or "&lt;" in raw:
        plain = html.unescape(raw).replace("&nbsp;", " ")
        raw = _RE_CHAT_TAG.sub(" ", plain)
    raw = _RE_CHAT_PERCENT_PREFIX.sub("", raw)
    raw = _RE_CHAT_SENDER_PREFIX.sub("", raw)
    # 保留聊天正文里的换行；只压缩行内空白，不要把整条消息压成一行
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    raw = re.sub(r"[ \t\u3000]+", " ", raw)
    raw = re.sub(r"\n[ \t]+", "\n", raw)
    raw = re.sub(r"\n{3,}", "\n\n", raw)
    raw = raw.strip()
    return raw or by_type.get(base, "[非文本消息]")


_CHAT_ROOM_SQL_TEMPLATE = (
    "SELECT c.username AS id, "
    "COALESCE(NULLIF(r.conRemark,''), NULLIF(r.nickname,''), NULLIF(ch.chatroomnick,''), "
    "NULLIF(ch.displayname,''), c.username) AS name, "
    "CASE WHEN c.username LIKE '%@chatroom' THEN 'group' ELSE 'private' END AS type, "
    "c.conversationTime AS lastTime, "
    "COALESCE(NULLIF(c.digest,''), c.content, '') AS lastPreview, "
    "c.unReadCount AS unread, c.msgCount AS msgCount, c.isSend AS isSend, "
    "c.msgType AS msgType, "
    "COALESCE(NULLIF(img.reserved1,''), NULLIF(img.reserved2,''), '') AS avatar "
    "FROM rconversation c LEFT JOIN rcontact r ON r.username = c.username "
    "LEFT JOIN chatroom ch ON ch.chatroomname = c.username "
    "LEFT JOIN img_flag img ON img.username = c.username "
    "WHERE c.username IS NOT NULL AND c.username != '' AND c.conversationTime > 0 "
    "ORDER BY c.conversationTime DESC LIMIT {limit}"
)


_RE_TITLE_TAG = re.compile(r"[#＃]\s*[^#＃\s]+")   # 抖音的「# 话题」中间常带一个空格
_RE_TITLE_AT = re.compile(r"@[^\s@]+")


def _share_clean_tags(text: str) -> str:
    """去掉 ``#话题`` 和 ``@人``，顺手合并连续空白。"""
    out = _RE_TITLE_TAG.sub(" ", str(text or ""))
    out = _RE_TITLE_AT.sub(" ", out)
    return re.sub(r"[ \t\u3000]+", " ", out)


def _clean_share_title(title: str, limit: int = 180) -> str:
    """
    回给用户的标题：去掉 ``#话题``、**保留 @作者**，合并空白、砍掉首尾标点。

    - 抖音 desc 基本是 ``文案 #话题d@作者``，695402 把「标题 / 连接字母 / @作者」拼在一起，
      那个 d（B站是 b）要删掉，@作者 要留着；
    - 用户明确要求「#井号标签不要回」。
    """
    text = str(title or "")
    # 只去掉连接字母，作者原样保留成「标题 @作者」
    text = re.sub(r"(?<=[^\x00-\x7f])\s*[a-z]@\s*", " @", text)
    text = _RE_TITLE_TAG.sub(" ", text)          # 只去 #话题，@作者 不动
    text = re.sub(r"[ \t\u3000]+", " ", text)
    text = text.strip(" \t\u3000-—|/\\、,，.。:：")
    # 只剩一个 @作者、没有正文 → 视为空，交给下一级兜底
    if not re.sub(r"@[^\s@]+", "", text).strip(" \t\u3000-—|/\\、,，.。:："):
        return ""
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


_RE_DY_CMD_TAIL = re.compile(
    r"\s*(?:复制此链接|打开Dou音搜索|复制打开抖音|直接观看视频)[^。！!]*?[，,。！!]?\s*$", re.I)


_RE_DY_AUTHOR = re.compile(r"【(.+?)的作品】")


def _share_author_of(text: str) -> str:
    """
    从分享文案的「【某某的作品】」取作者名。

    比接口 desc 里的 ``@YK4U`` 可靠：那条 desc 里的名字带了多余前缀（分享文案写的是 K4U）。
    """
    m = _RE_DY_AUTHOR.search(str(text or ""))
    if m:
        name = _RE_TITLE_TAG.sub(" ", m.group(1))
        name = re.sub(r"[ \t\u3000]+", " ", name).strip()
        if name:
            return name
    return ""


def _share_quote_preview(content: str, title: str = "", author: str = "") -> str:
    """生成引用块里的预览文本：分享卡片/XML 不能把原始 appmsg XML 塞进 quote。"""
    raw = str(content or "").strip()
    low = raw[:600].lower()
    is_card = ("<appmsg" in low or raw.startswith("<?xml") or low.startswith("<msg")
               or "<msg>" in low or "<refermsg>" in low)
    if not is_card:
        return raw[:500]
    label = _clean_share_title(title or _share_card_title(raw) or _share_text_title(raw))
    label = label or "分享卡片"
    who = str(author or "").strip()
    if who and "@" not in label:
        label = (label + " @" + who)[:160]
    return ("[分享] " + label)[:200]


def _share_text_title(text: str, keep_tags: bool = False) -> str:
    """
    从“分享文案本身”里取标题：抖音直链（aweme 播放地址）没有 desc 可取，
    但用户发的那段话本来就是作品文案，去掉链接/标记/#话题 就能当标题。
    """
    raw = str(text or "")
    raw = _RE_SHARE_MOVIE.sub(" ", raw)
    raw = _RE_SHARE_URL.sub(" ", raw)
    raw = re.sub(r"<[^>]{1,120}>", " ", raw)      # 卡片 XML 残留（<msg><appmsg>…）别当标题
    raw = re.sub(r"\[\[?[A-Za-z]{3,12}\s*[:：][^\]]*\]\]?", " ", raw)   # [[VIDEO:…]] 这类工具标记
    if keep_tags:
        # 兜底用：标题整条就是话题时（#乡村野钓生活记录 #钓不到鱼就挖野菜），
        # 把词留下、只去掉 # 号，比回一句「抖音视频」有用
        raw = re.sub(r"[#＃]", " ", raw)
        raw = _RE_TITLE_AT.sub(" ", raw)
        raw = re.sub(r"[ \t\u3000]+", " ", raw)
    else:
        raw = _share_clean_tags(raw)
    # 抖音口令的固定包装：`2.11 a@N.jc 05/12 复制打开抖音，看看【某某的作品】正文 复制此链接…`
    # 前缀是一串乱七八糟的分享码，正文在「】」之后，所以直接切掉整段前缀
    cut = re.search(r"复制(?:打开抖音|此链接)[，,、]?\s*(?:看看)?【[^】]*】", raw)
    if not cut:
        cut = re.search(r"复制打开抖音[，,]?", raw)
    if cut:
        raw = raw[cut.end():]
    raw = _RE_DY_CMD_TAIL.sub("", raw)
    # 抖音分享文本尾部还挂着一串分享码：`YMW:/ 05/23 :7pm` / `dnd:/ 04/27 :3pm L@W.mD`
    # 它不是标题的一部分，整段砍掉（否则会回出「dnd:/ 04/27 :3pm L」这种鬼东西）
    raw = re.sub(r"\s*(?:\d{2}/\d{2}\s+)?[A-Za-z0-9._-]{2,5}:\s*/.*$", " ", raw, flags=re.S)
    raw = re.sub(r"\s+", " ", raw)
    raw = raw.strip(" \u3000-—|/\\、,，.。:：\n")
    return raw if len(raw) >= 2 else ""


def _share_links_of(text: str) -> List[Tuple[str, str]]:
    if is_red_packet_content(text):
        return []
    """
    从一条微信消息里抽出「能解析的分享链接」，按优先级返回 [(url, platform)]。

    platform: direct（已经是可直下载的播放地址）/ bili / douyin / kuaishou。
    WeChat 的分享卡片长这样：``文案#话题@xxx[movie]视频地址|封面图[/movie]``，
    封面图要排到最后 —— 只发视频，别把封面当视频发。
    """
    raw = str(text or "")
    urls: List[str] = []
    m = _RE_SHARE_MOVIE.search(raw)
    if m:
        for part in m.group(1).split("|"):
            part = part.strip()
            if part.lower().startswith("http") and part not in urls:
                urls.append(part)
    for u in _RE_SHARE_URL.findall(raw):
        u = html.unescape(u).strip().rstrip(".,;")
        if u and u not in urls:
            urls.append(u)
    out: List[Tuple[str, str]] = []
    for u in urls:
        low = u.lower()
        if _RE_SHARE_DY_PLAY.search(u) or low.endswith(".mp4") or "/aweme/v1/play" in low:
            item = (u, "direct")
        elif _RE_SHARE_BILI.search(u):
            item = (u, "bili")
        elif _RE_SHARE_DY.search(u):
            item = (u, "douyin")
        elif _RE_SHARE_KS.search(u):
            item = (u, "kuaishou")
        else:
            continue
        if item not in out:
            out.append(item)
    if not out:
        # 只有裸 BV 号（分享文字里常见）：补成完整链接
        bv = _RE_SHARE_BV.search(raw)
        if bv:
            out.append(("https://www.bilibili.com/video/" + bv.group(0), "bili"))
    order = {"direct": 0, "bili": 1, "douyin": 1, "kuaishou": 1}
    out.sort(key=lambda x: order.get(x[1], 9))
    return out

from fastapi import Body, Request

from app import schemas


# ---- 宿主基类 / 日志：V3 走 app.sdk，旧宿主走 app.plugins / app.log。
#      这两行是插件能否加载的生死线：写死 app.plugins 在 V3 上直接 ImportError。
try:  # pragma: no cover - 依赖宿主
    from app.sdk.plugin import _PluginBase
except ImportError:  # pragma: no cover - 兼容旧宿主
    from app.plugins import _PluginBase

try:  # pragma: no cover
    from app.sdk.logging import logger
except ImportError:  # pragma: no cover - 兼容极早期 V3 快照
    try:
        from app.log import logger
    except ImportError:
        import logging

        logger = logging.getLogger("wxmoviebot")

# ---- 模块基类：V3 在 app.sdk.modules，旧宿主在 app.modules
try:  # pragma: no cover
    from app.sdk.modules import _ModuleBase, checkMessage
except ImportError:  # pragma: no cover
    try:
        from app.modules import _ModuleBase, checkMessage
    except ImportError:  # 最后兜底：自己实现一个最小基类，保证插件仍能加载
        class _ModuleBase:  # type: ignore[no-redef]
            def init_module(self) -> None: ...
            def init_setting(self): return ("", "")
            @staticmethod
            def get_name() -> str: return ""
            def stop(self) -> None: ...
            def test(self): return True, ""

        def checkMessage(channel_type):  # type: ignore[no-redef]
            def decorator(func):
                return func
            return decorator


# ---- 事件总线：V3 走 app.sdk.events，旧宿主走 app.core.event
try:  # pragma: no cover
    from app.sdk.events import eventmanager as _eventmanager
except ImportError:  # pragma: no cover
    try:
        from app.core.event import eventmanager as _eventmanager  # type: ignore[no-redef]
    except ImportError:
        _eventmanager = None  # type: ignore[assignment]

try:  # pragma: no cover
    from app.schemas.types import EventType as _EventType
except ImportError:  # pragma: no cover
    _EventType = None  # type: ignore[assignment]


_RESTART_HOOKED = False
_BOOT_NOTIFIED_PID = 0


def _register_trigger(event_name: str):
    """
    官方写法 ``@eventmanager.register(EventType.X)`` 的安全版。

    宿主缺事件模块、或该版本没有这个 EventType 时，退化成空装饰器 ——
    绝不让一行装饰器把整个插件加载搞挂。
    """

    def decorator(func):
        try:
            if _eventmanager is not None and _EventType is not None:
                member = getattr(_EventType, event_name, None)
                if member is not None:
                    return _eventmanager.register(member)(func)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"WxMovieBot 注册事件 {event_name} 失败：{error!r}")
        return func

    return decorator


# ---- 消息对象与渠道枚举
try:  # pragma: no cover
    from app.schemas import CommingMessage, Notification
except ImportError:  # pragma: no cover
    class CommingMessage:  # type: ignore[no-redef]
        def __init__(self, userid=None, username=None, channel=None,
                     text=None, date=None, action=0):
            self.userid, self.username = userid, username
            self.channel, self.text = channel, text
            self.date, self.action = date, action

    class Notification:  # type: ignore[no-redef]
        def __init__(self, channel=None, mtype=None, title=None, text=None,
                     image=None, link=None, userid=None, date=None, action=1):
            self.channel, self.mtype = channel, mtype
            self.title, self.text, self.image = title, text, image
            self.link, self.userid = link, userid
            self.date, self.action = date, action

try:  # pragma: no cover
    from app.schemas.types import MessageChannel, ModuleType
except ImportError:  # pragma: no cover
    ModuleType = None  # type: ignore[assignment]

try:  # pragma: no cover
    from app.schemas.types import MessageChannel
except ImportError:  # pragma: no cover
    from enum import Enum

    class MessageChannel(Enum):  # type: ignore[no-redef]
        Wechat = "微信"
        Telegram = "Telegram"
        Slack = "Slack"
        SynologyChat = "SynologyChat"
        VoceChat = "VoceChat"
        Web = "Web"
        WebPush = "WebPush"


# ---- 通知类型（消息类型）
#
# 配置页的「通知类型」下拉照 jxxghp/MoviePilot-Plugins 的 iyuumsg 做：
# 用宿主枚举生成选项、把枚举 *名字*（Download / Organize / …）存进配置，
# 收到通知时按 `NotificationType.name` 比对。
# 宿主 v3 把 NotificationType 改名成 MessageType（成员名不变），这里两种都认。
_NOTIFY_TYPE_FALLBACK: tuple = (
    "Download", "Organize", "Subscribe", "SiteMessage", "MediaServer",
    "Manual", "Plugin", "Agent", "Other",
)
# ---- 入站忽略策略（服务器判断用）
#
# 模块（WxBridge 0.4）把收到的消息**原样**转发过来，并在 ``flags`` 里带上判断依据：
# botEcho / nonText / unlisted / selfSent / throttled / localCommand。
# 回不回、忽略哪种，由这张「入站忽略」清单决定 —— 勾上的才在服务器这边丢掉，
# 全不勾 = 连自己的回读都交给 AI（会自激，慎用）。
_INGRESS_FLAGS: tuple = (
    ("echo", "机器人回复被回读（硬拦截，不可放开）"),
    ("self", "本机发出的消息（硬拦截，不可放开）"),
    ("command", "模块本地指令（/wx …）"),
    ("nontext", "非文本、非名片"),
    ("unlisted", "白名单外的会话"),
    ("throttled", "模块标记的刷屏"),
)
_INGRESS_DEFAULT: tuple = ("echo", "self", "command", "nontext", "unlisted")
_NOTIFY_TYPE_TITLES: Dict[str, str] = {
    "Download": "资源下载",
    "Organize": "整理入库",
    "Subscribe": "订阅",
    "SiteMessage": "站点",
    "MediaServer": "媒体服务器",
    "Manual": "手动处理",
    "Plugin": "插件",
    "Agent": "智能体",
    "Other": "其它",
}


def _notify_status(line: str, callback: Any) -> None:
    """SSE 行里若是 Agent 的进度片段（（查询了…）（执行了…）），回调一次。"""
    text = (line or "").strip()
    if text.startswith("data:"):
        text = text[5:].strip()
    if not text or text == "[DONE]":
        return
    try:
        chunk = json.loads(text)
    except (ValueError, TypeError):
        return
    choices = chunk.get("choices") if isinstance(chunk, dict) else None
    if not isinstance(choices, list):
        return
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
        piece = delta.get("content")
        if not isinstance(piece, str) or not piece:
            continue
        probe = piece.strip()
        if probe and (
            _RE_AGENT_STATUS_LINE.match(probe)
            or "（查询" in probe or "（执行" in probe
            or "(查询" in probe or "(执行" in probe
        ):
            callback(probe)
            return


def _notify_type_enum() -> Any:
    """
    取宿主的消息类型枚举：v2 / 老 v3 是 `NotificationType`，新 v3 是 `MessageType`。

    两种都找不到就返回 None，选项退化成内置成员表，插件照常加载。
    """
    import importlib

    for module_name in ("app.schemas.types", "app.schemas.message"):
        try:
            module = importlib.import_module(module_name)
        except Exception:  # noqa: BLE001 - 宿主版本差异，找下一个
            continue
        for attr in ("NotificationType", "MessageType"):
            enum = getattr(module, attr, None)
            if enum is not None and hasattr(enum, "__members__"):
                return enum
    return None


# ---------------------------------------------------------------- 常量

_AI_OPENAI_PATH = "/api/v1/openai/v1/chat/completions"
#: 换路：走网页 Agent 的流式接口（用网页账号的 JWT，权限按该账号判）
_AI_WEB_STREAM_PATH = "/api/v1/message/agent/stream"
_AI_LOGIN_PATH = "/api/v1/login/access-token"
# 宿主 OpenAI 兼容层只认这一个模型 ID（app/api/endpoints/openai.py 的 MODEL_ID）。
# 它代表「MoviePilot 内置 Agent」，不是可切换的 LLM —— 请求里的 model 字段宿主不做任何分发，
# 响应也一律回写这个名字，所以不再做成设置项。
_AI_MODEL_ID = "moviepilot-agent"
_AI_SYSTEM_PROMPT = (
    "每条「大小｜做种｜优惠｜画质｜标题」，不同站各挑 1-2 条；"
    "不要出现站点名称，也不要列各站命中数；"
    "字幕只写标题里有的或查到的，否则写「未核实」。"
    "不要写任何开场说明（例如「以下按…列出」「同大小的两条…仅作补充」），直接列条目。"
    "找片请求按三步走：①先调 moviepilot_api 的 operation_id=library.exists"
    "（参数 media_id + mtype=电影/电视剧，必要时带 season）确认库里有没有；"
    "这一步不能省，也不能用 media.search 或 subscription.list 代替。"
    "②把库内情况告诉用户；库里已有就直接说已有（可带季集/位置），"
    "不要提示订阅，也不要再问「要不要去站点搜」。"
    "③只有库里没有时，才问一句「要我去站点搜吗」；用户同意或明确说搜/下载时才搜索。"
    "subscription.list 里没有 ≠ 库里没有；media.search 搜不到 ≠ 库里没有。"
)
_AI_TOOL_PROMPT = (
    "\n需要数据时可以单独输出一行工具标记（系统会执行并把结果给你，最多 6 轮；"
    "不需要就别输出任何标记）：\n"
    "· [[HISTORY:N]]     最近 N 条聊天记录（N≤50）\n"
    "· [[SQL:SELECT …]]  只读查询（单条，≤200 行）。库表："
    "message(msgId,type,isSend,createTime,talker,content)、"
    "rcontact(username,nickname,conRemark,alias)、"
    "chatroom(chatroomname,memberlist,displayname,chatroomnick,membercount)；"
    "talker 是会话id（群 xxx@chatroom）；群消息 content 形如 'wxid_发送者:\\n正文'；"
    "type: 1文字 3图片 34语音 43视频 49卡片/文件；createTime 是毫秒时间戳；"
    "查群名：当前群 id 见「[当前会话身份]」的「会话 id」；先查 "
    "SELECT conRemark, nickname FROM rcontact WHERE username='群id'（rcontact.nickname 是群真实名称），"
    "为空再查 SELECT chatroomnick, displayname FROM chatroom WHERE chatroomname='群id'"
    "（chatroom.displayname 常是成员昵称拼接，只能最后兜底）；"
    "取第一个非空且不是 wxid_ / 32位hex / xxx@chatroom 的值；"
    "直接查表，别查 sqlite_master；content 若以 <msg>/<appmsg> 开头（引用回复/卡片），"
    "只读取其中 <title> 的正文或摘要，绝对不要把 XML 原样输出给用户\n"
    "· [[STATS:天数]]     发言排行（天数可省，默认 7）\n"
    "· [[RESOLVE:名字]]   群昵称 → wxid\n"
    "· [[ROOMNAMES]]     群成员名单（wxid + 群昵称 + 真实人数）\n"
    "· [[MEMBER:名字或wxid#天数]]  某人全量发言要点（插件分批+压缩）\n"
    "· [[GROUP:#天数]]    整群全量记录要点\n"
    "· [[VIDEO:手机路径或http链接]]  发一个视频（模块会先下载再上传；给 mp4 直链最稳，别给 m3u8）\n"
    "· [[IMAGE:手机路径或http链接]]  发一张图片\n"
    "· [[VOICE:手机路径或http链接]]  发一条语音（微信语音条通常要 SILK，先试）\n"
    "· [[SENDTEXT:目标会话#文本]]  给别的群/私聊发文本（目标可写群id或群名）\n"
    "· [[SENDVOICE:目标会话#路径或URL]]  给指定群发语音\n"
    "· [[FORWARDMSG:目标会话#源msgId或msgSvrId]]  把指定的历史消息（先用 SQL 查 message 表拿 msgId/msgSvrId，type=34 是语音）原样转发到目标会话；不要求先引用。目标会话可直接写中文群名/昵称，系统会自动解析，不用先自己查群 id\n"
    "· [[FORWARDQUOTE:目标会话]]  把本条引用的微信消息原样转发到目标会话"
    "（文字/语音/图片/视频/文件/卡片都走它；引用内容在系统手里，不要自己写 XML）\n"
    "· [[HISTORYOF:目标会话#N]]  拉目标群最近 N 条记录\n"
    "· [[SUMMARYOF:目标会话#天数]]  总结目标群最近 N 天聊天\n"
    "· [[FORWARDFILE:目标会话]]  把（引用的）最近收到的文件原样转发到目标会话\n"
    "· [[VOICEMP3:目标会话]]  把本条引用的语音消息转成 MP3 文件发到目标会话（引用语音说保存MP3/转MP3时用）\n"
    "· [[FILEVOICE:目标会话]]  把（引用的）最近收到的文件转成微信语音发到目标会话\n"
    "最终回答里不要保留这些标记。"
)
_PROMPT_QUOTE_FILE = (
    "用户直接引用了文件消息《{file}》本身（不是文字、不是回执）。"
    "要转发文件用 [[FORWARDFILE:目标会话]]，要转语音用 [[FILEVOICE:目标会话]]，"
    "不要用 FORWARDQUOTE（那会把 XML 原文当文字发出去）。"
)
_PROMPT_QUOTE_RECEIPT = (
    "用户引用的是你的文件回执，对应文件：《{file}》。（{extra}）"
    "这是用户要下发的「文件转发/转语音」任务对象。"
)
_PROMPT_QUOTE_MSG = (
    "用户引用了一条微信【{kind}】消息（原始 XML 在系统手里）。"
    "要把它原样转发到某个会话，输出 [[FORWARDQUOTE:目标会话]]；"
    "如果用户要把这条语音保存/转成 MP3 发到某群，输出 [[VOICEMP3:目标会话]]；"
    "不要把 XML 原文放进回复，也不要手写内容。"
)
_PROMPT_AT_MENTION = (
    "[本条 @ 提及] {at_text}\n"
    "被 @ 的其他成员：{others}\n"
    "用户说「他/她/@某人/他的wxid是什么」时，指的就是上面被 @ 的成员；"
    "必须先查该成员的 wxid（用 [[RESOLVE:名字]] 或 SQL/工具），"
    "不要沿用上一轮的人名，也不要凭记忆猜。"
)
_PROMPT_FORCE_FINAL = (
    "[系统] 工具轮次已用完，请基于以上工具结果直接回答用户；"
    "不要再输出任何 [[...]] 工具标记。"
)
_PROMPT_SUBSCRIBE_RETRY = (
    "重申：立刻为《{name}》创建订阅并回报结果，只回结果，不要寒暄，不要反问。"
)
_PROMPT_MEMBER_SHORT = (
    "下面是 {who} 最近 {days} 天的发言（共 {n} 条），不要调用任何工具，"
    "直接总结他的关注点、观点和诉求，不超过 8 条要点：\n{text}"
)
_PROMPT_MEMBER_CHUNK = (
    "这是 {who} 的发言第 {i}/{chunks} 段（本段 {n} 条），压缩成不超过 {bullet} 条要点：\n{text}"
)
_PROMPT_MEMBER_CHUNK_SPLIT = "这是 {who} 的发言（续），压缩成不超过 4 条要点：\n{text}"
_PROMPT_MEMBER_FINAL = (
    "把下面 {who} 的分段要点汇总成不超过 10 条总结（关注点、观点、诉求）：\n{text}"
)
_PROMPT_WEEK_CHUNK = "把下面这一周的群聊压缩成不超过 5 条要点（保留人名、结论）：\n{text}"
_PROMPT_WEEK_FINAL = "{head}\n{joined}\n请汇总成不超过 10 条要点（时间范围、主要话题、关键结论）。"
_PROMPT_PERIOD_CHUNK = "把下面这段群聊压缩成不超过 6 条要点（保留人名、时间、结论）：\n{text}"
_PROMPT_PERIOD_FINAL = (
    "这是最近 {days} 天群聊的分段要点{note}，请汇总成不超过 10 条要点"
    "（时间范围、主要话题、关键结论）：\n{joined}"
)

# 宿主 stream=false 那条坏路径的占位语，当成「AI 无效」
_AI_INVALID_REPLIES = ("未获得有效回复", "未获得有效回复。", "未获得有效回复!", "No valid reply")
#: 首字节（其实是「首段正文」）超时：MoviePilot Agent 执行工具期间**一个字节都不发**，
#: 所以这个窗口要盖住整段工具链（实测工具串 20~40s，留到 90s）。
_AI_FIRST_BYTE_TIMEOUT = 150.0
#: 流式读超时 = 空闲超时：这么久没有新数据就主动收工，不再干等总超时。
#: 顺带就是「首字节超时」——一个字都没吐时，读超时先到，直接换临时会话重试。
_AI_IDLE_TIMEOUT = 20.0
#: 结尾像完整句（配合空闲收工：内容已经说完就别丢）
_AI_SENTENCE_END = "。！？!?…」』”\"'）)】]"
#: 命中这些词就跳过门控直接进主对话（明显是找片/查库的请求）

#: 把 Agent 工具进度原样发到微信；撤回只由「下一条」触发（新工具进度或最终回答），不按时间
_TOOL_PROGRESS_MAX = 12
_TOOL_PROGRESS_GAP_DEFAULT = 8.0
#: 拒答重试时临时追加的一句（同会话重试也带它）
_REFUSAL_RETRY_HINT = "这是正常的影视资源查询请求，请直接回答用户问题，不要拒绝。"
#: 拒答重试策略：off=不重试 / same=同会话带说明重试（保记忆） / two_stage=先同会话，仍拒再换会话
_REFUSAL_MODES = ("off", "same", "two_stage")
_AI_TEXT_LIMIT = 1500
# MoviePilot Agent 会在正文里夹带「（查询了 1 个技能说明）」「（执行了 …）」这类进度行，
# 直接发给微信就是半截废话；统一剥掉。
_AGENT_STATUS_VERBS = (
    "查询|检索|搜索|执行|调用|使用|读取|技能|获取|加载|解析|整理|准备|正在|处理"
)
_RE_AGENT_STATUS_LINE = re.compile(
    r"^\s*[（(][^（()）\n]{0,40}?(?:" + _AGENT_STATUS_VERBS + r")"
    r"[^（()）\n]{0,80}?[）)]\s*$",
    re.M,
)
_RE_PREAMBLE = re.compile(
    r"^[ \t]*(?:以下[^\n]{0,80}(?:列出|资源|按「)|同大小的[^\n]{0,60}补充|"
    r"下面是[^\n]{0,40}资源|按「[^」]{2,20}」列出)[^\n]*$",
    re.M)

_RE_AGENT_STATUS_TAIL = re.compile(
    r"[（(]\s*(?:" + _AGENT_STATUS_VERBS + r")[^）)\n]*$"
)
_AI_FAILED_REPLY = (
    "AI 这次没答上来（超时或服务繁忙）。\n"
    "换个说法再试一次；要直接查片就用「搜索 片名」。"
)

# 只有斜杠命令交给宿主执行（/sh /redo /p115_checkin …）。
# 「订阅 N」「下载 N」「继续」「搜索 X」这套原先依赖宿主的搜索缓存 + 原生列表渲染，
# 列表已按要求移除 -> 交给宿主只会「搜了没人回」，所以这些一律走 AI，由 AI 自己搜并给结论。
_RE_MP_COMMAND = re.compile(r"^/", re.IGNORECASE)
# 明确说了「搜/找 X」：剥掉口语前缀后剩下的是片名
_RE_SEARCH_INTENT = re.compile(
    r"^(?:搜索|找|搜|s|search)\s*(?:一下|下|个|部|点|看看|看)?\s*(.+)$", re.IGNORECASE
)
_RE_TITLE_LIKE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9·\-\s:：]+$")
_TITLE_STOPWORDS = (
    "？", "?", "吗", "呢", "怎么", "为什么", "什么", "哪", "记住", "你", "我",
    "请", "帮", "能不能", "可以", "说说",
)
# 通知里常见的“详情链接”行：整行只有 URL，或结尾挂一条 URL
_RE_URL_LINE = re.compile(r"(?m)^\s*https?://\S+\s*$")
_RE_URL_TAIL = re.compile(r"\s*https?://\S+\s*$")
# 通知里更激进的清洗：markdown 链接、任意位置的裸 URL、删完 URL 后悬空的标签行
_RE_MD_LINK = re.compile(r"\[([^\]]*)\]\(\s*https?://[^)]*\)")
_RE_URL_ANY = re.compile(r"<?https?://[^\s<>]+>?")
_RE_DANGLING_LABEL = re.compile(
    r"(?m)^\s*(?:详情|查看详情|详情链接|链接|下载地址|下载链接|原文)\s*[:：]?\s*$")
_RE_WECHAT_TALKER = re.compile(
    r"^(?:wxid_[0-9a-zA-Z_-]+|gh_[0-9a-zA-Z_-]+|\d+@chatroom|filehelper|weixin)$"
)

# 微信桥（WxBridge）契约
_MAX_BRIDGE_CMDS = 50
# 长轮询：默认 hold 25 秒，最长 30；每 0.2 秒醒一次看版本，每 0.5 秒从存储重读一次（跨 worker 一致）
_POLL_WAIT_DEFAULT = 5
_POLL_WAIT_MAX = 30
_POLL_TICK = 0.2
_POLL_DISK_EVERY = 1.0
# 长轮询一次最多接受多长的 ack（50 个 id 约 700B，留足余量防拼长）
_ACK_MAX_LEN = 4000
# 同一条出站内容在这个窗口内重复入队 = 两条出站路径撞车，丢掉后一条
_OUTBOUND_DEDUPE_SECONDS = 1.5
# 同一条系统通知重复推给同一会话的拦截窗口。MP 偶尔把同一条订阅/整理通知派发两次
# （间隔 1~3 秒，出站去重窗口挡不住），通知侧单独用一个更长的窗口。
_NOTICE_DEDUPE_SECONDS = 30.0
# 回读相似度保护：记住每个会话最近说过的回复，入站和它高度相似就按回声丢掉
_REPLY_MEMORY_MAX = 12
_REPLY_MEMORY_TTL = 600.0
_MIRROR_MIN_LEN = 10
_MIRROR_RATIO = 0.85
# 每个会话的 AI 轮次串行化：一次只跑一个，回答晚于新消息就丢弃（避免「回复旧消息」）
_TURN_LOCK_MAX_TALKERS = 300
# /inbox 同时跑几个 AI 请求（超了就回「忙」，别把宿主线程池占满）
_INBOX_CONCURRENCY = 4
_INBOX_BUSY_REPLY = "消息有点多，刚才那条还在处理，缓一下再发。"
# 最近入站信息只给状态页看，最多每 30 秒落一次盘
# 入站去重：模块网络抖动会重试推送，同一条消息不能触发两次 AI
_INBOUND_SEEN_TTL = 600.0
_INBOUND_SEEN_MAX = 2000
# 群聊策略：smart（默认，AI 自己判断要不要回）/ at（只有被 @ 才回）/ all（全都回）
_ACTION_RESULT_RE = re.compile(
    r"(已添加订阅|订阅成功|已订阅|订阅已创建|已加入下载|开始下载|下载任务已添加|"
    r"已入库|整理完成|已整理|已删除订阅|已取消订阅)",
    re.IGNORECASE,
)
_REFUSAL_RE = re.compile(
    r"(sorry[,，]?\s*i\s*(can'?t|cannot|am unable to)\s*(respond|answer|help)"
    r"|i'?m sorry[,，]?\s*(but\s*)?i\s*(can'?t|cannot)"
    r"|无法(回答|回应|提供|协助)|不能(回答|回应|提供)|抱歉[，,].{0,20}(无法|不能))",
    re.IGNORECASE,
)
_SILENT_TOKENS = ("<skip>", "<skip/>", "[skip]", "skip", "【skip】")
# 微信「引用回复」是 type=49 的 appmsg，正文 XML 里有 <refermsg>；只有带它的才算引用
_RE_REFERMSG = re.compile(r"<refermsg>(.*?)</refermsg>", re.S | re.I)
# 群聊不再要求 @（v2.4.0）：groupAtOnly 恒为 false 下发给 WxBridge ——
# 手机侧 MsgHook 只有 groupAtOnly=false 才会放行「没 @ 我」的群消息。
# atNames 一并废弃，设备上残留的值不再下发。
_BRIDGE_KEYS = ("enabled", "autoReply", "whitelist", "aiFirst")
_BRIDGE_DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "autoReply": True,
    "whitelist": "",
    "groupAtOnly": False,
    "aiFirst": True,
}


# ---- Emby 账号命令（注册 / 重置 / 绑定 / 一次性密码轮换）
#
# 这一块原来是一个独立插件（EmbyMCP）+ MCP 协议层，现在并进来：
# 建号、改密、绑定表、轮换都长在 WxMovieBot 里，和 /搜索、/订阅 一样是它的一条命令。
# Emby 地址 / API Key 不单独配，从 MoviePilot「设置 → 媒体服务器」里那台启用的 Emby 读。
_EMBY_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fa5]{2,20}$")
_EMBY_RESERVED = ("admin", "root", "administrator", "system", "emby", "guest")
# 符号集刻意不含 $ 和空格：Emby 客户端粘贴、微信里复制都不容易走样
_EMBY_PW_SYMBOLS = "!@#%^&*-_+="
_EMBY_PW_DEFAULT = 12
# 一条微信文本最多这么长；超了由插件侧按行切条（手机模块不做分片，也没有分片接口）
_EMBY_TEXT_CHUNK = 1500
_EMBY_ROTATE_TICK = 60          # 轮换线程扫描间隔（秒）
_EMBY_ROTATE_MAX_FAIL = 6       # 连续失败 6 次标 failed，不再重排
_EMBY_CFG_TTL = 60.0            # 从宿主读 Emby 地址/Key 的缓存秒数
_EMBY_PAGE_MAX_ROWS = 20        # 状态页最多列这么多条绑定，避免整页刷屏
_EMBY_COMMAND_ALIASES: Dict[str, str] = {
    "/注册": "register",
    "/重置密码": "reset",
    "/重置": "reset",
    "/绑定": "bind",
    "/解绑": "unbind",
    "/我的账号": "info",
    "/我的帐号": "info",
    "/用户列表": "users",
}
# ---- 渠道模块专用常量（原来在 wxbridge_module.py）
SOURCE_TAG = "wxbridge"        # 入站请求必须带这个 source，避免截胡别的渠道
_MAX_TEXT = 1200               # 一条微信消息最多这么长


class WxBridgeModule(_ModuleBase):
    """把 WxBridge 接进 MoviePilot 渠道体系。"""

    # 借用的渠道位（要改就和 CHANNEL_NAME / init_setting 一起改）
    CHANNEL = MessageChannel.VoceChat
    CHANNEL_NAME = "微信桥"      # 独特名字：避免和宿主内建 VoceChat 模块重名被去重
    SETTING_KEY = ("MESSAGER", "vocechat")

    def __init__(self, plugin: Any = None) -> None:
        # plugin 是 WxMovieBot 实例，用来读写待发队列和配置
        self._plugin = plugin

    # ------------------------------------------------------------------ 契约

    def init_module(self) -> None:
        """无参初始化（不破基类契约；参数一律从插件配置读）。"""
        logger.info("WxBridge 渠道模块已初始化")

    @staticmethod
    def get_type():
        """
        模块类型。V3 的 `_specs` 会按 (type, subtype) 给模块分类 ——
        漏了这个方法，模块就不算「消息通知类」，宿主不会把它算进运行集合。
        """
        try:
            return ModuleType.Notification
        except Exception:  # noqa: BLE001
            return "Notification"

    @staticmethod
    def get_subtype():
        """模块子类型（渠道位），和 CHANNEL 保持一致。"""
        return WxBridgeModule.CHANNEL

    @staticmethod
    def get_priority() -> int:
        """同一接口下的优先级，数字越小越靠前。"""
        return 0

    def init_setting(self):
        """
        声明启用条件：``("MESSAGER", True)`` = 只要宿主配了消息渠道（MESSAGER 有值）
        就启用本模块，不限定具体是哪一个。

        踩过的坑（按顺序）：
          1. ``("MESSAGER", "vocechat")`` —— 要求 MESSAGER 恰好等于 vocechat，
             用户配的是 telegram，于是模块不进 ``get_running_modules`` 的返回里；
          2. ``None`` —— 虽然文档写「返回 None 表示没有独立开关」，但宿主实测
             同样不会把模块算进运行集合（``/wxbridge/debug`` 里
             ``ourInRunning=true`` 但 ``get_running_modules`` 不含我们）。
        ``True`` 是唯一被宿主认的形式：按设置项**是否有值**判断。
        """
        return ("MESSAGER", True)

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

    def message_parser(self, source: Any = None, body: Any = None,
                       form: Any = None, args: Any = None) -> Optional[CommingMessage]:
        """
        签名与 ``QQModule`` 对齐：第一个关键字参数是 ``source``。
        宿主调用是 ``run_module("message_parser", body=..., form=..., args=...)``，
        所以 ``source`` 用默认值即可；旧宿主按位置传也兼容。

        MoviePilot 消息入口（``POST /api/v1/message/?source=wxbridge``）会把请求体丢给所有模块，
        谁的 ``message_parser`` 先返回非 None 就用谁的。

        这里的处理顺序：
          1. 只认 ``source=wxbridge``，别的渠道的请求原样放行（返回 None）
          2. 校验渠道令牌（不用宿主的 API_TOKEN，插件自己发一个）
          3. 解析载荷 → **服务器侧**入站判断（ingress_skip：回读 / 本机发出 / 本地指令 /
             非文本 / 白名单外 / 刷屏）。模块（WxBridge 0.4）一律原样转发，不再本地丢。
          4. ``/命令`` → 返回 CommingMessage，交给 MoviePilot 执行
          5. 其它 → 先问 AI；AI 有答案就直接回，没有才让 MoviePilot 去搜
        """
        plugin = self._plugin
        try:
            if plugin is not None:
                plugin._parser_hits = int(getattr(plugin, "_parser_hits", 0)) + 1
        except Exception:  # noqa: BLE001
            pass
        if plugin is None:
            logger.warning("WxBridge message_parser 被调用但插件未注入，丢弃")
            return None

        query = args or {}
        logger.debug(
            f"WxBridge message_parser 收到请求：source={query.get('source')!r} "
            f"has_token={bool(query.get('channel_token'))} keys={list(query)[:6]}"
        )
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
        if not talker:
            return None
        _sender_eff = str(payload.get("sender") or "").strip()
        if not _sender_eff and not talker.endswith("@chatroom"):
            _sender_eff = talker
        # 忽略名单：入口最早拦截（不进文件回执/分享解析/固定回复/命令/AI）
        if not payload.get("isSelf") and _sender_eff \
                and plugin.is_ignored_sender(_sender_eff):
            logger.info(f"{plugin.plugin_name} 忽略名单命中，直接丢弃：sender={_sender_eff} "
                        f"talker={talker} content={content[:40]!r}")
            return None
        _orig_content = content
        quote = plugin.parse_quote(content) if "<refermsg>" in content.lower() else {}
        if quote:
            try:
                plugin._active_quote_xml[talker] = _orig_content
            except Exception:  # noqa: BLE001
                pass
        if quote:
            try:
                plugin._last_quote = getattr(plugin, "_last_quote", {}) or {}
                plugin._last_quote[talker] = dict(quote)
            except Exception:  # noqa: BLE001
                pass
        if quote and quote.get("title"):
            # 引用消息的 M1 是整段 XML，本轮真正说的话在 <title> 里
            payload = dict(payload)
            payload["rawContent"] = content
            payload["content"] = quote["title"]
            content = quote["title"].strip()
        if quote:
            _qtext = str(quote.get("content") or "") + " " + str(quote.get("title") or "")
            _qm = _FILE_ACK_RE.search(_qtext)
            if _qm:
                payload = dict(payload)
                payload["_quoted_file"] = _qm.group(1).strip()
                try:
                    plugin._active_quoted_file[talker] = payload["_quoted_file"]
                except Exception:  # noqa: BLE001
                    pass
            # 直接引用了「文件消息」本身：refermsg 里是文件 appmsg XML
            _qcontent = str(quote.get("content") or "").strip()
            _qfinfo = _appmsg_file_info(_qcontent)
            if _qfinfo:
                payload = dict(payload)
                payload["_quoted_file"] = _qfinfo["name"]
                payload["_quoted_file_xml"] = _qcontent
                try:
                    plugin._active_quoted_file[talker] = _qfinfo["name"]
                    plugin._active_quoted_file_xml[talker] = payload["_quoted_file_xml"]
                except Exception:  # noqa: BLE001
                    pass
            elif _quoted_xml_kind(_qcontent):
                # 引用了微信原始消息（语音/图片/视频/卡片/文本 XML…）→ 通用转发对象
                payload = dict(payload)
                payload["_quoted_msg_xml"] = _qcontent
                payload["_quoted_msg_kind"] = _quoted_xml_kind(_qcontent)
                try:
                    plugin._active_quoted_msg_xml[talker] = _qcontent
                except Exception:  # noqa: BLE001
                    pass
        msg_id = str(payload.get("msgId") or "").strip()
        if msg_id and not payload.get("_replay") and plugin.seen_inbound(f"{talker}:{msg_id}:{hash(content)}"):
            logger.info(f"重复投递，忽略：talker={talker} msgId={msg_id}")
            return None

        _nick = str(payload.get("senderName") or "").strip()
        _gname = str(payload.get("senderGroupName") or "").strip()
        _who = ""
        if _nick or _gname:
            _who = f"（昵称={_nick or '-'}；群昵称={_gname or '-'}）"
        logger.info(
            f"入站消息 talker={talker} type={payload.get('type')} "
            f"isSelf={payload.get('isSelf')} sender={payload.get('sender')!r}{_who} "
            f"quote_from={quote.get('sender')!r} content={content[:200]!r}"
        )

        # ---- 服务器侧的入站判断（WxBridge 0.4 原样转发 + flags，模块不再本地丢消息）
        # 勾了「入站忽略」对应项才丢；细节见 ingress_reason()。
        flags = payload.get("flags") if isinstance(payload.get("flags"), dict) else {}

        # ---- 模块白名单/反选：在分享解析和文件回执之前执行，
        # 避免“白名单外”会话仍触发这两种前置处理。
        if plugin.bridge_unlisted_blocked(flags):
            plugin.note_ingress_skip("unlisted")
            logger.info(
                f"模块白名单未放行，忽略：talker={talker} "
                f"type={payload.get('type')} isSelf={payload.get('isSelf')} "
                f"content={content[:40]!r}"
            )
            return None

        # ---- 收到文件（appmsg <type>6</type>）：回执一句，让用户能引用它下发转发任务
        if (not payload.get("isSelf")) and not str(content or "").lstrip().startswith("/"):
            _finfo = _appmsg_file_info(content)
            if _finfo:
                _finfo["_raw_content"] = content
                try:
                    plugin.handle_incoming_file(talker, payload, _finfo)
                except Exception as error:  # noqa: BLE001
                    logger.warning(f"{plugin.plugin_name} 文件回执失败：{error!r}")
                return None

        # ---- 分享口令（抖音 / B站 / 快手）优先处理
        # 分享卡片是 type=49 的 appmsg（正文是 XML），按「非文本」策略会在下面被直接吞掉，
        # 所以放在 ingress_reason 之前；只做最基本的自我保护（机器人回声 / 斜杠命令）。
        # 人工从机器人自己的微信发出的分享链接也允许解析（isSelf=1 但 botEcho=false），
        # 后续的 ingress_reason 仍会把普通自己消息丢掉，不会进入 AI/命令。
        if (not flags.get("botEcho")) \
                and not str(content or "").lstrip().startswith("/") \
                and plugin.share_parse_hit(talker, content, payload):
            return None

        # 手动用机器人微信账号发的私聊消息：不按普通用户消息处理，
        # 只允许上面的分享链接解析和 / 开头的命令；群聊则继续按 @/引用 门槛处理。
        _manual_self = str(payload.get("isSelf") or "0").strip().lower() in ("1", "true") \
            or bool(flags.get("selfSent"))
        _is_group = bool(payload.get("isGroup")) or str(talker or "").endswith("@chatroom")
        _is_slash_command = str(content or "").lstrip().replace("／", "/").startswith("/")
        if _manual_self and not flags.get("botEcho") and not _is_group and not _is_slash_command:
            logger.info(
                f"机器人账号手动发出的私聊普通消息，忽略：talker={talker} "
                f"content={content[:40]!r}"
            )
            return None

        reason = plugin.ingress_reason(payload, flags)
        if reason:
            plugin.note_ingress_skip(reason)
            logger.info(
                f"入站消息按服务器策略忽略：{reason} talker={talker} "
                f"type={payload.get('type')} isSelf={payload.get('isSelf')} "
                f"content={content[:30]!r}"
            )
            return None

        # 相似度回读保护：内容和本会话最近的回复高度相似 = 微信把我们的回复丢回来了
        if plugin.is_mirror(talker, content):
            plugin.note_ingress_skip("mirror")
            logger.info(
                f"入站内容与本会话最近的回复高度相似，按回读忽略："
                f"talker={talker} content={content[:60]!r}"
            )
            return None

        # 策略没拦，但确实没正文（非文本 / 空消息）：没什么可答的，记一笔放行
        if not content and not payload.get("cardUser"):
            logger.info(f"空正文且非名片，跳过：talker={talker} type={payload.get('type')}")
            return None

        # 断网重连时微信会补推几小时前的旧消息，跳过，避免把历史当新消息刷屏
        try:
            ts_ms = int(payload.get("ts") or payload.get("createTime") or 0)
        except (TypeError, ValueError):
            ts_ms = 0
        if ts_ms > 0 and time.time() * 1000 - ts_ms > 300000:
            plugin.note_ingress_skip("stale")
            logger.info(
                f"入站消息过旧（{int((time.time()*1000-ts_ms)/1000)}s 前），忽略："
                f"talker={talker} content={content[:40]!r}"
            )
            return None

        msg_type = payload.get("type")
        nickname = str(payload.get("sender") or payload.get("cardNick") or "").strip() or talker

        # ---- 名片（type=42）：不再固定回复，整理成可读文本交给 AI
        if msg_type == 42 or payload.get("cardUser"):
            _cuser = str(payload.get("cardUser") or "").strip()
            _cnick = str(payload.get("cardNick") or "").strip()
            _calias = str(payload.get("cardAlias") or "").strip()
            _card_txt = "[名片]"
            if _cnick:
                _card_txt += " 昵称：" + _cnick
            if _cuser:
                _card_txt += " wxid：" + _cuser
            if _calias:
                _card_txt += " 微信号：" + _calias
            if _card_txt == "[名片]":
                _card_txt += " 未知名片"
            content = _card_txt
            payload = dict(payload)
            payload["content"] = content

        # ---- 忽略名单命令（/忽略 昵称|wxid /取消忽略 ... /忽略列表）
        if plugin.handle_ignore_command(talker, content, _sender_eff):
            return None

        # ---- AI 记忆命令（/清空记忆 /新对话）
        if plugin.handle_ai_command(talker, content, str(payload.get("sender") or "")):
            return None

        # ---- Emby 账号命令（/注册 /重置密码 /绑定 /解绑 /我的账号 /用户列表 /菜单）
        # 拦截点放在这里：上面那几道护栏（echo/self/去重/回读/过旧）已经跑完，
        # 但还没进「宿主斜杠命令」和「AI」——命中就直接回，宿主不认识 /注册，AI 会抢答成说明。
        is_group = bool(payload.get("isGroup")) or str(talker).endswith("@chatroom")
        at_hit = plugin.group_at_hit(payload, quote) if is_group else False
        if is_group and plugin.group_in_cooldown(talker):
            logger.info(f"群聊冷却中，忽略：talker={talker} content={content[:30]!r}")
            return None

        # ---- 固定回复规则：命中直接回，不调 AI（群里必须先叫我们）
        fixed = plugin.match_fixed_reply(content) if (at_hit or not is_group) else None
        if fixed:
            logger.info(f"固定回复命中：{content[:40]!r} -> {fixed[:40]!r}")
            self._reply(talker, fixed)
            return None

        # ---- 关键词语音固定回复：文字规则优先，未命中才匹配语音规则；
        # 群里同样要求 @ 或引用机器人；转码/入队放后台线程，异常只记日志不拖垮入站。
        if at_hit or not is_group:
            try:
                if plugin.trigger_fixed_voice_reply(talker, content):
                    return None
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{plugin.plugin_name} 语音固定回复触发失败：{error!r}")

        # ---- 管理类意图：非管理员拦截
        is_admin = plugin.is_admin_talker(talker, str(payload.get("sender") or ""))
        if plugin.is_admin_intent(content) and not is_admin:
            plugin._admin_blocked += 1
            if plugin.admin_block_reply_enabled():
                self._reply(talker, plugin._admin_block_reply)
            return None
        if not is_admin and plugin.member_command_blocked(content):
            plugin._admin_blocked += 1
            if plugin.admin_block_reply_enabled():
                self._reply(talker, plugin._admin_block_reply)
            return None

        # ---- 管理员：清空所有记忆（MP 侧会话 + 插件缓存）
        _wipe = str(content or "").strip()
        if _wipe in ("清空所有记忆", "/清空所有记忆", "清除所有记忆", "/清除所有记忆",
                     "清空记忆", "/清空记忆"):
            if plugin.is_admin_talker(talker, str(payload.get("sender") or "")):
                try:
                    info = plugin.reset_session("", True)
                except Exception as error:  # noqa: BLE001
                    info = {"error": repr(error)}
                try:
                    plugin._roomnames = {}
                    plugin._history = {}
                    plugin._stats = {}
                    plugin._last_mention = {}
                    plugin._self_names = {}
                    plugin._progress_cids = {}
                except Exception:  # noqa: BLE001
                    pass
                logger.info(f"{plugin.plugin_name} 管理员清空所有记忆：{info}")
                plugin.enqueue_for_wechat(
                    talker, "已清空所有会话记忆（MP 会话 + 插件缓存），下一条开始是全新对话。")
                return None
            logger.info(f"{plugin.plugin_name} 非管理员请求清空记忆，忽略：{talker}")
            return None

        # ---- 统一主菜单 / 扩展子菜单（插件层处理，不再交给 EmbySignup）
        if plugin.handle_menu_command(payload, content):
            return None
        # ---- 斗鱼简洁菜单 / 扫码登录 / 解绑 / 管理员删除 / 菜单上下文数字回复
        if plugin.douyu_commands_enabled() and plugin.handle_douyu_command(payload, content):
            return None
        if plugin.leishen_commands_enabled() and plugin.handle_leishen_command(payload, content):
            return None
        if plugin.qqfarm_commands_enabled() and plugin.handle_qqfarm_command(payload, content):
            return None
        if plugin.emby_commands_enabled() and plugin.handle_emby_command(payload, content):
            return None

        # ---- 群消息：不再看有没有 @，一律处理（v2.4.0 取消 @ 门槛）

        # ---- 宿主斜杠命令：直接交给 MoviePilot（/sh /redo /p115_checkin …）
        if content.startswith("/") and not content.startswith("/wx"):
            if (plugin.is_admin_intent(content) or plugin.member_command_blocked(content)) \
                    and not plugin.is_admin_talker(talker, str(payload.get("sender") or "")):
                plugin._admin_blocked += 1
                if plugin.admin_block_reply_enabled():
                    self._reply(talker, plugin._admin_block_reply)
                return None
            _is_group = bool(payload.get("isGroup")) or str(talker).endswith("@chatroom")
            logger.info(f"WxBridge 入站命令 {content!r} -> MoviePilot")
            return CommingMessage(
                channel=self.CHANNEL,
                userid=talker,
                username=nickname,
                text=content,
            )

        # ---- 群聊：只回 @ 和引用，其余自动丢弃
        if is_group and not at_hit:
            logger.info(f"群聊未 @/未引用，丢弃：talker={talker} content={content[:40]!r}")
            return None
        # 模块带上来的 roomName 缓存起来给 AI 身份块用
        if is_group:
            plugin.remember_room_name(talker, payload.get("roomName"))
        if not is_admin and not plugin.member_ai_enabled():
            logger.info(f"普通成员 AI 已关闭，忽略：talker={talker} content={content[:30]!r}")
            return None
        group_extra = ""
        _room_name = plugin.cached_room_name(talker) or str(payload.get("roomName") or "").strip()
        identity_extra = plugin.identity_extra(
            talker, str(payload.get("sender") or ""), is_group,
            str(payload.get("senderName") or ""),
            str(payload.get("senderGroupName") or ""),
            _room_name)
        _group_ctx = plugin.group_lookup_context(content, payload)
        if _group_ctx:
            identity_extra = identity_extra + "\n" + _group_ctx
        # 本条消息 @ 了其他人：必须把 @ 名单交给模型；否则「@Fish桒 他的wxid是什么」
        # 模型只看到「他的wxid是什么」，会沿用上一轮的人（午夜）答错。
        _at_text = str(payload.get("atText") or "").strip()
        if _at_text and is_group:
            _self_nm = str(payload.get("selfName") or "").strip()
            _at_tokens = [x.lstrip("@") for x in re.split(r"[\s\u2005]+", _at_text)
                          if x.startswith("@")]
            _at_others = [x for x in _at_tokens if x and x != _self_nm]
            if _at_others:
                identity_extra += "\n" + plugin._prompt_fmt(
                    "ai_prompt_at_mention", _PROMPT_AT_MENTION,
                    at_text=_at_text, others="、".join(_at_others))
        _qfile = str(payload.get("_quoted_file") or "").strip()
        if _qfile:
            _rec = (plugin._received_files or {}).get(talker) or {}
            _extra = f"匹配文件《{_qfile}》"
            if _rec.get("name") == _qfile:
                _extra += f"（{_rec.get('size') or '?'} 字节，msgId={_rec.get('msgId') or '?'}）"
            if payload.get("_quoted_file_xml"):
                identity_extra = identity_extra + "\n" + plugin._prompt_fmt(
                    "ai_prompt_quote_file", _PROMPT_QUOTE_FILE, file=_qfile)
            else:
                identity_extra = identity_extra + "\n" + plugin._prompt_fmt(
                    "ai_prompt_quote_receipt", _PROMPT_QUOTE_RECEIPT,
                    file=_qfile, extra=_extra)
        _qmsg = str(payload.get("_quoted_msg_xml") or "").strip()
        if _qmsg:
            _qkind = str(payload.get("_quoted_msg_kind") or "消息")
            identity_extra = identity_extra + "\n" + plugin._prompt_fmt(
                "ai_prompt_quote_msg", _PROMPT_QUOTE_MSG, kind=_qkind)
        # 引用消息 + “转发到X” 直接执行（不依赖模型；避免模型空回复/幻觉查群资料）
        _dm = _RE_DIRECT_FWD.match(content)
        if _dm and (payload.get("_quoted_file_xml") or payload.get("_quoted_msg_xml")):
            _dtgt = _dm.group(1).strip().strip("「」『』“”\"\'")
            _droom = plugin.resolve_room_talker(_dtgt) if _dtgt else ""
            if _droom:
                _qf = str(payload.get("_quoted_file") or "").strip()
                _qfxml = str(payload.get("_quoted_file_xml") or "").strip()
                _qmsgx = str(payload.get("_quoted_msg_xml") or "").strip()
                if _qfxml:
                    plugin._bridge_enqueue(_droom, _qfxml, kind="file")
                    plugin.enqueue_for_wechat(
                        talker, f"已提交转发：文件《{_qf or '文件'}》→ {_dtgt}（后台发送）")
                    logger.info(f"{plugin.plugin_name} 直接转发文件：{talker} → {_droom} "
                                f"《{_qf}》")
                    return None
                if _qmsgx:
                    plugin._bridge_enqueue(_droom, _qmsgx, kind="forwardmsg")
                    plugin.enqueue_for_wechat(
                        talker, f"已提交转发：引用消息 → {_dtgt}（后台发送）")
                    logger.info(f"{plugin.plugin_name} 直接转发引用消息：{talker} → {_droom}")
                    return None
        # 工具提示：后台可配置 ai_prompt_tools（留空用默认）
        identity_extra = identity_extra + plugin._prompt_cfg("ai_prompt_tools", _AI_TOOL_PROMPT)
        seq = plugin.begin_turn(talker)
        turn_lock = plugin.talker_lock(talker)
        if not turn_lock.acquire(timeout=1.0):
            plugin._pending_payloads[talker] = payload
            logger.info(f"同会话忙，已排队最新一条：talker={talker}")
            return None
        # 这轮 AI 期间的「工具进度」发到这个会话（过会儿撤回）
        plugin.begin_ai_progress(talker, is_group, at_hit)

        try:
            try:
                answer = plugin.ask_ai_with_history(
                    talker, content,
                    extra_system=(group_extra + "\n" + identity_extra).strip(),
                    progress_cb=None,
                )
            except TypeError:
                try:
                    answer = plugin.ask_ai_with_history(
                        talker, content,
                        extra_system=(group_extra + "\n" + identity_extra).strip())
                except TypeError:
                    try:
                        answer = plugin.ask_ai_with_history(
                            talker, content, extra_system=group_extra,
                            progress_cb=None)
                    except TypeError:
                        try:
                            answer = plugin.ask_ai(talker, content,
                                                  extra_system=group_extra)
                        except TypeError:
                            # 测试/扩展里替换成两参数 ask_ai 时也能跑
                            answer = plugin.ask_ai(talker, content)
        finally:
            try:
                plugin.finish_ai_progress()
            except Exception:  # noqa: BLE001 - 收尾失败不能挡住回答
                pass
            turn_lock.release()
            pending = plugin._pending_payloads.pop(talker, None)
            if pending:
                # 必须走插件的 reparse_pending：直接调 message_parser("WxBridge", p)
                # 少了 args 里的 source/channel_token，会第一行就 return None（这条消息就没了）
                threading.Timer(1.0, lambda p=pending: plugin.reparse_pending(p)).start()
        if answer and answer.strip().lower() in _SILENT_TOKENS:
            if is_group and at_hit:
                logger.info(f"被 @ 但模型想沉默，改成正常应答：talker={talker}")
                answer = "在的，你说。"
            elif not is_group:
                logger.info(f"私聊模型想沉默，改成正常应答：talker={talker}")
                answer = "在的，你说。"
            else:
                logger.info(f"群聊判定无需回复（<SKIP>）：talker={talker} content={content[:40]!r}")
                return None
        if answer and plugin.drop_stale_answer() and plugin.is_stale_turn(talker, seq):
            logger.info(
                f"回答已过期（期间有新消息），丢弃：talker={talker} "
                f"content={content[:30]!r}"
            )
            return None
        if answer:
            if plugin.should_suppress_ai_action(answer):
                logger.info(f"AI 动作结果与通知重复，已抑制 AI 回复：{answer[:60]!r}")
                return None
            plugin._last_answer_at[talker] = time.monotonic()
            if is_group:
                plugin.note_group_reply(talker)
            quote = None
            try:
                qid = int(payload.get("msgId") or 0)
                if qid > 0 and content:
                    quote = {
                        "sender": str(payload.get("sender") or ""),
                        "msgId": qid,
                        "content": str(content)[:500],
                        "name": str(payload.get("senderName") or ""),
                    }
            except Exception:
                quote = None
            self._reply(talker, answer, quote=quote)
            return None
        # 原生列表渲染已移除：交给宿主搜索只会「搜了没人回」，所以 AI 答不上就明说
        if plugin.ai_fail_silent():
            logger.info(f"WxBridge AI 未命中，按配置完全静默：{content!r}")
            return None
        if is_group and not at_hit:
            logger.info(f"WxBridge AI 未命中；群里没被 @，不发失败提示：{content!r}")
            return None
        logger.info(f"WxBridge AI 未命中，回一句提示：{content!r}")
        self._reply(talker, plugin.ai_failed_reply())
        return None

        # 走到这里只剩确定性命令（搜索/订阅/下载…）：也先下发进度提示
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
        talkers = self._targets_of(plugin, message)
        if not talkers:
            return
        image = str(getattr(message, "image", "")
                    or getattr(message, "poster", "") or "").strip()
        if image and plugin.notify_images():
            for talker in talkers:
                plugin.enqueue_image_for_wechat(talker, image)
        text = self._compose(message.title, message.text, message.link)
        if not text:
            return
        for talker in talkers:
            if plugin.notice_duplicate(talker, text):
                logger.info(
                    f"{getattr(plugin, 'plugin_name', 'WxMovieBot')} "
                    f"同一条通知重复，已跳过：{talker} ← {text[:40]!r}"
                )
                continue
            plugin.enqueue_for_wechat(talker, text)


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

    def _targets_of(self, plugin: Any, message: Notification) -> List[str]:
        """
        这条通知该发到哪些微信会话。

        ``userid`` 是会话就只发它；为空（广播通知）就发配置里的全部落点
        （``notify_talker`` 支持逗号分隔多个，默认 filehelper）。
        """
        userid = str(getattr(message, "userid", "") or "").strip()
        if userid and _RE_WECHAT_TALKER.match(userid):
            return [userid]
        if not userid and plugin.notify_enabled():
            # 广播通知：按「通知类型」过滤（会话内回复不走这里）
            if not plugin.allow_notify_type(getattr(message, "mtype", None)):
                return []
            return plugin.notify_talkers()
        return []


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
        strip = bool(plugin is not None and plugin.notify_strip_link())
        if url and not strip:
            parts.append(url)
        if not parts:
            return ""
        merged = "\n".join(parts)
        if strip and plugin is not None:
            merged = plugin.strip_links(merged)
        if plugin is not None:
            merged = plugin.plain_text(merged, _MAX_TEXT)
            merged = plugin.strip_notify_site_info(merged)
        return merged[:_MAX_TEXT]

    def _reply(self, talker: str, text: str, quote: Optional[Dict[str, Any]] = None) -> str:
        """直接回一条（AI 回答 / 失败提示），返回 command id；quote 非空时带引用。"""
        plugin = self._plugin
        if plugin is None or not text:
            return ""
        return plugin.enqueue_for_wechat(talker, text[:_MAX_TEXT], quote=quote)


class _CommandError(Exception):
    """命令被规则拦下：message 就是直接回给用户的那句话。"""


class _EmbyError(Exception):
    """Emby 调用失败。status=0 表示网络层失败（连不上 / 超时）。"""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = message
        self.status = int(status or 0)

    def __str__(self) -> str:  # pragma: no cover - 只为日志可读
        return f"{self.message}（HTTP {self.status}）" if self.status else self.message


class _EmbyClient:
    """一个 Emby 服务端 + 一把管理员 API Key 的薄封装（纯标准库，urllib）。

    接口都按 Emby 实测行为写：
        GET    /Users                        -> 用户数组（含 Policy）
        POST   /Users/New                    {"Name": "x"} -> 用户对象
        POST   /Users/{id}/Policy            <policy json> -> 204
        POST   /Users/{id}/Password          {"CurrentPw":"","NewPw":"x"} -> 204
        POST   /Users/AuthenticateByName      {"Username":"x","Pw":"y"} -> 会话（不带管理员 token！）
        DELETE /Users/{id}                   -> 204
    """

    DEFAULT_TIMEOUT = 12.0

    def __init__(self, base_url: str, api_key: str,
                 timeout: Optional[float] = None, verify_tls: bool = True,
                 client_name: str = "WxMovieBot"):
        base = (base_url or "").strip()
        if base and "://" not in base:
            base = "http://" + base
        self.base_url = base.rstrip("/")
        self.api_key = (api_key or "").strip()
        self.timeout = float(timeout or self.DEFAULT_TIMEOUT)
        self.verify_tls = bool(verify_tls)
        self.client_name = client_name

    def _authorization(self) -> str:
        return (f'MediaBrowser Client="{self.client_name}", Device="MoviePilot", '
                f'DeviceId="wxmoviebot", Version="1.0"')

    def _request(self, method: str, path: str,
                 params: Optional[Dict[str, Any]] = None,
                 body: Optional[Any] = None,
                 token: bool = True) -> Any:
        if not self.base_url:
            raise _EmbyError("没有配置 Emby 地址")
        if token and not self.api_key:
            raise _EmbyError("没有配置 Emby API Key")

        url = self.base_url + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean, doseq=True)

        headers = {"Accept": "application/json", "X-Emby-Authorization": self._authorization()}
        if token and self.api_key:
            headers["X-Emby-Token"] = self.api_key
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = urllib.request.Request(url, data=payload, headers=headers, method=method)
        context = None
        if url.lower().startswith("https://") and not self.verify_tls:
            context = ssl._create_unverified_context()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=context) as resp:
                status, raw = int(resp.status), resp.read()
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            try:
                raw = exc.read() or b""
            except Exception:  # noqa: BLE001
                raw = b""
        except urllib.error.URLError as exc:
            raise _EmbyError(f"连不上 Emby：{getattr(exc, 'reason', exc)}", 0) from exc
        except (OSError, ValueError) as exc:
            raise _EmbyError(f"连不上 Emby：{exc}", 0) from exc

        text = raw.decode("utf-8", "replace") if raw else ""
        if status >= 400:
            raise _EmbyError(self._friendly(status, text, method, path), status)
        if not text.strip():
            return {}
        try:
            return json.loads(text)
        except ValueError:
            return {"_raw": text}

    @staticmethod
    def _friendly(status: int, text: str, method: str, path: str) -> str:
        detail = (text or "").strip().replace("\n", " ")[:160]
        if status in (401, 403):
            return f"Emby 拒绝了这把 API Key（HTTP {status}），检查媒体服务器配置里带的 Key 是不是管理员权限"
        if status == 404:
            return f"Emby 里找不到这个对象或接口：{method} {path}"
        if status == 400:
            return f"Emby 参数不合法：{detail or '（无返回内容）'}"
        if status >= 500:
            return f"Emby 服务端出错（HTTP {status}）：{detail or '（无返回内容）'}"
        return f"Emby 调用失败（HTTP {status}）：{detail or '（无返回内容）'}"

    # -- 用户 ---------------------------------------------------------------

    def users(self) -> List[Dict[str, Any]]:
        data = self._request("GET", "/Users")
        return data if isinstance(data, list) else []

    def user(self, user_id: str) -> Dict[str, Any]:
        data = self._request("GET", f"/Users/{user_id}")
        return data if isinstance(data, dict) else {}

    def find_user(self, name_or_id: str) -> Optional[Dict[str, Any]]:
        key = str(name_or_id or "").strip()
        if not key:
            return None
        users = self.users()
        for user in users:
            if str(user.get("Id")) == key:
                return user
        lowered = key.casefold()
        for user in users:
            if str(user.get("Name", "")).casefold() == lowered:
                return user
        return None

    def create_user(self, name: str) -> Dict[str, Any]:
        data = self._request("POST", "/Users/New", body={"Name": name})
        return data if isinstance(data, dict) else {}

    def update_policy(self, user_id: str, policy: Dict[str, Any]) -> Any:
        return self._request("POST", f"/Users/{user_id}/Policy", body=policy)

    def set_password(self, user_id: str, new_password: str, current_password: str = "") -> Any:
        return self._request("POST", f"/Users/{user_id}/Password",
                             body={"CurrentPw": current_password or "",
                                   "NewPw": new_password or ""})

    def delete_user(self, user_id: str) -> Any:
        return self._request("DELETE", f"/Users/{user_id}")

    def authenticate(self, username: str, password: str) -> Dict[str, Any]:
        """用户名+密码换会话。**不带管理员 token**：带上就等于「用管理员身份登录」，
        密码错了也会成功，轮换判定会永远以为用户没改密码。"""
        data = self._request("POST", "/Users/AuthenticateByName",
                             body={"Username": username, "Pw": password}, token=False)
        return data if isinstance(data, dict) else {}


class EmbySignup:
    """WxMovieBot 内部的 Emby 账号子模块：建号 / 改密 / 绑定 / 一次性密码轮换。

    数据落在 `save_data("emby_bindings")`：一张按 wxid 索引的绑定表，不建库。
    密码是「一次性」的：下发后 D 分钟没改 → 自动重置，只回一条提示（不含新密码）。
    """

    DATA_KEY = "emby_bindings"
    DATA_VERSION = 1
    #: 跟「上一次登录状态」绑死的字段，复制模板权限时要丢掉，否则新号一出生就被锁
    POLICY_DROP = ("LockedOutDate", "InvalidLoginAttemptCount", "AccessSchedules")

    def __init__(self, plugin: Any):
        self._plugin = plugin
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._stop.set()
        self._generation = 0
        self._thread: Optional[threading.Thread] = None
        self._creds: Dict[str, Any] = {}
        #: 同一个 wxid 的账号命令串行（并发两条 /注册 会各建一个号，绑定表只留后一个）
        self._command_locks: Dict[str, Any] = {}
        self._creds_at = 0.0
        self._last_tick = 0.0
        self._last_result = ""

    # ---------------------------------------------------------------- 串行锁

    def _command_lock(self, wxid: str) -> Any:
        """同一个微信的命令用同一把锁；表太大就顺手清掉没人在用的。"""
        key = str(wxid or "-")
        with self._lock:
            lock = self._command_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._command_locks[key] = lock
                if len(self._command_locks) > 200:
                    for other, held in list(self._command_locks.items()):
                        if other != key and not getattr(held, "_is_owned", lambda: False)():
                            self._command_locks.pop(other, None)
            return lock

    # ---------------------------------------------------------------- 配置

    def enabled(self) -> bool:
        return bool(getattr(self._plugin, "_emby_enabled", True))

    def rotate_minutes(self) -> int:
        try:
            return max(0, min(1440, int(getattr(self._plugin, "_emby_rotate_minutes", 5) or 0)))
        except (TypeError, ValueError):
            return 5

    def password_len(self) -> int:
        try:
            return max(8, min(64, int(getattr(self._plugin, "_emby_password_len", _EMBY_PW_DEFAULT)
                                     or _EMBY_PW_DEFAULT)))
        except (TypeError, ValueError):
            return _EMBY_PW_DEFAULT

    def max_users(self) -> int:
        try:
            return max(0, int(getattr(self._plugin, "_emby_max_users", 0) or 0))
        except (TypeError, ValueError):
            return 0

    def group_allow(self) -> bool:
        return bool(getattr(self._plugin, "_emby_group_allow", True))

    def template_user_id(self) -> str:
        return str(getattr(self._plugin, "_emby_template_user_id", "") or "").strip()

    # ---------------------------------------------------------------- Emby 凭据

    def _host_emby(self, refresh: bool = False) -> Dict[str, Any]:
        """从 MoviePilot 宿主读 Emby 地址与 API Key（60 秒缓存，取不到返回 {}）。

        V3：媒体服务器配置表（MediaServerHelper），取第一台启用的 emby；
        V2：settings.EMBY_HOST / EMBY_API_KEY。整个函数不抛异常。
        """
        now = time.time()
        if not refresh and self._creds and now - self._creds_at < _EMBY_CFG_TTL:
            return self._creds
        creds: Dict[str, Any] = {}
        try:  # V3
            from app.application.mediaserver import MediaServerHelper  # noqa: PLC0415

            configs = MediaServerHelper().get_configs() or {}
            items = configs.items() if isinstance(configs, dict) else []
            for name, conf in items:
                if str(getattr(conf, "type", "") or "").lower() != "emby":
                    continue
                if getattr(conf, "enabled", True) is False:
                    continue
                cfg = getattr(conf, "config", None) or {}
                if not isinstance(cfg, dict):
                    continue
                host = cfg.get("host") or cfg.get("url")
                key = cfg.get("apikey") or cfg.get("api_key") or cfg.get("token")
                if host and key:
                    creds = {"url": str(host), "api_key": str(key),
                             "play_host": cfg.get("play_host") or cfg.get("play_url"),
                             "source": f"媒体服务器「{name}」"}
                    break
        except Exception:  # noqa: BLE001 - 宿主版本差异不该让命令挂掉
            creds = {}
        if not creds:
            import importlib  # noqa: PLC0415

            for module_name in ("app.sdk.config", "app.core.config"):
                try:
                    settings = importlib.import_module(module_name).settings
                except Exception:  # noqa: BLE001
                    continue
                host = getattr(settings, "EMBY_HOST", None)
                key = getattr(settings, "EMBY_API_KEY", None)
                if host and key:
                    creds = {"url": str(host), "api_key": str(key),
                             "play_host": getattr(settings, "EMBY_PLAY_HOST", None),
                             "source": "设置 EMBY_HOST / EMBY_API_KEY"}
                    break
        self._creds, self._creds_at = creds, now
        return creds

    def client(self) -> _EmbyClient:
        creds = self._host_emby()
        if not creds.get("url") or not creds.get("api_key"):
            raise _EmbyError(
                "没读到 Emby 地址 / API Key：MoviePilot「设置 → 媒体服务器」里没有启用的 Emby")
        return _EmbyClient(str(creds["url"]), str(creds["api_key"]))

    def login_url(self) -> str:
        """登录地址：配置页填了就用它，否则用宿主的 play_host / 媒体服务器地址。

        宿主读到的常是 `host.docker.internal:8097` 这类容器内地址，成员在微信里
        根本打不开，所以这里给一个显式覆盖项。
        """
        custom = str(getattr(self._plugin, "_emby_login_url", "") or "").strip()
        creds = self._host_emby()
        host = custom or str(creds.get("play_host") or creds.get("url") or "").strip()
        if not host:
            # 没有任何可用地址时返回空串，由调用方提示去设置里填；
            # 这里不写死任何站点地址。
            return ""
        if "://" not in host:
            host = "http://" + host
        return host.rstrip("/")

    def _login_line(self) -> str:
        """回复里那一行登录地址；没配就提示去填，不指向任何固定站点。"""
        url = self.login_url()
        return f"登录地址：{url}" if url else "登录地址：未配置（请在插件设置里填「登录地址」）"

    # ---------------------------------------------------------------- 存储

    def _load(self) -> Dict[str, Any]:
        raw: Any = {}
        try:
            raw = self._plugin.get_data(self.DATA_KEY)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"[EmbySignup] 读绑定表失败：{error!r}")
        if not isinstance(raw, dict):
            raw = {}
        items = raw.get("bindings")
        if not isinstance(items, dict):
            items = {}
        clean: Dict[str, Any] = {}
        for key, rec in items.items():
            if key and isinstance(rec, dict):
                clean[str(key)] = dict(rec)
        try:
            version = int(raw.get("version") or self.DATA_VERSION)
        except (TypeError, ValueError):
            version = self.DATA_VERSION
        return {"version": version, "bindings": clean}

    def _save(self, data: Dict[str, Any]) -> None:
        try:
            self._plugin.save_data(self.DATA_KEY, {
                "version": self.DATA_VERSION,
                "bindings": data.get("bindings") or {},
            })
        except Exception as error:  # noqa: BLE001
            logger.error(f"[EmbySignup] 绑定表写盘失败：{error!r}")

    #: 管理员重置「没绑定任何微信」的账号时，用一个不冲突的键在绑定表里挂临时轮换记录
    STANDALONE_PREFIX = "emby:"

    @staticmethod
    def _is_standalone(rec: Dict[str, Any]) -> bool:
        return bool(rec.get("standalone"))

    @staticmethod
    def _bindings_of(data: Dict[str, Any]) -> Dict[str, Any]:
        """取出（必要时补上）data 里那个 bindings 字典。

        注意：不能写 `data.get("bindings") or {}` —— 空表时 `or {}` 会返回一个新字典，
        往里面加记录再 `_save(data)` 等于白改（这一坑踩过：未绑定号的轮换记录存不进去）。
        """
        bindings = data.get("bindings")
        if not isinstance(bindings, dict):
            bindings = {}
            data["bindings"] = bindings
        return bindings

    @staticmethod
    def _binding_by_username(bindings: Dict[str, Any], username: str,
                             ignore_wxid: str = "") -> Optional[Tuple[str, Dict[str, Any]]]:
        key = str(username or "").casefold()
        for wxid, rec in (bindings or {}).items():
            if wxid == ignore_wxid:
                continue
            if str(rec.get("emby_username", "")).casefold() == key:
                return wxid, rec
        return None

    @staticmethod
    def _binding_by_user_id(bindings: Dict[str, Any], user_id: str,
                            ignore_wxid: str = "") -> Optional[Tuple[str, Dict[str, Any]]]:
        key = str(user_id or "")
        if not key:
            return None
        for wxid, rec in (bindings or {}).items():
            if wxid == ignore_wxid:
                continue
            if str(rec.get("emby_user_id", "")) == key:
                return wxid, rec
        return None

    # ---------------------------------------------------------------- 密码 / 名字

    def generate_password(self, length: Optional[int] = None) -> str:
        """大小写+数字+符号各至少一个，无空格。"""
        size = max(8, min(64, int(length or self.password_len())))
        body = [secrets.choice(string.ascii_lowercase),
                secrets.choice(string.ascii_uppercase),
                secrets.choice(string.digits),
                secrets.choice(_EMBY_PW_SYMBOLS)]
        alphabet = string.ascii_letters + string.digits + _EMBY_PW_SYMBOLS
        body += [secrets.choice(alphabet) for _ in range(size - len(body))]
        secrets.SystemRandom().shuffle(body)
        return "".join(body)

    def validate_name(self, name: str) -> str:
        value = str(name or "").strip()
        if not value:
            raise _CommandError("用户名不能为空。用法：/注册 用户名")
        if not _EMBY_NAME_RE.fullmatch(value):
            raise _CommandError("用户名只能用中文/字母/数字/_/-，2-20 位")
        if value.casefold() in {x.casefold() for x in _EMBY_RESERVED}:
            raise _CommandError(f"「{value}」是保留名，换一个")
        return value

    @staticmethod
    def _fail(exc: Exception) -> "_CommandError":
        status = int(getattr(exc, "status", 0) or 0)
        if not status:
            return _CommandError("Emby 没连上，先找管理员检查媒体服务器配置")
        if status in (401, 403):
            return _CommandError("Emby 拒绝了管理员 API Key，找管理员检查媒体服务器配置")
        return _CommandError(str(getattr(exc, "message", exc)))

    # ---------------------------------------------------------------- 文本发送

    @staticmethod
    def split_text(text: str, limit: int = _EMBY_TEXT_CHUNK) -> List[str]:
        """按行切成每段不超过 limit 的若干条（手机侧不分片，所以这里必须切）。"""
        raw = str(text or "")
        if not raw:
            return []
        if limit <= 0 or len(raw) <= limit:
            return [raw]
        chunks: List[str] = []
        buf = ""
        for line in raw.split("\n"):
            candidate = line if not buf else buf + "\n" + line
            if len(candidate) <= limit:
                buf = candidate
                continue
            if buf:
                chunks.append(buf)
                buf = ""
            while len(line) > limit:
                chunks.append(line[:limit])
                line = line[limit:]
            buf = line
        if buf:
            chunks.append(buf)
        return chunks or [raw]

    def send(self, talker: str, text: str) -> None:
        if not talker or not text:
            return
        for chunk in self.split_text(text):
            try:
                self._plugin.enqueue_for_wechat(talker, chunk)
            except Exception as error:  # noqa: BLE001
                logger.error(f"[EmbySignup] 回消息入队失败（{talker}）：{error!r}")

    # ---------------------------------------------------------------- 命令入口

    @staticmethod
    def parse_command(content: str) -> Optional[Tuple[str, List[str]]]:
        raw = str(content or "").strip().replace("／", "/")
        if not raw.startswith("/"):
            return None
        parts = raw.split()
        if not parts:
            return None
        action = _EMBY_COMMAND_ALIASES.get(parts[0].casefold())
        if not action:
            return None
        return action, parts[1:]

    @staticmethod
    def identity_of(payload: Dict[str, Any]) -> Tuple[str, str, str]:
        """返回 (wxid, talker, nickname)。

        私聊时模块给的 `sender` 是空（它只在群消息里从正文前缀拆出发送者），
        而私聊的 talker 本来就是对方 wxid —— 所以身份键取 `sender or talker`。
        """
        talker = str(payload.get("talker") or "").strip()
        sender = str(payload.get("sender") or "").strip()
        nickname = (str(payload.get("senderGroupName") or "").strip()
                    or str(payload.get("senderName") or "").strip())
        return (sender or talker), talker, nickname

    def handle_command(self, payload: Dict[str, Any], content: str) -> bool:
        """命中 Emby 命令就处理并回消息，返回 True（调用方直接 return，不进 AI）。"""
        parsed = self.parse_command(content)
        if parsed is None:
            return False
        action, args = parsed
        self._last_result = ""
        wxid, talker, nickname = self.identity_of(payload)
        if not wxid:
            return True
        is_group = bool(payload.get("isGroup")) or talker.endswith("@chatroom")
        try:
            is_admin = bool(self._plugin.is_admin_talker(
                talker, str(payload.get("sender") or "")))
        except Exception:  # noqa: BLE001 - 宿主接口变了也别让命令哑掉
            is_admin = False
        try:
            with self._command_lock(wxid):
                texts = self.dispatch(action, args, wxid=wxid, talker=talker,
                                      nickname=nickname, is_admin=is_admin, is_group=is_group)
        except _CommandError as error:
            texts = [str(error)]
            self._last_result = f"{action}: 拒绝（{error}）"
        except _EmbyError as error:
            texts = [self._fail(error).args[0]]
            self._last_result = f"{action}: Emby 失败（{error}）"
        except Exception as error:  # noqa: BLE001
            logger.error(f"[EmbySignup] 命令 {action} 处理异常：{error!r}")
            texts = ["Emby 账号命令出错了，稍后再试；一直这样就把日志里 [EmbySignup] 那段发给管理员。"]
            self._last_result = f"{action}: 异常 {error!r}"
        body = "\n".join(t for t in texts if t)
        if body:
            self.send(talker, body)
        logger.info(f"[EmbySignup] 命令 {action} · {wxid} · {talker} · 结果 {self._last_result or '已回'}")
        return True

    def dispatch(self, action: str, args: List[str], *, wxid: str, talker: str,
                 nickname: str, is_admin: bool, is_group: bool) -> List[str]:
        if action == "menu":
            return [self.menu_text(wxid, is_admin)]
        if action == "register":
            if not args:
                raise _CommandError("用法：/注册 用户名")
            return self.register(args[0], wxid=wxid, talker=talker,
                                 nickname=nickname, is_admin=is_admin, is_group=is_group)
        if action == "reset":
            return self.reset(args[0] if args else "", wxid=wxid, talker=talker,
                              is_admin=is_admin)
        if action == "bind":
            return self.bind(args, wxid=wxid, talker=talker,
                             nickname=nickname, is_admin=is_admin)
        if action == "unbind":
            return self.unbind(args[0] if args else "", wxid=wxid, is_admin=is_admin)
        if action == "info":
            return self.info(wxid)
        if action == "users":
            return self.list_users(is_admin)
        raise _CommandError("不认识的命令，发 /菜单 看全部命令")

    # ---------------------------------------------------------------- 注册 / 重置 / 绑定

    def _save_binding(self, wxid: str, rec: Dict[str, Any]) -> None:
        with self._lock:
            data = self._load()
            data["bindings"][wxid] = dict(rec)
            self._save(data)

    def register(self, username: str, *, wxid: str, talker: str, nickname: str,
                 is_admin: bool, is_group: bool) -> List[str]:
        if is_group and not self.group_allow():
            raise _CommandError(f"群里不办开号，请私聊我发：/注册 用户名")
        name = self.validate_name(username)
        with self._lock:
            data = self._load()
            bindings = self._bindings_of(data)
            mine = bindings.get(wxid)
            other = self._binding_by_username(bindings, name)
        if mine:
            raise _CommandError(f"本微信已绑定 {mine.get('emby_username')}，要换号先 /解绑")
        if other:
            raise _CommandError(f"{name} 已绑定其他微信，找管理员处理")

        client = self.client()
        users = client.users()
        if any(str(u.get("Name", "")).casefold() == name.casefold() for u in users):
            raise _CommandError(f"用户 {name} 已存在。要改密码用：/重置密码 {name}")
        limit = self.max_users()
        if limit and len(users) >= limit:
            raise _CommandError(f"Emby 用户数已到上限 {limit}，先找管理员处理")

        created = client.create_user(name)
        user_id = str(created.get("Id") or "")
        if not user_id:
            raise _CommandError("Emby 建号没返回用户 Id，这次没建成")

        try:
            policy = self._policy_for(client, created, user_id)
        except _CommandError:
            # 取模板权限失败：账号已经建出来了，先删掉，别留半成品
            self._safe_delete(client, user_id, name)
            raise
        try:
            client.update_policy(user_id, policy)
        except _EmbyError as error:
            # 权限没写进去也要能登录，记日志继续（后面登录验证会兜底）
            logger.warning(f"[EmbySignup] {name} 写权限失败：{error}")

        password = self.generate_password()
        try:
            client.set_password(user_id, password)
        except _EmbyError as error:
            self._safe_delete(client, user_id, name)
            raise _CommandError(
                f"给 {name} 设密码失败，已回滚删号。找管理员检查 Emby 配置") from error

        try:
            client.authenticate(name, password)
        except _EmbyError as error:
            status = int(getattr(error, "status", 0) or 0)
            if status in (401, 400):
                self._safe_delete(client, user_id, name)
                raise _CommandError(
                    f"{name} 建好了但登录验证没通过，已回滚删号；把日志里 [EmbySignup] 那段发给管理员"
                ) from error
            logger.warning(f"[EmbySignup] {name} 登录验证异常（不删号）：{error}")

        now = time.time()
        minutes = self.rotate_minutes()
        rec = {
            "wxid": wxid,
            "nickname": nickname or "",
            "talker": talker or wxid,
            "emby_username": name,
            "emby_user_id": user_id,
            "bound_at": int(now),
            "bound_by": "self" if not is_admin else f"admin:{wxid}",
            "issued_password": password if minutes > 0 else "",
            "issued_at": int(now) if minutes > 0 else 0,
            "rotate_at": int(now + minutes * 60) if minutes > 0 else 0,
            "rotate_state": "pending" if minutes > 0 else "off",
            "fail_count": 0,
        }
        self._save_binding(wxid, rec)
        self._last_result = f"注册 {name}（{user_id}）"

        lines = ["✅ 账号已开通（已绑定本微信）",
                 f"用户名：{name}",
                 f"密码：{password}",
                 self._login_line()]
        if minutes > 0:
            lines.append("⏱ " + self._deadline_label(rec["rotate_at"]))
        else:
            lines.append("密码长期有效，建议登录后自己改一次。")
        return ["\n".join(lines)]

    def _policy_for(self, client: _EmbyClient, created: Dict[str, Any],
                    user_id: str) -> Dict[str, Any]:
        """新号权限底稿：模板用户 > Emby 新号默认 Policy；再去掉登录态字段。"""
        base: Dict[str, Any] = {}
        template_id = self.template_user_id()
        if template_id:
            try:
                base = dict(client.user(template_id).get("Policy") or {})
            except _EmbyError as error:
                raise _CommandError(f"权限模板用户 {template_id} 取不到权限：{error}") from error
        if not base:
            base = dict(created.get("Policy") or {})
        if not base:
            try:
                base = dict(client.user(user_id).get("Policy") or {})
            except _EmbyError:
                base = {}
        for field in self.POLICY_DROP:
            base.pop(field, None)
        base["IsAdministrator"] = False
        base["IsDisabled"] = False
        return base

    @staticmethod
    def _safe_delete(client: _EmbyClient, user_id: str, name: str) -> None:
        try:
            client.delete_user(user_id)
            logger.info(f"[EmbySignup] 已回滚删号：{name}（{user_id}）")
        except _EmbyError as error:
            logger.error(f"[EmbySignup] 回滚删号失败：{name}（{user_id}）：{error}")

    def _user_id_of(self, client: _EmbyClient, rec: Dict[str, Any]) -> str:
        user_id = str(rec.get("emby_user_id") or "")
        if user_id:
            return user_id
        user = client.find_user(str(rec.get("emby_username") or ""))
        return str((user or {}).get("Id") or "")

    def reset(self, username: str, *, wxid: str, talker: str, is_admin: bool) -> List[str]:
        target = str(username or "").strip()
        with self._lock:
            data = self._load()
            bindings = self._bindings_of(data)
            mine = bindings.get(wxid)
        if not target:
            if not mine:
                raise _CommandError("你还没绑定 Emby 账号。先 /绑定 用户名，或 /注册 用户名")
            target = str(mine.get("emby_username") or "")
        elif not is_admin:
            if not mine or str(mine.get("emby_username", "")).casefold() != target.casefold():
                raise _CommandError("只能重置自己绑定的账号")

        client = self.client()
        user = client.find_user(target)
        if not user:
            raise _CommandError(f"Emby 里没有 {target} 这个账号")
        if (user.get("Policy") or {}).get("IsAdministrator"):
            raise _CommandError("管理员账号不支持重置")
        user_id = str(user.get("Id") or "")
        if not user_id:
            raise _CommandError(f"Emby 里没有 {target} 这个账号")

        password = self.generate_password()
        try:
            client.set_password(user_id, password)
        except _EmbyError as error:
            raise self._fail(error) from error
        self._last_result = f"重置 {target}（{user_id}）"

        # 这个号绑在谁身上：轮换按那条绑定的会话发提示。
        # 没绑定的号（老账号、管理员代改）也要轮换 —— 否则密码永久有效，
        # 「一次性」就名不副实；给它挂一条 standalone 记录，提示发回请求者的会话。
        now = time.time()
        minutes = self.rotate_minutes()
        owner_talker = ""
        owner_wxid = ""
        standalone = False
        with self._lock:
            data = self._load()
            bindings = self._bindings_of(data)
            found = self._binding_by_user_id(bindings, user_id)
            if not found:
                found = self._binding_by_username(bindings, str(user.get("Name") or target))
            if found:
                owner_wxid, rec = found
                standalone = self._is_standalone(rec)
                if minutes > 0:
                    rec["issued_password"] = password
                    rec["issued_at"] = int(now)
                    rec["rotate_at"] = int(now + minutes * 60)
                    rec["rotate_state"] = "pending"
                    rec["fail_count"] = 0
                rec["emby_user_id"] = user_id
                rec["emby_username"] = str(user.get("Name") or target)
                if not rec.get("talker"):
                    rec["talker"] = owner_wxid
                self._save(data)
                owner_talker = str(rec.get("talker") or owner_wxid)
            elif minutes > 0:
                key = f"{self.STANDALONE_PREFIX}{user_id}"
                bindings[key] = {
                    "wxid": "", "nickname": "", "talker": talker,
                    "emby_username": str(user.get("Name") or target),
                    "emby_user_id": user_id,
                    "bound_at": 0, "bound_by": f"reset:{wxid}",
                    "issued_password": password, "issued_at": int(now),
                    "rotate_at": int(now + minutes * 60),
                    "rotate_state": "pending", "fail_count": 0,
                    "standalone": True,
                }
                self._save(data)
                owner_talker = talker
                standalone = True

        lines = [f"🔑 密码已重置（{target}）",
                 f"新密码：{password}",
                 self._login_line()]
        if minutes > 0:
            lines.append("⏱ " + self._deadline_label(now + minutes * 60))

        # 管理员替别人重置：密码只发到那个号绑定的会话，请求者只收到一句「已发过去」
        if (not standalone and owner_talker and owner_wxid
                and owner_wxid != wxid and owner_talker != talker):
            self.send(owner_talker, "\n".join(lines))
            return [f"🔑 已重置 {target}，新密码已发到它的绑定会话（{owner_talker}）。"]
        return ["\n".join(lines)]

    def bind(self, args: List[str], *, wxid: str, talker: str,
             nickname: str, is_admin: bool) -> List[str]:
        if not args:
            raise _CommandError("用法：/绑定 用户名（管理员可 /绑定 用户名 wxid）")
        username = str(args[0]).strip()
        target_wxid, target_talker = wxid, talker
        if len(args) >= 2:
            if not is_admin:
                raise _CommandError("只有管理员能替别人绑定")
            given = str(args[1]).strip()
            if not _RE_WECHAT_TALKER.match(given):
                raise _CommandError(f"「{given}」不像一个 wxid / 群 id")
            target_wxid, target_talker = given, given

        with self._lock:
            data = self._load()
            bindings = self._bindings_of(data)
            mine = bindings.get(target_wxid)
        if mine:
            raise _CommandError(f"本微信已绑定 {mine.get('emby_username')}，要换号先 /解绑")

        client = self.client()
        user = client.find_user(username)
        if not user:
            raise _CommandError(f"Emby 里没有 {username} 这个账号")
        user_id = str(user.get("Id") or "")
        user_name = str(user.get("Name") or username)
        if not user_id:
            raise _CommandError(f"Emby 里没有 {username} 这个账号")

        with self._lock:
            data = self._load()
            bindings = self._bindings_of(data)
            other = (self._binding_by_user_id(bindings, user_id)
                     or self._binding_by_username(bindings, user_name))
            if other and not self._is_standalone(other[1]) and other[0] != target_wxid:
                raise _CommandError(f"{user_name} 已绑定其他微信，找管理员处理")
            for key in [k for k, item in bindings.items()
                        if self._is_standalone(item)
                        and str(item.get("emby_user_id") or "") == user_id]:
                bindings.pop(key, None)
            rec = {
                "wxid": target_wxid,
                "nickname": nickname or "",
                "talker": target_talker or target_wxid,
                "emby_username": user_name,
                "emby_user_id": user_id,
                "bound_at": int(time.time()),
                "bound_by": "self" if target_wxid == wxid else f"admin:{wxid}",
                "issued_password": "",
                "issued_at": 0,
                "rotate_at": 0,
                "rotate_state": "off",
                "fail_count": 0,
            }
            bindings[target_wxid] = rec
            self._save({"version": self.DATA_VERSION, "bindings": bindings})
        self._last_result = f"绑定 {user_name} → {target_wxid}"
        if target_wxid == wxid:
            return [f"✅ 已绑定：{user_name}"]
        return [f"✅ 已绑定：{user_name} → {target_wxid}"]

    def unbind(self, target: str, *, wxid: str, is_admin: bool) -> List[str]:
        # 解绑一律走管理员：账号和微信脱钩属于「收拾烂摊子」的操作，普通成员不给入口
        if not is_admin:
            raise _CommandError("解绑只能由管理员操作，找管理员帮你解绑")
        target_wxid = str(target or "").strip() or wxid
        if target_wxid != wxid and not _RE_WECHAT_TALKER.match(target_wxid):
            raise _CommandError(f"「{target_wxid}」不像一个 wxid / 群 id")
        with self._lock:
            data = self._load()
            bindings = self._bindings_of(data)
            rec = bindings.get(target_wxid)
            if not rec:
                raise _CommandError("这个微信还没绑定 Emby 账号" if target_wxid == wxid
                                    else f"没找到 {target_wxid} 的绑定")
            bindings.pop(target_wxid, None)
            self._save({"version": self.DATA_VERSION, "bindings": bindings})
        name = str(rec.get("emby_username") or "?")
        self._last_result = f"解绑 {name} ← {target_wxid}"
        return [f"✅ 已解绑：{name}"]

    # ---------------------------------------------------------------- 查询

    @staticmethod
    def _deadline_label(at: float) -> str:
        """`密码待改（03:12 到期）` —— 回复和状态页共用同一句。"""
        return f"密码待改（{time.strftime('%H:%M', time.localtime(at))} 到期）"

    def _state_text(self, rec: Dict[str, Any]) -> str:
        state = str(rec.get("rotate_state") or "")
        try:
            at = float(rec.get("rotate_at") or 0)
        except (TypeError, ValueError):
            at = 0.0
        if state == "pending" and at:
            if at <= time.time():
                return "密码待改（即将自动重置）"
            return self._deadline_label(at)
        if state == "processing":
            return "密码待改（正在处理）"
        if state == "rotated":
            return "密码已自动重置，发 /重置密码 拿新的"
        if state == "failed":
            return "密码待改（上次轮换失败，发 /重置密码 重来）"
        return "正常"

    def info(self, wxid: str) -> List[str]:
        rec = (self._load().get("bindings") or {}).get(wxid)
        if not rec:
            return ["📗 你还没绑定 Emby 账号。\n"
                    "发 /注册 用户名 开个新号，或 /绑定 用户名 绑定已有的。"]
        return ["\n".join([f"📗 你绑定的是：{rec.get('emby_username') or '?'}",
                            f"状态：{self._state_text(rec)}"])]

    @staticmethod
    def _last_activity_text(user: Optional[Dict[str, Any]]) -> str:
        """Emby 用户距今时间：1秒钟前 / 1分钟前 / 1小时前 / 2天前 / 9个月前。"""
        if not isinstance(user, dict):
            return "—"
        raw = user.get("LastActivityDate") or user.get("LastLoginDate") or user.get("lastActivityDate") or user.get("lastLoginDate")
        if not raw:
            return "—"
        text = str(raw).strip()
        try:
            import datetime as _dt
            parsed = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.astimezone()
            now = _dt.datetime.now(parsed.tzinfo)
            seconds = int((now - parsed).total_seconds())
            if seconds < 0:
                return "刚刚"
            if seconds < 1:
                return "刚刚"
            if seconds < 60:
                return f"{max(1, seconds)}秒钟前"
            minutes = seconds // 60
            if minutes < 60:
                return f"{minutes}分钟前"
            hours = minutes // 60
            if hours < 24:
                return f"{hours}小时前"
            days = hours // 24
            if days < 30:
                return f"{days}天前"
            if days < 365:
                return f"{days // 30}个月前"
            return f"{days // 365}年前"
        except Exception:
            return text[:10] if len(text) >= 10 else text

    def list_users(self, is_admin: bool) -> List[str]:
        if not is_admin:
            raise _CommandError("这个命令只有管理员能用")
        client = self.client()
        users = client.users()
        bindings = (self._load().get("bindings") or {})
        by_id = {str(u.get("Id")): u for u in users if u.get("Id")}
        bound_rows: List[Tuple[str, str]] = []
        used_ids = set()
        for wxid, rec in bindings.items():
            if self._is_standalone(rec):
                # 管理员代重置挂的临时轮换记录：账号本身没绑定任何微信，归到「未绑定」
                continue
            user = by_id.get(str(rec.get("emby_user_id") or ""))
            if user is None:
                name_wanted = str(rec.get("emby_username") or "").casefold()
                for candidate in users:
                    if str(candidate.get("Name", "")).casefold() == name_wanted:
                        user = candidate
                        break
            name = str((user or {}).get("Name") or rec.get("emby_username") or "?")
            marks: List[str] = []
            if user is None:
                marks.append("⚠ 账号已不存在，管理员可 /解绑 " + wxid)
            else:
                used_ids.add(str(user.get("Id") or ""))
                policy = user.get("Policy") or {}
                if policy.get("IsAdministrator"):
                    marks.append("管理员")
                if policy.get("IsDisabled"):
                    marks.append("已禁用")
                marks.append(self._state_text(rec))
            nick = str(rec.get("nickname") or "").strip()
            nick_text = f" 昵称「{nick}」" if nick else ""
            activity = self._last_activity_text(user)
            display_name = f"{name}（{activity}）"
            bound_rows.append((name.casefold(), f"{display_name} · {wxid}{nick_text} · " + " · ".join(marks)))
        free_rows: List[Tuple[str, str]] = []
        for user in users:
            user_id = str(user.get("Id") or "")
            if user_id and user_id in used_ids:
                continue
            name = str(user.get("Name") or "?")
            activity = self._last_activity_text(user)
            free_rows.append((name.casefold(), f"{name}（{activity}）"))
        bound_rows.sort(key=lambda item: item[0])
        free_rows.sort(key=lambda item: item[0])

        lines = [f"👥 Emby 用户 {len(users)}｜已绑定 {len(bound_rows)}｜未绑定 {len(free_rows)}", ""]
        lines.append("已绑定")
        if not bound_rows:
            lines.append("（无）")
        for index, (_, text) in enumerate(bound_rows, 1):
            lines.append(f"{index}. {text}")
        lines += ["", "未绑定"]
        if not free_rows:
            lines.append("（无）")
        for index, (_, text) in enumerate(free_rows, len(bound_rows) + 1):
            lines.append(f"{index}. {text}")
        return ["\n".join(lines)]

    def menu_text(self, wxid: str, is_admin: bool) -> str:
        plugin = getattr(self, "_plugin", None)
        if plugin is not None and hasattr(plugin, "menu_text"):
            return plugin.menu_text(wxid, is_admin)
        return "\n".join([
            "📋 主菜单", "",
            "Emby 账号命令", "  /注册", "  /绑定", "  /解绑", "  /我的账号", "  /用户列表",
            "", "扩展功能", "  /农场       QQ 农场子菜单", "  /斗鱼       斗鱼菜单",
        ])

    def page_lines(self) -> List[str]:
        """状态页用：一行一条，不做表格（VTable 会把整页渲染成空白）。"""
        if not self.enabled():
            return ["Emby 账号命令：关"]
        bindings = (self._load().get("bindings") or {})
        lines = [f"Emby 账号命令：开（窗口 {self.rotate_minutes()} 分钟，已绑定 {len(bindings)} 个）"]
        if not bindings:
            lines.append("（暂无绑定）")
        for index, (wxid, rec) in enumerate(bindings.items()):
            if index >= _EMBY_PAGE_MAX_ROWS:
                lines.append(f"…另有 {len(bindings) - _EMBY_PAGE_MAX_ROWS} 条，发 /用户列表 看全部")
                break
            who = "未绑定（管理员代重置）" if self._is_standalone(rec) else wxid
            lines.append(f"· {rec.get('emby_username') or '?'} · {who} · {self._state_text(rec)}")
        if self._last_tick:
            lines.append(f"上次轮换扫描：{time.strftime('%H:%M:%S', time.localtime(self._last_tick))}")
        if self._last_result:
            lines.append(f"最近一次命令：{self._last_result}")
        return lines

    # ---------------------------------------------------------------- 轮换线程

    def start(self) -> None:
        """起轮换线程。插件每次 reload 都会走这里：先停旧线程，避免叠加。"""
        self.stop()
        self._recover_stale()
        if not self.enabled() or self.rotate_minutes() <= 0:
            logger.info("[EmbySignup] 轮换未启用（命令开关关着，或窗口分钟数为 0）")
            return
        self._stop = threading.Event()
        self._generation += 1
        generation = self._generation
        self._thread = threading.Thread(target=self._loop, args=(generation,),
                                        name="emby-rotate", daemon=True)
        self._thread.start()
        logger.info(f"[EmbySignup] 轮换线程已启动：每 {_EMBY_ROTATE_TICK} 秒扫一次，"
                    f"窗口 {self.rotate_minutes()} 分钟")

    def _recover_stale(self) -> None:
        """上次进程在轮换中途被杀：processing 是中间态，重启后放回 pending 重试。

        不这么做的话，那条记录会永远停在 processing，密码就再也不会被轮换了。
        """
        with self._lock:
            data = self._load()
            bindings = self._bindings_of(data)
            stale = [wxid for wxid, rec in bindings.items()
                     if str(rec.get("rotate_state") or "") == "processing"]
            if not stale:
                return
            for wxid in stale:
                bindings[wxid]["rotate_state"] = "pending"
            self._save(data)
        logger.warning(f"[EmbySignup] 重启后发现 {len(stale)} 条轮换停在 processing，已放回 pending")

    def stop(self) -> None:
        """停轮换线程：置旗 + 换代号，旧线程醒来就自己退出。"""
        self._generation += 1
        event = getattr(self, "_stop", None)
        if event is not None:
            try:
                event.set()
            except Exception:  # noqa: BLE001
                pass
        self._thread = None

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self, generation: int) -> None:
        event = self._stop
        while not event.wait(_EMBY_ROTATE_TICK):
            if generation != self._generation or not self.enabled():
                return
            try:
                self.rotate_tick()
            except Exception as error:  # noqa: BLE001 - 一次扫描失败不能把线程搞死
                logger.error(f"[EmbySignup] 轮换扫描异常：{error!r}")

    def rotate_tick(self, now: Optional[float] = None) -> int:
        """扫一次到期项，返回处理条数。"""
        minutes = self.rotate_minutes()
        if minutes <= 0:
            return 0
        now = float(now or time.time())
        self._last_tick = now
        due: List[str] = []
        for wxid, rec in (self._load().get("bindings") or {}).items():
            if str(rec.get("rotate_state") or "") != "pending":
                continue
            try:
                at = float(rec.get("rotate_at") or 0)
            except (TypeError, ValueError):
                at = 0.0
            if at and now >= at:
                due.append(wxid)
        handled = 0
        for wxid in due:
            try:
                self._rotate_one(wxid)
                handled += 1
            except Exception as error:  # noqa: BLE001
                logger.error(f"[EmbySignup] 轮换 {wxid} 异常：{error!r}")
        return handled

    def _rotate_one(self, wxid: str) -> None:
        with self._lock:
            data = self._load()
            rec = (data.get("bindings") or {}).get(wxid)
            if not rec or str(rec.get("rotate_state") or "") != "pending":
                return
            rec["rotate_state"] = "processing"
            self._save(data)
            rec = dict(rec)

        username = str(rec.get("emby_username") or "")
        issued = str(rec.get("issued_password") or "")
        talker = str(rec.get("talker") or wxid)
        if not username or not issued:
            self._finish(wxid, "skipped", "没有暂存密码")
            return
        try:
            client = self.client()
        except _EmbyError as error:
            self._retry(wxid, str(error))
            return

        # 判据：Emby 没有「密码最后修改时间」，旧密码还登得上就是没改
        try:
            client.authenticate(username, issued)
        except _EmbyError as error:
            status = int(getattr(error, "status", 0) or 0)
            if status == 401:
                self._finish(wxid, "skipped", "用户已改密码")
            elif status in (400, 403, 404):
                self._finish(wxid, "skipped", f"试登录被拒（HTTP {status}），按已改处理")
            else:
                self._retry(wxid, str(error))
            return

        user_id = self._user_id_of(client, rec)
        if not user_id:
            self._retry(wxid, "找不到 Emby 用户 Id")
            return
        new_password = self.generate_password()
        try:
            client.set_password(user_id, new_password)
        except _EmbyError as error:
            self._retry(wxid, str(error))
            return

        self._finish(wxid, "rotated", "已自动重置")
        self._last_result = f"轮换 {username}"
        if self._is_standalone(rec):
            ask = f"/重置密码 {username}"
        else:
            ask = "/重置密码"
        self.send(talker, f"⏱ {username} 的密码 {self.rotate_minutes()} 分钟未修改，已自动重置。\n"
                          f"要新密码请发：{ask}")

    def _retry(self, wxid: str, reason: str) -> None:
        with self._lock:
            data = self._load()
            rec = (data.get("bindings") or {}).get(wxid)
            if not rec:
                return
            try:
                fails = int(rec.get("fail_count") or 0) + 1
            except (TypeError, ValueError):
                fails = 1
            rec["fail_count"] = fails
            if fails >= _EMBY_ROTATE_MAX_FAIL:
                # failed 是终态：暂存密码按「处理完立即清空」一起清掉
                rec["rotate_state"] = "failed"
                rec["issued_password"] = ""
                rec["issued_at"] = 0
                rec["rotate_at"] = 0
                self._save(data)
                logger.error(f"[EmbySignup] 轮换 {wxid}/{rec.get('emby_username')} "
                             f"连续失败 {fails} 次，标 failed：{reason}")
                return
            rec["rotate_state"] = "pending"
            self._save(data)
        logger.warning(f"[EmbySignup] 轮换 {wxid} 失败第 {fails} 次，下轮重试：{reason}")

    def _finish(self, wxid: str, state: str, note: str) -> None:
        with self._lock:
            data = self._load()
            rec = (data.get("bindings") or {}).get(wxid)
            if not rec:
                return
            rec["rotate_state"] = state
            if state in ("rotated", "skipped", "failed"):
                rec["issued_password"] = ""
                rec["issued_at"] = 0
                rec["rotate_at"] = 0
                rec["fail_count"] = 0
            self._save(data)
            username = str(rec.get("emby_username") or "?")
        logger.info(f"[EmbySignup] 轮换 {wxid}/{username} → {state}（{note}）")


class WxMovieBot(_PluginBase):
    """微信 ↔ MoviePilot 的桥。"""

    # ---- 元数据 ----
    plugin_name = "微信影视助手"
    plugin_desc = "把微信桥接成 MoviePilot 的正式消息渠道：原生媒体/种子列表、命令、通知、AI 优先对话、Emby 开号与一次性密码。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "3.23.95"
    plugin_author = "YG"
    author_url = "https://github.com/LV-2-33"
    plugin_config_prefix = "wxmoviebot_"
    plugin_order = 20
    auth_level = 1

    # ---- 运行时 ----
    _enabled: bool = False
    _mp_commands: List[str] = []
    # AI
    _ai_first: bool = True
    _ai_timeout: int = 45
    _ai_history: int = 6
    _session_nonce: int = 0
    _ai_shared_session: bool = True
    # 宿主 Agent 会话版本：+1 就换一个 session，用来甩掉被污染/太长的旧记忆
    # 排查用：把发给宿主 AI 的完整请求体打进日志（默认关，含聊天内容）
    _ai_log_payload: bool = False
    _ai_token: str = ""
    # 微信桥
    _bridge: Dict[str, Any] = {}
    # 所有桥状态读改写都走这把可重入锁（inbox 线程 / 事件线程 / 长轮询并发）
    _bridge_lock: Any = None
    _cmd_seq: int = 0
    _dropped_cmds: int = 0
    _dedupe: Dict[Any, float] = {}
    _notice_seen: Dict[Any, float] = {}
    _notice_dedupe: float = _NOTICE_DEDUPE_SECONDS
    _inbox_sem: Any = None
    _recent_replies: Dict[str, List[Any]] = {}
    #: 每个会话最近的聊天片段（给 AI 提供「刚才谁说了什么」）
    _mirror_guard: bool = True
    # 每会话轮次：seq 用于判断「回答是否已经过期」，lock 保证同一会话按顺序处理
    _turn_seq: Dict[str, int] = {}
    _turn_locks: Dict[str, Any] = {}
    _pending_payloads: Dict[str, Dict[str, Any]] = {}
    _order_guard: bool = True
    # 群聊：smart / at / all；@ 名字；冷却秒数（防刷屏）
    _group_cooldown: int = 8
    _last_group_reply: Dict[str, float] = {}
    #: 群 id -> 群名称缓存（来自模块 roomName；查过一次后复用）
    _room_names: Dict[str, str] = {}
    # 进度提示：AI 迟迟不回时，按间隔反复告诉用户「还在查」，避免以为死了
    _progress_on_tool: bool = True    # 真实工具进度行一出现就发（不等兜底）
    _last_incoming: Dict[str, Any] = {}
    _seen_inbound: Dict[str, float] = {}
    _api_workers: int = 1
    _plugin_config: Dict[str, Any] = {}
    _channel_secret: str = ""
    # 分享口令解析（群/私聊收到抖音、B站分享 → 回标题 + 发视频）
    _share_parse: bool = True
    _share_parse_groups: List[str] = []
    _share_parse_cover: bool = False
    _share_quote: bool = True
    _share_seen: Dict[Any, float] = {}
    #: 视频/语音发送结果（media_report 回来时按命令 id 记一条，发送线程据此决定何时发文字）
    _media_reports: Dict[str, Dict[str, Any]] = {}
    # 通知落点
    _notify_enabled: bool = False
    _notify_talkers: List[str] = ["filehelper"]
    _notify_talkers_exclude: bool = False
    _admin_talkers_exclude: bool = False
    _ignore_wxids_exclude: bool = False
    _share_parse_groups_exclude: bool = False
    _bridge_whitelist: str = ""
    _bridge_whitelist_exclude: bool = False
    _qqfarm_group_exclude: bool = False
    _douyu_command_targets_exclude: bool = False
    _leishen_command_targets_exclude: bool = False
    # 允许推到微信的通知类型（枚举名，空 = 全部）
    _notify_types: List[str] = []
    # 管理员专属：走单独 AI 通道（"" = 与普通相同；openai / web）
    _admin_ai_channel: str = ""
    # 管理员单独通知：开关 / 类型（空=全部）/ 落点（空=管理员会话）
    _admin_notify_enabled: bool = False
    _admin_notify_types: List[str] = []
    # 最近一次入站引用（「引用的消息转发到别的群」用）
    _last_quote: Dict[str, Dict[str, Any]] = {}
    # 收到的文件（管理员发文件 → 回执「收到《名》文件」→ 用户引用回执下发转发任务）
    _received_files: Dict[str, Dict[str, Any]] = {}
    _file_receipt_reply: bool = True
    _active_quoted_file: Dict[str, str] = {}
    _active_quoted_file_xml: Dict[str, str] = {}
    _active_quoted_msg_xml: Dict[str, str] = {}
    _active_quote_xml: Dict[str, str] = {}
    # 语音转码：临时文件 → HTTP 提供给手机模块下载
    _voice_files: Dict[str, Dict[str, Any]] = {}
    _bridge_public_base: str = ""
    _ffmpeg_encoders: str = ""
    # 通知里是否去掉链接（入库/下载通知常带 ?#/history 这种详情页，微信里没用）
    _notify_strip_link: bool = True
    # 通知里的配图（海报）是否一起发到微信
    _notify_images: bool = True
    # 入站忽略清单（模块全转发，这里决定服务器忽略哪些）
    _ingress_skip: List[str] = list(_INGRESS_DEFAULT)
    _ingress_skips: Dict[str, int] = {}
    # 长轮询统计（状态页 / 排查用）
    _poll_count: int = 0
    _poll_last_at: int = 0
    _poll_last_since: int = 0
    # 模块实例
    _module: Optional[WxBridgeModule] = None
    _module_id: str = ""
    _manager: Any = None
    _parser_hits: int = 0
    _self_test: str = ""
    _ai_error: str = ""
    _ai_last_elapsed: float = 0.0
    _ai_last_text: str = ""
    _ai_last_chars: int = 0
    # 是否用 MoviePilot 的服务端会话（payload.user / x-session-id）。
    # 关掉就退回「每轮自己拼历史 messages」，上下文能力弱很多。
    _ai_server_session: bool = True
    _ai_refusal_mode: str = "two_stage"
    _ai_session_max_turns: int = 20
    _session_rot: Dict[str, int] = {}
    _session_turns: Dict[str, int] = {}
    _session_lock: Any = None
    #: 以哪个身份跑 Agent（MP 的 OpenAI 兼容层把 payload.user 同时当 session_key 和 username）
    _ai_agent_identity: str = ""
    _ai_agent_identity_mode: str = "prefix"   # prefix=身份:会话（隔离）；exact=只用身份（会话合并）
    #: openai = /openai/v1/chat/completions（系统级，权限不跟账号）；web = 网页 Agent 流（JWT，权限按账号）
    _ai_channel: str = "openai"
    _ai_web_user: str = ""
    _ai_web_password: str = ""
    _web_token: str = ""
    _web_token_exp: float = 0.0
    _ai_stop_reason: str = ""
    _ai_idle_timeout: float = _AI_IDLE_TIMEOUT
    _ai_first_byte_timeout: float = _AI_FIRST_BYTE_TIMEOUT
    _ai_tool_events: List[str] = []
    _progress_tool_to_wechat: bool = True
    _progress_tool_gap: float = _TOOL_PROGRESS_GAP_DEFAULT
    _ai_progress_ctx: Dict[str, Any] = {}
    _ai_progress_lock: Any = None
    _hooks_ok: bool = False
    # Emby 账号命令（注册 / 重置 / 绑定 / 一次性密码轮换）
    _emby_enabled: bool = True
    _emby_template_user_id: str = ""
    _emby_password_len: int = _EMBY_PW_DEFAULT
    _emby_max_users: int = 0
    _emby_rotate_minutes: int = 5
    _emby_group_allow: bool = True
    _emby_login_url: str = ""
    _emby: Optional[EmbySignup] = None
    # 斗鱼（简洁交互 / 扫码自动绑定 / 账号过期提醒）
    _douyu_enabled: bool = False
    _douyu_url: str = "http://192.168.10.2:51417"
    _douyu_integration_token: str = ""
    _douyu_command_targets: str = ""
    _douyu: Optional[Any] = None
    # 雷神加速器（账号绑定 / 备注 / 状态 / 暂停恢复）
    _leishen_enabled: bool = False
    _leishen_url: str = "http://192.168.10.2:19089"
    _leishen_integration_token: str = ""
    _leishen_command_targets: str = ""
    _leishen: Optional[Any] = None

    # ------------------------------------------------------------------ 生命周期

    def init_plugin(self, config: dict | None = None) -> None:
        self._plugin_config = dict(config or {})
        cfg = self._plugin_config
        try:
            self._bridge_public_base = str(
                self.get_data("bridge_public_base")
                or getattr(self, "_bridge_public_base", "") or "").rstrip("/")
            self._self_wxid = str(self.get_data("self_wxid") or getattr(self, "_self_wxid", "") or "")
            _gn = self.get_data("group_nicks")
            self._group_nicks = dict(_gn) if isinstance(_gn, dict) else {}
            if not self.get_data("chat_media_cache_v2"):
                self.save_data("chat_media_cache", {})
                self._chat_media_cache = {}
                self.save_data("chat_media_cache_v2", 1)
            if not self.get_data("chat_media_cache_v3"):
                self.save_data("chat_media_cache", {})
                self._chat_media_cache = {}
                self.save_data("chat_media_cache_v3", 1)
            if not self.get_data("chat_media_cache_v4"):
                self.save_data("chat_media_cache", {})
                self._chat_media_cache = {}
                self.save_data("chat_media_cache_v4", 1)
            if not self.get_data("chat_media_cache_v5"):
                self.save_data("chat_media_cache", {})
                self._chat_media_cache = {}
                self.save_data("chat_media_cache_v5", 1)
            if not self.get_data("chat_media_cache_v6"):
                self.save_data("chat_media_cache", {})
                self._chat_media_cache = {}
                self.save_data("chat_media_cache_v6", 1)
            if not self.get_data("chat_media_cache_v7"):
                self.save_data("chat_media_cache", {})
                self._chat_media_cache = {}
                self.save_data("chat_media_cache_v7", 1)
            if not self.get_data("chat_media_cache_v8"):
                self.save_data("chat_media_cache", {})
                self._chat_media_cache = {}
                self.save_data("chat_media_cache_v8", 1)
            if not self.get_data("chat_media_cache_v9"):
                self.save_data("chat_media_cache", {})
                self._chat_media_cache = {}
                self.save_data("chat_media_cache_v9", 1)
        except Exception:  # noqa: BLE001
            pass

        self._enabled = self._as_bool(cfg.get("enabled"), False)
        # AI
        self._ai_first = self._as_bool(cfg.get("ai_first"), True)
        try:
            self._ai_timeout = max(5, min(600, int(cfg.get("ai_timeout") or 90)))
        except (TypeError, ValueError):
            self._ai_timeout = 90
        try:
            self._ai_history = max(0, min(50, int(cfg.get("ai_history") or 6)))
            self._session_nonce = max(0, int(self.get_data("session_nonce") or 0))
            self._ai_shared_session = self._as_bool(cfg.get("ai_shared_session"), True)
        except (TypeError, ValueError):
            self._ai_history = 6
        self._ai_log_payload = self._as_bool(cfg.get("ai_log_payload"), False)
        self._ai_token = str(cfg.get("ai_token") or "").strip()
        self._ai_server_session = self._as_bool(cfg.get("ai_server_session"), True)
        # 通知落点
        self._notify_enabled = self._as_bool(cfg.get("notify_enabled"), False)
        raw_targets = self._as_types(cfg.get("notify_talker") or "filehelper")
        valid_targets = [t for t in raw_targets if _RE_WECHAT_TALKER.match(t)]
        if raw_targets and len(valid_targets) != len(raw_targets):
            logger.warning(
                f"{self.plugin_name} 系统通知会话里有不合法项，已忽略："
                f"{[t for t in raw_targets if t not in valid_targets]}"
            )
        self._notify_talkers = valid_targets if valid_targets else (
            ["filehelper"] if not raw_targets else []
        )
        self._notify_talkers_exclude = self._as_bool(cfg.get("notify_talker_exclude"), False)
        self._notify_types = self._as_types(cfg.get("notify_types"))
        # 管理员专属 AI 通道 / 管理员单独通知
        _aac = str(cfg.get("admin_ai_channel") or "").strip().lower()
        self._admin_ai_channel = _aac if _aac in ("openai", "web") else ""
        self._admin_notify_enabled = self._as_bool(cfg.get("admin_notify_enabled"), False)
        self._admin_notify_types = self._as_types(cfg.get("admin_notify_types"))
        # 模块白名单（兼容字段）；排除模式由服务端反转 unlisted 标志
        self._bridge_whitelist = str(cfg.get("bridge_whitelist") or "").strip()
        self._bridge_whitelist_exclude = self._as_bool(
            cfg.get("bridge_whitelist_exclude"), False)
        # 分享口令解析：抖音 / B站 分享链接 → 标题 + 视频
        self._room_names = {}
        self._share_parse = self._as_bool(cfg.get("share_parse"), True)
        self._share_parse_cover = self._as_bool(cfg.get("share_parse_cover"), False)
        self._share_quote = self._as_bool(cfg.get("share_quote"), True)
        self._share_parse_groups = [t for t in self._as_types(cfg.get("share_parse_groups"))
                                    if _RE_WECHAT_TALKER.match(t)]
        self._share_parse_groups_exclude = self._as_bool(
            cfg.get("share_parse_groups_exclude"), False)
        self._share_seen = {}
        self._media_reports = {}
        self._notify_strip_link = self._as_bool(cfg.get("notify_strip_link"), True)
        self._notify_images = self._as_bool(cfg.get("notify_images"), True)
        ingress = self._as_types(cfg.get("ingress_skip"))
        self._ingress_skip = ingress if "ingress_skip" in cfg else list(_INGRESS_DEFAULT)
        # 桥：先建锁再读状态（_load_bridge / _save_bridge 都要求锁在）
        self._bridge_lock = threading.RLock()
        self._cmd_seq = 0
        self._dropped_cmds = 0
        self._dedupe = {}
        self._notice_seen = {}
        self._notice_dedupe = self._as_float(
            cfg.get("notice_dedupe_seconds"), _NOTICE_DEDUPE_SECONDS)
        self._inbox_sem = threading.Semaphore(_INBOX_CONCURRENCY)
        self._recent_replies = {}
        self._mirror_guard = self._as_bool(cfg.get("mirror_guard"), True)
        self._turn_seq = {}
        self._turn_locks = {}
        self._pending_payloads = {}
        self._order_guard = self._as_bool(cfg.get("order_guard"), True)
        self._drop_stale = self._as_bool(cfg.get("drop_stale_answer"), False)
        _fail_silent = self._as_bool(cfg.get("ai_fail_silent"), False)
        if _fail_silent and not self.get_data("ai_fail_hint_migrated"):
            # 旧版本默认「答不上来就完全不回」，用户只看到「发了没反应」；
            # 新默认改成回一句提示，这里对老配置迁一次（之后按开关说话）。
            logger.info("检测到旧的「AI 失败完全不回」默认值，已改为回一句提示；可在配置页改回")
            self.save_data("ai_fail_hint_migrated", True)
            _fail_silent = False
        self._ai_fail_silent = _fail_silent
        self._auto_session_reset = self._as_bool(cfg.get("auto_session_reset"), True)
        self._suppress_ai_action = self._as_bool(cfg.get("suppress_ai_action_result"), True)
        self._patch_thread_id_compat()
        try:
            self._handle_new_conversation_flag(cfg)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"处理“新开对话”开关失败：{error!r}")
        self._admin_block_reply = str(
            cfg.get("admin_block_reply") or "这个操作需要管理员在 MoviePilot 网页端执行。"
        )
        self._admin_block_reply_enabled = self._as_bool(
            cfg.get("admin_block_reply_enabled"), True)
        self._admin_blocked = 0
        self._last_answer_at: Dict[str, float] = {}
        self._admin_talkers = [
            x.strip() for x in str(cfg.get("admin_talkers") or "").replace("，", ",").split(",")
            if x.strip()
        ]
        self._admin_talkers_exclude = self._as_bool(cfg.get("admin_talkers_exclude"), False)
        # 忽略名单：配置项 ignore_wxids（逗号/换行/空格分隔）+ 群命令保存的运行时名单
        def _parse_ignore(raw: Any) -> List[str]:
            if isinstance(raw, (list, tuple, set)):
                items = [str(x) for x in raw]
            else:
                items = re.split(r"[\s,，;；]+", str(raw or ""))
            out_ = []
            for x in items:
                x = str(x or "").strip()
                if x and (x.lower().startswith("wxid_") or x == "filehelper") and x not in out_:
                    out_.append(x)
            return out_
        _ig_cfg = _parse_ignore(cfg.get("ignore_wxids"))
        _ig_saved_raw = self.get_data("ignore_wxids")
        _ig_saved = _parse_ignore(_ig_saved_raw) if _ig_saved_raw is not None else []
        self._ignore_wxids = set(_ig_cfg) | set(_ig_saved)
        self._ignore_wxids_exclude = self._as_bool(cfg.get("ignore_wxids_exclude"), False)
        _ign = self.get_data("ignore_names")
        self._ignore_names = dict(_ign) if isinstance(_ign, dict) else {}
        logger.info(f"{self.plugin_name} 忽略名单：{sorted(self._ignore_wxids)}")
        self._member_ai = self._as_bool(cfg.get("member_ai"), True)
        _blocked = str(cfg.get("member_blocked_commands") or "").strip()
        # 兼容旧默认值：用户没改过的话，旧配置会把订阅/下载也拦掉，这里自动视为空
        _legacy_block = "(订阅|下载|删除|整理|重命名|/sh|/sub|/down|/transfer|/cookie)"
        if _blocked == _legacy_block:
            logger.info("检测到旧的成员禁用命令默认值，已自动忽略（搜索/订阅/下载放行）")
            _blocked = ""
        self._member_blocked_re = re.compile(_blocked, re.IGNORECASE) if _blocked else None
        try:
            self._session_epochs = {
                str(k): int(v) for k, v in (self.get_data("session_epochs") or {}).items()
            }
        except Exception:  # noqa: BLE001
            self._session_epochs = {}
        self._ai_last_debug = ""
        self._ai_stop_reason = ""
        self._ai_tool_events = []
        self._ai_progress_ctx = {}
        self._ai_progress_lock = threading.RLock()
        self._session_rot = {}
        self._session_turns = {}
        self._session_lock = threading.RLock()
        try:
            self._ai_session_max_turns = max(0, min(500, int(
                cfg.get("ai_session_max_turns") if cfg.get("ai_session_max_turns") is not None
                else 20)))
        except (TypeError, ValueError):
            self._ai_session_max_turns = 20
        try:
            self._session_rot = {
                str(k): int(v) for k, v in (self.get_data("session_rot") or {}).items()
            }
        except Exception:  # noqa: BLE001
            self._session_rot = {}
        self._ai_agent_identity = str(cfg.get("ai_agent_identity") or "").strip()
        _channel = str(cfg.get("ai_channel") or "openai").strip().lower()
        self._ai_channel = _channel if _channel in ("openai", "web") else "openai"
        self._ai_web_user = str(cfg.get("ai_web_user") or "").strip()
        self._ai_web_password = str(cfg.get("ai_web_password") or "")
        self._web_token, self._web_token_exp = "", 0.0
        _identity_mode = str(cfg.get("ai_agent_identity_mode") or "").strip().lower()
        self._ai_agent_identity_mode = _identity_mode if _identity_mode in ("prefix", "exact") else "prefix"
        self._progress_tool_to_wechat = self._as_bool(cfg.get("progress_tool_to_wechat"), True)
        try:
            self._progress_tool_gap = max(2.0, min(60.0, float(
                cfg.get("progress_tool_gap") if cfg.get("progress_tool_gap") is not None
                else _TOOL_PROGRESS_GAP_DEFAULT)))
        except (TypeError, ValueError):
            self._progress_tool_gap = _TOOL_PROGRESS_GAP_DEFAULT
        try:
            self._ai_idle_timeout = max(5.0, min(120.0, float(
                cfg.get("ai_idle_timeout") if cfg.get("ai_idle_timeout") is not None
                else _AI_IDLE_TIMEOUT)))
        except (TypeError, ValueError):
            self._ai_idle_timeout = _AI_IDLE_TIMEOUT
        try:
            self._ai_first_byte_timeout = max(10.0, min(300.0, float(
                cfg.get("ai_first_byte_timeout") if cfg.get("ai_first_byte_timeout") is not None
                else _AI_FIRST_BYTE_TIMEOUT)))
        except (TypeError, ValueError):
            self._ai_first_byte_timeout = _AI_FIRST_BYTE_TIMEOUT
        if self._ai_first_byte_timeout == 90.0 and not self.get_data("ai_first_byte_migrated"):
            # 90 是旧默认（新版默认 150）：老配置跟着升一次，不然每次都被 90 秒砍
            logger.info("检测到旧的首段正文超时 90 秒，已迁到 150 秒（可在配置页改）")
            self._ai_first_byte_timeout = 150.0
            try:
                self.save_data("ai_first_byte_migrated", True)
            except Exception:  # noqa: BLE001
                pass
        try:
            self._turn_lock_wait = max(5.0, min(600.0,
                float(cfg.get("turn_lock_wait") if cfg.get("turn_lock_wait") is not None else 180)))
        except (TypeError, ValueError):
            self._turn_lock_wait = 180.0
        policy = str(cfg.get("group_policy") or "smart").strip().lower()
        self._group_policy = "at"
        fixed_value = cfg.get("fixed_replies")
        if isinstance(fixed_value, (list, tuple)):
            fixed_value = "\n".join(str(item) for item in fixed_value if str(item).strip())
        self._fixed_replies_raw = str(
            fixed_value
            or self.get_data("fixed_replies")
            or ""
        )
        self._fixed_rules = self._parse_fixed_rules(self._fixed_replies_raw)
        self._fixed_last = ""
        # 关键词语音回复规则（fixed_voice_replies）：格式与 fixed_replies 一致，
        # 「关键词 => 音频本地路径/URL」或「re:正则 => ...」；命中后异步转码并发出语音。
        fixed_voice_value = cfg.get("fixed_voice_replies")
        if isinstance(fixed_voice_value, (list, tuple)):
            fixed_voice_value = "\n".join(
                str(item) for item in fixed_voice_value if str(item).strip())
        self._fixed_voice_replies_raw = str(
            fixed_voice_value
            or self.get_data("fixed_voice_replies")
            or ""
        )
        self._fixed_voice_rules = self._parse_fixed_rules(self._fixed_voice_replies_raw)
        self._file_receipt_reply = self._as_bool(cfg.get("file_receipt_reply"), True)
        self._fixed_voice_last = ""
        try:
            _gc = cfg.get("group_cooldown")
            self._group_cooldown = max(0, min(120, int(_gc if _gc is not None else 8)))
        except (TypeError, ValueError):
            self._group_cooldown = 8
        self._last_group_reply = {}
        self._progress_on_tool = self._as_bool(cfg.get("progress_on_tool"), True)
        self._progress_recall = self._as_bool(cfg.get("progress_recall"), True)
        self._ai_refusal_retry = self._as_bool(cfg.get("ai_refusal_retry"), True)
        _refusal_mode = str(cfg.get("ai_refusal_retry_mode") or "").strip()
        if _refusal_mode not in _REFUSAL_MODES:
            _refusal_mode = "two_stage" if self._ai_refusal_retry else "off"
        self._ai_refusal_mode = _refusal_mode
        self._last_incoming = {}
        self._seen_inbound = {}
        self._bridge = self._load_bridge(cfg)
        # 每次插件加载（首次启动 / 保存配置触发的 reload）都 bump 一次配置版本：
        # 模块侧带着 cfg=<旧版本> 来 poll，服务端就知道该给它完整配置了。
        try:
            state = self._bridge_state()
            state["configVersion"] = int(state.get("configVersion") or 0) + 1
            self._save_bridge()
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 初始化 bump configVersion 失败：{error!r}")
        # 多 worker 时插件内存状态会互相覆盖（enqueue/ack 是「内存读-改-整份写盘」），
        # 只告警不阻断：默认 API_WORKERS=1 时不会发生。
        self._api_workers = 1
        try:
            from app.core.config import settings as _settings  # noqa: PLC0415

            self._api_workers = int(getattr(_settings, "API_WORKERS", 1) or 1)
        except Exception:  # noqa: BLE001
            try:
                self._api_workers = int(os.environ.get("API_WORKERS") or 1)
            except (TypeError, ValueError):
                self._api_workers = 1
        if self._api_workers > 1:
            logger.warning(
                f"{self.plugin_name} 检测到 API_WORKERS={self._api_workers}："
                "微信桥状态是「内存读改写 + 整份落盘」，多 worker 会互相覆盖，"
                "建议 API_WORKERS=1 或只在一个 worker 上跑本插件"
            )

        # 渠道令牌：不用宿主 API_TOKEN，插件自己发一个
        self._channel_secret = str(self.get_data("channel_secret") or "").strip()
        if not self._channel_secret:
            self._channel_secret = secrets.token_urlsafe(24)
            self.save_data("channel_secret", self._channel_secret)

        # ---- Emby 账号命令（注册 / 重置 / 绑定 / 一次性密码轮换）
        # 每次 reload 都重建一次子模块：旧实例的轮换线程会被 stop() 停掉，
        # 否则保存一次配置就多一个 60 秒扫描线程，同一个号被轮换好几次。
        self._emby_enabled = self._as_bool(cfg.get("emby_enabled"), True)
        self._emby_template_user_id = str(cfg.get("emby_template_user_id") or "").strip()
        self._emby_group_allow = self._as_bool(cfg.get("emby_group_allow"), True)
        self._emby_login_url = str(cfg.get("emby_login_url") or "").strip()
        try:
            self._emby_password_len = max(8, min(64, int(
                cfg.get("emby_password_len") if cfg.get("emby_password_len") is not None
                else _EMBY_PW_DEFAULT)))
        except (TypeError, ValueError):
            self._emby_password_len = _EMBY_PW_DEFAULT
        try:
            self._emby_max_users = max(0, int(cfg.get("emby_max_users") or 0))
        except (TypeError, ValueError):
            self._emby_max_users = 0
        try:
            self._emby_rotate_minutes = max(0, min(1440, int(
                cfg.get("emby_rotate_minutes") if cfg.get("emby_rotate_minutes") is not None
                else 5)))
        except (TypeError, ValueError):
            self._emby_rotate_minutes = 5
        previous = getattr(self, "_emby", None)
        if previous is not None:
            try:
                previous.stop()
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 停旧轮换线程失败：{error!r}")
        self._emby = EmbySignup(self)
        self._emby.start()

        # ---- QQ 农场（直接放在插件进程内，不单独起 adapter）
        self._qqfarm_enabled = self._as_bool(cfg.get("qqfarm_enabled"), False)
        self._qqfarm_url = str(cfg.get("qqfarm_url") or "http://192.168.10.2:3007").rstrip("/")
        self._qqfarm_admin_username = str(cfg.get("qqfarm_admin_username") or "").strip()
        self._qqfarm_admin_password = str(cfg.get("qqfarm_admin_password") or "")
        self._qqfarm_group = str(cfg.get("qqfarm_group") or "").strip()
        self._qqfarm_group_exclude = self._as_bool(cfg.get("qqfarm_group_exclude"), False)
        old_qf = getattr(self, "_qqfarm", None)
        if old_qf is not None:
            try:
                old_qf.stop()
            except Exception:
                pass
        self._qqfarm = None
        try:
            self._qqfarm = QqFarmSignup(self)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 加载 QQ 农场模块失败：{error!r}")

        # ---- 斗鱼（直接放在插件进程内，和 Emby / QQ 农场同一模式）
        self._douyu_enabled = self._as_bool(cfg.get("douyu_enabled"), False)
        self._douyu_url = str(
            cfg.get("douyu_url") or "http://192.168.10.2:51417").strip().rstrip("/")
        self._douyu_integration_token = str(cfg.get("douyu_integration_token") or "").strip()
        self._douyu_command_targets = str(cfg.get("douyu_command_targets") or "").strip()
        self._douyu_command_targets_exclude = self._as_bool(
            cfg.get("douyu_command_targets_exclude"), False)
        old_douyu = getattr(self, "_douyu", None)
        if old_douyu is not None:
            try:
                old_douyu.stop()
            except Exception:  # noqa: BLE001
                pass
        self._douyu = None
        try:
            self._douyu = DouyuBot(self)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 加载斗鱼模块失败：{error!r}")

        # ---- 雷神加速器（插件进程内扩展）
        self._leishen_enabled = self._as_bool(cfg.get("leishen_enabled"), False)
        self._leishen_url = str(cfg.get("leishen_url") or "http://192.168.10.2:19089").strip().rstrip("/")
        self._leishen_integration_token = str(cfg.get("leishen_integration_token") or "").strip()
        self._leishen_command_targets = str(cfg.get("leishen_command_targets") or "").strip()
        self._leishen_command_targets_exclude = self._as_bool(
            cfg.get("leishen_command_targets_exclude"), False)
        self._leishen = None
        try:
            self._leishen = LeishenBot(self)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 加载雷神模块失败：{error!r}")

        logger.info(
            f"{self.plugin_name} v{self.plugin_version} 初始化：enabled={self._enabled} "
            f"ai_first={self._ai_first}(timeout={self._ai_timeout}s,history={self._ai_history}) "
            f"bridge=v{self._bridge.get('version')} 通知={self._notify_enabled} "
            f"Emby命令={'开' if self._emby_enabled else '关'}"
            f"(轮换{self._emby_rotate_minutes}分) 斗鱼={'开' if self._douyu_enabled else '关'} 雷神={'开' if self._leishen_enabled else '关'}"
        )

        if self._enabled:
            self.register_module()
        else:
            self.unregister_module()

        self._install_restart_hooks()

    # ---------------------------------------------------------- 重启/启动通知
    def _restart_notify_targets(self):
        ts = [t for t in (getattr(self, "_notify_talkers", None) or []) if t]
        if not ts:
            ts = [t for t in (getattr(self, "_admin_talkers", None) or []) if t]
        if not ts:
            ts = ["filehelper"]
        return [t for t in ts if str(t).strip()]

    def _send_boot_note(self, text: str) -> None:
        for t in self._restart_notify_targets():
            try:
                self.enqueue_for_wechat(t, text)
                logger.info(f"{self.plugin_name} 启动/重启通知 → {t}：{text}")
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 启动/重启通知失败：{error!r}")

    def _on_exit_notify(self) -> None:
        """进程退出（重启/更新）前发一条，并记下 pending 供下次启动用。"""
        if getattr(self, "_exit_notified", False):
            return
        self._exit_notified = True
        try:
            self.save_data("restart_pending", int(time.time()))
        except Exception:  # noqa: BLE001
            pass
        self._send_boot_note("🔄 MoviePilot 正在重启/更新，稍等…")
        # 给模块一点时间把这条拉走（SSE 推送通常 <1s）
        time.sleep(1.5)

    def _install_restart_hooks(self) -> None:
        """注册退出通知 + 启动完成通知（每进程只装一次）。"""
        global _RESTART_HOOKED, _BOOT_NOTIFIED_PID
        if not getattr(self, "_enabled", False):
            return
        try:
            import atexit
            import signal

            if not _RESTART_HOOKED:
                _RESTART_HOOKED = True
                atexit.register(self._on_exit_notify)
                for sig in (signal.SIGTERM, signal.SIGINT):
                    try:
                        old = signal.getsignal(sig)

                        def _handler(signum, frame, _old=old):
                            try:
                                self._on_exit_notify()
                            except Exception:  # noqa: BLE001
                                pass
                            if callable(_old):
                                _old(signum, frame)

                        signal.signal(sig, _handler)
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 安装重启钩子失败：{error!r}")

        pid = os.getpid()
        global _BOOT_NOTIFIED_PID
        try:
            if os.environ.get("WX_MOVIEBOT_BOOT_PID") == str(pid):
                return                  # 同进程内 reload / 更新插件：不重复发
            os.environ["WX_MOVIEBOT_BOOT_PID"] = str(pid)
        except Exception:  # noqa: BLE001
            pass
        if _BOOT_NOTIFIED_PID == pid:
            return
        _BOOT_NOTIFIED_PID = pid
        pending = 0
        try:
            pending = int(self.get_data("restart_pending") or 0)
        except (TypeError, ValueError):
            pending = 0
        try:
            self.save_data("restart_pending", 0)
        except Exception:  # noqa: BLE001
            pass
        import datetime
        now_txt = datetime.datetime.now().strftime("%H:%M:%S")
        # 只有「上一次是正常退出（记下 restart_pending）」才发重启完成；
        # 平时启动 / 更新插件重载 一律不发（用户要求：更新插件时不要 🟢 已启动）
        if pending and time.time() - pending < 3600:
            self._send_boot_note(
                f"✅ MoviePilot 重启完成（WxMovieBot v{self.plugin_version}，{now_txt}）")
        else:
            logger.info(f"{self.plugin_name} 本次启动非重启（无 restart_pending），不发启动通知")

    def get_state(self) -> bool:
        return self._enabled

    def stop_service(self) -> None:
        """停用/卸载时务必摘除模块，否则 `_running_modules` 里留死实例继续吃事件。"""
        try:
            self.unregister_module()
        finally:
            self._enabled = False
            signup = getattr(self, "_emby", None)
            if signup is not None:
                try:
                    signup.stop()
                except Exception as error:  # noqa: BLE001
                    logger.warning(f"{self.plugin_name} 停轮换线程失败：{error!r}")

    # ------------------------------------------------------------------ 模块注入

    @staticmethod
    def _module_manager() -> Any:
        """
        拿到 `ChainBase.run_module` 真正在用的那个 ModuleManager。

        不要去 `app.core.module` 里自己 new —— `ChainBase.__init__` 里是
        `self.modulemanager = ModuleManager()`，只有拿同一个实例注入才生效。
        最可靠的来源就是 `ChainBase().modulemanager` 本身。
        """
        try:
            from app.chain import ChainBase

            manager = getattr(ChainBase(), "modulemanager", None)
            if manager is not None:
                return manager
        except Exception as error:  # noqa: BLE001
            logger.debug(f"从 ChainBase 取 ModuleManager 失败：{error!r}")

        for path, name in (
            ("app.core.module", "ModuleManager"),
            ("app.sdk.module", "ModuleManager"),
            ("app.modules.manager", "ModuleManager"),
        ):
            try:
                import importlib

                module = importlib.import_module(path)
                cls = getattr(module, name, None)
                if cls is not None:
                    return cls()
            except Exception:  # noqa: BLE001
                continue
        logger.error(f"{WxMovieBot.plugin_name} 找不到宿主的 ModuleManager，渠道模块无法注入")
        return None

    def _module_in_running(self) -> bool:
        manager = self._manager
        if manager is None:
            return False
        running = getattr(manager, "_running_modules", {}) or {}
        return "WxBridgeModule" in running

    def register_module(self) -> None:
        """
        把 `WxBridgeModule` 塞进 `ModuleManager`。

        MoviePilot 没有「插件注册模块」的公开 API（`_modules` / `_running_modules` 是下划线属性），
        这是这条路唯一的技术债。全程 try/except，注入失败只影响渠道能力，不影响插件本身。
        """
        if self._module is not None:
            return
        try:
            manager = self._module_manager()
            if manager is None:
                return
            module = WxBridgeModule(self)
            module_id = module.__class__.__name__

            manager._modules[module_id] = module.__class__   # noqa: SLF001 - 无公开 API
            manager._running_modules[module_id] = module     # noqa: SLF001
            self._manager = manager
            self._module = module
            logger.info(
                f"{self.plugin_name} 注入目标 manager={type(manager).__name__}@"
                f"{id(manager)} running={list(getattr(manager, '_running_modules', {}))[:8]}"
            )
            # 自测：直接喂一条 isSelf=1（会被立刻丢弃，不会有副作用），
            # 只验证「方法本身能不能跑」—— 能跑说明问题在宿主的遍历，不能跑说明代码有问题
            try:
                probe = json.dumps({"talker": "filehelper", "content": "probe",
                                    "type": 1, "isSelf": 1}).encode("utf-8")
                module.message_parser(probe, {}, {"source": SOURCE_TAG})
                self._self_test = "ok"
            except Exception as probe_error:  # noqa: BLE001
                self._self_test = f"{type(probe_error).__name__}: {probe_error}"
                logger.error(f"{self.plugin_name} 模块自测失败：{self._self_test}")
            self._module_id = module_id
            logger.info(f"{self.plugin_name} 渠道模块已注入：{module_id}（渠道位 {module.get_name()}）")
        except Exception as error:  # noqa: BLE001 - 注入失败不能影响插件加载
            logger.error(f"{self.plugin_name} 渠道模块注入失败：{error!r}")
            self._module = None

    def unregister_module(self) -> None:
        """从 `ModuleManager` 摘除，并 `stop()` 掉实例。"""
        module_id = self._module_id or "WxBridgeModule"
        try:
            manager = self._module_manager()
            if manager is None:
                return
            running = getattr(manager, "_running_modules", {}) or {}
            instance = running.pop(module_id, None)
            if instance is not None:
                try:
                    instance.stop()
                except Exception:  # noqa: BLE001
                    pass
            getattr(manager, "_modules", {}).pop(module_id, None)  # noqa: SLF001
            logger.info(f"{self.plugin_name} 渠道模块已摘除：{module_id}")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 渠道模块摘除失败：{error!r}")
        finally:
            self._module = None
            self._module_id = ""

    # ------------------------------------------------------------------ 给模块用的门面

    def is_enabled(self) -> bool:
        return bool(self._enabled)

    def notify_enabled(self) -> bool:
        return bool(self._notify_enabled)

    def notify_talkers(self) -> List[str]:
        """广播通知的落点（可多个）。"""
        targets = list(self._notify_talkers)
        if not getattr(self, "_notify_talkers_exclude", False) or not targets:
            return targets
        excluded = set(targets)
        candidates: List[str] = ["filehelper"]
        try:
            for room in self._chat_cached_rooms(200):
                rid = str(room.get("id") or "").strip()
                if rid:
                    candidates.append(rid)
        except Exception:  # noqa: BLE001
            pass
        for item in (getattr(self, "_admin_talkers", None) or []):
            if item and item not in candidates:
                candidates.append(item)
        out: List[str] = []
        for item in candidates:
            if item not in excluded and item not in out:
                out.append(item)
        return out

    def notify_talker(self) -> str:
        """兼容旧调用：返回第一个落点。"""
        return self._notify_talkers[0] if self._notify_talkers else ""

    def notify_types(self) -> List[str]:
        return list(self._notify_types)

    def ingress_skip(self) -> List[str]:
        """服务器侧「入站忽略」清单（模块全转发，这里决定丢哪些）。"""
        return list(self._ingress_skip)

    @staticmethod
    def _ingress_flag_options() -> List[Dict[str, str]]:
        """配置页「入站忽略」多选的选项：模块 flags 的键 → 中文说明。"""
        return [{"title": title, "value": key} for key, title in _INGRESS_FLAGS]

    @staticmethod
    def _flag(flags: Any, key: str) -> bool:
        """读模块发来的 flags，兼容 dict / 字符串 'true' / 缺失。"""
        if not isinstance(flags, dict):
            return False
        value = flags.get(key)
        if isinstance(value, bool):
            return value
        if value is None:
            return False
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    def bridge_unlisted_blocked(self, flags: Any) -> bool:
        """模块白名单（unlisted）是否应在入站前置阶段拦截；支持反选。"""
        try:
            unlisted = self._flag(flags, "unlisted")
            if getattr(self, "_bridge_whitelist_exclude", False) and self._bridge_whitelist:
                unlisted = not unlisted
            return bool("unlisted" in (self._ingress_skip or []) and unlisted)
        except Exception:  # noqa: BLE001
            return False

    def ingress_reason(self, payload: Optional[Dict[str, Any]], flags: Any) -> str:
        """
        服务器侧入站判断：这条要不要忽略？返回命中的策略键，"" = 继续往下走（命令 / AI）。

        WxBridge 把消息原样转发并带上 ``flags``，**回不回主要看这里的配置**；
        但「机器人回读」和「本机发出的消息」是硬拦截，不受配置影响 ——
        这两类会让 AI 把自己的话当用户输入，出现复读、翻旧账、自激。
        """
        payload = payload or {}
        try:
            mtype = int(payload.get("type") or 0)
        except (TypeError, ValueError):
            mtype = 0
        content = str(payload.get("content") or "")
        raw_self = str(payload.get("isSelf") or "0").strip().lower()

        # ---- 硬拦截（先判，和 ingress_skip 无关）
        if self._flag(flags, "botEcho"):
            return "echo"
        # 用户手动用机器人微信发出的消息（isSelf=1 且 botEcho=false）按普通用户消息处理，
        # 交给后面的群聊 @/引用判断与命令/AI 流程；不再把 isSelf 硬丢弃。
        skip = self._ingress_skip
        if not skip:
            return ""
        if "command" in skip and (
            self._flag(flags, "localCommand") or content.startswith("/wx")
        ):
            return "command"
        if "nontext" in skip:
            raw = str(payload.get("rawContent") or payload.get("content") or "")
            # 新版微信的引用回复不是 49（实测 type=822083633，appmsg <type>57</type>），
            # 所以只认 <refermsg> 这个特征，别再拿类型号卡
            is_quote = "<refermsg>" in raw.lower()
            # 模块对引用回复也会把 nonText 标成 true（它只看类型号），
            # 所以这里必须最后再「按 <refermsg> 豁免」，否则引用回复一律被丢
            non_text = (
                self._flag(flags, "nonText")
                or (
                    payload.get("type") is not None
                    and mtype not in (1, 42)
                    and not payload.get("cardUser")
                )
            ) and not is_quote
            if non_text:
                return "nontext"
        if self.bridge_unlisted_blocked(flags):
            return "unlisted"
        if "throttled" in skip and self._flag(flags, "throttled"):
            return "throttled"
        return ""

    def note_ingress_skip(self, reason: str) -> None:
        """记一笔服务器侧忽略（状态页看得到，方便排查「为什么没回」）。"""
        if not reason:
            return
        try:
            self._ingress_skips[reason] = int(self._ingress_skips.get(reason, 0)) + 1
        except Exception:  # noqa: BLE001
            pass

    def notify_type_titles(self) -> List[str]:
        """配置里选中的通知类型 → 中文名（状态页 / 日志用）。"""
        mapping = {opt["value"]: opt["title"] for opt in self._notify_type_options()}
        return [mapping.get(name, name) for name in self._notify_types]

    def allow_notify_type(self, mtype: Any) -> bool:
        """
        这条广播通知的类型要不要推微信。

        - 没配类型（空）= 全部放行，保持老行为；
        - 通知本身没有类型（None）也放行 —— 宁可多发一条，别把回复漏掉；
        - 比对同时看枚举的 ``name`` 和 ``value``，并在中英文之间互转，
          这样 v2 的 ``NotificationType``、v3 的 ``MessageType``、手改成中文值的配置都能对上。

        注意：只作用于「系统通知 → 微信」这条兜底路径，会话内的回复（带微信 talker）
        不经过这里。
        """
        return self._type_selected(self._notify_types, mtype)

    def _type_selected(self, selected: List[str], mtype: Any) -> bool:
        if not selected or mtype is None:
            return True

        candidates: set = set()
        name = getattr(mtype, "name", None)
        value = getattr(mtype, "value", None)
        if name:
            candidates.add(str(name))
        if isinstance(value, str) and value:
            candidates.add(value)
        text = str(mtype).strip()
        if text:
            candidates.add(text)
            candidates.add(text.rsplit(".", 1)[-1])

        # 中英文互换，兼容按名字或按中文值两种选择方式
        for item in list(candidates):
            if item in _NOTIFY_TYPE_TITLES:
                candidates.add(_NOTIFY_TYPE_TITLES[item])
            for name_en, title_cn in _NOTIFY_TYPE_TITLES.items():
                if item == title_cn:
                    candidates.add(name_en)

        lowered = {str(item).strip().lower() for item in candidates if str(item).strip()}
        return any(
            str(item).strip().lower() in lowered for item in selected if str(item).strip()
        )

    def allow_admin_notify_type(self, mtype: Any) -> bool:
        """管理员额外通知的类型过滤（空=全部）。"""
        return self._type_selected(self._admin_notify_types, mtype)

    def admin_notify_targets(self) -> List[str]:
        """管理员通知落点：直接用现有的「管理员会话」admin_talkers（没配则 filehelper）。"""
        ts = [t for t in (self._admin_talkers or []) if t]
        return ts or ["filehelper"]

    def verify_channel_token(self, token: Any) -> bool:
        """入站请求的渠道令牌校验（独立密钥，不是宿主 API_TOKEN；恒时比较）。"""
        given = str(token or "").strip()
        secret = str(self._channel_secret or "")
        if not given or not secret:
            return False
        return hmac.compare_digest(given, secret)

    def channel_secret(self) -> str:
        return self._channel_secret

    def enqueue_for_wechat(self, talker: str, content: str,
                           quote: Optional[Dict[str, Any]] = None) -> str:
        """往待发队列塞一条（长轮询/SSE 会立刻拿到），返回 command id。"""
        if not talker or not content:
            return ""
        self._remember_reply(talker, str(content))
        result: Dict[str, Any] = {}
        try:
            result = self._bridge_enqueue(talker, str(content), quote=quote)
            # 只记第一行：Emby 开号/重置的正文第二行就是明文密码，整段打日志等于泄露
            preview = str(content).split("\n", 1)[0][:40]
            logger.info(
                f"{self.plugin_name} 出站 → {talker}：{preview!r} "
                f"(id={result.get('id')}, pending={result.get('pending')})"
            )
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 出站入队失败：{error!r}")
        return str(result.get("id") or "")

    # ---------------------------------------------------------------- 分享口令解析
    def share_parse_enabled(self) -> bool:
        return bool(getattr(self, "_share_parse", True))

    def share_parse_allowed(self, talker: str) -> bool:
        """哪些会话生效：留空 = 所有群和私聊；填了就只认这些 talker。"""
        if not self.share_parse_enabled():
            return False
        groups = list(getattr(self, "_share_parse_groups", []) or [])
        if not groups:
            return True
        target = str(talker or "").strip()
        matched = any(target == g or target.startswith(g) for g in groups)
        if getattr(self, "_share_parse_groups_exclude", False):
            return not matched
        return matched

    def share_parse_hit(self, talker: str, content: str,
                        payload: Optional[Dict[str, Any]] = None) -> bool:
        """
        消息里带抖音/B站分享 → 起后台线程解析并回发「标题 + 视频」。

        返回 True 表示已经接手（调用方直接 return None，不进 AI、不再当普通聊天）。
        同会话同链接 10 分钟内不重复解析（群里几个人转同一条口令只回一次）。
        """
        try:
            if not self.share_parse_allowed(talker):
                return False
            raw_text = str(content or "")
            if is_red_packet_content(raw_text) or "红包" in _share_card_title(raw_text):
                logger.info(f"SHARE695 跳过：红包/支付消息 talker={talker}")
                return False
            # 文件 appmsg（<type>6</type>，例如发出的 MP3/文档）不是分享卡片；
            # 文件 XML 里可能带来源引用/链接，绝不能再触发视频解析并回发当前会话。
            if _appmsg_file_info(raw_text):
                logger.info(f"SHARE695 跳过：文件消息不解析 talker={talker}")
                return False
            # 只有普通文本（type=1）或 appmsg 卡片（低字节 49）才可能是分享
            try:
                _mt = int((payload or {}).get("type") or 0)
            except (TypeError, ValueError):
                _mt = 0
            if _mt and _mt != 1 and (_mt & 0xFF) != 49:
                return False
            # 断线重连会补推历史消息：过旧的分享不解析（和入站的 stale 策略一致）
            try:
                ts_ms = int((payload or {}).get("ts")
                            or (payload or {}).get("createTime") or 0)
            except (TypeError, ValueError):
                ts_ms = 0
            if ts_ms > 0 and time.time() * 1000 - ts_ms > 300000:
                return False
            links = _share_links_of(content)
            if not links:
                return False
            url, platform = links[0]
            # 去重只认「同一条消息被投递两次」，**不按链接去重**：
            # 之前用 (talker, url) 做 10 分钟窗口，结果你把同一个分享再发一遍时就石沉大海了。
            msg_id = 0
            try:
                msg_id = int((payload or {}).get("msgId") or 0)
            except (TypeError, ValueError):
                msg_id = 0
            key = (str(talker), ("m%d" % msg_id) if msg_id else ("u:" + url))
            ttl = _SHARE_DEDUPE_SECONDS if msg_id else 60
            now = time.monotonic()
            with self._lock():
                seen = getattr(self, "_share_seen", None)
                if not isinstance(seen, dict):
                    seen = {}
                    self._share_seen = seen
                for k, at in list(seen.items()):
                    if now - float(at or 0) > _SHARE_DEDUPE_SECONDS:
                        seen.pop(k, None)
                if now - float(seen.get(key, 0.0) or 0.0) < ttl:
                    logger.info(f"SHARE695 同一条消息重复投递，忽略：talker={talker} "
                                f"msgId={msg_id} url={url[:80]}")
                    return True
                seen[key] = now
            card_title = _share_card_title(content) or _share_text_title(content)
            kw_title = _share_text_title(content, keep_tags=True)
            author = _share_author_of(content)
            quote = None
            try:
                qid = int((payload or {}).get("msgId") or 0)
                if qid > 0 and getattr(self, "_share_quote", True):
                    quote = {
                        "sender": str((payload or {}).get("sender") or ""),
                        "msgId": qid,
                        "content": _share_quote_preview(content, card_title or kw_title, author),
                        "name": str((payload or {}).get("senderName") or ""),
                    }
            except (TypeError, ValueError):
                quote = None
            logger.info(f"SHARE695 命中 platform={platform} talker={talker} url={url[:110]}"
                        f" cardTitle={card_title[:40]!r}")
            threading.Thread(target=self._share_parse_worker,
                             args=(talker, url, platform, card_title, quote, kw_title,
                                   author),
                             name="wxshare", daemon=True).start()
            return True
        except Exception as error:  # noqa: BLE001 - 解析入口不能把入站链路搞挂
            logger.warning(f"SHARE695 入口异常：{error!r}")
            return False

    def _share_parse_worker(self, talker: str, url: str, platform: str,
                            card_title: str = "",
                            quote: Optional[Dict[str, Any]] = None,
                            kw_title: str = "",
                            author: str = "") -> None:
        """后台线程：解析 → 回标题 → 发视频（可选封面）。失败一定给一句话，不静默。"""
        try:
            if platform == "direct":
                info: Dict[str, Any] = {"ok": True, "play": url, "title": "", "cover": ""}
            else:
                info = self._share_parse_api(url, platform)
            if not info.get("ok"):
                msg = str(info.get("error") or "解析失败")
                logger.info(f"SHARE695 失败 platform={platform} url={url[:90]} msg={msg}")
                self.enqueue_for_wechat(talker, f"分享解析失败：{msg}")
                return
            play = str(info.get("play") or "").strip()
            title = str(info.get("title") or "").strip()
            cover = str(info.get("cover") or "").strip()
            if not play:
                self.enqueue_for_wechat(talker, "分享解析失败：没拿到视频地址")
                return
            label = {"bili": "B站视频", "douyin": "抖音视频",
                     "kuaishou": "快手视频"}.get(platform, "视频")
            clean_title = (_clean_share_title(title)
                           or _clean_share_title(card_title)
                           or _clean_share_title(kw_title))
            # 作者名以分享文案的「【某某的作品】」为准（接口 desc 可能多带一个前缀字母）
            if clean_title and author:
                if "@" in clean_title:
                    clean_title = re.sub(r"@[^\s@]+", "@" + author, clean_title, count=1)
                else:
                    clean_title = clean_title + " @" + author
                clean_title = _clean_share_title(clean_title)
            head = clean_title or label
            logger.info(f"SHARE695 解析 ok platform={platform} play={play[:100]} "
                        f"title={head[:60]!r}")
            # 先发视频：微信转码+上传要几十秒到几分钟，文字先发会显得「视频半天不来」。
            # 模块 6.130 起 sendVideo 会一直盯 DB 里这条的 status（2=已发送），
            # 发完才回报 media_report，所以这里能等它真的出去再发文字。
            sent = self._bridge_enqueue(talker, play, kind="video")
            cid = str((sent or {}).get("id") or "")
            logger.info(f"SHARE695 视频已入队 id={cid} talker={talker} url={play[:100]}，"
                        f"等发完再发文字")
            video_ok = self._wait_media_report(cid, 320)
            logger.info(f"SHARE695 视频发送结果 id={cid} ok={video_ok}")
            # 文字（标题）在视频之后发，并且引用你那条原消息
            self.enqueue_for_wechat(talker, head[:200], quote=quote)
            if cover and getattr(self, "_share_parse_cover", False):
                try:
                    self.enqueue_image_for_wechat(talker, cover)
                except Exception as error:  # noqa: BLE001
                    logger.info(f"SHARE695 封面入队失败：{error!r}")
        except Exception as error:  # noqa: BLE001
            logger.error(f"SHARE695 线程异常：{error!r}")

    def _wait_media_report(self, cid: str, timeout: int = 320) -> Optional[bool]:
        """等模块把这条视频的最终结果回报过来（ok=True 表示 status=2 已真正发出去）。"""
        if not cid:
            return None
        deadline = time.monotonic() + max(5, int(timeout))
        while time.monotonic() < deadline:
            table = getattr(self, "_media_reports", None) or {}
            hit = table.get(cid)
            if hit:
                return bool(hit.get("ok"))
            time.sleep(1.0)
        return None

    def _note_media_report(self, cid: str, ok: bool, kind: str, talker: str) -> None:
        try:
            table = getattr(self, "_media_reports", None)
            if not isinstance(table, dict):
                table = {}
                self._media_reports = table
            if cid:
                table[cid] = {"ok": bool(ok), "kind": kind, "talker": talker,
                              "ts": time.time()}
            if len(table) > 40:
                for old in list(table)[:-40]:
                    table.pop(old, None)
        except Exception:  # noqa: BLE001
            pass

    def _share_http_post(self, url: str, payload: Dict[str, Any],
                         timeout: int = 15) -> Dict[str, Any]:
        """POST JSON，超时/异常返回 {}（调用方按解析失败处理）。失败重试 1 次。"""
        import requests  # noqa: PLC0415

        headers = {"User-Agent": _BROWSER_UA, "Content-Type": "application/json"}
        for attempt in range(2):
            try:
                resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
                data = resp.json()
                if isinstance(data, dict):
                    return data
            except Exception as error:  # noqa: BLE001
                logger.info(f"SHARE695 POST {url} 第{attempt + 1}次失败：{error!r}")
                time.sleep(2)
        return {}

    def _share_parse_dyjx(self, url: str, platform: str) -> Dict[str, Any]:
        """dyjx 兜底：抖音 / 快手（GET，支持整段口令）。失败返回 {}。"""
        import requests  # noqa: PLC0415

        tpl = _EP_DYJX_KS if platform == "kuaishou" else _EP_DYJX_DY
        endpoint = tpl.format(urllib.parse.quote(url, safe=""))
        for attempt in range(2):
            try:
                resp = requests.get(endpoint, headers={"User-Agent": _BROWSER_UA}, timeout=8)
                data = resp.json()
                if not isinstance(data, dict):
                    continue
                if data.get("msg"):
                    logger.info(f"SHARE695 dyjx 拒绝：{str(data.get('msg'))[:80]}")
                    return {}
                videos = data.get("all_videos") or data.get("videos") or []
                play = ""
                if isinstance(videos, list) and videos:
                    first = videos[0]
                    play = first if isinstance(first, str) else str(
                        (first or {}).get("url") or "")
                if not play:
                    play = str(data.get("url") or data.get("play") or "")
                if play:
                    return {"ok": True, "play": play,
                            "title": str(data.get("title") or ""),
                            "cover": str(data.get("cover") or data.get("img") or "")}
            except Exception as error:  # noqa: BLE001
                logger.info(f"SHARE695 dyjx 第{attempt + 1}次失败：{error!r}")
            time.sleep(1)
        return {}

    def _share_parse_api(self, url: str, platform: str) -> Dict[str, Any]:
        """
        695402 优先：B站 `/bilizl`、抖音 `/dyzl`（POST JSON，code 555/666 才算成功）。
        抖音/快手失败再退回 dyjx；B站额外要求原文里有 BV 号（接口不做输入校验）。
        """
        if platform == "bili":
            # 只有「完整视频链接里却没有 BV 号」才算垃圾输入；
            # b23.tv / bili2233.cn 这类短链没有 BV，要交给服务端自己解
            if "bilibili.com/video/" in url.lower() and not _RE_SHARE_BV.search(url):
                return {"ok": False, "error": "链接里没有 BV 号"}
            data = self._share_http_post(_EP_695_BILI, {"url": url})
            code = data.get("code")
            play = str(data.get("url") or "").strip()
            if code in (555, 666) and play:
                return {"ok": True, "play": play,
                        "title": str(data.get("desc") or ""),
                        "cover": str(data.get("img") or "")}
            logger.info(f"SHARE695 bili 返回 code={code!r} 原文={str(data)[:120]}")
            return {"ok": False, "error": "B站解析失败（服务端异常，稍后再试）"}

        if platform == "douyin":
            data = self._share_http_post(_EP_695_DY, {"url": url})
            code = data.get("code")
            play = str(data.get("url") or "").strip()
            if code == 666 and play:
                return {"ok": True, "play": play,
                        "title": str(data.get("desc") or ""),
                        "cover": str(data.get("img") or "")}
            err = {1: "抖音笔记暂不支持解析",
                   2: "主播未开播"}.get(code, "解析失败（链接可能失效）")
            logger.info(f"SHARE695 douyin 695402 返回 code={code!r}，退回 dyjx")
            fb = self._share_parse_dyjx(url, "douyin")
            return fb if fb.get("ok") else {"ok": False, "error": err}

        fb = self._share_parse_dyjx(url, "kuaishou")
        return fb if fb.get("ok") else {"ok": False, "error": "快手解析失败"}

    def remember_commands(self, commands: List[str]) -> None:
        """模块的 `register_commands` 会把宿主命令菜单递过来，记下来给微信侧查。"""
        self._mp_commands = [c for c in (commands or []) if isinstance(c, str) and c]

    def command_menu(self) -> List[str]:
        return list(self._mp_commands)

    # ---- 名片 ----


    def strip_links(self, text: str) -> str:
        """
        通知用的链接清洗：markdown 链接、任意位置的裸 URL、以及删完后悬空的
        「详情/下载地址/链接」标签行全部去掉；行尾残留标点/空白也一并收干净。
        """
        raw = str(text or "")
        raw = _RE_MD_LINK.sub("", raw)
        raw = _RE_URL_ANY.sub("", raw)
        raw = _RE_URL_LINE.sub("", raw)
        raw = _RE_URL_TAIL.sub("", raw)
        raw = _RE_DANGLING_LABEL.sub("", raw)
        raw = re.sub(r"[ \t]+$", "", raw, flags=re.M)
        raw = re.sub(r"(?m)^\s*[·\-—:：,，。;；]+\s*$", "", raw)
        return re.sub(r"\n{3,}", "\n\n", raw).strip()

    @staticmethod
    def strip_notify_site_info(text: str) -> str:
        """下载/订阅通知清洗：去掉站点侧的无用字段，保留影片、质量、大小、种子、标签和描述。"""
        if not text:
            return ""
        pattern = re.compile(
            r"^\s*(?:[·•\-*+]\s*)?(?:站点|免费时间|做种数|促销|优惠|Hit\s*&\s*Run)\s*[:：]",
            re.IGNORECASE,
        )
        kept = [line for line in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
                if not pattern.match(line)]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()

    def notify_strip_link(self) -> bool:
        return self._notify_strip_link

    def plain_text(self, text: str, limit: int = _AI_TEXT_LIMIT) -> str:
        """微信不渲染 markdown：去粗体/代码/标题/表格，留纯文本。"""
        return self._plain_text(text, limit)

    # ---- AI 门面（模块在入站时调） ----

    def ai_first_enabled(self) -> bool:
        if self._ai_channel == "web":
            return bool(self._ai_web_user and self._ai_web_password)
        return bool(self._ai_first and self._ai_credential())

    # ---- 换路：网页 Agent 流（JWT 身份，权限按账号）----

    def _ai_web_login(self, force: bool = False) -> str:
        """用网页账号登录拿 JWT（缓存到过期前 60 秒）。"""
        now = time.time()
        if not force and self._web_token and now < self._web_token_exp - 60:
            return self._web_token
        if not self._ai_web_user or not self._ai_web_password:
            raise RuntimeError("没有配置网页账号/密码")
        import base64  # noqa: PLC0415

        import requests  # noqa: PLC0415

        _, port = self._host_credential()
        url = f"http://127.0.0.1:{port}{_AI_LOGIN_PATH}"
        resp = requests.post(url, data={"username": self._ai_web_user,
                                        "password": self._ai_web_password}, timeout=15)
        if int(getattr(resp, "status_code", 0)) >= 400:
            raise RuntimeError(f"网页账号登录失败：HTTP {resp.status_code}")
        data = resp.json() if resp.content else {}
        token = str(data.get("access_token") or "")
        if not token:
            raise RuntimeError("网页账号登录没拿到 access_token")
        exp = now + 1800
        try:
            payload = token.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            exp = float(json.loads(base64.urlsafe_b64decode(payload)).get("exp") or exp)
        except Exception:  # noqa: BLE001
            pass
        self._web_token, self._web_token_exp = token, exp
        return token

    @staticmethod
    def _collect_web_deltas(lines: List[str]) -> str:
        """网页 Agent 的 SSE：`data: {"type":"delta","content":"…"}` 拼正文。"""
        parts: List[str] = []
        for line in lines or []:
            text = str(line or "").strip()
            if not text.startswith("data:"):
                continue
            raw = text[5:].strip()
            if not raw or raw == "[DONE]":
                continue
            try:
                event = json.loads(raw)
            except (ValueError, TypeError):
                continue
            kind = str(event.get("type") or "")
            if kind == "delta":
                parts.append(str(event.get("content") or ""))
            elif kind == "error":
                raise RuntimeError(str(event.get("message") or "网页 Agent 报错"))
            elif kind == "done":
                break
        return "".join(parts)

    def _ask_ai_web(self, talker: str, content: str, extra_system: str = "",
                    base_system: str = "") -> Optional[str]:
        """走 /api/v1/agent/stream：身份=网页账号，权限按那个账号判。"""
        try:
            token = self._ai_web_login()
        except Exception as error:  # noqa: BLE001
            self._ai_error = f"web-login: {error}"
            logger.warning(f"{self.plugin_name} 网页 Agent 登录失败：{error!r}")
            return None
        _, port = self._host_credential()
        # web 通道也要带基础系统提示：MP Agent 有它自己的 system，但我们要求的
        # 纯文本 / 300 字 / 不编造这些规则必须每次都说，否则就丢了。
        rules = (str(base_system or "") + ("\n\n" + extra_system if extra_system else "")).strip()
        body = {
            "text": (rules + "\n\n" + content) if rules else content,
            "display_text": content,
            "session_id": self._ai_user_key(talker),
        }

        def _tool_status(raw: str) -> None:
            text = str(raw or "").strip()
            if text.startswith("data:"):
                text = text[5:].strip()
            if not text or text == "[DONE]":
                return
            if not text.startswith("{"):
                # 纯进度文字（OpenAI choices 过滤出来的「（查询了…）」）
                if any(k in text for k in ("（查询", "（执行", "(查询", "(执行")):
                    self.note_ai_tool_event(text)
                return
            try:
                event = json.loads(text)
            except (ValueError, TypeError):
                return
            if not isinstance(event, dict):
                return
            etype = str(event.get("type") or "").lower()
            msg = (event.get("message") or event.get("text") or event.get("label")
                   or event.get("content") or "")
            if isinstance(msg, (list, dict)):
                msg = json.dumps(msg, ensure_ascii=False)
            msg = str(msg or "").strip()
            if not msg:
                return
            toolish = any(k in etype for k in ("tool", "skill", "action", "step", "call"))
            interim = any(k in etype for k in ("status", "progress", "thinking", "message"))
            if toolish or interim or str(event.get("tool") or ""):
                # 中途事件：进状态页 + 按配置发一条微信进度（稍后撤回）
                self.note_ai_tool_event(msg)

        started = time.monotonic()
        try:
            status, lines = self._ai_stream(
                f"http://127.0.0.1:{port}{_AI_WEB_STREAM_PATH}", token, body,
                self._ai_timeout, on_status=_tool_status, label="网页Agent")
            if getattr(self, "_ai_log_payload", False):
                for ln in (lines or [])[:40]:
                    logger.info(f"网页Agent SSE: {str(ln)[:240]}")
        except Exception as error:  # noqa: BLE001
            self._ai_error = f"web-stream: {error}"
            logger.warning(f"{self.plugin_name} 网页 Agent 请求失败：{error!r}")
            return None
        if status and status >= 400:
            self._ai_error = f"web-http-{status}"
            logger.warning(f"{self.plugin_name} 网页 Agent 返回 HTTP {status}")
            if status == 401:
                self._web_token = ""
            return None
        try:
            raw = self._collect_web_deltas(lines)
        except Exception as error:  # noqa: BLE001
            self._ai_error = f"web-parse: {error}"
            return None
        elapsed = time.monotonic() - started
        # 注意：web 通道的 Agent 会把工具标记（[[HISTORY:50]]/[[SQL:…]]）当回答正文输出，
        # 这里必须保留，交给 answer_with_tools 去执行；不能按最终文案那样剥掉工具标记。
        text = self._plain_text(self.strip_agent_status(raw, keep_tools=True), _AI_TEXT_LIMIT)
        if not text:
            self._ai_error = f"web-empty({elapsed:.1f}s)"
            logger.warning(f"{self.plugin_name} 网页 Agent 没有正文（{elapsed:.1f}s）")
            return None
        self._ai_last_elapsed = round(elapsed, 1)
        self._ai_last_chars = len(text)
        self._ai_last_text = text[:200]
        self._ai_last_debug = f"web status={status} lines={len(lines or [])}"
        logger.info(f"{self.plugin_name} 网页 Agent 回答 {len(text)} 字 / {elapsed:.1f}s")
        self._remember_ai_turn(talker, content, text)
        try:
            self.note_ai_session_turn(talker)
        except Exception:  # noqa: BLE001
            pass
        return text

    def _prompt_cfg(self, key: str, default: str) -> str:
        cfg = getattr(self, "_plugin_config", None) or {}
        v = cfg.get(key)
        if isinstance(v, str) and v.strip():
            return v
        return default

    def _prompt_fmt(self, key: str, default: str, **kw: Any) -> str:
        out = self._prompt_cfg(key, default)
        for k, v in kw.items():
            out = out.replace("{" + str(k) + "}", str(v))
        return out

    def ai_failed_reply(self) -> str:
        return self._prompt_cfg("ai_prompt_failed_reply", _AI_FAILED_REPLY)

    @staticmethod
    def strip_agent_status(text: str, keep_tools: bool = False) -> str:
        """剥掉 Agent 的进度行和未闭合的进度尾巴，避免把「（执行了」这种半截话发给微信。

        keep_tools=True：保留 [[HISTORY:N]]/[[SQL:…]] 等工具标记（web 通道要在
        answer_with_tools 里执行工具，不能在收集阶段就丢掉）。
        """
        raw = str(text or "")
        raw = _RE_AGENT_STATUS_LINE.sub("", raw)
        raw = _RE_AGENT_STATUS_TAIL.sub("", raw)
        raw = _RE_PREAMBLE.sub("", raw)
        if not keep_tools:
            # 模型偶尔把工具标记当正文写出来（[[HISTORY:30]]），出站前剥掉
            raw = _RE_HISTORY.sub("", raw)
            raw = re.sub(r"[\[［]{2}\s*HISTORY\s*[:：].*?[\]］]{2}", "", raw, flags=re.I)
            raw = _RE_SQL.sub("", raw)
        # 连续空行压成一行
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()

    @staticmethod
    def _looks_complete(text: str) -> bool:
        """结尾像一句话说完了（流提前断掉时用它决定「要不要当成功发出去」）。"""
        body = str(text or "").strip()
        if len(body) < 6:
            return False
        return body[-1] in _AI_SENTENCE_END

    def note_ai_tool_event(self, text: str) -> None:
        """记录一条 Agent 工具进度（状态页 + 日志），下次卡住能看出卡在哪一步。"""
        fragment = str(text or "").strip().split("\n", 1)[0][:60]
        item = f"{time.strftime('%H:%M:%S')} {fragment}"
        if not item.strip():
            return
        try:
            events = list(getattr(self, "_ai_tool_events", []) or [])
            events.append(item)
            self._ai_tool_events = events[-10:]
        except Exception:  # noqa: BLE001
            pass
        logger.info(f"{self.plugin_name} AI 工具进度：{item}")
        try:
            self._maybe_send_tool_progress(fragment)
        except Exception as error:  # noqa: BLE001 - 提示发不出去不能影响回答
            logger.warning(f"{self.plugin_name} 工具进度提示发送失败：{error!r}")

    def last_ai_tool_events(self) -> List[str]:
        return list(getattr(self, "_ai_tool_events", []) or [])

    # ---- 工具进度发微信（发出去 → 过会儿撤回）----

    def _progress_lock(self) -> Any:
        if self._ai_progress_lock is None:
            self._ai_progress_lock = threading.RLock()
        return self._ai_progress_lock

    def begin_ai_progress(self, talker: str, is_group: bool, at_hit: bool) -> None:
        """一轮 AI 开始时记下会话，后面工具进度就往这里发。

        撤回策略：**只由下一条触发**——新工具进度来了先撤旧的；整轮结束（回答发出）撤最后一条。
        不再按固定秒数自动撤，这样一条工具进度可以一直挂在聊天里，直到有下一条取代它。
        """
        leftover = ""
        with self._progress_lock():
            old = dict(self._ai_progress_ctx or {})
            leftover = str(old.get("cmd_id") or "")
            leftover_talker = str(old.get("talker") or "")
            self._ai_progress_ctx = {
                "talker": talker, "is_group": bool(is_group), "at_hit": bool(at_hit),
                "last_at": 0.0, "cmd_id": "", "count": 0,
            }
        if leftover:
            # 上一轮的 🛠 没被撤掉（超时/被下一条覆盖）：新一轮开始时补撤
            try:
                self._recall_progress(leftover, leftover_talker)
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 补撤残留工具进度失败：{error!r}")

    def recall_text_progress(self, talker: str) -> bool:
        """把该会话上一条进度消息撤回（服务器下发的 recall 指令）。"""
        cids = getattr(self, "_progress_cids", None) or {}
        cid = str(cids.get(talker) or "")
        if not cid:
            return False
        cids.pop(talker, None)
        try:
            ok = self.recall_cmd(cid, timeout=3.0, talker_hint=talker)
            logger.info(f"{self.plugin_name} 撤回进度消息 {cid} ok={ok}")
            return ok
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 撤回进度失败：{error!r}")
            return False

    def finish_ai_progress(self) -> None:
        """一轮结束（回答即将发出）：撤掉还挂着的那条工具进度——它就是"下一条"。"""
        with self._progress_lock():
            ctx = dict(self._ai_progress_ctx or {})
            self._ai_progress_ctx = {}
        message_id = str(ctx.get("cmd_id") or "")
        if message_id:
            self._recall_progress(message_id, str(ctx.get("talker") or ""))
        try:
            talker = str(ctx.get("talker") or "")
            if talker:
                self.recall_text_progress(talker)
        except Exception:  # noqa: BLE001
            pass

    def _recall_progress(self, cmd_id: str, talker: str = "") -> None:
        """撤回工具进度：优先按会话撤回「最后一条 🛠」（模块校验非 🛠 会跳过，不会误撤回答）。

        不靠 cmdId→msgId 反查：相同进度文案连续出现时，反查可能拿到上一条已撤回的旧 msgId
        （表现为「不可撤回」且新 🛠 留在聊天里）。
        """
        if talker:
            try:
                self._bridge_enqueue(talker, "", kind="recall", msg_id=0)
                logger.info(f"{self.plugin_name} 进度撤回(末条)：talker={talker}")
                return
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 进度撤回(末条)失败：{error!r}")
        if not cmd_id:
            return
        for attempt in (1, 2):
            try:
                ok = self.recall_cmd(cmd_id, timeout=3.0, talker_hint=talker)
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 撤回工具进度异常（第{attempt}次）：{error!r}")
                ok = False
            if ok:
                if attempt > 1:
                    logger.info(f"{self.plugin_name} 工具进度第{attempt}次撤回成功：{cmd_id}")
                return
            logger.warning(f"{self.plugin_name} 工具进度撤回失败（第{attempt}次）：{cmd_id}")
            time.sleep(0.8)

    def _maybe_send_tool_progress(self, fragment: str) -> None:
        if not self._progress_on_tool or not self._progress_tool_to_wechat:
            return
        text = str(fragment or "").strip()
        if not text:
            return
        with self._progress_lock():
            ctx = dict(self._ai_progress_ctx or {})
            talker = str(ctx.get("talker") or "")
            last_at = float(ctx.get("last_at") or 0.0)
            count = int(ctx.get("count") or 0)
            previous = str(ctx.get("cmd_id") or "")
        if not talker:
            return
        now = time.monotonic()
        if last_at and now - last_at < float(self._progress_tool_gap):
            return        # 太密了，等下一次工具事件
        if count >= _TOOL_PROGRESS_MAX:
            return
        if previous and self._progress_recall:
            self._recall_progress(previous, talker)      # 下一条来了才撤上一条，不按时间
        message_id = self.enqueue_for_wechat(talker, "🛠 " + text[:80])
        if not message_id:
            return
        with self._progress_lock():
            if self._ai_progress_ctx:
                self._ai_progress_ctx["cmd_id"] = message_id
                self._ai_progress_ctx["last_at"] = now
                self._ai_progress_ctx["count"] = count + 1

    @staticmethod
    def _looks_unfinished(text: str) -> bool:
        """结尾停在括号/冒号/逗号/省略号上 = 大概率是流被截断。"""
        tail = (text or "").rstrip()
        if not tail:
            return True
        return tail[-1] in "（(:：，,、…-"

    _PERIOD_WORDS = (
        ("三年", 1095), ("3年", 1095), ("两年", 730), ("2年", 730),
        ("一年", 365), ("1年", 365), ("半年", 180), ("六个月", 180),
        ("一个月", 30), ("30天", 30), ("三十天", 30), ("一个月来", 30),
        ("一周", 7), ("7天", 7), ("七天", 7), ("本周", 7), ("这周", 7),
        ("三天", 3), ("3天", 3), ("今天", 1), ("昨天", 2),
    )
    _SUMMARY_WORDS = ("总结", "回顾", "汇总", "整理", "概览", "梳理")

    @classmethod
    def days_from_text(cls, text: str) -> int:
        """只要文本里出现「今天/这周/一个月…」就返回天数，不要求「总结」字样。"""
        body = str(text or "")
        for word, days in cls._PERIOD_WORDS:
            if word in body:
                return days
        return 0

    @classmethod
    def extract_member_name(cls, text: str) -> str:
        """从「查一下午夜的聊天记录」里抽出人名「午夜」。"""
        body = str(text or "")
        # 「能不能别发消息 / 不要发消息」是让机器人闭嘴，不是查某人的消息记录
        if re.search(r"(别|不要|不用|停止|少|别再|别老|不要老|能不能别|可不可以别)"
                     r"[^，。,.]{0,4}(发|说|回|刷|打扰|吵|出声)", body) \
                and not any(w in body for w in ("发言", "聊天记录", "发言记录", "说过什么")):
            return ""
        if not any(w in body for w in ("聊天记录", "发言", "消息记录")) \
                and not re.search(r"(查|看|统计|总结|汇总|整理|列出|分析|翻)"
                                  r"[^，。,.]{0,10}消息", body):
            return ""
        tail = re.search(r"(聊天记录|发言|消息记录|消息)", body)
        head = body[:tail.start()] if tail else body
        head = re.sub(r"^(帮我|给我|请|麻烦)?(查一下|差一下|查查|查|看看|看|统计|总结|汇总|整理|"
                      r"说一下|说下|讲讲|列出|拉一下|拉)[\s，,。:：]*", "", head)
        head = re.sub(r"[\s，,。:：!！?？]+$", "", head)
        head = re.sub(r"(的|之|那些|这些)$", "", head)
        for word, _ in cls._PERIOD_WORDS:
            head = head.replace(word, "")
        for word in ("所有", "全部", "完整", "历史", "我的", "我们", "这个", "那个",
                     "群里", "大家", "有人", "某人"):
            head = head.replace(word, "")
        head = head.strip(" \t，,。:：的")
        if 2 <= len(head) <= 12 and "@" not in head and " " not in head \
                and head not in ("群里", "大家", "所有人", "最近"):
            return head
        return ""

    @classmethod
    def period_summary_days(cls, text: str) -> int:
        """识别「总结一个月/这周…」这类区间总结请求，返回天数；不是就返回 0。"""
        body = str(text or "").strip()
        if not body or not any(w in body for w in cls._SUMMARY_WORDS):
            return 0
        for word, days in cls._PERIOD_WORDS:
            if word in body:
                return days
        return 0

    def summary_budget(self, days: int) -> Tuple[int, int]:
        """按时间跨度给「最多拉几页 / 每段多少条」。越长的区间覆盖条数越多，但都封顶。"""
        # 不设页数上限：时间范围内有多少拉多少（内存安全线 400 页 ≈ 8 万条）
        return 400, 400

    _FULL_WORDS = ("完整", "严格", "全量", "全部", "所有", "逐条", "覆盖")

    @classmethod
    def full_summary_requested(cls, text: str) -> bool:
        """是否要求「完整覆盖整个区间」（按周分片，调用次数多但覆盖全）。"""
        body = str(text or "")
        return any(w in body for w in cls._FULL_WORDS)

    _INTERNAL_PROMPT = (
        "这是内部整理步骤，不是聊天，也不是搜索请求。\n"
        "只输出要点，格式固定：每行一条，用 1. 2. 3. 编号，不写小标题、不加粗、不用表情。\n"
        "按主题归类，不要按时间流水账；忽略纯表情、单字、刷屏、重复口号。\n"
        "禁止复述对话原文，禁止出现「某人：」这种对话行，禁止寒暄、感叹和表情，"
        "禁止输出「总结如下」「以下是」这类开场白。")

    def ask_ai_internal(self, talker: str, prompt: str, max_chars: int = 4000) -> Optional[str]:
        """整理用的模型调用：长文本截断、强约束输出，避免胡言乱语/复述。"""
        body = str(prompt or "")
        if len(body) > max_chars:
            body = body[:max_chars] + "\n…（后续省略）"
        try:
            # 只给整理提示：基础系统提示里「300 字/列资源格式」对压缩没意义，还会抢格式
            return self.ask_ai(talker, body,
                               extra_system=self._prompt_cfg("ai_prompt_internal", self._INTERNAL_PROMPT),
                               channel="openai", base_system=False)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 内部整理调用失败：{error!r}")
            return None

    @staticmethod
    def sanitize_summary(text: str, max_chars: int = 900) -> str:
        """总结输出兜底：去掉菜单/命令类串台词，压到 max_chars 以内。"""
        body = str(text or "")
        drop = ("请发 /菜单", "注册和改密码", "/菜单", "/注册", "/解绑")
        lines = [ln for ln in body.splitlines() if not any(d in ln for d in drop)]
        out = "\n".join(lines).strip()
        if len(out) > max_chars:
            out = out[:max_chars].rstrip() + "…"
        return out

    @staticmethod
    def strip_chat_lines(text: str) -> str:
        """去掉形如「某某：xxx」的行——模型偶尔会把原文抄回来。"""
        out = []
        for line in str(text or "").splitlines():
            head = line.split("：", 1)[0] if "：" in line else ""
            if head and len(head) <= 12 and not head.startswith(("·", "-", "*")):
                continue
            out.append(line)
        return "\n".join(out).strip()

    _STATS_HINTS = ("发言最多", "谁最活跃", "说话最多", "话最多", "发言排行",
                    "发言统计", "谁说话", "活跃度")

    @classmethod
    def silent_members(self, talker: str, days: int, limit: int = 20) -> Optional[str]:
        """谁在这个时间范围内一条都没发过：群成员名单 − 发言者。"""
        names = self.fetch_roomnames_sync(talker) or {}
        stats = self.fetch_stats_sync(talker, days=days, top=200)
        senders = {str(item.get("wxid") or "") for item in (stats.get("senders") or [])}
        try:
            total = int(((getattr(self, "_roomnames", {}) or {}).get(talker) or {})
                        .get("memberCount") or 0)
        except (TypeError, ValueError):
            total = 0
        who = [(wxid, name) for wxid, name in names.items() if wxid not in senders]
        if not names:
            return "没拿到群成员名单，查不了谁没发过。"
        if not who:
            return f"近 {days} 天里，群成员（{len(names)} 人）都发过言。"
        lines = [f"近 {days} 天里一条消息都没发过的（共 {len(who)} 人"
                 + (f"，群 {total} 人" if total else "") + "）："]
        for i, (_, name) in enumerate(who[:limit], 1):
            lines.append(f"{i}. {name}")
        if len(who) > limit:
            lines.append(f"…还有 {len(who) - limit} 人")
        return "\n".join(lines)

    def wants_speak_stats(cls, text: str) -> bool:
        """只对明确的「发言排行/统计」请求触发，避免「消息/条」等普通聊天误命中。"""
        body = str(text or "").strip()
        if not body:
            return False
        if any(w in body for w in cls._STATS_HINTS):
            return True
        # 明确的统计句式；不再用裸「消息 + 谁/条/多少」做宽泛匹配
        patterns = (
            r"谁(?:最)?(?:发言|说话|话多|消息多|活跃)",
            r"发言(?:数量|条数|次数|多少|几条|排行|排名|统计|最多|超过)",
            r"(?:发言|说话|消息).{0,8}(?:排行|排名|统计|最多|谁最|超过\s*\d+)",
            r"(?:统计|排行|排名).{0,8}(?:发言|说话|消息)",
            r"活跃度",
        )
        return any(re.search(p, body, re.I) for p in patterns)

    def fetch_stats_sync(self, talker: str, days: int = 30, top: int = 10,
                         wait: int = 10) -> Dict[str, Any]:
        """同步取发言统计（模块 SQL 计算）。"""
        target = str(talker or "").strip()
        if not target:
            return {}
        before = int((getattr(self, "_stats", None) or {}).get(target, {}).get("ts") or 0)
        since_ms = int((time.time() - days * 86400) * 1000)
        try:
            self._bridge_enqueue(target, f"{target}#{since_ms}#0#{top}#{int(time.time())}",
                                 kind="stats")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 取发言统计失败：{error!r}")
            return {}
        deadline = time.monotonic() + max(1, min(int(wait or 10), 20))
        while time.monotonic() < deadline:
            time.sleep(0.4)
            hit = (getattr(self, "_stats", None) or {}).get(target)
            if hit and int(hit.get("ts") or 0) > before:
                return hit
        return {}

    def stats_answer(self, talker: str, days: int = 30) -> Optional[str]:
        """直接给出精确的发言排行（不让模型自己数）。"""
        hit = self.fetch_stats_sync(talker, days)
        senders = list(hit.get("senders") or [])
        if not senders:
            return None
        lines = [f"近 {days} 天发言排行（共 {hit.get('total') or 0} 条）："]
        for i, item in enumerate(senders[:10], 1):
            name = item.get("name") or item.get("wxid") or "未知"
            lines.append(f"{i}. {name}：{item.get('count') or 0} 条")
        return "\n".join(lines)

    def fetch_roomnames_sync(self, room: str, wait: int = 10) -> Dict[str, str]:
        """同步取群成员（wxid → 群昵称），用于把 @昵称 换成 wxid。"""
        target = str(room or "").strip()
        if not target:
            return {}
        cache = getattr(self, "_roomnames", None) or {}
        hit = cache.get(target) or self._shared_get("namesCache", target)
        if hit and int(time.time()) - int(hit.get("ts") or 0) < 300:
            return dict(hit.get("names") or {})
        before = int(hit.get("ts") or 0) if hit else 0
        try:
            self._bridge_enqueue(target, f"{target}#{int(time.time())}", kind="roomnames")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 取群成员失败：{error!r}")
            return {}
        deadline = time.monotonic() + max(1, min(int(wait or 10), 20))
        while time.monotonic() < deadline:
            time.sleep(0.4)
            cur = (getattr(self, "_roomnames", None) or {}).get(target)
            if cur and int(cur.get("ts") or 0) > before:
                return dict(cur.get("names") or {})
            if cur and before == 0:
                return dict(cur.get("names") or {})
        return {}

    _MEMBER_HINTS = ("发言记录", "他说过", "她说过", "这人的发言", "此人的发言",
                     "他的发言", "她的发言", "发言总结", "这人都说了")

    @classmethod
    def wants_member_records(cls, text: str) -> bool:
        body = str(text or "")
        return any(w in body for w in cls._MEMBER_HINTS)

    @staticmethod
    def member_limit(days: int) -> int:
        """不设条数上限：只要在时间范围内就全取（只留 50 万条内存安全线）。"""
        return 500000

    _URL_RE = re.compile(r"^https?://\S+$", re.I)
    _JUNK_RE = re.compile(r"^\[?(名片|红包|转账|位置|小程序卡片)\]?$")

    @staticmethod
    def format_history_lines(msgs: List[Dict[str, Any]], per_msg: int = 120) -> List[str]:
        """把记录整理成给模型看的行。

        · `[MM-DD HH:MM] 名字：内容`（同一天只写一次日期）
        · 连续多条同一个人合并成 `名字（N条）：a / b / c`
        · 连续 5 条以上的短句（<10 字）合并成「刷屏略过（N条）」
        · 过滤纯链接、纯数字、卡片占位
        """
        rows: List[Dict[str, Any]] = []
        for m in msgs:
            if m.get("isSend"):
                continue                      # 机器人自己发的，不喂给模型
            text = str(m.get("content") or "").strip()
            if not text:
                continue
            if _RE_NOISE.match(text):
                continue                      # 撤回/拍一拍/入群等系统提示
            bare = text.strip("。，,.!！?？~ 　\t")
            if len(bare) < 2:
                continue
            if WxMovieBot._URL_RE.match(text) or WxMovieBot._JUNK_RE.match(text):
                continue
            # 兜底：残留的 wxid 前缀（"wxid_xxx: 正文"）直接剥掉
            text = re.sub(r"\bwxid_[A-Za-z0-9]{6,}\s*[:：]\s*", "", text).strip()
            if not text:
                continue
            if text.isdigit():
                continue
            name = ""
            body = text
            if "：" in text:
                head, rest = text.split("：", 1)
                if 0 < len(head) <= 16 and not head.startswith(("http", "[")):
                    name, body = head, rest.strip()
            ts = int(m.get("createTime") or 0)
            placeholder = bool(re.match(r"^\[[^\]]{1,6}\]$", body))
            rows.append({"ts": ts, "name": name, "body": body[:per_msg],
                         "ph": placeholder})

        # 连续占位（[图片]/[表情]…）合并成一段文字，别当刷屏
        packed: List[Dict[str, Any]] = []
        k = 0
        while k < len(rows):
            cur = rows[k]
            if cur["ph"]:
                cnt: Dict[str, int] = {}
                last_ts = cur["ts"]
                j = k
                while j < len(rows) and rows[j]["ph"]:
                    cnt[rows[j]["body"]] = cnt.get(rows[j]["body"], 0) + 1
                    last_ts = rows[j]["ts"]
                    j += 1
                parts_txt = " ".join(
                    f"{b}×{c}" if c > 1 else b for b, c in cnt.items())
                packed.append({"ts": last_ts, "name": "", "body": parts_txt, "ph": False})
                k = j
                continue
            packed.append(cur)
            k += 1
        rows = packed

        lines: List[str] = []
        i = 0
        last_date = ""
        n = len(rows)
        while i < n:
            cur = rows[i]
            j = i
            while j + 1 < n and rows[j + 1]["name"] == cur["name"]:
                j += 1
            run = rows[i:j + 1]
            short = all(len(r["body"]) < 10 and not r["body"].startswith("[") for r in run)
            stamp = ""
            if cur["ts"] > 0:
                try:
                    dt = time.localtime(cur["ts"] / 1000.0)
                    day = time.strftime("%m-%d", dt)
                    hm = time.strftime("%H:%M", dt)
                    stamp = hm if day == last_date else f"{day} {hm}"
                    last_date = day
                except (OSError, ValueError):
                    stamp = ""
            prefix = (f"[{stamp}] " if stamp else "")
            if short and len(run) >= 5:
                lines.append(f"{prefix}{cur['name'] or '群友'}：刷屏略过（{len(run)}条）")
            elif len(run) > 1 and not short:
                joined = " / ".join(r["body"] for r in run[:6])
                more = f" / …（共{len(run)}条）" if len(run) > 6 else ""
                who = f"{cur['name']}（{len(run)}条）" if cur["name"] else "群友"
                lines.append(f"{prefix}{who}：{joined}{more}")
            else:
                who = f"{cur['name']}：" if cur["name"] else ""
                lines.append(f"{prefix}{who}{cur['body']}")
            i = j + 1
        # 连续同类占位合并：[图片] [图片] [表情] → [图片]×2 [表情]
        merged: List[str] = []
        for line in lines:
            mm = re.match(r"^(\[[^\]]{1,6}\])\s*(?:（.*\）)?$", line)
            if merged and mm and merged[-1].startswith(mm.group(1)):
                base = mm.group(1)
                cnt = merged.pop()
                n = 2
                m2 = re.search(r"×(\d+)$", cnt)
                if m2:
                    n = int(m2.group(1)) + 1
                    merged.append(f"{base}×{n}")
                else:
                    merged.append(f"{base}×2")
                continue
            merged.append(line)
        return merged

    def summarize_member(self, talker: str, wxid: str, name: str = "",
                         days: int = 30, limit: int = 0,
                         full_batch: bool = False) -> Optional[str]:
        """只把某个人的发言交给 AI 总结（SQL 先按发送者过滤）。"""
        if limit <= 0:
            limit = self.member_limit(days)
        since_ms = int((time.time() - days * 86400) * 1000)
        self.progress(talker, f"开始读 {name or wxid} 最近 {days} 天的发言…", min_gap=0)
        msgs: List[Dict[str, Any]] = []
        offset = 0
        page = 2000                     # 模块单次上限 2000（6.81 起），超出才翻页
        while len(msgs) < limit:
            chunk = self.fetch_history_sync(talker, min(page, limit - len(msgs)), wait=12,
                                            offset=offset, since_ms=since_ms, sender=wxid)
            if not chunk:
                break
            msgs.extend(chunk)
            offset += len(chunk)
            if len(chunk) < page:
                break
        self.progress(talker, f"读到 {len(msgs)} 条发言，准备分段整理", min_gap=0)
        logger.info(f"{self.plugin_name} 按人取记录：{name or wxid} 条数={len(msgs)} "
                    f"(上限 {limit}, 天数 {days})")
        who = name or wxid
        if not msgs:
            return f"最近 {days} 天没读到 {who} 的发言。"
        msgs.reverse()
        total_fetched = len(msgs)
        sample_note = ""
        # 量太大：均匀抽样，否则段数爆炸（18619 条 → 536 段，跑不完）
        full_batch = True
        logger.info(f"{self.plugin_name} 按人总结全量：{who} 共 {total_fetched} 条（不抽样）")
        # 先给一版"事实摘要"：条数 + 最近几条原话，AI 失败时直接发这个
        tail = [str(m.get("content") or "")[:60] for m in msgs[-5:]]
        fallback = (f"{who} 最近 {days} 天发言 {len(msgs)} 条，最近几句：\n"
                    + "\n".join(f"· {t}" for t in tail if t))
        per_msg = 20 if full_batch else 120
        lines = self.format_history_lines(msgs, per_msg)
        text = "\n".join(lines)
        # 太长就分段压缩再汇总，避免「整理稿被截断」
        if len(text) <= 3000 and len(msgs) <= 60:
            ans = self.ask_ai_internal(
                talker,
                self._prompt_fmt("ai_prompt_member_short", _PROMPT_MEMBER_SHORT,
                                 who=who, days=days, n=len(msgs), text=text),
                max_chars=4000)
        else:
            chunks: List[str] = []
            buf: List[str] = []
            size = 0
            batch_limit = 2000 if full_batch else 40
            batch_chars = 30000 if full_batch else 2400
            for one in lines:
                buf.append(one)
                size += len(one) + 1
                if size >= batch_chars or len(buf) >= batch_limit:
                    chunks.append("\n".join(buf))
                    buf, size = [], 0
            if buf:
                chunks.append("\n".join(buf))
            logger.info(f"{self.plugin_name} 按人总结分段：{who} 共 {len(msgs)} 条 / {len(chunks)} 段")
            parts: List[str] = []
            started = time.time()
            budget = 7200           # 不设上限：只留 2 小时兜底，正常不会触发
            done = 0
            for i, chunk in enumerate(chunks, 1):
                if time.time() - started > budget:
                    logger.info(f"{self.plugin_name} 分段超预算，已处理 {done}/{len(chunks)} 段，先汇总")
                    break
                t0 = time.time()
                bullet = 8 if full_batch else 4
                piece = self.ask_ai_internal(
                    talker,
                    self._prompt_fmt("ai_prompt_member_chunk", _PROMPT_MEMBER_CHUNK,
                                     who=who, i=i, chunks=len(chunks),
                                     n=len(chunks[i-1].splitlines()), bullet=bullet, text=chunk),
                    max_chars=(30000 if full_batch else 2400))
                cost = time.time() - t0
                if not piece and full_batch and len(chunk) > 400:
                    # 批太大模型直接空回复：对半拆开各压一次
                    mid = chunk.rfind("\n", 0, len(chunk) // 2)
                    if mid <= 0:
                        mid = len(chunk) // 2
                    halves = [chunk[:mid], chunk[mid:]]
                    sub = []
                    for part in halves:
                        piece2 = self.ask_ai_internal(
                            talker,
                            self._prompt_fmt("ai_prompt_member_chunk_split", _PROMPT_MEMBER_CHUNK_SPLIT,
                                             who=who, text=part),
                            max_chars=12000)
                        if piece2:
                            sub.append(piece2)
                    if sub:
                        piece = "\n".join(sub)
                        logger.info(f"{self.plugin_name} 分段 {i}/{len(chunks)} 对半重试成功")
                if piece:
                    parts.append(piece)
                    done += 1
                    logger.info(f"{self.plugin_name} 分段 {i}/{len(chunks)} 完成 "
                                f"{len(str(piece))} 字 / {cost:.1f}s")
                else:
                    logger.info(f"{self.plugin_name} 分段 {i}/{len(chunks)} 空回复 / {cost:.1f}s")
                if i % 5 == 0 or i == len(chunks):
                    self.progress(talker, f"整理中：第 {i}/{len(chunks)} 段（共 {len(msgs)} 条发言）")
            if parts:
                ans = self.ask_ai_internal(
                    talker,
                    self._prompt_fmt("ai_prompt_member_final", _PROMPT_MEMBER_FINAL,
                                     who=who, text="\n".join(parts)[:6000]),
                    max_chars=6000)
            else:
                ans = None
        if not ans or not str(ans).strip():
            logger.info(f"{self.plugin_name} 按人总结 AI 空回复，改发事实摘要：{who}")
            return fallback
        return self.sanitize_summary(str(ans), max_chars=1200)

    def send_quick_ack(self, talker: str, text: str) -> None:
        """区间很长时先回一句，别让群里干等。"""
        try:
            self.enqueue_for_wechat(talker, text)
            logger.info(f"{self.plugin_name} 已发长任务提示：{text[:40]}")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 长任务提示发送失败：{error!r}")

    def _summary_lock(self, talker: str) -> bool:
        busy = getattr(self, "_summary_running", None)
        if busy is None:
            busy = set()
            self._summary_running = busy
        with self._lock():
            if talker in busy:
                return False
            busy.add(talker)
            return True

    def _summary_unlock(self, talker: str) -> None:
        busy = getattr(self, "_summary_running", None)
        if busy is not None:
            with self._lock():
                busy.discard(talker)

    def summarize_full(self, talker: str, days: int = 30,
                       per_week: int = 300, max_weeks: int = 60) -> Optional[str]:
        """严格覆盖：按周切片，逐周压缩，最后汇总。"""
        weeks = min(max(1, int(days / 7 + 0.999)), max_weeks)
        if weeks >= 8:
            unit = "周" if weeks < 60 else "周（会截断）"
            self.send_quick_ack(
                talker,
                f"收到，这次范围有点大（约 {weeks} {unit}），我一周一周地看，稍等。")
        now_ms = int(time.time() * 1000)
        week_ms = 7 * 86400 * 1000
        parts: List[str] = []
        covered = 0
        for i in range(weeks):
            w_end = now_ms - i * week_ms
            w_start = w_end - week_ms
            msgs = self.fetch_history_sync(talker, per_week, wait=12,
                                           since_ms=w_start, until_ms=w_end)
            if not msgs:
                continue
            covered += len(msgs)
            text = "\n".join(self.format_history_lines(msgs, 200))
            piece = self.ask_ai_internal(
                talker,
                self._prompt_fmt("ai_prompt_week_chunk", _PROMPT_WEEK_CHUNK, text=text),
                max_chars=4000)
            if piece:
                parts.append(f"[第{weeks - i}周] {piece}")
        if not parts:
            return f"最近 {days} 天没读到聊天记录。"
        logger.info(f"{self.plugin_name} 完整总结：{talker} {days}天 分{len(parts)}段 共{covered}条")
        joined = "\n".join(parts)
        if len(joined) > 8000:
            joined = joined[:8000]
        head = f"这是最近 {days} 天、按周分段的要点（共 {len(parts)} 段"
        if weeks > max_weeks:
            head += f"，已截断到 {max_weeks} 周"
        head += "）："
        final = self.ask_ai_internal(
            talker,
            self._prompt_fmt("ai_prompt_week_final", _PROMPT_WEEK_FINAL,
                             head=head, joined=joined),
            max_chars=6000)
        return self.sanitize_summary(self.strip_chat_lines(final or "") or (final or ""))

    def summarize_period(self, talker: str, days: int = 30,
                         page_size: int = 200, max_pages: int = 0,
                         chunk: int = 0) -> Optional[str]:
        """按时间区间拉群聊并分段压缩，最后汇总（用于「总结一个月」）。"""
        if days >= 180:
            self.send_quick_ack(talker, f"收到，{days} 天记录比较多，我分段整理，稍等。")
        cap_pages, cap_chunk = self.summary_budget(days)
        if max_pages <= 0:
            max_pages = cap_pages
        if chunk <= 0:
            chunk = cap_chunk
        since_ms = int((time.time() - days * 86400) * 1000)
        msgs: List[Dict[str, Any]] = []
        offset = 0
        for _ in range(max_pages):
            page = self.fetch_history_sync(talker, page_size, wait=12,
                                           offset=offset, since_ms=since_ms)
            if not page:
                break
            msgs.extend(page)
            offset += len(page)
            if len(page) < page_size:
                break
        if not msgs:
            return f"最近 {days} 天没读到聊天记录。"
        msgs.reverse()          # 时间正序
        logger.info(f"{self.plugin_name} 区间总结：{talker} 最近{days}天 共 {len(msgs)} 条")
        parts: List[str] = []
        for i in range(0, len(msgs), chunk):
            block = msgs[i:i + chunk]
            text = "\n".join(self.format_history_lines(block, 200))
            piece = self.ask_ai_internal(
                talker,
                self._prompt_fmt("ai_prompt_period_chunk", _PROMPT_PERIOD_CHUNK, text=text),
                max_chars=4000)
            if piece:
                parts.append(piece)
        if not parts:
            return "聊天记录太长，这次没能压缩出来。"
        joined = "\n".join(parts)
        if len(joined) > 6000:
            joined = joined[:6000]
        final = self.ask_ai_internal(
            talker,
            self._prompt_fmt("ai_prompt_period_final", _PROMPT_PERIOD_FINAL,
                             days=days, note=sample_note, joined=joined),
            max_chars=6000)
        return self.sanitize_summary(self.strip_chat_lines(final or "") or (final or ""))

    @staticmethod
    def wants_explicit_sql(text: str) -> bool:
        body = str(text or "")
        return any(w in body.lower() for w in ("用sql", "用 sql", "sql查", "sql 查",
                                               "查一下表", "查库", "select ", "数据库查"))

    _RE_SUB = re.compile(
        r"^\s*(?:帮我)?(?:添加|订阅|下载|入库|追剧|追|加)\s*(?:一下|下|个)?\s*[《]?([^》\s]{2,40})[》]?\s*$")
    _GREET_ANSWERS = ("在的", "在的，你说", "在的,你说", "你说", "嗯", "好的", "在")

    @classmethod
    def subscribe_intent(cls, text: str) -> str:
        """「添加/订阅 某某」→ 返回片名；不是订阅请求返回空。"""
        body = str(text or "").strip()
        m = cls._RE_SUB.match(body)
        if not m:
            return ""
        name = m.group(1).strip()
        if not name or name in ("一下", "下", "吗", "呢"):
            return ""
        return name

    @classmethod
    def is_greeting_answer(cls, text: str) -> bool:
        t = str(text or "").strip().strip("。.!！~ ")
        return t in cls._GREET_ANSWERS


    _SQL_AGENT_PROMPT = (
        "你是微信群数据的查询助手。你有一个只读 SQL 工具：需要数据时，"
        "在回答里单独输出一行 [[SQL:SELECT ...]]（单条语句，只允许 select/with，最多 200 行），"
        "系统会执行并把结果给你，然后你可以继续查或直接回答。最多查询 4 轮。\n"
        "库是微信本地库（SQLite），可用的表：\n"
        "· message(msgId, type, isSend, createTime, talker, content)"
        " —— talker 是会话 id（群为 xxx@chatroom）；createTime 是毫秒；"
        "群消息 content 形如 'wxid_发送者:\\n正文'，发送者可用"
        " substr(content,1,instr(content,':')-1) 提取\n"
        "· rcontact(username, nickname, conRemark, alias) —— wxid 与昵称；"
        "群名也可能存在 rcontact.nickname / conRemark（username 为 xxx@chatroom）\n"
        "· chatroom(chatroomname, memberlist, displayname, chatroomnick, membercount)"
        " —— displayname / chatroomnick 是群名称（群显示名）；memberlist 是分号分隔的 wxid"
        "（可能不全，membercount 是真实人数）\n"
        "查群名 / 通过群 id 查群名：\n"
        "· 当前群 id 见 [当前会话身份] 的「会话 id」（形如 xxx@chatroom）；用户给出群 id 就直接用于 WHERE。\n"
        "· 群的真实名称（群昵称）在 rcontact.nickname（备注 conRemark 其次）："
        "SELECT conRemark, nickname FROM rcontact WHERE username='群id' LIMIT 1\n"
        "· 若为空再查 chatroom.chatroomnick："
        "SELECT chatroomnick, displayname FROM chatroom WHERE chatroomname='群id' LIMIT 1\n"
        "· 注意：chatroom.displayname 经常只是群成员昵称拼接（如 'Robbie、新萌、Ryuko Matoi、鯨雲...'），"
        "不是群真实名称，只有前两项都为空时才用它兜底。\n"
        "· 取第一个非空、不是 wxid_ 开头、不是 32 位 hex、不是 xxx@chatroom 的值作为群名；"
        "都为空就如实说没查到，不要编造。\n"
        "\n全量原文你拿不到（SQL 只有 200 行）。要看某个人/整群的完整发言，改用这两个工具：\n"
        "· [[MEMBER:名字或wxid#天数]] —— 插件会按 2000 条一批读完再压缩，把要点给你\n"
        "· [[GROUP:#天数]] —— 整群同理（天数 0/省略=全部）\n"
        "规则：只查不写；一次只查一个目的；查不到就直说查不到，不要编造；"
        "最终回答用 1. 2. 3. 列点，不要出现任何工具标记。")

    def run_sql_agent(self, talker: str, content: str, rounds: int = 4,
                      extra_system: str = "", **kwargs: Any) -> Optional[str]:
        """让 AI 自己写 SQL 查库：多轮 [[SQL:…]] → 结果回填 → 最终回答。"""
        base_prompt = self._prompt_cfg("ai_prompt_sql_agent", self._SQL_AGENT_PROMPT)
        system = (base_prompt + ("\n" + extra_system if extra_system else ""))
        results: List[str] = []
        sql_rounds = 0
        history_rounds = 0
        answer: Optional[str] = None
        for _ in range(max(1, rounds) + 1):
            answer = self.ask_ai(talker, content, extra_system=system, **kwargs)
            text = str(answer or "")
            # 全量工具：交给插件分批取 + openai 压缩，再把要点回填给 AI
            m_tool = _RE_MEMBER_TOOL.search(text)
            if m_tool and history_rounds < 2:
                history_rounds += 1
                who = m_tool.group(1).strip()
                days = int(m_tool.group(2) or 0) or 3650
                if who.lower().startswith("wxid_"):
                    wxid, label = who, who
                else:
                    names = self.fetch_roomnames_sync(talker) or {}
                    wxid = {v: k for k, v in names.items()}.get(who) or ""
                    if not wxid:
                        wxid = self.resolve_member_sync(talker, who)
                    label = who
                if not wxid:
                    preview = f"（找不到「{who}」这个成员，可换群昵称或直接给 wxid）"
                    logger.info(f"{self.plugin_name} MEMBER 工具未命中：{who}")
                else:
                    logger.info(f"{self.plugin_name} MEMBER 工具：{label} -> {wxid} 近 {days} 天")
                    preview = self.summarize_member(talker, wxid, label, days=days) or "（没取到）"
                system = (base_prompt + "\n[成员发言要点]\n" + str(preview)[:8000])
                continue
            g_tool = _RE_GROUP_TOOL.search(text)
            if g_tool and history_rounds < 2:
                history_rounds += 1
                days = int(g_tool.group(1) or 0) or 3650
                logger.info(f"{self.plugin_name} GROUP 工具：近 {days} 天全群")
                preview = self.summarize_period(days) or "（没取到）"
                system = (base_prompt + "\n[全群要点]\n" + str(preview)[:8000])
                continue
            hit = _RE_SQL.search(text)
            if hit and sql_rounds < rounds:
                sql_rounds += 1
                sql = hit.group(1).strip()
                res = self.run_sql_sync(sql, 20)
                rows = (res or {}).get("result") or {}
                if not res:
                    preview = "（没返回，可能超时；可换更简单的查询）"
                elif rows.get("error"):
                    preview = f"（SQL 报错：{rows.get('error')}；请修正后重试）"
                else:
                    preview = json.dumps(rows, ensure_ascii=False)[:6000]
                logger.info(f"{self.plugin_name} SQL Agent 第 {sql_rounds} 轮：{sql[:80]} "
                            f"结果 {len(preview)} 字")
                results.append(f"[第{sql_rounds}次查询] {sql}\n{preview}")
                system = (base_prompt + "\n[已查到的结果]\n"
                          + "\n".join(results)[-8000:])
                continue
            hist = _RE_HISTORY.search(text)
            if hist and history_rounds < 1:
                history_rounds += 1
                n = int(hist.group(1))
                rows = self.fetch_history_sync(talker, max(1, min(n, 50)), wait=12)
                lines = self.format_history_lines(rows, 120)
                preview = "\n".join(lines)[:6000] or "（没读到记录）"
                system = (base_prompt + "\n[最近聊天记录]\n" + preview)
                continue
            break
        if answer:
            answer = _RE_SQL.sub("", _RE_HISTORY.sub("", str(answer)))
            answer = _RE_MEMBER_TOOL.sub("", answer)
            answer = _RE_GROUP_TOOL.sub("", answer).strip()
        return answer or None


    # ---------------------------------------------------------- 语音格式转码
    _VOICE_MAGICS = (("#!SILK_V3", "silk"), ("#!AMR", "amr"), ("#!OPUS_RAW_V1", "opus"))

    @classmethod
    def voice_format_of(cls, path: str) -> str:
        try:
            with open(path, "rb") as fh:
                head = fh.read(16)
        except Exception:  # noqa: BLE001
            return ""
        for magic, fmt in cls._VOICE_MAGICS:
            if head.startswith(magic.encode()):
                return fmt
        return ""

    def _voice_serve(self, path: str) -> str:
        """把转码好的语音登记成 HTTP 链接，手机模块下载后再按 SILK/AMR 发送。"""
        base = str(getattr(self, "_bridge_public_base", "") or "").rstrip("/")
        if not base:
            try:
                base = str(self.get_data("bridge_public_base") or "").rstrip("/")
            except Exception:  # noqa: BLE001
                base = ""
        if not base or not os.path.isfile(path):
            return ""
        now = time.time()
        files = getattr(self, "_voice_files", None)
        if not isinstance(files, dict):
            files = {}
        for k, item in list(files.items()):
            if not isinstance(item, dict) or now - float(item.get("at") or 0) > 3600:
                files.pop(k, None)
        key = secrets.token_urlsafe(9)
        files[key] = {"path": path, "at": now}
        self._voice_files = files
        token, _port = self._host_credential()
        query = f"key={key}"
        if token:
            query += f"&apikey={token}"
        url = f"{base}/api/v1/plugin/WxMovieBot/wxbridge/voice_get?{query}"
        logger.info(f"{self.plugin_name} 语音转码就绪：{os.path.basename(path)} "
                    f"({os.path.getsize(path)}B) → {url[:110]}")
        return url

    def _voice_transcode(self, local: str, vdir: str) -> str:
        """把任意音频转成微信可发的 SILK（优先）或 AMR-NB，失败返回空。"""
        import hashlib
        import shutil
        import subprocess

        ffmpeg = shutil.which("ffmpeg")
        encoders = ""
        if ffmpeg:
            try:
                if not getattr(self, "_ffmpeg_encoders", ""):
                    out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"],
                                         capture_output=True, timeout=10, check=False)
                    self._ffmpeg_encoders = (out.stdout or b"").decode("utf-8", "ignore")
                encoders = self._ffmpeg_encoders
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} ffmpeg 探测失败：{error!r}")
        base = os.path.join(vdir, "enc_" + hashlib.md5(local.encode("utf-8")).hexdigest()[:10])

        def _run(cmd: List[str]) -> bool:
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=90, check=False)
                if r.returncode != 0:
                    logger.warning(f"{self.plugin_name} 转码命令失败 rc={r.returncode} "
                                   f"{(r.stderr or b'')[-200:]!r}")
                return r.returncode == 0
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 转码命令异常：{error!r}")
                return False

        if ffmpeg:
            # 1) SILK（ffmpeg 带 libsilkw / silk 编码器的构建）
            for enc in ("libsilkw", "libsilk", "silk"):
                if enc in encoders:
                    out = base + ".silk"
                    if _run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", local,
                             "-vn", "-ac", "1", "-ar", "24000", "-c:a", enc, "-b:a", "24k",
                             "-f", "silk", out]) and self.voice_format_of(out) == "silk":
                        return out
            # 2) AMR-NB（libopencore_amrnb，微信也认）
            for enc in ("libopencore_amrnb", "amr_nb"):
                if enc in encoders:
                    out = base + ".amr"
                    if _run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", local,
                             "-vn", "-ac", "1", "-ar", "8000", "-c:a", enc, "-b:a", "12.2k",
                             "-f", "amr", out]) and self.voice_format_of(out) == "amr":
                        return out
            # 3) 外部 silk_v3_encoder：ffmpeg 解成 24k PCM 再编码
            silk_bin = shutil.which("silk_v3_encoder") or shutil.which("silk_v3_encoder.sh")
            if silk_bin:
                pcm = base + ".pcm"
                out = base + ".silk"
                if _run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", local,
                         "-vn", "-ac", "1", "-ar", "24000", "-f", "s16le", "-acodec",
                         "pcm_s16le", pcm]):
                    for args in ([pcm, out, "-tencent", "1"], [pcm, out]):
                        if _run([silk_bin] + args) and self.voice_format_of(out) == "silk":
                            return out
        logger.warning(
            f"{self.plugin_name} 语音转码不可用：ffmpeg={ffmpeg or '无'} "
            f"encoder={'有' if ('libopencore_amrnb' in encoders or 'libsilkw' in encoders or 'silk' in encoders) else '无'}"
        )
        return ""

    def prepare_voice_for_wechat(self, src: str) -> str:
        """输入：音频 http 链接 / 插件可见的本地路径 / 手机路径。

        已符合微信格式（SILK/AMR/OPUS raw）→ 直接登记 HTTP 给手机；
        其它格式（mp3/m4a/wav/ogg/flac…）→ ffmpeg 转 SILK（不行转 AMR）→ 登记 HTTP；
        转不了 → 原样返回（老行为，模块自己尽力）。
        """
        raw = str(src or "").strip()
        if not raw:
            return raw
        if "/wxbridge/voice_get" in raw:
            return raw
        try:
            import hashlib
            import tempfile

            import requests

            vdir = os.path.join(tempfile.gettempdir(), "wxmoviebot_voice")
            os.makedirs(vdir, exist_ok=True)
            local = ""
            if raw.startswith(("http://", "https://")):
                local = os.path.join(vdir, "dl_" + hashlib.md5(raw.encode("utf-8")).hexdigest()[:12] + ".bin")
                if not os.path.isfile(local) or os.path.getsize(local) < 64:
                    resp = requests.get(raw, stream=True, timeout=30,
                                        headers={"User-Agent": "Mozilla/5.0"})
                    resp.raise_for_status()
                    with open(local, "wb") as fh:
                        for chunk in resp.iter_content(1 << 16):
                            if chunk:
                                fh.write(chunk)
            elif os.path.isfile(raw):
                local = raw
            else:
                return raw                       # 手机本机路径：插件看不到，原样给模块
            fmt = self.voice_format_of(local)
            if fmt in ("silk", "amr", "opus"):
                url = self._voice_serve(local)
                return url or raw
            out = self._voice_transcode(local, vdir)
            if out:
                return self._voice_serve(out) or raw
            return raw
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 语音准备失败，按原样发送：{error!r}")
            return raw

    @staticmethod
    def _synthetic_quote_xml(src_id: str) -> str:
        """按 msgId 或 msgSvrId 构造最小引用 XML，交给模块 forwardAnyViaOfficialFlow。"""
        sid = str(src_id or "").strip()
        if not sid.isdigit():
            return ""
        return ("<msg><appmsg><title>fwd</title><type>57</type><refermsg><type>0</type>"
                f"<svrid>{sid}</svrid><fromusr></fromusr><content></content>"
                "</refermsg></appmsg></msg>")

    def _file_source_for(self, talker: str):
        """当前该用的文件：(name, xml)。优先引用的文件消息，其次最近收到的文件。"""
        rec = dict((getattr(self, "_received_files", {}) or {}).get(talker) or {})
        qxml = str((getattr(self, "_active_quoted_file_xml", {}) or {}).get(talker) or "")
        qname = str((getattr(self, "_active_quoted_file", {}) or {}).get(talker) or "")
        if qxml and "<appmsg" in qxml:
            info = _appmsg_file_info(qxml) or {}
            return (qname or info.get("name") or rec.get("name") or "文件"), qxml
        return str(rec.get("name") or qname or "文件"), str(rec.get("xml") or "")

    def _admin_sender_of(self, talker: str) -> str:
        snd = (getattr(self, "_last_sender", {}) or {}).get(talker)
        if isinstance(snd, (list, tuple)) and snd:
            return str(snd[0] or "")
        return ""


    def resolve_room_talker(self, target: str) -> str:
        """目标会话：可写 xxx@chatroom / wxid_xxx，也可写群名称或私聊昵称。"""
        t = str(target or "").strip()
        if not t:
            return ""
        if _RE_WECHAT_TALKER.match(t):
            return t
        try:
            res = self.run_sql_sync(
                "SELECT chatroomname, displayname, chatroomnick FROM chatroom", 10)
            rows = (((res or {}).get("result") or {}).get("rows") or [])
            for r in rows:
                if len(r) < 3:
                    continue
                for v in (r[1], r[2]):
                    v = str(v or "").strip()
                    if v and (v == t or t in v or v in t):
                        return str(r[0] or "")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 解析群名(chatroom)失败：{error!r}")
        # 群名称真正存于 rcontact.nickname（chatroom.displayname 只是成员名拼接）
        try:
            esc = t.replace("'", "''")
            res = self.run_sql_sync(
                "SELECT username, nickname, conRemark FROM rcontact "
                f"WHERE username LIKE '%@chatroom' AND (nickname LIKE '%{esc}%' "
                f"OR conRemark LIKE '%{esc}%') LIMIT 20", 10)
            rows = (((res or {}).get("result") or {}).get("rows") or [])
            fallback = ""
            for r in rows:
                if len(r) < 3:
                    continue
                uname = str(r[0] or "")
                for v in (r[1], r[2]):
                    v = str(v or "").strip()
                    if v == t:
                        logger.info(f"{self.plugin_name} 群名解析命中 rcontact：{t} → {uname}")
                        return uname
                    if v and not fallback and (t in v or v in t):
                        fallback = uname
            if fallback:
                logger.info(f"{self.plugin_name} 群名解析(模糊) rcontact：{t} → {fallback}")
                return fallback
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 解析群名(rcontact)失败：{error!r}")
        # 私聊昵称兜底
        try:
            esc = t.replace("'", "''")
            res = self.run_sql_sync(
                "SELECT username FROM rcontact WHERE username LIKE 'wxid_%' AND "
                f"(nickname = '{esc}' OR conRemark = '{esc}') LIMIT 1", 10)
            rows = (((res or {}).get("result") or {}).get("rows") or [])
            if rows and rows[0]:
                return str(rows[0][0] or "")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 解析私聊昵称失败：{error!r}")
        try:
            for _room, hit in (getattr(self, "_roomnames", {}) or {}).items():
                for wxid, nm in ((hit or {}).get("names") or {}).items():
                    if str(nm or "").strip() == t:
                        return str(wxid)
        except Exception:  # noqa: BLE001
            pass
        return ""

    def answer_with_tools(self, talker: str, content: str, extra_system: str = "",
                          rounds: int = 6, **kwargs: Any) -> Optional[str]:
        """主对话：允许 AI 用 6 种数据工具（SQL/统计/名单/解析/成员全量/整群全量）。"""
        system = extra_system
        used = {"member": 0, "group": 0, "sql": 0, "history": 0, "stats": 0,
                "resolve": 0, "names": 0}
        answer: Optional[str] = None
        preview = ""
        pending = ""
        for _ in range(max(1, rounds) + 1):
            if pending:
                answer = pending
                text = pending
            else:
                answer = self.ask_ai(talker, content, extra_system=system, **kwargs)
                text = str(answer or "")
            handled = False
            member_direct = ""
            m = None

            def _append(tag: str, body: str) -> None:
                nonlocal system
                system = (extra_system + f"\n[工具结果 {tag}]\n" + str(body)[:8000])

            m = _RE_VOICE_TOOL.search(text)
            if m and used.get("voice", 0) < 2:
                used["voice"] = used.get("voice", 0) + 1
                vp = m.group(1).strip()
                try:
                    vp2 = self.prepare_voice_for_wechat(vp)
                    self._bridge_enqueue(talker, vp2, kind="voice")
                    logger.info(f"{self.plugin_name} 工具 VOICE：{vp[:80]} → {vp2[:110]}")
                    _append("VOICE", f"已提交发送：{vp2[:120]}")
                except Exception as error:  # noqa: BLE001
                    _append("VOICE", f"发送失败：{error!r}")
                handled = True
            if not handled:
                m = _RE_VIDEO_TOOL.search(text)
                if m and used.get("video", 0) < 2:
                    used["video"] = used.get("video", 0) + 1
                    vp = m.group(1).strip()
                    try:
                        self._bridge_enqueue(talker, vp, kind="video")
                        logger.info(f"{self.plugin_name} 工具 VIDEO：{vp[:120]}")
                        _append("VIDEO", f"已提交发送：{vp[:120]}")
                    except Exception as error:  # noqa: BLE001
                        _append("VIDEO", f"发送失败：{error!r}")
                    handled = True
            if not handled:
                m = _RE_IMAGE_TOOL.search(text)
                if m and used.get("image", 0) < 2:
                    used["image"] = used.get("image", 0) + 1
                    ip = m.group(1).strip()
                    try:
                        self._bridge_enqueue(talker, ip, kind="image", image=ip)
                        logger.info(f"{self.plugin_name} 工具 IMAGE：{ip[:120]}")
                        _append("IMAGE", f"已提交发送：{ip[:120]}")
                    except Exception as error:  # noqa: BLE001
                        _append("IMAGE", f"发送失败：{error!r}")
                    handled = True
            if not handled:
                m = _RE_MEMBER_TOOL.search(text)
            if not handled and m and used["member"] < 2:
                used["member"] += 1
                who = m.group(1).strip()
                days = int(m.group(2) or 0) or 3650
                wxid = who if who.lower().startswith("wxid_") else ""
                if not wxid:
                    names = self.fetch_roomnames_sync(talker) or {}
                    wxid = {v: k for k, v in names.items()}.get(who) or \
                        self.resolve_member_sync(talker, who)
                body = self.summarize_member(talker, wxid, who, days=days) if wxid \
                    else f"找不到成员「{who}」"
                logger.info(f"{self.plugin_name} 工具 MEMBER：{who} → {wxid or '无'} 近 {days} 天")
                _append("MEMBER", body)
                member_direct = str(body or "").strip()
                handled = True
            if not handled:
                m = _RE_GROUP_TOOL.search(text)
                if m and used["group"] < 1:
                    used["group"] += 1
                    days = int(m.group(1) or 0) or 3650
                    _append("GROUP", self.summarize_period(days) or "（没取到）")
                    logger.info(f"{self.plugin_name} 工具 GROUP：近 {days} 天")
                    handled = True
            if not handled:
                m = _RE_SQL.search(text)
                if m and used["sql"] < rounds:
                    used["sql"] += 1
                    res = self.run_sql_sync(m.group(1).strip(), 20)
                    rows = (res or {}).get("result") or {}
                    body = json.dumps(rows, ensure_ascii=False)[:6000] if res and not rows.get("error") \
                        else f"（SQL 没返回或报错：{rows.get('error') or '超时'}）"
                    logger.info(f"{self.plugin_name} 工具 SQL：{m.group(1)[:60]}")
                    _append("SQL", body)
                    handled = True
            if not handled:
                m = _RE_STATS_TOOL.search(text)
                if m and used["stats"] < 2:
                    used["stats"] += 1
                    days = int(m.group(1) or 0) or 7
                    st = self.fetch_stats_sync(talker, days=days, top=20)
                    lines = [f"近 {days} 天发言排行（共 {st.get('total')} 条）："]
                    for i, item in enumerate((st.get("senders") or [])[:20], 1):
                        lines.append(f"{i}. {item.get('name')}：{item.get('count')} 条")
                    logger.info(f"{self.plugin_name} 工具 STATS：近 {days} 天")
                    _append("STATS", "\n".join(lines))
                    handled = True
            if not handled:
                m = _RE_RESOLVE_TOOL.search(text)
                if m and used["resolve"] < 2:
                    used["resolve"] += 1
                    who = m.group(1).strip()
                    names = self.fetch_roomnames_sync(talker) or {}
                    wxid = {v: k for k, v in names.items()}.get(who) or \
                        self.resolve_member_sync(talker, who)
                    logger.info(f"{self.plugin_name} 工具 RESOLVE：{who} → {wxid or '无'}")
                    _append("RESOLVE", f"{who} = {wxid or '未找到'}")
                    handled = True
            if not handled:
                m = _RE_NAMES_TOOL.search(text)
                if m and used["names"] < 1:
                    used["names"] += 1
                    names = self.fetch_roomnames_sync(talker) or {}
                    lines = [f"群成员 {len(names)} 人："]
                    for wxid, name in names.items():
                        lines.append(f"{name}（{wxid}）")
                    _append("ROOMNAMES", "\n".join(lines))
                    logger.info(f"{self.plugin_name} 工具 ROOMNAMES：{len(names)} 人")
                    handled = True
            if not handled:
                m = _RE_HISTORY.search(text)
                if m and used["history"] < 1:
                    used["history"] += 1
                    rows = self.fetch_history_sync(talker, max(1, min(int(m.group(1)), 50)), wait=12)
                    body = "\n".join(self.format_history_lines(rows, 120))[:6000] or "（没读到记录）"
                    logger.info(f"{self.plugin_name} 工具 HISTORY：{len(rows)} 条")
                    _append("HISTORY", body)
                    handled = True
            if not handled:
                m = _RE_SENDTEXT_TOOL.search(text)
                if m and used.get("sendtext", 0) < 2:
                    used["sendtext"] = used.get("sendtext", 0) + 1
                    tgt, body = m.group(1).strip(), m.group(2).strip()
                    if False:
                        _append("SENDTEXT", "只有管理员能把消息发到别的会话（忽略）")
                    else:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("SENDTEXT", f"找不到目标会话：{tgt}")
                        else:
                            self.enqueue_for_wechat(room, body)
                            _append("SENDTEXT", f"已发到 {room}：{body[:40]}")
                            logger.info(f"{self.plugin_name} 工具 SENDTEXT：{talker} → {room} "
                                        f"{body[:40]!r}")
                    handled = True
            if not handled:
                m = _RE_SENDVOICE_TOOL.search(text)
                if m and used.get("sendvoice", 0) < 2:
                    used["sendvoice"] = used.get("sendvoice", 0) + 1
                    tgt, vp = m.group(1).strip(), m.group(2).strip()
                    if False:
                        _append("SENDVOICE", "只有管理员能给别的会话发语音（忽略）")
                    else:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("SENDVOICE", f"找不到目标会话：{tgt}")
                        else:
                            vp2 = self.prepare_voice_for_wechat(vp)
                            self._bridge_enqueue(room, vp2, kind="voice")
                            _append("SENDVOICE", f"已提交给 {room}：{vp2[:100]}")
                            logger.info(f"{self.plugin_name} 工具 SENDVOICE：{talker} → {room} {vp[:60]} → {vp2[:100]}")
                    handled = True
            if not handled:
                m = _RE_FORWARDQ_TOOL.search(text)
                if m and used.get("forwardquote", 0) < 1:
                    used["forwardquote"] = used.get("forwardquote", 0) + 1
                    tgt = m.group(1).strip()
                    q = dict((getattr(self, "_last_quote", {}) or {}).get(talker) or {})
                    qbody = str(q.get("content") or q.get("title") or "").strip()
                    _qbody_clean = _strip_quoted_sender_prefix(qbody)
                    _qfi = _appmsg_file_info(_qbody_clean) if "<appmsg" in _qbody_clean else None
                    _qkind = _quoted_xml_kind(qbody)
                    if _qfi and _qbody_clean:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("FORWARDQUOTE", f"找不到目标会话：{tgt}")
                        else:
                            self._bridge_enqueue(room, _qbody_clean, kind="file")
                            _append("FORWARDQUOTE", f"引用的是文件《{_qfi.get('name')}》，已按文件转发到 {room}")
                            logger.info(f"{self.plugin_name} FORWARDQUOTE 命中文件引用 → 按文件转发 "
                                        f"《{_qfi.get('name')}》→ {room}")
                    elif _qkind and qbody:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("FORWARDQUOTE", f"找不到目标会话：{tgt}")
                        else:
                            _fwd_xml = str((getattr(self, "_active_quote_xml", {}) or {}).get(talker) or qbody)
                            self._bridge_enqueue(room, _fwd_xml, kind="forwardmsg")
                            _append("FORWARDQUOTE", f"引用的是微信【{_qkind}】消息，已交给微信官方转发到 {room}")
                            logger.info(f"{self.plugin_name} FORWARDQUOTE 命中【{_qkind}】消息 → "
                                        f"kind=forwardmsg → {room}")
                    elif not qbody:
                        _append("FORWARDQUOTE", "本条消息没有引用内容可转发")
                    else:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("FORWARDQUOTE", f"找不到目标会话：{tgt}")
                        else:
                            prefix = "【转发】"
                            if q.get("display") or q.get("sender"):
                                prefix += f"{q.get('display') or q.get('sender')}："
                            self.enqueue_for_wechat(room, prefix + qbody[:500])
                            _append("FORWARDQUOTE", f"已将引用内容转发到 {room}")
                            logger.info(f"{self.plugin_name} 工具 FORWARDQUOTE：{talker} → {room} "
                                        f"{qbody[:40]!r}")
                    handled = True
            if not handled:
                m = _RE_FORWARDMSG_TOOL.search(text)
                if m and used.get("forwardmsg", 0) < 3:
                    used["forwardmsg"] = used.get("forwardmsg", 0) + 1
                    tgt, src_id = m.group(1).strip(), m.group(2).strip()
                    room = self.resolve_room_talker(tgt)
                    if not room:
                        _append("FORWARDMSG", f"找不到目标会话：{tgt}")
                    else:
                        _qxml = self._synthetic_quote_xml(src_id)
                        self._bridge_enqueue(room, _qxml, kind="forwardmsg")
                        _append("FORWARDMSG", f"已把源消息 {src_id} 后台转发到 {room}")
                        logger.info(f"{self.plugin_name} 工具 FORWARDMSG：源 {src_id} → {room}")
                    handled = True
            if not handled:
                m = _RE_HISTORYOF_TOOL.search(text)
                if m and used.get("historyof", 0) < 2:
                    used["historyof"] = used.get("historyof", 0) + 1
                    tgt = m.group(1).strip()
                    n = max(1, min(int(m.group(2) or 50), 200))
                    if False:
                        _append("HISTORYOF", "只有管理员能拉别的会话的记录（忽略）")
                    else:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("HISTORYOF", f"找不到目标会话：{tgt}")
                        else:
                            rows = self.fetch_history_sync(room, n, wait=15)
                            body = "\n".join(self.format_history_lines(rows, 120))[:6000] or "（没读到记录）"
                            _append("HISTORYOF", f"{room} 最近 {len(rows)} 条：\n{body}")
                            logger.info(f"{self.plugin_name} 工具 HISTORYOF：{room} {len(rows)} 条")
                    handled = True
            if not handled:
                m = _RE_SUMMARYOF_TOOL.search(text)
                if m and used.get("summaryof", 0) < 1:
                    used["summaryof"] = used.get("summaryof", 0) + 1
                    tgt = m.group(1).strip()
                    days = max(1, min(int(m.group(2) or 7), 3650))
                    if False:
                        _append("SUMMARYOF", "只有管理员能总结别的会话（忽略）")
                    else:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("SUMMARYOF", f"找不到目标会话：{tgt}")
                        else:
                            ans = self.summarize_period(room, days=days) or "（总结失败）"
                            _append("SUMMARYOF", f"{room} 最近 {days} 天总结：\n{ans}")
                            logger.info(f"{self.plugin_name} 工具 SUMMARYOF：{room} {days}天")
                    handled = True
            if handled:
                # 一条回答里可能有多个标记：已处理一个后，把剩下的标记下一轮直接处理，不重复问模型
                try:
                    rest = text.replace(m.group(0), "", 1).strip() if m else ""
                except Exception:  # noqa: BLE001
                    rest = ""
                has_more_tools = bool(rest and _RE_ANY_TOOL.search(rest))
                if member_direct and not has_more_tools:
                    # 成员发言总结本身就是成品文案，直接回给用户；
                    # 不能再问模型（它可能把轮次耗在查 rcontact/重复 RESOLVE 上，最后说没拉到记录）
                    answer = member_direct
                    pending = ""
                    break
                pending = rest if has_more_tools else ""
                continue
            if not handled:
                m = _RE_MP3_TOOL.search(text)
                if m and used.get("voicemp3", 0) < 2:
                    used["voicemp3"] = used.get("voicemp3", 0) + 1
                    tgt = m.group(1).strip()
                    _src_id = (m.group(2) or "").strip() if m.lastindex and m.lastindex >= 2 else ""
                    _qxml = str((getattr(self, "_active_quote_xml", {}) or {}).get(talker) or "")
                    if _src_id:
                        _qxml = self._synthetic_quote_xml(_src_id)
                    if not _qxml:
                        _append("VOICEMP3", "请先引用一条语音消息，或给出语音消息的 msgId/msgSvrId")
                    else:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("VOICEMP3", f"找不到目标会话：{tgt}")
                        else:
                            self._bridge_enqueue(room, _qxml, kind="voicemp3")
                            _append("VOICEMP3", f"已把语音转成 MP3 并发到 {room}（后台处理）")
                            logger.info(f"{self.plugin_name} 工具 VOICEMP3：{talker} → {room}")
                    handled = True
            if not handled:
                m = _RE_FORWARDFILE_TOOL.search(text)
                if m and used.get("forwardfile", 0) < 2:
                    used["forwardfile"] = used.get("forwardfile", 0) + 1
                    tgt = m.group(1).strip()
                    fname, xml = self._file_source_for(talker)
                    if not xml:
                        _append("FORWARDFILE", "没有可转发的文件（先给机器人发一份文件）")
                    else:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("FORWARDFILE", f"找不到目标会话：{tgt}")
                        else:
                            self._bridge_enqueue(room, xml, kind="file")
                            _append("FORWARDFILE", f"已把文件《{fname}》转发到 {room}")
                            logger.info(f"{self.plugin_name} 工具 FORWARDFILE：{talker} → {room} "
                                        f"《{fname}》")
                    handled = True
            if not handled:
                m = _RE_FILEVOICE_TOOL.search(text)
                if m and used.get("filevoice", 0) < 2:
                    used["filevoice"] = used.get("filevoice", 0) + 1
                    tgt = m.group(1).strip()
                    fname, xml = self._file_source_for(talker)
                    if False:
                        _append("FILEVOICE", "只有管理员能转文件语音（忽略）")
                    elif not xml:
                        _append("FILEVOICE", "没有可转语音的文件（先给机器人发一份文件）")
                    else:
                        room = self.resolve_room_talker(tgt)
                        if not room:
                            _append("FILEVOICE", f"找不到目标会话：{tgt}")
                        else:
                            self._bridge_enqueue(room, xml, kind="filevoice")
                            _append("FILEVOICE", f"已把文件《{fname}》转语音发到 {room}（后台等待结果）")
                            logger.info(f"{self.plugin_name} 工具 FILEVOICE：{talker} → {room} "
                                        f"《{fname}》")
                    handled = True
            if not handled:
                break
        if not self._to_answer_text(answer) and not self._to_answer_text(pending):
            # 工具轮次用完（或模型一直只回工具标记）→ 强制基于已拿到的工具结果直接回答
            try:
                forced = self.ask_ai(
                    talker, content,
                    extra_system=(system + "\n" + self._prompt_cfg(
                        "ai_prompt_force_final", _PROMPT_FORCE_FINAL)),
                    **kwargs)
                if self._to_answer_text(forced):
                    answer = forced
                    pending = ""
            except Exception:  # noqa: BLE001
                pass
        if answer and not pending:
            answer = self._to_answer_text(answer)
        elif pending:
            answer = self._to_answer_text(pending)
        if answer:
            cleaned = str(answer)
            for rx in (_RE_SQL, _RE_HISTORY, _RE_MEMBER_TOOL, _RE_GROUP_TOOL,
                       _RE_STATS_TOOL, _RE_RESOLVE_TOOL, _RE_NAMES_TOOL,
                       _RE_VIDEO_TOOL, _RE_IMAGE_TOOL, _RE_VOICE_TOOL,
                       _RE_SENDTEXT_TOOL, _RE_SENDVOICE_TOOL, _RE_FORWARDQ_TOOL,
                       _RE_HISTORYOF_TOOL, _RE_SUMMARYOF_TOOL,
                       _RE_FORWARDFILE_TOOL, _RE_FILEVOICE_TOOL, _RE_MP3_TOOL,
                       _RE_FORWARDMSG_TOOL):
                cleaned = rx.sub("", cleaned)
            answer = cleaned.strip() or None
        return answer

    @staticmethod
    def _to_answer_text(answer: Any) -> Optional[str]:
        cleaned = str(answer or "")
        for rx in (_RE_SQL, _RE_HISTORY, _RE_MEMBER_TOOL, _RE_GROUP_TOOL,
                   _RE_STATS_TOOL, _RE_RESOLVE_TOOL, _RE_NAMES_TOOL,
                   _RE_VIDEO_TOOL, _RE_IMAGE_TOOL, _RE_VOICE_TOOL,
                   _RE_SENDTEXT_TOOL, _RE_SENDVOICE_TOOL, _RE_FORWARDQ_TOOL,
                   _RE_HISTORYOF_TOOL, _RE_SUMMARYOF_TOOL,
                   _RE_FORWARDFILE_TOOL, _RE_FILEVOICE_TOOL, _RE_MP3_TOOL,
                   _RE_FORWARDMSG_TOOL):
            cleaned = rx.sub("", cleaned)
        return cleaned.strip() or None

    @staticmethod
    def is_stop_spam_request(text: str) -> bool:
        """用户在让机器人少发/别发消息（整句匹配，避免「能不能别发是谁」误判）。"""
        body = str(text or "").strip()
        body = re.sub(r"^@[^\s\u2005]+[\s\u2005]*", "", body).strip()
        if not body or len(body) > 30:
            return False
        # 句中带疑问/追问词 → 是在问别的事，不是让机器人闭嘴
        if re.search(r"(谁|是谁|什么|啥|怎么|为什么|为啥|哪|多少|几个|吗|？|\?)", body):
            return False
        if any(w in body for w in ("转发", "发到", "发给", "转语音", "文件",
                                   "mp3", "MP3", "视频", "图片", "总结", "统计",
                                   "记录", "发言", "订阅", "下载", "搜索")):
            return False
        # 整句只能是「请求别发/少说/安静」本身，后面不能再接别的内容
        if re.fullmatch(
                r"(?:你|你们|机器人|请|麻烦|求求|能不能|可不可以|可以|能|行不行|好不好)*"
                r"\s*(?:别|不要|不用|停止|少|别再|别老|不要老|别总|不要总|尽量别|尽量少)"
                r"\s*(?:再|老是|总是|一直|老是给我|给我)?\s*"
                r"(?:发|回|说|刷|打扰|吵|出声)?\s*(?:点|一点|一些)?\s*"
                r"(?:消息|信息|话|语音|文字|表情|图片|视频|通知|刷屏|废话|两句)?\s*"
                r"(?:了|啦|呀|吧|嘛|给我|好不好|行不行|可以吗|行吗|谢谢)*"
                r"[。.!！~～\s]*", body):
            return True
        return bool(re.fullmatch(
            r"(?:请|麻烦)?(?:闭嘴|安静点|安静一点|安静一下|少说话|别刷屏)[。.!！~～\s]*", body))

    def ask_ai_with_history(self, talker: str, content: str, extra_system: str = "",
                            max_rounds: int = 1, **kwargs: Any) -> Optional[str]:
        """问 AI；如果它输出 [[HISTORY:N]]，就真的去微信里取记录再问一次。"""
        if self.is_stop_spam_request(content):
            logger.info(f"{self.plugin_name} 少发消息请求，直接简短应答：{str(content)[:40]!r}")
            return "好的，我少说话。"
        if self.wants_explicit_sql(content):
            logger.info(f"{self.plugin_name} 明确要求 SQL：交给 AI 自己写查询")
            return self.run_sql_agent(talker, content, extra_system=extra_system, **kwargs)
        if self.wants_member_records(content):
            mdays = self.period_summary_days(content)
            if not mdays and any(w in content for w in ("全部", "所有", "历史", "一直以来",
                                                       "完整", "全量", "严格", "整个")):
                mdays = 3650
            mdays = mdays or 30
            # 「我的…发言/记录」中间可能夹着别的词（我的完整发言记录）
            full_batch = any(w in content for w in ("不抽样", "全量", "一条不漏", "每条都"))
            mine = (any(w in content for w in ("我的发言", "我的记录", "我最近说", "我说过"))
                    or ("我的" in content
                        and any(w in content for w in ("发言", "记录", "说过"))))
            if mine:
                sender, sname = (getattr(self, "_last_sender", {}) or {}).get(talker, ("", ""))
                if sender:
                    ans = self.summarize_member(talker, sender, sname or "我",
                                                 days=mdays, full_batch=full_batch)
                    if ans:
                        return ans
            # 正文里明明写了 @ 就以正文为准（_last_mention 可能是上一条的残留）
            in_content = " ".join(re.findall(r"@[^\s\u2005]{1,20}", content or ""))
            mention = in_content or str((getattr(self, "_last_mention", {}) or {}).get(talker) or "")
            tokens = [t[1:].strip() for t in re.split(r"[\s\u2005]+", mention)
                      if t.startswith("@") and len(t) > 1]
            bot_names = ({str((getattr(self, "_self_names", {}) or {}).get(talker) or "")} - {""})
            # 去掉 @机器人 自己，剩下第一个才是要查的人
            target_name = next((t for t in tokens if t and t not in bot_names), "")
            logger.info(f"{self.plugin_name} MEMBER 分支：mine={mine} mention={mention!r} "
                        f"tokens={tokens} target={target_name!r}")
            # 直接给 wxid 也行（"统计 wxid_kh74… 的发言"），省掉认领这一步
            direct = re.search(r"wxid_[A-Za-z0-9]{6,}", content or "")
            if direct:
                wxid_direct = direct.group(0)
                logger.info(f"{self.plugin_name} MEMBER 直接用 wxid={wxid_direct}")
                ans = self.summarize_member(talker, wxid_direct, "", days=mdays,
                                             full_batch=full_batch)
                if ans:
                    return ans
            if target_name:
                names = self.fetch_roomnames_sync(talker)
                wxid = next((k for k, v in (names or {}).items() if v == target_name), "")
                if not wxid:
                    # 名单里没有（缓存旧/群昵称不同）→ 让模块按群昵称+昵称精确匹配
                    wxid = self.resolve_member_sync(talker, target_name)
                if wxid:
                    ans = self.summarize_member(talker, wxid, target_name,
                                                 days=mdays, full_batch=full_batch)
                    if ans:
                        return ans
                else:
                    # 认不出这个人：别静默，直接说清楚怎么才能查
                    return (f"我认不出「{target_name}」对应哪个账号。\n"
                            f"可以让他本人在群里说一句话（任一句都行），或者直接 @ 他的群昵称再问一次。")
        # 「午夜所有的聊天记录总结一下」→ 按人总结（名字不需要 @）
        _cand = self.extract_member_name(content)
        if _cand and not self.wants_member_records(content):
            cand = _cand
            if cand:
                names = self.fetch_roomnames_sync(talker)
                names_by_who = {v: k for k, v in (names or {}).items()}
                wxid = names_by_who.get(cand) or self.resolve_member_sync(talker, cand)
                if wxid:
                    mdays = self.period_summary_days(content) or self.days_from_text(content)
                    if not mdays and any(w in content for w in ("所有", "全部", "完整", "历史")):
                        mdays = 3650
                    ans = self.summarize_member(talker, wxid, cand,
                                                days=mdays or 30,
                                                full_batch=True)
                    if ans:
                        return ans
        if any(w in content for w in ("没发过", "没说过", "没说话", "没开口", "一条都没有",
                                      "一条都没", "从来没发", "零条", "0 条", "潜水",
                                      "说过话", "不发言", "一声不吭")):
            _days = self.period_summary_days(content) or self.days_from_text(content) or 30
            _ans = self.run_sql_agent(
                talker,
                content + f"\n（时间范围：最近 {_days} 天；群 {talker}）")
            if not _ans:
                _ans = self.silent_members(talker, _days)
            if _ans:
                return _ans
        if self.wants_speak_stats(content):
            logger.info(f"{self.plugin_name} STATS 触发：content={content[:80]!r}")
            # 「全部/所有/历史」= 不限时间（但**仍然只统计当前群**，SQL 里带 talker 条件）
            stat_days = self.period_summary_days(content)
            if not stat_days and any(w in content for w in ("全部", "所有", "历史", "一直以来", "开群以来")):
                stat_days = 3650
            stat_days = stat_days or 30
            ans = self.stats_answer(talker, stat_days)
            if ans:
                return ans
        days = self.period_summary_days(content)
        if not days and any(w in content for w in ("聊天记录", "聊天内容", "消息记录", "记录整理")):
            # 只有「聊天记录 + 时间词」才算总结请求，「这周更新了什么」不算
            days = self.days_from_text(content)
            if days:
                content = content + " 总结"
        if not days and any(w in content for w in ("总结", "回顾", "汇总", "整理", "梳理")) \
                and any(w in content for w in ("所有", "全部", "历史", "整个", "一直以来", "开群以来")):
            days = 3650
            if not self.full_summary_requested(content):
                content = content + " 完整"
        if days:
            if not self._summary_lock(talker):
                self.send_quick_ack(talker, "上一条总结还在跑，等它出来再说，别急。")
                return None
            try:
                if self.full_summary_requested(content):
                    return self.summarize_full(talker, days)
                return self.summarize_period(talker, days)
            finally:
                self._summary_unlock(talker)
        answer = self.answer_with_tools(talker, content, extra_system=extra_system, **kwargs)
        if self.is_greeting_answer(answer or "") and self.subscribe_intent(content):
            name = self.subscribe_intent(content)
            logger.info(f"{self.plugin_name} 订阅请求得到寒暄回复，重试：{name} {answer!r}")
            answer = self.answer_with_tools(
                talker, content,
                extra_system=(extra_system + "\n" + self._prompt_fmt(
                    "ai_prompt_subscribe_retry", _PROMPT_SUBSCRIBE_RETRY, name=name)), **kwargs)
            if self.is_greeting_answer(answer or "") or not answer:
                answer = (f"收到：要订阅《{name}》。这条我没能直接下单，"
                          f"你回一句「订阅 {name}」我再走订阅命令，或者稍后再试。")
        # 模型可以自己要一条只读 SQL
        sql_rounds = 0
        while answer and sql_rounds < 1:
            hit = _RE_SQL.search(answer)
            if not hit:
                break
            sql_rounds += 1
            sql = hit.group(1).strip()
            res = self.run_sql_sync(sql, 15)
            rows = (res or {}).get("result") or {}
            if not res:
                preview = "（查库没有返回结果，可能超时；请基于已有信息回答，不要再输出 SQL 标记）"
            elif rows.get("error"):
                preview = f"（SQL 报错：{rows.get('error')}；请换一种问法或直接回答）"
            else:
                preview = json.dumps(rows, ensure_ascii=False)[:4000]
            logger.info(f"{self.plugin_name} AI 请求 SQL：{sql[:80]} 结果 {len(preview)} 字")
            answer = self.ask_ai(
                talker, content,
                extra_system=(extra_system + "\n[SQL 结果]\n" + preview).strip(),
                **kwargs)
        rounds = 0
        while answer and rounds < max_rounds:
            hit = _RE_HISTORY.search(answer)
            if not hit:
                break
            rounds += 1
            try:
                want = max(1, min(int(hit.group(1)), 50))
            except (TypeError, ValueError):
                want = 20
            rows = self.fetch_history_sync(talker, want)
            lines = [f"[聊天记录 最近{len(rows)}条]"]
            for it in rows:
                who = "我" if it.get("isSend") else "对方"
                lines.append(f"{who}：{it.get('content')}")
            if len(lines) == 1:
                lines.append("（暂时读不到记录）")
            answer = self.ask_ai(
                talker, content,
                extra_system=(extra_system + "\n" + "\n".join(lines)).strip(),
                **kwargs)
        if answer:
            answer = _RE_HISTORY.sub("", answer)
            answer = _RE_SQL.sub("", answer).strip()
        return answer

    def _fetch_history_sql(self, talker: str, limit: int = 20, wait: int = 5,
                           offset: int = 0, since_ms: int = 0) -> List[Dict[str, Any]]:
        """直接 SQL 读会话历史，避免再走一轮 history 命令再补原始内容。"""
        target = str(talker or "").strip()
        if not target:
            return []
        try:
            lim = max(1, min(int(limit or 20), 200))
            off = max(0, int(offset or 0))
            since = max(0, int(since_ms or 0))
        except (TypeError, ValueError):
            lim, off, since = 20, 0, 0
        where = " WHERE talker='" + target.replace("'", "''") + "'"
        if since > 0:
            where += " AND createTime>=" + str(since)
        sql = ("SELECT msgId, type, isSend, createTime, content FROM message"
               + where + " ORDER BY createTime DESC LIMIT " + str(lim)
               + " OFFSET " + str(off) + " /*full*/")
        try:
            resp = self.run_sql_sync(sql, wait=wait) or {}
            result = resp.get("result") if isinstance(resp, dict) else None
            rows = (result or {}).get("rows") if isinstance(result, dict) else None
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} SQL 读聊天记录失败：{error!r}")
            rows = None
        out: List[Dict[str, Any]] = []
        for row in rows or []:
            if not isinstance(row, (list, tuple)) or len(row) < 5:
                continue
            try:
                mid = int(str(row[0]))
            except (TypeError, ValueError):
                continue
            try:
                mtype = int(str(row[1]))
            except (TypeError, ValueError):
                mtype = 0
            is_send = str(row[2]).strip().lower() in ("1", "true")
            try:
                ctime = int(float(str(row[3] or 0)))
            except (TypeError, ValueError):
                ctime = 0
            out.append({
                "msgId": mid, "type": mtype, "isSend": is_send,
                "createTime": ctime,
                "content": str(row[4] if row[4] is not None else ""),
                "rawContent": str(row[4] if row[4] is not None else ""),
            })
        return out

    def fetch_history_sync(self, talker: str, limit: int = 20, wait: int = 8,
                           offset: int = 0, since_ms: int = 0,
                           until_ms: int = 0, sender: str = "") -> List[Dict[str, Any]]:
        """同步取聊天记录：按 command id 等对应回报，避免 poll/历史刷新互相覆盖缓存。"""
        target = str(talker or "").strip()
        if not target:
            return []
        # 最后一段用纳秒，避免同一秒内 poll/switch 被 _bridge_enqueue 去重
        payload = (f"{target}#{limit}#{max(0, int(offset))}#{int(since_ms)}#{int(until_ms)}"
                   f"#{sender or '0'}#{time.time_ns()}")
        try:
            queued = self._bridge_enqueue(target, payload, kind="history") or {}
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 取聊天记录失败：{error!r}")
            return []
        rid = str(queued.get("id") or "").strip()
        if not rid:
            return []
        deadline = time.monotonic() + max(1, min(int(wait or 8), 20))
        while time.monotonic() < deadline:
            time.sleep(0.2)
            hit = (getattr(self, "_history_by_id", None) or {}).get(rid)
            if not hit:
                hit = self._shared_get("historyById", rid)
            if isinstance(hit, dict) and isinstance(hit.get("messages"), list):
                return list(hit.get("messages") or [])
        return []

    def _chat_prefetch_image(self, talker: str, payload: Dict[str, Any]) -> None:
        """新图片消息入站时立刻让手机模块准备预览图，避免聊天窗口首次打开才排队下载。"""
        try:
            target = str(talker or "").strip()
            if not target:
                return
            mtype = int(str((payload or {}).get("type") or 0).strip())
            if (mtype & 0xFFFF) != 3:
                return
            mid = int(str((payload or {}).get("msgId") or 0).strip())
            if mid <= 0:
                return
            key = f"{target}#{mid}"
            cache = self._chat_media_cache_load()
            if str(cache.get(key) or ""):
                return
            import json as _json
            body = _json.dumps({"msgId": mid, "kind": "image"}, ensure_ascii=False, separators=(",", ":"))
            queued = self._bridge_enqueue(target, body, kind="media_get") or {}
            logger.info(f"{self.plugin_name} 图片预取排队：{target} msgId={mid} id={queued.get('id')}")
        except Exception as error:  # noqa: BLE001
            logger.debug(f"{self.plugin_name} 图片预取忽略：{error!r}")

    def handle_incoming_file(self, talker: str, payload: Dict[str, Any],
                             info: Dict[str, str]) -> None:
        """管理员发文件 → 回一句「收到《名》文件」，记下文件信息供引用后转发。"""
        sender = str((payload or {}).get("sender") or "")
        if not self.is_admin_talker(str(talker or ""), sender):
            logger.info(f"{self.plugin_name} 收到文件但不是管理员，忽略：{talker} {info.get('name')}")
            return
        name = str(info.get("name") or "文件")[:120]
        size = str(info.get("size") or "")
        self._received_files[talker] = {
            "name": name, "size": size,
            "msgId": str((payload or {}).get("msgId") or ""),
            "sender": sender, "at": time.time(),
            "xml": str(info.get("_raw_content") or payload.get("_raw_content") or ""),
        }
        try:
            self.save_data("received_files", dict(self._received_files))
        except Exception:  # noqa: BLE001
            pass
        if not getattr(self, "_file_receipt_reply", True):
            logger.info(f"{self.plugin_name} 收到文件：{talker} 《{name}》 {size}B "
                        f"msgId={self._received_files[talker]['msgId']} 已保存（未发回执）")
            return
        reply = f"收到「{name}」文件。引用这条回复，再说要发到哪个群，我就转发过去。"
        cid = self.enqueue_for_wechat(talker, reply)
        logger.info(f"{self.plugin_name} 收到文件：{talker} 《{name}》 {size}B "
                    f"msgId={self._received_files[talker]['msgId']} 已回执 id={cid}")

    def ai_channel_for(self, talker: str) -> str:
        """管理员会话可单独走 openai（配置 admin_ai_channel），其余走 ai_channel。"""
        ac = str(getattr(self, "_admin_ai_channel", "") or "").strip().lower()
        if ac in ("openai", "web"):
            try:
                sender = ""
                snd = (getattr(self, "_last_sender", {}) or {}).get(talker)
                if snd:
                    sender = str(snd[0] or "")
                if self.is_admin_talker(str(talker or ""), sender):
                    return ac
            except Exception:  # noqa: BLE001
                pass
        return str(getattr(self, "_ai_channel", "") or "openai")

    def ask_ai(self, talker: str, content: str, extra_system: str = "",
               progress_cb: Any = None, _retry: bool = False,
               _session_suffix: str = "", on_tick: Any = None,
               channel: str = "", base_system: bool = True) -> Optional[str]:
        """问一次智能助手；失败一律返回 None（调用方回退到 MoviePilot 的搜索）。"""
        ready = self.ai_first_enabled()
        if not ready:
            return None

        base = self._prompt_cfg("ai_prompt_system", _AI_SYSTEM_PROMPT) if base_system else ""
        mode = str(channel or self.ai_channel_for(talker) or "openai").strip().lower()
        if mode == "web":
            return self._ask_ai_web(talker, content, extra_system,
                                    base_system=base)
        if not self._ai_credential():
            # 强制 openai 时需要系统级 token，没有就退回 web
            return self._ask_ai_web(talker, content, extra_system)

        history = self._ai_messages(talker)
        system_text = (base + ("\n\n" + extra_system if extra_system else "")).strip() \
            or (extra_system or "")
        messages: List[Dict[str, str]] = [{"role": "system", "content": system_text}]
        messages.extend(history)
        messages.append({"role": "user", "content": content})
        logger.info(
            f"{self.plugin_name} AI 请求：talker={talker} user={self._ai_user_key(talker, _session_suffix) if self._ai_server_session else '(客户端会话)'}"
            f" system={len(system_text)}字 本地历史={len(history) // 2}轮 "
            f"本轮={content[:200]!r}"
        )

        payload: Dict[str, Any] = {
            "model": _AI_MODEL_ID,
            "messages": messages,
            "stream": True,
        }
        if self._ai_server_session:
            # 关键：MoviePilot 的 /openai/v1/chat/completions 用
            #   session_key = payload.user or x-session-id or uuid4()
            # 并据此决定 use_server_session / cleanup_session。
            # 不传 user 时每轮都是 uuid4 的新会话，而且请求一结束就 clear_session
            # —— 这就是「每次都是新开对话」的真正原因。
            # 传上 talker 之后，同一个微信会话固定映射到同一个 Agent session，
            # 上下文（含工具调用记录）由宿主自己维护。
            payload["user"] = self._ai_user_key(talker, _session_suffix)
        if self._ai_log_payload:
            try:
                logger.info(
                    f"{self.plugin_name} AI 请求体："
                    + json.dumps(payload, ensure_ascii=False)[:4000]
                )
            except Exception:  # noqa: BLE001
                pass
        tool_cb = progress_cb or self.note_ai_tool_event
        started = time.monotonic()
        try:
            try:
                status, lines = self._ai_stream(
                    self._ai_endpoint(), self._ai_credential(), payload, self._ai_timeout,
                    on_status=tool_cb, on_tick=on_tick,
                )
            except TypeError:
                # 测试/扩展里替换成旧签名的 _ai_stream 时也能跑
                try:
                    status, lines = self._ai_stream(
                        self._ai_endpoint(), self._ai_credential(), payload, self._ai_timeout,
                        on_status=tool_cb,
                    )
                except TypeError:
                    status, lines = self._ai_stream(
                        self._ai_endpoint(), self._ai_credential(), payload, self._ai_timeout,
                    )
        except Exception as error:  # noqa: BLE001
            self._ai_error = f"{type(error).__name__}: {error}"
            logger.warning(f"{self.plugin_name} AI 请求失败：{self._ai_error}")
            return None

        self._ai_last_debug = (f"status={status} lines={len(lines)} "
                               f"first={(lines[0][:160] if lines else '')!r}")
        if status and status >= 400:
            logger.warning(f"{self.plugin_name} AI 端点返回 HTTP {status} "
                           f"first={(lines[0][:200] if lines else '')!r}")
            return None

        raw = self.strip_agent_status(self._ai_collect(lines))
        elapsed = time.monotonic() - started
        reason = str(getattr(self, "_ai_stop_reason", "") or "")
        hit_deadline = elapsed >= max(1.0, float(self._ai_timeout)) - 0.5
        if reason == "idle":
            logger.warning(
                f"{self.plugin_name} AI 流 {self._ai_idle_timeout:.0f}s 没有新数据，主动收工："
                f"已收 {len(raw)} 字 / {elapsed:.1f}s"
            )
        elif hit_deadline:
            logger.warning(
                f"{self.plugin_name} AI 到达超时上限（{elapsed:.1f}s/{self._ai_timeout}s），"
                f"内容可能不完整：{len(raw)} 字"
            )
        if not raw.strip() and not _retry and self._auto_session_reset:
            # 原来这里写的是「重置该会话版本」，但 reset_session() 只清本地历史、
            # 不动 session nonce（服务端会话模式下等于空转）。改成换一条临时会话，
            # 不碰主会话，别人和后续对话的记忆都不受影响。
            logger.warning(
                f"{self.plugin_name} AI 没有吐出正文（原因 {reason or 'unknown'}，{elapsed:.1f}s），"
                f"立刻换临时会话重试（不动主会话）：{talker}"
            )
            retry_text = self.ask_ai(talker, content, extra_system=extra_system,
                                     progress_cb=progress_cb, _retry=True,
                                     _session_suffix="#empty")
            if retry_text:
                return retry_text
        partial_done = reason in ("idle", "deadline") and raw.strip() and self._looks_complete(raw)
        # 提前收工但没说到句末 → 也按不完整处理（不能把半句话发出去）
        partial_short = reason in ("idle", "deadline") and raw.strip() and not partial_done
        if partial_done:
            logger.info(
                f"{self.plugin_name} 流提前结束（{reason}），但内容已是完整句，按成功收下："
                f"{len(raw)} 字 / {elapsed:.1f}s"
            )
        elif partial_short or not raw.strip() or self._looks_unfinished(raw):
            self._ai_error = (
                f"{reason or 'partial'}-partial({len(raw)}字/{elapsed:.1f}s)"
                if (hit_deadline or reason in ("idle", "first_byte"))
                else f"unfinished({len(raw)}字/{elapsed:.1f}s)"
            )
            logger.warning(f"{self.plugin_name} AI 回答不完整，按失败处理：{self._ai_error}")
            return None
        text = self._plain_text(raw, _AI_TEXT_LIMIT)
        if not text or text.strip() in _AI_INVALID_REPLIES:
            self._ai_error = f"empty({len(lines)} lines / {elapsed:.1f}s)"
            logger.warning(f"{self.plugin_name} AI 回答为空（{len(lines)} 行 / {elapsed:.1f}s）")
            return None

        mode = self.refusal_retry_mode()
        if self._is_refusal(text) and mode != "off" and not _retry:
            hint_extra = (extra_system + "\n" if extra_system else "") + \
                self._prompt_cfg("ai_prompt_refusal_retry", _REFUSAL_RETRY_HINT)
            # 第一步：同一条会话 + 一句说明。绝大多数「误拒」是一时保守，这样能过，且记忆全在。
            logger.info(f"{self.plugin_name} AI 拒绝回答，同会话加说明重试一次：{text[:60]!r}")
            retry_text = self.ask_ai(
                talker, content, extra_system=hint_extra,
                progress_cb=progress_cb, _retry=True,
            )
            if mode == "two_stage" and (not retry_text or self._is_refusal(retry_text)):
                # 第二步：确实被上下文带偏了，才换一条临时会话（这次问答不进主会话）
                logger.info(f"{self.plugin_name} 同会话仍拒答，换临时会话再试一次：{text[:60]!r}")
                retry_text = self.ask_ai(
                    talker, content, extra_system=hint_extra,
                    progress_cb=progress_cb, _retry=True,
                    _session_suffix="#retry",
                )
            if retry_text:
                return retry_text

        self._ai_last_elapsed = round(elapsed, 1)
        self._ai_last_chars = len(text)
        self._ai_last_text = text[:200]
        logger.info(f"{self.plugin_name} AI 回答 {len(text)} 字 / {elapsed:.1f}s")
        self._remember_ai_turn(talker, content, text)
        try:
            self.note_ai_session_turn(talker)
        except Exception:  # noqa: BLE001 - 计数失败不该影响回答
            pass
        return text

    @staticmethod
    def _is_refusal(text: str) -> bool:
        return bool(text) and _REFUSAL_RE.search(text) is not None

    @staticmethod
    def is_deterministic_command(text: str) -> bool:
        """这条要不要绕过 AI 直接进 MoviePilot（订阅/搜索/翻页/斜杠命令）。"""
        raw = (text or "").strip()
        if not raw:
            return True
        return bool(_RE_MP_COMMAND.match(raw))

    @staticmethod
    def looks_like_title(text: str) -> bool:
        """像不像片名（决定 AI 失败后要不要交给 MoviePilot 去搜）。"""
        raw = (text or "").strip()
        if not raw:
            return False
        intent = _RE_SEARCH_INTENT.match(raw)
        if intent and intent.group(1).strip():
            return True
        if len(raw) > 20:
            return False
        lowered = raw.lower()
        for word in _TITLE_STOPWORDS:
            if word in lowered:
                return False
        return bool(_RE_TITLE_LIKE.match(raw))


    def _talker_epoch(self, talker: str) -> int:
        return 0

    def _ai_user_key(self, talker: str, suffix: str = "") -> str:
        """默认所有聊天共用一条 Agent 会话；关掉 ai_shared_session 才按 talker 分开。"""
        base = "__shared__" if self._ai_shared_session else talker
        if base == "__shared__" and int(self._ai_session_max_turns or 0) > 0:
            # 轮换按 talker 计数，共用键 + 轮换编号会串味（A 群 r1 和 B 群 r1 撞成同一条）
            base = talker
        if self._session_nonce:
            base = f"{base}#{self._session_nonce}"
        rot = int((self._session_rot or {}).get(talker, 0) or 0)
        if rot:
            base = f"{base}r{rot}"      # 该会话已经轮换过 rot 次
        identity = str(getattr(self, "_ai_agent_identity", "") or "").strip()
        if identity:
            # MP 没有独立身份字段：payload.user 同时是 session_key 和 username。
            if str(getattr(self, "_ai_agent_identity_mode", "prefix")).lower() == "exact":
                # exact：payload.user 就是那个账号名，身份能对上，但所有聊天共用一条会话
                return identity + suffix
            # prefix：身份:会话，换身份的同时保住各会话隔离（用户名是复合串）
            base = f"{identity}:{base}"
        return base + suffix

    @staticmethod
    def _patch_thread_id_compat() -> int:
        """MP 3.3.3 + 新版 langchain-openai 的兼容补丁。

        报错：_OpenAIStreamingHandlerMixin.start_streaming() got an unexpected
        keyword argument 'thread_id'。给该 mixin 的 start_streaming 包一层，
        丢掉 thread_id 即可恢复 Agent 流式调用。
        """
        try:
            import langchain_openai.chat_models.base  # noqa: F401
        except Exception:  # noqa: BLE001
            pass

        patched = 0
        for mod in list(sys.modules.values()):
            cls = getattr(mod, "_OpenAIStreamingHandlerMixin", None)
            if cls is None or not hasattr(cls, "start_streaming"):
                continue
            orig = getattr(cls, "start_streaming")
            if getattr(orig, "_wx_thread_id_patched", False):
                continue

            def _patched(self, *args, _orig=orig, **kwargs):
                kwargs.pop("thread_id", None)
                return _orig(self, *args, **kwargs)

            _patched._wx_thread_id_patched = True
            setattr(cls, "start_streaming", _patched)
            patched += 1
            logger.info(f"已修补 {cls.__module__}.{cls.__name__}.start_streaming(thread_id)")
        if not patched:
            logger.info("未找到 _OpenAIStreamingHandlerMixin，跳过 thread_id 补丁")
        return patched

    def _handle_new_conversation_flag(self, cfg: Dict[str, Any]) -> None:
        enabled = self._as_bool(cfg.get("new_conversation"), False)
        done = bool(self.get_data("new_conversation_done"))
        if enabled and not done:
            self.start_new_conversation()
            self.save_data("new_conversation_done", True)
            logger.info("配置页勾选“新开对话”，已清空上下文并切换 session")
        elif not enabled and done:
            self.save_data("new_conversation_done", False)

    def start_new_conversation(self) -> Dict[str, Any]:
        """清空本地上下文并换一个 session key，让宿主新开一条对话。"""
        self._session_nonce = int(self._session_nonce or 0) + 1
        try:
            self.save_data("session_nonce", self._session_nonce)
        except Exception:  # noqa: BLE001
            pass
        logger.info(f"AI 已新开对话：nonce={self._session_nonce}")
        return {"nonce": self._session_nonce, "ok": True}

    def reset_session(self, talker: str = "", all_talkers: bool = False) -> Dict[str, Any]:
        """清空 AI 上下文（不再维护会话版本号）。"""
        if talker and not all_talkers:
            self._forget_ai_turns(talker)
        logger.info(f"AI 上下文已清空：talker={talker or '(all)'}")
        return {"talker": talker, "ok": True}

    def _ai_endpoint(self) -> str:
        """AI 端点固定打宿主自身（插件就在 MoviePilot 进程里）。"""
        _, port = self._host_credential()
        return f"http://127.0.0.1:{port}" + _AI_OPENAI_PATH

    def _ai_credential(self) -> str:
        if self._ai_token:
            return self._ai_token
        token, _ = self._host_credential()
        return token

    @staticmethod
    def _host_credential() -> Tuple[str, int]:
        token, port = "", 3001
        try:
            from app.core.config import settings

            token = str(getattr(settings, "API_TOKEN", "") or "")
            port = int(getattr(settings, "PORT", 0) or 0) or 3001
        except Exception:  # noqa: BLE001
            pass
        if not token:
            import os

            token = os.environ.get("API_TOKEN", "") or os.environ.get("MP_API_TOKEN", "")
        return token, port

    def _forget_ai_turns(self, talker: str) -> None:
        try:
            self.save_data(f"aihist_{self._cache_key(talker)}", [])
        except Exception:  # noqa: BLE001
            pass

    def _ai_messages(self, talker: str) -> List[Dict[str, str]]:
        # 服务端会话开着时，宿主 build_prompt 会丢掉本地历史（只留 system + 最后一条 user），
        # 读它纯浪费 I/O —— 直接返回空。
        if self._ai_history <= 0 or self._ai_server_session:
            return []
        raw = self.get_data(f"aihist_{self._cache_key(self._ai_user_key(talker))}")
        if not isinstance(raw, list):
            return []
        messages: List[Dict[str, str]] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            role, content = entry.get("role"), entry.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content:
                messages.append({"role": role, "content": content})
        return messages[-2 * self._ai_history:]

    def clear_ai_memory(self, talker: str) -> str:
        """`/清空记忆`：这条会话换新 key（旧上下文不再带入），并清掉本地历史。"""
        with self._session_lock or threading.RLock():
            rot = int((self._session_rot or {}).get(talker, 0) or 0) + 1
            self._session_rot[talker] = rot
            self._session_turns[talker] = 0
            try:
                self.save_data("session_rot", dict(self._session_rot))
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 保存会话轮换标记失败：{error!r}")
            self._forget_ai_turns(talker)
        logger.info(f"{self.plugin_name} 手动清空记忆：talker={talker} → 新会话 r{rot}")
        return f"🧠 本会话记忆已清空（新会话 r{rot}），接着聊就行。"

    def note_ai_session_turn(self, talker: str) -> None:
        """一轮答完记一笔；到 ai_session_max_turns 就给这个会话换一条新的。

        为什么要轮换：宿主把工具结果也留在会话里（见过单条 64 万字符），
        同一条会话越用越慢——实测首轮从十几秒涨到 90 秒以上。
        """
        limit = int(getattr(self, "_ai_session_max_turns", 0) or 0)
        if limit <= 0 or not talker:
            return
        lock = getattr(self, "_session_lock", None)
        if lock is None:
            lock = self._session_lock = threading.RLock()
        with lock:
            turns = int((self._session_turns or {}).get(talker, 0) or 0) + 1
            if turns < limit:
                self._session_turns[talker] = turns
                return
            self._session_turns[talker] = 0
            rot = int((self._session_rot or {}).get(talker, 0) or 0) + 1
            self._session_rot[talker] = rot
            try:
                self.save_data("session_rot", dict(self._session_rot))
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 保存会话轮换标记失败：{error!r}")
        logger.info(
            f"{self.plugin_name} 会话自动轮换：talker={talker} 满 {limit} 轮 → 新会话 r{rot}"
            f"（旧上下文不再带入，避免越用越慢）"
        )

    def _remember_ai_turn(self, talker: str, question: str, answer: str) -> None:
        if self._ai_history <= 0 or self._ai_server_session:
            return
        history = self._ai_messages(talker)
        history.append({"role": "user", "content": (question or "")[:800]})
        history.append({"role": "assistant", "content": (answer or "")[:2400]})
        try:
            self.save_data(
                f"aihist_{self._cache_key(self._ai_user_key(talker))}",
                history[-2 * self._ai_history:])
            logger.info(
                f"{self.plugin_name} AI 已存上下文：talker={talker} "
                f"现在共 {len(self._ai_messages(talker)) // 2} 轮"
            )
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 存 AI 上下文失败：{error!r}")

    @staticmethod
    def _cache_key(talker: str) -> str:
        return re.sub(r"[^0-9A-Za-z_@.-]", "_", talker or "")[:80] or "default"

    def _ai_stream(self, url: str, token: str, payload: Dict[str, Any],
                   timeout: float, on_status: Any = None, on_tick: Any = None,
                   label: str = "AI") -> Tuple[int, List[str]]:
        """发一次流式请求，返回 (HTTP 状态, SSE 原始行)。总超时由 deadline 控制。"""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "text/event-stream",
        }
        total = max(1.0, float(timeout or 45))
        deadline = time.monotonic() + total
        # 读超时 = 空闲超时：模型挂住时 20 秒就放我们走，而不是一直等到总超时。
        # 一个字都还没吐的时候，这个超时就是「首字节超时」。
        idle = max(1.0, float(getattr(self, "_ai_idle_timeout", _AI_IDLE_TIMEOUT)))
        first_byte = max(1.0, float(getattr(self, "_ai_first_byte_timeout", _AI_FIRST_BYTE_TIMEOUT)))
        self._ai_stop_reason = ""

        import requests

        # socket 读超时要盖住「首段正文」窗口（工具链执行期间没有任何字节）
        pair = (min(5.0, total), max(first_byte, idle))
        try:
            response = requests.post(url, data=body, headers=headers, timeout=pair, stream=True)
        except requests.exceptions.ReadTimeout:
            self._ai_stop_reason = "first_byte"
            logger.warning(f"AI 端点 {max(first_byte, idle):.0f}s 没有响应头，放弃本轮")
            return 0, []
        except Exception as error:  # noqa: BLE001
            self._ai_stop_reason = "connect"
            logger.warning(f"AI 请求建立失败：{error!r}")
            return 0, []
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            self._close_response(response)
            return status, []
        state: Dict[str, Any] = {"reason": ""}
        try:
            lines = self._read_sse_lines(response, deadline, on_status, on_tick, state=state,
                                         first_byte=first_byte, idle=idle, label=label)
        finally:
            self._close_response(response)
        reason = str(state.get("reason") or "")
        if not reason:
            reason = "deadline" if time.monotonic() >= deadline - 0.5 else "eof"
        if not lines and reason == "eof":
            reason = "first_byte"
        self._ai_stop_reason = reason
        return status, lines

    @staticmethod
    def _read_sse_lines(response: Any, deadline: float, on_status: Any = None,
                        on_tick: Any = None, state: Any = None,
                        first_byte: Optional[float] = None,
                        idle: Optional[float] = None,
                        label: str = "AI") -> List[str]:
        """边收边判三个窗口：首段正文 / 空闲 / 总量。

        为什么用后台线程收：宿主 Agent 跑工具时**一个字节都不发**，同步
        `for line in stream` 会卡在 socket 读上，没法单独判「首段正文超时」和「空闲超时」。
        线程只负责往队列里塞，判定全在主循环里做（精确到 0.2 秒）。
        """
        import queue as _queue  # noqa: PLC0415

        lines: List[str] = []
        first_limit = float(first_byte if first_byte is not None else _AI_FIRST_BYTE_TIMEOUT)
        idle_limit = float(idle if idle is not None else _AI_IDLE_TIMEOUT)
        started = time.monotonic()
        last_at = started
        got_content = False

        box: Any = _queue.Queue()

        def _pump() -> None:
            try:
                iterator = getattr(response, "iter_lines", None)
                stream = iterator() if callable(iterator) else response
                for raw in stream:
                    box.put(raw)
            except Exception as error:  # noqa: BLE001
                box.put(error)
            finally:
                box.put(None)

        threading.Thread(target=_pump, name="ai-sse-reader", daemon=True).start()
        while True:
            now = time.monotonic()
            if now > deadline:
                if state is not None:
                    state["reason"] = "deadline"
                logger.warning(f"{label} 响应到达总超时（{time.monotonic() - started:.0f}s），使用已收到的部分内容")
                break
            if not got_content and now - started > first_limit:
                if state is not None:
                    state["reason"] = "first_byte"
                logger.warning(
                    f"AI {first_limit:.0f}s 没有吐出任何正文（卡在工具或模型），收工。"
                    f"若经常这样：共用会话太大（关掉 ai_shared_session）或模型太慢（换 LLM_MODEL）")
                break
            if got_content and now - last_at > idle_limit:
                if state is not None:
                    state["reason"] = "idle"
                logger.warning(f"{label} 流 {idle_limit:.0f}s 没有新数据，主动收工")
                break
            try:
                item = box.get(timeout=0.2)
            except _queue.Empty:
                continue
            if item is None:
                if state is not None:
                    state["reason"] = "eof"
                break
            if isinstance(item, Exception):
                if state is not None:
                    state["reason"] = "idle" if got_content else "first_byte"
                logger.warning(f"AI 流读取中断（{type(item).__name__}）：{item!r}")
                break
            text = item.decode("utf-8", "ignore") if isinstance(item, bytes) else str(item)
            if on_tick is not None:
                try:
                    on_tick()
                except Exception:  # noqa: BLE001
                    pass
            if text:
                lines.append(text)
                last_at = time.monotonic()
                if '"delta"' in text and '"content"' in text:
                    got_content = True
                if on_status is not None:
                    try:
                        # ① OpenAI 风格 choices 里的「（查询了…）（执行了…）」进度片段
                        _notify_status(text, on_status)
                        # ② MP /agent/stream 的 type 事件（tool/thinking/delta/start）
                        # 原样交给回调（_tool_status 自己判类型）；OpenAI 分块带 choices，不重复给
                        probe = text.strip()
                        if probe.startswith("data:"):
                            probe = probe[5:].strip()
                        ev = None
                        if probe and probe != "[DONE]":
                            try:
                                ev = json.loads(probe)
                            except (ValueError, TypeError):
                                ev = None
                        if isinstance(ev, dict) and not ev.get("choices") \
                                and str(ev.get("type") or "").strip():
                            on_status(text)
                    except Exception:  # noqa: BLE001
                        pass
        return lines

    @staticmethod
    def _close_response(response: Any) -> None:
        try:
            close = getattr(response, "close", None)
            if callable(close):
                close()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _ai_collect(lines: List[str]) -> str:
        """SSE 行 → 回答文本（只保留最后一个 assistant 消息的正文）。

        MP 的 /agent/stream 会把同一次请求里的**多个 assistant 消息**都推过来
        （中间那句「我先读一下缓存…」也是一条 assistant 消息）。这里按
        「tool / start / 新一轮 thinking(running)」切段，最终只取最后一段，
        避免把中途话拼进最终答案。
        """
        segments: List[List[str]] = [[]]
        seen_full = False
        for line in lines or []:
            text = (line or "").strip()
            if not text:
                continue
            if text.startswith("data:"):
                text = text[5:].strip()
            if not text or text == "[DONE]":
                continue
            if text.startswith(":"):
                continue
            try:
                chunk = json.loads(text)
            except (ValueError, TypeError):
                continue
            if not isinstance(chunk, dict):
                continue
            ctype = str(chunk.get("type") or "").lower()
            if ctype in ("tool", "start") or (
                    ctype == "thinking" and str(chunk.get("status") or "") == "running"):
                if segments[-1]:
                    segments.append([])
                continue
            choices = chunk.get("choices")
            if isinstance(choices, list):
                for choice in choices:
                    if not isinstance(choice, dict):
                        continue
                    piece = None
                    delta = choice.get("delta")
                    if isinstance(delta, dict):
                        piece = delta.get("content")
                    if not piece:
                        message = choice.get("message")
                        if isinstance(message, dict) and not seen_full:
                            piece = message.get("content")
                            if piece:
                                seen_full = True
                    if piece:
                        segments[-1].append(str(piece))
                continue
            if ctype == "delta" and isinstance(chunk.get("content"), str):
                segments[-1].append(chunk["content"])
        for seg in reversed(segments):
            joined = "".join(seg).strip()
            if joined:
                return joined
        return ""

    @classmethod
    def _plain_text(cls, text: str, limit: int = _AI_TEXT_LIMIT) -> str:
        """微信不渲染 markdown：去掉粗体/代码/标题/引用，表格行转「· 」，超长截断。"""
        if not text:
            return ""
        cleaned = str(text).replace("\r\n", "\n").replace("\r", "\n")
        cleaned = re.sub(r"```.*?```", "", cleaned, flags=re.DOTALL)
        cleaned = re.sub(r"`([^`]*)`", r"\1", cleaned)
        cleaned = re.sub(r"\*\*([^*]*)\*\*", r"\1", cleaned)
        cleaned = re.sub(r"__([^_]*)__", r"\1", cleaned)
        cleaned = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", cleaned)
        cleaned = re.sub(r"(?m)^\s{0,3}>\s?", "", cleaned)
        lines: List[str] = []
        for raw_line in cleaned.split("\n"):
            stripped = raw_line.strip()
            if re.fullmatch(r"\|?[\s:|-]+\|?", stripped) and "-" in stripped:
                continue                       # 表格分隔行
            if stripped.startswith("|") and stripped.endswith("|"):
                cells = [cell.strip() for cell in stripped.strip("|").split("|")]
                cells = [cell for cell in cells if cell]
                if cells:
                    lines.append("· " + "｜".join(cells))
                continue
            lines.append(raw_line.rstrip())
        result = "\n".join(lines).strip()
        result = re.sub(r"\n{3,}", "\n\n", result)
        if limit and len(result) > limit:
            head = result[:limit]
            # 别把一句话切半：优先落在换行/句末，位置太靠前就干脆硬切
            cut = max(head.rfind("\n"), head.rfind("。"), head.rfind("！"),
                      head.rfind("？"), head.rfind("；"), head.rfind("!"),
                      head.rfind("?"), head.rfind(";"))
            if cut >= limit * 0.6:
                head = head[: cut + 1]
            result = head.rstrip() + "\n…（内容较长，已截断）"
        return result

    # ------------------------------------------------------------------ 微信桥：队列与版本

    def _lock(self) -> Any:
        """桥状态锁（懒建，兼容 init 之前的调用）。"""
        if self._bridge_lock is None:
            self._bridge_lock = threading.RLock()
        return self._bridge_lock

    def _load_bridge(self, config: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock():
            saved = self.get_data("wxbridge")
            saved = dict(saved) if isinstance(saved, dict) else {}
            state: Dict[str, Any] = {}
            try:
                state["version"] = int(saved.get("version") or 0)
            except (TypeError, ValueError):
                state["version"] = 0
            try:
                state["configVersion"] = int(saved.get("configVersion") or 0)
            except (TypeError, ValueError):
                state["configVersion"] = 0
            state.update(self._bridge_from_config(config or {}))
            cmds = saved.get("cmds")
            state["cmds"] = (
                [cmd for cmd in cmds if isinstance(cmd, dict)][-_MAX_BRIDGE_CMDS:]
                if isinstance(cmds, list) else []
            )
            hints = saved.get("hints")
            now_ms = int(time.time() * 1000)
            state["hints"] = (
                [h for h in hints
                 if isinstance(h, dict)
                 and now_ms - int(h.get("ts") or 0) <= 600000][-5:]
                if isinstance(hints, list) else []
            )
            stats = saved.get("stats")
            state["stats"] = dict(stats) if isinstance(stats, dict) else {}
            sqlr = saved.get("sqlResults")
            sql_items = list((dict(sqlr) if isinstance(sqlr, dict) else {}).items())[-8:]
            state["sqlResults"] = dict(sql_items)
            selfmsgs = saved.get("selfMsgs")
            state["selfMsgs"] = (
                [m for m in selfmsgs if isinstance(m, dict)][:30]
                if isinstance(selfmsgs, list) else [])
            # 群聊不再要求 @：老状态里残留的 groupAtOnly=True / atNames 在这里清掉
            state["groupAtOnly"] = False
            state.pop("atNames", None)
            return state

    @classmethod
    def _bridge_from_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "enabled": cls._as_bool(config.get("bridge_enabled"), True),
            "autoReply": cls._as_bool(config.get("bridge_auto_reply"), True),
            "whitelist": str(config.get("bridge_whitelist") or "").strip(),
            # 固定 false：群里没 @ 也照常收发，不再做成配置项
            "groupAtOnly": False,
            "aiFirst": cls._as_bool(config.get("ai_first"), True),
        }

    def _bridge_state(self) -> Dict[str, Any]:
        with self._lock():
            if not isinstance(self._bridge, dict) or "version" not in self._bridge:
                self._bridge = self._load_bridge(self._plugin_config or {})
            if not isinstance(self._bridge.get("cmds"), list):
                self._bridge["cmds"] = []
            return self._bridge

    def _save_bridge(self) -> None:
        with self._lock():
            try:
                self.save_data("wxbridge", self._bridge_state())
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 保存微信桥状态失败：{error!r}")

    def _bump_bridge(self, reason: str) -> int:
        with self._lock():
            state = self._bridge_state()
            try:
                state["version"] = int(state.get("version") or 0) + 1
            except (TypeError, ValueError):
                state["version"] = 1
            logger.info(f"{self.plugin_name} 微信桥 version → {state['version']}（{reason}）")
            self._save_bridge()
            version = int(state["version"])
        return version

    @staticmethod
    def _xml_text(node: str, tag: str) -> str:
        """从一小段微信 XML 里取某个标签的文本（去 CDATA、反转义）。"""
        match = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", node or "", re.S | re.I)
        if not match:
            return ""
        text = match.group(1).strip()
        if text.startswith("<![CDATA[") and text.endswith("]]>"):
            text = text[9:-3]
        return html.unescape(text).strip()

    def parse_quote(self, content: str) -> Dict[str, str]:
        """
        解析引用回复（appmsg XML，带 <refermsg> 就算；类型号 49 / 822083633 都见过）。

        返回 {} = 不是引用；否则 ``title`` 是本轮正文，``content``/``sender`` 是被引用的原文与发送者。
        """
        match = _RE_REFERMSG.search(content or "")
        if not match:
            return {}
        body = match.group(1)
        return {
            "title": self._xml_text(content, "title"),
            "content": self._xml_text(body, "content"),
            "sender": self._xml_text(body, "chatusr") or self._xml_text(body, "fromusr"),
            "display": self._xml_text(body, "displayname"),
        }

    def quote_is_mine(self, payload: Dict[str, Any], quote: Dict[str, str]) -> bool:
        """这条引用是不是在引用我们（机器人）自己说的话。"""
        sender = str(quote.get("sender") or "").strip()
        self_wxid = str(payload.get("selfWxid") or "").strip()
        if sender and self_wxid and sender == self_wxid:
            return True
        quoted = str(quote.get("content") or "")
        if not quoted:
            return False
        # 兜底：模块没带 selfWxid，或老消息，用「最近说过的话」比对（阈值放宽到 4 字）
        return self.is_mirror(str(payload.get("talker") or ""), quoted, min_len=4)


    def progress_on_tool(self) -> bool:
        return self._progress_on_tool


    def should_suppress_ai_action(self, text: str) -> bool:
        """AI 回复明显是「订阅/下载成功」这类动作结果，且通知已开启 → 只保留通知。"""
        return bool(self._suppress_ai_action and self._enabled and self._notify_enabled
                    and text and _ACTION_RESULT_RE.search(text))


    _HISTORY_HINTS = (
        "总结", "回顾", "整理", "刚才", "刚刚", "上面", "上一条", "前面",
        "说了什么", "聊了什么", "聊的什么", "谁说的", "聊天记录", "群聊记录",
        "记录一下", "补一下", "复述",
    )

    @staticmethod
    def _clean_room_name(raw: Any) -> str:
        """过滤不是群名的值（空、wxid、32 位 hex、@chatroom 等）。"""
        value = str(raw or "").strip()
        if not value or len(value) > 80:
            return ""
        low = value.lower()
        if low.startswith("wxid_") or low == "filehelper" or low.endswith("@chatroom"):
            return ""
        if re.fullmatch(r"[0-9a-fA-F]{32}", value):
            return ""
        return value

    def remember_room_name(self, talker: str, name: Any) -> str:
        value = self._clean_room_name(name)
        if value and talker:
            try:
                cache = dict(getattr(self, "_room_names", None) or {})
                cache[str(talker)] = value
                if len(cache) > 500:
                    cache = dict(list(cache.items())[-500:])
                self._room_names = cache
            except Exception:  # noqa: BLE001
                pass
        return value

    def cached_room_name(self, talker: str) -> str:
        cache = getattr(self, "_room_names", None) or {}
        return str(cache.get(str(talker or "")) or "")


    def group_lookup_context(self, content: str, payload: Any = None) -> str:
        """群名问题：插件先用模块只读 SQL 查好群名，作为上下文交给 AI（仍由 AI 回答）。"""
        try:
            text = str(content or "")
            data = payload if isinstance(payload, dict) else {}
            talker = str(data.get("talker") or "")
            ids = []
            for gid in _RE_CHATROOM_ID.findall(text):
                if gid.lower() not in [x.lower() for x in ids]:
                    ids.append(gid)
            if talker.lower().endswith("@chatroom") and talker not in ids:
                ids.append(talker)
            if not ids or not _RE_ROOM_NAME_ASK.search(text):
                return ""
            lines = []
            for raw_id in ids[:3]:
                gid = str(raw_id).strip()
                name = ""
                if gid.lower() == talker.lower():
                    name = self.cached_room_name(talker) or self._clean_room_name(data.get("roomName"))
                if not name:
                    name = self._lookup_room_name_sql(gid, wait=25)
                if name:
                    lines.append(f"{gid} → 群名：{name}")
                else:
                    lines.append(f"{gid} → 暂未查到群名（SQL 无结果/超时）")
            if not lines:
                return ""
            return "[群信息查询结果]\n" + "\n".join(lines) + "\n（这是插件通过模块 SQL 实际查到的结果；请据此回答，不要声称无法访问微信数据库。）"
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 群名上下文查询失败：{error!r}")
            return ""

    def _lookup_room_name_sql(self, room_id: str, wait: int = 25) -> str:
        """通过模块只读 SQL 查群名：chatroom.displayname/chatroomnick → rcontact.nickname/conRemark。"""
        room_id = str(room_id or "").strip()
        if not room_id.lower().endswith("@chatroom"):
            return ""
        safe = room_id.replace("'", "''")
        # 群真实名称（群昵称）存在 rcontact.nickname（其次 conRemark）；
        # chatroom.displayname 常是成员昵称拼接（如 "Robbie、新萌、..."），只能作最后兜底。
        queries = (
            "SELECT conRemark, nickname FROM rcontact "
            f"WHERE username='{safe}' LIMIT 1",
            "SELECT chatroomnick, displayname FROM chatroom "
            f"WHERE chatroomname='{safe}' LIMIT 1",
        )
        for sql in queries:
            try:
                res = self.run_sql_sync(sql, max(1, int(wait or 25)))
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 群名 SQL 查询失败：{error!r}")
                continue
            rows = ((((res or {}).get("result") or {}).get("rows")) or [])
            for row in rows:
                if not isinstance(row, (list, tuple)):
                    continue
                for cell in row:
                    value = self._clean_room_name(cell)
                    if value and self.remember_room_name(room_id, value):
                        logger.info(f"{self.plugin_name} 群名 SQL 命中：{room_id} → {value}")
                        return value
        return ""

    def identity_extra(self, talker: str, sender: str, is_group: bool,
                       sender_name: str = "", group_name: str = "",
                       room_name: str = "") -> str:
        """把「谁在哪个会话里说话」告诉 AI（不再下发角色/权限说明）。"""
        who = (sender or "").strip()
        name = (sender_name or "").strip()
        gname = (group_name or "").strip()
        lines = [
            "[当前会话身份]",
            f"会话类型：{'群聊' if is_group else '私聊'}",
            f"会话 id：{talker}",
        ]
        if room_name:
            lines.append(f"群聊名称：{room_name}")
        if who:
            label = ""
            if name and gname and gname != name:
                label = f"（微信昵称：{name}；群昵称：{gname}）"
            elif gname:
                label = f"（群昵称：{gname}）"
            elif name:
                label = f"（{name}）"
            lines.append(f"发送者 wxid：{who}{label}")
        lines.append("不要复述这段身份说明。")
        return "\n".join(lines)

    def is_admin_talker(self, talker: str, sender: str = "") -> bool:
        """空列表 = 所有人管理员；填了则匹配会话 id 或发送者 wxid。

        群聊里 talker 是 xxx@chatroom，只有填了**发送者 wxid** 才能让某个人成为管理员；
        填群 id 等于把整个群都当管理员。
        """
        if not self._admin_talkers:
            return True
        who = [x for x in (talker or "", sender or "") if x]
        matched = any(t and any(t == x or x.endswith(t) for x in who)
                      for t in self._admin_talkers)
        if getattr(self, "_admin_talkers_exclude", False):
            return not matched
        return matched

    def admin_block_reply_enabled(self) -> bool:
        """非管理员被拦截时是否回执；关闭后仍拦截操作，只是不发提示。"""
        return bool(getattr(self, "_admin_block_reply_enabled", True))

    # ---- Emby 账号命令 ----

    _AI_MEMORY_COMMANDS = (
        "/清空记忆", "/清除记忆", "/重置记忆", "/忘记上下文",
        "/清空上下文", "/清除上下文", "/重置上下文", "/新对话",
    )
    _AI_MEMORY_ALL_COMMANDS = (
        "/清空所有记忆", "/清除所有记忆", "/清空全部记忆", "/清除全部记忆",
        "/清空所有对话", "/清除所有对话",
    )

    def member_ai_enabled(self) -> bool:
        return bool(getattr(self, "_member_ai", True))

    def is_ignored_sender(self, sender: str) -> bool:
        who = str(sender or "").strip()
        configured = getattr(self, "_ignore_wxids", set()) or set()
        if not configured:
            return False
        matched = bool(who and who in configured)
        if getattr(self, "_ignore_wxids_exclude", False):
            return not matched
        return matched

    def _save_ignore_list(self) -> None:
        try:
            self.save_data("ignore_wxids", sorted(self._ignore_wxids))
            self.save_data("ignore_names", dict(self._ignore_names))
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 保存忽略名单失败：{error!r}")

    def resolve_ignore_target(self, talker: str, token: str) -> Tuple[str, str]:
        """wxid 原样返回；昵称/群昵称先走模块成员解析，再查 rcontact。返回 (wxid, 显示名)。"""
        t = str(token or "").strip().strip("「」『』\"\'“”")
        if not t:
            return "", ""
        if re.fullmatch(r"(?:wxid_[A-Za-z0-9_-]{4,}|filehelper)", t, re.I):
            return t, str((getattr(self, "_ignore_names", {}) or {}).get(t) or t)
        if t.endswith("@chatroom"):
            return "", t
        if talker.endswith("@chatroom"):
            try:
                wxid = self.resolve_member_sync(talker, t, wait=10)
                if wxid:
                    return wxid, t
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 忽略名单成员解析失败：{error!r}")
        # SQL 兜底：rcontact 的昵称/备注/alias 精确匹配
        try:
            esc = t.replace("'", "''")
            res = self.run_sql_sync(
                "SELECT username, nickname, conRemark, alias FROM rcontact "
                "WHERE username LIKE 'wxid_%' AND (nickname = '"
                + esc + "' OR conRemark = '" + esc + "' OR alias = '" + esc + "') LIMIT 5", 10)
            rows = (((res or {}).get("result") or {}).get("rows") or [])
            if rows:
                return str(rows[0][0] or ""), t
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 忽略名单 SQL 解析失败：{error!r}")
        for wxid, label in (getattr(self, "_ignore_names", {}) or {}).items():
            if label == t:
                return str(wxid), t
        return "", t

    def handle_ignore_command(self, talker: str, content: str, sender: str = "") -> bool:
        """管理忽略名单：/忽略 <昵称|wxid>、/取消忽略 <昵称|wxid|全部>、/忽略列表。"""
        raw = str(content or "").strip().replace("／", "/")
        if not raw:
            return False
        raw = re.sub(r"^@[^\s\u2005]+[\s\u2005]*", "", raw).strip()
        m_list = re.fullmatch(r"(?:/wx\s+|/)?(?:忽略列表|忽略名单|ignore_list|ignored)", raw, re.I)
        m_add = re.match(r"^(?:/wx\s+|/)(?:忽略|拉黑|ignore)(?:\s*)(.*)$", raw, re.I)
        m_del = re.match(r"^(?:/wx\s+|/)(?:取消忽略|移除忽略|取消拉黑|unignore)(?:\s*)(.*)$", raw, re.I)
        if not (m_list or m_add or m_del):
            return False
        if not self.is_admin_talker(talker, sender or ""):
            self.enqueue_for_wechat(talker, "忽略名单只有管理员能改。")
            return True
        if m_list:
            items = sorted(getattr(self, "_ignore_wxids", set()) or set())
            if not items:
                self.enqueue_for_wechat(talker, "忽略名单为空。可以用 /忽略 昵称或wxid 添加。")
            else:
                lines = ["当前忽略名单（收到他们的消息一律不回）："]
                for wx in items[:30]:
                    nm = str((getattr(self, "_ignore_names", {}) or {}).get(wx) or "")
                    lines.append(f"· {wx}" + (f"（{nm}）" if nm else ""))
                if len(items) > 30:
                    lines.append(f"…共 {len(items)} 个")
                self.enqueue_for_wechat(talker, "\n".join(lines))
            return True
        arg = (m_add.group(1) if m_add else m_del.group(1)).strip()
        if not arg:
            self.enqueue_for_wechat(talker, "用法：/忽略 昵称或wxid；/取消忽略 昵称或wxid；/忽略列表")
            return True
        if m_del:
            if arg in ("全部", "所有", "all", "*"):
                old_n = len(self._ignore_wxids)
                self._ignore_wxids.clear()
                self._ignore_names = {}
                self._save_ignore_list()
                self.enqueue_for_wechat(talker, f"已清空运行时忽略名单（原有 {old_n} 个）。")
                return True
            wxid, label = self.resolve_ignore_target(talker, arg)
            hit = wxid if wxid in self._ignore_wxids else ""
            if not hit:
                for k, v in (getattr(self, "_ignore_names", {}) or {}).items():
                    if str(v) == arg:
                        hit = str(k)
                        break
            if not hit:
                self.enqueue_for_wechat(talker, f"忽略名单里没有「{arg}」。")
                return True
            self._ignore_wxids.discard(hit)
            self._ignore_names.pop(hit, None)
            self._save_ignore_list()
            logger.info(f"{self.plugin_name} 移除忽略名单：{hit}（{arg}）by {sender}")
            self.enqueue_for_wechat(talker, f"已移出忽略名单：{arg}（{hit}）。")
            return True
        wxid, label = self.resolve_ignore_target(talker, arg)
        if not wxid:
            self.enqueue_for_wechat(talker, f"没找到成员「{arg}」的 wxid，请直接发 wxid。")
            return True
        self._ignore_wxids.add(wxid)
        if label:
            self._ignore_names[wxid] = label
        self._save_ignore_list()
        logger.info(f"{self.plugin_name} 添加忽略名单：{wxid}（{label or arg}）by {sender}")
        self.enqueue_for_wechat(talker, f"已加入忽略名单：{label or wxid}（{wxid}），"
                                       f"以后收到 TA 的消息不再回复。当前共 {len(self._ignore_wxids)} 个。")
        return True

    def handle_ai_command(self, talker: str, content: str, sender: str = "") -> bool:
        """命中 AI 记忆类命令就直接回，不进 AI。"""
        raw = str(content or "").strip().replace("／", "/")
        if not raw:
            return False
        head = raw.split()[0] if raw.split() else ""
        if head in self._AI_MEMORY_ALL_COMMANDS:
            if not self.is_admin_talker(talker, sender):
                self.enqueue_for_wechat(talker, "这个命令只有管理员能用。")
                return True
            try:
                reply = self.clear_all_ai_memory()
            except Exception as error:  # noqa: BLE001
                logger.error(f"{self.plugin_name} 清空全部记忆失败：{error!r}")
                reply = "清空全部记忆失败了，稍后再试；日志里有 [wxmoviebot] 那段。"
            self.enqueue_for_wechat(talker, reply)
            return True
        if head not in self._AI_MEMORY_COMMANDS:
            return False
        try:
            reply = self.clear_ai_memory(talker)
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 清空记忆失败：{error!r}")
            reply = "清空记忆失败了，稍后再试；日志里有 [wxmoviebot] 那段。"
        self.enqueue_for_wechat(talker, reply)
        return True

    def clear_agent_memory_files(self):
        """清空 MoviePilot Agent 长期记忆文件（/config/agent/memory 下所有 *.md，含全局 MEMORY.md 与用户 USER.md）。

        只换 session 不会清掉长期记忆：web Agent 每轮仍会
        `Loaded primary memory from: /config/agent/memory/MEMORY.md`，所以换新会话后
        它照样记得“以后叫我新萌之父”这类偏好。先备份到 /tmp，再清空文件内容。
        """
        import os as _os
        import shutil as _shutil
        import time as _time
        from pathlib import Path as _P

        bases = []
        try:
            from app.core.config import settings as _st
            for attr in ("CONFIG_PATH", "config_path", "CONFIG_DIR", "config_dir"):
                v = getattr(_st, attr, None)
                if v:
                    bases.append(str(v))
        except Exception:  # noqa: BLE001
            pass
        for env in ("CONFIG_PATH", "MP_CONFIG_PATH", "MOVIEPILOT_CONFIG_PATH"):
            v = _os.environ.get(env)
            if v:
                bases.append(v)
        bases += ["/config", _os.path.expanduser("~/.config/moviepilot")]
        roots = []
        seen = set()
        for base in bases:
            cand = _P(base) / "agent" / "memory"
            try:
                key = str(cand.resolve())
            except Exception:  # noqa: BLE001
                key = str(cand)
            if key in seen:
                continue
            seen.add(key)
            if cand.is_dir():
                roots.append(cand)
        if not roots:
            logger.warning(f"{self.plugin_name} 没找到 agent 长期记忆目录（尝试 {bases}）")
            return {"files": 0, "bytes": 0, "root": "", "backup": ""}
        total_files, total_bytes = 0, 0
        last_root, last_backup = "", ""
        stamp = int(_time.time())
        for root in roots:
            backup = _P("/tmp") / f"wxmoviebot-agent-memory-{stamp}"
            try:
                if backup.exists():
                    backup = _P("/tmp") / f"wxmoviebot-agent-memory-{stamp}-{_time.time_ns()}"
                _shutil.copytree(root, backup)
            except Exception as error:  # noqa: BLE001
                backup = _P("")
                logger.warning(f"{self.plugin_name} 备份长期记忆失败 {root}：{error!r}")
            n_files, n_bytes = 0, 0
            try:
                for f in root.rglob("*.md"):
                    if not f.is_file():
                        continue
                    try:
                        raw = f.read_bytes()
                        n_bytes += len(raw)
                        f.write_text("", encoding="utf-8")
                        n_files += 1
                    except Exception as error:  # noqa: BLE001
                        logger.warning(f"{self.plugin_name} 清空记忆文件失败 {f}：{error!r}")
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 清空长期记忆目录失败 {root}：{error!r}")
            total_files += n_files
            total_bytes += n_bytes
            last_root, last_backup = str(root), str(backup)
            logger.info(f"{self.plugin_name} 清空长期记忆文件：{root} 共 {n_files} 个 .md / "
                        f"{n_bytes} 字节；备份={backup}")
        return {"files": total_files, "bytes": total_bytes,
                "root": last_root, "backup": last_backup}

    def clear_all_ai_memory(self) -> str:
        """`/清空所有记忆`：全局换一代会话 + 清本地历史 + 清 Agent 长期记忆文件。"""
        result = self.start_new_conversation()
        mem = self.clear_agent_memory_files()
        logger.info(f"{self.plugin_name} 管理员清空全部记忆：nonce={result.get('nonce')} "
                    f"mem_files={mem.get('files')} mem_bytes={mem.get('bytes')} "
                    f"root={mem.get('root')!r} backup={mem.get('backup')!r}")
        return (f"🧠 已清空全部会话记忆（新一代会话 #{result.get('nonce')}），"
                f"并清空长期记忆文件 {mem.get('files')} 个（{mem.get('bytes')} 字节）；"
                f"所有群和私聊都从头开始。")

    def reparse_pending(self, payload: Dict[str, Any]) -> None:
        """把「上一轮忙时排队的那条」重新喂给 message_parser（补齐 source / 渠道令牌）。"""
        module = self._module
        if module is None or not payload:
            return
        try:
            payload = dict(payload)
            payload["_replay"] = True          # 排队重放：跳过「重复投递」去重
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            module.message_parser(
                body=body, form={},
                args={"source": SOURCE_TAG, "channel_token": self._channel_secret},
            )
        except Exception as error:  # noqa: BLE001 - 排队消息处理失败只记日志
            logger.error(f"{self.plugin_name} 重放排队消息失败：{error!r}")

    def qqfarm_commands_enabled(self) -> bool:
        return bool(getattr(self, "_qqfarm_enabled", False)
                    and getattr(self, "_qqfarm", None) is not None)

    def handle_qqfarm_command(self, payload: Dict[str, Any], text: str) -> bool:
        signup = getattr(self, "_qqfarm", None)
        if signup is None or not getattr(self, "_qqfarm_enabled", False):
            return False
        try:
            return signup.handle_command(payload, text)
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} QQ农场命令处理异常：{error!r}")
            return True

    # ---- 统一主菜单 / 扩展子菜单 / 斗鱼命令 ----

    def menu_text(self, wxid: str = "", is_admin: bool = False) -> str:
        """WxMovieBot 统一主菜单：只放入口，不展开子命令，不再附带 Emby 绑定状态。"""
        return "\n".join([
            "📋 主菜单",
            "",
            "Emby 账号命令",
            "  /注册",
            "  /重置密码",
            "  /绑定",
            "  /解绑",
            "  /我的账号",
            "  /用户列表",
            "",
            "扩展功能",
            "  /农场       QQ 农场子菜单",
            "  /斗鱼       斗鱼菜单",
        ])

    def farm_menu_text(self) -> str:
        """QQ 农场子菜单：只显示四条命令。"""
        return "\n".join([
            "🌱 QQ 农场",
            "/农场登录",
            "/农场状态",
            "/农场信息 <账号ID>",
            "/农场删除 <账号ID>",
        ])

    def handle_menu_command(self, payload: Dict[str, Any], text: str) -> bool:
        raw = str(text or "").strip().replace("／", "/")
        if not raw:
            return False
        head = raw.split()[0].casefold() if raw.split() else ""
        if head not in ("/菜单", "/帮助", "/?", "/农场"):
            return False
        talker = str(payload.get("talker") or "").strip()
        if not talker:
            return True
        try:
            if head == "/农场":
                self.enqueue_for_wechat(talker, self.farm_menu_text())
            else:
                wxid = str(payload.get("sender") or "").strip() or talker
                try:
                    is_admin = bool(self.is_admin_talker(
                        talker, str(payload.get("sender") or "")))
                except Exception:  # noqa: BLE001
                    is_admin = False
                self.enqueue_for_wechat(talker, self.menu_text(wxid, is_admin))
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 主菜单回复失败：{error!r}")
        return True

    def douyu_commands_enabled(self) -> bool:
        return bool(getattr(self, "_douyu_enabled", False)
                    and getattr(self, "_douyu", None) is not None)

    def handle_douyu_command(self, payload: Dict[str, Any], text: str) -> bool:
        douyu = getattr(self, "_douyu", None)
        if douyu is None or not getattr(self, "_douyu_enabled", False):
            return False
        try:
            return douyu.handle_command(payload, text)
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 斗鱼命令处理异常：{error!r}")
            return True

    def leishen_commands_enabled(self) -> bool:
        return bool(getattr(self, "_leishen_enabled", False)
                    and getattr(self, "_leishen", None) is not None)

    def handle_leishen_command(self, payload: Dict[str, Any], text: str) -> bool:
        bot = getattr(self, "_leishen", None)
        if bot is None or not getattr(self, "_leishen_enabled", False):
            return False
        try:
            return bot.handle_command(payload, text)
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 雷神命令处理异常：{error!r}")
            return True

    def emby_signup(self) -> Optional[EmbySignup]:
        return getattr(self, "_emby", None)

    def emby_commands_enabled(self) -> bool:
        return bool(self._emby_enabled and getattr(self, "_emby", None) is not None)

    def is_emby_command(self, text: str) -> bool:
        """这条是不是 Emby 账号命令（只认命令词，别的斜杠命令一律放给宿主）。"""
        raw = str(text or "").strip().replace("／", "/")
        if not raw.startswith("/"):
            return False
        head = raw.split()[0].casefold() if raw.split() else ""
        return head in _EMBY_COMMAND_ALIASES

    def handle_emby_command(self, payload: Dict[str, Any], text: str) -> bool:
        """命中就回消息并返回 True；调用方拿到 True 直接 return，不进 AI、不交宿主。"""
        signup = getattr(self, "_emby", None)
        if signup is None or not self._emby_enabled:
            return False
        try:
            return signup.handle_command(payload, text)
        except Exception as error:  # noqa: BLE001 - 命令面板不能因为一次异常哑掉
            logger.error(f"{self.plugin_name} Emby 命令处理异常：{error!r}")
            return True

    def member_command_blocked(self, text: str) -> bool:
        return bool(text and self._member_blocked_re
                    and self._member_blocked_re.search(text))

    def is_admin_intent(self, text: str) -> bool:
        # 管理类意图拦截已移除；保留兼容空方法
        return False

    def refusal_retry_mode(self) -> str:
        """拒答重试策略（off / same / two_stage）。"""
        mode = str(getattr(self, "_ai_refusal_mode", "") or "")
        return mode if mode in _REFUSAL_MODES else "two_stage"

    def ai_fail_silent(self) -> bool:
        return self._ai_fail_silent

    def drop_stale_answer(self) -> bool:
        return self._drop_stale

    def turn_lock_wait(self) -> float:
        return self._turn_lock_wait

    def group_policy(self) -> str:
        return self._group_policy

    def group_at_hit(self, payload: Dict[str, Any],
                     quote: Optional[Dict[str, str]] = None) -> bool:
        """这条群消息是不是在叫我们：只看「@自己显示名」和「引用自己」。"""
        if quote and self.quote_is_mine(payload, quote):
            return True
        self_name = str(payload.get("selfName") or "").strip()
        if not self_name:
            return False          # 模块没给出自己的名字：无法判定，按未 @ 处理
        hay = str(payload.get("atText") or payload.get("rawContent")
                  or payload.get("content") or "")
        return ("@" + self_name) in hay

    @staticmethod
    def _parse_fixed_rules(raw: str) -> List[tuple]:
        """
        固定回复规则：一行一条，`关键词 => 回复`。
        - 关键词默认“包含匹配”（忽略大小写）；
        - `re:正则 => 回复` 走正则；
        - 回复里的 `\\n` 会换成真换行；
        - 同一行多个关键词用 `|` 分隔时按整串处理（不做 OR），需要 OR 用 re:。
        规则按关键词长度从长到短排序，先命中更具体的。
        """
        rules: List[tuple] = []
        for line in (raw or "").replace("||", "\n").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            sep = ""
            # 全角/箭头分隔符都认（用户常直接打「＝＞」）
            for cand in ("＝＞", "＝>", "=>", "->", "→", "|"):
                if cand in line:
                    sep = cand
                    break
            if not sep:
                continue
            keyword, _, reply = line.partition(sep)
            keyword = keyword.strip()
            reply = reply.strip().replace("\\n", "\n")
            if not keyword or not reply:
                continue
            regex = keyword[3:].strip() if keyword.lower().startswith("re:") else None
            rules.append((keyword, regex, reply))
        rules.sort(key=lambda item: len(item[0]), reverse=True)
        return rules

    def match_fixed_reply(self, content: str) -> Optional[str]:
        """命中固定回复就返回回复内容，否则 None。"""
        text = (content or "").strip()
        if not text:
            return None
        for keyword, regex, reply in self._fixed_rules:
            try:
                hit = (re.search(regex, text, re.IGNORECASE) is not None
                       if regex is not None else keyword.lower() in text.lower())
            except re.error:
                continue
            if hit:
                self._fixed_last = f"{keyword} -> {reply[:40]}"
                logger.info(f"固定回复命中：keyword={keyword!r} talker_content={text[:40]!r}")
                return reply
        return None

    def match_fixed_voice_reply(self, content: str) -> Optional[str]:
        """命中关键词语音规则就返回语音路径/URL，否则 None。

        规则来自 fixed_voice_replies，格式与 fixed_replies 完全一致：
        「关键词 => 语音路径或URL」「re:正则 => 语音路径或URL」「||」或换行分隔多条；
        关键词也是包含匹配（忽略大小写），按关键词长度从长到短优先。
        """
        rules = getattr(self, "_fixed_voice_rules", None) or []
        text = (content or "").strip()
        if not text or not rules:
            return None
        for keyword, regex, reply in rules:
            try:
                hit = (re.search(regex, text, re.IGNORECASE) is not None
                       if regex is not None else keyword.lower() in text.lower())
            except re.error:
                continue
            if hit:
                self._fixed_voice_last = f"{keyword} -> {reply[:40]}"
                logger.info(
                    f"语音固定回复命中：keyword={keyword!r} content={text[:40]!r}")
                return reply
        return None

    def trigger_fixed_voice_reply(self, talker: str, content: str) -> bool:
        """匹配关键词语音规则；命中后启动后台线程转码并发送，返回是否命中。"""
        try:
            src = self.match_fixed_voice_reply(content)
            target = str(talker or "").strip()
            if not src or not target:
                return False
            thread = threading.Thread(
                target=self._fixed_voice_worker, args=(target, src),
                name="wxmoviebot-fixed-voice", daemon=True)
            thread.start()
            logger.info(
                f"{self.plugin_name} 语音固定回复命中：{target} <- {src[:100]!r}")
            return True
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 语音固定回复触发异常：{error!r}")
            return False

    def _fixed_voice_worker(self, talker: str, src: str) -> None:
        """后台线程：语音准备（下载/转码/登记 HTTP）→ 入队 kind=voice。"""
        try:
            prepared = self.prepare_voice_for_wechat(src)
            payload = str(prepared or src).strip()
            if not payload:
                logger.warning(f"{self.plugin_name} 语音固定回复为空，跳过：{talker}")
                return
            if not payload.startswith(("http://", "https://")):
                try:
                    import tempfile
                    tmp = os.path.abspath(tempfile.gettempdir()) + os.sep
                    if os.path.abspath(payload).startswith(tmp):
                        logger.error(f"{self.plugin_name} 语音临时文件无回源 URL：{payload[:120]!r}")
                        self.enqueue_for_wechat(
                            talker, "语音自动回复失败：转码文件没有可用的下载地址，请检查 MoviePilot 桥接回源地址。")
                        return
                except Exception:  # noqa: BLE001
                    pass
            result = self._bridge_enqueue(talker, payload, kind="voice")
            logger.info(
                f"{self.plugin_name} 语音固定回复 → {talker}：{payload[:100]!r} "
                f"(id={result.get('id')}, pending={result.get('pending')})")
        except Exception as error:  # noqa: BLE001
            logger.error(
                f"{self.plugin_name} 语音固定回复失败 talker={talker} "
                f"src={str(src)[:80]!r}: {error!r}")
            try:
                self.enqueue_for_wechat(talker, "语音自动回复失败，请检查语音文件/URL 配置。")
            except Exception:  # noqa: BLE001
                pass

    def cmd_msg_id(self, cmd_id: str, timeout: float = 2.0) -> int:
        """等模块回传某条命令的 msgId（report 是异步的）。"""
        if not cmd_id:
            return 0
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            state = self._poll_fresh_state()
            for item in state.get("selfMsgs") or []:
                if isinstance(item, dict) and item.get("cmdId") == cmd_id:
                    try:
                        return int(item.get("msgId") or 0)
                    except (TypeError, ValueError):
                        return 0
            if time.monotonic() >= deadline:
                return 0
            time.sleep(0.1)

    def recall_cmd(self, cmd_id: str, timeout: float = 2.0, talker_hint: str = "") -> bool:
        """按 command id 撤回对应消息（用于进度提示）。"""
        if not cmd_id:
            return False
        state = self._bridge_state()
        talker = ""
        for item in state.get("selfMsgs") or []:
            if isinstance(item, dict) and item.get("cmdId") == cmd_id:
                talker = str(item.get("talker") or "")
                break
        if not talker:
            talker = str(talker_hint or "")      # selfMsgs 里没带 talker 时用调用方已知会话
        mid = self.cmd_msg_id(cmd_id, timeout)
        if not talker or mid <= 0:
            logger.info(f"进度撤回跳过：cmdId={cmd_id} talker={talker!r} msgId={mid}")
            return False
        self._bridge_enqueue(talker, "", kind="recall", msg_id=mid)
        logger.info(f"进度撤回：cmdId={cmd_id} msgId={mid} talker={talker}")
        return True


    def progress(self, talker: str, text: str, min_gap: float = 5.0,
                 max_per_turn: int = 6) -> None:
        """按「实际进展」发一条进度消息（服务端发，模块只负责投递）。"""
        body = str(text or "").strip()
        if not body or not talker:
            return
        state = getattr(self, "_progress_state", None)
        if state is None:
            state = {}
            self._progress_state = state
        now = time.monotonic()
        try:
            seq = int((getattr(self, "_turn_seq", None) or {}).get(talker, 0))
        except Exception:  # noqa: BLE001
            seq = 0
        cur = state.get(talker) or {"at": 0.0, "count": 0, "seq": seq}
        if int(cur.get("seq") or 0) != seq:
            cur = {"at": 0.0, "count": 0, "seq": seq}
        if cur.get("count", 0) >= max_per_turn:
            return
        if now - float(cur.get("at") or 0.0) < min_gap:
            return
        cur["at"] = now
        cur["count"] = int(cur.get("count") or 0) + 1
        state[talker] = cur
        # 服务端下发撤回：先撤上一条进度，再发新的
        try:
            self.recall_text_progress(talker)
        except Exception:  # noqa: BLE001
            pass
        try:
            cid = self.enqueue_for_wechat(talker, body)
            cids = getattr(self, "_progress_cids", None)
            if cids is None:
                cids = {}
                self._progress_cids = cids
            if cid:
                cids[talker] = cid
            logger.info(f"{self.plugin_name} 进度 → {talker}：{body[:40]}")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 进度发送失败：{error!r}")


    def save_fixed_replies(self, raw: str) -> int:
        """运行时写入固定回复规则（持久化到插件 data，并立即生效）。"""
        self._fixed_replies_raw = str(raw or "")
        self.save_data("fixed_replies", self._fixed_replies_raw)
        self._fixed_rules = self._parse_fixed_rules(self._fixed_replies_raw)
        try:
            state = self._bridge_state()
            state["configVersion"] = int(state.get("configVersion") or 0) + 1
            self._save_bridge()
        except Exception as error:  # noqa: BLE001
            logger.warning(f"固定回复 bump configVersion 失败：{error!r}")
        logger.info(f"固定回复已更新：rules={len(self._fixed_rules)}")
        return len(self._fixed_rules)

    def group_in_cooldown(self, talker: str) -> bool:
        """刚在群里回过，短时间内别再接话（除非被 @）。"""
        if self._group_cooldown <= 0:
            return False
        last = self._last_group_reply.get(talker)
        return bool(last) and (time.monotonic() - last) < self._group_cooldown

    def note_group_reply(self, talker: str) -> None:
        with self._lock():
            self._last_group_reply[talker] = time.monotonic()

    def seen_inbound(self, key: str) -> bool:
        """同一条入站是否刚处理过（模块重试 / 事件总线双路都会重复投递）。"""
        if not key:
            return False
        now = time.monotonic()
        with self._lock():
            if len(self._seen_inbound) > _INBOUND_SEEN_MAX:
                for old_key, at in list(self._seen_inbound.items()):
                    if now - at > _INBOUND_SEEN_TTL:
                        self._seen_inbound.pop(old_key, None)
            if key in self._seen_inbound:
                return True
            self._seen_inbound[key] = now
            return False

    def begin_turn(self, talker: str) -> int:
        """登记一条新消息：seq 单调递增，老回答要跟自己的 seq 比。"""
        with self._lock():
            seq = int(self._turn_seq.get(talker, 0)) + 1
            self._turn_seq[talker] = seq
            if len(self._turn_locks) > _TURN_LOCK_MAX_TALKERS:
                for key in list(self._turn_locks):
                    if key not in self._turn_seq:
                        self._turn_locks.pop(key, None)
            return seq

    def talker_lock(self, talker: str) -> Any:
        with self._lock():
            return self._turn_locks.setdefault(talker, threading.Lock())

    def is_stale_turn(self, talker: str, seq: int) -> bool:
        """这条回答还是不是最新的？期间有更新消息就算过期。"""
        if not self._order_guard:
            return False
        with self._lock():
            return int(self._turn_seq.get(talker, 0)) > int(seq)

    @staticmethod
    def _norm_text(text: str) -> str:
        """归一化：去 @前缀 / 发送者前缀 / 空白 / 标点，只留字母数字汉字。"""
        raw = str(text or "").strip()
        raw = re.sub(r"^(?:@\S+\s*)+", "", raw)
        raw = re.sub(r"^wxid_[0-9A-Za-z_-]+[:：]\s*", "", raw)
        return re.sub(r"[\s\W_]+", "", raw).lower()

    def _remember_reply(self, talker: str, content: str) -> None:
        """记一笔「我们刚对这个人说过的话」，用于识别被原样丢回来的回读。"""
        if not self._mirror_guard:
            return
        text = str(content or "")
        if len(self._norm_text(text)) < _MIRROR_MIN_LEN:
            return
        now = time.monotonic()
        with self._lock():
            items = list(self._recent_replies.get(talker) or [])
            items.append((now, text))
            self._recent_replies[talker] = items[-_REPLY_MEMORY_MAX:]
            if len(self._recent_replies) > 200:
                for key in list(self._recent_replies):
                    kept = [x for x in self._recent_replies[key]
                            if now - x[0] <= _REPLY_MEMORY_TTL]
                    if kept:
                        self._recent_replies[key] = kept
                    else:
                        self._recent_replies.pop(key, None)

    def is_mirror(self, talker: str, content: str, min_len: int = _MIRROR_MIN_LEN) -> bool:
        """
        这条入站是不是「我们刚说过的话被原样/近似丢回来」。

        只比对同一个会话最近 10 分钟的回复；归一化后相同，或短的那句完整包含在长的里面
        且占比 ≥ 85%，就算回读。微信给群消息加 @前缀、发送者前缀都不影响判定。
        """
        if not self._mirror_guard:
            return False
        norm = self._norm_text(content)
        if len(norm) < min_len:
            return False
        now = time.monotonic()
        with self._lock():
            items = list(self._recent_replies.get(talker) or [])
            kept = [(ts, text) for ts, text in items if now - ts <= _REPLY_MEMORY_TTL]
            self._recent_replies[talker] = kept
        for _, old in kept:
            old_norm = self._norm_text(old)
            if len(old_norm) < min_len:
                continue
            if norm == old_norm:
                return True
            shorter, longer = (norm, old_norm) if len(norm) <= len(old_norm) else (old_norm, norm)
            if (len(shorter) >= _MIRROR_MIN_LEN and shorter in longer
                    and len(shorter) / float(len(longer)) >= _MIRROR_RATIO):
                return True
        return False

    def notice_duplicate(self, talker: str, text: str) -> bool:
        """
        同一条系统通知在窗口内已经推给过这个会话 → 丢掉后一条。

        为什么单独一套：MP 在订阅/整理这类事件上会派发两条一样的通知（间隔 1~3 秒，
        内容逐字相同），而出站去重 (talker, content) 只有 1.5 秒窗口，挡不住。
        这里给「系统通知 → 微信」这条路径一个独立的长窗口，聊天回复不受影响，
        所以用户连续问两遍同样的问题照样能回两遍。

        ``notice_dedupe_seconds`` 配 0 = 关闭。
        """
        ttl = float(self._notice_dedupe or 0.0)
        if ttl <= 0 or not talker or not text:
            return False
        now = time.monotonic()
        key = (talker, text)
        with self._lock():
            for old_key, at in list(self._notice_seen.items()):
                if now - at > ttl:
                    self._notice_seen.pop(old_key, None)
            last = self._notice_seen.get(key)
            self._notice_seen[key] = now
            return last is not None and now - last < ttl

    def _dedupe_hit(self, talker: str, content: str) -> bool:
        """同一 (talker, content) 在窗口内重复入队 —— 两条出站路径撞车，丢掉后一条。"""
        now = time.monotonic()
        with self._lock():
            for key, at in list(self._dedupe.items()):
                if now - at > 5.0:
                    self._dedupe.pop(key, None)
            key = (talker, content)
            if now - self._dedupe.get(key, 0.0) < _OUTBOUND_DEDUPE_SECONDS:
                return True
            self._dedupe[key] = now
            return False

    def enqueue_image_for_wechat(self, talker: str, image: str) -> None:
        """往待发队列塞一条图片（服务端只给 URL/路径，手机侧负责下载后发送）。"""
        url = str(image or "").strip()
        if not talker or not url:
            return
        # 和文字同一套去重：宿主对同一条通知会走 on_notice + post_message 两条路径，
        # 两条都会调到这里。只给文字去重的话，文字剩一条、图还是两张。
        if self.notice_duplicate(talker, "IMG:" + url):
            logger.info(
                f"{self.plugin_name} 同一张图重复，已跳过：{talker} ← {url[:80]!r}"
            )
            return
        try:
            result = self._bridge_enqueue(talker, "", kind="image", image=url)
            logger.info(
                f"{self.plugin_name} 出站图片 → {talker}：{url[:80]!r} "
                f"(id={result.get('id')}, pending={result.get('pending')})"
            )
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 出站图片入队失败：{error!r}")

    def notify_images(self) -> bool:
        return self._notify_images

    def _bridge_enqueue(self, talker: str, content: str, kind: str = "text",
                        image: str = "", msg_id: int = 0,
                        quote: Optional[Dict[str, Any]] = None,
                        file_name: str = "", mention: str = "") -> Dict[str, Any]:
        if kind in ("recall", "hint_stop", "mark_read"):
            pass  # 动作类命令不做内容去重
        elif kind == "video":
            if self._dedupe_hit(talker, "VID:" + content):
                state = self._bridge_state()
                return {"id": "", "deduped": True,
                        "version": int(state.get("version") or 0),
                        "pending": len(state.get("cmds") or [])}
        elif kind == "image":
            if self._dedupe_hit(talker, "IMG:" + image):
                state = self._bridge_state()
                return {"id": "", "deduped": True,
                        "version": int(state.get("version") or 0),
                        "pending": len(state.get("cmds") or [])}
        elif self._dedupe_hit(talker, content):
            logger.debug(f"{self.plugin_name} 出站去重：{talker} ← {content.split(chr(10), 1)[0][:30]!r}")
            state = self._bridge_state()
            return {"id": "", "deduped": True,
                    "version": int(state.get("version") or 0),
                    "pending": len(state.get("cmds") or [])}

        with self._lock():
            state = self._bridge_state()
            cmds = [cmd for cmd in state.get("cmds") or [] if isinstance(cmd, dict)]

            # id 用毫秒 + 锁内自增序号：同一毫秒内并发入队也不会撞
            stamp = int(time.time() * 1000)
            self._cmd_seq += 1
            cid = f"c-{stamp}-{self._cmd_seq}"

            if len(cmds) >= _MAX_BRIDGE_CMDS:
                self._dropped_cmds += 1
                logger.warning(
                    f"{self.plugin_name} 待发队列已满（{_MAX_BRIDGE_CMDS} 条），"
                    f"丢弃最旧的一条（累计丢弃 {self._dropped_cmds}）"
                )
            item: Dict[str, Any] = {"id": cid, "talker": talker,
                                    "content": content, "ts": stamp}
            if kind and kind != "text":
                item["kind"] = kind
            if image:
                item["image"] = image
            if msg_id:
                item["msgId"] = int(msg_id)
            if quote:
                item["quote"] = quote
            if file_name:
                item["fileName"] = str(file_name)[:200]
            if mention:
                # 供手机模块后续支持真实 @（atuserlist）；当前 WxBridge 只消费 content。
                item["mention"] = str(mention)[:120]
            cmds.append(item)
            state["cmds"] = cmds[-_MAX_BRIDGE_CMDS:]
            version = self._bump_bridge(f"新增待发消息 {cid}")
            return {"id": cid, "version": version, "pending": len(state["cmds"])}

    def _poll_fresh_state(self) -> Dict[str, Any]:
        """从存储重读一份微信桥状态：长轮询时跨 worker / 跨实例都看同一份。"""
        try:
            return self._load_bridge(self._plugin_config or {})
        except Exception:  # noqa: BLE001
            return self._bridge_state()

    def _bridge_ack_ids(self, ids: Any) -> int:
        """
        幂等确认：把这些 command id 从待发队列删掉，返回删掉的条数。

        长轮询用 ``?ack=c-1,c-2`` 带上一轮成功的 id；重复传、传错 id 都不会有副作用。
        """
        wanted = set()
        if isinstance(ids, str):
            items: Any = ids.replace("，", ",").split(",")
        elif isinstance(ids, (list, tuple, set)):
            items = list(ids)
        else:
            items = []
        for item in items:
            text = str(item or "").strip()
            if text:
                wanted.add(text)
        if not wanted:
            return 0
        with self._lock():
            state = self._bridge_state()
            cmds = [cmd for cmd in state.get("cmds") or [] if isinstance(cmd, dict)]
            kept = [cmd for cmd in cmds if str(cmd.get("id")) not in wanted]
            removed = len(cmds) - len(kept)
            if removed:
                state["cmds"] = kept
                self._save_bridge()
            return removed

    def _bridge_payload(self, state: Optional[Dict[str, Any]] = None,
                        include_config: bool = True) -> Dict[str, Any]:
        with self._lock():
            if not isinstance(state, dict):
                state = self._bridge_state()
            payload: Dict[str, Any] = {"version": int(state.get("version") or 0)}
            payload["configVersion"] = int(state.get("configVersion") or 0)
            if not include_config:
                # 配置没变：只回版本 + 命令，避免每轮都全量带配置
                payload["hints"] = [dict(h) for h in state.get("hints") or []
                                    if isinstance(h, dict)][-5:]
                payload["commands"] = [
                    dict(cmd) for cmd in state.get("cmds") or [] if isinstance(cmd, dict)
                ]
                return payload
            for key in _BRIDGE_KEYS:
                payload[key] = state.get(key, _BRIDGE_DEFAULTS.get(key))
            # 群聊一律放行：手机侧只有 groupAtOnly=false 才不看 @；老状态残留的 true 压掉。
            payload["groupAtOnly"] = False
            # 手机侧行为参数：由插件统一下发，避免依赖 LSPosed 远程 prefs / root
            cfg = self._plugin_config or {}
            payload["channel"] = str(cfg.get("bridge_channel") or "poll")
            payload["pollWait"] = int(cfg.get("bridge_poll_wait") or 5)
            payload["imgWaitMs"] = int(cfg.get("bridge_img_wait_ms") or 5000)
            payload["imgGapMs"] = int(cfg.get("bridge_img_gap_ms") or 1000)
            payload["forwardAll"] = self._as_bool(cfg.get("bridge_forward_all"), True)
            payload["dropSelf"] = self._as_bool(cfg.get("bridge_drop_self"), True)
            payload["verbose"] = self._as_bool(cfg.get("bridge_verbose"), False)
            def _int_cfg(key, dflt):
                try:
                    v = cfg.get(key)
                    return dflt if v is None or str(v).strip() == "" else int(v)
                except Exception:  # noqa: BLE001
                    return dflt
            payload["videoWaitSec"] = _int_cfg("bridge_video_wait_sec", 300)
            payload["videoRaw"] = self._as_bool(cfg.get("bridge_video_raw"), False)
            payload["videoX2"] = _int_cfg("bridge_video_x2", 0)
            payload["videoMaxMb"] = _int_cfg("bridge_video_max_mb", 100)
            payload["syncInterval"] = _int_cfg("bridge_sync_interval", 60)
            payload["syncUrl"] = str(cfg.get("bridge_sync_url") or "").strip()
            payload["selftestTalker"] = str(cfg.get("bridge_selftest_talker") or "").strip()
            payload["selftestCmd"] = str(cfg.get("bridge_selftest_cmd") or "").strip()
            payload["textOnly"] = self._as_bool(cfg.get("bridge_text_only"), True)
            payload["ignoreSelf"] = self._as_bool(cfg.get("bridge_ignore_self"), True)
            payload["bridgeBase"] = str(cfg.get("bridge_base") or "").strip()
            if self._channel_secret:
                payload["channelToken"] = self._channel_secret
            payload["hints"] = [dict(h) for h in state.get("hints") or []
                                if isinstance(h, dict)][-5:]
            payload["commands"] = [
                dict(cmd) for cmd in state.get("cmds") or [] if isinstance(cmd, dict)
            ]
            return payload

    def _bridge_status(self) -> Dict[str, Any]:
        state = self._bridge_state()
        return {
            "version": int(state.get("version") or 0),
            "pluginVersion": self.plugin_version,
            "pendingCmds": len(state.get("cmds") or []),
            "module": bool(self._module is not None),
            "channel": WxBridgeModule.CHANNEL_NAME,
            "mpCommands": len(self._mp_commands),
            "aiFirst": self._ai_first,
            "aiReady": self.ai_first_enabled(),
            "aiCredential": bool(self._ai_credential()),
            "aiCredentialLen": len(self._ai_credential() or ""),
            "aiEndpoint": self._ai_endpoint(),
            "aiServerSession": self._ai_server_session,
            "aiTimeout": self._ai_timeout,
            "aiIdleTimeout": self._ai_idle_timeout,
            "aiFirstByteTimeout": self._ai_first_byte_timeout,
            "aiChannel": self._ai_channel,
            "aiWebUser": self._ai_web_user,
            "aiAgentIdentity": self._ai_agent_identity,
            "aiAgentIdentityMode": self._ai_agent_identity_mode,
            "lastAiStopReason": self._ai_stop_reason,
            "lastAiToolEvents": self.last_ai_tool_events(),
            "aiHistory": self._ai_history,
            "aiSessionEpoch": 0,
            "orderGuard": self._order_guard,
            "groupPolicy": self._group_policy,
            "notifyToWechat": self._notify_enabled,
            "noticeDedupe": self._notice_dedupe,
            "groupAtOnly": False,
            "notifyTypes": self.notify_types(),
            "notifyTalkers": self.notify_talkers(),
            "ingressSkip": self.ingress_skip(),
            "ingressSkips": dict(self._ingress_skips),
            "droppedCmds": int(self._dropped_cmds),
            "cmdSeq": int(self._cmd_seq),
            "apiWorkers": int(self._api_workers),
            "pollCount": int(self._poll_count),
            "lastPollAt": int(self._poll_last_at),
            "lastPollSince": int(self._poll_last_since),
            "notifyTypeTitles": self.notify_type_titles(),
            "stats": state.get("stats") or {},
            "lastIncoming": self._last_incoming or self.get_data("last_incoming") or {},
            "managerId": id(self._manager) if self._manager is not None else 0,
            "hooksInstalled": bool(getattr(self, "_hooks_ok", False)),
            "lastAiError": self._ai_error,
            "lastAiElapsed": self._ai_last_elapsed,
            "lastAiChars": self._ai_last_chars,
            "lastAiText": self._ai_last_text,
            "lastSelfMessages": list(state.get("selfMsgs") or [])[:10],
            "lastAiDebug": self._ai_last_debug,
            "adminBlocked": self._admin_blocked,
            "adminTalkers": self._admin_talkers,
            "memberAi": self._member_ai,
            "sessions": [
                {"talker": k, "epoch": self._talker_epoch(k)}
                for k in list(self._session_epochs)[-20:]
            ],
            "fixedRules": len(self._fixed_rules),
            "lastFixedHit": self._fixed_last,
            "selfTest": self._self_test,
            "parserHits": int(getattr(self, "_parser_hits", 0)),
            "hasOurModule": self._module_in_running(),
            "runningTotal": len(getattr(self._manager, "_running_modules", {}) or {})
            if self._manager is not None else 0,
            "runningTail": list(getattr(self._manager, "_running_modules", {}) or {})[-6:]
            if self._manager is not None else [],
        }

    @_register_trigger("NoticeMessage")
    def on_notice(self, event: Any = None) -> None:
        """
        宿主通知 → 微信待发队列。

        这是**所有文本回复的唯一出口**：``ChainBase.post_message`` 在 ``run_module``
        之前一定会 ``send_event(EventType.NoticeMessage)``，命令反馈、搜索失败提示、
        「无法识别输入内容」全靠它。重写时漏了这条监听，所以入站能进来、回复却一条都不出。

        媒体/种子列表已移除，本监听是唯一的出站口。
        """
        try:
            if not self._enabled:
                return
            data = getattr(event, "event_data", None)
            if not isinstance(data, dict):
                return
            userid = str(data.get("userid") or "").strip()
            title = str(data.get("title") or "").strip()
            text = str(data.get("text") or "").strip()
            link = str(data.get("link") or "").strip()
            if not title and not text:
                return

            if userid and _RE_WECHAT_TALKER.match(userid):
                talkers = [userid]
            elif not userid:
                mtype = data.get("type") or data.get("mtype")
                talkers = []
                if self._notify_enabled and self._notify_talkers:
                    if self.allow_notify_type(mtype):
                        talkers.extend(self.notify_talkers())
                    else:
                        logger.info(
                            f"{self.plugin_name} 通知类型未勾选，跳过："
                            f"{getattr(mtype, 'value', mtype)!r}"
                        )
                if getattr(self, "_admin_notify_enabled", False) \
                        and self.allow_admin_notify_type(mtype):
                    for t in self.admin_notify_targets():
                        if t not in talkers:
                            talkers.append(t)
                if not talkers:
                    return
            else:
                return

            image = str(data.get("image") or data.get("poster") or "").strip()
            if image and self._notify_images:
                for talker in talkers:
                    self.enqueue_image_for_wechat(talker, image)

            parts = [title, text]
            if link and not self._notify_strip_link:
                parts.append(link)
            content = "\n".join(x for x in parts if x)
            if self._notify_strip_link:
                content = self.strip_links(content)
            content = self._plain_text(content)
            content = self.strip_notify_site_info(content)
            if not content:
                return
            for talker in talkers:
                # 宿主对同一条通知会走两条出站路径：这里（EventType.NoticeMessage）
                # 和渠道层的 post_message。两边都塞就重复了，这里统一拦一次。
                if self.notice_duplicate(talker, content):
                    logger.info(
                        f"{self.plugin_name} 同一条通知重复，已跳过：{talker} ← {content[:40]!r}"
                    )
                    continue
                result = self._bridge_enqueue(talker, content)
                logger.info(
                    f"{self.plugin_name} 通知转微信：{talker} ← {content[:40]!r} "
                    f"(id={result.get('id')}, pending={result.get('pending')})"
                )
        except Exception as error:  # noqa: BLE001 - 事件回调绝不能把宿主带崩
            logger.warning(f"{self.plugin_name} 通知转微信失败：{error!r}")

    def api_wxbridge_inbox(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """
        微信桥入口（插件自己的，不走 MoviePilot 的 /api/v1/message/）。

        0.9 起改成「立即返回 + 后台处理」：AI 一次可能跑几十秒，之前的同步实现会让
        手机侧的 HTTP 请求挂上一两分钟，连接一抖就整条消息丢掉（日志里的
        `push 第 1 次失败` / `Software caused connection abort` 就是这么来的）。
        现在这里只做校验和入队，真正的解析/AI/命令交给后台线程。
        """
        data = payload or {}
        if isinstance(data.get("data"), dict):
            data = data["data"]
        if not self._enabled:
            return {"reply": ""}
        if self._module is None:
            logger.warning(f"{self.plugin_name} 收到微信消息但模块未注入")
            return {"reply": ""}

        talker = str(data.get("talker") or "").strip()
        if talker and not _RE_WECHAT_TALKER.match(talker):
            logger.warning(f"{self.plugin_name} 入站 talker 不合法，丢弃：{talker[:40]!r}")
            return {"reply": ""}

        threading.Thread(
            target=self._process_inbox, args=(dict(data),),
            name="wxbridge-inbox", daemon=True,
        ).start()
        return {"reply": "", "queued": True}

    def _process_inbox(self, data: Dict[str, Any]) -> None:
        """后台处理一条入站：解析 → 命令/AI → 入队回复。"""
        try:
            _self_wxid = str(data.get("selfWxid") or data.get("self_wxid") or "").strip()
            if _self_wxid.startswith("wxid_") and _self_wxid != getattr(self, "_self_wxid", ""):
                self._self_wxid = _self_wxid
                self.save_data("self_wxid", _self_wxid)
            _gn_talker = str(data.get("talker") or "").strip()
            _gn_sender = str(data.get("sender") or data.get("senderWxid") or "").strip()
            _gn_name = str(data.get("senderGroupName") or "").strip()
            if _gn_talker.endswith("@chatroom") and _gn_sender.startswith("wxid_") and _gn_name:
                _gn_map = getattr(self, "_group_nicks", None)
                if not isinstance(_gn_map, dict):
                    _gn_map = {}
                    self._group_nicks = _gn_map
                _gn_key = _gn_talker + "|" + _gn_sender
                if _gn_map.get(_gn_key) != _gn_name:
                    _gn_map[_gn_key] = _gn_name
                    if len(_gn_map) > 3000:
                        for _k in list(_gn_map.keys())[:1000]:
                            _gn_map.pop(_k, None)
                    self.save_data("group_nicks", _gn_map)
        except Exception:  # noqa: BLE001
            pass
        talker = str(data.get("talker") or "").strip()
        # 图片消息入站立即预取预览图（与机器人回复/历史查询并行），聊天窗口直接命中缓存。
        try:
            self._chat_prefetch_image(talker, data)
        except Exception:  # noqa: BLE001
            pass
        sem = self._inbox_sem or threading.Semaphore(_INBOX_CONCURRENCY)
        if not sem.acquire(timeout=8):
            logger.warning(f"{self.plugin_name} 并发已满，回忙提示：{talker}")
            if talker:
                self.enqueue_for_wechat(talker, _INBOX_BUSY_REPLY)
            return
        try:
            try:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                message = self._module.message_parser(
                    body=raw,
                    form={},
                    args={"source": SOURCE_TAG, "channel_token": self._channel_secret},
                )
            except Exception as error:  # noqa: BLE001
                logger.error(f"{self.plugin_name} 解析微信消息失败：{error!r}")
                return

            if message is None:
                return

            try:
                from app.chain.message import MessageChain

                MessageChain().handle_message(
                    channel=message.channel,
                    userid=message.userid,
                    username=message.username or message.userid,
                    text=message.text,
                )
                logger.info(
                    f"{self.plugin_name} 入站已交给 MessageChain："
                    f"{message.userid} ← {str(message.text)[:40]!r}"
                )
            except Exception as error:  # noqa: BLE001
                logger.error(f"{self.plugin_name} 交给 MessageChain 失败：{error!r}")
        finally:
            sem.release()

    def get_api(self) -> List[Dict[str, Any]]:
        """WxBridge 用的 HTTP 契约（这一层保持不变，模块侧才重写了）。"""
        return [
            {"path": "/get_config", "endpoint": self.api_ui_get_config,
             "methods": ["GET"], "auth": "bear", "summary": "Vue 配置页读取配置"},
            {"path": "/save_config", "endpoint": self.api_ui_save_config,
             "methods": ["POST"], "auth": "bear", "summary": "Vue 配置页保存配置"},
            {"path": "/ignore_list", "endpoint": self.api_ui_ignore_list,
             "methods": ["GET"], "auth": "bear", "summary": "Vue 配置页读取已忽略发送者"},
            {"path": "/ignore_remove", "endpoint": self.api_ui_ignore_remove,
             "methods": ["POST"], "auth": "bear", "summary": "Vue 配置页移除已忽略发送者"},
            {"path": "/fixed_qa", "endpoint": self.api_ui_fixed_qa,
             "methods": ["GET"], "auth": "bear", "summary": "Vue 配置页展示所有固定问答"},
            {"path": "/chat_rooms", "endpoint": self.api_chat_rooms,
             "methods": ["GET"], "auth": "bear", "summary": "聊天控制台：会话列表"},
            {"path": "/chat_messages", "endpoint": self.api_chat_messages,
             "methods": ["GET"], "auth": "bear", "summary": "聊天控制台：会话历史消息"},
            {"path": "/chat_send", "endpoint": self.api_chat_send,
             "methods": ["POST"], "auth": "bear", "summary": "聊天控制台：发送文本/图片/语音/视频/文件"},
            {"path": "/chat_recall", "endpoint": self.api_chat_recall,
             "methods": ["POST"], "auth": "bear", "summary": "聊天控制台：撤回指定消息"},
            {"path": "/chat_mark_read", "endpoint": self.api_chat_mark_read,
             "methods": ["POST"], "auth": "bear", "summary": "聊天控制台：一键已读（清未读与@提示）"},
            {"path": "/chat_upload", "endpoint": self.api_chat_upload,
             "methods": ["POST"], "auth": "bear", "summary": "聊天控制台：上传本地文件（JSON base64）"},
            {"path": "/chat_file_get", "endpoint": self.api_chat_file_get,
             "methods": ["GET"], "auth": "apikey", "summary": "聊天控制台：手机模块下载上传文件"},
            {"path": "/wxbridge/inbox", "endpoint": self.api_wxbridge_inbox,
             "methods": ["POST"], "auth": "apikey", "summary": "微信桥入站（自己处理，不依赖宿主模块遍历）"},
            {"path": "/wxbridge/poll", "endpoint": self.api_wxbridge_poll,
             "methods": ["GET"], "auth": "apikey",
             "summary": "长轮询：配置与待发队列（首选通道，since/ack）"},
            {"path": "/wxbridge/config", "endpoint": self.api_wxbridge_config_get,
             "methods": ["GET"], "auth": "apikey", "summary": "拉配置与待发队列（短轮询/兼容）"},
            {"path": "/wxbridge/report", "endpoint": self.api_wxbridge_report,
             "methods": ["POST"], "auth": "apikey", "summary": "回报发送结果"},
            {"path": "/wxbridge/fixed", "endpoint": self.api_wxbridge_fixed,
             "methods": ["GET", "POST"], "auth": "apikey",
             "summary": "固定回复规则：GET 查看 / POST {rules} 写入（|| 分隔多条）"},
            {"path": "/wxbridge/resolve_member", "endpoint": self.api_wxbridge_resolve_member,
             "methods": ["GET"], "auth": "apikey",
             "summary": "群成员名→wxid：GET ?room=xxx@chatroom&name=昵称"},
            {"path": "/wxbridge/resolve_report", "endpoint": self.api_wxbridge_resolve_report,
             "methods": ["POST"], "auth": "apikey", "summary": "模块回报群成员解析"},
            {"path": "/wxbridge/stats", "endpoint": self.api_wxbridge_stats,
             "methods": ["GET"], "auth": "apikey",
             "summary": "发言统计：GET ?room=xxx@chatroom&days=30&top=10"},
            {"path": "/wxbridge/stats_report", "endpoint": self.api_wxbridge_stats_report,
             "methods": ["POST"], "auth": "apikey", "summary": "模块回报发言统计"},
            {"path": "/wxbridge/sql", "endpoint": self.api_wxbridge_sql,
             "methods": ["GET"], "auth": "apikey",
             "summary": "只读 SQL 查询：GET ?q=SELECT+...（只允许单条 select/with）"},
            {"path": "/wxbridge/media_report", "endpoint": self.api_wxbridge_media_report,
             "methods": ["POST"], "auth": "apikey", "summary": "模块回报视频/语音发送结果"},
            {"path": "/wxbridge/media_upload", "endpoint": self.api_wxbridge_media_upload,
             "methods": ["POST"], "auth": "apikey", "summary": "模块回传图片/视频预览"},
            {"path": "/chat_media", "endpoint": self.api_chat_media,
             "methods": ["GET"], "auth": "bear", "summary": "聊天控制台：懒加载消息图片/视频预览"},
            {"path": "/chat_voice_mp3", "endpoint": self.api_chat_voice_mp3,
             "methods": ["GET"], "auth": "bear", "summary": "聊天控制台：语音消息转 MP3 播放/下载"},
            {"path": "/chat_emoji", "endpoint": self.api_chat_emoji,
             "methods": ["GET"], "auth": "apikey", "summary": "聊天控制台：代理加载自定义表情图片"},
            {"path": "/chat_video", "endpoint": self.api_chat_video,
             "methods": ["GET"], "auth": "bear", "summary": "聊天控制台：获取视频可播放文件"},
            {"path": "/chat_file", "endpoint": self.api_chat_file,
             "methods": ["GET"], "auth": "bear", "summary": "聊天控制台：获取收到的文件下载"},
            {"path": "/wxbridge/media_upload_raw", "endpoint": self.api_wxbridge_media_upload_raw,
             "methods": ["POST"], "auth": "apikey", "summary": "模块流式上传视频文件"},
            {"path": "/chat_avatar", "endpoint": self.api_chat_avatar,
             "methods": ["GET"], "auth": "bear", "summary": "聊天控制台：头像 URL（含手机本地头像兜底）"},
            {"path": "/chat_avatar_img", "endpoint": self.api_chat_avatar_img,
             "methods": ["GET"], "auth": "apikey", "summary": "聊天控制台：会话头像代理（绕过 QQ 头像防盗链/跨域限制）"},
            {"path": "/chat_contact", "endpoint": self.api_chat_contact,
             "methods": ["GET"], "auth": "bear", "summary": "聊天控制台：联系人资料（wxid/昵称/备注/微信号/头像）"},
            {"path": "/wxbridge/sql_report", "endpoint": self.api_wxbridge_sql_report,
             "methods": ["POST"], "auth": "apikey", "summary": "模块回报 SQL 结果"},
            {"path": "/wxbridge/history", "endpoint": self.api_wxbridge_history,
             "methods": ["GET"], "auth": "apikey",
             "summary": "读聊天记录：GET ?room=xxx@chatroom&limit=20&wait=10"},
            {"path": "/wxbridge/history_report", "endpoint": self.api_wxbridge_history_report,
             "methods": ["POST"], "auth": "apikey", "summary": "模块回报聊天记录"},
            {"path": "/wxbridge/roomnames", "endpoint": self.api_wxbridge_roomnames,
             "methods": ["GET"], "auth": "apikey",
             "summary": "查某个群的成员群昵称：GET ?room=xxx@chatroom&wait=6"},
            {"path": "/wxbridge/roomnames_report", "endpoint": self.api_wxbridge_roomnames_report,
             "methods": ["POST"], "auth": "apikey", "summary": "模块回报群昵称查询结果"},
            {"path": "/wxbridge/status", "endpoint": self.api_wxbridge_status,
             "methods": ["GET"], "auth": "apikey", "summary": "微信桥状态"},
            {"path": "/wxbridge/sessions", "endpoint": self.api_wxbridge_sessions,
             "methods": ["GET"], "auth": "apikey", "summary": "查看各会话的 AI session 版本"},
            {"path": "/wxbridge/session_new", "endpoint": self.api_wxbridge_session_new,
             "methods": ["GET", "POST"], "auth": "apikey",
             "summary": "清空上下文并新开一条 AI 对话"},
            {"path": "/wxbridge/session_reset", "endpoint": self.api_wxbridge_session_reset,
             "methods": ["POST"], "auth": "apikey",
             "summary": "重置某个会话（或全部）的 AI session；需管理员 API Key"},
            {"path": "/wxbridge/recall", "endpoint": self.api_wxbridge_recall,
             "methods": ["POST"], "auth": "apikey",
             "summary": "撤回某会话最近一条自己发出的消息"},
            {"path": "/wxbridge/send", "endpoint": self.api_wxbridge_send,
             "methods": ["POST"], "auth": "apikey", "summary": "主动发微信消息"},
            {"path": "/wxbridge/reload", "endpoint": self.api_wxbridge_reload,
             "methods": ["POST"], "auth": "apikey", "summary": "让模块重读配置"},
            {"path": "/wxbridge/ai", "endpoint": self.api_wxbridge_ai,
             "methods": ["GET"], "auth": "apikey", "summary": "查看某会话的 AI 上下文"},
            {"path": "/wxbridge/share_test", "endpoint": self.api_wxbridge_share_test,
             "methods": ["GET"], "auth": "apikey",
             "summary": "分享口令解析自检（不入队、不发微信）"},
            {"path": "/wxbridge/voice_get", "endpoint": self.api_wxbridge_voice_get,
             "methods": ["GET"], "auth": "apikey", "summary": "下载转码后的语音文件（SILK/AMR）"},
            {"path": "/wxbridge/debug", "endpoint": self.api_wxbridge_debug,
             "methods": ["GET"], "auth": "apikey", "summary": "诊断：宿主认不认我们的模块"},
        ]

    # ------------------------------------------------------------ 聊天控制台 API（bear）
    _CHAT_ROOMS_CACHE_KEY = "chat_rooms_cache"

    @staticmethod
    def _chat_unwrap_payload(payload: Optional[dict]) -> Dict[str, Any]:
        data = dict(payload or {})
        if isinstance(data.get("data"), dict):
            data = data["data"]
        return data

    @staticmethod
    def _chat_positive_int(*values: Any) -> int:
        for value in values:
            try:
                num = int(str(value).strip())
            except (TypeError, ValueError):
                continue
            if num > 0:
                return num
        return 0

    @staticmethod
    def _chat_xml_from_any(*values: Any) -> str:
        """从若干候选值（字符串 / quote 对象）里找微信 XML 原文。"""
        for value in values:
            if isinstance(value, dict):
                for key in ("xml", "content", "text"):
                    xml = _chat_xml_snippet(value.get(key))
                    if xml:
                        return xml
                continue
            xml = _chat_xml_snippet(value)
            if xml:
                return xml
        return ""

    @staticmethod
    def _chat_quote_dict(quote: Any, msg_id: int = 0) -> Optional[Dict[str, Any]]:
        """把前端传来的 quote 归一化成模块 sendQuote 需要的 {sender,msgId,name,content}。"""
        if isinstance(quote, dict):
            out: Dict[str, Any] = {}
            for src_key, dst_key in (
                    ("sender", "sender"), ("msgId", "msgId"), ("msg_id", "msgId"),
                    ("name", "name"), ("content", "content"), ("text", "content")):
                value = quote.get(src_key)
                if value not in (None, "") and dst_key not in out:
                    out[dst_key] = value
            if "msgId" in out:
                qid = 0
                try:
                    qid = int(str(out.get("msgId")).strip())
                except (TypeError, ValueError):
                    qid = 0
                if qid > 0:
                    out["msgId"] = qid
                else:
                    out.pop("msgId", None)
            if msg_id > 0 and "msgId" not in out:
                out["msgId"] = msg_id
            return out or None
        if isinstance(quote, str) and quote.strip():
            out = {"content": quote.strip()}
            if msg_id > 0:
                out["msgId"] = msg_id
            return out
        if msg_id > 0:
            return {"msgId": msg_id}
        return None

    def _chat_room_avatar_proxy_url(self, room: str) -> str:
        from urllib.parse import quote as _quote
        url = ("/api/v1/plugin/WxMovieBot/chat_avatar_img?room="
               + _quote(str(room or ""), safe=""))
        try:
            token, _port = self._host_credential()
            if token:
                url += "&apikey=" + _quote(str(token), safe="")
        except Exception:  # noqa: BLE001
            pass
        return url

    def api_chat_avatar_img(self, room: str = ""):
        """代理会话列表头像，避免浏览器直接访问 wx.qlogo 被防盗链/跨域拦截。"""
        try:
            from fastapi.responses import Response
            import urllib.request
            target = str(room or "").strip()
            if not target:
                return Response(status_code=404)
            url = ""
            try:
                for item in self._chat_cached_rooms(200):
                    if str(item.get("id") or "") == target:
                        url = str(item.get("avatar") or "")
                        break
            except Exception:  # noqa: BLE001
                pass
            if not url or url.startswith("/api/"):
                try:
                    safe = target.replace("'", "''")
                    q = ("SELECT COALESCE(NULLIF(reserved1,''), NULLIF(reserved2,''), '') "
                         "FROM img_flag WHERE username='" + safe + "' LIMIT 1")
                    resp = self.run_sql_sync(q, wait=4) or {}
                    result = resp.get("result") if isinstance(resp, dict) else None
                    rows = (result or {}).get("rows") if isinstance(result, dict) else None
                    if rows and isinstance(rows[0], (list, tuple)) and rows[0]:
                        url = str(rows[0][0] or "")
                except Exception:  # noqa: BLE001
                    pass
            if not url.startswith("http"):
                return Response(status_code=404)
            cache = getattr(self, "_chat_room_avatar_bytes", None)
            if not isinstance(cache, dict):
                cache = {}
                self._chat_room_avatar_bytes = cache
            hit = cache.get(target)
            if isinstance(hit, tuple) and hit and hit[0]:
                data, ctype = hit
            else:
                req = urllib.request.Request(url, headers={
                    "User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*;q=0.8",
                    "Referer": "https://wx.qq.com/"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = resp.read(8 * 1024 * 1024 + 1)
                    ctype = str(resp.headers.get("Content-Type") or "").split(";")[0]
                if len(data) > 8 * 1024 * 1024:
                    return Response(status_code=413)
                cache[target] = (data, ctype or "image/jpeg")
            return Response(content=data, media_type=ctype or "image/jpeg",
                            headers={"Cache-Control": "public, max-age=86400"})
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 会话头像代理失败 room={room}: {error!r}")
            from fastapi.responses import Response
            return Response(status_code=404)

    def _chat_room_from_row(self, row: Any) -> Optional[Dict[str, Any]]:
        avatar = ""
        if isinstance(row, dict):
            rid = str(row.get("id") or row.get("username") or "").strip()
            name = row.get("name") or row.get("nickname") or row.get("conRemark") or ""
            rtype = str(row.get("type") or "").strip().lower()
            last_time = row.get("lastTime") or row.get("conversationTime") or 0
            preview = row.get("lastPreview") if row.get("lastPreview") is not None else row.get("digest")
            if preview in (None, ""):
                preview = row.get("content") or ""
            unread = row.get("unread") if row.get("unread") is not None else row.get("unReadCount")
            msg_count = row.get("msgCount") or 0
            is_send = row.get("isSend")
            msg_type = row.get("msgType")
            avatar = row.get("avatar") or row.get("avatarUrl") or ""
        elif isinstance(row, (list, tuple)) and len(row) >= 4:
            vals = list(row) + [""] * max(0, 10 - len(row))
            rid = str(vals[0] or "").strip()
            name = vals[1]
            rtype = str(vals[2] or "").strip().lower()
            last_time = vals[3]
            preview = vals[4]
            unread = vals[5]
            msg_count = vals[6]
            is_send = vals[7]
            msg_type = vals[8]
            avatar = vals[9]
        else:
            return None
        if not rid:
            return None
        if rtype not in ("group", "private"):
            rtype = "group" if rid.endswith("@chatroom") else "private"
        clean_name = str(name or "").strip()
        if not clean_name or clean_name == rid:
            clean_name = self.cached_room_name(rid) or clean_name or rid
        try:
            last_ms = int(float(str(last_time or 0).strip()))
        except (TypeError, ValueError):
            last_ms = 0
        try:
            unread_n = int(float(str(unread or 0).strip()))
        except (TypeError, ValueError):
            unread_n = 0
        try:
            msg_count_n = int(float(str(msg_count or 0).strip()))
        except (TypeError, ValueError):
            msg_count_n = 0
        try:
            msg_type_n = int(float(str(msg_type or 0).strip()))
        except (TypeError, ValueError):
            msg_type_n = 0
        if str(avatar or "").startswith("http"):
            avatar = self._chat_room_avatar_proxy_url(rid)
        return {
            "id": rid,
            "name": clean_name,
            "type": rtype,
            "lastTime": last_ms,
            "lastPreview": self._chat_preview_text(preview, msg_type_n),
            "unread": max(0, unread_n),
            "msgCount": msg_count_n,
            "isSend": _chat_as_bool(is_send),
            "msgType": msg_type_n,
            "avatar": str(avatar or "").strip(),
        }

    def _chat_preview_text(self, raw: Any, msg_type: Any = 0) -> str:
        text = str(raw or "").strip()
        if not text:
            return ""
        text = _RE_CHAT_PERCENT_PREFIX.sub("", text)
        readable = _chat_readable_text(text, msg_type)
        readable = re.sub(r"\s+", " ", readable).strip()
        if len(readable) > 120:
            readable = readable[:120].rstrip() + "…"
        return readable

    def _chat_cached_rooms(self, limit: int = 50) -> List[Dict[str, Any]]:
        """取会话列表缓存：优先上次落盘的 SQL 结果，其次历史/群名内存缓存。"""
        rooms: List[Dict[str, Any]] = []
        cached = None
        try:
            cached = self.get_data(self._CHAT_ROOMS_CACHE_KEY)
        except Exception:  # noqa: BLE001
            cached = None
        if isinstance(cached, str):
            try:
                cached = json.loads(cached)
            except Exception:  # noqa: BLE001
                cached = None
        if isinstance(cached, dict) and isinstance(cached.get("rooms"), list):
            for item in cached["rooms"]:
                if isinstance(item, dict) and item.get("id"):
                    rooms.append(dict(item))
        if not rooms:
            seen: Dict[str, Dict[str, Any]] = {}
            history = getattr(self, "_history", None) or {}
            if isinstance(history, dict):
                for talker, hit in history.items():
                    if not talker or not isinstance(hit, dict):
                        continue
                    msgs = hit.get("messages") if isinstance(hit.get("messages"), list) else []
                    latest: Dict[str, Any] = {}
                    latest_ts = -1
                    for msg in msgs:
                        if not isinstance(msg, dict):
                            continue
                        try:
                            ts = int(msg.get("createTime") or 0)
                        except (TypeError, ValueError):
                            ts = 0
                        if ts >= latest_ts:
                            latest, latest_ts = msg, ts
                    rid = str(talker)
                    seen[rid] = {
                        "id": rid,
                        "name": self.cached_room_name(rid) or rid,
                        "type": "group" if rid.endswith("@chatroom") else "private",
                        "lastTime": int(hit.get("ts") or 0) * 1000 or max(0, latest_ts),
                        "lastPreview": self._chat_preview_text(
                            latest.get("content") or "", latest.get("type") or 0),
                        "unread": 0,
                    }
            for talker, name in (getattr(self, "_room_names", None) or {}).items():
                rid = str(talker or "").strip()
                if rid and rid not in seen:
                    seen[rid] = {
                        "id": rid, "name": str(name or rid),
                        "type": "group" if rid.endswith("@chatroom") else "private",
                        "lastTime": 0, "lastPreview": "", "unread": 0,
                    }
            rooms = list(seen.values())
        rooms.sort(key=lambda item: int(item.get("lastTime") or 0), reverse=True)
        return rooms[:limit]

    def _chat_save_rooms_cache(self, rooms: List[Dict[str, Any]]) -> None:
        try:
            self.save_data(self._CHAT_ROOMS_CACHE_KEY,
                           {"ts": int(time.time()), "rooms": rooms})
        except Exception as error:  # noqa: BLE001
            logger.debug(f"{self.plugin_name} 会话列表缓存写入失败：{error!r}")

    def api_chat_rooms(self, limit: int = 50) -> Dict[str, Any]:
        """GET /chat_rooms：会话列表（rconversation + rcontact，超时/失败降级缓存）。"""
        try:
            lim = max(1, min(int(limit or 50), 200))
        except (TypeError, ValueError):
            lim = 50
        # 短 TTL 会话缓存：控制台轮询频繁时不要每次都下发 SQL，避免占满手机桥队列。
        try:
            raw_cache = self.get_data(self._CHAT_ROOMS_CACHE_KEY)
            if isinstance(raw_cache, dict) and raw_cache.get("rooms"):
                cache_ts = int(raw_cache.get("ts") or 0)
                if cache_ts and time.time() - cache_ts <= 5:
                    cached_now = self._chat_cached_rooms(lim)
                    if cached_now:
                        data_now = {"rooms": cached_now, "count": len(cached_now)}
                        return {"success": True, **data_now, "message": "", "data": data_now}
        except Exception:  # noqa: BLE001
            pass
        message = ""
        rows: List[Any] = []
        try:
            sql = _CHAT_ROOM_SQL_TEMPLATE.replace("{limit}", str(lim))
            res = self.run_sql_sync(sql, wait=7)
            result = (res or {}).get("result")
            if isinstance(result, str):
                try:
                    result = json.loads(result)
                except Exception:  # noqa: BLE001
                    result = {}
            if isinstance(result, dict) and result.get("error"):
                message = f"查询会话列表失败：{str(result.get('error'))[:120]}"
            elif isinstance(result, dict) and isinstance(result.get("rows"), list):
                rows = result["rows"]
            elif isinstance(result, list):
                rows = result
            elif not res:
                message = "微信模块未在限定时间内返回会话列表"
            else:
                message = "微信模块返回的会话数据格式无法识别"
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 查询会话列表异常：{error!r}")
            message = f"查询会话列表异常：{error!r}"
        rooms: List[Dict[str, Any]] = []
        for row in rows:
            try:
                room = self._chat_room_from_row(row)
            except Exception:  # noqa: BLE001
                room = None
            if room:
                rooms.append(room)
        if rooms:
            rooms.sort(key=lambda item: int(item.get("lastTime") or 0), reverse=True)
            rooms = rooms[:lim]
            self._chat_save_rooms_cache(rooms)
            data = {"rooms": rooms, "count": len(rooms)}
            return {"success": True, **data, "message": "", "data": data}
        cached = self._chat_cached_rooms(lim)
        if cached:
            msg = message or "会话列表暂未取到实时数据，已返回缓存"
            data = {"rooms": cached, "count": len(cached)}
            return {"success": True, **data, "message": msg, "data": data}
        data = {"rooms": [], "count": 0}
        return {"success": True, **data,
                "message": message or "暂无会话数据（微信模块未响应或库中无会话）",
                "data": data}

    def _chat_adapt_message(self, room: str, item: Any) -> Dict[str, Any]:
        """把模块 history 消息适配成控制台结构：保留原 content，补充可读 text/kind/sender。"""
        data = dict(item) if isinstance(item, dict) else {}
        raw_content = str(data.get("content") if data.get("content") is not None else "")
        msg_type = data.get("type")
        base = _chat_base_type(msg_type)
        try:
            msg_id: Any = int(str(data.get("msgId")).strip())
        except (TypeError, ValueError):
            msg_id = data.get("msgId") or 0
        try:
            create_time = int(float(str(data.get("createTime") or 0).strip()))
        except (TypeError, ValueError):
            create_time = 0
        try:
            type_int = int(str(msg_type).strip()) if msg_type not in (None, "") else 0
        except (TypeError, ValueError):
            type_int = base
        is_send = _chat_as_bool(data.get("isSend"))
        is_group = str(room).endswith("@chatroom")
        names: Dict[str, Any] = {}
        if is_group:
            hit = (getattr(self, "_roomnames", None) or {}).get(room) or {}
            if isinstance(hit, dict) and isinstance(hit.get("names"), dict):
                names = hit["names"]
        sender = ""
        sender_name = ""
        body_raw = raw_content
        if is_send:
            # 自己发的消息正文可能以「时间：」等正常文字开头，绝不能当昵称前缀剥掉
            sender = "self"
            sender_name = "我"
        else:
            prefix = _RE_CHAT_SENDER_PREFIX.match(raw_content)
            if prefix:
                sender = prefix.group(1)
                body_raw = raw_content[prefix.end():]
            elif is_group:
                # 只剥已知群成员的「群昵称：」前缀；昵称可含空格，未知前缀保持原文
                for wxid, member_name in sorted(
                        names.items(), key=lambda kv: len(str(kv[1] or "")), reverse=True):
                    nm = str(member_name or "").strip()
                    if not nm:
                        continue
                    for sep in ("：", ":"):
                        if raw_content.startswith(nm + sep):
                            sender = str(wxid)
                            sender_name = nm
                            body_raw = raw_content[len(nm) + 1:].lstrip()
                            break
                    if sender:
                        break
                if not sender_name:
                    # 兜底：模块 history 会用「群昵称：正文」格式；即使名字未知也先显示昵称，
                    # 以免界面只剩「对方」。自己消息已在上面跳过，不会误剥正文里的冒号。
                    fallback = _RE_CHAT_GROUP_NAME_PREFIX.match(raw_content)
                    if fallback:
                        sender_name = fallback.group(1)
                        body_raw = fallback.group(2)
            else:
                sender = room
                sender_name = self.cached_room_name(room) or room
        if sender and is_group and not sender_name:
            sender_name = str(names.get(sender) or sender)
        if sender and is_group:
            _gn = (getattr(self, "_group_nicks", None) or {}).get(f"{room}|{sender}")
            if _gn:
                sender_name = str(_gn)
        kind = _chat_kind_of(body_raw, msg_type)
        text = html.unescape(_chat_readable_text(body_raw, msg_type))
        emoji_url = ""
        emoji_md5 = ""
        emoji_width = 0
        emoji_height = 0
        if kind == "emoji" and "<emoji" in body_raw.lower():
            try:
                emoji_xml = html.unescape(body_raw)
                em = re.search(r'cdnurl\s*=\s*"([^"]+)"', emoji_xml, re.I) \
                    or re.search(r'thumburl\s*=\s*"([^"]+)"', emoji_xml, re.I) \
                    or re.search(r'externurl\s*=\s*"([^"]+)"', emoji_xml, re.I)
                if em:
                    emoji_url = html.unescape(em.group(1)).strip()
                    emoji_url = emoji_url.replace("https*#*//", "https://").replace("https*#*:", "https:").replace("http*#*//", "http://").replace("http*#*:", "http:")
                wm = re.search(r'width\s*=\s*"?(\d+)"?', emoji_xml, re.I)
                hm = re.search(r'height\s*=\s*"?(\d+)"?', emoji_xml, re.I)
                emoji_width = int(wm.group(1)) if wm else 0
                emoji_height = int(hm.group(1)) if hm else 0
                md5m = re.search(r'\bmd5\s*=\s*"([0-9A-Fa-f]{16,64})"', emoji_xml, re.I)
                emoji_md5 = md5m.group(1).lower() if md5m else ""
            except Exception:  # noqa: BLE001
                emoji_url = ""
        quoted_text = ""
        # 模块 history 把引用压成「回复正文（引用：原文）」纯文本；拆开供 UI 在气泡下方展示
        if "（引用：" in text:
            _tail = text.rstrip()
            _idx = _tail.rfind("（引用：")
            if _idx >= 0 and _tail.endswith("）"):
                _q = _tail[_idx + len("（引用："):-1].strip()
                if _q:
                    quoted_text = _q
                    text = _tail[:_idx].rstrip()
        out = dict(data)
        out.update({
            "msgId": msg_id,
            "type": type_int,
            "baseType": base,
            "kind": kind,
            "typeName": _CHAT_KIND_LABELS.get(kind, "消息"),
            "isSend": is_send,
            "createTime": create_time,
            "content": raw_content,
            "text": text,
            "sender": sender,
            "senderName": sender_name,
            "quoted": quoted_text,
            "emoji_url": emoji_url,
            "emoji_md5": emoji_md5,
            "emoji_width": emoji_width,
            "emoji_height": emoji_height,
        })
        return out

    def api_chat_messages(self, room: str = "", limit: int = 100, offset: int = 0,
                          since: int = 0, wait: int = 8) -> Dict[str, Any]:
        """GET /chat_messages：读某会话历史消息并适配控制台字段。"""
        target = str(room or "").strip()
        if not target:
            data = {"room": "", "messages": [], "count": 0}
            return {"success": False, "message": "缺少 room 参数",
                    **data, "data": data}
        if not _RE_WECHAT_TALKER.match(target) and not target.startswith("gh_"):
            data = {"room": target, "messages": [], "count": 0}
            return {"success": False, "message": f"room 不合法：{target[:40]!r}",
                    **data, "data": data}
        try:
            lim = max(1, min(int(limit or 100), 500))
        except (TypeError, ValueError):
            lim = 100
        try:
            off = max(0, int(offset or 0))
        except (TypeError, ValueError):
            off = 0
        try:
            since_ms = max(0, int(since or 0))
        except (TypeError, ValueError):
            since_ms = 0
        try:
            wait_sec = max(1, min(int(wait or 8), 9))   # 整个接口控制在 10 秒内返回
        except (TypeError, ValueError):
            wait_sec = 8
        message = ""
        msgs: List[Any] = []
        try:
            msgs = self._fetch_history_sql(
                target, lim, wait=wait_sec, offset=off, since_ms=since_ms) or []
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 读聊天记录异常：{error!r}")
            message = f"读聊天记录异常：{error!r}"
        if not msgs and off == 0 and since_ms == 0:
            cached = (getattr(self, "_history", None) or {}).get(target) \
                or self._shared_get("historyCache", target)
            cached_msgs = cached.get("messages") if isinstance(cached, dict) else None
            if isinstance(cached_msgs, list) and cached_msgs:
                msgs = cached_msgs[:lim]
                message = "实时读取未返回，已返回上次缓存的聊天记录"
        adapted: List[Dict[str, Any]] = []
        for item in msgs:
            try:
                adapted.append(self._chat_adapt_message(target, item))
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 适配历史消息失败：{error!r}")
        # SQL 历史本身已带原始 content：直接填充 raw 缓存，后续不再重复查原始消息。
        _pre_raw_by_id: Dict[int, str] = {}
        try:
            raw_cache = getattr(self, "_chat_raw_cache", None)
            if not isinstance(raw_cache, dict):
                raw_cache = {}
                self._chat_raw_cache = raw_cache
            for _m in adapted:
                _mid = str(_m.get("msgId") or "")
                if not _mid.isdigit():
                    continue
                _raw = str(_m.get("rawContent") if _m.get("rawContent") is not None
                           else _m.get("content") or "")
                if _raw:
                    _pre_raw_by_id[int(_mid)] = _raw
                    _hit = re.match(r"^\s*(wxid_[0-9A-Za-z_\-]+)\s*[:：]", _raw)
                    raw_cache[f"{target}#{_mid}"] = {
                        "sender": _hit.group(1) if _hit else "",
                        "avatar": str(_m.get("avatar") or ""),
                        "raw": _raw,
                    }
        except Exception:  # noqa: BLE001
            pass

        # 一次批量 SQL 拿当前页所有消息的原始 content + 发送者头像，
        # 后续群成员/表情/引用解析都复用，避免 3~5 次顺序 SQL 各等一轮手机轮询。
        try:
            if adapted:
                _pre_ids: List[int] = []
                for _m in adapted:
                    _mid = str(_m.get("msgId") or "")
                    if _mid.isdigit():
                        _pre_ids.append(int(_mid))
                if _pre_ids:
                    raw_cache = getattr(self, "_chat_raw_cache", None)
                    if not isinstance(raw_cache, dict):
                        raw_cache = {}
                        self._chat_raw_cache = raw_cache
                    _missing_ids = [mid for mid in sorted(set(_pre_ids))
                                    if f"{target}#{mid}" not in raw_cache]
                    if _missing_ids:
                        raw_sql = (
                            "SELECT m.msgId, m.content, "
                            "COALESCE(NULLIF(i.reserved1,''), NULLIF(i.reserved2,''), '') AS avatar "
                            "FROM message m LEFT JOIN img_flag i ON i.username = "
                            "CASE WHEN m.content LIKE 'wxid_%:%' "
                            "THEN substr(m.content,1,instr(m.content,':')-1) ELSE '' END "
                            "WHERE m.msgId IN ("
                            + ",".join(str(x) for x in _missing_ids[:500]) + ") LIMIT 500 /*full*/")
                        resp = self.run_sql_sync(raw_sql, wait=2) or {}
                        result = resp.get("result") if isinstance(resp, dict) else None
                        rows = (result or {}).get("rows") if isinstance(result, dict) else None
                        for row in rows or []:
                            if not isinstance(row, (list, tuple)) or len(row) < 2:
                                continue
                            try:
                                rid = int(str(row[0]))
                            except (TypeError, ValueError):
                                continue
                            raw_text = str(row[1] or "")
                            hit = re.match(r"^\s*(wxid_[0-9A-Za-z_\-]+)\s*[:：]", raw_text)
                            raw_cache[f"{target}#{rid}"] = {
                                "sender": hit.group(1) if hit else "",
                                "avatar": str(row[2] or "") if len(row) > 2 else "",
                                "raw": raw_text,
                            }
                    for mid in sorted(set(_pre_ids)):
                        info = raw_cache.get(f"{target}#{mid}") or {}
                        if isinstance(info, dict) and info.get("raw"):
                            _pre_raw_by_id[mid] = str(info.get("raw") or "")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 批量补消息原始内容失败：{error!r}")

        # 自定义表情（type=47）在模块 history 里常被压成「[表情]」，从 DB 补原始 XML 取 CDN 地址
        emoji_ids = []
        for m in adapted:
            if m.get("kind") == "emoji" and not m.get("emoji_url"):
                mid = str(m.get("msgId") or "")
                if mid.isdigit():
                    emoji_ids.append(int(mid))
        if emoji_ids:
            ecache = getattr(self, "_chat_emoji_cache", None)
            if not isinstance(ecache, dict):
                ecache = {}
                self._chat_emoji_cache = ecache
            miss = [mid for mid in sorted(set(emoji_ids)) if str(mid) not in ecache]
            for mid in list(miss):
                exml = html.unescape(_pre_raw_by_id.get(mid) or "")
                if "<emoji" not in exml.lower():
                    continue
                em = re.search(r'cdnurl\s*=\s*"([^"]+)"', exml, re.I) \
                    or re.search(r'thumburl\s*=\s*"([^"]+)"', exml, re.I) \
                    or re.search(r'externurl\s*=\s*"([^"]+)"', exml, re.I)
                url = html.unescape(em.group(1)).strip() if em else ""
                url = url.replace("https*#*//", "https://").replace("https*#*:", "https:").replace("http*#*//", "http://").replace("http*#*:", "http:")
                wm = re.search(r'width\s*=\s*"?(\d+)"?', exml, re.I)
                hm = re.search(r'height\s*=\s*"?(\d+)"?', exml, re.I)
                md5m = re.search(r'\bmd5\s*=\s*"([0-9A-Fa-f]{16,64})"', exml, re.I)
                ecache[str(mid)] = {
                    "emoji_url": url,
                    "emoji_md5": md5m.group(1).lower() if md5m else "",
                    "emoji_width": int(wm.group(1)) if wm else 0,
                    "emoji_height": int(hm.group(1)) if hm else 0,
                }
                miss.remove(mid)
            if miss:
                try:
                    esql = ("SELECT msgId, content FROM message WHERE msgId IN ("
                            + ",".join(str(x) for x in miss[:200]) + ") LIMIT 200 /*full*/")
                    eresp = self.run_sql_sync(esql, wait=2) or {}
                    er = eresp.get("result") if isinstance(eresp, dict) else {}
                    erows = (er or {}).get("rows") if isinstance(er, dict) else []
                    for row in erows or []:
                        if not isinstance(row, (list, tuple)) or len(row) < 2:
                            continue
                        mid = str(row[0])
                        exml = html.unescape(str(row[1] or ""))
                        em = re.search(r'cdnurl\s*=\s*"([^"]+)"', exml, re.I) \
                            or re.search(r'thumburl\s*=\s*"([^"]+)"', exml, re.I) \
                            or re.search(r'externurl\s*=\s*"([^"]+)"', exml, re.I)
                        url = ""
                        if em:
                            url = html.unescape(em.group(1)).strip()
                            url = url.replace("https*#*//", "https://").replace("https*#*:", "https:").replace("http*#*//", "http://").replace("http*#*:", "http:")
                        wm = re.search(r'width\s*=\s*"?(\d+)"?', exml, re.I)
                        hm = re.search(r'height\s*=\s*"?(\d+)"?', exml, re.I)
                        md5m = re.search(r'\bmd5\s*=\s*"([0-9A-Fa-f]{16,64})"', exml, re.I)
                        ecache[mid] = {
                            "emoji_url": url,
                            "emoji_md5": md5m.group(1).lower() if md5m else "",
                            "emoji_width": int(wm.group(1)) if wm else 0,
                            "emoji_height": int(hm.group(1)) if hm else 0,
                        }
                except Exception as error:  # noqa: BLE001
                    logger.warning(f"{self.plugin_name} 补表情 URL 失败：{error!r}")
            for m in adapted:
                if m.get("kind") == "emoji":
                    mid = str(m.get("msgId") or "")
                    hit = ecache.get(mid)
                    if isinstance(hit, dict):
                        m.update(hit)
                    if str(m.get("emoji_url") or "").startswith("http"):
                        m["emoji_remote_url"] = str(m.get("emoji_url") or "")
                        m["emoji_url"] = self._chat_emoji_proxy_url(
                            target, m.get("msgId"), m.get("emoji_md5") or "")

        # 表情：无论 emoji_url 是预解析还是缓存命中，都统一改走服务端代理，
        # 避免浏览器直接访问微信 CDN 被跨域/防盗链拦截。
        for m in adapted:
            if m.get("kind") == "emoji":
                mid = str(m.get("msgId") or "")
                hit = (getattr(self, "_chat_emoji_cache", None) or {}).get(mid) or {}
                if isinstance(hit, dict):
                    m.update(hit)
                if str(m.get("emoji_url") or "").startswith("http"):
                    m["emoji_remote_url"] = str(m.get("emoji_url") or "")
                    m["emoji_url"] = self._chat_emoji_proxy_url(
                        target, m.get("msgId"), m.get("emoji_md5") or "")

        # 群聊：一次 SQL 同时补回原始发送者 wxid 与头像（img_flag），并缓存避免重复查询。
        if target.endswith("@chatroom"):
            incoming_ids = []
            for m in adapted:
                if not _chat_as_bool(m.get("isSend")):
                    mid = str(m.get("msgId") or "")
                    if mid.isdigit():
                        incoming_ids.append(int(mid))
            if incoming_ids:
                raw_cache = getattr(self, "_chat_raw_cache", None)
                if not isinstance(raw_cache, dict):
                    raw_cache = {}
                    self._chat_raw_cache = raw_cache
                keys = [f"{target}#{mid}" for mid in sorted(set(incoming_ids))[:500]]
                missing = [int(k.rsplit("#", 1)[1]) for k in keys if k not in raw_cache]
                if missing:
                    raw_sql = (
                        "SELECT m.msgId, m.content, "
                        "COALESCE(NULLIF(i.reserved1,''), NULLIF(i.reserved2,''), '') AS avatar "
                        "FROM message m LEFT JOIN img_flag i ON i.username = "
                        "CASE WHEN m.content LIKE 'wxid_%:%' "
                        "THEN substr(m.content,1,instr(m.content,':')-1) ELSE '' END "
                        "WHERE m.talker='" + target.replace("'", "''") + "' AND m.msgId IN ("
                        + ",".join(str(x) for x in missing) + ") LIMIT 500 /*full*/")
                    try:
                        resp = self.run_sql_sync(raw_sql, wait=2) or {}
                        result = resp.get("result") if isinstance(resp, dict) else None
                        rows = (result or {}).get("rows") if isinstance(result, dict) else None
                        for row in rows or []:
                            if not isinstance(row, (list, tuple)) or len(row) < 2:
                                continue
                            try:
                                rid = int(str(row[0]))
                            except (TypeError, ValueError):
                                continue
                            raw_text = str(row[1] or "")
                            hit = re.match(r"^\s*(wxid_[0-9A-Za-z_\-]+)\s*[:：]", raw_text)
                            raw_cache[f"{target}#{rid}"] = {
                                "sender": hit.group(1) if hit else "",
                                "avatar": str(row[2] or "") if len(row) > 2 else "",
                            }
                    except Exception as error:  # noqa: BLE001
                        logger.warning(f"{self.plugin_name} 查询群消息发送者/头像失败：{error!r}")
                names_map: Dict[str, Any] = {}
                hit_names = (getattr(self, "_roomnames", None) or {}).get(target) or {}
                if isinstance(hit_names, dict) and isinstance(hit_names.get("names"), dict):
                    names_map = hit_names["names"]
                _avatar_cache = self._chat_avatar_cache_load()
                for m in adapted:
                    if _chat_as_bool(m.get("isSend")):
                        continue
                    mid = str(m.get("msgId") or "")
                    info = raw_cache.get(f"{target}#{mid}") if mid.isdigit() else None
                    if not isinstance(info, dict):
                        continue
                    wxid = str(info.get("sender") or "")
                    avatar = str(info.get("avatar") or "")
                    if not avatar and wxid:
                        avatar = str(_avatar_cache.get(wxid) or "")
                    if wxid and not m.get("sender"):
                        m["sender"] = wxid
                    if wxid:
                        _gn = (getattr(self, "_group_nicks", None) or {}).get(f"{target}|{wxid}") \
                            or (names_map.get(wxid) if isinstance(names_map, dict) else "")
                        if _gn:
                            m["senderName"] = str(_gn)
                    if avatar:
                        m["avatar"] = avatar
        # 自己的头像：用 userinfo(id=2) 自动取 bot wxid + img_flag 头像（一次 SQL，结果缓存）
        self_wxid = str(getattr(self, "_self_wxid", "") or "")
        try:
            av_cache = getattr(self, "_chat_avatars", None)
            if not isinstance(av_cache, dict):
                av_cache = {}
                self._chat_avatars = av_cache
            self_avatar = str(av_cache.get(self_wxid) or "") if self_wxid else ""
            if not self_wxid or not self_avatar:
                if self_wxid:
                    safe_self = self_wxid.replace("'", "''")
                    self_sql = (
                        "SELECT '" + safe_self + "', COALESCE(NULLIF(reserved1,''), NULLIF(reserved2,''), '') "
                        "FROM img_flag WHERE username='" + safe_self + "' LIMIT 1")
                else:
                    self_sql = (
                        "SELECT u.value, COALESCE(NULLIF(img.reserved1,''), NULLIF(img.reserved2,''), '') "
                        "FROM (SELECT value FROM userinfo WHERE id=2 AND value LIKE 'wxid_%' LIMIT 1) u "
                        "LEFT JOIN img_flag img ON img.username = u.value LIMIT 1")
                resp = self.run_sql_sync(self_sql, wait=2) or {}
                result = resp.get("result") if isinstance(resp, dict) else None
                rows = (result or {}).get("rows") if isinstance(result, dict) else None
                if rows and isinstance(rows[0], (list, tuple)) and rows[0]:
                    if rows[0][0] and not self_wxid:
                        self_wxid = str(rows[0][0])
                        self._self_wxid = self_wxid
                        try:
                            self.save_data("self_wxid", self_wxid)
                        except Exception:  # noqa: BLE001
                            pass
                    if len(rows[0]) > 1 and rows[0][1]:
                        self_avatar = str(rows[0][1])
                        av_cache[self_wxid] = self_avatar
            if self_avatar:
                for m in adapted:
                    if _chat_as_bool(m.get("isSend")):
                        m["avatar"] = self_avatar
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 查询自己头像失败：{error!r}")
        # 引用消息：模块 history 只给「回复（引用：…）」压平文本，且卡片/图片常变成 [卡片消息]；
        # 这里回查原始 message XML 的 <refermsg>，提取真实的引用文字/图片/卡片标题与源消息 id。
        quote_items = [m for m in adapted if m.get("kind") == "quote" or (m.get("quoted") or "") or "（引用：" in str(m.get("content") or "")]
        if quote_items:
            _quote_cache = getattr(self, "_chat_quote_cache", None)
            if not isinstance(_quote_cache, dict):
                _quote_cache = {}
                self._chat_quote_cache = _quote_cache
            _pending_quotes = []
            for _qm in quote_items:
                _qmid = str(_qm.get("msgId") or "")
                _qinfo = _quote_cache.get(_qmid)
                if isinstance(_qinfo, dict):
                    _qm.update(_qinfo)
                else:
                    _pending_quotes.append(_qm)
            quote_items = _pending_quotes
        if quote_items:
            try:
                qids = []
                for m in quote_items:
                    mid = str(m.get("msgId") or "")
                    if mid.isdigit():
                        qids.append(int(mid))
                if qids:
                    raw_by_id: Dict[int, str] = {}
                    _qmissing = []
                    for qid in sorted(set(qids))[:200]:
                        _hit = _pre_raw_by_id.get(qid)
                        if _hit:
                            raw_by_id[qid] = _hit
                        else:
                            _qmissing.append(qid)
                    if _qmissing:
                        qsql = ("SELECT msgId, content FROM message WHERE msgId IN ("
                                + ",".join(str(x) for x in _qmissing) + ") /*full*/ LIMIT 200")
                        qresp = self.run_sql_sync(qsql, wait=2) or {}
                        qres = qresp.get("result") if isinstance(qresp, dict) else None
                        qrows = (qres or {}).get("rows") if isinstance(qres, dict) else None
                        for row in qrows or []:
                            if isinstance(row, (list, tuple)) and len(row) >= 2:
                                try:
                                    raw_by_id[int(str(row[0]))] = str(row[1] or "")
                                except (TypeError, ValueError):
                                    continue
                    svr_to_local: Dict[str, Any] = {}
                    svrids = []
                    parsed_quotes: Dict[int, Dict[str, Any]] = {}
                    for m in quote_items:
                        raw = raw_by_id.get(int(str(m.get("msgId") or "0"))) if str(m.get("msgId") or "").isdigit() else ""
                        if not raw:
                            continue
                        refer = _chat_xml_between(raw, "refermsg")
                        if not refer:
                            continue
                        ref_type = html.unescape(_chat_xml_between(refer, "type") or "").strip()
                        ref_name = html.unescape(_chat_xml_between(refer, "displayname") or "").strip()
                        ref_content_raw = _chat_xml_between(refer, "content") or ""
                        ref_content = html.unescape(ref_content_raw)
                        ref_text = ""
                        ref_kind = "text"
                        low = ref_content.lower()
                        if "<img" in low or ref_type == "3":
                            ref_kind = "image"
                            ref_text = "[图片]"
                        elif "<videomsg" in low or ref_type in ("43", "62"):
                            ref_kind = "video"
                            ref_text = "[视频]"
                        elif "<voicemsg" in low or ref_type == "34":
                            ref_kind = "voice"
                            ref_text = "[语音]"
                        else:
                            # 文字 / 链接 / 小程序 / 分享卡片：走统一可读文本（抽 title/des）
                            try:
                                rt = int(ref_type) if ref_type.isdigit() else 49
                            except Exception:  # noqa: BLE001
                                rt = 49
                            if "<" in ref_content:
                                ref_text = _chat_readable_text(ref_content, rt)
                            else:
                                ref_text = re.sub(r"\s+", " ", ref_content).strip()
                            ref_text = re.sub(r"^\[卡片消息\]$", "", ref_text).strip()
                        if not ref_text:
                            ref_text = "[引用消息]"
                        svrid = html.unescape(_chat_xml_between(refer, "svrid") or "").strip()
                        fromusr = html.unescape(_chat_xml_between(refer, "fromusr") or "").strip()
                        parsed_quotes[int(str(m.get("msgId")))] = {
                            "name": ref_name, "text": ref_text, "kind": ref_kind,
                            "svrid": svrid, "fromusr": fromusr,
                        }
                        if svrid.isdigit():
                            svrids.append(svrid)
                    if svrids:
                        safe_sv = ",".join("'" + x.replace("'", "''") + "'" for x in sorted(set(svrids))[:200])
                        lsql = ("SELECT msgSvrId, msgId, talker FROM message WHERE msgSvrId IN ("
                                + safe_sv + ") LIMIT 200")
                        lresp = self.run_sql_sync(lsql, wait=2) or {}
                        lres = lresp.get("result") if isinstance(lresp, dict) else None
                        lrows = (lres or {}).get("rows") if isinstance(lres, dict) else None
                        for row in lrows or []:
                            if isinstance(row, (list, tuple)) and len(row) >= 3:
                                svr_to_local[str(row[0])] = {"msgId": row[1], "talker": row[2]}
                    for m in quote_items:
                        try:
                            mid = int(str(m.get("msgId") or "0"))
                        except (TypeError, ValueError):
                            continue
                        info = parsed_quotes.get(mid)
                        if not info:
                            continue
                        name = info["name"]
                        text = info["text"]
                        m["quoted"] = (f"{name}：{text}" if name else text)
                        m["quoted_kind"] = info["kind"]
                        local = svr_to_local.get(info["svrid"], {}) if info.get("svrid") else {}
                        q_room = str(local.get("talker") or info.get("fromusr") or target)
                        q_mid = local.get("msgId") or 0
                        m["quoted_room"] = q_room
                        m["quoted_msg_id"] = q_mid
                        _quote_cache[str(mid)] = {
                            "quoted": m.get("quoted"),
                            "quoted_kind": info["kind"],
                            "quoted_room": q_room,
                            "quoted_msg_id": q_mid,
                        }
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 解析引用原始消息失败：{error!r}")
        # 私聊：模块历史里的 senderName 常常是 cached_room_name 兜底成 wxid；
        # 用 rcontact 的真实微信昵称（其次备注）覆盖，避免头像后显示 wxid_xxx。
        if not target.endswith("@chatroom"):
            try:
                _name_cache = getattr(self, "_chat_contact_name_cache", None)
                if not isinstance(_name_cache, dict):
                    _name_cache = {}
                    self._chat_contact_name_cache = _name_cache
                display_name = str(_name_cache.get(target) or "").strip()
                if not display_name:
                    safe_room = target.replace("'", "''")
                    nsql = ("SELECT nickname, conRemark FROM rcontact WHERE username='"
                            + safe_room + "' LIMIT 1")
                    nresp = self.run_sql_sync(nsql, wait=2) or {}
                    nresult = nresp.get("result") if isinstance(nresp, dict) else None
                    nrows = (nresult or {}).get("rows") if isinstance(nresult, dict) else None
                    if nrows and isinstance(nrows[0], (list, tuple)) and nrows[0]:
                        row = list(nrows[0]) + ["", ""]
                        display_name = str(row[0] or row[1] or "").strip()
                    if not display_name:
                        display_name = str(self.cached_room_name(target) or "").strip()
                    if display_name and not display_name.startswith("wxid_"):
                        _name_cache[target] = display_name
                if display_name and not display_name.startswith("wxid_"):
                    for m in adapted:
                        if not _chat_as_bool(m.get("isSend")):
                            m["senderName"] = display_name
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 查询私聊昵称失败：{error!r}")
        data = {"room": target, "messages": adapted, "count": len(adapted)}
        return {"success": True, **data, "message": message, "data": data}

    def _chat_send_error(self, message: str) -> Dict[str, Any]:
        return {"success": False, "message": message, "data": {}}

    def api_chat_send(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """POST /chat_send：控制台发消息，委托 _bridge_enqueue。"""
        try:
            data = self._chat_unwrap_payload(payload)
            talker = str(data.get("talker") or data.get("room") or "").strip()
            kind = str(data.get("kind") or "text").strip().lower() or "text"
            if not talker:
                return self._chat_send_error("talker 不能为空")
            if not _RE_WECHAT_TALKER.match(talker):
                return self._chat_send_error(f"talker 不合法：{talker[:40]!r}")
            content = str(data.get("content") if data.get("content") is not None else "").strip()
            image = str(data.get("image") or data.get("image_url") or "").strip()
            url = str(data.get("url") or "").strip()
            quote = data.get("quote")
            file_name = str(data.get("fileName") or data.get("filename")
                            or data.get("name") or "").strip()
            msg_id = self._chat_positive_int(
                data.get("msgId"), data.get("msg_id"),
                quote.get("msgId") if isinstance(quote, dict) else None,
                quote.get("msg_id") if isinstance(quote, dict) else None)
            queued: Dict[str, Any] = {}
            if kind == "text":
                if not content:
                    return self._chat_send_error("text 需要 content")
                qdict = self._chat_quote_dict(quote, msg_id) if quote else None
                queued = self._bridge_enqueue(talker, content, quote=qdict)
                logger.info(f"{self.plugin_name} 控制台发文本：{talker} -> {content[:40]!r}")
            elif kind in ("image", "img"):
                src = image or url or content
                if not src:
                    return self._chat_send_error("image 需要 image/url/content（图片 URL 或路径）")
                queued = self._bridge_enqueue(talker, "", kind="image", image=src)
                logger.info(f"{self.plugin_name} 控制台发图：{talker} <- {src[:80]!r}")
            elif kind == "voice":
                src = content or url or image
                if not src:
                    return self._chat_send_error("voice 需要 content/url（音频 URL 或路径）")
                prepared = self.prepare_voice_for_wechat(src)
                ready = str(prepared or src).strip()
                if not ready.startswith(("http://", "https://")):
                    try:
                        import tempfile
                        tmp = os.path.abspath(tempfile.gettempdir()) + os.sep
                        if os.path.abspath(ready).startswith(tmp):
                            return self._chat_send_error(
                                "语音转码后没有可用的回源 URL，请检查 MoviePilot 桥接公网/局域网地址")
                    except Exception:  # noqa: BLE001
                        pass
                queued = self._bridge_enqueue(talker, ready, kind="voice")
                logger.info(f"{self.plugin_name} 控制台发语音：{talker} <- {(prepared or src)[:100]!r}")
            elif kind == "video":
                src = content or url or image
                if not src:
                    return self._chat_send_error("video 需要 content/url（视频 URL 或路径）")
                queued = self._bridge_enqueue(talker, src, kind="video")
                logger.info(f"{self.plugin_name} 控制台发视频：{talker} <- {src[:80]!r}")
            elif kind in ("file", "filevoice", "sendfile"):
                xml = self._chat_xml_from_any(content, quote)
                if xml and "<appmsg" in xml.lower():
                    # 兼容旧协议：直接给文件卡片 XML
                    queued = self._bridge_enqueue(talker, xml, kind=("file" if kind == "sendfile" else kind))
                    logger.info(f"{self.plugin_name} 控制台发文件({kind})：{talker} <- xml {len(xml)}B")
                else:
                    # 6.162+ 模块支持高层文件发送：content/url 为本地路径或 http(s) 链接
                    src = content or url or image
                    if src:
                        queued = self._bridge_enqueue(
                            talker, src, kind=("file" if kind == "sendfile" else kind),
                            file_name=file_name)
                        logger.info(f"{self.plugin_name} 控制台发文件({kind})：{talker} <- {src[:120]!r} name={file_name!r}")
                    elif kind == "filevoice" and msg_id:
                        queued = self._bridge_enqueue(talker, "", kind="filevoice", msg_id=msg_id)
                        logger.info(f"{self.plugin_name} 控制台文件转语音：{talker} <- msgId={msg_id}")
                    else:
                        return self._chat_send_error(
                            f"{kind} 需要本地路径/URL，或含 <appmsg>…<type>6</type> 的 XML；文件转语音也可给 msgId")
            elif kind in ("voicemp3", "forwardmsg"):
                xml = self._chat_xml_from_any(content, quote)
                if not xml:
                    src_id = msg_id or self._chat_positive_int(
                        content if str(content).strip().isdigit() else 0)
                    xml = self._synthetic_quote_xml(src_id) if src_id else ""
                if not xml:
                    return self._chat_send_error(
                        f"{kind} 需要 content 传消息 XML，或提供 msgId/msgSvrId 构造引用转发 XML")
                queued = self._bridge_enqueue(talker, xml, kind=kind)
                logger.info(f"{self.plugin_name} 控制台 {kind}：{talker} <- xml {len(xml)}B")
            elif kind == "forwardquote":
                xml = self._chat_xml_from_any(content, quote)
                if xml:
                    file_info = _appmsg_file_info(xml) or (
                        _appmsg_file_info(quote.get("content"))
                        if isinstance(quote, dict) else None)
                    is_file_xml = bool(
                        file_info or "<type>6</type>" in xml.replace(" ", ""))
                    rel_kind = "file" if is_file_xml else "forwardmsg"
                    queued = self._bridge_enqueue(talker, xml, kind=rel_kind)
                    logger.info(f"{self.plugin_name} 控制台引用转发({rel_kind})：{talker} "
                                f"<- xml {len(xml)}B")
                else:
                    src_id = msg_id
                    quote_text = ""
                    quote_name = ""
                    if isinstance(quote, dict):
                        quote_text = str(quote.get("content") or quote.get("text") or "").strip()
                        quote_name = str(quote.get("name") or quote.get("sender") or "").strip()
                    elif isinstance(quote, str):
                        quote_text = quote.strip()
                    if src_id:
                        xml = self._synthetic_quote_xml(src_id)
                        if xml:
                            queued = self._bridge_enqueue(talker, xml, kind="forwardmsg")
                            logger.info(f"{self.plugin_name} 控制台引用转发：{talker} "
                                        f"<- 合成 XML src={src_id}")
                    if not queued and quote_text:
                        prefix = "【转发】" + (quote_name + "：" if quote_name else "")
                        fallback = (prefix + quote_text)[:2000]
                        queued = self._bridge_enqueue(talker, fallback)
                        logger.info(f"{self.plugin_name} 控制台引用转发降级文本：{talker} "
                                    f"-> {fallback[:60]!r}")
                    if not queued:
                        return self._chat_send_error(
                            "forwardquote 需要 quote（XML 或文本）或 msgId/msgSvrId")
            else:
                return self._chat_send_error(
                    f"不支持的 kind：{kind!r}（支持 text/image/voice/video/file/sendfile/filevoice/"
                    "voicemp3/forwardmsg/forwardquote）")
            if not isinstance(queued, dict) or not queued:
                return self._chat_send_error("入队失败：微信桥未返回队列信息")
            message = ""
            if not queued.get("id") and queued.get("deduped"):
                message = "重复消息已去重"
            logger.info(f"{self.plugin_name} 控制台发送完成：{talker} kind={kind} "
                        f"id={queued.get('id')} pending={queued.get('pending')}")
            return {"success": True, "data": queued, "message": message}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 控制台发送失败：{error!r}")
            return self._chat_send_error(f"发送失败：{error!r}")

    _CHAT_UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "wxmoviebot_chat_uploads")

    def api_chat_upload(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """POST /chat_upload：浏览器本地文件转 base64 上传，返回手机模块可下载的 URL。"""
        try:
            import base64
            import secrets as _secrets
            from urllib.parse import quote as _quote

            data = self._chat_unwrap_payload(payload)
            raw = str(data.get("content_base64") or data.get("data_url") or data.get("base64") or "")
            if raw.startswith("data:"):
                raw = raw.split(",", 1)[1] if "," in raw else ""
            if not raw:
                return {"success": False, "message": "缺少文件内容（content_base64）"}
            name = str(data.get("name") or data.get("filename") or "file.bin").strip()
            name = re.sub(r"[^0-9A-Za-z._()\-\u4e00-\u9fff ]+", "_", name)[:120].strip() or "file.bin"
            try:
                blob = base64.b64decode(raw, validate=False)
            except Exception as error:  # noqa: BLE001
                return {"success": False, "message": f"文件 base64 解码失败：{error!r}"}
            if not blob:
                return {"success": False, "message": "上传文件为空"}
            if len(blob) > 48 * 1024 * 1024:
                return {"success": False, "message": "上传文件超过 48MB，请改用 URL 发送"}
            os.makedirs(self._CHAT_UPLOAD_DIR, exist_ok=True)
            key = _secrets.token_urlsafe(12)
            path = os.path.join(self._CHAT_UPLOAD_DIR, key + "__" + name)
            with open(path, "wb") as fh:
                fh.write(blob)
            base = str(getattr(self, "_bridge_public_base", "") or "").rstrip("/")
            if not base:
                try:
                    base = str(self.get_data("bridge_public_base") or "").rstrip("/")
                except Exception:  # noqa: BLE001
                    base = ""
            if not base:
                try:
                    os.remove(path)
                except Exception:  # noqa: BLE001
                    pass
                return {"success": False, "message": "MoviePilot 尚无桥接回源地址，请先让手机模块轮询一次后再上传"}
            token, _port = self._host_credential()
            query = f"key={key}&name={_quote(name)}"
            if token:
                query += f"&apikey={token}"
            url = f"{base}/api/v1/plugin/WxMovieBot/chat_file_get?{query}"
            logger.info(f"{self.plugin_name} 聊天控制台上传文件：{name} {len(blob)}B")
            return {"success": True, "url": url, "name": name, "size": len(blob), "key": key}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 聊天控制台上传失败：{error!r}")
            return {"success": False, "message": f"上传失败：{error!r}"}

    def api_chat_file_get(self, key: str = "", name: str = "", download_name: str = ""):
        """GET /chat_file_get：给手机模块/浏览器下载文件；download_name 可覆盖展示文件名。"""
        try:
            import glob
            from fastapi.responses import FileResponse

            safe_key = str(key or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_\-]{8,64}", safe_key):
                from fastapi import HTTPException
                raise HTTPException(status_code=404, detail="file not found")
            matches = sorted(glob.glob(os.path.join(self._CHAT_UPLOAD_DIR, safe_key + "__*")))
            path = matches[0] if matches else ""
            if not path or not os.path.isfile(path):
                from fastapi import HTTPException
                raise HTTPException(status_code=404, detail="file not found")
            filename = os.path.basename(path).split("__", 1)[-1] or "file.bin"
            if download_name:
                _dn = os.path.basename(str(download_name).replace("\\", "/")).strip()
                if _dn:
                    filename = _dn[:200]
            from urllib.parse import quote as _quote
            import mimetypes
            media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            inline = (filename.startswith("preview") or filename.startswith("avatar")
                      or filename.startswith("media_") or filename.startswith("video"))
            logger.info(f"{self.plugin_name} 聊天控制台文件下载：{filename} ({os.path.getsize(path)}B) type={media_type}")
            disposition = ("inline" if inline else "attachment")
            if not inline:
                disposition += f"; filename*=UTF-8''{_quote(filename)}"
            return FileResponse(path, media_type=media_type,
                                headers={"Content-Disposition": disposition})
        except Exception as error:  # noqa: BLE001
            if error.__class__.__name__ == "HTTPException":
                raise
            logger.warning(f"{self.plugin_name} 聊天控制台文件下载失败：{error!r}")
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="file not found")

    def api_chat_voice_mp3(self, room: str = "", msgId: int = 0, wait: int = 20) -> Dict[str, Any]:
        """GET /chat_voice_mp3：让手机把语音消息解码成 MP3 回传，供播放/下载。"""
        target = str(room or "").strip()
        try:
            mid = int(str(msgId or 0))
        except (TypeError, ValueError):
            mid = 0
        if not target or mid <= 0:
            return {"success": False, "message": "缺少 room/msgId", "url": ""}
        key = f"voice:{target}#{mid}"
        cache = self._chat_media_cache_load()
        url = str(cache.get(key) or "")
        if url and self._chat_uploaded_file_exists(url):
            return {"success": True, "url": self._chat_public_media_url(url), "cached": True}
        if url:
            cache.pop(key, None)
            try:
                self._chat_media_cache = cache
                self.save_data(self._CHAT_MEDIA_CACHE_KEY, cache)
            except Exception:  # noqa: BLE001
                pass
        try:
            wait_sec = max(2, min(int(wait or 20), 25))
        except (TypeError, ValueError):
            wait_sec = 20
        try:
            import json as _json
            self._bridge_enqueue(target, _json.dumps({"msgId": mid}, separators=(",", ":")),
                                 kind="voice_mp3", msg_id=mid)
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": f"下发语音转码失败：{error!r}", "url": ""}
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            time.sleep(0.25)
            try:
                shared = self.get_data(self._CHAT_MEDIA_CACHE_KEY)
                if isinstance(shared, dict):
                    url = str(shared.get(key) or "")
                    if url and self._chat_uploaded_file_exists(url):
                        self._chat_media_cache = dict(shared)
                        return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
            except Exception:  # noqa: BLE001
                pass
            cache = self._chat_media_cache_load()
            url = str(cache.get(key) or "")
            if url and self._chat_uploaded_file_exists(url):
                return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
        return {"success": True, "url": "", "pending": True,
                "message": "手机模块正在把语音转成 MP3，请稍后重试"}

    _CHAT_MEDIA_CACHE_KEY = "chat_media_cache"

    def _chat_media_cache_load(self) -> Dict[str, str]:
        cache = getattr(self, "_chat_media_cache", None)
        if isinstance(cache, dict):
            return cache
        try:
            raw = self.get_data(self._CHAT_MEDIA_CACHE_KEY)
            cache = dict(raw) if isinstance(raw, dict) else {}
        except Exception:  # noqa: BLE001
            cache = {}
        self._chat_media_cache = cache
        return cache

    def api_wxbridge_media_upload(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """POST /wxbridge/media_upload：手机模块上传图片/视频缩略图字节。"""
        try:
            import base64
            import hashlib
            import tempfile

            data = payload if isinstance(payload, dict) else {}
            if isinstance(data.get("data"), dict):
                data = data["data"]
            room = str(data.get("room") or data.get("talker") or "").strip()
            kind = str(data.get("kind") or "image").strip().lower()
            raw_b64 = str(data.get("content_base64") or data.get("data") or "")
            if raw_b64.startswith("data:") and "," in raw_b64:
                raw_b64 = raw_b64.split(",", 1)[1]
            if not room or not raw_b64:
                return {"success": False, "message": "缺少 room/content_base64"}
            try:
                msg_id = int(str(data.get("msgId") or data.get("msg_id") or "0"))
            except (TypeError, ValueError):
                msg_id = 0
            blob = base64.b64decode(raw_b64, validate=False)
            if not blob:
                return {"success": False, "message": "媒体内容为空"}
            key_hash = hashlib.sha1(f"{room}#{msg_id}#{kind}".encode("utf-8")).hexdigest()[:16]
            media_key = "media_" + key_hash
            mime = str(data.get("mime") or "image/jpeg").strip().lower()
            ext = (".mp3" if ("mpeg" in mime or kind == "voice_mp3") else
                   (".png" if "png" in mime else (".mp4" if "mp4" in mime else ".jpg")))
            upload_dir = getattr(self, "_CHAT_UPLOAD_DIR", "")
            if not upload_dir:
                upload_dir = os.path.join(tempfile.gettempdir(), "wxmoviebot_chat_uploads")
            os.makedirs(upload_dir, exist_ok=True)
            for old in os.listdir(upload_dir):
                if old.startswith(media_key + "__"):
                    try:
                        os.remove(os.path.join(upload_dir, old))
                    except Exception:  # noqa: BLE001
                        pass
            fname = media_key + "__preview" + ext
            with open(os.path.join(upload_dir, fname), "wb") as fh:
                fh.write(blob)
            base = str(getattr(self, "_bridge_public_base", "") or "").rstrip("/")
            if not base:
                try:
                    base = str(self.get_data("bridge_public_base") or "").rstrip("/")
                except Exception:  # noqa: BLE001
                    base = ""
            if not base:
                return {"success": False, "message": "缺少桥接回源地址"}
            token, _port = self._host_credential()
            from urllib.parse import quote as _quote
            _upload_name = ("voice_" + str(msg_id) + ext) if kind == "voice_mp3" else ("preview" + ext)
            query = f"key={media_key}&name={_quote(_upload_name)}&v={len(blob)}"
            if token:
                query += f"&apikey={token}"
            url = f"{base}/api/v1/plugin/WxMovieBot/chat_file_get?{query}"
            if kind == "avatar":
                av_cache = getattr(self, "_chat_avatar_cache", None)
                if not isinstance(av_cache, dict):
                    try:
                        _raw_av = self.get_data("chat_avatar_cache")
                        av_cache = dict(_raw_av) if isinstance(_raw_av, dict) else {}
                    except Exception:  # noqa: BLE001
                        av_cache = {}
                    self._chat_avatar_cache = av_cache
                av_cache[room] = url
                if len(av_cache) > 1000:
                    for old_key in list(av_cache.keys())[:200]:
                        av_cache.pop(old_key, None)
                try:
                    self.save_data("chat_avatar_cache", av_cache)
                except Exception:  # noqa: BLE001
                    pass
            else:
                cache = self._chat_media_cache_load()
                cache[("voice:" if kind == "voice_mp3" else "") + f"{room}#{msg_id}"] = url
                if len(cache) > 800:
                    for old_key in list(cache.keys())[:200]:
                        cache.pop(old_key, None)
                try:
                    self.save_data(self._CHAT_MEDIA_CACHE_KEY, cache)
                except Exception:  # noqa: BLE001
                    pass
            logger.info(f"{self.plugin_name} 媒体预览已回传：{room} msgId={msg_id} kind={kind} {len(blob)}B")
            return {"success": True, "url": url, "size": len(blob)}
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 媒体预览回传失败：{error!r}")
            return {"success": False, "message": str(error)}

    def _chat_uploaded_file_exists(self, url: Any) -> bool:
        """检查本地 chat_file_get 缓存文件是否还在；插件重启/临时目录清理后会变 404。"""
        raw = str(url or "")
        if "chat_file_get?" not in raw:
            return True
        try:
            from urllib.parse import urlparse, parse_qs
            import glob
            key = str((parse_qs(urlparse(raw).query).get("key") or [""])[0])
            if not key or not re.fullmatch(r"[A-Za-z0-9_\-]{8,64}", key):
                return False
            return bool(glob.glob(os.path.join(self._CHAT_UPLOAD_DIR, key + "__*")))
        except Exception:  # noqa: BLE001
            return True

    @staticmethod
    def _chat_public_media_url(url: Any) -> str:
        """浏览器使用同源相对 URL，避免 MoviePilot 为 HTTPS 时 http://绝对地址被混合内容拦截。"""
        raw = str(url or "").strip()
        idx = raw.find("/api/v1/plugin/")
        if idx >= 0:
            return raw[idx:]
        return raw

    def _chat_emoji_proxy_url(self, room: str, msg_id: Any, md5: str = "") -> str:
        from urllib.parse import quote as _quote
        url = ("/api/v1/plugin/WxMovieBot/chat_emoji?room=" + _quote(str(room or ""), safe="")
               + "&msgId=" + str(msg_id) + "&v=3")
        _m = str(md5 or "").strip().lower()
        if re.fullmatch(r"[0-9a-f]{16,64}", _m):
            url += "&md5=" + _m
        try:
            token, _port = self._host_credential()
            if token:
                url += "&apikey=" + _quote(str(token), safe="")
        except Exception:  # noqa: BLE001
            pass
        return url

    def _chat_emoji_remote_url(self, msg_id: Any) -> str:
        cache = getattr(self, "_chat_emoji_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._chat_emoji_cache = cache
        hit = cache.get(str(msg_id))
        if isinstance(hit, dict) and str(hit.get("emoji_remote_url") or hit.get("emoji_url") or "").startswith("http"):
            return str(hit.get("emoji_remote_url") or hit.get("emoji_url") or "")
        try:
            sql = ("SELECT content FROM message WHERE msgId=" + str(int(msg_id))
                   + " LIMIT 1 /*full*/")
            resp = self.run_sql_sync(sql, wait=2) or {}
            result = resp.get("result") if isinstance(resp, dict) else {}
            rows = (result or {}).get("rows") if isinstance(result, dict) else []
            if rows and isinstance(rows[0], (list, tuple)) and rows[0]:
                exml = html.unescape(str(rows[0][0] or ""))
                em = re.search(r'cdnurl\s*=\s*"([^"]+)"', exml, re.I) \
                    or re.search(r'thumburl\s*=\s*"([^"]+)"', exml, re.I) \
                    or re.search(r'externurl\s*=\s*"([^"]+)"', exml, re.I)
                if em:
                    url = html.unescape(em.group(1)).strip().replace("https*#*//", "https://").replace("https*#*:", "https:").replace("http*#*//", "http://").replace("http*#*:", "http:")
                    cache[str(msg_id)] = {"emoji_remote_url": url}
                    return url
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 读取表情 URL 失败 msgId={msg_id}: {error!r}")
        return ""

    @staticmethod
    def _chat_emoji_fix_data(data: bytes, ctype: str = ""):
        """按文件头修正 MIME；GIF 强制无限循环。"""
        if data[:6] in (b"GIF87a", b"GIF89a"):
            ctype = "image/gif"
            pos = data.find(b"NETSCAPE2.0")
            if pos >= 0 and pos + 15 <= len(data) and data[pos + 11:pos + 13] == b"\x03\x01":
                ba = bytearray(data)
                ba[pos + 13] = 0
                ba[pos + 14] = 0
                data = bytes(ba)
        elif data[:8] == b"\x89PNG\r\n\x1a\n":
            ctype = "image/png"
        elif data[:3] == b"\xff\xd8\xff":
            ctype = "image/jpeg"
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            ctype = "image/webp"
        elif not str(ctype or "").startswith("image/"):
            ctype = "image/jpeg"
        return data, ctype

    def api_chat_emoji(self, room: str = "", msgId: int = 0, md5: str = ""):
        """GET /chat_emoji：按 MD5 去重缓存微信自定义表情，避免重复下载同一 GIF。"""
        try:
            from fastapi.responses import Response
            import hashlib
            try:
                mid = int(str(msgId or 0))
            except (TypeError, ValueError):
                mid = 0
            if mid <= 0:
                return Response(status_code=404)
            md5p = str(md5 or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{16,64}", md5p):
                md5p = ""
            disk_dir = getattr(self, "_CHAT_UPLOAD_DIR", "") or os.path.join(
                tempfile.gettempdir(), "wxmoviebot_chat_uploads")
            try:
                os.makedirs(disk_dir, exist_ok=True)
            except Exception:  # noqa: BLE001
                pass
            disk_md5 = os.path.join(disk_dir, "emoji_md5_%s.bin" % md5p) if md5p else ""
            data = None
            ctype = ""
            if disk_md5 and os.path.isfile(disk_md5) and os.path.getsize(disk_md5) > 0:
                try:
                    with open(disk_md5, "rb") as fh:
                        data = fh.read()
                except Exception:  # noqa: BLE001
                    data = None
            if data is None:
                url = self._chat_emoji_remote_url(mid)
                if not url:
                    return Response(status_code=404)
                cache = getattr(self, "_chat_emoji_bytes", None)
                if not isinstance(cache, dict):
                    cache = {}
                    self._chat_emoji_bytes = cache
                hit = cache.get(md5p or str(mid)) or cache.get(str(mid))
                if isinstance(hit, tuple) and hit and hit[0]:
                    data, ctype = hit
                if data is None:
                    legacy = os.path.join(disk_dir, "emoji_%s.bin" % mid)
                    if os.path.isfile(legacy) and os.path.getsize(legacy) > 0:
                        try:
                            with open(legacy, "rb") as fh:
                                data = fh.read()
                        except Exception:  # noqa: BLE001
                            data = None
                if data is None:
                    import urllib.request
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        data = resp.read(16 * 1024 * 1024 + 1)
                        ctype = str(resp.headers.get("Content-Type") or "").split(";")[0]
                        if len(data) > 16 * 1024 * 1024:
                            return Response(status_code=413)
                if not md5p:
                    md5p = hashlib.md5(data).hexdigest().lower()
                data, ctype = self._chat_emoji_fix_data(data, ctype)
                try:
                    md5_path = os.path.join(disk_dir, "emoji_md5_%s.bin" % md5p)
                    if not (os.path.isfile(md5_path) and os.path.getsize(md5_path) == len(data)):
                        tmp = md5_path + ".tmp.%d" % os.getpid()
                        with open(tmp, "wb") as fh:
                            fh.write(data)
                        os.replace(tmp, md5_path)
                except Exception:  # noqa: BLE001
                    pass
                cache[md5p] = (data, ctype)
                cache[str(mid)] = (data, ctype)
            else:
                data, ctype = self._chat_emoji_fix_data(data, ctype)
            return Response(content=data, media_type=ctype or "image/gif",
                            headers={"Cache-Control": "public, max-age=86400",
                                     "X-Emoji-MD5": md5p})
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 表情代理失败 msgId={msgId}: {error!r}")
            try:
                from fastapi.responses import Response
                return Response(status_code=404)
            except Exception:  # noqa: BLE001
                return {"success": False, "message": "emoji fetch failed"}

    def api_chat_media(self, room: str = "", msgId: int = 0, kind: str = "image",
                       wait: int = 18) -> Dict[str, Any]:
        """GET /chat_media：优先缓存；否则让模块下载图片/视频缩略图并回传。"""
        target = str(room or "").strip()
        try:
            mid = int(str(msgId or 0))
        except (TypeError, ValueError):
            mid = 0
        mkind = "video" if str(kind or "").strip().lower() == "video" else "image"
        if not target or mid <= 0:
            return {"success": False, "message": "缺少 room/msgId", "url": ""}
        cache = self._chat_media_cache_load()
        cache_key = f"{target}#{mid}"
        url = str(cache.get(cache_key) or "")
        if url:
            return {"success": True, "url": self._chat_public_media_url(url), "cached": True}
        try:
            wait_sec = max(2, min(int(wait or 18), 25))
        except (TypeError, ValueError):
            wait_sec = 18
        try:
            import json as _json
            payload = _json.dumps({"msgId": mid, "kind": mkind}, ensure_ascii=False, separators=(",", ":"))
            self._bridge_enqueue(target, payload, kind="media_get")
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": f"下发媒体读取失败：{error!r}", "url": ""}
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            time.sleep(0.25)
            # 多 worker：模块可能把回传落在另一个进程，必须每轮读共享数据刷新
            try:
                shared_now = self.get_data(self._CHAT_MEDIA_CACHE_KEY)
                if isinstance(shared_now, dict):
                    self._chat_media_cache = shared_now
                    url = str(shared_now.get(cache_key) or "")
                    if url:
                        return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
            except Exception:  # noqa: BLE001
                pass
            cache = self._chat_media_cache_load()
            url = str(cache.get(cache_key) or "")
            if url:
                return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
        try:
            shared = self.get_data(self._CHAT_MEDIA_CACHE_KEY)
            if isinstance(shared, dict) and shared.get(cache_key):
                self._chat_media_cache = dict(shared)
                return {"success": True, "url": self._chat_public_media_url(shared[cache_key]), "cached": False}
        except Exception:  # noqa: BLE001
            pass
        return {"success": True, "url": "", "pending": True,
                "message": "媒体正在由手机模块下载/解密，稍后重试"}

    _CHAT_FILE_CACHE_KEY = "chat_file_cache"

    def _chat_file_cache_load(self) -> Dict[str, str]:
        cache = getattr(self, "_chat_file_cache", None)
        if isinstance(cache, dict):
            return cache
        try:
            raw = self.get_data(self._CHAT_FILE_CACHE_KEY)
            cache = dict(raw) if isinstance(raw, dict) else {}
        except Exception:  # noqa: BLE001
            cache = {}
        self._chat_file_cache = cache
        return cache

    def api_chat_file(self, room: str = "", msgId: int = 0, wait: int = 3) -> Dict[str, Any]:
        """GET /chat_file：让模块下载收到的文件并回传可下载 URL。"""
        target = str(room or "").strip()
        try:
            mid = int(str(msgId or 0))
        except (TypeError, ValueError):
            mid = 0
        if not target or mid <= 0:
            return {"success": False, "message": "缺少 room/msgId", "url": ""}
        key = f"{target}#{mid}"
        cache = self._chat_file_cache_load()
        url = str(cache.get(key) or "")
        if url:
            return {"success": True, "url": self._chat_public_media_url(url), "cached": True}
        try:
            wait_sec = max(1, min(int(wait or 3), 15))
        except (TypeError, ValueError):
            wait_sec = 3
        try:
            import json as _json
            self._bridge_enqueue(target, _json.dumps({"msgId": mid}, ensure_ascii=False, separators=(",", ":")), kind="file_get")
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": f"下发文件读取失败：{error!r}", "url": ""}
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            time.sleep(0.25)
            try:
                shared_now = self.get_data(self._CHAT_FILE_CACHE_KEY)
                if isinstance(shared_now, dict):
                    self._chat_file_cache = shared_now
                    url = str(shared_now.get(key) or "")
                    if url:
                        return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
            except Exception:  # noqa: BLE001
                pass
            cache = self._chat_file_cache_load()
            url = str(cache.get(key) or "")
            if url:
                return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
        return {"success": True, "url": "", "pending": True, "message": "文件正在从手机下载，请稍候"}

    _CHAT_VIDEO_CACHE_KEY = "chat_video_cache"

    def _chat_video_cache_load(self) -> Dict[str, str]:
        cache = getattr(self, "_chat_video_cache", None)
        if isinstance(cache, dict):
            return cache
        try:
            raw = self.get_data(self._CHAT_VIDEO_CACHE_KEY)
            cache = dict(raw) if isinstance(raw, dict) else {}
        except Exception:  # noqa: BLE001
            cache = {}
        self._chat_video_cache = cache
        return cache

    async def api_wxbridge_media_upload_raw(self, request: Request, room: str = "",
                                             msgId: int = 0, kind: str = "video_play",
                                             name: str = "video.mp4"):
        """POST /wxbridge/media_upload_raw：模块流式上传视频文件/收到的文件。"""
        try:
            import hashlib
            import tempfile

            target = str(room or "").strip()
            try:
                mid = int(str(msgId or 0))
            except (TypeError, ValueError):
                mid = 0
            if not target or mid <= 0:
                return {"success": False, "message": "缺少 room/msgId"}
            is_file = str(kind or "").lower() == "file"
            key_hash = hashlib.sha1(
                f"{target}#{mid}#{'file_get' if is_file else 'video_play'}".encode("utf-8")).hexdigest()[:16]
            video_key = ("file_" if is_file else "video_") + key_hash
            upload_dir = getattr(self, "_CHAT_UPLOAD_DIR", "")
            if not upload_dir:
                upload_dir = os.path.join(tempfile.gettempdir(), "wxmoviebot_chat_uploads")
            os.makedirs(upload_dir, exist_ok=True)
            for old_name in os.listdir(upload_dir):
                if old_name.startswith(video_key + "__"):
                    try:
                        os.remove(os.path.join(upload_dir, old_name))
                    except Exception:  # noqa: BLE001
                        pass
            if is_file:
                safe_name = os.path.basename(str(name or "file.bin").replace("\\", "/"))
                safe_name = re.sub(r"[\\/:*?\"<>|]+", "_", safe_name).strip() or "file.bin"
                fname = video_key + "__" + safe_name[:160]
            else:
                fname = video_key + "__video.mp4"
            path = os.path.join(upload_dir, fname)
            total = 0
            with open(path, "wb") as fh:
                async for chunk in request.stream():
                    if chunk:
                        fh.write(chunk)
                        total += len(chunk)
            if total <= 0:
                try:
                    os.remove(path)
                except Exception:  # noqa: BLE001
                    pass
                return {"success": False, "message": "视频为空"}
            base = str(getattr(self, "_bridge_public_base", "") or "").rstrip("/")
            if not base:
                try:
                    base = str(self.get_data("bridge_public_base") or "").rstrip("/")
                except Exception:  # noqa: BLE001
                    base = ""
            if not base:
                return {"success": False, "message": "缺少桥接回源地址"}
            token, _port = self._host_credential()
            from urllib.parse import quote as _quote
            file_name = fname.split("__", 1)[-1]
            query = f"key={video_key}&name={_quote(file_name)}&v={int(time.time() * 1000)}"
            if token:
                query += f"&apikey={token}"
            url = f"{base}/api/v1/plugin/WxMovieBot/chat_file_get?{query}"
            if is_file:
                cache = self._chat_file_cache_load()
                cache[f"{target}#{mid}"] = url
                if len(cache) > 300:
                    for old_key in list(cache.keys())[:100]:
                        cache.pop(old_key, None)
                try:
                    self.save_data(self._CHAT_FILE_CACHE_KEY, cache)
                except Exception:  # noqa: BLE001
                    pass
                logger.info(f"{self.plugin_name} 文件下载已回传：{target} msgId={mid} {file_name} {total}B")
            else:
                cache = self._chat_video_cache_load()
                cache[f"{target}#{mid}#v3"] = url
                if len(cache) > 300:
                    for old_key in list(cache.keys())[:100]:
                        cache.pop(old_key, None)
                try:
                    self.save_data(self._CHAT_VIDEO_CACHE_KEY, cache)
                except Exception:  # noqa: BLE001
                    pass
                logger.info(f"{self.plugin_name} 视频文件已回传：{target} msgId={mid} {total}B")
            return {"success": True, "url": url, "size": total, "name": file_name}
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 视频文件回传失败：{error!r}")
            return {"success": False, "message": str(error)}

    def api_chat_video(self, room: str = "", msgId: int = 0, wait: int = 4) -> Dict[str, Any]:
        """GET /chat_video：先查缓存；没有就让手机模块上传本地 mp4，客户端轮询等待。"""
        target = str(room or "").strip()
        try:
            mid = int(str(msgId or 0))
        except (TypeError, ValueError):
            mid = 0
        if not target or mid <= 0:
            return {"success": False, "message": "缺少 room/msgId", "url": ""}
        key = f"{target}#{mid}#v3"
        cache = self._chat_video_cache_load()
        url = str(cache.get(key) or "")
        if url:
            return {"success": True, "url": self._chat_public_media_url(url), "cached": True}
        try:
            wait_sec = max(1, min(int(wait or 4), 20))
        except (TypeError, ValueError):
            wait_sec = 4
        try:
            import json as _json
            self._bridge_enqueue(target, _json.dumps({"msgId": mid}, ensure_ascii=False, separators=(",", ":")), kind="video_play")
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": f"下发视频读取失败：{error!r}", "url": ""}
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            time.sleep(0.2)
            try:
                shared_now = self.get_data(self._CHAT_VIDEO_CACHE_KEY)
                if isinstance(shared_now, dict):
                    self._chat_video_cache = shared_now
                    url = str(shared_now.get(key) or "")
                    if url:
                        return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
            except Exception:  # noqa: BLE001
                pass
            cache = self._chat_video_cache_load()
            url = str(cache.get(key) or "")
            if url:
                return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
        return {"success": True, "url": "", "pending": True, "message": "视频正在上传，请稍候"}

    _CHAT_AVATAR_CACHE_KEY = "chat_avatar_cache"

    def _chat_avatar_cache_load(self) -> Dict[str, str]:
        cache = getattr(self, "_chat_avatar_cache", None)
        if isinstance(cache, dict):
            return cache
        try:
            raw = self.get_data(self._CHAT_AVATAR_CACHE_KEY)
            cache = dict(raw) if isinstance(raw, dict) else {}
        except Exception:  # noqa: BLE001
            cache = {}
        self._chat_avatar_cache = cache
        return cache

    def _chat_avatar_from_db(self, wxid: str) -> str:
        try:
            safe = str(wxid or "").replace("'", "''")
            sql = ("SELECT COALESCE(NULLIF(reserved1,''), NULLIF(reserved2,''), '') "
                   "FROM img_flag WHERE username='" + safe + "' LIMIT 1")
            resp = self.run_sql_sync(sql, wait=2) or {}
            result = resp.get("result") if isinstance(resp, dict) else None
            rows = (result or {}).get("rows") if isinstance(result, dict) else None
            if rows and isinstance(rows[0], (list, tuple)) and rows[0] and rows[0][0]:
                return str(rows[0][0])
        except Exception:  # noqa: BLE001
            pass
        return ""

    def api_chat_avatar(self, wxid: str = "", wait: int = 8) -> Dict[str, Any]:
        """GET /chat_avatar：先读 img_flag 的 wx.qlogo CDN；为空时让模块读手机本地头像缓存。"""
        target = str(wxid or "").strip()
        if not target.startswith("wxid_") and target != "filehelper":
            return {"success": False, "message": "wxid 不合法", "url": ""}
        cache = self._chat_avatar_cache_load()
        url = str(cache.get(target) or "")
        if url and not self._chat_uploaded_file_exists(url):
            cache.pop(target, None)
            try:
                self._chat_avatar_cache = cache
                self.save_data(self._CHAT_AVATAR_CACHE_KEY, cache)
            except Exception:  # noqa: BLE001
                pass
            url = ""
        if url:
            return {"success": True, "url": self._chat_public_media_url(url), "cached": True}
        url = self._chat_avatar_from_db(target)
        if url:
            cache[target] = url
            try:
                self.save_data(self._CHAT_AVATAR_CACHE_KEY, cache)
            except Exception:  # noqa: BLE001
                pass
            return {"success": True, "url": self._chat_public_media_url(url), "cached": True}
        try:
            wait_sec = max(2, min(int(wait or 8), 20))
        except (TypeError, ValueError):
            wait_sec = 8
        try:
            self._bridge_enqueue(target, target, kind="avatar_get")
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": f"下发头像读取失败：{error!r}", "url": ""}
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            time.sleep(0.2)
            try:
                shared_now = self.get_data(self._CHAT_AVATAR_CACHE_KEY)
                if isinstance(shared_now, dict):
                    self._chat_avatar_cache = shared_now
                    url = str(shared_now.get(target) or "")
                    if url:
                        return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
            except Exception:  # noqa: BLE001
                pass
            cache = self._chat_avatar_cache_load()
            url = str(cache.get(target) or "")
            if url:
                return {"success": True, "url": self._chat_public_media_url(url), "cached": False}
        return {"success": True, "url": "", "pending": True,
                "message": "手机模块暂未返回头像"}

    def api_chat_contact(self, wxid: str = "", room: str = "") -> Dict[str, Any]:
        """GET /chat_contact：真实联系人资料（rcontact）+ 头像（img_flag/本地缓存）。"""
        target = str(wxid or "").strip()
        if not target:
            return {"success": False, "message": "缺少 wxid", "contact": {}}
        info: Dict[str, Any] = {
            "wxid": target, "nickname": "", "remark": "", "alias": "",
            "groupNickname": "", "avatar": "", "source": "", "verifyFlag": 0,
            "domainList": "", "labels": "", "descWordingId": "",
            "email": "", "mobile": "", "uin": "",
        }
        try:
            safe = target.replace("'", "''")
            sql = ("SELECT username, nickname, conRemark, alias, domainList, verifyFlag, "
                   "contactLabelIds, descWordingId, sourceExtInfo FROM rcontact "
                   "WHERE username='" + safe + "' LIMIT 1")
            resp = self.run_sql_sync(sql, wait=2) or {}
            result = resp.get("result") if isinstance(resp, dict) else None
            rows = (result or {}).get("rows") if isinstance(result, dict) else None
            if rows and isinstance(rows[0], (list, tuple)) and rows[0]:
                row = list(rows[0]) + [""] * 9
                info["wxid"] = str(row[0] or target)
                info["nickname"] = str(row[1] or "")
                info["remark"] = str(row[2] or "")
                info["alias"] = str(row[3] or "")
                info["domainList"] = str(row[4] or "")
                try:
                    info["verifyFlag"] = int(str(row[5] or "0"))
                except (TypeError, ValueError):
                    info["verifyFlag"] = 0
                info["labels"] = str(row[6] or "")
                info["descWordingId"] = str(row[7] or "")
                info["source"] = str(row[8] or "")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 查询联系人资料失败：{error!r}")
        try:
            safe = target.replace("'", "''")
            esql = ("SELECT Uin, Email, Mobile FROM contact_ext WHERE username='"
                    + safe + "' LIMIT 1")
            eresp = self.run_sql_sync(esql, wait=2) or {}
            eresult = eresp.get("result") if isinstance(eresp, dict) else None
            erows = (eresult or {}).get("rows") if isinstance(eresult, dict) else None
            if erows and isinstance(erows[0], (list, tuple)):
                erow = list(erows[0]) + [""] * 3
                info["uin"] = str(erow[0] or "")
                info["email"] = str(erow[1] or "")
                info["mobile"] = str(erow[2] or "")
        except Exception:  # noqa: BLE001
            pass
        try:
            room_id = str(room or "").strip()
            if room_id:
                gn = (getattr(self, "_group_nicks", None) or {}).get(f"{room_id}|{target}")
                if gn:
                    info["groupNickname"] = str(gn)
        except Exception:  # noqa: BLE001
            pass
        try:
            arr = self.api_chat_avatar(wxid=target, wait=8)
            info["avatar"] = self._chat_public_media_url(str(arr.get("url") or ""))
        except Exception:  # noqa: BLE001
            pass
        return {"success": True, "contact": info}

    def api_chat_mark_read(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """POST /chat_mark_read：一键已读；talker 为空=所有未读会话（含 @ 提示）。"""
        try:
            data = self._chat_unwrap_payload(payload)
            talker = str(data.get("talker") or data.get("room") or "").strip()
            if talker and not _RE_WECHAT_TALKER.match(talker):
                return self._chat_send_error(f"talker 不合法：{talker[:40]!r}")
            result = self._bridge_enqueue(talker, "", kind="mark_read")
            return {"success": True, "message": "已提交一键已读", **result, "data": result}
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 一键已读失败：{error!r}")
            return {"success": False, "message": f"一键已读失败：{error!r}", "data": {}}

    def api_chat_recall(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """POST /chat_recall：撤回指定 talker 的 msgId（走模块 recall 队列）。"""
        try:
            data = self._chat_unwrap_payload(payload)
            talker = str(data.get("talker") or data.get("room") or "").strip()
            if not talker:
                return self._chat_send_error("talker 不能为空")
            if not _RE_WECHAT_TALKER.match(talker):
                return self._chat_send_error(f"talker 不合法：{talker[:40]!r}")
            msg_id = self._chat_positive_int(data.get("msgId"), data.get("msg_id"))
            if msg_id <= 0:
                return self._chat_send_error("msgId 必须为正整数")
            result = self._bridge_enqueue(talker, "", kind="recall", msg_id=msg_id)
            ok = bool(isinstance(result, dict) and result.get("id"))
            if ok:
                logger.info(f"{self.plugin_name} 控制台撤回：{talker} msgId={msg_id}")
            return {"success": ok, "data": result if isinstance(result, dict) else {},
                    "message": "撤回指令已提交，模块稍后执行（仅本人 2 分钟内消息可撤回）" if ok else "撤回入队失败"}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 控制台撤回失败：{error!r}")
            return self._chat_send_error(f"撤回失败：{error!r}")

    def api_wxbridge_config_get(self) -> Dict[str, Any]:
        try:
            return {"success": True, "data": self._bridge_payload()}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 读微信桥配置失败：{error!r}")
            fallback = dict(_BRIDGE_DEFAULTS)
            fallback.update({"version": 0, "commands": []})
            return {"success": True, "data": fallback}

    def api_wxbridge_resolve_report(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """模块回报「群成员名 → wxid」。"""
        data = payload or {}
        room = str(data.get("room") or "").strip()
        name = str(data.get("name") or "").strip()
        wxid = str(data.get("wxid") or "").strip()
        if not room or not name:
            return {"success": False, "message": "room/name 无效"}
        cache = getattr(self, "_resolve", None)
        if cache is None:
            cache = {}
            self._resolve = cache
        cache[f"{room}#{name}"] = {
            "wxid": wxid,
            "groupName": str(data.get("groupName") or ""),
            "nickname": str(data.get("nickname") or ""),
            "ts": int(time.time()),
        }
        logger.info(f"{self.plugin_name} 成员解析回报 {name} -> {wxid or '未找到'}")
        return {"success": True}

    async def api_wxbridge_resolve_member(self, room: str = "", name: str = "",
                                          wait: int = 10) -> Dict[str, Any]:
        """按群成员昵称查 wxid（走模块，群昵称/微信昵称都能匹配）。"""
        if not room or not name:
            return {"success": False, "message": "缺少 room/name"}
        wxid = self.resolve_member_sync(room, name, wait)
        return {"success": True, "data": {"room": room, "name": name, "wxid": wxid}}

    def resolve_member_sync(self, room: str, name: str, wait: int = 8) -> str:
        """同步等模块把「昵称 → wxid」算出来。"""
        target = str(room or "").strip()
        who = str(name or "").strip()
        if not target or not who:
            return ""
        key = f"{target}#{who}"
        before = int((getattr(self, "_resolve", None) or {}).get(key, {}).get("ts") or 0)
        try:
            self._bridge_enqueue(target, f"{target}#{who}#{int(time.time())}", kind="resolve")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 成员解析下发失败：{error!r}")
            return ""
        deadline = time.monotonic() + max(1, min(int(wait or 8), 20))
        while time.monotonic() < deadline:
            time.sleep(0.4)
            hit = (getattr(self, "_resolve", None) or {}).get(key)
            if hit and int(hit.get("ts") or 0) > before:
                return str(hit.get("wxid") or "")
        return ""

    async def api_wxbridge_stats(self, room: str = "", days: int = 30, top: int = 10,
                                 wait: int = 10) -> Dict[str, Any]:
        """发言统计（谁发言最多）：模块用 SQL 按 content 前缀分组计数，比模型数准。"""
        target = str(room or "").strip()
        if not target:
            return {"success": False, "message": "缺少 room 参数"}
        try:
            d = max(1, min(int(days or 30), 3650))
        except (TypeError, ValueError):
            d = 30
        try:
            n = max(1, min(int(top or 10), 50))
        except (TypeError, ValueError):
            n = 10
        since_ms = int((time.time() - d * 86400) * 1000)
        payload = f"{target}#{since_ms}#0#{n}#{int(time.time())}"
        try:
            self._bridge_enqueue(target, payload, kind="stats")
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": f"下发统计命令失败：{error!r}"}
        try:
            timeout = max(1, min(int(wait or 10), 25))
        except (TypeError, ValueError):
            timeout = 10
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(0.3)
            hit = (getattr(self, "_stats", None) or {}).get(target)
            if hit and int(time.time()) - int(hit.get("ts") or 0) <= 60:
                return {"success": True, "data": hit}
        return {"success": True, "data": {"room": target, "status": "pending", "senders": []}}

    def api_wxbridge_stats_report(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """模块回报发言统计。"""
        data = payload or {}
        target = str(data.get("room") or "").strip()
        senders = data.get("senders")
        if not target or not isinstance(senders, list):
            return {"success": False, "message": "room/senders 无效"}
        cache = getattr(self, "_stats", None)
        if cache is None:
            cache = {}
            self._stats = cache
        self._shared_put("statsCache", target, {
            "room": target,
            "total": int(data.get("total") or 0),
            "senders": senders,
            "count": len(senders),
            "ts": int(time.time()),
        })
        cache[target] = {
            "room": target,
            "total": int(data.get("total") or 0),
            "senders": senders,
            "count": len(senders),
            "ts": int(time.time()),
        }
        logger.info(f"{self.plugin_name} 发言统计回报 room={target} 人数={len(senders)}")
        return {"success": True}

    @staticmethod
    def _shared_data_key(bucket: str, key: str) -> str:
        import hashlib as _h
        digest = _h.sha1((str(bucket) + "|" + str(key)).encode("utf-8")).hexdigest()[:24]
        return f"wxbridge_shared_{bucket}_{digest}"

    def _shared_put(self, bucket: str, key: str, value: Dict[str, Any]) -> None:
        """多 worker 共享：每个缓存单独存插件数据，绝不塞进 wxbridge 热状态。

        以前 historyCache / historyById 会跟着整个 wxbridge 状态一起写库，
        一次 500 条历史会把几十万到数 MB JSON 反复写进 Postgres，
        导致轮询、SQL 回报、历史回执全部被拖到几秒。
        """
        try:
            self.save_data(self._shared_data_key(bucket, key), dict(value or {}))
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 共享缓存写入失败：{error!r}")

    def _shared_get(self, bucket: str, key: str) -> Dict[str, Any]:
        try:
            hit = self.get_data(self._shared_data_key(bucket, key))
            return dict(hit) if isinstance(hit, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def api_wxbridge_media_report(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """模块回报媒体发送结果；失败且给的是链接就补一条文本，别让用户空等。"""
        data = payload or {}
        talker = str(data.get("talker") or "").strip()
        kind = str(data.get("kind") or "").strip().lower()
        ok = bool(data.get("ok"))
        path = str(data.get("path") or "").strip()
        logger.info(f"{self.plugin_name} 媒体回报 kind={kind} ok={ok} talker={talker} "
                    f"path={path[:80]!r}")
        self._note_media_report(str(data.get("id") or ""), ok, kind, talker)
        if talker and not ok and (path.startswith("http://") or path.startswith("https://")):
            try:
                self.enqueue_for_wechat(talker, f"{kind} 没发出去，直链给你：{path}")
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 媒体失败提示发送失败：{error!r}")
        return {"success": True}

    def api_wxbridge_sql_report(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """模块回报 SQL 执行结果。"""
        data = payload or {}
        sql = str(data.get("sql") or "")
        if not sql:
            return {"success": False, "message": "缺少 sql"}
        # 多 worker：结果必须落到共享状态，内存缓存会落到另一个进程
        import hashlib as _h

        key = _h.sha1(sql.encode("utf-8")).hexdigest()
        with self._lock():
            state = self._poll_fresh_state()
            self._bridge = state
            results = state.get("sqlResults") or {}
            results[key] = {"sql": sql, "result": data.get("result") or {},
                            "ts": int(time.time())}
            if len(results) > 8:
                for old_key in list(results)[:-8]:
                    results.pop(old_key, None)
            state["sqlResults"] = results
            self._save_bridge()
        logger.info(f"{self.plugin_name} SQL 回报：{sql[:60]}")
        return {"success": True}

    def api_wxbridge_sql(self, q: str = "", wait: int = 10) -> Dict[str, Any]:
        """只读 SQL：SELECT/WITH 单条语句，最多 200 行。

        同步 def：rest 路由放到线程池执行，避免 run_sql_sync 的 sleep 阻塞事件循环
        （否则同一 worker 的长轮询无法及时把 SQL 命令发给模块，接口永远等到 pending）。
        """
        sql = str(q or "").strip()
        if not sql:
            return {"success": False, "message": "缺少 q（SELECT ...）"}
        res = self.run_sql_sync(sql, wait)
        if not res:
            return {"success": True, "data": {"sql": sql, "status": "pending"}}
        return {"success": True, "data": res}

    def run_sql_sync(self, sql: str, wait: int = 10) -> Dict[str, Any]:
        """同步执行只读 SQL（走模块）。"""
        import base64 as _b64

        text = str(sql or "").strip()
        if not text:
            return {}
        import hashlib as _h

        key = _h.sha1(text.encode("utf-8")).hexdigest()
        before = int(((self._poll_fresh_state().get("sqlResults") or {})
                      .get(key, {}) or {}).get("ts") or 0)
        try:
            payload = "sql#" + _b64.b64encode(text.encode("utf-8")).decode("ascii")
            queued = self._bridge_enqueue("sql", payload, kind="sql") or {}
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} SQL 下发失败：{error!r}")
            return {}
        # 出站去重命中时：同一 SQL 已有结果就直接复用；否则等已经在队列里的那条，
        # 不能因为没再入队就空等到超时（控制台每 3 秒查会话列表时尤其明显）。
        if isinstance(queued, dict) and queued.get("deduped"):
            try:
                cached_hit = (self._poll_fresh_state().get("sqlResults") or {}).get(key)
                if cached_hit:
                    return cached_hit
            except Exception:  # noqa: BLE001
                pass
        deadline = time.monotonic() + max(1, min(int(wait or 10), 25))
        while time.monotonic() < deadline:
            time.sleep(0.3)
            hit = (self._poll_fresh_state().get("sqlResults") or {}).get(key)
            if hit and int(hit.get("ts") or 0) > before:
                return hit
        return {}

    async def api_wxbridge_history(self, room: str = "", limit: int = 200,
                                   offset: int = 0, since: int = 0,
                                   wait: int = 10) -> Dict[str, Any]:
        """读某个会话的聊天记录（模块在微信进程里查 message 表）。"""
        target = str(room or "").strip()
        if not target:
            return {"success": False, "message": "缺少 room 参数（如 123@chatroom 或 wxid_xxx）"}
        try:
            lim = max(1, min(int(limit or 200), 2000))
            off = max(0, int(offset or 0))
            since_ms = max(0, int(since or 0))
        except (TypeError, ValueError):
            lim, off, since_ms = 200, 0, 0
        msgs = self.fetch_history_sync(target, lim, wait=int(wait or 10),
                                       offset=off, since_ms=since_ms)
        return {"success": True,
                "data": {"room": target, "messages": msgs or [],
                         "count": len(msgs or []), "ts": int(time.time())}}

    def api_wxbridge_history_report(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """模块回报聊天记录。"""
        data = payload or {}
        target = str(data.get("room") or "").strip()
        messages = data.get("messages")
        if not target or not isinstance(messages, list):
            return {"success": False, "message": "room/messages 无效"}
        cache = getattr(self, "_history", None)
        if cache is None:
            cache = {}
            self._history = cache
        rid = str(data.get("id") or "").strip()
        record = {
            "room": target,
            "messages": messages,
            "count": len(messages),
            "ts": int(time.time()),
            "id": rid,
            "limit": data.get("limit"),
            "offset": data.get("offset"),
            "since": data.get("since"),
            "until": data.get("until"),
        }
        self._shared_put("historyCache", target, record)
        if rid:
            self._shared_put("historyById", rid, record)
            by_id = getattr(self, "_history_by_id", None)
            if not isinstance(by_id, dict):
                by_id = {}
                self._history_by_id = by_id
            by_id[rid] = record
            if len(by_id) > 30:
                for old in list(by_id)[:-30]:
                    by_id.pop(old, None)
        cache[target] = record
        logger.info(f"{self.plugin_name} 聊天记录回报 room={target} 条数={len(messages)}")
        return {"success": True}

    async def api_wxbridge_roomnames(self, room: str = "", wait: int = 6) -> Dict[str, Any]:
        """查一个群的成员群昵称。

        模块在微信进程里读 chatroom.memberlist，再用 w41.a2.f 逐个解析显示名，
        结果 POST 回 /wxbridge/roomnames_report。这里先看缓存（5 分钟内有效），
        没有就下发一条 kind=roomnames 的命令并等 ``wait`` 秒。
        """
        target = str(room or "").strip()
        if not target:
            return {"success": False, "message": "缺少 room 参数（如 123@chatroom）"}
        cache = getattr(self, "_roomnames", None) or {}
        hit = cache.get(target)
        if hit and int(time.time()) - int(hit.get("ts") or 0) < 300:
            return {"success": True, "data": hit}
        try:
            # 带时间戳：出站去重按 (talker, content) 判定，同一群连续查询会被吞掉
            self._bridge_enqueue(target, f"{target}#{int(time.time())}", kind="roomnames")
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": f"下发查询失败：{error!r}"}
        try:
            timeout = max(1, min(int(wait or 6), 20))
        except (TypeError, ValueError):
            timeout = 6
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(0.3)
            hit = (getattr(self, "_roomnames", None) or {}).get(target)
            if hit and int(time.time()) - int(hit.get("ts") or 0) <= 60:
                return {"success": True, "data": hit}
        return {"success": True,
                "data": {"room": target, "status": "pending", "names": {}}}

    def api_wxbridge_roomnames_report(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """模块回报某个群的成员群昵称。"""
        data = payload or {}
        target = str(data.get("room") or "").strip()
        names = data.get("names")
        if not target or not isinstance(names, dict):
            return {"success": False, "message": "room/names 无效"}
        cache = getattr(self, "_roomnames", None)
        if cache is None:
            cache = {}
            self._roomnames = cache
        self._shared_put("namesCache", target, {
            "room": target,
            "roomName": str(data.get("roomName") or ""),
            "memberCount": int(data.get("memberCount") or 0),
            "names": {str(k): str(v) for k, v in names.items()},
            "count": len(names),
            "ts": int(time.time()),
        })
        cache[target] = {
            "room": target,
            "roomName": str(data.get("roomName") or ""),
            "memberCount": int(data.get("memberCount") or 0),
            "names": {str(k): str(v) for k, v in names.items()},
            "count": len(names),
            "ts": int(time.time()),
        }
        logger.info(f"{self.plugin_name} 群昵称回报 room={target} 拿到名字={len(names)} "
                    f"群人数={data.get('memberCount') or '?'}")
        return {"success": True}

    def api_wxbridge_voice_get(self, key: str = "", token: str = ""):
        """给手机模块下载转码后的语音（SILK/AMR）。鉴权由插件框架的 apikey 负责。"""
        try:
            from fastapi.responses import FileResponse

            files = getattr(self, "_voice_files", None) or {}
            item = files.get(str(key or token or ""))
            path = str((item or {}).get("path") or "") if isinstance(item, dict) else ""
            if not path or not os.path.isfile(path):
                from fastapi import HTTPException
                raise HTTPException(status_code=404, detail="voice not found")
            logger.info(f"{self.plugin_name} 语音下载：{os.path.basename(path)} "
                        f"({os.path.getsize(path)}B)")
            return FileResponse(path, media_type="application/octet-stream",
                                headers={"Cache-Control": "no-store"})
        except Exception as error:  # noqa: BLE001
            if error.__class__.__name__ == "HTTPException":
                raise
            logger.warning(f"{self.plugin_name} 语音下载失败：{error!r}")
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="voice not found")

    async def api_wxbridge_poll(self, request: Request, since: int = 0,
                                wait: int = _POLL_WAIT_DEFAULT,
                                ack: str = "", cfg: int = -1) -> Dict[str, Any]:
        """
        长轮询：有变更立刻返回，没变更最多 hold ``wait`` 秒。

        用它替代 SSE —— 普通 GET 语义，BaseHTTPMiddleware / 反代 / 多 worker 都不会把帧吃掉；
        ``since`` 是上次拿到的 version（幂等游标），``ack`` 是上一轮发送成功的 command id
        （逗号分隔，重复传无副作用）。返回体与 ``/wxbridge/config`` 完全一致。
        """
        try:
            b = str(request.base_url).rstrip("/")
            if b:
                if b != getattr(self, "_bridge_public_base", ""):
                    self._bridge_public_base = b
                    try:
                        self.save_data("bridge_public_base", b)
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001
            pass
        try:
            self._poll_count = int(getattr(self, "_poll_count", 0)) + 1
            self._poll_last_at = int(time.time())
            cursor = max(0, int(since or 0))
            self._poll_last_since = cursor
            if ack:
                self._bridge_ack_ids(str(ack)[:_ACK_MAX_LEN])
            try:
                timeout = float(wait)
            except (TypeError, ValueError):
                timeout = float(_POLL_WAIT_DEFAULT)
            deadline = time.monotonic() + max(1.0, min(timeout, float(_POLL_WAIT_MAX)))
            next_disk = 0.0
            while True:
                # 手机切网/杀进程后别继续占着协程干等
                if await request.is_disconnected():
                    logger.debug(f"{self.plugin_name} 长轮询客户端已断开，提前返回")
                    return {"success": True, "data": self._bridge_payload()}
                now = time.monotonic()
                if now >= next_disk:
                    next_disk = now + _POLL_DISK_EVERY
                    # 从存储重读：别的 worker / 别的进程入队也能被本 worker 看见
                    fresh = self._poll_fresh_state()
                    fresh_cfg = int(fresh.get("configVersion") or 0)
                    cfg_missing = int(cfg or -1) != fresh_cfg
                    if int(fresh.get("version") or 0) > cursor or cfg_missing:
                        return {"success": True,
                                "data": self._bridge_payload(fresh, include_config=cfg_missing)}
                if now >= deadline:
                    fresh = self._poll_fresh_state()
                    return {"success": True,
                            "data": self._bridge_payload(
                                fresh,
                                include_config=int(cfg or -1) != int(fresh.get("configVersion") or 0),
                            )}
                await asyncio.sleep(_POLL_TICK)
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 长轮询失败：{error!r}")
            # 带上 data：模块只认 data，缺了会把整个 root 当快照
            return {"success": False, "message": str(error),
                    "data": self._bridge_payload()}

    def api_wxbridge_report(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """WxBridge 回报发送结果；对应 id 从队列里清掉。"""
        try:
            data = payload or {}
            state = self._poll_fresh_state()
            self._bridge = state
            done_ids = set()
            sent_msgs = []
            for key in ("sent", "failed"):
                for item in data.get(key) or []:
                    if isinstance(item, dict) and item.get("id"):
                        done_ids.add(str(item["id"]))
                        if item.get("msgId"):
                            sent_msgs.append({
                                "cmdId": item.get("id"),
                                "msgId": item.get("msgId"),
                                "talker": item.get("talker", ""),
                                "content": str(item.get("content") or "")[:80],
                                "ts": int(item.get("ts") or time.time()),
                            })
            self._bridge_ack_ids(done_ids)
            if sent_msgs:
                state["selfMsgs"] = (sent_msgs + list(state.get("selfMsgs") or []))[:30]
            stats = data.get("stats")
            if isinstance(stats, dict):
                state["stats"] = {**state.get("stats", {}), **stats}
                if "aiFirst" in stats:
                    state["aiFirst"] = bool(stats["aiFirst"])
                # groupAtOnly 是插件单方面压制的（恒 false），不回写设备上报的值
                state["groupAtOnly"] = False
            self._save_bridge()
            return {"success": True, "data": {
                "removed": len(done_ids),
                "pending": len(state.get("cmds") or []),
                "version": int(state.get("version") or 0),
            }}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 回报处理失败：{error!r}")
            return {"success": True, "data": {}}

    def api_wxbridge_sessions(self) -> Dict[str, Any]:
        return {"success": True, "data": {
            "globalEpoch": 0,
            "sessions": [
                {"talker": k, "epoch": self._talker_epoch(k)}
                for k in list(self._session_epochs)[-50:]
            ],
        }}

    def api_wxbridge_session_new(self) -> Dict[str, Any]:
        return {"success": True, "data": self.start_new_conversation()}

    def api_wxbridge_session_reset(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        data = dict(payload or {})
        data = data.get("data") if isinstance(data.get("data"), dict) else data
        talker = str(data.get("talker") or "").strip()
        all_talkers = bool(data.get("all"))
        if not talker and not all_talkers:
            return {"success": False, "message": "需要 talker 或 all=true", "data": {}}
        return {"success": True, "data": self.reset_session(talker, all_talkers)}

    def api_wxbridge_fixed(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        data = dict(payload or {})
        data = data.get("data") if isinstance(data.get("data"), dict) else data
        rules = data.get("rules") if data else None
        if rules is None:
            return {"success": True, "data": {
                "rules": self._fixed_replies_raw,
                "count": len(self._fixed_rules),
            }}
        count = self.save_fixed_replies(str(rules))
        return {"success": True, "data": {"count": count, "rules": self._fixed_replies_raw}}

    def api_wxbridge_status(self) -> Dict[str, Any]:
        try:
            return {"success": True, "data": self._bridge_status()}
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": str(error), "data": {}}

    def api_wxbridge_recall(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        data = dict(payload or {})
        data = data.get("data") if isinstance(data.get("data"), dict) else data
        talker = str(data.get("talker") or "").strip()
        if not talker:
            return {"success": False, "message": "talker 不能为空", "data": {}}
        try:
            msg_id = int(data.get("msgId") or data.get("msg_id") or 0)
        except (TypeError, ValueError):
            msg_id = 0
        result = self._bridge_enqueue(talker, "", kind="recall", msg_id=msg_id)
        return {"success": bool(result.get("id")), "data": result}

    def api_wxbridge_send(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        try:
            data = dict(payload or {})
            data = data.get("data") if isinstance(data.get("data"), dict) else data
            talker = str(data.get("talker") or "").strip()
            content = str(data.get("content") or "").strip()
            image = str(data.get("image") or data.get("image_url") or "").strip()
            if not talker or (not content and not image):
                return {"success": False,
                        "message": "talker 必须有，content 和 image 至少给一个", "data": {}}
            if not _RE_WECHAT_TALKER.match(talker):
                return {"success": False, "message": f"talker 不合法：{talker[:40]!r}", "data": {}}
            queued = None
            kind = str(data.get("kind") or "").strip().lower()
            if kind == "voice":
                queued = self._bridge_enqueue(talker, image or content, kind="voice")
                logger.info(f"{self.plugin_name} 主动发语音：{talker} <- "
                            f"{(image or content)[:120]!r}")
                return {"success": True, "data": queued or {}}
            if kind == "video":
                queued = self._bridge_enqueue(talker, image or content, kind="video")
                logger.info(f"{self.plugin_name} 主动发视频：{talker} <- "
                            f"{(image or content)[:120]!r}")
                return {"success": True, "data": queued or {}}
            if kind in ("file", "filevoice"):
                queued = self._bridge_enqueue(talker, content, kind=kind)
                logger.info(f"{self.plugin_name} 主动发文件({kind})：{talker} <- "
                            f"xml {len(content)}B")
                return {"success": True, "data": queued or {}}
            if image or kind == "image":
                _img = image or content
                queued = self._bridge_enqueue(talker, "", kind="image", image=_img)
                logger.info(f"{self.plugin_name} 主动发图：{talker} <- {_img[:80]!r}")
                if not image:
                    return {"success": True, "data": queued or {}}
            if content:
                queued = self._bridge_enqueue(talker, content)
                logger.info(f"{self.plugin_name} 主动发微信：{talker} -> {content[:40]!r}")
            return {"success": True, "data": queued or {}}
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": str(error), "data": {}}

    def api_wxbridge_reload(self) -> Dict[str, Any]:
        try:
            version = self._bump_bridge("手动触发重载")
            return {"success": True, "data": {"version": version}}
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": str(error), "data": {}}

    async def api_wxbridge_share_test(self, url: str = "", text: str = "") -> Dict[str, Any]:
        """
        分享解析自检：只调接口、只回解析结果，**不入队也不发微信**。

        ``/wxbridge/share_test?url=https://www.bilibili.com/video/BV1GJ411x7h7``
        也可以直接给整段口令：``?text=<把微信里那条消息整段贴进来>``
        """
        raw = str(text or "").strip() or str(url or "").strip()
        if not raw:
            return {"success": False, "message": "缺少 url 或 text"}
        links = _share_links_of(raw)
        if not links:
            return {"success": False,
                    "message": "没识别出可解析的链接（要抖音/B站/快手分享链接，或 aweme 播放地址）"}
        target, platform = links[0]
        try:
            if platform == "direct":
                info: Dict[str, Any] = {"ok": True, "play": target, "title": "", "cover": ""}
            else:
                info = self._share_parse_api(target, platform)
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": f"解析异常：{error!r}"}
        logger.info(f"SHARE695 自检 platform={platform} url={target[:90]} => {info}")
        return {"success": bool(info.get("ok")), "data": dict(info, platform=platform,
                                                              url=target)}

    def api_wxbridge_debug(self) -> Dict[str, Any]:
        """
        诊断：宿主 `get_running_modules("message_parser")` 到底返回了哪些模块。

        这是我们和宿主之间唯一说不清的地方 —— 模块在 `_running_modules` 里，
        但 `run_module` 有没有真的遍历到它，只有问宿主本人才知道。
        """
        out: Dict[str, Any] = {}
        try:
            from app.chain import ChainBase

            manager = ChainBase().modulemanager
            out["managerId"] = id(manager)
            out["registered"] = list(getattr(manager, "_modules", {}) or {})[:20]
            running = getattr(manager, "_running_modules", {}) or {}
            out["runningCount"] = len(running)
            out["ourInRunning"] = "WxBridgeModule" in running

            # spec 与 runtime 的结构 —— 决定能不能合法登记进去
            try:
                specs = getattr(manager, "_specs", ()) or ()
                out["specCount"] = len(specs)
                if specs:
                    sample = specs[0]
                    out["specType"] = type(sample).__name__
                    out["specAttrs"] = {
                        name: type(getattr(sample, name, None)).__name__
                        for name in dir(sample)
                        if not name.startswith("_")
                    }
                    out["specId"] = str(getattr(sample, "id", "?"))
                runtime = getattr(manager, "_runtime", None)
                out["runtimeType"] = type(runtime).__name__ if runtime else "None"
                out["runtimeMethods"] = [
                    name for name in dir(runtime)
                    if not name.startswith("_") and callable(getattr(runtime, name, None))
                ] if runtime else []
            except Exception as spec_error:  # noqa: BLE001
                out["specAttrs"] = f"ERROR {spec_error!r}"

            # _running_snapshot 才是真正的遍历源
            try:
                import inspect

                out["snapshotSource"] = inspect.getsource(manager._running_snapshot)[:1200]
                snapshot = manager._running_snapshot()
                names = [type(m).__name__ for m in (snapshot or [])]
                out["snapshotNames"] = names[:30]
                out["snapshotHasUs"] = "WxBridgeModule" in names
            except Exception as snap_error:  # noqa: BLE001
                out["snapshotSource"] = f"ERROR {snap_error!r}"

            # ObjectUtils.check_method 到底卡什么
            try:
                import inspect

                from app.utils.object import ObjectUtils

                out["checkMethodSource"] = inspect.getsource(ObjectUtils.check_method)[:800]
                ours = getattr(self._module, "message_parser", None)
                out["checkOurMethod"] = ObjectUtils.check_method(ours) if ours else "no-method"
            except Exception as check_error:  # noqa: BLE001
                out["checkMethodSource"] = f"ERROR {check_error!r}"

            # manager 内部到底按什么索引 —— 把属性名和类型全打出来
            try:
                attrs = {}
                for key, value in vars(manager).items():
                    if isinstance(value, dict):
                        attrs[key] = f"dict({len(value)}): {list(value)[:8]}"
                    elif isinstance(value, (list, set, tuple)):
                        attrs[key] = f"{type(value).__name__}({len(value)})"
                    else:
                        attrs[key] = type(value).__name__
                out["managerAttrs"] = attrs
            except Exception as attrs_error:  # noqa: BLE001
                out["managerAttrs"] = f"ERROR {attrs_error!r}"

            # get_running_modules 的签名（看它要什么参数）
            try:
                import inspect

                out["grmSignature"] = str(inspect.signature(manager.get_running_modules))
                out["grmSource"] = inspect.getsource(manager.get_running_modules)[:1500]
            except Exception as src_error:  # noqa: BLE001
                out["grmSource"] = f"ERROR {src_error!r}"

            for method in ("message_parser", "post_message",
                           "post_medias_message", "register_commands"):
                try:
                    mods = manager.get_running_modules(method)
                    out[method] = [type(m).__name__ for m in (mods or [])]
                except Exception as error:  # noqa: BLE001
                    out[method] = f"ERROR {type(error).__name__}: {error}"
        except Exception as error:  # noqa: BLE001
            out["error"] = f"{type(error).__name__}: {error}"
        return {"success": True, "data": out}

    def api_wxbridge_ai(self, talker: str = "") -> Dict[str, Any]:
        """查某会话的 AI 上下文轮数（排查「每次都是新开对话」）。"""
        try:
            target = str(talker or "").strip()
            if not target:
                return {"success": False, "message": "需要 talker 参数", "data": {}}
            history = self._ai_messages(target)
            return {"success": True, "data": {
                "talker": target,
                "rounds": len(history) // 2,
                "limit": self._ai_history,
                "messages": history[-8:],
            }}
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": str(error), "data": {}}

    # ------------------------------------------------------------------ 配置页

    @staticmethod
    def _as_bool(value: Any, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on", "启用", "是"):
            return True
        if text in ("0", "false", "no", "off", "禁用", "否"):
            return False
        return default

    @staticmethod
    def _as_float(value: Any, default: float = 0.0) -> float:
        """配置里的数字既可能是 float、也可能是字符串；转不出来就用默认值。"""
        try:
            text = str(value).strip()
            if not text:
                return default
            return float(text)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _as_types(value: Any) -> List[str]:
        """把「通知类型」配置归一成字符串列表（VSelect 存 list，手改配置可能是逗号串）。"""
        if value is None:
            return []
        if isinstance(value, str):
            raw = value.replace("，", ",").split(",")
        elif isinstance(value, (list, tuple, set)):
            raw = list(value)
        else:
            return []
        out: List[str] = []
        for item in raw:
            text = str(item if item is not None else "").strip()
            if text and text not in out:
                out.append(text)
        return out

    @staticmethod
    def _notify_type_options() -> List[Dict[str, str]]:
        """
        配置页「通知类型」下拉的选项，照 iyuumsg 的做法由宿主枚举生成。

        value 存枚举 *名字*（Download / Organize / …），title 是中文值（资源下载 / 整理入库 / …）。
        宿主枚举拿不到时退回内置成员表，页面照样能开。
        """
        enum = _notify_type_enum()
        options: List[Dict[str, str]] = []
        if enum is not None:
            for item in enum:
                name = str(getattr(item, "name", "") or "")
                if not name:
                    continue
                cn_title = _NOTIFY_TYPE_TITLES.get(name, str(getattr(item, "value", name) or name))
                options.append({"title": cn_title, "value": name})
        if not options:
            options = [
                {"title": _NOTIFY_TYPE_TITLES.get(name, name), "value": name}
                for name in _NOTIFY_TYPE_FALLBACK
            ]
        return options

    def _default_config(self) -> Dict[str, Any]:
        return {
            "enabled": False,
            "ai_first": True,
            "ai_timeout": 90,
            "ai_idle_timeout": 20,
            "ai_first_byte_timeout": 150,
            "ai_session_max_turns": 20,
            "ai_channel": "openai",
            "ai_web_user": "",
            "ai_web_password": "",
            "ai_agent_identity": "",
            "ai_agent_identity_mode": "prefix",
            "ai_history": 6,
            "ai_shared_session": False,
            "new_conversation": False,
            "ai_log_payload": False,
            "group_cooldown": 8,
            "fixed_replies": "",
            "fixed_voice_replies": "",
            "file_receipt_reply": True,
            "progress_on_tool": True,
            "progress_recall": True,
            "progress_tool_to_wechat": True,
            "progress_tool_gap": 8,
            "ai_refusal_retry": True,
            "ai_refusal_retry_mode": "two_stage",
            "bridge_channel": "poll",
            "bridge_poll_wait": 5,
            "bridge_img_wait_ms": 5000,
            "bridge_img_gap_ms": 1000,
            "bridge_forward_all": True,
            "bridge_drop_self": True,
            "bridge_verbose": False,
            "bridge_video_wait_sec": 300,
            "bridge_video_raw": False,
            "bridge_video_x2": 0,
            "bridge_video_max_mb": 100,
            "bridge_sync_interval": 60,
            "bridge_sync_url": "",
            "bridge_selftest_talker": "",
            "bridge_selftest_cmd": "",
            "bridge_text_only": True,
            "bridge_ignore_self": True,
            "bridge_base": "",
            "notify_strip_link": True,
            "notify_images": True,
            "ai_token": "",
            "ai_prompt_system": _AI_SYSTEM_PROMPT,
            "ai_prompt_tools": _AI_TOOL_PROMPT,
            "ai_prompt_internal": self._INTERNAL_PROMPT,
            "ai_prompt_sql_agent": self._SQL_AGENT_PROMPT,
            "ai_prompt_refusal_retry": _REFUSAL_RETRY_HINT,
            "ai_prompt_failed_reply": _AI_FAILED_REPLY,
            "ai_prompt_force_final": _PROMPT_FORCE_FINAL,
            "ai_prompt_subscribe_retry": _PROMPT_SUBSCRIBE_RETRY,
            "ai_prompt_quote_file": _PROMPT_QUOTE_FILE,
            "ai_prompt_quote_receipt": _PROMPT_QUOTE_RECEIPT,
            "ai_prompt_quote_msg": _PROMPT_QUOTE_MSG,
            "ai_prompt_at_mention": _PROMPT_AT_MENTION,
            "ai_prompt_member_short": _PROMPT_MEMBER_SHORT,
            "ai_prompt_member_chunk": _PROMPT_MEMBER_CHUNK,
            "ai_prompt_member_chunk_split": _PROMPT_MEMBER_CHUNK_SPLIT,
            "ai_prompt_member_final": _PROMPT_MEMBER_FINAL,
            "ai_prompt_week_chunk": _PROMPT_WEEK_CHUNK,
            "ai_prompt_week_final": _PROMPT_WEEK_FINAL,
            "ai_prompt_period_chunk": _PROMPT_PERIOD_CHUNK,
            "ai_prompt_period_final": _PROMPT_PERIOD_FINAL,
            "notify_enabled": False,
            "ai_server_session": True,
            "notify_talker": "filehelper",
            "notify_talker_exclude": False,
            "notify_types": [],
            "admin_ai_channel": "",
            "admin_notify_enabled": False,
            "admin_notify_types": [],
            "ingress_skip": list(_INGRESS_DEFAULT),
            "mirror_guard": True,
            "order_guard": True,
            "drop_stale_answer": False,
            "ai_fail_silent": False,
            "auto_session_reset": True,
            "suppress_ai_action_result": True,
            "notice_dedupe_seconds": 30,
            "admin_talkers": "",
            "admin_talkers_exclude": False,
            "ignore_wxids": "",
            "ignore_wxids_exclude": False,
            "member_ai": True,
            "member_blocked_commands": "",
            "admin_block_reply": "这个操作需要管理员在 MoviePilot 网页端执行。",
            "admin_block_reply_enabled": True,
            "turn_lock_wait": 180,
            "bridge_enabled": True,
            "bridge_auto_reply": True,
            "bridge_whitelist": "",
            "bridge_whitelist_exclude": False,
            "emby_enabled": True,
            "emby_template_user_id": "",
            "emby_password_len": _EMBY_PW_DEFAULT,
            "emby_max_users": 0,
            "emby_rotate_minutes": 5,
            "emby_group_allow": True,
            "emby_login_url": "",
            "qqfarm_enabled": False,
            "qqfarm_url": "http://192.168.10.2:3007",
            "qqfarm_admin_username": "",
            "qqfarm_admin_password": "",
            "qqfarm_group": "",
            "qqfarm_group_exclude": False,
            "douyu_enabled": False,
            "douyu_url": "http://192.168.10.2:51417",
            "douyu_integration_token": "",
            "douyu_command_targets": "",
            "douyu_command_targets_exclude": False,
            "leishen_enabled": False,
            "leishen_url": "http://192.168.10.2:19089",
            "leishen_integration_token": "",
            "leishen_command_targets": "",
            "leishen_command_targets_exclude": False,
            "share_parse": True,
            "share_parse_cover": False,
            "share_quote": True,
            "share_parse_groups": "",
            "share_parse_groups_exclude": False,
        }


    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        """MoviePilot V3 Vue 组件配置页（参考 Apple HIG 设计语言）。"""
        return "vue", "dist/assets"

    def get_form(self):
        """Vue 模式下返回 None + 初始配置数据。"""
        return None, self._default_config()

    async def api_ui_get_config(self) -> Dict[str, Any]:
        """Vue 配置页读取当前配置（默认值 + 已保存值）。"""
        try:
            defaults = self._default_config()
            cfg = dict(defaults)
            cfg.update(self._plugin_config or {})
            return cfg
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 读取配置失败：{error!r}")
            return {}

    async def api_ui_save_config(self, request: Request) -> Dict[str, Any]:
        """Vue 配置页保存配置并重载插件。"""
        try:
            data = await request.json()
        except Exception as error:  # noqa: BLE001
            return {"code": 1, "msg": f"无效 JSON：{error!r}"}
        if not isinstance(data, dict):
            return {"code": 1, "msg": "配置格式无效"}
        try:
            defaults = self._default_config()
            merged = dict(defaults)
            for k, v in data.items():
                if k in defaults:
                    merged[k] = v
            ok = True
            if hasattr(self, "update_config"):
                ok = self.update_config(merged)
            self._plugin_config = dict(merged)
            try:
                self.init_plugin(config=merged)
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} Vue 保存后 init_plugin 警告：{error!r}")
            logger.info(f"{self.plugin_name} Vue 配置页保存配置：keys={len(merged)} ok={ok}")
            return {"code": 0 if ok is not False else 1,
                    "msg": "保存成功" if ok is not False else "保存失败", "success": ok is not False}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} Vue 保存配置失败：{error!r}")
            return {"code": 1, "msg": f"保存失败：{error!r}"}

    async def api_ui_fixed_qa(self) -> Dict[str, Any]:
        """Vue 配置页：展示全部固定问答（文字 fixed_replies / 语音 fixed_voice_replies + 内置确定性回复）。"""
        try:
            raw_rules = self._fixed_replies_raw or (self._plugin_config or {}).get("fixed_replies") or ""
            if isinstance(raw_rules, (list, tuple)):
                raw_rules = "\n".join(str(item) for item in raw_rules if str(item).strip())
            custom = []
            for keyword, regex, reply in self._parse_fixed_rules(raw_rules):
                custom.append({
                    "type": "regex" if regex is not None else "contains",
                    "keyword": (regex if regex is not None else keyword),
                    "reply": reply,
                })
            raw_voice = getattr(self, "_fixed_voice_replies_raw", "") \
                or (self._plugin_config or {}).get("fixed_voice_replies") or ""
            if isinstance(raw_voice, (list, tuple)):
                raw_voice = "\n".join(str(item) for item in raw_voice if str(item).strip())
            voice_custom = []
            for keyword, regex, reply in self._parse_fixed_rules(raw_voice):
                voice_custom.append({
                    "type": "regex" if regex is not None else "contains",
                    "keyword": (regex if regex is not None else keyword),
                    "reply": reply,
                })
            builtin = [
                {"name": "忽略发送者", "trigger": "/忽略 昵称或wxid\n/取消忽略 昵称或wxid|全部\n/忽略列表",
                 "reply": "“已加入忽略名单：昵称（wxid）…” / “已移出忽略名单：…” / 当前忽略名单（wxid + 昵称）；修改仅管理员可用。"},
                {"name": "单会话记忆命令", "trigger": "/清空记忆 /清除记忆 /重置记忆 /忘记上下文 /清空上下文 /清除上下文 /重置上下文 /新对话",
                 "reply": "🧠 本会话记忆已清空（新会话 rN），接着聊就行。"},
                {"name": "清空所有记忆（管理员）", "trigger": "/清空所有记忆 /清除所有记忆 /清空全部记忆 /清除全部记忆 /清空所有对话 /清除所有对话",
                 "reply": "已清空所有会话记忆（MP 会话 + 插件缓存），下一条开始是全新对话。"},
                {"name": "Emby 账号命令", "trigger": "/注册 用户名 /重置密码 [用户名] /重置 /绑定 /解绑 /我的账号 /我的帐号 /用户列表 /菜单 /帮助 /?（需开启 emby_enabled）",
                 "reply": "按绑定状态、管理员权限和 Emby 配置动态回复（注册/密码/绑定/解绑结果或命令菜单）。"},
                {"name": "QQ 农场命令", "trigger": "/农场登录 /农场状态 /农场信息 账号ID /农场删除 账号ID（需开启 qqfarm_enabled 且只配置群生效；删除仅管理员）",
                 "reply": "扫码提交农场账号、列出账号运行/登录状态、查询单账号完整信息、管理员删除本地农场账号；登录失效时在配置群提示“XX账号登录失效”。"},
                {"name": "管理员拦截 / 成员禁用", "trigger": "非管理员触发管理类意图，或命中 member_blocked_commands 正则",
                 "reply": "配置的 admin_block_reply，默认：这个操作需要管理员在 MoviePilot 网页端执行。"},
                {"name": "失败 / 答不上来", "trigger": "AI 超时、空回复或工具轮次耗尽",
                 "reply": "ai_prompt_failed_reply（默认：AI 这次没答上来（超时或服务繁忙）。\n换个说法再试一次；要直接查片就用「搜索 片名」）。"},
                {"name": "自定义固定回复", "trigger": "fixed_replies：一行一条「关键词 => 回复」或「re:正则 => 回复」；群里需 @ 或引用",
                 "reply": "命中后立即返回配置的回复，不进 AI；关键词为包含匹配（忽略大小写），同长度按具体规则优先。"},
                {"name": "关键词语音自动回复", "trigger": "fixed_voice_replies：一行一条「关键词 => 语音本地路径或URL」或「re:正则 => 语音路径或URL」（也支持 || 分隔）；群里需 @ 或引用",
                 "reply": "文字 fixed_replies 未命中时才匹配语音规则；命中后在后台下载/转码语音并发送，不进 AI。关键词为包含匹配（忽略大小写），同长度按具体规则优先。"},
            ]
            return {"custom": custom, "voice_custom": voice_custom, "builtin": builtin}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 读取固定问答失败：{error!r}")
            return {"custom": [], "voice_custom": [], "builtin": []}

    @staticmethod
    def _ui_parse_ignore_raw(raw: Any) -> List[str]:
        if isinstance(raw, (list, tuple, set)):
            items = [str(x) for x in raw]
        else:
            items = re.split(r"[\s,，;；]+", str(raw or ""))
        out: List[str] = []
        for x in items:
            x = str(x or "").strip()
            if x and (x.lower().startswith("wxid_") or x == "filehelper") and x not in out:
                out.append(x)
        return out

    async def api_ui_ignore_list(self) -> Dict[str, Any]:
        """Vue 配置页：列出已忽略发送者（配置项 + 运行时数据）。"""
        try:
            cfg_set = set(self._ui_parse_ignore_raw((self._plugin_config or {}).get("ignore_wxids")))
            saved_set = set(self._ui_parse_ignore_raw(self.get_data("ignore_wxids")))
            names = getattr(self, "_ignore_names", {}) or {}
            all_ids = sorted(set(getattr(self, "_ignore_wxids", set()) or set()) | cfg_set | saved_set)
            items = []
            for wxid in all_ids:
                src = []
                if wxid in cfg_set:
                    src.append("配置项")
                if wxid in saved_set:
                    src.append("命令")
                if wxid not in cfg_set and wxid not in saved_set:
                    src.append("当前生效")
                item = {
                    "wxid": wxid,
                    "name": str(names.get(wxid) or ""),
                    "source": " + ".join(src),
                }
                items.append(item)
            return {"items": items, "total": len(items)}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 读取忽略名单失败：{error!r}")
            return {"items": [], "total": 0, "error": str(error)}

    async def api_ui_ignore_remove(self, request: Request) -> Dict[str, Any]:
        """Vue 配置页：从配置项与运行时忽略名单同时移除一个 wxid。"""
        try:
            data = await request.json()
        except Exception as error:  # noqa: BLE001
            return {"code": 1, "success": False, "msg": f"无效 JSON：{error!r}"}
        if not isinstance(data, dict):
            return {"code": 1, "success": False, "msg": "参数格式无效"}
        wxid = str(data.get("wxid") or "").strip()
        if not wxid:
            return {"code": 1, "success": False, "msg": "缺少 wxid"}
        try:
            # 1) 内存运行时名单
            runtime = set(getattr(self, "_ignore_wxids", set()) or set())
            runtime.discard(wxid)
            self._ignore_wxids = runtime
            names = dict(getattr(self, "_ignore_names", {}) or {})
            names.pop(wxid, None)
            self._ignore_names = names
            # 2) 群命令保存的数据
            saved = [x for x in self._ui_parse_ignore_raw(self.get_data("ignore_wxids")) if x != wxid]
            self.save_data("ignore_wxids", saved)
            self.save_data("ignore_names", names)
            # 3) 配置项 ignore_wxids（保留其他 wxid）
            defaults = self._default_config()
            merged = dict(defaults)
            merged.update(self._plugin_config or {})
            remaining = [x for x in self._ui_parse_ignore_raw(merged.get("ignore_wxids")) if x != wxid]
            merged["ignore_wxids"] = ", ".join(remaining)
            ok = True
            if hasattr(self, "update_config"):
                ok = self.update_config(merged)
            self._plugin_config = dict(merged)
            try:
                self.init_plugin(config=merged)
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 移除忽略发送者后 init_plugin 警告：{error!r}")
            logger.info(f"{self.plugin_name} Vue 配置页移除忽略发送者：{wxid} ok={ok}")
            return {"code": 0 if ok is not False else 1, "success": ok is not False,
                    "msg": "已移除忽略发送者" if ok is not False else "配置保存失败"}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 移除忽略发送者失败：{error!r}")
            return {"code": 1, "success": False, "msg": f"移除失败：{error!r}"}

    def get_page(self) -> List[dict]:
        """状态页：模块有没有真的在跑，一眼可见。"""
        try:
            status = self._bridge_status()
        except Exception as error:  # noqa: BLE001
            return [{"component": "VAlert", "props": {"type": "error", "text": str(error)}}]
        # 只用最朴素的 VRow + VCol + VAlert：
        # 之前用 VTable + 原生 tr/td，MoviePilot 的前端组件不认这种结构，
        # Vue 渲染抛异常会把整页搞成空白。
        lines = [
            f"插件：{'启用' if self._enabled else '停用'}（v{self.plugin_version}）",
            f"渠道模块：{status.get('channel')}（{'已注入' if status.get('module') else '未注入'}）",
            f"宿主遍历到本模块：{'是' if status.get('hasOurModule') else '否'}",
            f"入站命中：{status.get('parserHits')} 次　　模块自测：{status.get('selfTest') or '未执行'}",
            f"AI：{'开' if status.get('aiFirst') else '关'}"
            f"（超时 {status.get('aiTimeout')}s / 上下文 {status.get('aiHistory')} 轮）",
            f"待发消息：{status.get('pendingCmds')} 条（version {status.get('version')}）",
            f"宿主命令菜单：{status.get('mpCommands')} 条",
            f"入站忽略（服务器判断）：{'全部交给 AI' if not status.get('ingressSkip') else '、'.join(status.get('ingressSkip') or [])}"
            + (f"　已忽略 {sum((status.get('ingressSkips') or {}).values())} 条" if status.get('ingressSkips') else ""),
            f"长轮询请求：{status.get('pollCount')} 次（最近 since={status.get('lastPollSince')}）",
            f"AI 流：总超时 {status.get('aiTimeout')}s / 空闲 {status.get('aiIdleTimeout')}s"
            f"（上一轮收工原因：{status.get('lastAiStopReason') or '正常结束'}）",
            f"AI 最近工具进度：{'；'.join((status.get('lastAiToolEvents') or [])[-3:]) or '（本轮没有工具调用）'}",
            f"MoviePilot 通知推微信：{'开' if status.get('notifyToWechat') else '关'}"
            f"（类型：{'全部' if not status.get('notifyTypeTitles') else '、'.join(status.get('notifyTypeTitles') or [])}）",
            "群消息：不要求 @（群里任何消息都进 AI / 命令）",
        ]
        signup = getattr(self, "_emby", None)
        try:
            lines += signup.page_lines() if signup is not None else ["Emby 账号命令：未初始化"]
        except Exception as error:  # noqa: BLE001 - 状态页不能因为一行读不出来整页空白
            lines.append(f"Emby 账号命令：读取失败（{error}）")
        return [
            {"component": "VRow", "content": [
                {"component": "VCol", "props": {"cols": 12}, "content": [
                    {"component": "VAlert", "props": {
                        "type": "info", "variant": "tonal", "density": "compact",
                        "text": line}}]}]}
            for line in lines
        ]

# ---- QQ farm integration (same plugin module, same pattern as EmbySignup) ----
# 精简版：只做指定群里的扫码登录、账号状态/详情、删除账号、登录失效提醒。
class _FarmError(Exception):
    pass


class QqFarmSignup:
    """QQ 农场：/农场登录、/农场状态、/农场信息、/农场删除。
    只在 qqfarm_group 配置的群里响应；不保存 wxid 绑定，不做认领/收益/升级。
    """

    INFO_LABELS = {
        "id": "账号 ID", "name": "昵称", "nick": "昵称", "nickname": "昵称",
        "platform": "平台", "owner": "所属 owner", "username": "账号",
        "connected": "是否连接", "running": "是否运行", "disabled": "是否停用",
        "recovery": "恢复状态", "level": "等级", "exp": "当前经验",
        "experience": "当前经验", "nextExp": "下一级经验",
        "next_exp": "下一级经验", "expPerHour": "经验/小时",
        "experiencePerHour": "经验/小时", "gold": "金币", "coins": "金币",
        "coin": "金币", "goldBean": "金豆", "gold_bean": "金豆",
        "goldBeans": "金豆", "bean": "金豆", "beans": "金豆",
        "diamond": "钻石", "diamonds": "钻石", "coupon": "点券",
        "coupons": "点券", "points": "点券", "voucher": "礼券",
        "ordinaryFertilizerHours": "普通化肥", "normalFertilizerHours": "普通化肥",
        "generalFertilizerHours": "普通化肥", "organicFertilizerHours": "有机化肥",
        "normalCollectPoint": "普通收藏点", "normalCollectionPoint": "普通收藏点",
        "rareCollectPoint": "典藏收藏点", "rareCollectionPoint": "典藏收藏点",
        "todayIncome": "今日收益", "today_income": "今日收益",
        "yesterdayIncome": "昨日收益", "totalIncome": "累计收益",
        "todayExpense": "今日支出", "todayNet": "今日净收益",
        "startedAt": "本次启动时间", "runningSince": "本次启动时间",
        "connectedAt": "连接时间", "lastSuccessAt": "最近登录成功",
        "lastLoginAt": "最近登录时间", "lastError": "最近错误",
        "wxCredentialExpiresAt": "登录凭证过期时间", "needsWxRescan": "需要重登",
    }
    SECRET_HINTS = ("token", "cookie", "password", "secret", "loginbuffer", "credential",
                    "refresh", "accesstoken", "sessionkey", "aeskey")

    def __init__(self, plugin: Any):
        self.plugin = plugin
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._token = ""
        self._token_at = 0.0
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._states: Dict[str, str] = {}
        try:
            old = self.plugin.get_data("qqfarm_last_states")
            self._states = old if isinstance(old, dict) else {}
        except Exception:
            self._states = {}
        self._monitor = threading.Thread(target=self._monitor_loop, daemon=True)
        self._monitor.start()

    # ---------------------------------------------------------------- 基础
    def stop(self) -> None:
        self._stop.set()

    def _cfg(self, name: str, default: Any = "") -> Any:
        return getattr(self.plugin, name, default)

    def _url(self) -> str:
        return str(self._cfg("_qqfarm_url", "http://192.168.10.2:3007") or "").rstrip("/")

    def _group(self) -> str:
        return str(self._cfg("_qqfarm_group", "") or "").strip()

    def _targets(self) -> List[str]:
        # qqfarm_group 可填多个目标：私聊 wxid、群 xxx@chatroom，逗号/中文逗号/分号/空格分隔。
        return [x for x in re.split(r"[,，;；\s]+", self._group()) if x]

    def _in_group(self, talker: str) -> bool:
        targets = self._targets()
        if not targets:
            return False
        matched = str(talker or "").strip() in targets
        if self._cfg("_qqfarm_group_exclude", False):
            return not matched
        return matched

    def _send(self, talker: str, text: str) -> None:
        text = str(text or "")
        if not text:
            return
        limit = 1400
        while len(text) > limit:
            cut = text.rfind("\n", 0, limit)
            if cut < limit // 2:
                cut = limit
            self.plugin.enqueue_for_wechat(talker, text[:cut])
            text = text[cut:].lstrip("\n")
        if text:
            self.plugin.enqueue_for_wechat(talker, text)

    def _save_states(self) -> None:
        try:
            self.plugin.save_data("qqfarm_last_states", dict(self._states))
        except Exception:
            pass

    # ---------------------------------------------------------------- HTTP
    def _request(self, method: str, path: str, body: Optional[dict] = None,
                 timeout: int = 20, auth: bool = True, account_id: str = "") -> dict:
        headers = {"Accept": "application/json"}
        if auth:
            token = self._admin_token()
            if token:
                headers["x-admin-token"] = token
        if account_id:
            headers["x-account-id"] = str(account_id)
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self._url() + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read() or b""
            try:
                payload = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                payload = {"error": raw.decode("utf-8", "replace")[:300]}
            payload.setdefault("_http_status", exc.code)
            return payload
        except Exception as exc:
            raise _FarmError(f"连不上 QQ 农场：{type(exc).__name__}: {exc}") from exc
        try:
            return json.loads(raw.decode("utf-8", "replace")) if raw else {}
        except ValueError:
            return {"_raw": raw.decode("utf-8", "replace")[:1000]}

    def _admin_token(self) -> str:
        with self._lock:
            if self._token and time.time() - self._token_at < 1800:
                return self._token
            user = str(self._cfg("_qqfarm_admin_username", "") or "")
            password = str(self._cfg("_qqfarm_admin_password", "") or "")
            if not user or not password:
                raise _FarmError("没有配置 QQ 农场管理员用户名/密码")
            payload = self._request("POST", "/api/login",
                                    {"username": user, "password": password},
                                    timeout=15, auth=False)
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            token = str(data.get("token") or payload.get("token") or "").strip()
            if not token:
                raise _FarmError("QQ 农场管理员登录失败：没有返回 token")
            self._token, self._token_at = token, time.time()
            return token

    @staticmethod
    def _data(payload: dict) -> dict:
        data = payload.get("data")
        if isinstance(data, dict):
            return data
        data = payload.get("Data")
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _ok(payload: dict) -> bool:
        if payload.get("ok") is True or payload.get("Success") is True:
            return True
        return "_http_status" not in payload

    def _accounts(self) -> List[dict]:
        payload = self._request("GET", "/api/accounts")
        if not self._ok(payload):
            raise _FarmError(str(payload.get("error") or payload.get("Message") or "读取农场账号失败"))
        data = self._data(payload)
        accounts = data.get("accounts") if isinstance(data.get("accounts"), list) else []
        return [a for a in accounts if isinstance(a, dict)]

    def _account(self, account_id: str) -> Optional[dict]:
        return next((a for a in self._accounts() if str(a.get("id")) == str(account_id)), None)

    # ---------------------------------------------------------------- 状态
    @staticmethod
    def _login_state(account: dict) -> tuple[str, str]:
        if account.get("disabled"):
            return "disabled", "已停用"
        if account.get("needsWxRescan"):
            return "wx_needs_rescan", "登录失效（需要重新扫码）"
        exp = account.get("wxCredentialExpiresAt")
        try:
            if exp and int(exp) * 1000 < int(time.time() * 1000):
                return "wx_expired", "登录失效（凭证已过期）"
        except Exception:
            pass
        if account.get("connected") and account.get("running"):
            return "active", "已登录"
        if account.get("connected"):
            return "connected", "已连接，未运行"
        if account.get("running"):
            return "logging_in", "登录中"
        if account.get("recovery"):
            return "recovering", "恢复中"
        return "offline", "离线 / 未登录"

    @staticmethod
    def _summary(account: dict) -> dict:
        aid = str(account.get("id") or account.get("accountId") or "")
        name = str(account.get("name") or account.get("nick") or aid)
        state, text = QqFarmSignup._login_state(account)
        return {"account_id": aid, "display_name": name,
                "login_state": state, "status_text": text}

    # ---------------------------------------------------------------- 登录
    def _start_qr(self, talker: str) -> dict:
        payload = self._request("POST", "/api/proxy", {"action": "getqr"}, timeout=90)
        if not self._ok(payload):
            raise _FarmError(str(payload.get("Message") or payload.get("msg")
                                 or payload.get("error") or "获取微信二维码失败"))
        data = self._data(payload)
        uuid_s = str(data.get("Uuid") or data.get("uuid") or "").strip()
        qr_b64 = str(data.get("QrBase64") or data.get("qrBase64") or "").strip()
        if not uuid_s or not qr_b64:
            raise _FarmError("上游未返回微信二维码或会话 ID")
        sid = uuid.uuid4().hex
        now = int(time.time())
        rec = {"session_id": sid, "upstream_uuid": uuid_s, "talker": talker,
               "qr_b64": qr_b64, "created_at": now, "expires_at": now + 300}
        self._sessions[sid] = rec
        return rec

    def _send_qr(self, talker: str, rec: dict) -> None:
        try:
            raw = base64.b64decode(str(rec.get("qr_b64") or "").split(",", 1)[-1])
        except Exception:
            raw = b""
        if not raw:
            self._send(talker, "二维码生成失败，请重新 /农场登录")
            return
        try:
            upload_dir = str(getattr(self.plugin, "_CHAT_UPLOAD_DIR", "") or "")
            os.makedirs(upload_dir, exist_ok=True)
            key = "qr_" + uuid.uuid4().hex[:20]
            path = os.path.join(upload_dir, key + "__qr.png")
            with open(path, "wb") as fh:
                fh.write(raw)
            base = str(getattr(self.plugin, "_bridge_public_base", "") or "").rstrip("/")
            if not base:
                try:
                    base = str(self.plugin.get_data("bridge_public_base") or "").rstrip("/")
                except Exception:
                    base = ""
            if not base:
                self._send(talker, "二维码已生成，但 MoviePilot 没有桥接回源地址，无法发送图片")
                return
            token, _port = self.plugin._host_credential()
            query = f"key={key}&name=qr.png"
            if token:
                query += "&apikey=" + urllib.parse.quote(str(token))
            url = f"{base}/api/v1/plugin/WxMovieBot/chat_file_get?{query}"
            self.plugin.enqueue_image_for_wechat(talker, url)
            self._send(talker, "请用微信扫一扫上面的二维码并确认登录。")
        except Exception as exc:
            self._send(talker, f"二维码发送失败：{exc}")

    def _check_qr(self, rec: dict) -> dict:
        payload = self._request("POST", "/api/proxy",
                                {"action": "checkqr", "uuid": rec.get("upstream_uuid")},
                                timeout=90)
        data = self._data(payload)
        acct = data.get("acctSectResp") or data.get("AcctSectResp") or {}
        if isinstance(acct, dict) and acct:
            wxid = str(acct.get("userName") or acct.get("wxid") or acct.get("Wxid") or "").strip()
            if wxid:
                return {"status": "confirmed", "wxid": wxid,
                        "nickname": str(acct.get("nickName") or acct.get("nickname") or "微信用户"),
                        "avatar": str(acct.get("avatar") or acct.get("headImgUrl") or "")}
        st = data.get("status") if data.get("status") is not None else payload.get("status")
        if st in (0, "0", "waiting"):
            return {"status": "waiting"}
        if st in (1, "1", "scanned", "confirming"):
            return {"status": "scanned"}
        if st in (2, "2", "confirmed"):
            return {"status": "confirmed"}
        return {"status": "error", "error": str(payload.get("Message") or payload.get("msg")
                                                or payload.get("error") or "")}

    def _submit_account(self, rec: dict, check: dict) -> tuple[str, str]:
        wxid = str(check.get("wxid") or "").strip()
        nickname = str(check.get("nickname") or "微信用户").strip()
        payload = self._request("POST", "/api/proxy",
                                {"action": "jslogin", "wxid": wxid,
                                 "sessionId": rec.get("upstream_uuid")}, timeout=90)
        data = self._data(payload)
        farm_code = str(data.get("code") or data.get("Code") or "").strip()
        if not farm_code:
            raise _FarmError("换取农场 Code 失败：" +
                             str(payload.get("Message") or payload.get("error") or "无 Code"))
        # 同一个 wxid 已有农场账号时，更新该账号的扫码凭证，不重复创建。
        existing = None
        try:
            old_accounts = [a for a in self._accounts()
                            if str(a.get("wxid") or "") == wxid]
            if old_accounts:
                existing = next((a for a in old_accounts
                                 if a.get("running") or a.get("connected")), old_accounts[0])
        except Exception:
            existing = None
        account_body = {
            "platform": "wx", "loginType": "wx_qr", "wxid": wxid,
            "name": nickname or ("微信账号" + str(int(time.time()))),
            "avatar": check.get("avatar") or "", "code": farm_code,
            "wxSessionId": rec.get("upstream_uuid"),
        }
        if existing and existing.get("id"):
            account_body["id"] = str(existing.get("id"))
        created = self._request("POST", "/api/accounts", account_body, timeout=90)
        if not self._ok(created):
            raise _FarmError("提交农场账号失败：" +
                             str(created.get("error") or created.get("Message") or created))
        result = self._data(created)
        accounts = result.get("accounts") if isinstance(result.get("accounts"), list) else []
        account_id = str(existing.get("id") or "") if existing else ""
        for account in accounts:
            if isinstance(account, dict) and str(account.get("wxid") or "") == wxid:
                account_id = str(account.get("id") or "")
                break
        if not account_id:
            startup = created.get("startup") if isinstance(created.get("startup"), dict) else {}
            account_id = str(startup.get("accountId") or "")
        if not account_id and accounts:
            account_id = str((accounts[-1] or {}).get("id") or "")
        if not account_id:
            raise _FarmError("上游创建成功但没有返回账号 ID")
        return account_id, nickname

    def _poll_loop(self, sid: str) -> None:
        while not self._stop.is_set():
            with self._lock:
                rec = self._sessions.get(sid)
                if not rec:
                    return
                rec = dict(rec)
            try:
                check = self._check_qr(rec)
                if check.get("status") == "scanned":
                    notify_scanned = False
                    with self._lock:
                        live = self._sessions.get(sid)
                        if live and not live.get("scanned_notified"):
                            live["scanned_notified"] = True
                            notify_scanned = True
                    if notify_scanned:
                        self._send(rec["talker"], "已扫码，请在微信中确认登录。")
                if check.get("status") == "confirmed":
                    account_id, name = self._submit_account(rec, check)
                    self._send(rec["talker"],
                               f"✅ QQ 农场登录成功\n账号 ID：{account_id}\n昵称：{name}")
                    with self._lock:
                        self._sessions.pop(sid, None)
                    return
                if check.get("status") == "error" and int(time.time()) >= int(rec.get("expires_at") or 0):
                    self._send(rec["talker"], "QQ 农场二维码已过期，请重新 /农场登录")
                    with self._lock:
                        self._sessions.pop(sid, None)
                    return
            except Exception as exc:
                self._send(rec["talker"], f"QQ 农场登录异常：{exc}")
                with self._lock:
                    self._sessions.pop(sid, None)
                return
            if self._stop.wait(2.0):
                return

    # ---------------------------------------------------------------- 状态/信息
    def _status_text(self) -> str:
        accounts = self._accounts()
        if not accounts:
            return "QQ 农场：暂无账号"
        lines = ["QQ 农场账号状态", ""]
        for account in accounts:
            s = self._summary(account)
            # 列表序号不是查询 ID，去掉避免误导；查询必须使用账号 ID。
            lines.append(f"账号 ID：{s['account_id']} / {s['display_name']}：{s['status_text']}")
        return "\n".join(lines)

    def _account_state(self, path: str, account_id: str) -> dict:
        try:
            payload = self._request("GET", path, timeout=20, account_id=account_id)
            if self._ok(payload):
                data = self._data(payload)
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    @staticmethod
    def _fmt_num(value: Any) -> str:
        if value is None or value == "":
            return "上游未提供"
        try:
            n = float(value)
            if n == int(n):
                return f"{int(n):,}"
            return f"{n:,.2f}"
        except Exception:
            return str(value)

    @staticmethod
    def _fmt_hours(value: Any) -> str:
        try:
            if isinstance(value, str):
                v = value.replace("小时", "").replace("h", "").strip()
                return f"{float(v):.1f}h"
            return f"{float(value):.1f}h"
        except Exception:
            return str(value)

    @staticmethod
    def _fmt_uptime(seconds: Any) -> str:
        try:
            sec = max(0, int(float(seconds)))
        except Exception:
            return "上游未提供"
        days, sec = divmod(sec, 86400)
        hours, sec = divmod(sec, 3600)
        minutes = sec // 60
        parts = []
        if days:
            parts.append(f"{days}天")
        if hours:
            parts.append(f"{hours}小时")
        parts.append(f"{minutes}分钟")
        return "".join(parts)

    @staticmethod
    def _fmt_ts(value: Any) -> str:
        if value is None or value == "":
            return "上游未提供"
        try:
            import datetime as _dt
            n = float(value)
            if n > 10 ** 11:
                n /= 1000.0
            return _dt.datetime.fromtimestamp(n).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return str(value)

    @staticmethod
    def _fmt_err(value: Any) -> str:
        return "无" if value is None or value == "" else str(value)

    @staticmethod
    def _hour_rate(exp_gained: Any, uptime: Any) -> float:
        try:
            e, u = float(exp_gained or 0), float(uptime or 0)
            return e / (u / 3600.0) if u > 0 else 0.0
        except Exception:
            return 0.0

    def _flatten(self, obj: Any, prefix: str = "") -> List[tuple[str, Any]]:
        out: List[tuple[str, Any]] = []
        if isinstance(obj, dict):
            for key, value in obj.items():
                if any(h in str(key).lower() for h in self.SECRET_HINTS):
                    continue
                name = f"{prefix}.{key}" if prefix else str(key)
                if isinstance(value, (dict, list)):
                    out.extend(self._flatten(value, name))
                else:
                    out.append((name, value))
        elif isinstance(obj, list):
            for i, value in enumerate(obj[:30]):
                out.extend(self._flatten(value, f"{prefix}[{i}]"))
        return out

    def _info_text(self, account: dict) -> str:
        s = self._summary(account)
        aid = s["account_id"]
        st_data = self._account_state("/api/status", aid)
        st = st_data.get("status") if isinstance(st_data.get("status"), dict) else {}
        lp = st_data.get("levelProgress") if isinstance(st_data.get("levelProgress"), dict) else {}
        bag = self._bag_map(aid)
        ranch_data = self._account_state("/api/ranch/state", aid)
        lines = ["🌱 QQ 农场账号信息", "",
                 f"账号 ID：{aid}", f"昵称：{s['display_name']}",
                 f"平台：{account.get('platform') or st.get('platform') or '—'}",
                 f"状态：{s['status_text']}",
                 f"是否启用：{not bool(account.get('disabled'))}",
                 f"登录方式：{account.get('loginType') or '上游未提供'}",
                 f"自动登录：{account.get('autoLogin') if account.get('autoLogin') is not None else '上游未提供'}",
                 f"凭证已保存：{account.get('hasWxCredential') if account.get('hasWxCredential') is not None else '上游未提供'}",
                 f"账号创建时间：{self._fmt_ts(account.get('createdAt'))}",
                 f"最后更新时间：{self._fmt_ts(account.get('updatedAt'))}",
                 "",
                 "【运行】",
                 f"是否连接：{bool(account.get('connected') or (st_data.get('connection') or {}).get('connected'))}",
                 f"是否运行：{bool(account.get('running'))}",
                 f"已运行时间：{self._fmt_uptime(st_data.get('uptime'))}",
                 "",
                 "【登录】",
                 f"登录状态：{s['status_text']}",
                 f"需要重新扫码：{bool(account.get('needsWxRescan'))}",
                 f"最近登录成功：{self._fmt_ts(account.get('lastLoginAt') or st_data.get('lastLoginAt'))}",
                 f"最近错误：{self._fmt_err(account.get('lastError') or st_data.get('wsError') or st_data.get('lastError'))}"]
        if account.get("wxCredentialExpiresAt"):
            try:
                import datetime as _dt
                exp = int(account.get("wxCredentialExpiresAt"))
                lines.append("登录凭证过期：" + _dt.datetime.fromtimestamp(
                    exp / 1000 if exp > 10 ** 11 else exp).strftime("%Y-%m-%d %H:%M:%S"))
            except Exception:
                lines.append(f"登录凭证过期：{account.get('wxCredentialExpiresAt')}")
        lines += ["", "【资产】",
                  f"金币：{self._fmt_num(st.get('gold', account.get('gold')))}",
                  f"金豆：{self._fmt_num(st.get('goldBean', account.get('goldBean')))}",
                  f"钻石：{self._fmt_num(st.get('diamond', account.get('diamond')))}",
                  f"点券：{self._fmt_num(st.get('coupon', account.get('coupon')))}",
                  f"礼券：{self._fmt_num(st.get('voucher', account.get('voucher')))}"]
        level = st.get("level", account.get("level"))
        exp = st.get("exp", account.get("exp"))
        exp_rate = self._hour_rate(st_data.get("sessionExpGained"), st_data.get("uptime"))
        lines += ["", "【升级与经验】",
                  f"等级：{level if level is not None else '上游未提供'}",
                  f"经验：{self._fmt_num(exp) if exp is not None else '上游未提供'}",
                  f"经验/小时：{self._fmt_num(round(exp_rate)) if exp_rate > 0 else '上游未提供'}"]
        if lp:
            cur, need, lvl = lp.get("current"), lp.get("needed"), lp.get("level")
            if lvl is not None:
                lines.append(f"升级等级：{lvl}")
            if cur is not None and need is not None:
                lines.append(f"当前等级经验：{self._fmt_num(cur)} / {self._fmt_num(need)}")
                try:
                    rem = max(0.0, float(need) - float(cur))
                    if exp_rate > 0:
                        eta = rem / exp_rate * 3600.0
                        import datetime as _dt
                        at = _dt.datetime.now() + _dt.timedelta(seconds=eta)
                        lines.append(f"预计升级时间：{at.strftime('%Y-%m-%d %H:%M')}")
                        lines.append(f"预计剩余时长：约 {self._fmt_uptime(eta)}")
                except Exception:
                    pass

        def bag_hours(item_id: str) -> str:
            item = bag.get(item_id)
            if not item:
                return "0.0h"
            if item.get("hoursText"):
                return self._fmt_hours(item["hoursText"])
            try:
                return self._fmt_hours(float(item.get("count") or 0) / 3600.0)
            except Exception:
                return "0.0h"

        def bag_count(item_id: str) -> str:
            item = bag.get(item_id)
            return self._fmt_num((item or {}).get("countDec", (item or {}).get("count", 0)))

        lines += ["", "【化肥与收藏点】",
                  f"普通化肥：{bag_hours('1011')}",
                  f"有机化肥：{bag_hours('1012')}",
                  f"普通收藏点：{bag_count('3001')}",
                  f"典藏收藏点：{bag_count('3002')}"]
        daily = st_data.get("farmDailyEarnings") if isinstance(st_data.get("farmDailyEarnings"), dict) else {}
        ranch = st_data.get("ranchDailyEarnings") if isinstance(st_data.get("ranchDailyEarnings"), dict) else {}
        ranch = ranch or (ranch_data.get("dailyEarnings") if isinstance(ranch_data.get("dailyEarnings"), dict) else {})
        if daily or ranch:
            day = daily.get("day") or ranch.get("day") or ""
            lines += ["", f"【今日统计 {day}】"]
            if daily:
                amounts = daily.get("amounts") if isinstance(daily.get("amounts"), dict) else {}
                lines.append("农场：")
                for key, label in (("exp", "经验"), ("gold", "金币"), ("coupon", "点券"), ("goldBean", "金豆")):
                    if key in amounts:
                        lines.append(f"  {label}：{self._fmt_num(amounts.get(key))}")
            if ranch:
                amounts = ranch.get("amounts") if isinstance(ranch.get("amounts"), dict) else {}
                names = {}
                for cur in (ranch_data.get("currencies") or []):
                    if isinstance(cur, dict):
                        names[str(cur.get("id"))] = str(cur.get("name") or cur.get("id"))
                lines.append("牧场：")
                for key, value in amounts.items():
                    lines.append(f"  {names.get(str(key), key)}：{self._fmt_num(value)}")
        if ranch_data:
            lines += ["", "【牧场】",
                      f"是否解锁：{bool(ranch_data.get('unlocked'))}",
                      f"牧场等级：{ranch_data.get('level', '上游未提供')}",
                      f"牧场当前经验：{self._fmt_num(ranch_data.get('currentExp'))} / {self._fmt_num(ranch_data.get('neededExp'))}",
                      f"牧场总经验：{self._fmt_num(ranch_data.get('exp'))}",
                      f"牧草：{self._fmt_num(ranch_data.get('grass'))}",
                      f"设施数量：{len(ranch_data.get('facilities') or [])}",
                      f"动物数量：{len(ranch_data.get('animals') or [])}",
                      f"背包/库存数量：{len(ranch_data.get('bag') or ranch_data.get('inventory') or [])}"]
            currencies = ranch_data.get("currencies")
            if isinstance(currencies, list) and currencies:
                lines.append("牧场货币：")
                for cur in currencies[:20]:
                    if isinstance(cur, dict):
                        lines.append(f"  {cur.get('name', cur.get('id'))}：{self._fmt_num(cur.get('count'))}")
        gain = []
        for key, label in (("sessionExpGained", "本次经验"), ("sessionGoldGained", "本次金币"),
                           ("sessionCouponGained", "本次点券"), ("lastExpGain", "最近单次经验"),
                           ("lastGoldGain", "最近单次金币"), ("totalSteal", "累计偷取")):
            if key in st_data and st_data.get(key) is not None:
                gain.append(f"{label}：{self._fmt_num(st_data.get(key))}")
        if gain:
            lines += ["", "【运行统计】"] + gain
        # 操作统计不作为回复内容；只保留资产、经验、收益、运行和账号信息。
        return "\n".join(lines)

    def _bag_map(self, account_id: str) -> dict:
        data = self._account_state("/api/bag", account_id)
        items = data.get("items") if isinstance(data.get("items"), list) else []
        return {str(item.get("id")): item for item in items if isinstance(item, dict)}

    # ---------------------------------------------------------------- 监控
    def _monitor_loop(self) -> None:
        invalid = {"wx_needs_rescan", "wx_expired", "credential_expired"}
        while not self._stop.wait(60.0):
            targets = self._targets()
            if not targets:
                continue
            try:
                accounts = self._accounts()
            except Exception:
                continue
            changed = False
            for account in accounts:
                aid = str(account.get("id") or "")
                if not aid:
                    continue
                state, _text = self._login_state(account)
                old = self._states.get(aid, "")
                self._states[aid] = state
                if state != old:
                    changed = True
                if state in invalid and old not in invalid:
                    name = str(account.get("name") or account.get("nick") or aid)
                    for target in targets:
                        self._send(target, f"{name}账号登录失效")
            if changed:
                self._save_states()

    # ---------------------------------------------------------------- 命令
    @staticmethod
    def _parse(content: str) -> Optional[tuple[str, List[str]]]:
        raw = str(content or "").strip().replace("／", "/")
        if not raw.startswith("/"):
            return None
        parts = raw.split()
        aliases = {
            "/农场登录": "login", "/农场状态": "status",
            "/农场信息": "info", "/农场删除": "delete",
        }
        action = aliases.get(parts[0].casefold())
        return (action, parts[1:]) if action else None

    def handle_command(self, payload: Dict[str, Any], content: str) -> bool:
        parsed = self._parse(content)
        if parsed is None:
            return False
        action, args = parsed
        talker = str(payload.get("talker") or "").strip()
        sender = str(payload.get("sender") or "").strip()
        # 只在配置的群里生效，其他群/私聊直接消费命令但不处理。
        if not self._in_group(talker):
            return True
        if not bool(self._cfg("_qqfarm_enabled", False)):
            return True
        # 删除账号复用现有管理员身份/adm in_talkers；普通成员不可删除。
        if action == "delete":
            try:
                is_admin = bool(self.plugin.is_admin_talker(talker, sender))
            except Exception:
                is_admin = False
            if not is_admin:
                self._send(talker, "只有管理员可以删除 QQ 农场账号。")
                return True
        try:
            if action == "login":
                rec = self._start_qr(talker)
                self._send(talker, "正在生成 QQ 农场登录二维码…")
                self._send_qr(talker, rec)
                threading.Thread(target=self._poll_loop, args=(rec["session_id"],), daemon=True).start()
                return True
            if action == "status":
                self._send(talker, self._status_text())
                return True
            if action == "info":
                if not args:
                    self._send(talker, "用法：/农场信息 <账号ID>")
                    return True
                account = self._account(args[0].strip())
                if not account:
                    self._send(talker, f"没有找到 QQ 农场账号：{args[0]}")
                    return True
                self._send(talker, self._info_text(account))
                return True
            if action == "delete":
                if not args:
                    self._send(talker, "用法：/农场删除 <账号ID>")
                    return True
                account = self._account(args[0].strip())
                if not account:
                    self._send(talker, f"没有找到 QQ 农场账号：{args[0]}")
                    return True
                aid = str(account.get("id") or "")
                result = self._request("DELETE", f"/api/accounts/{urllib.parse.quote(aid)}")
                if not self._ok(result):
                    self._send(talker, f"删除 QQ 农场账号失败：{result.get('error') or '上游拒绝'}")
                    return True
                self._send(talker, f"✅ 已删除 QQ 农场账号：{aid}")
                return True
        except Exception as exc:
            self._send(talker, f"QQ 农场操作失败：{exc}")
            return True
        return True


# ---- Douyu integration (same plugin process, same pattern as QqFarmSignup) ----
class _DouyuError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = str(message)
        self.status = int(status or 0)


_DOUYU_TASK_ORDER = ("collectGift", "keepalive", "doubleCard", "expiringGift", "yubaCheckIn", "signIn")
_DOUYU_TASKS: Dict[str, Dict[str, Any]] = {
    "collectGift": {
        "label": "领取荧光棒", "short": "领取",
        "default_cron": "0 10 3,5 * * *", "has_targets": False, "extra": "",
    },
    "keepalive": {
        "label": "粉丝牌保活", "short": "保活",
        "default_cron": "0 0 8 * * 3", "has_targets": True, "extra": "",
    },
    "doubleCard": {
        "label": "双倍礼物", "short": "双倍",
        "default_cron": "0 20 17,20,22,23 * * *", "has_targets": True, "extra": "scope",
    },
    "expiringGift": {
        "label": "临期礼物", "short": "临期",
        "default_cron": "0 45 23 * * *", "has_targets": True, "extra": "threshold",
    },
    "yubaCheckIn": {
        "label": "鱼吧签到", "short": "鱼吧",
        "default_cron": "0 23 0 * * *", "has_targets": False, "extra": "",
    },
    "signIn": {
        "label": "每日签到", "short": "签到",
        "default_cron": "0 5 0,19 * * *", "has_targets": False, "extra": "",
    },
}
_DOUYU_TIME_PRESETS: Dict[str, str] = {
    "2": "0 0 8 * * *",
    "3": "0 0 20 * * *",
    "4": "0 0 8 * * 3",
    "5": "0 0 */6 * * *",
}
_DOUYU_CRON_LABELS: Dict[str, str] = {
    "0 10 3,5 * * *": "每天 03:10、05:10",
    "0 0 8 * * 3": "每周三 08:00",
    "0 20 17,20,22,23 * * *": "每天 17:20、20:20、22:20、23:20",
    "0 45 23 * * *": "每天 23:45",
    "0 23 0 * * *": "每天 00:23",
    "0 5 0,19 * * *": "每天 00:05、19:05",
    "0 0 8 * * *": "每天 08:00",
    "0 0 20 * * *": "每天 20:00",
    "0 0 */6 * * *": "每 6 小时",
}
_DOUYU_INVALID_STATUSES = {"expired", "never", "invalid", "partial"}
#: 只有明确过期/失效才提醒；partial 仍可能主站可用，不自动提醒
_DOUYU_ALERT_STATUSES = {"expired", "never", "invalid"}
_DOUYU_MENU_TTL = 180.0
_DOUYU_FANS_TTL = 60.0
_DOUYU_TASK_RESULT_TIMEOUT = 180.0
_DOUYU_TASK_RESULT_POLL = 0.8
_DOUYU_MONITOR_TICK = 30.0
_DOUYU_FULLWIDTH = str.maketrans("０１２３４５６７８９，＝．", "0123456789,=.")


class DouyuBot:
    """插件内的斗鱼子模块：简洁菜单、扫码自动绑定、账号过期 @ 提醒。

    不启动独立服务；所有配置读写走斗鱼项目 Integration API。
    全局配置在 MoviePilot 后台配置页维护，微信里只暴露文档约定的命令与菜单。
    """

    DATA_KEY = "douyu_bindings"

    def __init__(self, plugin: Any):
        self.plugin = plugin
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._menus: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._fans_cache: Dict[str, Dict[str, Any]] = {}
        self._last_check = 0.0
        self._monitor = threading.Thread(
            target=self._monitor_loop, name="douyu-monitor", daemon=True)
        self._monitor.start()

    # ---------------------------------------------------------------- 基础配置

    def stop(self) -> None:
        self._stop.set()

    def _cfg(self, name: str, default: Any = "") -> Any:
        return getattr(self.plugin, name, default)

    def _enabled(self) -> bool:
        return bool(self._cfg("_douyu_enabled", False))

    def _url(self) -> str:
        return str(self._cfg("_douyu_url", "http://192.168.10.2:51417") or "").rstrip("/")

    def _token(self) -> str:
        return str(self._cfg("_douyu_integration_token", "") or "").strip()

    def _targets(self) -> List[str]:
        raw = str(self._cfg("_douyu_command_targets", "") or "")
        out: List[str] = []
        for item in re.split(r"[\s,，;；]+", raw):
            item = item.strip()
            if item and item not in out:
                out.append(item)
        return out

    def _in_targets(self, talker: str) -> bool:
        targets = self._targets()
        if not targets:
            return False
        matched = str(talker or "").strip() in targets
        if self._cfg("_douyu_command_targets_exclude", False):
            return not matched
        return matched

    def _send(self, talker: str, text: str) -> None:
        talker = str(talker or "").strip()
        text = str(text or "")
        if not talker or not text:
            return
        limit = 1400
        while len(text) > limit:
            cut = text.rfind("\n", 0, limit)
            if cut < limit // 2:
                cut = limit
            self.plugin.enqueue_for_wechat(talker, text[:cut])
            text = text[cut:].lstrip("\n")
        if text:
            self.plugin.enqueue_for_wechat(talker, text)

    # ---------------------------------------------------------------- 绑定表

    def _load_bindings(self) -> Dict[str, Dict[str, Any]]:
        raw: Any = None
        try:
            raw = self.plugin.get_data(self.DATA_KEY)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[Douyu] 读绑定表失败：{exc!r}")
        if not isinstance(raw, dict):
            raw = {}
        items = raw.get("bindings") if isinstance(raw.get("bindings"), dict) else {}
        clean: Dict[str, Dict[str, Any]] = {}
        for wxid, rec in items.items():
            key = str(wxid or "").strip()
            if key and isinstance(rec, dict):
                item = dict(rec)
                item.setdefault("wxid", key)
                clean[key] = item
        return clean

    def _save_bindings(self, bindings: Dict[str, Dict[str, Any]]) -> None:
        try:
            self.plugin.save_data(self.DATA_KEY, {
                "version": 1,
                "bindings": {str(k): dict(v) for k, v in (bindings or {}).items()
                             if str(k).strip() and isinstance(v, dict)},
            })
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[Douyu] 写绑定表失败：{exc!r}")

    def _binding(self, wxid: str) -> Optional[Dict[str, Any]]:
        return self._load_bindings().get(str(wxid or ""))

    def _bind_account(self, ctx: Dict[str, Any], account_id: str, uid: str,
                      name: str, status: str) -> Dict[str, Any]:
        wxid = str(ctx.get("wxid") or "")
        talker = str(ctx.get("talker") or "")
        account_id = str(account_id or "")
        with self._lock:
            bindings = self._load_bindings()
            # 绑定归属不可被后来的扫码/登录转移：账号已绑定其他微信时，
            # 更新该账号登录态，但保留原绑定人；不把账号转给发码人。
            owner = next((other for other, orec in bindings.items()
                          if other != wxid
                          and str(orec.get("account_id") or "") == account_id), "")
            if owner:
                rec = dict(bindings.get(owner) or {})
                rec.update({
                    "douyu_uid": str(uid or rec.get("douyu_uid") or ""),
                    "display_name": str(name or rec.get("display_name") or ""),
                    "login_status": str(status or rec.get("login_status") or ""),
                })
                rec.pop("alert_state", None)
                bindings[owner] = rec
                self._save_bindings(bindings)
                result = dict(rec)
                result["_owner_wxid"] = owner
                return result
            old = dict(bindings.get(wxid) or {})
            if old and old.get("account_id") and str(old.get("account_id")) != account_id:
                raise _DouyuError("当前微信已绑定其他斗鱼账号，请先发送 /斗鱼解绑 再重新绑定。")
            rec = old
            rec.update({
                "wxid": wxid,
                "talker": wxid,
                "bind_talker": talker,
                "account_id": account_id,
                "douyu_uid": str(uid or old.get("douyu_uid") or ""),
                "display_name": str(name or old.get("display_name") or ""),
                "login_status": str(status or old.get("login_status") or ""),
                "bound_at": int(time.time()),
            })
            if ctx.get("display_name"):
                rec["wx_nickname"] = str(ctx.get("display_name"))
            rec.pop("alert_state", None)
            bindings[wxid] = rec
            self._save_bindings(bindings)
            result = dict(rec)
            result["_owner_wxid"] = wxid
            return result

    def _unbind_wxid(self, wxid: str) -> bool:
        wxid = str(wxid or "")
        with self._lock:
            bindings = self._load_bindings()
            if wxid not in bindings:
                return False
            bindings.pop(wxid, None)
            self._save_bindings(bindings)
            return True

    # ---------------------------------------------------------------- HTTP

    def _request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None,
                 timeout: int = 20) -> Any:
        headers = {"Accept": "application/json"}
        token = self._token()
        if token:
            headers["X-Integration-Token"] = token
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self._url() + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read() or b""
            try:
                payload = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                payload = {"error": raw.decode("utf-8", "replace")[:300]}
            if not isinstance(payload, dict):
                payload = {"error": str(payload)[:300]}
            payload["_http_status"] = int(exc.code)
            return payload
        except Exception as exc:
            raise _DouyuError(f"连不上斗鱼服务：{type(exc).__name__}: {exc}") from exc
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return {"error": raw.decode("utf-8", "replace")[:500]}

    @staticmethod
    def _raise_payload(payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        status = int(payload.get("_http_status") or 0)
        raw_err = payload.get("error")
        if not raw_err and isinstance(payload.get("data"), dict):
            raw_err = payload["data"].get("error")
        message = str(raw_err or payload.get("msg") or payload.get("message") or "")
        if status >= 400:
            raise _DouyuError(message or f"斗鱼服务返回 HTTP {status}", status)
        if payload.get("ok") is False or payload.get("success") is False:
            raise _DouyuError(message or "斗鱼服务操作失败", status)

    @staticmethod
    def _unwrap(payload: Any) -> Any:
        node = payload
        for _ in range(4):
            if isinstance(node, dict) and isinstance(node.get("data"), (dict, list)):
                node = node["data"]
                continue
            break
        return node

    @classmethod
    def _read_dict(cls, payload: Any) -> Dict[str, Any]:
        node = payload
        for _ in range(4):
            if isinstance(node, dict) and isinstance(node.get("data"), dict):
                node = node["data"]
                continue
            break
        return node if isinstance(node, dict) else {}

    @classmethod
    def _find_list(cls, node: Any, key: str, depth: int = 0) -> List[Any]:
        if depth > 6:
            return []
        if isinstance(node, list):
            return node
        if isinstance(node, dict):
            val = node.get(key)
            if isinstance(val, list):
                return val
            for sub in ("data", "result", "account", "config"):
                if sub in node:
                    found = cls._find_list(node[sub], key, depth + 1)
                    if found:
                        return found
            for alt in ("items", "list", "rows"):
                val = node.get(alt)
                if isinstance(val, list):
                    return val
        return []

    @classmethod
    def _find_account_config(cls, node: Any, depth: int = 0) -> Optional[Dict[str, Any]]:
        if depth > 6:
            return None
        if isinstance(node, dict):
            if isinstance(node.get("tasks"), dict):
                return node
            for sub in ("account", "config", "data", "result"):
                if sub in node:
                    found = cls._find_account_config(node[sub], depth + 1)
                    if found:
                        return found
        return None

    @staticmethod
    def _norm_status(value: Any) -> str:
        return str(value or "").strip().lower()

    @classmethod
    def _norm_account(cls, raw: Any) -> Dict[str, Any]:
        if not isinstance(raw, dict):
            return {}
        summary = raw.get("task_summary")
        if not isinstance(summary, dict):
            summary = raw.get("taskSummary") if isinstance(raw.get("taskSummary"), dict) else {}
        try:
            last_login = int(raw.get("last_login_at") or raw.get("lastLoginAt") or 0)
        except (TypeError, ValueError):
            last_login = 0
        return {
            "account_id": str(raw.get("account_id") or raw.get("accountId")
                              or raw.get("id") or "").strip(),
            "douyu_uid": str(raw.get("douyu_uid") or raw.get("douyuUid")
                             or raw.get("uid") or "").strip(),
            "display_name": str(raw.get("display_name") or raw.get("displayName")
                                or raw.get("name") or raw.get("nickname") or "").strip(),
            "enabled": raw.get("enabled"),
            "login_status": cls._norm_status(raw.get("login_status") or raw.get("loginStatus")),
            "last_login_at": last_login,
            "task_summary": dict(summary),
        }

    @classmethod
    def _norm_fan(cls, raw: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return None
        rid_raw = raw.get("roomId")
        if rid_raw is None:
            rid_raw = raw.get("room_id", raw.get("roomid", raw.get("id")))
        if rid_raw is None or str(rid_raw).strip() == "":
            return None
        try:
            room_id: Any = int(float(str(rid_raw).strip()))
        except (TypeError, ValueError):
            room_id = str(rid_raw).strip()
        name = (raw.get("name") or raw.get("nickname") or raw.get("nick")
                or raw.get("roomName") or raw.get("room_name") or f"主播{room_id}")
        return {
            "room_id": room_id,
            "name": str(name).strip() or f"主播{room_id}",
            "level": raw.get("level"),
            "rank": raw.get("rank"),
            "intimacy": raw.get("intimacy", raw.get("intimacyText", "")),
            "today": raw.get("today", raw.get("todayIntimacy", 0)),
        }

    @classmethod
    def _norm_log(cls, raw: Any) -> Dict[str, Any]:
        if isinstance(raw, str):
            return {"timestamp": "", "category": "", "message": raw}
        if not isinstance(raw, dict):
            return {"timestamp": "", "category": "", "message": str(raw)}
        ts = raw.get("timestamp") or raw.get("time") or raw.get("ts") or ""
        if isinstance(ts, (int, float)) and ts > 0:
            try:
                ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(float(ts)))
            except Exception:  # noqa: BLE001
                ts = str(ts)
        return {
            "timestamp": str(ts or ""),
            "category": str(raw.get("category") or raw.get("type") or ""),
            "message": str(raw.get("message") or raw.get("msg") or raw.get("content") or ""),
        }

    # ---------------------------------------------------------------- Integration API

    def accounts(self) -> List[Dict[str, Any]]:
        payload = self._request("GET", "/api/integration/accounts")
        self._raise_payload(payload)
        items = self._find_list(payload, "accounts")
        out = []
        for raw in items:
            item = self._norm_account(raw)
            if item.get("account_id"):
                out.append(item)
        return out

    def account(self, account_id: str) -> Optional[Dict[str, Any]]:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        payload = self._request("GET", f"/api/integration/accounts/{quoted}")
        self._raise_payload(payload)
        node = self._read_dict(payload)
        if isinstance(node.get("account"), dict):
            node = node["account"]
        item = self._norm_account(node)
        if item.get("account_id"):
            return item
        return next((a for a in self.accounts()
                     if a.get("account_id") == str(account_id)), None)

    def overview(self, account_id: str) -> Dict[str, Any]:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        payload = self._request("GET", f"/api/integration/accounts/{quoted}/overview")
        self._raise_payload(payload)
        node = self._read_dict(payload)
        return node if isinstance(node, dict) else {}

    def config(self, account_id: str) -> Dict[str, Any]:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        payload = self._request("GET", f"/api/integration/accounts/{quoted}/config")
        self._raise_payload(payload)
        node = self._find_account_config(payload)
        if not isinstance(node, dict):
            raise _DouyuError("斗鱼配置响应缺少 tasks")
        return node

    def save_task(self, account_id: str, task: str, full_task: Dict[str, Any]) -> Any:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        payload = self._request(
            "POST", f"/api/integration/accounts/{quoted}/config",
            {"tasks": {task: full_task}}, timeout=30)
        self._raise_payload(payload)
        return payload

    def run_task(self, account_id: str, task: str) -> Any:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        tq = urllib.parse.quote(str(task or ""), safe="")
        payload = self._request(
            "POST", f"/api/integration/accounts/{quoted}/tasks/{tq}/run", timeout=30)
        self._raise_payload(payload)
        return payload

    def fans(self, account_id: str, refresh: bool = False) -> List[Dict[str, Any]]:
        account_id = str(account_id or "")
        with self._lock:
            cache = self._fans_cache.get(account_id)
            if (not refresh and cache
                    and time.time() - float(cache.get("at") or 0) < _DOUYU_FANS_TTL):
                return [dict(x) for x in cache.get("fans") or []]
        quoted = urllib.parse.quote(account_id, safe="")
        payload = self._request(
            "GET", f"/api/integration/accounts/{quoted}/fans", timeout=30)
        self._raise_payload(payload)
        raw_items = self._find_list(payload, "fans")
        fans: List[Dict[str, Any]] = []
        seen = set()
        for raw in raw_items:
            item = self._norm_fan(raw)
            if not item:
                continue
            key = str(item["room_id"])
            if key in seen:
                continue
            seen.add(key)
            fans.append(item)
        with self._lock:
            self._fans_cache[account_id] = {"at": time.time(), "fans": [dict(x) for x in fans]}
        return fans

    def glowsticks(self, account_id: str) -> int:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        payload = self._request(
            "GET", f"/api/integration/accounts/{quoted}/glowsticks", timeout=30)
        self._raise_payload(payload)
        node = self._read_dict(payload)
        for key in ("glow_stick_count", "count", "glowStickCount"):
            if key in node and node.get(key) is not None:
                try:
                    return int(float(str(node.get(key))))
                except (TypeError, ValueError):
                    pass
        raise _DouyuError("斗鱼服务未返回荧光棒数量")

    def balance(self, account_id: str) -> int:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        payload = self._request(
            "GET", f"/api/integration/accounts/{quoted}/balance", timeout=30)
        self._raise_payload(payload)
        node = self._read_dict(payload)
        for key in ("fish_ball_balance", "balance", "balanceValue", "ywBalance"):
            if key in node and node.get(key) is not None:
                try:
                    return int(float(str(node.get(key))))
                except (TypeError, ValueError):
                    pass
        raise _DouyuError("斗鱼服务未返回鱼丸余额")

    def logs(self, account_id: str) -> List[Dict[str, Any]]:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        payload = self._request(
            "GET", f"/api/integration/accounts/{quoted}/logs", timeout=20)
        self._raise_payload(payload)
        items = self._find_list(payload, "logs")
        return [self._norm_log(x) for x in items]

    def clear_logs(self, account_id: str) -> Any:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        payload = self._request(
            "DELETE", f"/api/integration/accounts/{quoted}/logs", timeout=20)
        self._raise_payload(payload)
        return payload

    def runs(self, account_id: str, limit: int = 10) -> List[Dict[str, Any]]:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        try:
            lim = max(1, min(int(limit or 10), 50))
        except (TypeError, ValueError):
            lim = 10
        payload = self._request(
            "GET", f"/api/integration/accounts/{quoted}/runs?limit={lim}", timeout=20)
        self._raise_payload(payload)
        items = self._find_list(payload, "runs")
        return [item for item in items if isinstance(item, dict)]

    @staticmethod
    def _run_record_key(record: Dict[str, Any]) -> Tuple[Any, ...]:
        return (
            str(record.get("type") or ""),
            str(record.get("startedAt") or ""),
            str(record.get("finishedAt") or ""),
            str(record.get("ok")),
        )

    def _format_task_result(self, task: str, record: Dict[str, Any]) -> str:
        meta = _DOUYU_TASKS.get(task) or {}
        label = str(record.get("label") or meta.get("label") or task)
        ok = record.get("ok")
        status = "成功" if ok is True else ("失败" if ok is False else "未知")
        title = "✅" if ok is True else ("❌" if ok is False else "⚠️")
        when = self._format_run_time(record.get("finishedAt") or record.get("startedAt"))
        lines = [f"{title} {label}执行{status}", f"运行状态：{status}", f"结束时间：{when}"]
        if record.get("error"):
            lines.append(f"错误：{str(record.get('error'))[:300]}")
        intimacy = record.get("intimacy") if isinstance(record.get("intimacy"), list) else []
        for target in intimacy[:6]:
            if not isinstance(target, dict):
                continue
            name = str(target.get("name") or target.get("roomId") or "未知主播")
            room_id = target.get("roomId", "—")
            delta = target.get("delta")
            extra = f"，亲密度 +{delta}" if delta is not None else ""
            lines.append(f"赠送：{name}（房间 {room_id}）{extra}")
        logs = record.get("logs") if isinstance(record.get("logs"), list) else []
        messages = [str(item).strip() for item in logs if str(item or "").strip()]
        if messages:
            lines.append("日志：")
            for line in messages[-6:]:
                lines.append(f"  {line[:200]}")
        else:
            lines.append("日志：暂无")
        return "\n".join(lines)

    def _watch_task_result(self, account_id: str, task: str, talker: str,
                           baseline: set) -> None:
        meta = _DOUYU_TASKS.get(task) or {}
        label = str(meta.get("label") or task)
        deadline = time.monotonic() + _DOUYU_TASK_RESULT_TIMEOUT
        last_error = ""
        while time.monotonic() < deadline:
            time.sleep(_DOUYU_TASK_RESULT_POLL)
            try:
                runs = self.runs(account_id, limit=10)
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                continue
            for record in runs[:10]:
                if str(record.get("type") or "") != task:
                    continue
                if self._run_record_key(record) in baseline:
                    continue
                try:
                    self._send(talker, self._format_task_result(task, record))
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[Douyu] 推送任务结果失败：{exc!r}")
                return
        tail = f"\n最近错误：{last_error[:160]}" if last_error else ""
        try:
            self._send(talker, f"⏳ {label}执行超过 {int(_DOUYU_TASK_RESULT_TIMEOUT)} 秒，暂未拿到结果{tail}\n可发 /斗鱼 8 查看【最近执行】。")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[Douyu] 推送任务超时结果失败：{exc!r}")

    def start_task_with_result(self, ctx: Dict[str, Any], account_id: str, task: str) -> str:
        baseline: set = set()
        try:
            for record in self.runs(account_id, limit=10):
                baseline.add(self._run_record_key(record))
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[Douyu] 读取任务基线失败：{exc!r}")
        self.run_task(account_id, task)
        meta = _DOUYU_TASKS.get(task) or {}
        label = str(meta.get("label") or task)
        threading.Thread(
            target=self._watch_task_result,
            args=(account_id, task, ctx["talker"], baseline),
            name=f"douyu-result-{task}",
            daemon=True,
        ).start()
        return f"已开始执行{label}，完成后会回报成功/失败和日志。"

    def delete_account(self, account_id: str) -> Any:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        payload = self._request(
            "DELETE", f"/api/integration/accounts/{quoted}", timeout=30)
        self._raise_payload(payload)
        return payload

    def qr_start(self, mode: str = "add", target_account_id: str = "") -> Dict[str, Any]:
        body: Dict[str, Any] = {"mode": "auto" if mode == "auto" else ("relogin" if mode == "relogin" else "add")}
        if target_account_id:
            body["target_account_id"] = str(target_account_id)
        payload = self._request(
            "POST", "/api/integration/qr/start", body, timeout=60)
        self._raise_payload(payload)
        node = self._read_dict(payload)
        sid = str(node.get("session_id") or node.get("sessionId") or "").strip()
        qr = str(node.get("qr_image_data_url") or node.get("qrImageDataUrl")
                 or node.get("qr") or "").strip()
        try:
            expires = float(node.get("expires_at") or node.get("expiresAt") or 0)
        except (TypeError, ValueError):
            expires = 0.0
        if expires > 10 ** 12:
            expires /= 1000.0
        if not sid:
            raise _DouyuError("斗鱼扫码登录未返回会话 ID")
        return {
            "session_id": sid,
            "status": str(node.get("status") or "waiting"),
            "qr_image_data_url": qr,
            "expires_at": expires or (time.time() + 300.0),
        }

    def qr_poll(self, session_id: str) -> Dict[str, Any]:
        sid = urllib.parse.quote(str(session_id or ""), safe="")
        payload = self._request(
            "POST", f"/api/integration/qr/{sid}/poll", timeout=60)
        self._raise_payload(payload)
        node = self._read_dict(payload)
        try:
            expires = float(node.get("expires_at") or node.get("expiresAt") or 0)
        except (TypeError, ValueError):
            expires = 0.0
        if expires > 10 ** 12:
            expires /= 1000.0
        return {
            "session_id": str(node.get("session_id") or node.get("sessionId") or session_id),
            "status": str(node.get("status") or "").strip().lower(),
            "message": str(node.get("message") or ""),
            "error": str(node.get("error") or ""),
            "account_id": str(node.get("account_id") or node.get("accountId") or "").strip(),
            "douyu_uid": str(node.get("douyu_uid") or node.get("douyuUid")
                             or node.get("uid") or "").strip(),
            "display_name": str(node.get("display_name") or node.get("displayName")
                                or node.get("name") or "").strip(),
            "expires_at": expires,
        }

    # ---------------------------------------------------------------- 任务配置

    @staticmethod
    def _default_task(task: str) -> Dict[str, Any]:
        meta = _DOUYU_TASKS[task]
        base: Dict[str, Any] = {
            "enabled": task not in ("yubaCheckIn", "signIn"),
            "cron": meta["default_cron"],
        }
        if task == "keepalive":
            base.update({"allocationMode": "fixed", "roomAllocations": {}})
        elif task == "doubleCard":
            base.update({
                "giftScope": "glowStick",
                "participatingRoomIds": [],
                "allocationMode": "weighted_multiplier",
                "roomAllocations": {},
            })
        elif task == "expiringGift":
            base.update({
                "thresholdHours": 24,
                "allocationMode": "weighted",
                "roomAllocations": {"428250": {"weight": 100}},
            })
        elif task == "yubaCheckIn":
            base["mode"] = "followed"
        return copy.deepcopy(base)

    @classmethod
    def _clean_allocations(cls, mode: str, raw: Any) -> Dict[str, Dict[str, Any]]:
        if not isinstance(raw, dict):
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        for key, value in raw.items():
            if not isinstance(value, dict):
                continue
            k = str(key).strip()
            if not k:
                continue
            if mode == "fixed":
                try:
                    count = int(value.get("count", 1))
                except (TypeError, ValueError):
                    count = 1
                if count < 1:
                    count = 1
                out[k] = {"count": count}
            else:
                try:
                    weight = float(value.get("weight", 1))
                except (TypeError, ValueError):
                    weight = 1.0
                if weight <= 0:
                    weight = 1.0
                out[k] = {"weight": int(weight) if weight.is_integer() else weight}
        return out

    def _normalize_full_task(self, task: str, raw: Any) -> Dict[str, Any]:
        meta = _DOUYU_TASKS[task]
        full = self._default_task(task)
        if isinstance(raw, dict):
            for key, value in raw.items():
                full[key] = copy.deepcopy(value)
        full["enabled"] = bool(full.get("enabled"))
        cron = full.get("cron")
        if not isinstance(cron, str) or not cron.strip():
            full["cron"] = meta["default_cron"]
        if task in ("keepalive", "doubleCard", "expiringGift"):
            mode = str(full.get("allocationMode") or "").strip()
            allowed = ("weighted", "fixed", "weighted_multiplier") \
                if task == "doubleCard" else ("weighted", "fixed")
            if mode not in allowed:
                mode = str(self._default_task(task)["allocationMode"])
            full["allocationMode"] = mode
            full["roomAllocations"] = self._clean_allocations(
                mode, full.get("roomAllocations"))
        if task == "doubleCard":
            scope = str(full.get("giftScope") or "").strip()
            full["giftScope"] = scope if scope in ("glowStick", "limitedTime") else "glowStick"
            ids: List[int] = []
            raw_ids = full.get("participatingRoomIds")
            if isinstance(raw_ids, list):
                for item in raw_ids:
                    try:
                        val = int(item)
                    except (TypeError, ValueError):
                        continue
                    if val not in ids:
                        ids.append(val)
            full["participatingRoomIds"] = ids
        if task == "expiringGift":
            try:
                threshold = float(full.get("thresholdHours") or 24)
            except (TypeError, ValueError):
                threshold = 24.0
            if threshold <= 0:
                threshold = 24.0
            full["thresholdHours"] = int(threshold) if threshold.is_integer() else threshold
        if task == "yubaCheckIn":
            full["mode"] = "followed"
        return full

    def _fetch_task(self, account_id: str, task: str) -> Dict[str, Any]:
        account = self.config(account_id)
        tasks = account.get("tasks") if isinstance(account.get("tasks"), dict) else {}
        raw = tasks.get(task) if isinstance(tasks.get(task), dict) else {}
        return self._normalize_full_task(task, raw)

    def _task_states_from_config(self, account_id: str) -> Optional[Dict[str, bool]]:
        try:
            account = self.config(account_id)
        except Exception:  # noqa: BLE001
            return None
        tasks = account.get("tasks") if isinstance(account.get("tasks"), dict) else {}
        states: Dict[str, bool] = {}
        for task in _DOUYU_TASK_ORDER:
            raw = tasks.get(task) if isinstance(tasks.get(task), dict) else {}
            states[task] = bool(raw.get("enabled"))
        return states

    @staticmethod
    def _task_states_from_summary(summary: Any) -> Optional[Dict[str, bool]]:
        if not isinstance(summary, dict) or not summary:
            return None
        states: Dict[str, bool] = {}
        for task in _DOUYU_TASK_ORDER:
            if task in summary:
                states[task] = bool(summary.get(task))
        return states or None

    # ---------------------------------------------------------------- 文本/状态辅助

    @staticmethod
    def _enabled_text(value: Any) -> str:
        if value is None:
            return "—"
        return "开" if bool(value) else "关"

    @staticmethod
    def _short_status(status: str) -> str:
        status = str(status or "").strip().lower()
        if status == "active":
            return "正常"
        if status == "partial":
            return "部分失效"
        if status in ("expired", "never", "invalid"):
            return "已过期"
        return "未知" if not status else status

    @staticmethod
    def _login_line(status: str) -> str:
        status = str(status or "").strip().lower()
        if status == "active":
            return "正常"
        if status in _DOUYU_INVALID_STATUSES:
            return "登录已过期，请重新登录"
        return "未知" if not status else status

    @staticmethod
    def _success_status(status: str) -> str:
        status = str(status or "").strip().lower()
        if status in ("active", "complete", ""):
            return "正常"
        if status == "partial":
            return "部分完成（鱼吧登录态未保存）"
        return DouyuBot._login_line(status)

    @staticmethod
    def _cron_label(task: str, cron: Any) -> str:
        text = str(cron or "").strip()
        if not text:
            return "默认推荐"
        return _DOUYU_CRON_LABELS.get(text, "自定义时间（WebUI 设置）")

    @staticmethod
    def _scope_label(scope: Any) -> str:
        return "限时礼物" if str(scope or "") == "limitedTime" else "荧光棒"

    def _last_check_label(self) -> str:
        if not self._last_check:
            return "—"
        try:
            return time.strftime("%H:%M", time.localtime(self._last_check))
        except Exception:  # noqa: BLE001
            return "—"

    def _target_label(self, account_id: str, task: str, cfg: Dict[str, Any]) -> str:
        alloc = cfg.get("roomAllocations") if isinstance(cfg.get("roomAllocations"), dict) else {}
        if not alloc:
            return "未设置"
        keys = {str(k) for k in alloc.keys()}
        try:
            fans = self.fans(account_id)
        except Exception:  # noqa: BLE001
            fans = []
        fan_ids = {str(f.get("room_id")) for f in fans}
        if fan_ids and keys == fan_ids:
            return "全部粉丝牌"
        if len(keys) == 1:
            return "指定主播"
        return f"指定主播（{len(keys)} 个）"

    # ---------------------------------------------------------------- 菜单上下文

    @staticmethod
    def _ctx(payload: Dict[str, Any]) -> Dict[str, Any]:
        talker = str(payload.get("talker") or "").strip()
        sender = str(payload.get("sender") or "").strip()
        # 群聊必须按发送者 wxid 隔离菜单状态；没有 sender 的群消息不建立共享菜单，
        # 避免一个成员打开菜单后把其他成员的序号消息误拦截。
        wxid = sender or ("" if talker.endswith("@chatroom") else talker)
        display_name = str(payload.get("senderGroupName") or "").strip() \
            or str(payload.get("senderName") or "").strip()
        is_admin = False
        return {
            "talker": talker,
            "wxid": wxid,
            "sender": sender,
            "display_name": display_name,
            "is_admin": is_admin,
            "payload": payload,
        }

    def _ctx_with_admin(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        try:
            ctx["is_admin"] = bool(self.plugin.is_admin_talker(
                ctx.get("talker") or "", ctx.get("sender") or ""))
        except Exception:  # noqa: BLE001
            ctx["is_admin"] = False
        return ctx

    def _get_menu(self, wxid: str, talker: str) -> Optional[Dict[str, Any]]:
        key = (str(wxid or ""), str(talker or ""))
        now = time.time()
        with self._lock:
            state = self._menus.get(key)
            if not state:
                return None
            if float(state.get("expires") or 0) < now:
                self._menus.pop(key, None)
                return None
            return state

    def _store_menu(self, state: Dict[str, Any], wxid: str, talker: str) -> None:
        key = (str(wxid or ""), str(talker or ""))
        now = time.time()
        state["expires"] = now + _DOUYU_MENU_TTL
        with self._lock:
            if len(self._menus) > 500:
                for k, v in list(self._menus.items()):
                    if float(v.get("expires") or 0) < now:
                        self._menus.pop(k, None)
            self._menus[key] = state

    def _clear_menu(self, wxid: str, talker: str) -> None:
        with self._lock:
            self._menus.pop((str(wxid or ""), str(talker or "")), None)

    @staticmethod
    def _parse_slash(content: str) -> Optional[Tuple[str, List[str]]]:
        raw = str(content or "").strip().replace("／", "/")
        if not raw.startswith("/"):
            return None
        parts = raw.split()
        if not parts:
            return None
        head = parts[0]
        if head == "/斗鱼":
            return "menu", parts[1:]
        if head == "/斗鱼签到":
            return "menu", ["6"]
        # 兼容用户常见的无空格写法：/斗鱼7、/斗鱼8、/斗鱼5
        if head.startswith("/斗鱼") and head[len("/斗鱼"):].isdigit():
            return "menu", [head[len("/斗鱼"):], *parts[1:]]
        if head == "/斗鱼账号":
            return "account", parts[1:]
        if head == "/斗鱼粉丝牌":
            return "fans", parts[1:]
        if head == "/斗鱼登录":
            return "login", parts[1:]
        if head == "/斗鱼解绑":
            return "unbind", parts[1:]
        if head == "/斗鱼删除":
            return "delete", parts[1:]
        if head.startswith("/斗鱼"):
            return "unknown", parts[1:]
        return None

    @staticmethod
    def _is_menu_input(state: Dict[str, Any], text: str) -> bool:
        t = str(text or "").strip().translate(_DOUYU_FULLWIDTH)
        if not t:
            return False
        if t == "0":
            return True
        view = str(state.get("view") or "")
        if view == "target_pick":
            return bool(re.fullmatch(r"[0-9,\s]+", t)) and any(ch.isdigit() for ch in t)
        if view == "weight_input":
            return bool(re.fullmatch(r"[0-9=,.\-+\s]+", t)) and ("=" in t or t == "0")
        return bool(re.fullmatch(r"\d+", t))

    # ---------------------------------------------------------------- 登录流程

    def _start_login(self, ctx: Dict[str, Any]) -> None:
        talker = str(ctx.get("talker") or "")
        wxid = str(ctx.get("wxid") or "")
        # 通用扫码：二维码不绑定发码人的账号，任何人扫到哪个斗鱼账号，
        # 服务端 auto 模式就更新/创建哪个账号；绑定归属由返回账号 ID 判断。
        mode = "auto"
        target = ""
        try:
            start = self.qr_start(mode, target)
        except _DouyuError as exc:
            self._send(talker, f"斗鱼登录失败：{exc}")
            return
        sid = str(start.get("session_id") or "")
        if not sid:
            self._send(talker, "斗鱼登录失败：未返回扫码会话 ID")
            return
        session = {
            "session_id": sid,
            "wxid": wxid,
            "talker": talker,
            "wx_display_name": str(ctx.get("display_name") or ""),
            "expires_at": float(start.get("expires_at") or (time.time() + 300.0)),
            "scanned_notified": False,
            "confirmed_polls": 0,
        }
        with self._lock:
            self._sessions[sid] = session
        self._send(talker, "正在生成斗鱼登录二维码…")
        self._send_qr(talker, start.get("qr_image_data_url") or "")
        threading.Thread(target=self._poll_loop, args=(sid,), daemon=True,
                         name="douyu-qr-poll").start()

    def _send_qr(self, talker: str, qr: str) -> None:
        qr = str(qr or "").strip()
        if not qr:
            self._send(talker, "斗鱼二维码生成失败，请重新 /斗鱼登录")
            return
        if qr.startswith("http://") or qr.startswith("https://"):
            try:
                self.plugin.enqueue_image_for_wechat(talker, qr)
            except Exception as exc:  # noqa: BLE001
                self._send(talker, f"斗鱼二维码发送失败：{exc}")
                return
            self._send(talker, "请用微信扫一扫上面的二维码并确认登录。")
            return
        raw_b64 = qr.split(",", 1)[1] if qr.startswith("data:") and "," in qr else qr
        try:
            raw = base64.b64decode(raw_b64)
        except Exception:
            raw = b""
        if not raw:
            self._send(talker, "斗鱼二维码生成失败，请重新 /斗鱼登录")
            return
        try:
            upload_dir = str(getattr(self.plugin, "_CHAT_UPLOAD_DIR", "") or "")
            if not upload_dir:
                upload_dir = tempfile.gettempdir()
            os.makedirs(upload_dir, exist_ok=True)
            key = "douyu_qr_" + uuid.uuid4().hex[:20]
            path = os.path.join(upload_dir, key + "__douyu_qr.png")
            with open(path, "wb") as fh:
                fh.write(raw)
            base = str(getattr(self.plugin, "_bridge_public_base", "") or "").rstrip("/")
            if not base:
                try:
                    base = str(self.plugin.get_data("bridge_public_base") or "").rstrip("/")
                except Exception:  # noqa: BLE001
                    base = ""
            if not base:
                self._send(talker, "二维码已生成，但 MoviePilot 没有桥接回源地址，无法发送图片")
                return
            token, _port = self.plugin._host_credential()
            query = "key=" + urllib.parse.quote(key) + "&name=douyu_qr.png"
            if token:
                query += "&apikey=" + urllib.parse.quote(str(token))
            url = f"{base}/api/v1/plugin/WxMovieBot/chat_file_get?{query}"
            self.plugin.enqueue_image_for_wechat(talker, url)
            self._send(talker, "请用微信扫一扫上面的二维码并确认登录。")
        except Exception as exc:  # noqa: BLE001
            self._send(talker, f"斗鱼二维码发送失败：{exc}")

    def _finish_session(self, sid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._sessions.pop(sid, None)

    def _complete_login(self, sid: str, state: Dict[str, Any]) -> None:
        session = self._finish_session(sid)
        if not session:
            return
        talker = str(session.get("talker") or "")
        account_id = str(state.get("account_id") or "").strip()
        uid = str(state.get("douyu_uid") or "").strip()
        name = str(state.get("display_name") or "").strip()
        status = str(state.get("status") or "").strip().lower()
        if account_id and (not uid or not name):
            try:
                for acct in self.accounts():
                    if acct.get("account_id") == account_id:
                        uid = uid or acct.get("douyu_uid") or ""
                        name = name or acct.get("display_name") or ""
                        if not status or status == "complete":
                            status = acct.get("login_status") or status
                        break
            except Exception:  # noqa: BLE001
                pass
        if not account_id:
            try:
                existing = self._binding(str(session.get("wxid") or ""))
                if existing and existing.get("account_id"):
                    account_id = str(existing.get("account_id"))
                else:
                    accounts = self.accounts()
                    match = next((a for a in accounts
                                  if uid and a.get("douyu_uid") == uid), None)
                    if not match and accounts:
                        match = accounts[-1]
                    if match:
                        account_id = str(match.get("account_id") or "")
                        uid = uid or str(match.get("douyu_uid") or "")
                        name = name or str(match.get("display_name") or "")
                        status = status or str(match.get("login_status") or "")
            except Exception:  # noqa: BLE001
                pass
        if not account_id:
            self._send(talker, "斗鱼登录成功但上游未返回账号信息，请稍后在斗鱼 WebUI 查看。")
            return
        final_status = "active" if status in ("complete", "active", "") else (
            "partial" if status == "partial" else status)
        ctx = {
            "wxid": session.get("wxid") or session.get("talker") or "",
            "talker": talker,
            "display_name": session.get("wx_display_name") or "",
        }
        try:
            rec = self._bind_account(ctx, account_id, uid, name, final_status)
        except _DouyuError as exc:
            self._send(talker, f"斗鱼登录已完成，但无法绑定：{exc}")
            return
        owner_wxid = str(rec.get("_owner_wxid") or ctx.get("wxid") or "")
        owner_name = self._wx_display_nickname(owner_wxid, talker, rec)
        owner_label = owner_name if owner_name and owner_name != "微信用户" else (
            "当前微信" if owner_wxid == str(ctx.get("wxid") or "") or owner_wxid == str(session.get("wxid") or "") else "原绑定微信")
        lines = [
            f"✅ 斗鱼账号「{rec.get('display_name') or name or account_id}」登录成功",
            f"账号 ID：{rec.get('account_id') or account_id}",
            f"UID：{rec.get('douyu_uid') or uid or '—'}",
            f"昵称：{rec.get('display_name') or name or '—'}",
            f"归属：{owner_label}",
            f"登录：{self._success_status(final_status)}",
        ]
        self._send(talker, "\n".join(lines))

    def _poll_loop(self, sid: str) -> None:
        while not self._stop.is_set():
            with self._lock:
                session = self._sessions.get(sid)
                if not session:
                    return
                session = dict(session)
            talker = str(session.get("talker") or "")
            expires_at = float(session.get("expires_at") or 0)
            now = time.time()
            try:
                state = self.qr_poll(sid)
            except _DouyuError as exc:
                if exc.status == 404 or "不存在" in exc.message:
                    self._finish_session(sid)
                    self._send(talker, "斗鱼登录二维码已过期，请重新 /斗鱼登录")
                    return
                if expires_at and now >= expires_at:
                    self._finish_session(sid)
                    self._send(talker, f"斗鱼登录超时：{exc.message}")
                    return
                if self._stop.wait(2.0):
                    return
                continue
            status = str(state.get("status") or "").strip().lower()
            if status == "scanned":
                notify = False
                with self._lock:
                    live = self._sessions.get(sid)
                    if live and not live.get("scanned_notified"):
                        live["scanned_notified"] = True
                        notify = True
                if notify:
                    self._send(talker, "已扫码，请在微信中确认登录。")
            elif status in ("complete", "partial"):
                self._complete_login(sid, state)
                return
            elif status == "confirmed":
                count = 0
                with self._lock:
                    live = self._sessions.get(sid)
                    if live:
                        live["confirmed_polls"] = int(live.get("confirmed_polls") or 0) + 1
                        count = live["confirmed_polls"]
                if count >= 5 and state.get("account_id"):
                    fallback = dict(state)
                    fallback["status"] = "partial"
                    self._complete_login(sid, fallback)
                    return
            elif status in ("expired", "failed", "cancelled"):
                self._finish_session(sid)
                msg = state.get("message") or state.get("error") or ""
                if status == "expired":
                    self._send(talker, "斗鱼登录二维码已过期，请重新 /斗鱼登录")
                elif status == "cancelled":
                    self._send(talker, "斗鱼登录已取消。")
                else:
                    self._send(talker, f"斗鱼登录失败：{msg or '未知错误'}")
                return
            if expires_at and now >= expires_at + 1:
                self._finish_session(sid)
                self._send(talker, "斗鱼登录二维码已过期，请重新 /斗鱼登录")
                return
            if self._stop.wait(2.0):
                return

    # ---------------------------------------------------------------- 账号过期监测

    def _monitor_loop(self) -> None:
        while not self._stop.wait(_DOUYU_MONITOR_TICK):
            try:
                self.monitor_tick()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[Douyu] 过期监测异常：{exc!r}")

    def _wx_display_nickname(self, wxid: str, talker: str = "",
                             rec: Optional[Dict[str, Any]] = None) -> str:
        """绑定归属展示：优先绑定记录/群昵称，其次微信联系人 SQL；绝不回退显示 wxid。"""
        wxid = str(wxid or "").strip()
        if not wxid:
            return "微信用户"
        if rec:
            stored = str(rec.get("wx_nickname") or "").strip()
            if stored:
                return stored
        try:
            nicks = getattr(self.plugin, "_group_nicks", None) or {}
            name = str(nicks.get(f"{talker}|{wxid}") or "").strip()
            if name:
                return name
        except Exception:  # noqa: BLE001
            pass
        try:
            esc = wxid.replace("'", "''")
            res = self.plugin.run_sql_sync(
                "SELECT nickname, conRemark FROM rcontact "
                f"WHERE username='{esc}' LIMIT 1", wait=2)
            result = (res or {}).get("result") if isinstance(res, dict) else None
            rows = (result or {}).get("rows") if isinstance(result, dict) else None
            if rows and isinstance(rows[0], (list, tuple)):
                for value in list(rows[0])[:2]:
                    name = str(value or "").strip()
                    if name and name != wxid:
                        return name
        except Exception:  # noqa: BLE001
            pass
        return "微信用户"

    def _mention_name(self, talker: str, wxid: str, rec: Dict[str, Any]) -> str:
        stored = str(rec.get("wx_nickname") or "").strip()
        if stored:
            return stored
        try:
            nicks = getattr(self.plugin, "_group_nicks", None) or {}
            name = str(nicks.get(f"{talker}|{wxid}") or "").strip()
            if name:
                return name
        except Exception:  # noqa: BLE001
            pass
        return wxid

    def _send_expiry_alert(self, rec: Dict[str, Any], acct: Dict[str, Any]) -> None:
        wxid = str(rec.get("wxid") or "")
        talker = str(rec.get("bind_talker") or rec.get("talker") or wxid).strip()
        if not talker:
            return
        name = str(acct.get("display_name") or rec.get("display_name")
                   or rec.get("account_id") or "").strip()
        text = f"你的斗鱼账号「{name}」登录已过期，请发送 /斗鱼登录 重新扫码。"
        if talker.endswith("@chatroom"):
            # 现有 WxBridge 出站只消费文本；按群聊 @昵称\u2005 格式带前缀，
            # 并把目标 wxid 放进 mention 字段供模块后续支持 atuserlist。
            mention_name = self._mention_name(talker, wxid, rec)
            content = f"@{mention_name}\u2005{text}"
            try:
                self.plugin._bridge_enqueue(talker, content, mention=wxid)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[Douyu] 群聊过期提醒入队失败（{talker}）：{exc!r}")
            return
        self._send(talker, text)

    def monitor_tick(self, now: Optional[float] = None) -> int:
        if not self._enabled():
            return 0
        with self._lock:
            bindings = self._load_bindings()
        stamp = float(now if now is not None else time.time())
        if not bindings:
            self._last_check = stamp
            return 0
        try:
            accounts = self.accounts()
        except Exception as exc:  # noqa: BLE001 - 上游读取失败不误报
            logger.debug(f"[Douyu] 过期监测读取账号失败：{exc!r}")
            return 0
        self._last_check = stamp
        by_id = {str(a.get("account_id") or ""): a for a in accounts
                 if a.get("account_id")}
        changed = False
        alerts: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        for wxid, rec in bindings.items():
            aid = str(rec.get("account_id") or "").strip()
            if not aid:
                continue
            acct = by_id.get(aid)
            if not acct:
                continue  # 上游没有这个账号：不误报
            status = self._norm_status(acct.get("login_status"))
            if not status:
                continue
            if rec.get("login_status") != status:
                rec["login_status"] = status
                changed = True
            for fld in ("display_name", "douyu_uid"):
                val = str(acct.get(fld) or "").strip()
                if val and rec.get(fld) != val:
                    rec[fld] = val
                    changed = True
            rec["wxid"] = rec.get("wxid") or wxid
            if status in _DOUYU_ALERT_STATUSES:
                if rec.get("alert_state") != "invalid":
                    rec["alert_state"] = "invalid"
                    changed = True
                    alerts.append((dict(rec), dict(acct)))
            elif status == "active" and rec.get("alert_state"):
                rec.pop("alert_state", None)
                changed = True
        if changed:
            self._save_bindings(bindings)
        for rec, acct in alerts:
            try:
                self._send_expiry_alert(rec, acct)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[Douyu] 发送账号过期提醒失败：{exc!r}")
        return len(alerts)

    # ---------------------------------------------------------------- 命令入口

    def handle_command(self, payload: Dict[str, Any], content: str) -> bool:
        if not self._enabled():
            return False
        ctx = self._ctx_with_admin(self._ctx(payload))
        talker = ctx["talker"]
        wxid = ctx["wxid"]
        if not talker or not wxid:
            return False
        raw = str(content or "").strip()
        parsed = self._parse_slash(raw)
        if parsed is not None:
            if not self._in_targets(talker):
                return True  # 不在 douyu_command_targets：静默消费，不响应
            action, args = parsed
            if action == "unknown":
                self._send(talker, "斗鱼命令已精简：发 /斗鱼 打开菜单，或发 /斗鱼登录 扫码。")
                return True
            if action == "account":
                self._send(talker, self._render_account(ctx))
                return True
            if action == "fans":
                self._cmd_fans(ctx)
                return True
            if action == "login":
                self._start_login(ctx)
                return True
            if action == "unbind":
                self._cmd_unbind(ctx, args)
                return True
            if action == "delete":
                self._cmd_delete(ctx, args)
                return True
            if action == "menu":
                self._cmd_menu(ctx, args)
                return True
            return True
        # 非斜杠：只有存在未过期菜单上下文且是序号/选择输入才拦截
        if not self._in_targets(talker):
            return False
        state = self._get_menu(wxid, talker)
        if not state:
            return False
        if raw == "/取消":
            self._clear_menu(wxid, talker)
            self._send(talker, "已退出斗鱼菜单。")
            return True
        if not self._is_menu_input(state, raw):
            return False
        try:
            reply, exited = self._navigate(state, raw, ctx)
        except _DouyuError as exc:
            reply, exited = f"斗鱼操作失败：{exc}", False
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[Douyu] 菜单输入处理异常：{exc!r}")
            reply, exited = f"斗鱼操作失败：{exc}", False
        if exited:
            self._clear_menu(wxid, talker)
        else:
            self._store_menu(state, wxid, talker)
        if reply:
            self._send(talker, reply)
        return True

    def _cmd_menu(self, ctx: Dict[str, Any], args: List[str]) -> None:
        talker = ctx["talker"]
        wxid = ctx["wxid"]
        state: Dict[str, Any] = {"view": "main"}
        if not args:
            self._store_menu(state, wxid, talker)
            self._send(talker, self._render_main(ctx, state))
            return
        reply = ""
        exited = False
        for token in args:
            try:
                reply, exited = self._navigate(state, token, ctx)
            except _DouyuError as exc:
                reply, exited = f"斗鱼操作失败：{exc}", False
                break
            except Exception as exc:  # noqa: BLE001
                logger.error(f"[Douyu] /斗鱼 参数处理异常：{exc!r}")
                reply, exited = f"斗鱼操作失败：{exc}", False
                break
            if exited:
                break
        if exited:
            self._clear_menu(wxid, talker)
        else:
            self._store_menu(state, wxid, talker)
        if reply:
            self._send(talker, reply)

    @staticmethod
    def _fmt_experience(value: Any) -> str:
        if value is None or str(value).strip() == "":
            return "上游未提供"
        text = str(value).strip().replace(",", "")
        try:
            num = float(text)
            if num == int(num):
                return f"{int(num):,}"
            return f"{num:,.1f}"
        except (TypeError, ValueError):
            return str(value).strip()

    @classmethod
    def _fan_experience(cls, fan: Dict[str, Any]) -> Tuple[str, str, str]:
        raw = str(fan.get("intimacy") or "").strip()
        current_s, needed_s = (raw.split("/", 1) + [""])[:2] if "/" in raw else (raw, "")
        current_s = cls._fmt_experience(current_s)
        needed_s = cls._fmt_experience(needed_s) if needed_s else "上游未提供"
        if current_s != "上游未提供" and needed_s != "上游未提供":
            try:
                remaining = float(str(fan.get("intimacy") or "").split("/", 1)[1].replace(",", "")) - \
                    float(str(fan.get("intimacy") or "").split("/", 1)[0].replace(",", ""))
                remaining_s = cls._fmt_experience(max(0.0, remaining))
            except (IndexError, TypeError, ValueError):
                remaining_s = "上游未提供"
        else:
            remaining_s = "上游未提供"
        return current_s, needed_s, remaining_s

    def _render_fans(self, ctx: Dict[str, Any]) -> str:
        rec = self._binding(ctx["wxid"])
        if not rec or not rec.get("account_id"):
            return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。"
        account_id = str(rec.get("account_id") or "")
        try:
            fans = self.fans(account_id, refresh=True)
        except _DouyuError as exc:
            return f"读取粉丝牌失败：{exc}"
        if not fans:
            return "没有读取到粉丝牌列表。"
        lines = [f"🐟 斗鱼粉丝牌（共 {len(fans)} 个）", ""]
        for fan in fans:
            name = str(fan.get("name") or fan.get("room_id") or "未知主播")
            room_id = fan.get("room_id", "—")
            level = fan.get("level")
            current, needed, remaining = self._fan_experience(fan)
            today = self._fmt_experience(fan.get("today"))
            rank = fan.get("rank")
            lines += [
                f"{name}（房间 {room_id}）",
                f"等级：{level if level is not None else '上游未提供'}",
                f"当前经验：{current}",
                f"升级所需经验：{needed}",
                f"还差经验：{remaining}",
                f"今日经验：{today}",
                f"排名：{rank if rank is not None else '上游未提供'}",
                "",
            ]
        return "\n".join(lines).rstrip()

    def _cmd_fans(self, ctx: Dict[str, Any]) -> None:
        self._send(ctx["talker"], self._render_fans(ctx))

    def _cmd_unbind(self, ctx: Dict[str, Any], args: Optional[List[str]] = None) -> None:
        talker = ctx["talker"]
        wxid = ctx["wxid"]
        args = args or []
        target = str(args[0] if args else wxid).strip()
        if not target:
            self._send(talker, "用法：/斗鱼解绑 [wxid]")
            return
        if target != wxid and not ctx.get("is_admin"):
            self._send(talker, "只有管理员可以解绑其他微信。")
            return
        self._clear_menu(wxid, talker)
        if target != wxid:
            with self._lock:
                for key in list(self._menus):
                    if key[0] == target:
                        self._menus.pop(key, None)
        if self._unbind_wxid(target):
            suffix = "（本地账号未删除）" if target == wxid else f"（微信 {target}，本地账号未删除）"
            self._send(talker, f"✅ 已解绑斗鱼账号{suffix}")
        else:
            self._send(talker, "还没有绑定斗鱼账号。" if target == wxid else f"微信 {target} 没有绑定斗鱼账号。")

    def _cmd_delete(self, ctx: Dict[str, Any], args: List[str]) -> None:
        talker = ctx["talker"]
        if not ctx.get("is_admin"):
            self._send(talker, "只有管理员可以删除斗鱼账号。")
            return
        if not args:
            self._send(talker, "用法：/斗鱼删除 <账号ID>")
            return
        aid = str(args[0] or "").strip()
        try:
            self.delete_account(aid)
        except _DouyuError as exc:
            if exc.status == 404 or "不存在" in exc.message:
                self._send(talker, f"没有找到斗鱼账号：{aid}")
            else:
                self._send(talker, f"删除斗鱼账号失败：{exc}")
            return
        with self._lock:
            bindings = self._load_bindings()
            removed = [w for w, rec in bindings.items()
                       if str(rec.get("account_id") or "") == aid]
            for w in removed:
                bindings.pop(w, None)
            if removed:
                self._save_bindings(bindings)
                with self._lock:
                    for key in list(self._menus):
                        if key[0] in removed:
                            self._menus.pop(key, None)
        self._send(talker, f"✅ 已删除斗鱼账号：{aid}（仅删除本地配置，不影响斗鱼官方账号）")

    # ---------------------------------------------------------------- 视图渲染

    def _menu_context(self, ctx: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        rec = self._binding(ctx["wxid"])
        if not rec:
            return None, None
        try:
            accounts = self.accounts()
        except Exception:  # noqa: BLE001
            return rec, None
        acct = next((a for a in accounts
                     if a.get("account_id") == rec.get("account_id")), None)
        return rec, acct

    def _render_main(self, ctx: Dict[str, Any], state: Optional[Dict[str, Any]] = None) -> str:
        rec, acct = self._menu_context(ctx)
        states: Optional[Dict[str, bool]] = None
        if rec:
            if acct:
                states = self._task_states_from_summary(acct.get("task_summary"))
            if states is None:
                states = self._task_states_from_config(str(rec.get("account_id") or ""))
        lines = ["🐟 斗鱼"]
        if rec:
            name = str((acct or {}).get("display_name") or rec.get("display_name")
                       or rec.get("account_id") or "斗鱼账号")
            status = str((acct or {}).get("login_status") or rec.get("login_status") or "")
            lines.append(f"账号：{name}（{self._short_status(status)}）")
        else:
            lines.append("账号：未绑定（发 /斗鱼登录 扫码绑定）")
        lines.append("")
        labels = [
            ("collectGift", "领取荧光棒"),
            ("keepalive", "粉丝牌保活"),
            ("doubleCard", "双倍礼物"),
            ("expiringGift", "临期礼物"),
            ("yubaCheckIn", "鱼吧签到"),
            ("signIn", "每日签到"),
        ]
        for idx, (task, label) in enumerate(labels, 1):
            val = states.get(task) if states is not None else None
            lines.append(f"{idx}. {label}    {self._enabled_text(val)}")
        lines += ["7. 我的账号", "8. 运行状态", "9. 粉丝牌", "10. 登录 / 重新登录", "11. 解绑"]
        if ctx.get("is_admin"):
            lines.append("12. 删除账号（管理员）")
        lines += ["", "回复序号操作，/取消 退出"]
        return "\n".join(lines)

    def _feature_text(self, ctx: Dict[str, Any], state: Dict[str, Any],
                      cfg: Optional[Dict[str, Any]] = None) -> str:
        task = str(state.get("task") or "")
        meta = _DOUYU_TASKS[task]
        if cfg is None:
            cfg = state.get("task_cfg")
        if not isinstance(cfg, dict):
            rec = self._binding(ctx["wxid"])
            if not rec:
                raise _DouyuError("还没有绑定斗鱼账号，请先发 /斗鱼登录")
            cfg = self._fetch_task(str(rec.get("account_id") or ""), task)
            state["task_cfg"] = copy.deepcopy(cfg)
        rec = self._binding(ctx["wxid"])
        acct: Dict[str, Any] = {}
        if rec and rec.get("account_id"):
            try:
                acct = next((a for a in self.accounts()
                             if a.get("account_id") == rec.get("account_id")), None) or {}
            except Exception:  # noqa: BLE001
                acct = {}
        owner_name = str(acct.get("display_name") or (rec or {}).get("display_name")
                         or (rec or {}).get("account_id") or "未绑定")
        lines = [
            meta["label"],
            f"账号：{owner_name}",
            f"状态：{'开启' if cfg.get('enabled') else '关闭'}",
            f"时间：{self._cron_label(task, cfg.get('cron'))}",
        ]
        if meta["has_targets"] and rec:
            lines.append(f"对象：{self._target_label(str(rec.get('account_id') or ''), task, cfg)}")
        if task == "doubleCard":
            lines.append(f"范围：{self._scope_label(cfg.get('giftScope'))}")
        if task == "expiringGift":
            try:
                threshold = int(float(cfg.get("thresholdHours") or 24))
            except (TypeError, ValueError):
                threshold = 24
            lines.append(f"提前：{threshold} 小时")
        lines += ["", f"1. {'关闭' if cfg.get('enabled') else '开启'}", "2. 改时间"]
        if meta["has_targets"]:
            lines.append("3. 改送给谁")
        lines.append("4. 马上执行")
        if meta["extra"] == "scope":
            lines.append("5. 双倍范围")
        elif meta["extra"] == "threshold":
            lines.append("5. 提前时间")
        lines.append("0. 返回")
        return "\n".join(lines)

    @staticmethod
    def _time_menu_text(task: str) -> str:
        meta = _DOUYU_TASKS[task]
        return "\n".join([
            f"请选择{meta['short']}时间：",
            "",
            "1. 默认推荐",
            "2. 每天 08:00",
            "3. 每天 20:00",
            "4. 每周三 08:00",
            "5. 每 6 小时",
            "6. 保持当前",
            "0. 返回",
        ])

    @staticmethod
    def _target_menu_text(task: str) -> str:
        label = _DOUYU_TASKS[task]["label"]
        return "\n".join([
            f"{label}送给谁？",
            "",
            "1. 全部粉丝牌（自动同步）",
            "2. 指定主播",
            "3. 清空",
            "0. 返回",
        ])

    def _pick_menu_text(self, state: Dict[str, Any]) -> str:
        fans = state.get("fans") if isinstance(state.get("fans"), list) else []
        lines = ["请选择主播（可多选，回复序号如 1,3）：", ""]
        for idx, fan in enumerate(fans, 1):
            lines.append(f"{idx}. {fan.get('name') or fan.get('room_id')}")
        lines += ["", "0. 返回"]
        return "\n".join(lines)

    def _weight_mode_text(self, state: Dict[str, Any]) -> str:
        selected = state.get("selected") if isinstance(state.get("selected"), list) else []
        lines = ["已选择："]
        for idx, fan in enumerate(selected, 1):
            lines.append(f"{idx}. {fan.get('name') or fan.get('room_id')}")
        lines += ["", "1. 等权重（默认）", "2. 设置权重", "0. 返回"]
        return "\n".join(lines)

    @staticmethod
    def _weight_prompt() -> str:
        return "\n".join([
            "请输入权重，例如：",
            "1=70,2=30",
            "",
            "也可以回复：",
            "1=3,2=2",
            "",
            "0. 返回",
        ])

    @staticmethod
    def _scope_menu_text() -> str:
        return "\n".join([
            "双倍礼物范围：",
            "1. 荧光棒",
            "2. 限时礼物",
            "0. 返回",
        ])

    @staticmethod
    def _threshold_menu_text() -> str:
        return "\n".join([
            "临期礼物提前多久：",
            "1. 12 小时",
            "2. 24 小时",
            "3. 48 小时",
            "0. 返回",
        ])

    def _render_account(self, ctx: Dict[str, Any]) -> str:
        rec = self._binding(ctx["wxid"])
        if not rec:
            return "\n".join([
                "我的斗鱼账号",
                "还没有绑定斗鱼账号。",
                "",
                "1. 重新登录",
                "2. 解绑",
                "0. 返回",
            ])
        acct: Dict[str, Any] = {}
        try:
            acct = next((a for a in self.accounts()
                         if a.get("account_id") == rec.get("account_id")), None) or {}
        except Exception:  # noqa: BLE001
            acct = {}
        name = str(acct.get("display_name") or rec.get("display_name")
                   or rec.get("account_id") or "—")
        uid = str(acct.get("douyu_uid") or rec.get("douyu_uid") or "—")
        status = str(acct.get("login_status") or rec.get("login_status") or "")
        try:
            count_value = self.glowsticks(str(rec.get("account_id") or ""))
            try:
                glowstick_count = f"{int(count_value):,}"
            except (TypeError, ValueError):
                glowstick_count = str(count_value)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[Douyu] 读取剩余荧光棒失败：{exc!r}")
            glowstick_count = "上游未提供"
        try:
            balance_value = self.balance(str(rec.get("account_id") or ""))
            try:
                fish_ball_balance = f"{int(balance_value):,}"
            except (TypeError, ValueError):
                fish_ball_balance = str(balance_value)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[Douyu] 读取剩余鱼丸失败：{exc!r}")
            fish_ball_balance = "上游未提供"
        return "\n".join([
            "我的斗鱼账号",
            f"账号 ID：{rec.get('account_id') or '—'}",
            f"UID：{uid}",
            f"昵称：{name}",
            f"登录：{self._login_line(status)}",
            f"剩余荧光棒：{glowstick_count}",
            f"剩余鱼丸：{fish_ball_balance}",
            "",
            "1. 重新登录",
            "2. 解绑",
            "0. 返回",
        ])

    def _status_account(self, ctx: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        rec = self._binding(ctx["wxid"])
        accounts: List[Dict[str, Any]] = []
        try:
            accounts = self.accounts()
        except Exception:  # noqa: BLE001
            accounts = []
        acct = None
        if rec:
            acct = next((a for a in accounts
                         if a.get("account_id") == rec.get("account_id")), None)
        elif ctx.get("is_admin") and accounts:
            acct = accounts[0]
        return rec or {}, acct, accounts

    @staticmethod
    def _format_run_time(value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return "未知时间"
        try:
            import datetime as _dt
            dt = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return text

    def _recent_run_lines(self, account_id: str, limit: int = 8) -> List[str]:
        try:
            runs = self.runs(account_id, limit=limit)
        except Exception:
            return []
        if not runs:
            return ["暂无执行记录"]
        lines: List[str] = []
        for record in runs[:limit]:
            label = str(record.get("label") or record.get("type") or "任务")
            when = self._format_run_time(record.get("finishedAt") or record.get("startedAt"))
            ok = record.get("ok")
            outcome = "成功" if ok is True else ("失败" if ok is False else "未知")
            lines.append(f"{when}  {label}：{outcome}")
            if record.get("error"):
                lines.append(f"  错误：{str(record.get('error'))[:160]}")
            intimacy = record.get("intimacy") if isinstance(record.get("intimacy"), list) else []
            for target in intimacy[:10]:
                if not isinstance(target, dict):
                    continue
                name = str(target.get("name") or target.get("roomId") or "未知主播")
                room_id = target.get("roomId", "—")
                delta = target.get("delta")
                extra = f"，亲密度 +{delta}" if delta is not None else ""
                lines.append(f"  赠送对象：{name}（房间 {room_id}）{extra}")
            logs = record.get("logs") if isinstance(record.get("logs"), list) else []
            selected: List[str] = []
            for raw_log in logs:
                text = str(raw_log or "").strip()
                if not text:
                    continue
                if any(key in text for key in ("赠送", "领取", "临期候选", "随机进入")):
                    if text not in selected:
                        selected.append(text)
            for text in selected[-3:]:
                lines.append(f"  日志：{text[:180]}")
            lines.append("")
        return lines

    def _render_status(self, ctx: Dict[str, Any]) -> str:
        rec, acct, accounts = self._status_account(ctx)
        account_id = str((acct or {}).get("account_id") or rec.get("account_id") or "")
        name = str((acct or {}).get("display_name") or rec.get("display_name") or "未绑定")
        status = str((acct or {}).get("login_status") or rec.get("login_status") or "")
        states: Optional[Dict[str, bool]] = None
        if account_id:
            if acct:
                states = self._task_states_from_summary(acct.get("task_summary"))
            if states is None:
                states = self._task_states_from_config(account_id)
        lines = [
            "运行状态",
            f"账号：{name}",
            f"登录：{self._login_line(status)}",
            f"最近检查：{self._last_check_label()}",
        ]
        lines += ["", "各功能状态："]
        for task, label in (
            ("collectGift", "领取"), ("keepalive", "保活"), ("doubleCard", "双倍"),
            ("expiringGift", "临期"), ("yubaCheckIn", "鱼吧"), ("signIn", "签到"),
        ):
            val = states.get(task) if states is not None else None
            lines.append(f"{label}：{self._enabled_text(val)}")
        if account_id:
            lines += ["", "【最近执行】"] + self._recent_run_lines(account_id)
        lines += ["", "1. 最近日志", "2. 清空今日日志（管理员）", "0. 返回"]
        return "\n".join(lines)

    def _render_logs(self, ctx: Dict[str, Any]) -> str:
        rec, acct, accounts = self._status_account(ctx)
        account_id = str((acct or {}).get("account_id") or rec.get("account_id") or "")
        name = str((acct or {}).get("display_name") or rec.get("display_name")
                   or account_id or "未绑定")
        if not account_id:
            return "\n".join(["最近日志", "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。", "", "0. 返回"])
        lines = [f"最近日志（{name}）"]
        try:
            logs = self.logs(account_id)
        except _DouyuError as exc:
            lines.append(f"读取日志失败：{exc}")
            lines += ["", "0. 返回"]
            return "\n".join(lines)
        if not logs:
            lines.append("暂无日志")
        else:
            for item in logs[-10:]:
                ts = str(item.get("timestamp") or "")
                hm = ts[11:16] if len(ts) >= 16 and "T" in ts else ts
                cat = str(item.get("category") or "").strip()
                msg = str(item.get("message") or "").strip().replace("\n", " ")
                if len(msg) > 160:
                    msg = msg[:160] + "…"
                prefix = f"{hm} " if hm else ""
                lines.append(f"{prefix}{('[' + cat + '] ') if cat else ''}{msg}".rstrip())
        lines += ["", "0. 返回"]
        return "\n".join(lines)

    # ---------------------------------------------------------------- 功能页操作

    def _require_account_id(self, ctx: Dict[str, Any], state: Dict[str, Any],
                            to_main: bool = True) -> Optional[str]:
        rec = self._binding(ctx["wxid"])
        if not rec or not rec.get("account_id"):
            if to_main:
                state.clear()
                state["view"] = "main"
            return None
        return str(rec.get("account_id"))

    def _feature_cfg(self, account_id: str, task: str, state: Dict[str, Any]) -> Dict[str, Any]:
        cfg = state.get("task_cfg")
        if not isinstance(cfg, dict):
            cfg = self._fetch_task(account_id, task)
            state["task_cfg"] = copy.deepcopy(cfg)
        return cfg

    def _save_and_render(self, ctx: Dict[str, Any], state: Dict[str, Any],
                         account_id: str, task: str, new_cfg: Dict[str, Any]) -> str:
        self.save_task(account_id, task, new_cfg)
        state["task_cfg"] = copy.deepcopy(new_cfg)
        state["view"] = "feature"
        return self._feature_text(ctx, state, new_cfg)

    def _toggle_task(self, ctx: Dict[str, Any], state: Dict[str, Any]) -> str:
        account_id = self._require_account_id(ctx, state)
        if not account_id:
            return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。"
        task = str(state.get("task") or "")
        cfg = copy.deepcopy(self._feature_cfg(account_id, task, state))
        cfg["enabled"] = not bool(cfg.get("enabled"))
        return self._save_and_render(ctx, state, account_id, task, cfg)

    @staticmethod
    def _norm_weight(value: float) -> Any:
        return int(value) if float(value).is_integer() else round(float(value), 4)

    def _apply_all_fans(self, task: str, cfg: Dict[str, Any],
                        fans: List[Dict[str, Any]]) -> Dict[str, Any]:
        new = copy.deepcopy(cfg)
        mode = str(new.get("allocationMode") or "")
        allowed = ("weighted", "fixed", "weighted_multiplier") \
            if task == "doubleCard" else ("weighted", "fixed")
        if mode not in allowed:
            mode = str(self._default_task(task)["allocationMode"])
        old = new.get("roomAllocations") if isinstance(new.get("roomAllocations"), dict) else {}
        alloc: Dict[str, Dict[str, Any]] = {}
        room_ids: List[int] = []
        for fan in fans:
            rid = fan.get("room_id")
            key = str(rid)
            try:
                room_ids.append(int(rid))
            except (TypeError, ValueError):
                pass
            old_item = old.get(key) if isinstance(old.get(key), dict) else {}
            if mode == "fixed":
                try:
                    cnt = int(old_item.get("count", 1))
                except (TypeError, ValueError):
                    cnt = 1
                alloc[key] = {"count": cnt if cnt >= 1 else 1}
            else:
                try:
                    weight = float(old_item.get("weight", 1))
                except (TypeError, ValueError):
                    weight = 1.0
                if weight <= 0:
                    weight = 1.0
                alloc[key] = {"weight": self._norm_weight(weight)}
        new["allocationMode"] = mode
        new["roomAllocations"] = alloc
        if task == "doubleCard":
            new["participatingRoomIds"] = room_ids
        return new

    def _apply_selected(self, task: str, cfg: Dict[str, Any],
                        selected: List[Dict[str, Any]],
                        weights: Optional[List[float]] = None) -> Dict[str, Any]:
        new = copy.deepcopy(cfg)
        current = str(new.get("allocationMode") or "")
        allowed = ("weighted", "fixed", "weighted_multiplier") \
            if task == "doubleCard" else ("weighted", "fixed")
        if current not in allowed:
            current = str(self._default_task(task)["allocationMode"])
        if weights is not None:
            mode = "weighted_multiplier" \
                if task == "doubleCard" and current == "weighted_multiplier" else "weighted"
        else:
            mode = current
        alloc: Dict[str, Dict[str, Any]] = {}
        room_ids: List[int] = []
        for idx, fan in enumerate(selected):
            rid = fan.get("room_id")
            key = str(rid)
            try:
                room_ids.append(int(rid))
            except (TypeError, ValueError):
                pass
            if mode == "fixed":
                alloc[key] = {"count": 1}
            else:
                value = 1 if weights is None else self._norm_weight(weights[idx])
                alloc[key] = {"weight": value}
        new["allocationMode"] = mode
        new["roomAllocations"] = alloc
        if task == "doubleCard":
            new["participatingRoomIds"] = room_ids
        return new

    @staticmethod
    def _parse_pick_indices(token: str, limit: int) -> Optional[List[int]]:
        text = str(token or "").strip().translate(_DOUYU_FULLWIDTH)
        nums: List[int] = []
        for part in re.split(r"[,，\s]+", text):
            if not part:
                continue
            if not part.isdigit():
                return None
            val = int(part)
            if val < 1 or val > limit:
                return None
            if val not in nums:
                nums.append(val)
        return nums or None

    @staticmethod
    def _parse_weights(token: str, count: int) -> Optional[List[float]]:
        text = str(token or "").strip().translate(_DOUYU_FULLWIDTH)
        values: Dict[int, float] = {}
        for part in re.split(r"[,，\s]+", text):
            if not part:
                continue
            if "=" not in part:
                return None
            left, _, right = part.partition("=")
            if not left.isdigit() or not right:
                return None
            idx = int(left)
            if idx < 1 or idx > count or idx in values:
                return None
            try:
                val = float(right)
            except ValueError:
                return None
            if not (val > 0) or val != val or val == float("inf"):
                return None
            values[idx] = val
        if not values:
            return None
        return [float(values.get(i, 1.0)) for i in range(1, count + 1)]

    # ---------------------------------------------------------------- 菜单导航

    def _navigate(self, state: Dict[str, Any], token: str,
                  ctx: Dict[str, Any]) -> Tuple[str, bool]:
        raw = str(token or "").strip()
        t = raw.translate(_DOUYU_FULLWIDTH)
        view = str(state.get("view") or "main")
        if view == "main":
            if t == "0":
                return "已退出斗鱼菜单。", True
            if t in ("1", "2", "3", "4", "5", "6"):
                task = _DOUYU_TASK_ORDER[int(t) - 1]
                rec = self._binding(ctx["wxid"])
                if not rec or not rec.get("account_id"):
                    state["view"] = "main"
                    return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。", False
                try:
                    cfg = self._fetch_task(str(rec.get("account_id")), task)
                except _DouyuError as exc:
                    state["view"] = "main"
                    return f"读取斗鱼配置失败：{exc}", False
                state.clear()
                state.update({"view": "feature", "task": task, "task_cfg": cfg})
                return self._feature_text(ctx, state, cfg), False
            if t == "7":
                state.clear()
                state["view"] = "account"
                return self._render_account(ctx), False
            if t == "8":
                state.clear()
                state["view"] = "status"
                return self._render_status(ctx), False
            if t == "9":
                state.clear()
                state["view"] = "fans"
                return self._render_fans(ctx), False
            if t == "10":
                self._start_login(ctx)
                return "", True
            if t == "11":
                self._cmd_unbind(ctx)
                return "", True
            if t == "12":
                if not ctx.get("is_admin"):
                    return "只有管理员可以删除斗鱼账号。", False
                try:
                    accounts = self.accounts()
                except _DouyuError as exc:
                    return f"读取斗鱼账号失败：{exc}", False
                if not accounts:
                    state["view"] = "main"
                    return "暂无可删除账号。", False
                state["delete_accounts"] = [
                    {
                        "account_id": str(item.get("account_id") or ""),
                        "display_name": str(item.get("display_name") or "?"),
                        "login_status": str(item.get("login_status") or ""),
                    }
                    for item in accounts[:30]
                ]
                state["view"] = "delete_pick"
                lines = ["删除斗鱼账号", "请回复序号选择要删除的账号：", ""]
                for idx, item in enumerate(state["delete_accounts"], 1):
                    lines.append(
                        f"{idx}. {item['account_id']} / {item['display_name']}："
                        f"{self._short_status(item['login_status'])}")
                lines += ["", "0. 返回"]
                return "\n".join(lines), False
            return "请回复序号 1~12，或 /取消 退出。", False

        if view == "delete_pick":
            if t == "0":
                state.clear()
                state["view"] = "main"
                return self._render_main(ctx, state), False
            if not ctx.get("is_admin"):
                return "只有管理员可以删除斗鱼账号。", False
            accounts = state.get("delete_accounts") if isinstance(state.get("delete_accounts"), list) else []
            if not re.fullmatch(r"\d+", t or ""):
                return "请回复账号序号，或 0 返回。", False
            idx = int(t)
            if idx < 1 or idx > len(accounts):
                return f"请回复 1~{len(accounts)}，或 0 返回。", False
            aid = str(accounts[idx - 1].get("account_id") or "").strip()
            if not aid:
                return "账号 ID 无效，请重新选择。", False
            try:
                self.delete_account(aid)
            except _DouyuError as exc:
                if exc.status == 404 or "不存在" in exc.message:
                    return f"没有找到斗鱼账号：{aid}", False
                return f"删除斗鱼账号失败：{exc}", False
            with self._lock:
                bindings = self._load_bindings()
                removed = [w for w, rec in bindings.items()
                           if str(rec.get("account_id") or "") == aid]
                for w in removed:
                    bindings.pop(w, None)
                if removed:
                    self._save_bindings(bindings)
                    for key in list(self._menus):
                        if key[0] in removed:
                            self._menus.pop(key, None)
            state.clear()
            state["view"] = "main"
            return f"✅ 已删除斗鱼账号：{aid}（仅删除本地配置，不影响斗鱼官方账号）\n\n" + self._render_main(ctx, state), False

        if view == "feature":
            task = str(state.get("task") or "")
            meta = _DOUYU_TASKS.get(task)
            if not meta:
                state["view"] = "main"
                return self._render_main(ctx, state), False
            if t == "0":
                state.clear()
                state["view"] = "main"
                return self._render_main(ctx, state), False
            if t == "1":
                return self._toggle_task(ctx, state), False
            if t == "2":
                state["view"] = "time"
                return self._time_menu_text(task), False
            if t == "3" and meta["has_targets"]:
                state["view"] = "target"
                return self._target_menu_text(task), False
            if t == "4":
                account_id = self._require_account_id(ctx, state)
                if not account_id:
                    return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。", False
                state["view"] = "feature"
                return self.start_task_with_result(ctx, account_id, task), False
            if t == "5" and meta["extra"] == "scope":
                state["view"] = "scope"
                return self._scope_menu_text(), False
            if t == "5" and meta["extra"] == "threshold":
                state["view"] = "threshold"
                return self._threshold_menu_text(), False
            return "请回复功能页中的有效序号，或 0 返回。", False

        if view == "time":
            task = str(state.get("task") or "")
            meta = _DOUYU_TASKS[task]
            if t == "0" or t == "6":
                state["view"] = "feature"
                return self._feature_text(ctx, state), False
            if t in _DOUYU_TIME_PRESETS or t == "1":
                account_id = self._require_account_id(ctx, state)
                if not account_id:
                    return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。", False
                cfg = copy.deepcopy(self._feature_cfg(account_id, task, state))
                cfg["cron"] = meta["default_cron"] if t == "1" else _DOUYU_TIME_PRESETS[t]
                return self._save_and_render(ctx, state, account_id, task, cfg), False
            return "请回复 1~6 选择时间，或 0 返回。", False

        if view == "target":
            task = str(state.get("task") or "")
            if t == "0":
                state["view"] = "feature"
                return self._feature_text(ctx, state), False
            if t in ("1", "2", "3"):
                account_id = self._require_account_id(ctx, state)
                if not account_id:
                    return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。", False
                cfg = copy.deepcopy(self._feature_cfg(account_id, task, state))
                if t == "3":
                    cfg["roomAllocations"] = {}
                    if task == "doubleCard":
                        cfg["participatingRoomIds"] = []
                    return self._save_and_render(ctx, state, account_id, task, cfg), False
                try:
                    fans = self.fans(account_id, refresh=True)
                except _DouyuError as exc:
                    return f"读取粉丝牌列表失败：{exc}", False
                if not fans:
                    return "没有读取到粉丝牌列表，稍后再试。", False
                if t == "1":
                    new_cfg = self._apply_all_fans(task, cfg, fans)
                    return self._save_and_render(ctx, state, account_id, task, new_cfg), False
                state["fans"] = fans
                state["selected"] = []
                state["view"] = "target_pick"
                return self._pick_menu_text(state), False
            return "请回复 1~3 选择送给谁，或 0 返回。", False

        if view == "target_pick":
            task = str(state.get("task") or "")
            if t == "0":
                state["view"] = "target"
                return self._target_menu_text(task), False
            fans = state.get("fans") if isinstance(state.get("fans"), list) else []
            indices = self._parse_pick_indices(t, len(fans))
            if not indices:
                return "请回复主播序号（可多选，如 1,3），或 0 返回。", False
            state["selected"] = [fans[i - 1] for i in indices]
            state["view"] = "weight_mode"
            return self._weight_mode_text(state), False

        if view == "weight_mode":
            task = str(state.get("task") or "")
            if t == "0":
                state["view"] = "target_pick"
                return self._pick_menu_text(state), False
            if t == "1":
                account_id = self._require_account_id(ctx, state)
                if not account_id:
                    return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。", False
                selected = state.get("selected") if isinstance(state.get("selected"), list) else []
                if not selected:
                    state["view"] = "target"
                    return self._target_menu_text(task), False
                cfg = copy.deepcopy(self._feature_cfg(account_id, task, state))
                new_cfg = self._apply_selected(task, cfg, selected)
                return self._save_and_render(ctx, state, account_id, task, new_cfg), False
            if t == "2":
                state["view"] = "weight_input"
                return self._weight_prompt(), False
            return "请回复 1 等权重、2 设置权重，或 0 返回。", False

        if view == "weight_input":
            task = str(state.get("task") or "")
            if t == "0":
                state["view"] = "weight_mode"
                return self._weight_mode_text(state), False
            selected = state.get("selected") if isinstance(state.get("selected"), list) else []
            weights = self._parse_weights(t, len(selected))
            if not weights:
                return "格式不对，请按 1=70,2=30 回复，或 0 返回。", False
            account_id = self._require_account_id(ctx, state)
            if not account_id:
                return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。", False
            cfg = copy.deepcopy(self._feature_cfg(account_id, task, state))
            new_cfg = self._apply_selected(task, cfg, selected, weights)
            return self._save_and_render(ctx, state, account_id, task, new_cfg), False

        if view == "scope":
            task = str(state.get("task") or "doubleCard")
            if t == "0":
                state["view"] = "feature"
                return self._feature_text(ctx, state), False
            if t in ("1", "2"):
                account_id = self._require_account_id(ctx, state)
                if not account_id:
                    return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。", False
                cfg = copy.deepcopy(self._feature_cfg(account_id, task, state))
                cfg["giftScope"] = "glowStick" if t == "1" else "limitedTime"
                return self._save_and_render(ctx, state, account_id, task, cfg), False
            return "请回复 1 荧光棒、2 限时礼物，或 0 返回。", False

        if view == "threshold":
            task = str(state.get("task") or "expiringGift")
            if t == "0":
                state["view"] = "feature"
                return self._feature_text(ctx, state), False
            mapping = {"1": 12, "2": 24, "3": 48}
            if t in mapping:
                account_id = self._require_account_id(ctx, state)
                if not account_id:
                    return "还没有绑定斗鱼账号，请先发 /斗鱼登录 扫码绑定。", False
                cfg = copy.deepcopy(self._feature_cfg(account_id, task, state))
                cfg["thresholdHours"] = mapping[t]
                return self._save_and_render(ctx, state, account_id, task, cfg), False
            return "请回复 1~3 选择提前时间，或 0 返回。", False

        if view == "account":
            if t == "0":
                state.clear()
                state["view"] = "main"
                return self._render_main(ctx, state), False
            if t == "1":
                state["view"] = "main"
                self._start_login(ctx)
                return "", False
            if t == "2":
                if self._unbind_wxid(ctx["wxid"]):
                    state.clear()
                    state["view"] = "main"
                    return "✅ 已解绑斗鱼账号（本地账号未删除）。", False
                return "还没有绑定斗鱼账号。", False
            return "请回复 1 重新登录、2 解绑，或 0 返回。", False

        if view == "status":
            if t == "0":
                state.clear()
                state["view"] = "main"
                return self._render_main(ctx, state), False
            if t == "1":
                state["view"] = "logs"
                return self._render_logs(ctx), False
            if t == "2":
                if not ctx.get("is_admin"):
                    return "只有管理员可以清空日志。", False
                rec, acct, accounts = self._status_account(ctx)
                account_id = str((acct or {}).get("account_id") or rec.get("account_id") or "")
                if not account_id:
                    return "还没有绑定斗鱼账号，无法清空日志。", False
                self.clear_logs(account_id)
                return "✅ 已清空今日日志。", False
            return "请回复 1 最近日志、2 清空今日日志，或 0 返回。", False

        if view == "logs":
            if t == "0":
                state["view"] = "status"
                return self._render_status(ctx), False
            return "回复 0 返回运行状态。", False

        state["view"] = "main"
        return self._render_main(ctx, state), False


class _LeishenError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = str(message)
        self.status = int(status or 0)


class LeishenBot:
    """雷神加速器扩展：账号绑定、备注、状态、暂停/恢复。

    账号归属规则沿用斗鱼：一个微信 ↔ 一个雷神账号；绑定后不因别人扫码/登录转移。
    微信侧只展示备注名，不展示手机号。
    """

    DATA_KEY = "leishen_bindings"
    _MENU_TTL = 180.0

    def __init__(self, plugin: Any):
        self.plugin = plugin
        self._menus: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._menu_lock = threading.Lock()

    # ---- 菜单上下文 ----

    def _get_menu(self, wxid: str, talker: str) -> Optional[Dict[str, Any]]:
        key = (str(wxid or ""), str(talker or ""))
        now = time.time()
        with self._menu_lock:
            state = self._menus.get(key)
            if not state:
                return None
            if float(state.get("expires") or 0) < now:
                self._menus.pop(key, None)
                return None
            return state

    def _store_menu(self, state: Dict[str, Any], wxid: str, talker: str) -> None:
        key = (str(wxid or ""), str(talker or ""))
        now = time.time()
        state["expires"] = now + self._MENU_TTL
        state["owner_wxid"] = str(wxid or "")
        state["owner_talker"] = str(talker or "")
        with self._menu_lock:
            if len(self._menus) > 500:
                for k, v in list(self._menus.items()):
                    if float(v.get("expires") or 0) < now:
                        self._menus.pop(k, None)
            self._menus[key] = state

    def _clear_menu(self, wxid: str, talker: str) -> None:
        with self._menu_lock:
            self._menus.pop((str(wxid or ""), str(talker or "")), None)

    # ---- 配置 ----

    def _cfg(self, name: str, default: Any = "") -> Any:
        return getattr(self.plugin, name, default)

    def _enabled(self) -> bool:
        return bool(self._cfg("_leishen_enabled", False))

    def _url(self) -> str:
        return str(self._cfg("_leishen_url", "http://192.168.10.2:19089") or "").rstrip("/")

    def _token(self) -> str:
        return str(self._cfg("_leishen_integration_token", "") or "").strip()

    def _targets(self) -> List[str]:
        raw = str(self._cfg("_leishen_command_targets", "") or "")
        out: List[str] = []
        for item in re.split(r"[\s,，;；]+", raw):
            item = item.strip()
            if item and item not in out:
                out.append(item)
        return out

    def _in_targets(self, talker: str) -> bool:
        targets = self._targets()
        if not targets:
            return False
        matched = str(talker or "").strip() in targets
        if self._cfg("_leishen_command_targets_exclude", False):
            return not matched
        return matched

    @staticmethod
    def _hide_phones(text: str) -> str:
        return re.sub(r"1[3-9]\d{9}", "该手机号", str(text or ""))

    def _send(self, talker: str, text: str) -> None:
        talker = str(talker or "").strip()
        text = self._hide_phones(str(text or ""))
        if not talker or not text:
            return
        limit = 1400
        while len(text) > limit:
            cut = text.rfind("\n", 0, limit)
            if cut < limit // 2:
                cut = limit
            self.plugin.enqueue_for_wechat(talker, text[:cut])
            text = text[cut:].lstrip("\n")
        if text:
            self.plugin.enqueue_for_wechat(talker, text)

    # ---- Integration HTTP ----

    def _request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None,
                 timeout: int = 20) -> Dict[str, Any]:
        url = self._url() + path
        data = None
        headers = {
            "Accept": "application/json",
            "X-Integration-Token": self._token(),
        }
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                raw = ""
            detail = _LeishenError(raw[:200] or f"HTTP {exc.code}", exc.code)
            raise detail
        except Exception as exc:  # noqa: BLE001
            raise _LeishenError(f"连不上雷神服务：{exc}") from exc
        try:
            payload = json.loads(raw or "{}")
        except Exception as exc:  # noqa: BLE001
            raise _LeishenError("雷神服务返回格式异常") from exc
        if not isinstance(payload, dict):
            raise _LeishenError("雷神服务返回格式异常")
        if payload.get("ok") is False:
            raise _LeishenError(str(payload.get("error") or "操作失败"))
        data_obj = payload.get("data")
        return data_obj if isinstance(data_obj, dict) else {}

    def accounts(self) -> List[Dict[str, Any]]:
        data = self._request("GET", "/api/integration/accounts")
        items = data.get("accounts")
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    def action(self, account_id: str, action: str) -> Dict[str, Any]:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        data = self._request(
            "POST", f"/api/integration/accounts/{quoted}/{action}", body={}, timeout=40)
        return data

    def set_remark(self, account_id: str, remark: str) -> Dict[str, Any]:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        return self._request(
            "POST", f"/api/integration/accounts/{quoted}/remark",
            body={"remark": str(remark or "")[:40]})

    def set_auto(self, account_id: str, enabled: Optional[bool] = None,
                 time_text: str = "") -> Dict[str, Any]:
        quoted = urllib.parse.quote(str(account_id or ""), safe="")
        body: Dict[str, Any] = {}
        if enabled is not None:
            body["enabled"] = bool(enabled)
        if time_text:
            body["time"] = str(time_text)
        return self._request(
            "POST", f"/api/integration/accounts/{quoted}/auto", body=body, timeout=30)

    def login_start(self, phone: str, remark: str = "") -> Dict[str, Any]:
        return self._request(
            "POST", "/api/integration/login/start",
            body={"phone": phone, "remark": str(remark or "")[:40]},
            timeout=30)

    def login_captcha(self, session_id: str, code: str) -> Dict[str, Any]:
        return self._request(
            "POST", "/api/integration/login/captcha",
            body={"session_id": session_id, "code": code},
            timeout=90)

    def login_sms(self, session_id: str, smscode: str) -> Dict[str, Any]:
        return self._request(
            "POST", "/api/integration/login/sms",
            body={"session_id": session_id, "smscode": smscode},
            timeout=90)

    # ---- 绑定表 ----

    def _load_bindings(self) -> Dict[str, Dict[str, Any]]:
        raw: Any = None
        try:
            raw = self.plugin.get_data(self.DATA_KEY)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[Leishen] 读绑定表失败：{exc!r}")
        items = raw.get("bindings") if isinstance(raw, dict) and isinstance(raw.get("bindings"), dict) else {}
        clean: Dict[str, Dict[str, Any]] = {}
        for wxid, rec in items.items():
            key = str(wxid or "").strip()
            if key and isinstance(rec, dict):
                item = dict(rec)
                item.setdefault("wxid", key)
                clean[key] = item
        return clean

    def _save_bindings(self, bindings: Dict[str, Dict[str, Any]]) -> None:
        self.plugin.save_data(self.DATA_KEY, {
            "version": 1,
            "bindings": {str(k): dict(v) for k, v in (bindings or {}).items()
                         if str(k).strip() and isinstance(v, dict)},
        })

    def _binding(self, wxid: str) -> Optional[Dict[str, Any]]:
        return self._load_bindings().get(str(wxid or "").strip())

    def _bound_owner(self, account_id: str) -> str:
        target = str(account_id or "")
        for wxid, rec in self._load_bindings().items():
            if str(rec.get("account_id") or "") == target:
                return wxid
        return ""

    def _bind(self, wxid: str, talker: str, account: Dict[str, Any], remark: str) -> bool:
        aid = str(account.get("account_id") or "").strip()
        if not aid:
            raise _LeishenError("雷神账号缺少账号 ID")
        bindings = self._load_bindings()
        if str(wxid or "") in bindings:
            raise _LeishenError("当前微信已经绑定雷神账号，请先解绑")
        owner = self._bound_owner(aid)
        if owner and owner != str(wxid):
            raise _LeishenError("该雷神账号已被其他微信绑定")
        display = str(remark or account.get("remark") or "").strip()[:40] or "未命名账号"
        bindings[str(wxid)] = {
            "wxid": str(wxid),
            "talker": str(talker),
            "bind_talker": str(talker),
            "account_id": aid,
            "remark": display,
            "wx_nickname": str(account.get("_wx_nickname") or ""),
            "bound_at": time.time(),
        }
        self._save_bindings(bindings)
        return True

    # ---- 文本 ----

    @staticmethod
    def _label(remark: Any) -> str:
        text = str(remark or "").strip()
        return text[:40] if text else "未命名账号"

    @staticmethod
    def _account_state(acct: Dict[str, Any]) -> str:
        pause = acct.get("pause_status")
        if pause == 1:
            return "暂停中"
        if pause == 0:
            return "计时中"
        return "未知"

    def _render_account(self, wxid: str, acct_override: Optional[Dict[str, Any]] = None) -> str:
        rec = self._binding(wxid)
        if not rec:
            return "还没有绑定雷神账号，发 /雷神绑定 选择已有账号，或 /雷神登录 登录账号。"
        acct = acct_override
        if acct is None:
            try:
                items = self.accounts()
            except _LeishenError as exc:
                return f"读取雷神账号失败：{exc.message}"
            acct = next((item for item in items
                         if str(item.get("account_id") or "") == str(rec.get("account_id") or "")), None)
        if not acct:
            return "绑定的雷神账号已不存在，请发 /雷神解绑 后重新绑定。"
        remark = self._label(acct.get("remark") or rec.get("remark"))
        auto = acct.get("auto_pause") if isinstance(acct.get("auto_pause"), dict) else {}
        lines = [
            "⚡ 雷神加速器",
            f"备注：{remark}",
            f"状态：{self._account_state(acct)}",
            f"剩余时长：{str(acct.get('expired_time') or '—')}",
            f"自动暂停：{'开' if auto.get('enabled') else '关'}（{auto.get('time') or '02:00'}）",
            f"更新时间：{str(acct.get('updated_at') or '—')}",
        ]
        return "\n".join(lines)

    def _menu_text(self, wxid: str) -> str:
        """每次打开 /雷神 都先刷新状态，并把我的账号信息放在菜单顶部。"""
        rec = self._binding(wxid)
        lines = ["⚡ 雷神加速器"]
        if not rec:
            lines.append("账号：未绑定")
        else:
            aid = str(rec.get("account_id") or "")
            acct: Optional[Dict[str, Any]] = None
            refresh_error = ""
            try:
                data = self.action(aid, "refresh")
                candidate = data.get("account") if isinstance(data.get("account"), dict) else None
                if candidate:
                    acct = candidate
            except Exception as exc:  # noqa: BLE001
                refresh_error = str(exc)
            if not acct:
                try:
                    acct = next((item for item in self.accounts()
                                 if str(item.get("account_id") or "") == aid), None)
                except Exception:  # noqa: BLE001
                    acct = None
            if acct:
                remark = self._label(acct.get("remark") or rec.get("remark"))
                auto = acct.get("auto_pause") if isinstance(acct.get("auto_pause"), dict) else {}
                lines += [
                    f"账号：{remark}",
                    f"状态：{self._account_state(acct)}",
                    f"剩余时长：{str(acct.get('expired_time') or '—')}",
                    f"自动暂停：{'开' if auto.get('enabled') else '关'}（{auto.get('time') or '02:00'}）",
                    f"更新时间：{str(acct.get('updated_at') or '—')}",
                ]
                if refresh_error:
                    lines.append("刷新提示：已显示上次缓存状态")
            else:
                lines += [
                    f"账号：{self._label(rec.get('remark'))}",
                    "状态：刷新失败，请稍后重试",
                ]
        if rec:
            items = [
                "1. 暂停计时",
                "2. 恢复计时（会消耗时长）",
                "3. 改备注",
                "4. 解绑",
                "5. 自动暂停开关",
                "6. 修改自动暂停时间",
            ]
        else:
            items = [
                "1. 登录",
                "2. 绑定已有账号",
            ]
        lines += [""] + items + [
            "",
            "回复序号操作，/取消 退出",
        ]
        return "\n".join(lines)

    # ---- 命令 ----

    @staticmethod
    def _ctx(payload: Dict[str, Any]) -> Dict[str, Any]:
        talker = str(payload.get("talker") or "").strip()
        sender = str(payload.get("sender") or "").strip()
        wxid = sender or ("" if talker.endswith("@chatroom") else talker)
        return {"talker": talker, "wxid": wxid, "sender": sender, "payload": payload, "is_admin": False}

    def _ctx_with_admin(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        try:
            ctx["is_admin"] = bool(self.plugin.is_admin_talker(
                ctx.get("talker") or "", ctx.get("sender") or ""))
        except Exception:  # noqa: BLE001
            ctx["is_admin"] = False
        return ctx

    @staticmethod
    def _parse(raw: str) -> Tuple[str, List[str]]:
        text = str(raw or "").strip().replace("／", "/")
        parts = text.split()
        head = parts[0] if parts else ""
        if head in ("/雷神", "/雷神菜单", "/雷神帮助"):
            return "menu", parts[1:]
        mapping = {
            "/雷神账号": "menu", "/雷神状态": "menu",
            "/雷神刷新": "menu", "/雷神暂停": "pause", "/雷神恢复": "recover",
            "/雷神备注": "remark", "/雷神绑定": "bind",
            "/雷神登录": "login", "/雷神添加": "login", "/雷神自动": "auto", "/雷神解绑": "unbind",
        }
        if head in mapping:
            return mapping[head], parts[1:]
        compact = re.fullmatch(r"/雷神([1-7])", head)
        if compact:
            return "menu", [compact.group(1), *parts[1:]]
        if head.startswith("/雷神"):
            return "unknown", parts[1:]
        return "none", []

    def handle_command(self, payload: Dict[str, Any], content: str) -> bool:
        ctx = self._ctx_with_admin(self._ctx(payload))
        talker = ctx["talker"]
        wxid = ctx["wxid"]
        if not talker or not wxid:
            return False
        raw = str(content or "").strip().replace("／", "/")
        if raw == "/取消":
            state = self._get_menu(wxid, talker)
            if not state:
                return False
            self._clear_menu(wxid, talker)
            self._send(talker, "已退出雷神菜单。")
            return True

        # 非斜杠消息：只有存在雷神菜单上下文时才拦截，避免干扰普通聊天。
        if not raw.startswith("/雷神"):
            if not self._in_targets(talker):
                return False
            state = self._get_menu(wxid, talker)
            if not state:
                return False
            try:
                return self._handle_context_input(ctx, state, raw)
            except _LeishenError as exc:
                logger.warning(f"[Leishen] 菜单操作失败：{exc!r}")
                self._send(talker, f"雷神操作失败：{exc.message}")
                return True
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[Leishen] 菜单输入异常：{exc!r}")
                self._send(talker, "雷神操作失败，请稍后再试。")
                return True

        action, args = self._parse(raw)
        if action == "none":
            return False
        if not self._in_targets(talker):
            return True
        if action == "unknown":
            self._send(talker, "雷神命令不识别，发 /雷神 查看菜单。")
            return True
        # /雷神 N 与 /雷神N 统一走菜单动作
        if action == "menu" and args:
            first = str(args[0]).strip()
            if self._binding(wxid):
                numbered = {"1": "pause", "2": "recover", "3": "remark",
                            "4": "unbind", "5": "auto", "6": "auto_time"}
            else:
                numbered = {"1": "login", "2": "bind"}
            if first in numbered:
                action = numbered[first]
                args = args[1:]
        try:
            if action == "menu":
                self._store_menu({"view": "main"}, wxid, talker)
                self._send(talker, self._menu_text(wxid))
            elif action == "account":
                self._send(talker, self._render_account(wxid))
            elif action in ("pause", "recover", "refresh"):
                self._do_action(ctx, action)
            elif action == "remark":
                if not args:
                    self._store_menu({"view": "remark"}, wxid, talker)
                    self._send(talker, "请回复新备注（回复 0 返回菜单）：")
                else:
                    self._cmd_remark(ctx, args)
            elif action == "bind":
                if not args:
                    items = self._bind_available(ctx)
                    if not items:
                        self._send(talker, "暂无可绑定的雷神账号。请先发 /雷神登录 登录雷神账号，或先在雷神管理页添加账号。")
                    else:
                        self._store_menu({"view": "bind_pick"}, wxid, talker)
                        self._cmd_bind(ctx, [])
                else:
                    self._cmd_bind(ctx, args)
            elif action == "login":
                if not args:
                    self._store_menu({"view": "login_phone"}, wxid, talker)
                    self._send(talker, "请回复手机号 [备注]（备注可留空；回复 0 取消）：")
                else:
                    self._cmd_login(ctx, args)
            elif action == "unbind":
                self._cmd_unbind(ctx, args)
                self._clear_menu(wxid, talker)
            elif action == "auto":
                self._cmd_auto(ctx, args)
            elif action == "auto_time":
                if not args:
                    self._store_menu({"view": "auto_time"}, wxid, talker)
                    self._send(talker, "请回复自动暂停时间 HH:MM（例如 03:00；回复 0 返回菜单）：")
                else:
                    self._cmd_auto(ctx, args)
        except _LeishenError as exc:
            logger.warning(f"[Leishen] 命令失败：{exc!r}")
            self._send(talker, f"雷神操作失败：{exc.message}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[Leishen] 命令异常：{exc!r}")
            self._send(talker, "雷神操作失败，请稍后再试。")
        return True

    def _handle_context_input(self, ctx: Dict[str, Any], state: Dict[str, Any], raw: str) -> bool:
        view = str(state.get("view") or "main")
        wxid = ctx["wxid"]
        talker = ctx["talker"]
        # 强制校验菜单归属，防止同群其他人的输入被这个会话错误消费（串台）
        if str(state.get("owner_wxid") or "") not in ("", str(wxid)):
            return False
        if str(state.get("owner_talker") or "") not in ("", str(talker)):
            return False
        text = str(raw or "").strip()
        if view == "main":
            t = text.translate(_DOUYU_FULLWIDTH)
            if self._binding(wxid):
                choices = {"1": "pause", "2": "recover", "3": "remark",
                           "4": "unbind", "5": "auto", "6": "auto_time"}
            else:
                choices = {"1": "login", "2": "bind"}
            if t not in choices:
                return False
            action = choices[t]
            if action in ("pause", "recover"):
                self._do_action(ctx, action)
            elif action == "remark":
                state["view"] = "remark"
                self._store_menu(state, wxid, talker)
                self._send(talker, "请回复新备注（回复 0 返回菜单）：")
                return True
            elif action == "bind":
                items = self._bind_available(ctx)
                if not items:
                    self._send(talker, "暂无可绑定的雷神账号。请先发 /雷神登录 登录雷神账号，或先在雷神管理页添加账号。")
                else:
                    state["view"] = "bind_pick"
                    self._store_menu(state, wxid, talker)
                    self._cmd_bind(ctx, [])
                return True
            elif action == "login":
                state["view"] = "login_phone"
                self._store_menu(state, wxid, talker)
                self._send(talker, "请回复手机号 [备注]（备注可留空；回复 0 取消）：")
                return True
            elif action == "unbind":
                self._cmd_unbind(ctx, [])
                self._clear_menu(wxid, talker)
                return True
            elif action == "auto":
                self._cmd_auto(ctx, [])
            elif action == "auto_time":
                state["view"] = "auto_time"
                self._store_menu(state, wxid, talker)
                self._send(talker, "请回复自动暂停时间 HH:MM（例如 03:00；回复 0 返回菜单）：")
                return True
            self._store_menu(state, wxid, talker)
            return True

        if view == "auto_time":
            if text == "0":
                state["view"] = "main"
                self._store_menu(state, wxid, talker)
                self._send(talker, self._menu_text(wxid))
                return True
            value = text.translate(_DOUYU_FULLWIDTH)
            if not re.fullmatch(r"\d{1,2}:\d{2}", value):
                self._send(talker, "时间格式应为 HH:MM，例如 03:00；回复 0 返回菜单。")
                return True
            self._cmd_auto(ctx, [value])
            state["view"] = "main"
            self._store_menu(state, wxid, talker)
            return True

        if view == "remark":
            if text == "0":
                state["view"] = "main"
                self._store_menu(state, wxid, talker)
                self._send(talker, self._menu_text(wxid))
                return True
            self._cmd_remark(ctx, [text])
            state["view"] = "main"
            self._store_menu(state, wxid, talker)
            return True

        if view == "bind_pick":
            if text == "0":
                state["view"] = "main"
                self._store_menu(state, wxid, talker)
                self._send(talker, self._menu_text(wxid))
                return True
            args = text.split()
            if args and args[0].isdigit():
                self._cmd_bind(ctx, args)
                state["view"] = "main"
                self._store_menu(state, wxid, talker)
                return True
            self._send(talker, "请回复序号 [备注]，或 0 返回菜单。")
            return True

        if view == "login_phone":
            if text == "0":
                self._clear_menu(wxid, talker)
                self._send(talker, "已取消雷神登录。")
                return True
            args = text.split()
            if not args:
                self._send(talker, "请回复手机号 [备注]（备注可留空；回复 0 取消）：")
                return True
            self._cmd_login(ctx, args)
            return True

        if view == "login_captcha":
            if text == "0":
                self._clear_menu(wxid, talker)
                self._send(talker, "已取消雷神登录。")
                return True
            try:
                self._confirm_login_captcha(ctx, state, text)
            except _LeishenError as exc:
                self._send(talker, f"图形验证失败：{exc.message}")
            return True

        if view == "login_sms":
            if text == "0":
                self._clear_menu(wxid, talker)
                self._send(talker, "已取消雷神登录。")
                return True
            try:
                self._finish_login(ctx, state, text)
            except _LeishenError as exc:
                self._send(talker, f"短信登录失败：{exc.message}")
            return True

        self._clear_menu(wxid, talker)
        return False

    def _do_action(self, ctx: Dict[str, Any], action: str) -> None:
        rec = self._binding(ctx["wxid"])
        talker = ctx["talker"]
        if not rec:
            self._send(talker, "还没有绑定雷神账号，请先发 /雷神绑定。")
            return
        data = self.action(str(rec.get("account_id") or ""), action)
        acct = data.get("account") if isinstance(data.get("account"), dict) else None
        if acct:
            remark = self._label(acct.get("remark") or rec.get("remark"))
            rec = self._binding(ctx["wxid"]) or dict(rec)
            rec["remark"] = remark
            bindings = self._load_bindings()
            bindings[str(ctx["wxid"])] = rec
            self._save_bindings(bindings)
        label = "暂停" if action == "pause" else ("恢复" if action == "recover" else "刷新")
        note = "（会消耗时长）" if action == "recover" else ""
        prefix = f"✅ 已{label}计时{note}" if action != "refresh" else "✅ 已刷新状态"
        self._send(talker, prefix + "\n\n" + self._render_account(ctx["wxid"], acct))

    def _cmd_remark(self, ctx: Dict[str, Any], args: List[str]) -> None:
        talker = ctx["talker"]
        rec = self._binding(ctx["wxid"])
        if not rec:
            self._send(talker, "还没有绑定雷神账号，请先发 /雷神绑定。")
            return
        remark = " ".join(str(a) for a in args).strip()[:40]
        if not remark:
            self._send(talker, "用法：/雷神备注 新备注")
            return
        data = self.set_remark(str(rec.get("account_id") or ""), remark)
        acct = data.get("account") if isinstance(data.get("account"), dict) else {}
        final_remark = self._label(acct.get("remark") or remark)
        rec["remark"] = final_remark
        bindings = self._load_bindings()
        bindings[str(ctx["wxid"])] = rec
        self._save_bindings(bindings)
        self._send(talker, f"✅ 雷神账号备注已更新：{final_remark}")

    def _bind_available(self, ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
        own = str(ctx["wxid"])
        bound = {str(item.get("account_id") or "") for wxid, item in self._load_bindings().items()
                 if wxid != own}
        return [item for item in self.accounts()
                if str(item.get("account_id") or "") not in bound]

    def _cmd_bind(self, ctx: Dict[str, Any], args: List[str]) -> None:
        talker = ctx["talker"]
        rec = self._binding(ctx["wxid"])
        if rec:
            self._send(talker, f"当前微信已绑定雷神账号：{self._label(rec.get('remark'))}，请先 /雷神解绑。")
            return
        items = self._bind_available(ctx)
        if not items:
            self._send(talker, "暂无可绑定的雷神账号。请先发 /雷神登录 登录雷神账号，或先在雷神管理页添加账号。")
            return
        if not args:
            lines = ["请选择要绑定的雷神账号：", ""]
            for idx, item in enumerate(items, 1):
                lines.append(f"{idx}. {self._label(item.get('remark'))}")
            lines += ["", "回复：/雷神绑定 序号 [备注]", "备注可留空继承原备注；也可在绑定时改成新备注。"]
            self._send(talker, "\n".join(lines))
            return
        idx_text = str(args[0] or "").strip()
        if not idx_text.isdigit():
            self._send(talker, "用法：/雷神绑定 序号 [备注]")
            return
        idx = int(idx_text)
        if idx < 1 or idx > len(items):
            self._send(talker, f"序号需要在 1~{len(items)} 之间。")
            return
        acct = dict(items[idx - 1])
        remark = " ".join(str(a) for a in args[1:]).strip()[:40]
        if remark:
            data = self.set_remark(str(acct.get("account_id") or ""), remark)
            updated = data.get("account") if isinstance(data.get("account"), dict) else {}
            if updated:
                acct.update(updated)
        self._bind(ctx["wxid"], talker, acct, remark or str(acct.get("remark") or ""))
        self._send(talker, f"✅ 已绑定雷神账号：{self._label(acct.get('remark'))}")

    def _cmd_login(self, ctx: Dict[str, Any], args: List[str]) -> None:
        talker = ctx["talker"]
        if self._binding(ctx["wxid"]):
            self._send(talker, "当前微信已绑定雷神账号，如需换号请先 /雷神解绑；一个微信只绑定一个雷神账号。")
            return
        if len(args) < 1:
            self._store_menu({"view": "login_phone"}, ctx["wxid"], talker)
            self._send(talker, "请回复手机号 [备注]（备注可留空；回复 0 取消）：")
            return
        phone = str(args[0] or "").strip()
        remark = " ".join(str(a) for a in args[1:]).strip()[:40]
        if not re.fullmatch(r"1\d{10}", phone):
            self._send(talker, "手机号格式错误，请重新输入 11 位手机号（回复 0 取消）：")
            return
        try:
            data = self.login_start(phone, remark)
        except _LeishenError as exc:
            raise _LeishenError(str(exc.message).replace(phone, "该账号")) from exc
        sid = str(data.get("session_id") or "").strip()
        if not sid:
            raise _LeishenError("登录服务未返回登录会话")
        state = {"view": "login_sms", "login_sid": sid,
                 "login_remark": remark}
        self._store_menu(state, ctx["wxid"], talker)
        self._send(talker, "✅ 后台已完成极验并发送短信，请输入短信验证码（回复 0 取消）：")

    def _confirm_login_captcha(self, ctx: Dict[str, Any], state: Dict[str, Any], code: str) -> None:
        sid = str(state.get("login_sid") or "")
        if not sid:
            raise _LeishenError("登录会话已失效，请重新发 /雷神登录")
        self.login_captcha(sid, str(code or "").strip())
        state["view"] = "login_sms"
        self._store_menu(state, ctx["wxid"], ctx["talker"])
        self._send(ctx["talker"], "✅ 图形验证码已通过，短信已发送，请输入短信验证码（回复 0 取消）：")

    def _finish_login(self, ctx: Dict[str, Any], state: Dict[str, Any], smscode: str) -> None:
        sid = str(state.get("login_sid") or "")
        if not sid:
            raise _LeishenError("登录会话已失效，请重新发 /雷神登录")
        data = self.login_sms(sid, str(smscode or "").strip())
        acct = data.get("account") if isinstance(data.get("account"), dict) else {}
        aid = str(acct.get("account_id") or "")
        if not aid:
            raise _LeishenError("登录失败：未返回雷神账号")
        owner = self._bound_owner(aid)
        if owner and owner != ctx["wxid"]:
            raise _LeishenError("该雷神账号已被其他微信绑定")
        remark = str(state.get("login_remark") or acct.get("remark") or "").strip()[:40] or "雷神账号"
        if not acct.get("remark"):
            try:
                updated = self.set_remark(aid, remark)
                if isinstance(updated.get("account"), dict):
                    acct.update(updated["account"])
            except _LeishenError:
                pass
        self._bind(ctx["wxid"], ctx["talker"], acct, remark)
        self._clear_menu(ctx["wxid"], ctx["talker"])
        self._send(ctx["talker"], f"✅ 已登录并绑定雷神账号：{self._label(remark)}")

    def _cmd_auto(self, ctx: Dict[str, Any], args: List[str]) -> None:
        talker = ctx["talker"]
        rec = self._binding(ctx["wxid"])
        if not rec:
            self._send(talker, "还没有绑定雷神账号，请先发 /雷神登录。")
            return
        aid = str(rec.get("account_id") or "")
        acct = {}
        try:
            acct = next((item for item in self.accounts()
                         if str(item.get("account_id") or "") == aid), {}) or {}
        except _LeishenError as exc:
            self._send(talker, f"读取雷神账号失败：{exc.message}")
            return
        auto = acct.get("auto_pause") if isinstance(acct.get("auto_pause"), dict) else {}
        current_enabled = bool(auto.get("enabled"))
        time_text = str(auto.get("time") or "02:00")
        want_enabled: Optional[bool] = None
        set_time = ""
        if args:
            for arg in args:
                value = str(arg or "").strip().translate(_DOUYU_FULLWIDTH)
                if value in ("开", "开启", "on", "ON", "1"):
                    want_enabled = True
                elif value in ("关", "关闭", "off", "OFF", "0"):
                    want_enabled = False
                elif re.fullmatch(r"\d{1,2}:\d{2}", value):
                    set_time = value
                else:
                    self._send(talker, "用法：/雷神自动 [开|关] [HH:MM]")
                    return
            if want_enabled is None and not set_time:
                want_enabled = not current_enabled
        else:
            want_enabled = not current_enabled
        data = self.set_auto(aid, want_enabled, set_time)
        changed = data.get("account") if isinstance(data.get("account"), dict) else {}
        new_auto = changed.get("auto_pause") if isinstance(changed.get("auto_pause"), dict) else {}
        final_enabled = bool(new_auto.get("enabled")) if new_auto else bool(want_enabled if want_enabled is not None else current_enabled)
        final_time = str(new_auto.get("time") or set_time or time_text)
        lines = [
            f"自动暂停：{'已开启' if final_enabled else '已关闭'}",
            f"时间：{final_time}",
        ]
        if changed.get("next_run"):
            lines.append(f"下次：{changed.get('next_run')}")
        self._send(talker, "\n".join(lines))

    def _cmd_unbind(self, ctx: Dict[str, Any], args: List[str]) -> None:
        talker = ctx["talker"]
        own = str(ctx["wxid"])
        target = str(args[0] if args else own).strip()
        if not target:
            self._send(talker, "用法：/雷神解绑 [wxid]")
            return
        if target != own and not ctx.get("is_admin"):
            self._send(talker, "只有管理员可以解绑其他微信。")
            return
        bindings = self._load_bindings()
        removed = bindings.pop(target, None)
        if not removed:
            self._send(talker, "没有找到该微信的雷神绑定。")
            return
        self._save_bindings(bindings)
        self._send(talker, "✅ 已解绑雷神账号（雷神账号本身保留）。")
