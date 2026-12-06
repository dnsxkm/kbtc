"""KBTC 서버(폰 앱과 같은 곳) 연결. 맥 앱은 여기로 상태를 보고 설정·시작·중지를 보낸다.

매매 자체는 서버가 24시간 한다. 맥 앱은 폰 앱과 같은 화면 역할만 한다.
로그인 세션(쿠키)만 ~/.kbtc_session 에 저장한다. API 키는 이 PC에 저장하지 않는다.
여러 계정: 지금 계정(kbtc_s) + 이 PC에 연결된 계정 목록(kbtc_all) 두 쿠키를 같이 저장 (폰 앱과 같은 방식).
"""
import json
import os
import urllib.error
import urllib.request

SERVER_URL = os.getenv("KBTC_SERVER", "https://kbtc-bot-production.up.railway.app")
SESSION_FILE = os.path.expanduser("~/.kbtc_session")


class ServerError(Exception):
    pass


class LoginRequired(ServerError):
    pass


class Server:
    def __init__(self, url=SERVER_URL):
        self.url = url.rstrip("/")
        self.token, self.all = None, ""
        try:
            with open(SESSION_FILE) as f:
                raw = f.read().strip()
            if raw.startswith("{"):
                j = json.loads(raw)
                self.token, self.all = j.get("s") or None, j.get("all", "")
            else:  # 예전 형식 (토큰 한 줄)
                self.token = raw or None
        except (OSError, ValueError):
            pass

    def _write(self):
        try:
            if self.token or self.all:
                fd = os.open(SESSION_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump({"s": self.token or "", "all": self.all}, f)
            elif os.path.exists(SESSION_FILE):
                os.remove(SESSION_FILE)
        except OSError:
            pass

    def _save(self, token):
        self.token = token
        self._write()

    def _call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json", "User-Agent": "KBTC-desktop"}
        cookies = [f"kbtc_s={self.token}"] if self.token else []
        if self.all:
            cookies.append(f"kbtc_all={self.all}")
        if cookies:
            headers["Cookie"] = "; ".join(cookies)
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                got = {}
                for c in r.headers.get_all("Set-Cookie") or []:
                    k, _, v = c.split(";")[0].partition("=")
                    got[k.strip()] = v.strip()
                if got:
                    self.token = got.get("kbtc_s", self.token or "") or None
                    self.all = got.get("kbtc_all", self.all)
                    self._write()
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error") or str(e)
            except Exception:
                msg = str(e)
            if e.code == 401:
                self._save(None)
                raise LoginRequired("서버 로그인이 필요해요. API 키로 다시 연결해 주세요.") from e
            raise ServerError(msg) from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise ServerError(f"서버 연결 실패 · {getattr(e, 'reason', e)}") from e

    @property
    def logged_in(self):
        return bool(self.token)

    def connect(self, key, secret, mode="demo", agree=False, exchange="binance", passphrase=""):
        return self._call("POST", "/api/connect", {"exchange": exchange, "mode": mode, "agree": agree,
                                                   "key": key, "secret": secret, "passphrase": passphrase})

    def accounts(self):
        """이 PC에 연결된 계정: [{uid, label('OKX' / 'OKX (DEMO)'), mode, key_hint, active, paused}]"""
        return self._call("GET", "/api/accounts")["accounts"]

    def switch(self, uid):
        return self._call("POST", "/api/switch", {"uid": uid})

    def state(self):
        return self._call("GET", "/api/state")

    def settings(self, **kw):
        return self._call("POST", "/api/settings", {k: v for k, v in kw.items() if v is not None})

    def pause(self, paused):
        return self._call("POST", "/api/pause", {"paused": bool(paused)})

    def logout(self):
        """지금 계정만 로그아웃. 이 PC에 다른 계정이 있으면 그 계정으로 넘어가고 True."""
        try:
            r = self._call("POST", "/api/logout", {})
            return bool(r.get("next"))
        except Exception:
            self._save(None)
            raise
