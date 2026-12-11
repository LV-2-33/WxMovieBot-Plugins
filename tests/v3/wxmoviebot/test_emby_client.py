"""`_EmbyClient` 的 HTTP 层测试：用本地 http.server 顶掉真 Emby。

这一层最容易错（路径、请求体、header、401/网络错误的分流），所以单独测一遍：
不联外网，只起一个 127.0.0.1 上的假 Emby。
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import test_plugin as base

MS = base._load_plugin()
_EmbyClient = MS._EmbyClient
_EmbyError = MS._EmbyError


class _State:
    def __init__(self):
        self.users = {}
        self.passwords = {}
        self.tokens_seen = []
        self.paths = []
        self._seq = 0

    def new_id(self):
        self._seq += 1
        return f"u{self._seq}"


def _make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):    # 静音
            pass

        def _json(self, code, payload=None):
            body = b"" if payload is None else json.dumps(payload).encode("utf-8")
            self.send_response(code)
            if body:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            return json.loads(raw.decode("utf-8")) if raw else {}

        def _token(self):
            token = self.headers.get("X-Emby-Token") or ""
            state.tokens_seen.append(token)
            return token

        def do_GET(self):
            state.paths.append(("GET", self.path))
            self._token()
            url = urlparse(self.path)
            if url.path == "/Users":
                return self._json(200, [
                    {"Id": u["Id"], "Name": u["Name"], "Policy": dict(u["Policy"])}
                    for u in state.users.values()
                ])
            for user in state.users.values():
                if url.path == f"/Users/{user['Id']}":
                    return self._json(200, {"Id": user["Id"], "Name": user["Name"],
                                            "Policy": dict(user["Policy"])})
            return self._json(404, {"Message": "not found"})

        def do_POST(self):
            state.paths.append(("POST", self.path))
            self._token()
            url = urlparse(self.path)
            body = self._body()

            if url.path == "/Users/New":
                user_id = state.new_id()
                user = {"Id": user_id, "Name": body.get("Name", ""),
                        "Policy": {"EnableAllFolders": True, "IsAdministrator": False}}
                state.users[user_id] = user
                return self._json(200, {"Id": user_id, "Name": user["Name"],
                                        "Policy": dict(user["Policy"])})

            if url.path.startswith("/Users/") and url.path.endswith("/Policy"):
                user_id = url.path.split("/")[2]
                if user_id not in state.users:
                    return self._json(404, {"Message": "no user"})
                state.users[user_id]["Policy"] = dict(body)
                return self._json(204, None)

            if url.path.startswith("/Users/") and url.path.endswith("/Password"):
                user_id = url.path.split("/")[2]
                if user_id not in state.users:
                    return self._json(404, {"Message": "no user"})
                state.passwords[user_id] = body.get("NewPw") or ""
                return self._json(204, None)

            if url.path == "/Users/AuthenticateByName":
                name = body.get("Username")
                password = body.get("Pw")
                for user_id, user in state.users.items():
                    if user["Name"] == name and state.passwords.get(user_id) == password:
                        return self._json(200, {"AccessToken": "tok", "User": {"Id": user_id}})
                return self._json(401, {"Message": "Invalid user or password"})

            return self._json(404, {"Message": "not found"})

        def do_DELETE(self):
            state.paths.append(("DELETE", self.path))
            self._token()
            user_id = urlparse(self.path).path.split("/")[-1]
            if user_id in state.users:
                state.users.pop(user_id)
                return self._json(204, None)
            return self._json(404, {"Message": "no user"})

    return Handler


def _server():
    state = _State()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, state, f"http://127.0.0.1:{httpd.server_address[1]}"


def test_client_round_trip_against_fake_emby():
    httpd, state, url = _server()
    try:
        client = _EmbyClient(url, "admin-key")
        created = client.create_user("张三")
        user_id = created["Id"]
        assert created["Name"] == "张三"

        client.update_policy(user_id, {"IsAdministrator": False, "EnableAllFolders": True})
        client.set_password(user_id, "pw-123")

        assert [u["Name"] for u in client.users()] == ["张三"]
        assert client.find_user("张三")["Id"] == user_id
        assert client.find_user(user_id)["Name"] == "张三"
        assert client.find_user("不存在") is None

        # 正确密码能过，错误密码必须 401（轮换判据全靠这个）
        assert client.authenticate("张三", "pw-123")["AccessToken"] == "tok"
        try:
            client.authenticate("张三", "wrong")
        except _EmbyError as error:
            assert error.status == 401
        else:                                            # pragma: no cover
            raise AssertionError("错误密码居然登录成功了")

        client.delete_user(user_id)
        assert client.users() == []
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_authenticate_never_sends_admin_token():
    """试登录带上管理员 token = 用管理员身份登录，密码错了也会成功 → 轮换永远误判。"""
    httpd, state, url = _server()
    try:
        client = _EmbyClient(url, "admin-key")
        client.create_user("张三")
        state.tokens_seen.clear()
        try:
            client.authenticate("张三", "definitely-wrong")
        except _EmbyError:
            pass
        assert state.tokens_seen == [""]                  # 这一次请求没带 X-Emby-Token

        state.tokens_seen.clear()
        client.users()
        assert state.tokens_seen == ["admin-key"]         # 管理接口照常带
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_network_error_maps_to_status_zero():
    client = _EmbyClient("http://127.0.0.1:1", "admin-key", timeout=1.0)
    try:
        client.users()
    except _EmbyError as error:
        assert error.status == 0
        assert "连不上 Emby" in str(error)
    else:                                                 # pragma: no cover
        raise AssertionError("连不上还当成功")


def test_missing_apikey_is_reported_early():
    client = _EmbyClient("http://127.0.0.1:1", "")
    try:
        client.users()
    except _EmbyError as error:
        assert "API Key" in str(error)
    else:                                                 # pragma: no cover
        raise AssertionError("没 Key 还发请求")


def test_login_url_normalizes_scheme():
    signup_cls = MS.EmbySignup
    plugin = base._plugin()
    plugin.emby_signup().stop()
    signup = signup_cls(plugin)
    signup._host_emby = lambda refresh=False: {"url": "emby.example:8096",
                                              "api_key": "k", "play_host": None}
    assert signup.login_url() == "http://emby.example:8096"
    signup._host_emby = lambda refresh=False: {}
    assert signup.login_url() == ""   # 宿主没给地址就返回空，不兜到任何固定站点
