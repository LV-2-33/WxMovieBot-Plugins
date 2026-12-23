"""Emby 账号命令（注册 / 重置 / 绑定 / 一次性密码轮换）的纯逻辑测试。

不连宿主、不联网：Emby 用 FakeEmby 顶掉，手机侧只用 `_parse()` 模拟一条入站。
"""

import re
import time
from datetime import datetime, timedelta, timezone

import test_plugin as base

_module = base._module
_plugin = base._plugin
_payload = base._payload
_parse = base._parse
_load_plugin = base._load_plugin

MS = _load_plugin()


def _error_cls(owner):
    """取 owner 所属模块里那个 `_EmbyError`。

    `_load_plugin()` 每次都会重新 import 一次模块、生成一批新类；
    假 Emby 必须抛「插件实例真正会 catch 的那个类」，否则会落到通用错误分支。
    """
    return type(owner).start.__globals__["_EmbyError"]


class FakeEmby:
    """把 EmbyClient 的那几个接口按真实行为顶掉（401 = 密码不对）。"""

    def __init__(self, users=None, error_cls=None):
        self._err = error_cls or RuntimeError
        self.users_list = [dict(u) for u in (users or [])]
        self.created = []
        self.passwords = {}
        self.auth = {}
        self.policy_written = {}
        self.deleted = []
        self.net_down = False
        self._seq = 0
        for user in self.users_list:
            self.auth[str(user.get("Name"))] = ""
            self.passwords[str(user.get("Id"))] = ""

    # -- 接口 --
    def users(self):
        if self.net_down:
            raise self._err("连不上 Emby", 0)
        return [dict(u) for u in self.users_list]

    def user(self, user_id):
        for user in self.users_list:
            if str(user.get("Id")) == str(user_id):
                return dict(user)
        raise self._err("找不到", 404)

    def find_user(self, name):
        key = str(name or "").casefold()
        for user in self.users_list:
            if str(user.get("Name", "")).casefold() == key:
                return dict(user)
            if str(user.get("Id")) == str(name):
                return dict(user)
        return None

    def create_user(self, name):
        self._seq += 1
        user = {"Id": f"u{self._seq}", "Name": name,
                "Policy": {"EnableAllFolders": True, "IsAdministrator": False,
                           "LockedOutDate": "2020-01-01T00:00:00.0000000Z",
                           "InvalidLoginAttemptCount": 3}}
        self.users_list.append(user)
        self.created.append(name)
        return dict(user)

    def update_policy(self, user_id, policy):
        self.policy_written[str(user_id)] = dict(policy)

    def set_password(self, user_id, new_password, current_password=""):
        if self.net_down:
            raise self._err("连不上 Emby", 0)
        self.passwords[str(user_id)] = new_password
        for user in self.users_list:
            if str(user.get("Id")) == str(user_id):
                self.auth[str(user.get("Name"))] = new_password

    def delete_user(self, user_id):
        self.deleted.append(str(user_id))
        self.users_list = [u for u in self.users_list if str(u.get("Id")) != str(user_id)]

    def authenticate(self, username, password):
        if self.net_down:
            raise self._err("连不上 Emby", 0)
        if self.auth.get(str(username)) == password:
            return {"AccessToken": "fake"}
        raise self._err("用户名或密码错误", 401)


def _with_fake(users=None, **cfg):
    """插件 + 模块 + 假 Emby（登录地址也固定，避免真去读宿主配置）。"""
    plugin, module = _module(**cfg)
    signup = plugin.emby_signup()
    signup.stop()                       # 测试里不让 60 秒线程掺和
    fake = FakeEmby(users=users, error_cls=_error_cls(signup))
    signup.client = lambda: fake
    signup.login_url = lambda: "https://emby.test"
    return plugin, module, signup, fake


def _replies(plugin):
    return [c.get("content", "") for c in plugin._bridge_payload()["commands"]]


def _reply(plugin):
    return "\n".join(_replies(plugin))


def _binding(signup, wxid):
    return (signup._load().get("bindings") or {}).get(wxid)


def _seed(signup, *, wxid="wxid_a", username="张三", user_id="u1",
          password="oldpw", state="pending", rotate_at=None, talker=None):
    now = time.time()
    rec = {
        "wxid": wxid, "nickname": "老王", "talker": talker or wxid,
        "emby_username": username, "emby_user_id": user_id,
        "bound_at": int(now), "bound_by": "self",
        "issued_password": password, "issued_at": int(now),
        "rotate_at": int(rotate_at if rotate_at is not None else now + 300),
        "rotate_state": state, "fail_count": 0,
    }
    signup._save({"version": 1, "bindings": {wxid: rec}})
    return rec


# ---------------------------------------------------------------- 命令解析

def test_command_aliases_parse():
    parse = MS.EmbySignup.parse_command
    # /菜单 /帮助 /? 已移到 WxMovieBot 插件层统一主菜单，不再是 Emby 命令
    assert parse("/菜单") is None
    assert parse("/帮助") is None
    assert parse("/?") is None
    assert parse("/注册 张三") == ("register", ["张三"])
    assert parse("/重置密码") == ("reset", [])
    assert parse("/重置 张三") == ("reset", ["张三"])
    assert parse("／重置密码") == ("reset", [])          # 全角斜杠
    assert parse("注册 张三") is None                     # 没有斜杠不认
    assert parse("/sh 星际") is None                      # 宿主命令不抢
    assert parse("/我的账号") == ("info", [])


def test_only_emby_words_are_intercepted():
    plugin, _ = _module()
    assert plugin.is_emby_command("/注册 张三")
    assert not plugin.is_emby_command("/菜单")
    assert not plugin.is_emby_command("/sh 星际")
    assert not plugin.is_emby_command("注册 张三")


def test_identity_private_uses_talker():
    """私聊时模块给的 sender 是空，身份键必须回落到 talker（它就是对方 wxid）。"""
    assert MS.EmbySignup.identity_of(
        {"talker": "wxid_a", "sender": "", "senderName": "老王"}) == ("wxid_a", "wxid_a", "老王")


def test_identity_group_uses_sender():
    assert MS.EmbySignup.identity_of(
        {"talker": "123@chatroom", "sender": "wxid_a", "senderName": "老王"}
    ) == ("wxid_a", "123@chatroom", "老王")


# ---------------------------------------------------------------- 注册

def test_register_creates_user_binds_and_schedules_rotation():
    plugin, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="wxid_a", sender="", senderName="老王",
                            content="/注册 张三"))
    assert fake.created == ["张三"]
    rec = _binding(signup, "wxid_a")
    assert rec["emby_username"] == "张三" and rec["emby_user_id"] == "u1"
    assert rec["rotate_state"] == "pending"
    assert 240 <= rec["rotate_at"] - time.time() <= 300
    text = _reply(plugin)
    assert "账号已开通" in text and "用户名：张三" in text
    assert f"密码：{rec['issued_password']}" in text
    assert "https://emby.test" in text
    assert "密码待改（" in text and "到期）" in text


def test_register_policy_drops_login_state_and_admin():
    _, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    policy = fake.policy_written["u1"]
    assert "LockedOutDate" not in policy
    assert "InvalidLoginAttemptCount" not in policy
    assert policy["IsAdministrator"] is False and policy["IsDisabled"] is False
    assert policy["EnableAllFolders"] is True


def test_register_rejects_bad_and_reserved_names():
    plugin, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="wxid_a", content="/注册 张"))
    assert "2-20 位" in _reply(plugin) and not fake.created
    plugin._bridge = {}
    _parse(module, _payload(talker="wxid_a", msgId=2, content="/注册 admin"))
    assert "保留名" in _reply(plugin) and not fake.created


def test_register_rejects_existing_emby_user():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u9", "Name": "张三"}])
    _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    assert "已存在" in _reply(plugin) and "/重置密码 张三" in _reply(plugin)
    assert not fake.created


def test_register_rejects_when_already_bound():
    plugin, module, signup, fake = _with_fake()
    _seed(signup, wxid="wxid_a", username="已有的")
    _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    assert "已绑定" in _reply(plugin) and "先 /解绑" in _reply(plugin)
    assert not fake.created


def test_register_rejects_name_bound_to_other_wxid():
    plugin, module, signup, fake = _with_fake()
    _seed(signup, wxid="wxid_other", username="张三", user_id="u7")
    _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    assert "已绑定其他微信" in _reply(plugin)
    assert not fake.created


def test_register_rolls_back_when_password_write_fails():
    plugin, module, signup, fake = _with_fake()

    def boom(*args, **kwargs):
        raise fake._err("set password failed", 500)

    fake.set_password = boom
    _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    assert fake.deleted == ["u1"]                 # 回滚删号，不留半成品
    assert _binding(signup, "wxid_a") is None
    assert "回滚" in _reply(plugin)


def test_register_rolls_back_when_login_verify_fails():
    plugin, module, signup, fake = _with_fake()
    fake.authenticate = lambda *a, **k: (_ for _ in ()).throw(fake._err("bad", 401))
    _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    assert fake.deleted == ["u1"]
    assert _binding(signup, "wxid_a") is None
    assert "登录验证" in _reply(plugin)


def test_register_group_denied_when_disallowed():
    plugin, module, signup, fake = _with_fake(emby_group_allow=False)
    _parse(module, _payload(talker="123@chatroom", sender="wxid_a",
                            content="/注册 张三"))
    assert "请私聊" in _reply(plugin) and not fake.created


def test_register_in_group_binds_sender_and_replies_to_group():
    plugin, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="123@chatroom", sender="wxid_a",
                            senderName="老王", content="/注册 张三"))
    rec = _binding(signup, "wxid_a")
    assert rec["talker"] == "123@chatroom"
    assert plugin._bridge_payload()["commands"][0]["talker"] == "123@chatroom"


def test_register_respects_user_limit():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u9", "Name": "别人"}], emby_max_users=1)
    _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    assert "上限" in _reply(plugin) and not fake.created


def test_register_reports_emby_down():
    plugin, module, signup, fake = _with_fake()
    fake.net_down = True
    _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    assert "Emby 没连上" in _reply(plugin)


# ---------------------------------------------------------------- 重置

def test_reset_member_only_own_account():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "张三"}, {"Id": "u2", "Name": "李四"}],
        admin_talkers="wxid_admin")
    _seed(signup, wxid="wxid_member", username="张三", user_id="u1")
    _parse(module, _payload(talker="wxid_member", content="/重置密码 李四"))
    assert "只能重置自己绑定的账号" in _reply(plugin)


def test_reset_admin_can_reset_anyone():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u2", "Name": "李四"}], admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_admin", content="/重置密码 李四"))
    text = _reply(plugin)
    assert "密码已重置（李四）" in text and "新密码：" in text
    assert fake.passwords["u2"] and fake.passwords["u2"] in text


def test_reset_own_without_argument():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1")
    _parse(module, _payload(talker="wxid_a", content="/重置密码"))
    rec = _binding(signup, "wxid_a")
    assert rec["rotate_state"] == "pending" and rec["issued_password"] in _reply(plugin)


def test_reset_without_binding_is_refused():
    plugin, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="wxid_a", content="/重置密码"))
    assert "还没绑定" in _reply(plugin) and "/绑定 用户名" in _reply(plugin)


def test_reset_refuses_admin_account():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "老大", "Policy": {"IsAdministrator": True}}])
    _parse(module, _payload(talker="wxid_a", content="/重置密码 老大"))
    assert "管理员账号不支持重置" in _reply(plugin)
    assert fake.passwords.get("u1") in (None, "")


def test_reset_unknown_account():
    plugin, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="wxid_a", content="/重置密码 王五"))
    assert "Emby 里没有 王五" in _reply(plugin)


def test_reset_updates_rotation_of_bound_owner():
    """管理员重置别人的号：轮换和提示都落在那个号的绑定会话上。"""
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "张三"}], admin_talkers="wxid_admin")
    _seed(signup, wxid="wxid_owner", username="张三", user_id="u1",
          state="off", password="", talker="wxid_owner")
    _parse(module, _payload(talker="wxid_admin", content="/重置密码 张三"))
    rec = _binding(signup, "wxid_owner")
    assert rec["rotate_state"] == "pending" and rec["issued_password"]
    assert rec["talker"] == "wxid_owner"


# ---------------------------------------------------------------- 绑定 / 解绑

def test_bind_existing_account():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _parse(module, _payload(talker="wxid_a", senderName="老王", content="/绑定 张三"))
    rec = _binding(signup, "wxid_a")
    assert rec["emby_username"] == "张三" and rec["emby_user_id"] == "u1"
    assert rec["nickname"] == "老王" and rec["rotate_state"] == "off"
    assert _reply(plugin) == "✅ 已绑定：张三"


def test_bind_unknown_account():
    plugin, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="wxid_a", content="/绑定 王五"))
    assert "Emby 里没有 王五" in _reply(plugin)


def test_bind_twice_asks_unbind_first():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "张三"}, {"Id": "u2", "Name": "李四"}])
    _parse(module, _payload(talker="wxid_a", content="/绑定 张三"))
    _parse(module, _payload(talker="wxid_a", msgId=2, content="/绑定 李四"))
    assert "先 /解绑" in _reply(plugin)


def test_bind_account_owned_by_other_wxid():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_other", username="张三", user_id="u1")
    _parse(module, _payload(talker="wxid_a", content="/绑定 张三"))
    assert "已绑定其他微信" in _reply(plugin)


def test_bind_for_someone_requires_admin():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "张三"}], admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_member", content="/绑定 张三 wxid_a"))
    assert "只有管理员" in _reply(plugin)
    assert _binding(signup, "wxid_a") is None


def test_admin_binds_for_other_wxid():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "张三"}], admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_admin", content="/绑定 张三 wxid_b"))
    rec = _binding(signup, "wxid_b")
    assert rec["talker"] == "wxid_b" and rec["bound_by"].startswith("admin:")
    assert _reply(plugin) == "✅ 已绑定：张三 → wxid_b"


def test_unbind_keeps_emby_account():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1")
    _parse(module, _payload(talker="wxid_a", content="/解绑"))
    assert _binding(signup, "wxid_a") is None
    assert fake.users_list and _reply(plugin) == "✅ 已解绑：张三"


def test_unbind_other_requires_admin():
    plugin, module, signup, fake = _with_fake(admin_talkers="wxid_admin")
    _seed(signup, wxid="wxid_other", username="张三", user_id="u1")
    _parse(module, _payload(talker="wxid_member", content="/解绑 wxid_other"))
    assert "解绑只能由管理员操作" in _reply(plugin)
    assert _binding(signup, "wxid_other") is not None


def test_unbind_unbound_is_gentle():
    plugin, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="wxid_a", content="/解绑"))
    assert "还没绑定" in _reply(plugin)


# ---------------------------------------------------------------- 我的账号 / 菜单 / 用户列表

def test_my_account_shows_state_and_expiry():
    plugin, module, signup, fake = _with_fake()
    _seed(signup, wxid="wxid_a", username="张三", rotate_at=time.time() + 120)
    _parse(module, _payload(talker="wxid_a", content="/我的账号"))
    text = _reply(plugin)
    assert "你绑定的是：张三" in text and "密码待改" in text and "到期" in text


def test_my_account_when_unbound():
    plugin, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="wxid_a", content="/我的账号"))
    assert "还没绑定" in _reply(plugin)


def test_menu_is_unified_and_role_free():
    plugin, module, signup, fake = _with_fake(admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_member", content="/菜单"))
    member_text = _reply(plugin)
    assert "主菜单" in member_text
    assert "Emby 账号命令" in member_text and "/注册" in member_text and "/用户列表" in member_text
    assert "/农场" in member_text and "/斗鱼" in member_text
    assert "当前状态" not in member_text and "还没绑定 Emby" not in member_text
    assert "/农场登录" not in member_text  # 子命令不展开
    _parse(module, _payload(talker="wxid_admin", msgId=2, content="/菜单"))
    admin_text = _replies(plugin)[-1]
    assert "主菜单" in admin_text and "/用户列表" in admin_text and "/斗鱼" in admin_text


def test_menu_no_longer_shows_bound_status():
    plugin, module, signup, fake = _with_fake()
    _seed(signup, wxid="wxid_a", username="张三", rotate_at=time.time() + 90)
    _parse(module, _payload(talker="wxid_a", content="/菜单"))
    text = _reply(plugin)
    assert "已绑定 张三" not in text and "当前状态" not in text
    assert "/农场" in text and "/斗鱼" in text


def test_user_list_requires_admin():
    plugin, module, signup, fake = _with_fake(admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_member", content="/用户列表"))
    assert "只有管理员能用" in _reply(plugin)


def test_user_list_groups_bound_first_then_free():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "张三"}, {"Id": "u2", "Name": "李四"},
               {"Id": "u3", "Name": "王五"}],
        admin_talkers="wxid_admin")
    _seed(signup, wxid="wxid_a", username="李四", user_id="u2")
    _parse(module, _payload(talker="wxid_admin", content="/用户列表"))
    text = _reply(plugin)
    lines = text.split("\n")
    head = lines[0]
    assert "Emby 用户 3" in head and "已绑定 1" in head and "未绑定 2" in head
    # 段落顺序：已绑定在前，未绑定在后；编号连续
    def _at(prefix):
        for index, line in enumerate(lines):
            if line.startswith(prefix):
                return index
        raise AssertionError(f"没有以 {prefix} 开头的行：{lines}")

    assert lines.index("已绑定") < _at("1. 李四（—）") < lines.index("未绑定")
    assert _at("2. 张三（—）") > lines.index("未绑定")
    assert _at("3. 王五（—）") > _at("2. 张三（—）")


def test_user_list_shows_last_activity_date():
    now = datetime.now(timezone.utc)
    plugin, module, signup, fake = _with_fake(
        users=[
            {"Id": "u1", "Name": "张三", "LastActivityDate": (now - timedelta(days=2)).isoformat().replace("+00:00", "Z")},
            {"Id": "u2", "Name": "李四", "LastLoginDate": (now - timedelta(hours=3)).isoformat().replace("+00:00", "Z")},
            {"Id": "u3", "Name": "王五"},
        ],
        admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_admin", content="/用户列表"))
    text = _reply(plugin)
    assert "张三（2天前）" in text
    assert "李四（3小时前）" in text
    assert "王五（—）" in text


def test_last_activity_relative_units():
    now = datetime.now(timezone.utc)

    def display(delta):
        raw = (now - delta).isoformat().replace("+00:00", "Z")
        return MS.EmbySignup._last_activity_text({"LastActivityDate": raw})

    assert re.fullmatch(r"\d+秒钟前", display(timedelta(seconds=5)))
    assert re.fullmatch(r"\d+分钟前", display(timedelta(minutes=5)))
    assert re.fullmatch(r"\d+小时前", display(timedelta(hours=5)))
    assert display(timedelta(days=2)) == "2天前"
    assert display(timedelta(days=270)) == "9个月前"
    assert display(timedelta(days=365)) == "1年前"
    assert MS.EmbySignup._last_activity_text({}) == "—"


def test_user_list_marks_stale_binding():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "张三"}], admin_talkers="wxid_admin")
    _seed(signup, wxid="wxid_gone", username="旧号", user_id="u404")
    _parse(module, _payload(talker="wxid_admin", content="/用户列表"))
    assert "账号已不存在" in _reply(plugin)


# ---------------------------------------------------------------- 长文本切条

def test_split_text_respects_limit_and_keeps_content():
    text = "\n".join(f"{i}. 一条比较长的用户列表行" * 3 for i in range(200))
    chunks = MS.EmbySignup.split_text(text, 1500)
    assert len(chunks) > 1
    assert all(len(c) <= 1500 for c in chunks)
    assert "\n".join(chunks) == text


def test_split_text_hard_cuts_single_long_line():
    line = "x" * 3200
    chunks = MS.EmbySignup.split_text(line, 1500)
    assert [len(c) for c in chunks] == [1500, 1500, 200]


def test_long_user_list_is_enqueued_as_multiple_messages():
    """列表一次全发，但一条微信文本最多 1500 字：插件侧切条，手机侧不分片。"""
    users = [{"Id": f"u{i}", "Name": f"超长用户名测试{i:04d}"} for i in range(300)]
    plugin, module, signup, fake = _with_fake(users=users, admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_admin", content="/用户列表"))
    replies = _replies(plugin)
    assert len(replies) > 1
    assert all(len(r) <= 1500 for r in replies)


# ---------------------------------------------------------------- 密码轮换

def test_rotation_skips_when_user_changed_password():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1", password="oldpw",
          rotate_at=time.time() - 1)
    fake.auth["张三"] = "user-changed-this"
    signup.rotate_tick()
    rec = _binding(signup, "wxid_a")
    assert rec["rotate_state"] == "skipped"
    assert rec["issued_password"] == "" and rec["rotate_at"] == 0
    assert _replies(plugin) == []                    # 不改就不发消息


def test_rotation_resets_when_password_untouched():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1", password="oldpw",
          rotate_at=time.time() - 1)
    fake.auth["张三"] = "oldpw"
    signup.rotate_tick()
    rec = _binding(signup, "wxid_a")
    assert rec["rotate_state"] == "rotated" and rec["issued_password"] == ""
    new_password = fake.passwords["u1"]
    assert new_password and new_password != "oldpw"
    text = _reply(plugin)
    assert "5 分钟未修改，已自动重置" in text
    assert new_password not in text                  # 提示里绝不能带新密码
    assert "/重置密码" in text


def test_rotation_is_terminal_and_not_repeated():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1", password="oldpw",
          rotate_at=time.time() - 1)
    fake.auth["张三"] = "oldpw"
    signup.rotate_tick()
    signup._bridge_marks = len(_replies(plugin))
    signup.rotate_tick(now=time.time() + 3600)
    assert len(_replies(plugin)) == signup._bridge_marks      # 只轮换一次


def test_rotation_retries_on_network_error():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1", password="oldpw",
          rotate_at=time.time() - 1)
    fake.net_down = True
    signup.rotate_tick()
    rec = _binding(signup, "wxid_a")
    assert rec["rotate_state"] == "pending" and rec["fail_count"] == 1
    assert rec["issued_password"] == "oldpw"          # 还要留着下次试登录


def test_rotation_marks_failed_after_limit():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1", password="oldpw",
          rotate_at=time.time() - 1)
    fake.net_down = True
    for _ in range(MS._EMBY_ROTATE_MAX_FAIL):
        signup.rotate_tick()
    rec = _binding(signup, "wxid_a")
    assert rec["rotate_state"] == "failed"
    assert rec["issued_password"] == ""               # 终态就清空暂存
    assert _replies(plugin) == []


def test_rotation_ignores_future_bindings():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1", password="oldpw",
          rotate_at=time.time() + 600)
    assert signup.rotate_tick() == 0
    assert _binding(signup, "wxid_a")["rotate_state"] == "pending"


def test_rotation_disabled_by_zero_minutes():
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}],
                                              emby_rotate_minutes=0)
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1", password="oldpw",
          rotate_at=time.time() - 1)
    assert signup.rotate_tick() == 0
    assert _binding(signup, "wxid_a")["rotate_state"] == "pending"
    assert not signup.running()


def test_rotation_thread_stops_on_reload():
    """保存配置会重跑 init_plugin：旧线程必须停，否则叠加多个扫描线程。"""
    plugin = _plugin(emby_rotate_minutes=5)
    signup = plugin.emby_signup()
    assert signup.running()
    old_thread = signup._thread
    generation = signup._generation
    signup.start()                      # 模拟第二次初始化
    assert signup._generation > generation
    assert signup.running()
    for _ in range(100):
        if not old_thread.is_alive():
            break
        time.sleep(0.02)
    assert not old_thread.is_alive()    # 旧线程自己退出，不和新线程叠着扫
    signup.stop()
    assert not signup.running()


# ---------------------------------------------------------------- 入站拦截

def test_parser_handles_menu_without_calling_ai():
    plugin, module, signup, fake = _with_fake()
    called = []
    plugin.ask_ai = lambda *a, **k: called.append(1) or "AI"
    assert _parse(module, _payload(talker="wxid_a", content="/菜单")) is None
    assert not called
    assert "主菜单" in _reply(plugin)


def test_parser_still_sends_other_slash_commands_to_host():
    _, module, signup, fake = _with_fake()
    msg = _parse(module, _payload(content="/sh 星际"))
    assert msg is not None and msg.text == "/sh 星际"


def test_parser_self_bot_echo_never_creates_account():
    _, module, signup, fake = _with_fake()
    _parse(module, _payload(talker="wxid_a", isSelf=1,
                            flags={"botEcho": True}, content="/注册 张三"))
    assert not fake.created


def test_parser_duplicate_delivery_creates_only_one_account():
    _, module, signup, fake = _with_fake()
    payload = _payload(talker="wxid_a", msgId=77, content="/注册 张三")
    _parse(module, payload)
    _parse(module, payload)
    assert fake.created == ["张三"]


def test_commands_off_falls_back_to_host():
    _, module, signup, fake = _with_fake(emby_enabled=False)
    msg = _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    assert msg is not None and msg.text == "/注册 张三"
    assert not fake.created


def test_menu_works_while_ai_is_down():
    """AI 挂了不影响账号命令：这是两条独立路径。"""
    plugin, module, signup, fake = _with_fake()

    def boom(*a, **k):
        raise RuntimeError("ai down")

    plugin.ask_ai = boom
    assert _parse(module, _payload(talker="wxid_a", content="/我的账号")) is None
    assert "还没绑定" in _reply(plugin)


# ---------------------------------------------------------------- 配置页 / 状态页

def test_form_exposes_emby_settings():
    plugin = _plugin()
    plugin.emby_signup().stop()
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
    for field in ("emby_enabled", "emby_template_user_id", "emby_password_len",
                  "emby_max_users", "emby_rotate_minutes", "emby_group_allow",
                  "emby_login_url"):
        assert field in models, field
        assert field in defaults, field
    assert defaults["emby_rotate_minutes"] == 5
    assert defaults["emby_group_allow"] is True


def _page_text(plugin):
    """把 get_page() 里所有 VAlert 的 text 抠出来拼成一段。"""
    found = []

    def walk(node):
        if isinstance(node, dict):
            props = node.get("props") or {}
            if isinstance(props.get("text"), str):
                found.append(props["text"])
            walk(node.get("content") or [])
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(plugin.get_page())
    return "\n".join(found)


def test_page_lists_bindings_without_crashing():
    plugin, module, signup, fake = _with_fake()
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1")
    text = _page_text(plugin)
    assert "Emby 账号命令" in text and "张三" in text and "wxid_a" in text


def test_page_never_shows_password():
    plugin, module, signup, fake = _with_fake()
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1", password="secret-pw-123")
    assert "secret-pw-123" not in _page_text(plugin)


# ---------------------------------------------------------------- 重启恢复 / 半成品回滚

def test_reload_recovers_stale_processing_state():
    """进程在轮换中途被杀：processing 必须放回 pending，否则这个号再也不会轮换。"""
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "张三"}], emby_rotate_minutes=5)
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1",
          password="oldpw", state="processing", rotate_at=time.time() - 60)
    signup.start()
    assert _binding(signup, "wxid_a")["rotate_state"] == "pending"
    signup.stop()


def test_register_rolls_back_when_template_lookup_fails():
    """权限模板 ID 填错：已经建出来的号要删掉，不能留半成品。"""
    plugin, module, signup, fake = _with_fake(emby_template_user_id="u404")
    _parse(module, _payload(talker="wxid_a", content="/注册 张三"))
    assert fake.deleted == ["u1"]
    assert _binding(signup, "wxid_a") is None
    assert "取不到权限" in _reply(plugin)


def test_admin_reset_sends_password_to_owner_not_requester():
    """管理员替别人重置：密码发到那个号绑定的会话，管理员只收到「已发过去」。"""
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "张三"}], admin_talkers="wxid_admin")
    _seed(signup, wxid="wxid_owner", username="张三", user_id="u1",
          state="off", password="", talker="wxid_owner")
    _parse(module, _payload(talker="wxid_admin", content="/重置密码 张三"))
    cmds = plugin._bridge_payload()["commands"]
    to_owner = [c for c in cmds if c["talker"] == "wxid_owner"]
    to_admin = [c for c in cmds if c["talker"] == "wxid_admin"]
    assert to_owner and "新密码：" in to_owner[0]["content"]
    assert to_admin and "新密码：" not in to_admin[0]["content"]
    assert "已发到它的绑定会话" in to_admin[0]["content"]


# ---------------------------------------------------------------- 3.9.1：登录地址 / 未绑定号的轮换

def test_login_url_uses_custom_setting():
    plugin, module = _module(emby_login_url="https://emby.example.com/")
    signup = plugin.emby_signup()
    signup.stop()
    signup._host_emby = lambda refresh=False: {"url": "host.docker.internal:8097",
                                              "api_key": "k", "play_host": None}
    assert signup.login_url() == "https://emby.example.com"


def test_login_url_falls_back_to_host_config():
    plugin, module = _module()
    signup = plugin.emby_signup()
    signup.stop()
    signup._host_emby = lambda refresh=False: {"url": "host.docker.internal:8097",
                                              "api_key": "k", "play_host": None}
    assert signup.login_url() == "http://host.docker.internal:8097"


def test_replies_have_no_menu_hint():
    """注册 / 绑定 / 重置的回复都不带「发 /菜单 看全部命令」这行尾巴。"""
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _parse(module, _payload(talker="wxid_a", content="/注册 李四"))
    assert "看全部命令" not in _reply(plugin)
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1")
    _parse(module, _payload(talker="wxid_a", msgId=2, content="/重置密码"))
    assert "看全部命令" not in _reply(plugin)
    _parse(module, _payload(talker="wxid_a", msgId=3, content="/绑定 张三"))
    assert "看全部命令" not in _reply(plugin)


def test_reset_unbound_schedules_rotation_and_hints():
    """老账号没绑定任何微信：重置也要排轮换，并且在回复里标出到期时间。"""
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "老账号"}], admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_admin", content="/重置密码 老账号"))
    text = _reply(plugin)
    assert "密码待改（" in text and "到期）" in text
    assert "看全部命令" not in text
    rec = _binding(signup, MS.EmbySignup.STANDALONE_PREFIX + "u1")
    assert rec and rec["standalone"] is True
    assert rec["rotate_state"] == "pending" and rec["talker"] == "wxid_admin"


def test_standalone_rotation_prompts_with_username():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "老账号"}], admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_admin", content="/重置密码 老账号"))
    plugin._bridge.setdefault("cmds", []).clear()
    _parse  # noqa: B018 - 只为可读性
    rec = _binding(signup, MS.EmbySignup.STANDALONE_PREFIX + "u1")
    fake.auth["老账号"] = rec["issued_password"]        # 到点还没改
    signup.rotate_tick(now=time.time() + 600)            # 把「现在」推到窗口之后
    text = _reply(plugin)
    assert "老账号 的密码 5 分钟未修改" in text
    assert "/重置密码 老账号" in text                   # 未绑定的号要带用户名
    assert plugin._bridge_payload()["commands"][-1]["talker"] == "wxid_admin"


def test_bind_clears_standalone_record():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "老账号"}], admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_admin", content="/重置密码 老账号"))
    assert _binding(signup, MS.EmbySignup.STANDALONE_PREFIX + "u1")
    _parse(module, _payload(talker="wxid_admin", msgId=2, content="/绑定 老账号 wxid_b"))
    assert _binding(signup, MS.EmbySignup.STANDALONE_PREFIX + "u1") is None
    assert _binding(signup, "wxid_b")


def test_user_list_does_not_count_standalone_as_bound():
    plugin, module, signup, fake = _with_fake(
        users=[{"Id": "u1", "Name": "老账号"}], admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_admin", content="/重置密码 老账号"))
    plugin._bridge.setdefault("cmds", []).clear()
    _parse(module, _payload(talker="wxid_admin", msgId=2, content="/用户列表"))
    text = _reply(plugin)
    assert "已绑定 0" in text and "未绑定 1" in text
    assert "1. 老账号" in text


def test_my_account_sends_one_message_only():
    """/我的账号 以前把「绑定的是」「状态」拆成两条入队，微信里就是连发两条。"""
    plugin, module, signup, fake = _with_fake()
    _seed(signup, wxid="wxid_a", username="张三", rotate_at=time.time() + 120)
    _parse(module, _payload(talker="wxid_a", content="/我的账号"))
    replies = _replies(plugin)
    assert len(replies) == 1
    assert "你绑定的是：张三" in replies[0] and "状态：" in replies[0]


def test_every_single_command_reply_is_one_message():
    """除了一行超长要切条，一条命令只该出一条微信消息。"""
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    for content in ("/菜单", "/我的账号", "/注册 李四", "/绑定 张三", "/解绑", "/用户列表"):
        plugin._bridge.setdefault("cmds", []).clear()
        _parse(module, _payload(talker="wxid_a", msgId=hash(content) & 0xFFFF, content=content))
        assert len(_replies(plugin)) == 1, content


def test_deadline_label_matches_state_page():
    """回复里的到期时间和 /我的账号 的状态行必须是同一句。"""
    plugin, module, signup, fake = _with_fake(users=[{"Id": "u1", "Name": "张三"}])
    _seed(signup, wxid="wxid_a", username="张三", user_id="u1", rotate_at=time.time() + 120)
    _parse(module, _payload(talker="wxid_a", content="/我的账号"))
    status_reply = _reply(plugin)
    assert "密码待改（" in status_reply and "到期）" in status_reply
    plugin._bridge.setdefault("cmds", []).clear()
    _parse(module, _payload(talker="wxid_a", msgId=2, content="/重置密码"))
    reset_reply = _reply(plugin)
    line = [x for x in reset_reply.split("\n") if x.startswith("⏱")][0]
    assert "密码待改（" in line and "到期）" in line


def test_member_cannot_unbind_even_self():
    """解绑一律走管理员：普通成员发 /解绑 也不给。"""
    plugin, module, signup, fake = _with_fake(admin_talkers="wxid_admin")
    _seed(signup, wxid="wxid_member", username="张三", user_id="u1")
    _parse(module, _payload(talker="wxid_member", content="/解绑"))
    assert "解绑只能由管理员操作" in _reply(plugin)
    assert _binding(signup, "wxid_member") is not None


def test_admin_menu_has_unbind_member_menu_does_not():
    plugin, module, signup, fake = _with_fake(admin_talkers="wxid_admin")
    _parse(module, _payload(talker="wxid_admin", content="/菜单"))
    admin_text = _replies(plugin)[-1]
    assert "/解绑 [wxid]" not in admin_text and "/斗鱼" in admin_text
    plugin._bridge.setdefault("cmds", []).clear()
    _parse(module, _payload(talker="wxid_member", msgId=2, content="/菜单"))
    member_text = _replies(plugin)[-1]
    assert "/解绑" in member_text and "/斗鱼" in member_text


def test_status_page_and_api_show_plugin_version():
    """排查「装的是哪一版」不用猜：状态页第一行和 /wxbridge/status 都带版本号。"""
    plugin = _plugin()
    plugin.emby_signup().stop()
    text = _page_text(plugin)
    assert f"v{plugin.plugin_version}" in text
    assert plugin._bridge_status()["pluginVersion"] == plugin.plugin_version


# ---------------------------------------------------------------- 3.13.1：同 wxid 并发注册只建一个号

def test_concurrent_register_same_wxid_creates_one_account():
    """两条 /注册 同时到：命令锁让它们串行，第二条看到已绑定，不会再建号。"""
    import threading
    plugin, module, signup, fake = _with_fake()
    original_create = fake.create_user

    def slow_create(name):
        time.sleep(0.2)              # 把窗口拉大，没有锁的话两条都会穿过去
        return original_create(name)

    fake.create_user = slow_create
    payload_a = _payload(talker="wxid_a", msgId=7001, content="/注册 张三")
    payload_b = _payload(talker="wxid_a", msgId=7002, content="/注册 李四")
    threads = [threading.Thread(target=lambda p=p: _parse(module, p))
               for p in (payload_a, payload_b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert len(fake.created) == 1                    # 只建了一个号（谁先到不确定）
    rec = _binding(signup, "wxid_a")
    assert rec and rec["emby_username"] == fake.created[0]
    text = _reply(plugin)
    assert "已绑定" in text                          # 第二条被告知已经绑过了


def test_concurrent_register_different_wxid_still_works():
    import threading
    plugin, module, signup, fake = _with_fake()
    payloads = [_payload(talker="wxid_a", msgId=7101, content="/注册 甲甲"),
                _payload(talker="wxid_b", msgId=7102, content="/注册 乙乙")]
    threads = [threading.Thread(target=lambda p=p: _parse(module, p)) for p in payloads]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert sorted(fake.created) == ["乙乙", "甲甲"]
    assert _binding(signup, "wxid_a") and _binding(signup, "wxid_b")
