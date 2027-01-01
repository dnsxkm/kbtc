"""KBTC 폰용 창구: 모바일 웹 앱(여러 사용자) + 서버 주인용 텔레그램 명령.

웹 (각자 자기 바이낸스/OKX/Gate API 키로 접속 · Demo 또는 실계좌)
  GET  /                 앱 화면 (홈 화면에 추가하면 앱처럼 사용)
  POST /api/connect      {"exchange": "binance|okx|gate", "mode": "demo|live", "agree": true(실계좌),
                          "key": "...", "secret": "...", "passphrase": "(OKX)"}  → 키 확인 후 세션 쿠키
  GET  /api/state        시세·내 포지션·내 계좌·브리핑·설정·활동 기록
  GET  /api/ip           거래소 키 Trusted IP 에 넣을 서버 고정 IP (환경변수 STATIC_IP) + 실제로 나가는 IP 확인
  POST /api/settings     {"weight": 30, "leverage": 10, "persona": "에겐"}
  POST /api/pause        {"paused": true|false}  (false = 퀀트 트레이딩 시작)
  GET  /api/accounts     이 기기에 연결된 계정 목록 (계정 이동용)
  POST /api/switch       {"uid": "..."}  이 기기에서 보는 계정 바꾸기 (다른 계정 매매는 계속)
  POST /api/logout       이 기기에서 지금 계정 로그아웃 (서버의 매매는 계속)
  POST /api/tg_link      텔레그램 연결용 1회 링크 (10분) → {"url": "https://t.me/<봇>?start=<코드>"}
  POST /api/tg_unlink    이 계정의 텔레그램 알림 끊기
  POST /api/disconnect   서버에서 내 API 키·기록 삭제 (매매 중지)
텔레그램 (서버 주인만): tgbot.py 참고
표준 라이브러리만 사용.
"""
from __future__ import annotations

import datetime
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from decimal import Decimal as D
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from statistics import mean

import kbtc_bot as bot
import trade
import users

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def bt_weight(w):
    """설정 비중 → 미리 계산한 백테스트 비중 (5% 단위, 5~100)."""
    try:
        w = float(w)
    except (TypeError, ValueError):
        w = 30
    return int(min(100, max(5, round(w / 5) * 5)))


def bt_path(w):
    return os.path.join(STATIC, "bt", f"w{bt_weight(w)}.json")


# ───────────────────────── 매매 내역 페이지 (/trades) 데이터 · 1시간 캐시 ─────────────────────────
_hist = {"at": 0.0, "body": None}
HIST_FROM = "2022-01-01"


def trade_history():
    """바이낸스 BTCUSDT 선물 확정 일봉으로 2022-01-01부터 50일선 규칙 매매를 재생한다."""
    if _hist["body"] and time.time() - _hist["at"] < 3600:
        return _hist["body"]
    try:
        rows, start = [], 1630454400000   # 2021-09-01 (50일선 계산용 여유)
        while True:
            u = f"https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=1d&limit=1500&startTime={start}"
            b = json.loads(urllib.request.urlopen(u, timeout=15).read())
            rows += b
            if len(b) < 1500:
                break
            start = b[-1][0] + 1
        now = time.time() * 1000
        rows = [r for r in rows if r[6] < now]   # 마감된 봉만
        fund, fs = {}, 1640908800000   # 2021-12-31부터 실제 펀딩비 (8시간마다) → 날짜(UTC)별 합
        while True:
            u = f"https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&limit=1000&startTime={fs}"
            b = json.loads(urllib.request.urlopen(u, timeout=15).read())
            for f in b:
                k = time.strftime("%Y-%m-%d", time.gmtime(f["fundingTime"] / 1000))
                fund[k] = fund.get(k, 0.0) + float(f["fundingRate"])
            if len(b) < 1000:
                break
            fs = b[-1]["fundingTime"] + 1
        day = lambda ms: time.strftime("%Y-%m-%d", time.gmtime(ms / 1000))
        dt = lambda s: datetime.date.fromisoformat(s)
        nxt = lambda s: (dt(s) + datetime.timedelta(days=1)).isoformat()   # 신호 봉 다음 날 09:00(KST)에 체결
        closes = [float(r[4]) for r in rows]
        first = (dt(HIST_FROM) - datetime.timedelta(days=1)).isoformat()   # 2022-01-01 09:00 첫 판단 = 전날 봉
        candles, trades, pos = [], [], 0
        for i, r in enumerate(rows):
            d, c = day(r[0]), closes[i]
            if i < 49 or d < first:
                continue
            sma = mean(closes[i - 49:i + 1])
            candles.append({"date": d, "high": float(r[2]), "low": float(r[3]), "close": c, "sma50": round(sma, 1),
                            "funding": round(fund.get(d, 0.0), 8)})
            sig = 1 if c > sma else -1 if c < sma else pos
            if sig != pos:
                if trades:
                    t = trades[-1]
                    t.update(exit_date=nxt(d), exit=c, ret=round((c / t["entry"] - 1) * 100 * t["side"], 2))
                trades.append({"no": len(trades) + 1, "side": sig, "entry_date": nxt(d), "entry": c})
                pos = sig
        last = candles[-1]
        for t in trades:
            open_ = "exit" not in t
            if open_:
                t.update(exit_date=None, exit=None, ret=round((last["close"] / t["entry"] - 1) * 100 * t["side"], 2))
            t["result"] = "보유 중" if open_ else "익절" if t["ret"] > 0 else "손절"
            end = t["exit_date"] or nxt(last["date"])
            t["days"] = (dt(end) - dt(t["entry_date"])).days
            t["side"] = "롱" if t["side"] > 0 else "숏"
        body = json.dumps({"updated": last["date"], "candles": candles, "trades": trades}, ensure_ascii=False).encode()
        _hist.update(at=time.time(), body=body)
        return body
    except Exception as e:
        bot.log(f"매매 내역 계산 실패 · {e}")
        return _hist["body"]
CACHE: dict = {}


# ───────────────────────── 공용 시세 (10초) ─────────────────────────
def collect(ex, symbol):
    slow_at = 0.0
    while True:
        try:
            g = lambda path, p=None: ex.req("GET", path, p)
            btc = g("/fapi/v1/ticker/24hr", {"symbol": symbol})
            eth = g("/fapi/v1/ticker/24hr", {"symbol": "ETHUSDT"})
            prem = g("/fapi/v1/premiumIndex", {"symbol": symbol})
            c = dict(btc=float(btc["lastPrice"]), btc_chg=float(btc["priceChangePercent"]),
                     eth=float(eth["lastPrice"]), eth_chg=float(eth["priceChangePercent"]),
                     mark=float(prem["markPrice"]), funding=float(prem["lastFundingRate"]))
            if time.time() - slow_at > 60:
                now = ex.sync()
                daily = [b for b in g("/fapi/v1/klines", {"symbol": symbol, "interval": "1d", "limit": 100}) if b[6] < now]
                CACHE["daily"] = [float(b[4]) for b in daily]
                CACHE["close_time"] = daily[-1][6]
                CACHE["eth_1h"] = [float(b[4]) for b in g("/fapi/v1/klines", {"symbol": "ETHUSDT", "interval": "1h", "limit": 48})]
                CACHE["ndx"] = nasdaq() or CACHE.get("ndx")
                slow_at = time.time()
            CACHE.update(c, at=time.time(), err=None)
        except Exception as e:
            CACHE["err"] = str(e)
        time.sleep(10)


def nasdaq():
    try:
        req = urllib.request.Request("https://query1.finance.yahoo.com/v8/finance/chart/%5EIXIC?range=1d&interval=5m",
                                     headers={"User-Agent": "Mozilla/5.0"})
        res = json.loads(urllib.request.urlopen(req, timeout=10).read())["chart"]["result"][0]
        m = res["meta"]; price = m["regularMarketPrice"]; prev = m.get("chartPreviousClose") or m.get("previousClose")
        return dict(price=price, chg=(price / prev - 1) * 100 if prev else None,
                    closes=[x for x in res["indicators"]["quote"][0]["close"] if x],
                    live=time.time() - m.get("regularMarketTime", 0) < 900)
    except Exception:
        return None


# ───────────────────────── 서버 고정 IP (거래소 Trusted IP 용) ─────────────────────────
_egress = {"ip": None, "at": 0.0}


def server_ip():
    """STATIC_IP = Railway 고정 IP. 실제로 나가는 IP(10분 캐시)와 같은지도 같이 알려준다."""
    if time.time() - _egress["at"] > 600:
        try:
            _egress["ip"] = urllib.request.urlopen("https://api.ipify.org", timeout=8).read().decode().strip()
        except Exception:
            _egress["ip"] = None
        _egress["at"] = time.time()
    ips = os.getenv("STATIC_IP", "").replace(",", " ").split()   # Railway 고가용성이라 여러 개일 수 있음
    return dict(ip=" ".join(ips), ips=ips, egress=_egress["ip"], ok=_egress["ip"] in ips)


# ───────────────────────── 내 계좌 (사용자별 8초 캐시) ─────────────────────────
def account_of(ctx):
    if ctx.acct_cache and time.time() - ctx.acct_at < 8:
        return ctx.acct_cache
    pos = ctx.ex.pos_info()
    acct = ctx.ex.account()
    ctx.acct_cache = dict(
        pos=dict(amt=float(pos["positionAmt"]), entry=float(pos["entryPrice"]), mark=float(pos["markPrice"]),
                 upnl=float(pos["unRealizedProfit"]), liq=float(pos["liquidationPrice"]), lev=int(pos["leverage"]),
                 mode="Cross" if pos["marginType"].lower().startswith("cross") else "Isolated",
                 notional=abs(float(pos["notional"]))),
        acct=dict(equity=float(acct["totalMarginBalance"]), wallet=float(acct["totalWalletBalance"]),
                  upnl=float(acct["totalUnrealizedProfit"]), avail=float(acct["availableBalance"]),
                  used=float(acct["totalInitialMargin"]), maint=float(acct["totalMaintMargin"])))
    ctx.acct_at = time.time()
    return ctx.acct_cache


# ───────────────────────── 브리핑 문구 (에겐/테토) ─────────────────────────
def briefing(ctx, amt):
    cfg, st = ctx.cfg, ctx.st
    cl = CACHE.get("daily") or []
    if len(cl) < 50:
        return dict(kind="wait", title="데이터 받는 중…", lines=[])
    last, sma = cl[-1], mean(cl[-50:])
    gap = (last / sma - 1) * 100
    sig = 1 if last > sma else -1
    name = {1: "롱", -1: "숏"}
    teto = cfg["persona"] == "테토"
    e = st.get("last_entry")
    if e and time.time() - e["at"] < 1800:
        up = e["target"] > 0; side = name[e["target"]]
        size = f"{e['weight']:g}% x {e['lev']}배 = {e['notional']:,.0f} USDT ({e['size']} BTC)"
        if teto:
            return dict(kind="long" if up else "short", title=f"{side} 진입. 간다.",
                        lines=[f"{e['date']} 종가 {e['last']:,.0f}, 50일선 대비 {e['gap']:+.1f}%",
                               f"{'상승' if up else '하락'} 추세 확정. 망설임 없다" + (" (기존 포지션 정리 완료)" if e["flipped"] else ""),
                               size + " 박았다"], signal=sig, gap=gap)
        return dict(kind="long" if up else "short", title=f"{side} 들어갔어요! ♪",
                    lines=[f"{e['date']} 종가 {e['last']:,.0f}가 50일선보다 {abs(e['gap']):.1f}% {'위' if up else '아래'}예요",
                           f"{'올라가는' if up else '내려가는'} 추세라고 판단했어요" + (" (기존 건 정리했어요)" if e["flipped"] else ""),
                           size], signal=sig, gap=gap)
    hold = (amt > 0) - (amt < 0)
    left = max(0, (CACHE.get("close_time", 0) + 86_400_000 - time.time() * 1000) / 1000)
    when = f"{int(left // 3600)}시간 {int(left % 3600 // 60)}분"
    state = ("off" if st.get("paused") and not st.get("started") and not ctx.owner else
             "paused" if st.get("paused") else "hold" if hold == sig else "wait9")
    contra = (CACHE.get("btc", last) > sma) != (sig > 0)
    if teto:
        side, where = name[sig], "위" if sig > 0 else "아래"
        title = f"추세는 {side}."
        lines = [f"일봉 종가 기준 50SMA {abs(gap):.1f}% {where}임."]
        lines += {"off": ["아직 대기 중. 포지션 없음.", "[퀀트 트레이딩 시작] 누르면 바로 간다."],
                  "paused": ["일시정지 상태. 시작 누르기 전엔 안 움직인다.", "신호만 차분히 지켜보겠음."],
                  "hold": [f"여전히 {side} 우세. 현재로선 추가 진입은 없다.", "차분히 지켜보겠음."],
                  "wait9": [f"{side} 우세. 9시 종가 확정되면 들어간다.", "그 전엔 안 움직인다."]}[state]
        if contra:
            lines.append("장중엔 반대쪽이지만 종가 아니면 무시한다.")
        lines.append(f"다음 판단 {when} 뒤.")
    else:
        side, where = name[sig], "위" if sig > 0 else "아래"
        title = f"추세는 {side}이에요 ♡"
        lines = [f"일봉 종가 기준 50SMA보다 {abs(gap):.1f}% {where}예요"]
        lines += {"off": ["아직 출근 전이라 포지션이 없어요 ☕︎", "[퀀트 트레이딩 시작] 눌러주시면 바로 일할게요!"],
                  "paused": ["잠깐 쉬는 중이에요 ☕︎ 시작 누르기 전엔 안 움직여요", "신호만 차분히 지켜볼게요"],
                  "hold": [f"여전히 {side} 쪽이 우세해요. 지금은 더 들어가진 않을게요", "차분히 지켜볼게요 ☾"],
                  "wait9": [f"{side} 쪽이 우세해요. 9시 종가 확정되면 들어갈게요", "그 전엔 안 움직일게요"]}[state]
        if contra:
            lines.append("지금 가격은 반대쪽인데… 종가가 아니라 무시할게요")
        lines.append(f"다음 판단까지 {when} 남았어요")
    return dict(kind="wait", title=title, lines=lines, signal=sig, gap=gap)


def snapshot(ctx):
    try:
        mine, err = account_of(ctx), None
    except Exception as e:
        mine, err = {}, str(e)
    st = ctx.st
    return dict(CACHE, **mine, acct_err=err, briefing=briefing(ctx, mine.get("pos", {}).get("amt", 0)),
                paused=bool(st.get("paused")), owner=ctx.owner, key_hint=ctx.cfg["key"][:6] + "…" + ctx.cfg["key"][-4:],
                exchange=ctx.cfg.get("exchange", "binance"), exchange_name=ctx.ex.NAME,
                account_name=users.mode_name(ctx.cfg.get("exchange", "binance"), ctx.cfg["mode"]),
                tg=dict(linked=bool(ctx.tg.token and ctx.tg.chat), available=bool(os.getenv("TELEGRAM_BOT_TOKEN"))),
                events=list(reversed(st.get("events", [])[-20:])),
                settings=dict(weight=float(ctx.cfg["weight"]), leverage=ctx.cfg["leverage"], persona=ctx.cfg["persona"],
                              mode=ctx.cfg["mode"], symbol=ctx.cfg["symbol"], max_lev=bot.MAX_LEV,
                              tp_pct=ctx.cfg.get("tp_pct", 0), sl_pct=ctx.cfg.get("sl_pct", 0)),
                tpsl=trade.current_tpsl(ctx), realized=trade._cache.get((ctx.uid, "realized"), (0, None))[1], now=time.time())


# ───────────────────────── 설정 변경 (웹·텔레그램 공용) ─────────────────────────
def change(ctx, weight=None, leverage=None, persona=None, via="앱"):
    cfg, st = ctx.cfg, ctx.st
    o = st.setdefault("overrides", {})
    msgs = []
    if weight is not None:
        w = D(str(weight))
        if not 0 < w <= 100:
            raise ValueError("비중은 0 초과 100 이하")
        cfg["weight"] = w; o["weight"] = float(w); msgs.append(f"비중 {w}%")
    if leverage is not None:
        lev = int(leverage)
        if not 1 <= lev <= bot.MAX_LEV:
            raise ValueError(f"배율은 1~{bot.MAX_LEV}배까지만 가능해요")
        lev = ctx.ex.set_leverage(lev)  # 즉시 거래소에도 적용
        cfg["leverage"] = lev; o["leverage"] = lev; msgs.append(f"배율 {lev}x")
    if persona is not None:
        if persona not in ("에겐", "테토"):
            raise ValueError("말투는 에겐/테토")
        cfg["persona"] = persona; o["persona"] = persona; msgs.append(f"말투 {persona}")
    if msgs:
        ctx.tg.send(f"[KBTC] 설정 변경({via}) · " + " · ".join(msgs))
        ctx.acct_at = 0
        bot.save_state(st)


def pause(ctx, paused, via="앱"):
    st = ctx.st
    st["paused"] = bool(paused)
    if not paused:
        if not st.get("last_day") and CACHE.get("close_time"):
            st["last_day"] = CACHE["close_time"]  # 시작은 다음 09:00 일봉 마감부터 (앱과 동일)
        st["started"] = True
    ctx.tg.send(f"[KBTC] {'중지' if paused else '퀀트 트레이딩 시작'}({via}) · " +
                ("새 매매를 멈춥니다. 열린 포지션은 그대로예요." if paused else "매일 09:00 일봉 마감 직후 판단해서 매매합니다."))
    bot.save_state(st)


# ───────────────────────── 계정 이동 (한 기기에 여러 계정) ─────────────────────────
COOKIE = "Max-Age=7776000; Path=/; HttpOnly; Secure; SameSite=Strict"


def account_label(ctx):
    """계정 이동 목록 이름: 실계좌 = 'OKX', 모의 = 'OKX (DEMO)'"""
    return users.label(ctx.cfg)


def account_row(ctx, active):
    return dict(uid=ctx.uid, label=account_label(ctx), exchange=ctx.cfg.get("exchange", "binance"), mode=ctx.cfg["mode"],
                key_hint=ctx.cfg["key"][:6] + "…" + ctx.cfg["key"][-4:], owner=ctx.owner, active=active,
                paused=bool(ctx.st.get("paused")))


# ───────────────────────── 웹 서버 ─────────────────────────
def make_handler(store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def cookies(self):
            out = {}
            for p in self.headers.get("Cookie", "").split(";"):
                k, _, v = p.strip().partition("=")
                out[k] = v
            return out

        def me(self):
            uid = users.verify(self.cookies().get("kbtc_s", ""))
            return store.get(uid) if uid else None

        def known(self):
            """이 기기에 연결된 계정 uid 목록 (지금 계정 + kbtc_all 쿠키). 서버에 없는 계정은 뺀다."""
            c = self.cookies()
            uids = [users.verify(t) for t in c.get("kbtc_all", "").split(":") + [c.get("kbtc_s", "")]]
            out = []
            for u in uids:
                if u and u not in out and store.get(u):
                    out.append(u)
            return out

        def session(self, active, uids):
            """active 계정으로 바꾸고 기기 계정 목록 저장. active 가 없으면 로그아웃."""
            uids = [u for u in dict.fromkeys(uids + ([active] if active else [])) if u]
            return [("Set-Cookie", f"kbtc_s={users.sign(active)}; {COOKIE}" if active else
                     "kbtc_s=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Strict"),
                    ("Set-Cookie", f"kbtc_all={':'.join(users.sign(u) for u in uids)}; {COOKIE}" if uids else
                     "kbtc_all=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Strict")]

        def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False)
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or []):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/api/state":
                ctx = self.me()
                return self.send(200, snapshot(ctx)) if ctx else self.send(401, {"error": "login"})
            if path == "/api/history":
                ctx = self.me()
                if not ctx:
                    return self.send(401, {"error": "login"})
                kind = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("kind", ["orders"])[0]
                fn = {"orders": trade.orders, "positions": trade.positions, "holding": trade.holding, "calendar": trade.calendar, "equity": trade.equity,
                      "realized": trade.realized_now, "funding": trade.funding, "snaps": trade.snaps}.get(kind)
                if not fn:
                    return self.send(404, {"error": "kind"})
                try:
                    return self.send(200, {"kind": kind, "data": fn(ctx)})
                except Exception as e:
                    return self.send(400, {"error": str(e)})
            if path == "/api/accounts":
                ctx = self.me()
                if not ctx:
                    return self.send(401, {"error": "login"})
                return self.send(200, {"accounts": [account_row(store.get(u), u == ctx.uid) for u in self.known()]})
            if path == "/backtest.json":   # ?w=비중 → 그 비중 백테스트 (없으면 30%)
                w = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("w", ["30"])[0]
                p = bt_path(w)
                if not os.path.exists(p):
                    p = os.path.join(STATIC, "backtest_btc_w30.json")
                with open(p, "rb") as f:
                    return self.send(200, f.read(), "application/json; charset=utf-8")
            if path == "/trades.json":   # 매매 내역 페이지 데이터 (로그인 불필요, 공개 시세만)
                body = trade_history()
                return self.send(200, body, "application/json; charset=utf-8") if body else self.send(503, {"error": "잠시 후 다시"})
            if path == "/api/ip":
                return self.send(200, server_ip())
            if path == "/healthz":
                return self.send(200, {"ok": True, "users": len(store.all())})
            files = {"/": ("index.html", "text/html; charset=utf-8"), "/manifest.json": ("manifest.json", "application/manifest+json"),
                     "/logo.png": ("logo.png", "image/png"), "/logo-light.png": ("logo-light.png", "image/png"), "/icon.png": ("icon.png", "image/png"),
                     "/backtest.json": ("backtest_btc_w30.json", "application/json; charset=utf-8"), "/backtest.png": ("backtest.png", "image/png"),
                     "/trades": ("trades.html", "text/html; charset=utf-8"), "/backtest": ("trades.html", "text/html; charset=utf-8"), "/og.png": ("og.png", "image/png")}
            files.update({f"/card-{k}.jpg": (f"card-{k}.jpg", "image/jpeg") for k in ("gate", "palace", "seoul")})
            if path in files:
                name, ctype = files[path]
                with open(os.path.join(STATIC, name), "rb") as f:
                    return self.send(200, f.read(), ctype)
            self.send(404, {"error": "not found"})

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            n = int(self.headers.get("Content-Length") or 0)
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self.send(400, {"error": "bad json"})
            if path == "/api/connect":
                try:
                    ctx = store.connect(str(data.get("key", "")), str(data.get("secret", "")),
                                        str(data.get("exchange") or "binance").lower(), str(data.get("passphrase", "")),
                                        str(data.get("mode") or "demo").lower(), data.get("agree") is True)
                except Exception as e:
                    bot.log(f"연결 실패 · {data.get('exchange')}/{data.get('mode')} · {e}")   # 키는 남기지 않음
                    time.sleep(1)
                    return self.send(400, {"error": str(e)})
                if not (ctx.tg.token and ctx.tg.chat):   # 이 기기의 다른 계정이 텔레그램에 연결돼 있으면 새 계정도 같은 채팅으로
                    chat = next((store.get(u).tg.chat for u in self.known() if u != ctx.uid and store.get(u).tg.chat), "")
                    if chat:
                        store.link_tg(ctx, chat)
                        ctx.tg.send("[KBTC] 텔레그램 자동 연결 · 이 계정 알림도 여기로 와요")
                return self.send(200, snapshot(ctx), extra=self.session(ctx.uid, self.known()))
            ctx = self.me()
            if not ctx:
                return self.send(401, {"error": "login"})
            if path == "/api/switch":
                uid = str(data.get("uid", ""))
                if uid not in self.known():
                    return self.send(400, {"error": "이 기기에 연결된 계정이 아니에요."})
                return self.send(200, snapshot(store.get(uid)), extra=self.session(uid, self.known()))
            rest = [u for u in self.known() if u != ctx.uid]
            after = {"ok": True, "next": rest[0] if rest else None}
            try:
                if path == "/api/settings":
                    change(ctx, data.get("weight"), data.get("leverage"), data.get("persona"))
                elif path == "/api/pause":
                    pause(ctx, data.get("paused"))
                elif path == "/api/close":
                    r = trade.close_position(ctx, data.get("ratio", 1))
                    ctx.acct_at = 0
                    ctx.tg.send(f"[KBTC] 수동 {'Close all' if r['all'] else 'Close'}(앱) · {r['side']} {r['qty']} BTC @ {r['price']:,.1f}")
                    if data.get("pause"):
                        pause(ctx, True)
                elif path == "/api/tpsl" and ("tp_price" in data or "sl_price" in data):
                    placed = trade.set_tpsl_price(ctx, data.get("tp_price"), data.get("sl_price"), data.get("auto", True), data.get("ratio", 1))
                    bot.save_state(ctx.st)
                    ctx.tg.send("[KBTC] TP/SL 설정(앱) · " + (" · ".join(f"{'TP' if k.startswith('TAKE') else 'SL'} {p:,.1f}" for k, p in placed) or "해제"))
                elif path == "/api/tpsl":
                    placed = trade.set_tpsl(ctx, data.get("tp"), data.get("sl"))
                    bot.save_state(ctx.st)
                    ctx.tg.send("[KBTC] TP/SL 저장(앱) · " + (f"익절 {ctx.cfg['tp_pct']:g}% / 손절 {ctx.cfg['sl_pct']:g}%"
                                + ("".join(f" · {'익절' if k.startswith('TAKE') else '손절'} {p:,.1f}" for k, p in placed))))
                elif path == "/api/tg_link":
                    import tgbot
                    mine = [store.get(u) for u in self.known()] or [ctx]   # 이 기기의 계정 전부
                    return self.send(200, {"url": tgbot.make_link([c for c in mine if c])})
                elif path == "/api/tg_unlink":
                    store.unlink_tg(ctx)
                elif path == "/api/logout":
                    return self.send(200, after, extra=self.session(after["next"], rest))
                elif path == "/api/disconnect":
                    store.remove(ctx.uid)
                    return self.send(200, after, extra=self.session(after["next"], rest))
                else:
                    return self.send(404, {"error": "not found"})
            except Exception as e:
                return self.send(400, {"error": str(e)})
            self.send(200, snapshot(ctx))

    return H


def start(store):
    owner = store.get(store.owner_uid)
    threading.Thread(target=collect, args=(bot.Futures(owner.cfg), owner.cfg["symbol"]), daemon=True).start()
    import tgbot
    threading.Thread(target=tgbot.loop, args=(store,), daemon=True).start()
    port = int(os.getenv("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), make_handler(store))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    bot.log(f"앱 서버 대기 중 · 포트 {port} · 사용자 {len(store.all())}명")
