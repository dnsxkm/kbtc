"""KBTC 텔레그램 봇 (서버 주인 + 앱에서 텔레그램 연결한 사용자).

- 사용자는 앱 → API → [텔레그램 연결] 로 받은 1회용 링크(t.me/<봇>?start=<코드>, 10분)를 눌러 계정을 이 채팅에 묶는다
- 한 채팅에 계정 여러 개 가능 (예: OKX 실계좌 + OKX DEMO). 명령은 '지금 계정'에 적용, /accounts 로 바꾼다
- 모든 답장·알림 머리에 '🔴 LIVE · OKX' / '🧪 DEMO · OKX' 를 붙여 어느 계정인지 구별

- 시작 시 명령 메뉴·소개 문구를 텔레그램에 등록 (/ 누르면 메뉴가 뜸)
- /start, /help: 사용법 안내 + 버튼 패널
- 버튼(인라인 키보드)으로 상태·신호·포지션·설정·중지/시작·백테스트
- 명령: /status /signal /position /settings /pause /resume /weight 20 /lev 5 /persona 테토 /backtest /app /users
- 포지션 화면의 [🎯 TP/SL] [✖️ Close]: TP·SL 을 각각 수량 비율로 걸기, 비율 골라 시장가 청산(한 번 더 확인)
- /brief: 포지션 브리핑 일정 (몇 시간마다 or 정해진 시각). state.json overrides.brief 에 저장
TELEGRAM_CHAT_ID 가 비어 있으면 /start 보낸 채팅의 ID 를 알려준다. 연결 안 된 채팅에는 연결 방법만 안내.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import secrets

import kbtc_bot as bot
import trade
import users
import web

# 앱 주소: APP_URL 변수 > Railway 공개 도메인 자동 감지 > 없음
APP_URL = os.getenv("APP_URL") or ("https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"] if os.getenv("RAILWAY_PUBLIC_DOMAIN") else "")

COMMANDS = [
    ("status", "📊 지금 상황 한눈에"),
    ("signal", "📈 오늘 신호와 근거"),
    ("position", "💼 내 포지션·계좌"),
    ("settings", "⚙️ 비중·배율·말투 보기/변경"),
    ("tpsl", "🎯 TP/SL 설정 (익절·손절)"),
    ("close", "✖️ 포지션 청산 (Close)"),
    ("brief", "⏰ 포지션 브리핑 일정"),
    ("pause", "⏸ 퀀트 트레이딩 중지"),
    ("resume", "▶️ 퀀트 트레이딩 시작"),
    ("accounts", "🔀 계정 이동 (DEMO / LIVE)"),
    ("backtest", "📉 배율별 백테스트 요약"),
    ("app", "📱 앱(대시보드) 열기"),
    ("help", "❓ 사용법"),
]

DESCRIPTION = ("KBTC · Korea Bitcoin 퀀트 트레이딩 봇\n\n"
               "BTC 무기한 선물을 50일 이동평균 추세로 자동 매매하고, 진입·청산·매일 아침 브리핑을 알려줘요.\n\n"
               "아래 [시작]을 누르면 사용법이 나와요.")
SHORT = "BTC 50일선 추세 자동매매 · 진입/청산 알림 · 매일 09:00 브리핑"

HELP = """🇰🇷 KBTC 사용법

이 봇은 서버에서 24시간 돌아가는 자동매매를 알려주고 조종하는 리모컨이에요. 맥북을 꺼도 매매는 계속돼요.

🧠 전략 (Lv.1 50일 추세)
• 매일 09:00(한국) 일봉이 마감되면 한 번 판단해요.
• 종가가 50일 평균보다 위 → 롱, 아래 → 숏.
• 신호가 바뀔 때만 기존 포지션을 정리하고 반대로 들어가요.
• 진입 규모 = 사용 가능 USDT × 비중% × 배율

🔔 자동으로 오는 알림
• 진입·청산 체결 (가격·수량·근거)
• 매일 09:00 보유 브리핑 (신호·총자산)
• 설정 변경, 오류

⌨️ 명령어 (왼쪽 아래 / 메뉴에도 있어요)
/status  지금 상황 한눈에
/signal  오늘 신호와 근거
/position  포지션·계좌
/tpsl  TP/SL 설정 (/tp 45000, /sl 50000 으로 가격 직접 입력)
/close  포지션 청산 (비율 선택 → 확인)
/settings  비중·배율·말투
/brief  포지션 브리핑 일정 (/brief 4h, /brief 9 21, /brief off)
/pause · /resume  중지 · 시작
/weight 20  비중 20%로
/lev 5  배율 5배로
/persona 테토  말투 (에겐/테토)
/accounts  계정 이동 (계정이 여러 개일 때)
/unlink  지금 계정을 이 채팅에서 끊기
/backtest  배율별 백테스트
/app  앱 열기

🔀 계정이 여러 개면 모든 메시지 맨 위에 🔴 LIVE · OKX / 🧪 DEMO · OKX 처럼 어느 계정인지 나와요.
계정 추가: 앱 → API → [텔레그램 연결]

💡 추천: 비중 30%면 배율 3~5배. (10배 이상은 과거에 계좌가 -95% 넘게 빠졌어요)"""


def _api(token, method, payload=None, timeout=15):
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data,
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def _cb(ctx, data):
    return f"{data}|{ctx.uid}"   # 버튼이 어느 계정 것인지 (64바이트 이내)


def head(ctx):
    return users.tag(ctx.cfg)


def panel(ctx, many=False):
    paused = ctx.st.get("paused")
    c = lambda d: _cb(ctx, d)
    rows = [
        [{"text": "📊 상태", "callback_data": c("status")}, {"text": "📈 신호", "callback_data": c("signal")},
         {"text": "💼 포지션", "callback_data": c("position")}],
        [{"text": "▶️ 퀀트 트레이딩 시작" if paused else "⏸ 중지", "callback_data": c("resume" if paused else "pause")},
         {"text": "⚙️ 설정", "callback_data": c("settings")}, {"text": "⏰ 브리핑", "callback_data": c("brief")}],
        [{"text": "📉 백테스트", "callback_data": c("backtest")}] + ([{"text": "📱 앱 열기", "url": APP_URL}] if APP_URL else []),
    ]
    rows.insert(0, [{"text": f"🔀 계정 선택  ·  지금: {head(ctx)}", "callback_data": c("accounts")}])
    return {"inline_keyboard": rows}


def accounts_kb(accs, cur):
    return {"inline_keyboard": [[{"text": ("✅ " if a.uid == cur.uid else "") + head(a) + f"  ·  키 …{a.cfg['key'][-4:]}"
                                  + ("  ·  ⏸" if a.st.get("paused") else "  ·  ▶️"),
                                  "callback_data": f"use:{a.uid}"}] for a in accs]
                            + ([[{"text": "➕ 계정 추가 (앱에서)", "url": APP_URL}]] if APP_URL else [])}


def settings_kb(ctx):
    w, lev, p = float(ctx.cfg["weight"]), ctx.cfg["leverage"], ctx.cfg["persona"]
    mark = lambda ok, t: ("✅ " if ok else "") + t
    return {"inline_keyboard": [
        [{"text": mark(w == v, f"비중 {v:g}%"), "callback_data": _cb(ctx, f"w:{v:g}")} for v in (10, 20, 30, 50)],
        [{"text": mark(lev == v, f"{v}배"), "callback_data": _cb(ctx, f"l:{v}")} for v in (1, 3, 5, 10)],
        [{"text": mark(p == v, v), "callback_data": _cb(ctx, f"p:{v}")} for v in ("에겐", "테토")],
        [{"text": "← 메뉴", "callback_data": _cb(ctx, "menu")}],
    ]}


def _money(v):
    return f"{v:,.2f}"


def text_status(ctx):
    s = web.snapshot(ctx)
    b, p, a = s["briefing"], s.get("pos", {}), s.get("acct", {})
    amt = p.get("amt", 0)
    side = "🟢 롱" if amt > 0 else "🔴 숏" if amt < 0 else "⚪ 없음"
    sig = b.get("signal")
    lines = [f"📊 KBTC 상황  ({time.strftime('%m/%d %H:%M')})", "",
             f"💬 {b['title']}", *[f"   {x}" for x in b["lines"]], "",
             f"BTC  {s.get('btc', 0):,.1f}  ({s.get('btc_chg', 0):+.2f}%)",
             f"신호  {'롱' if sig == 1 else '숏' if sig == -1 else '—'}  (50일선 대비 {b.get('gap', 0):+.1f}%)",
             f"포지션  {side}" + (f" {abs(amt)} BTC  ·  미실현 {p.get('upnl', 0):+,.2f}" if amt else ""),
             f"총자산  {_money(a.get('equity', 0))} USDT",
             f"설정  비중 {ctx.cfg['weight']}% · {ctx.cfg['leverage']}배 · {ctx.cfg['persona']}",
             f"상태  {'⏸ 중지됨' if ctx.st.get('paused') else '▶️ 자동매매 중'}"]
    return "\n".join(lines)


def text_signal(ctx):
    cl = web.CACHE.get("daily") or []
    if len(cl) < 50:
        return "데이터를 받는 중이에요. 잠시 후 다시 눌러 주세요."
    last, sma = cl[-1], sum(cl[-50:]) / 50
    gap = (last / sma - 1) * 100
    sig = "롱 🟢" if last > sma else "숏 🔴"
    left = max(0, (web.CACHE.get("close_time", 0) + 86_400_000 - time.time() * 1000) / 1000)
    now = web.CACHE.get("btc", last)
    return (f"📈 오늘 신호: {sig}\n\n"
            f"• 어제 확정 종가  {last:,.1f}\n"
            f"• 50일 평균      {sma:,.1f}\n"
            f"• 차이            {gap:+.2f}%\n"
            f"• 지금 가격       {now:,.1f}  (50일선 대비 {(now / sma - 1) * 100:+.2f}%)\n\n"
            f"⏰ 다음 판단: 09:00 일봉 마감 ({int(left // 3600)}시간 {int(left % 3600 // 60)}분 뒤)\n"
            f"장중 가격은 무시하고, 종가로만 판단해요.")


def text_position(ctx):
    s = web.snapshot(ctx)
    p, a = s.get("pos", {}), s.get("acct", {})
    if s.get("acct_err"):
        return f"⚠️ 계좌 조회 실패: {s['acct_err']}"
    amt = p.get("amt", 0)
    out = ["💼 포지션 · 계좌", ""]
    if amt:
        margin = abs(amt) * p["entry"] / p["lev"] if p["lev"] else 0
        roe = p["upnl"] / margin * 100 if margin else 0
        out += [f"{'🟢 Long' if amt > 0 else '🔴 Short'}  {abs(amt)} BTC  ·  {p['mode']} {p['lev']}x",
                f"진입가  {p['entry']:,.1f}",
                f"시장가  {p['mark']:,.1f}",
                f"청산가  {p['liq']:,.1f}" if p.get("liq") else "청산가  —",
                f"미실현  {p['upnl']:+,.2f} USDT ({roe:+.2f}%)",
                f"TP/SL   {_px(s.get('tpsl', {}).get('tp'))} / {_px(s.get('tpsl', {}).get('sl'))}", ""]
    else:
        out += ["포지션 없음", ""]
    out += [f"총자산      {_money(a.get('equity', 0))} USDT",
            f"지갑 잔고   {_money(a.get('wallet', 0))} USDT",
            f"사용 가능   {_money(a.get('avail', 0))} USDT",
            f"사용 증거금 {_money(a.get('used', 0))} USDT"]
    return "\n".join(out)


# ───────────────────────── TP/SL · Close ─────────────────────────
TP_PCTS, SL_PCTS, RATIOS = (2, 5, 10, 20), (1, 2, 3, 5), (0.25, 0.5, 0.75, 1.0)
DRAFT = {}   # (chat, uid) → 텔레그램에서 고르는 중인 TP/SL


def _px(v):
    return f"{v:,.1f}" if v else "—"


def _pct(r):
    return f"{float(r) * 100:g}%"


def pos_kb(ctx, many, has_pos):
    kb = panel(ctx, many)
    if has_pos:
        kb["inline_keyboard"].insert(1, [{"text": "🎯 TP/SL", "callback_data": _cb(ctx, "tpsl")},
                                         {"text": "✖️ Close", "callback_data": _cb(ctx, "close")}])
    return kb


def _pos(ctx):
    p = web.snapshot(ctx).get("pos", {})
    if not p.get("amt"):
        raise ValueError("열린 포지션이 없어요.")
    return p


def draft(chat, ctx):
    return DRAFT.setdefault((chat, ctx.uid), {"tp": None, "tq": 1.0, "sl": None, "sq": 1.0, "tpx": None, "slx": None})


def draft_prices(d, p):
    """선택한 %(현재가 대비) 또는 직접 입력한 가격 → (tp, sl)"""
    side, mark = (1 if p["amt"] > 0 else -1), p["mark"]
    tp = d["tpx"] or (mark * (1 + side * d["tp"] / 100) if d["tp"] else None)
    sl = d["slx"] or (mark * (1 - side * d["sl"] / 100) if d["sl"] else None)
    return tp, sl


def text_tpsl(ctx, chat):
    p, d = _pos(ctx), draft(chat, ctx)
    cur = trade.current_tpsl(ctx)
    tp, sl = draft_prices(d, p)
    amt = abs(p["amt"])
    how = lambda x, pct: "직접 입력" if x else f"현재가 {'+' if pct > 0 else ''}{pct:g}%"
    side = 1 if p["amt"] > 0 else -1
    line = lambda name, px, x, pct, q: (f"{name}  없음" if not px else
                                        f"{name}  {px:,.1f}  ({how(x, pct)})  ·  수량 {_pct(q)} ({amt * q:.4g} BTC)")
    return "\n".join([
        "🎯 TP/SL 설정", "",
        f"{'🟢 Long' if side > 0 else '🔴 Short'}  {amt} BTC  ·  진입가 {p['entry']:,.1f}  ·  현재가 {p['mark']:,.1f}",
        f"지금 걸린 것  TP {_px(cur.get('tp'))}  ·  SL {_px(cur.get('sl'))}", "",
        "✏️ 고르는 중",
        line("익절 TP", tp, d["tpx"], side * (d["tp"] or 0), d["tq"]),
        line("손절 SL", sl, d["slx"], -side * (d["sl"] or 0), d["sq"]), "",
        "아래에서 % 와 수량을 고른 뒤 [✅ 적용]을 누르세요.",
        "가격 직접 입력: /tp 45000 · /sl 50000",
        "적용하면 기존 TP/SL 은 지우고 새로 걸어요. (이 포지션에만, 다음 진입엔 적용 안 됨)"])


def tpsl_kb(ctx, chat):
    d = draft(chat, ctx)
    c = lambda x: _cb(ctx, x)
    on = lambda ok, t: ("✅" if ok else "") + t
    return {"inline_keyboard": [
        [{"text": "── 🎯 익절 TP (현재가 대비) ──", "callback_data": c("noop")}],
        [{"text": on(not d["tp"] and not d["tpx"], "없음"), "callback_data": c("tp:0")}]
        + [{"text": on(d["tp"] == v and not d["tpx"], f"{v}%"), "callback_data": c(f"tp:{v}")} for v in TP_PCTS],
        [{"text": on(d["tq"] == r, "수량 " + _pct(r)), "callback_data": c(f"tq:{r}")} for r in RATIOS],
        [{"text": "── 🛑 손절 SL (현재가 대비) ──", "callback_data": c("noop")}],
        [{"text": on(not d["sl"] and not d["slx"], "없음"), "callback_data": c("sp:0")}]
        + [{"text": on(d["sl"] == v and not d["slx"], f"{v}%"), "callback_data": c(f"sp:{v}")} for v in SL_PCTS],
        [{"text": on(d["sq"] == r, "수량 " + _pct(r)), "callback_data": c(f"sq:{r}")} for r in RATIOS],
        [{"text": "✅ 적용", "callback_data": c("ta")}, {"text": "🗑 TP/SL 전부 해제", "callback_data": c("tx")}],
        [{"text": "← 포지션", "callback_data": c("position")}],
    ]}


def apply_tpsl(ctx, chat, clear=False):
    p, d = _pos(ctx), draft(chat, ctx)
    tp, sl = (None, None) if clear else draft_prices(d, p)
    if not clear and not tp and not sl:
        raise ValueError("TP 나 SL 을 하나 이상 골라 주세요. (모두 지우려면 [🗑 전부 해제])")
    placed = trade.set_tpsl_each(ctx, tp, d["tq"], sl, d["sq"])
    DRAFT.pop((chat, ctx.uid), None)
    ctx.acct_at = 0
    bot.log(f"[{ctx.uid}] TP/SL(텔레그램) " + (" · ".join(f"{k} {px} x{q}" for k, px, q in placed) or "해제"))
    if not placed:
        return "🗑 TP/SL 을 전부 해제했어요."
    return "✅ TP/SL 설정 완료\n\n" + "\n".join(
        f"{'🎯 익절 TP' if k.startswith('TAKE') else '🛑 손절 SL'}  {px:,.1f}  ·  {q:g} BTC" for k, px, q in placed)


def text_close(ctx):
    p = _pos(ctx)
    return (f"✖️ Close (시장가 청산)\n\n{'🟢 Long' if p['amt'] > 0 else '🔴 Short'}  {abs(p['amt'])} BTC  ·  현재가 {p['mark']:,.1f}\n"
            f"미실현  {p['upnl']:+,.2f} USDT\n\n몇 % 를 닫을까요? (누르면 한 번 더 물어봐요)")


def close_kb(ctx):
    c = lambda x: _cb(ctx, x)
    return {"inline_keyboard": [[{"text": _pct(r), "callback_data": c(f"cl:{r}")} for r in RATIOS],
                                [{"text": "← 포지션", "callback_data": c("position")}]]}


def text_close_confirm(ctx, r):
    p = _pos(ctx)
    q, pnl = abs(p["amt"]) * r, p["upnl"] * r
    out = (f"⚠️ 정말 청산할까요?\n\n{'🟢 Long' if p['amt'] > 0 else '🔴 Short'}  {abs(p['amt'])} BTC 중 {_pct(r)} (약 {q:.4g} BTC)\n"
           f"시장가로 바로 체결돼요. 현재가 {p['mark']:,.1f}\n"
           f"예상 손익  {'익절' if pnl >= 0 else '손절'} {pnl:+,.2f} USDT (수수료 제외)")
    if r >= 0.999:
        out += ("\n\n전량 청산이라 걸려 있는 TP/SL 도 같이 취소돼요.\n"
                "자동매매가 켜져 있으면 다음 09:00 판단 때 신호대로 다시 진입해요. 다시 들어가지 않으려면 [청산 + 자동매매 중지]를 누르세요.")
    return out


def close_confirm_kb(ctx, r):
    c = lambda x: _cb(ctx, x)
    rows = [[{"text": f"✅ 네, {_pct(r)} 청산", "callback_data": c(f"cy:{r}")}]]
    if r >= 0.999 and not ctx.st.get("paused"):
        rows.append([{"text": "✅ 청산 + 자동매매 중지", "callback_data": c(f"cz:{r}")}])
    rows.append([{"text": "❌ 취소", "callback_data": c("position")}])
    return {"inline_keyboard": rows}


def do_close(ctx, r, stop):
    res = trade.close_position(ctx, r)
    ctx.acct_at = 0
    if stop:
        web.pause(ctx, True, "텔레그램")
    bot.log(f"[{ctx.uid}] 수동 Close(텔레그램) {r} · {res}")
    return (f"✅ {'Close all' if res['all'] else 'Close'} 체결\n\n{res['side']} {res['qty']:g} BTC @ {res['price']:,.1f}"
            + ("\n⏸ 자동매매도 멈췄어요. 다시 하려면 [▶️ 퀀트 트레이딩 시작]." if stop else ""))


def text_settings(ctx):
    w, lev = float(ctx.cfg["weight"]), ctx.cfg["leverage"]
    return (f"⚙️ 설정\n\n비중  {w:g}%\n배율  {lev}배  (실노출 {w * lev / 100:.1f}배)\n말투  {ctx.cfg['persona']}\n\n"
            f"아래 버튼으로 바로 바꿀 수 있어요. 다른 값은 /weight 25, /lev 4 처럼 입력하세요.\n"
            f"비중·배율은 다음 진입부터 적용돼요 (배율은 거래소에도 즉시 반영).")


def text_backtest(ctx):
    try:
        d = json.load(open(web.bt_path(ctx.cfg["weight"]), encoding="utf-8"))
    except Exception:
        return "백테스트 데이터가 없어요."
    cur = ctx.cfg["leverage"]
    pc = lambda v: f"{v * 100:+.2f}%" if v <= -0.99 else f"{v * 100:+.1f}%"
    rows = [f"{'👉' if r['lev'] == cur else '  '} {r['lev']:>2}배  {r['usdt']:>9,.0f}  낙폭 {pc(r['mdd'])}  {r['verdict'].replace('공격 · ', '')}"
            for r in d["rows"]]
    w, bw = float(ctx.cfg["weight"]), d["weight"]
    rec = [r["lev"] for r in d["rows"] if 0.9 <= r["expo"] + 1e-9 and r["expo"] <= 1.5 + 1e-9]
    tip = f"배율 {min(rec)}~{max(rec)}배" if len(rec) > 1 else f"배율 {rec[0]}배" if rec else "배율 1배 (이 비중은 1배도 실노출이 커요)"
    return (f"📉 배율별 백테스트 · BTC · 비중 {bw}%" + (f" (설정 {w:g}%에 가장 가까운 값)" if abs(w - bw) > 0.01 else "") +
            f"\n{d['start']} ~ {d['end']} · 시작 {d['capital']:,} USDT · 전체 계좌 기준\n\n"
            + "\n".join(rows) +
            f"\n\nBTC 그냥 보유: {d['hold']:.1f}배\n💡 추천: 비중 {bw}%면 {tip} (실노출 0.9~1.5배). 과거 결과일 뿐 미래를 보장하지 않아요.\n자세한 표·차트는 📱 앱에서 볼 수 있어요.")


# ───────────────────────── 포지션 브리핑 일정 ─────────────────────────
EVERY = (1, 2, 4, 6, 8, 12)


def brief_cfg(ctx):
    return ctx.st.get("overrides", {}).get("brief") or {"mode": "off"}


def brief_slots(b):
    """브리핑 시각 집합 {"HH:MM", ...} (서버 TZ=Asia/Seoul 기준). 'N시간마다'는 00시 기준 정각."""
    if b.get("mode") == "every":
        n = int(b["hours"])
        return {f"{h:02d}:00" for h in range(0, 24, n)}
    if b.get("mode") == "at":
        return set(b.get("times", []))
    return set()


def brief_desc(b):
    if b.get("mode") == "every":
        return f"{b['hours']}시간마다 (" + ", ".join(sorted(brief_slots(b))) + ")"
    if b.get("mode") == "at":
        return "매일 " + ", ".join(sorted(b["times"]))
    return "꺼짐"


def parse_brief(args):
    """'off' | '4h' / '4시간' | '9 21' / '09:00 21:30' → brief 설정 dict"""
    a = " ".join(args).strip().lower()
    if a in ("off", "끄기", "끔", "0"):
        return {"mode": "off"}
    m = re.fullmatch(r"(\d+)\s*(h|시간|시간마다)", a)
    if m:
        n = int(m.group(1))
        if n not in EVERY and not (1 <= n <= 24 and 24 % n == 0):
            raise ValueError("시간 간격은 1, 2, 3, 4, 6, 8, 12, 24 중에서 골라 주세요")
        return {"mode": "every", "hours": n}
    times = []
    for t in re.split(r"[\s,]+", a):
        m = re.fullmatch(r"(\d{1,2})(?:[:시](\d{1,2})?분?)?", t)
        if not m or not 0 <= int(m.group(1)) <= 23 or not 0 <= int(m.group(2) or 0) <= 59:
            raise ValueError(f"'{t}' 를 시각으로 못 읽었어요. 예) /brief 9 21  ·  /brief 08:30 22:00")
        times.append(f"{int(m.group(1)):02d}:{int(m.group(2) or 0):02d}")
    if not times:
        raise ValueError("예) /brief 4h  ·  /brief 9 21  ·  /brief off")
    return {"mode": "at", "times": sorted(set(times))}


def set_brief(ctx, b):
    with bot.LOCK:
        ctx.st.setdefault("overrides", {})["brief"] = b
    bot.save_state(ctx.st)
    bot.log(f"브리핑 일정 변경: {brief_desc(b)}")


def text_brief(ctx):
    return (f"⏰ 포지션 브리핑 일정\n\n지금: {brief_desc(brief_cfg(ctx))}\n\n"
            "아래 버튼으로 간격을 고르거나, 시각을 직접 입력하세요.\n"
            "• /brief 4h  → 4시간마다 (00·04·08·12·16·20시)\n"
            "• /brief 9 21  → 매일 09:00, 21:00\n"
            "• /brief 08:30 22:00  → 분 단위도 가능\n"
            "• /brief off  → 끄기\n\n"
            "📌 이 채팅에 연결된 계정 중 포지션이 있는 계정만 각각 브리핑해요. (포지션 없는 계정은 건너뜀)\n"
            "09:00 매매 판단 알림은 이 설정과 상관없이 항상 와요.")


def brief_kb(ctx):
    b = brief_cfg(ctx)
    mark = lambda ok, t: ("✅ " if ok else "") + t
    every = [{"text": mark(b.get("mode") == "every" and b.get("hours") == n, f"{n}시간"), "callback_data": _cb(ctx, f"b:{n}h")} for n in EVERY]
    return {"inline_keyboard": [every[:3], every[3:],
                                [{"text": mark(b.get("mode") == "at" and b.get("times") == ["09:00", "21:00"], "09·21시"), "callback_data": _cb(ctx, "b:9 21")},
                                 {"text": mark(b.get("mode") == "off", "끄기"), "callback_data": _cb(ctx, "b:off")}],
                                [{"text": "← 메뉴", "callback_data": _cb(ctx, "menu")}]]}


def brief_loop(store):
    """채팅마다, 정해진 시각(분 단위)에 그 채팅의 계정 중 포지션이 있는 계정만 각각 /status 내용을 보낸다.
    일정 = 그 채팅 계정들의 일정 합집합 (나중에 연결된 계정도 같은 일정을 따름). 같은 분에 두 번 안 보내게 state 에 기록."""
    while True:
        now = time.localtime()
        hm, key = time.strftime("%H:%M", now), time.strftime("%Y-%m-%d %H:%M", now)
        chats = {}
        for ctx in store.all():
            if ctx.tg.token and ctx.tg.chat:
                chats.setdefault(str(ctx.tg.chat), []).append(ctx)
        for chat, accs in chats.items():
            if hm not in set().union(*(brief_slots(brief_cfg(a)) for a in accs)):
                continue
            for ctx in accs:
                if ctx.st.get("brief_last") == key:
                    continue
                with bot.LOCK:
                    ctx.st["brief_last"] = key
                bot.save_state(ctx.st)
                try:
                    if not ctx.ex.position():
                        continue   # 포지션 없는 계정은 건너뜀
                    _api(TOKEN, "sendMessage", {"chat_id": chat, "text": f"{head(ctx)}\n⏰ 정기 브리핑\n\n" + text_status(ctx),
                                                "reply_markup": panel(ctx, len(accs) > 1)})
                except Exception as e:
                    bot.log(f"[{ctx.uid}] 정기 브리핑 실패: {e}")
        time.sleep(15)


# ───────────────────────── 계정 연결 · 지금 계정 ─────────────────────────
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
BOT_NAME = ""
LINKS: dict = {}            # 1회용 코드 → (uid, 만료시각)
ACTIVE_FILE = os.path.join(users.BASE, "tg_active.json")
try:
    ACTIVE = json.load(open(ACTIVE_FILE))   # 채팅 → 지금 계정 uid
except Exception:
    ACTIVE = {}


def bot_name():
    global BOT_NAME
    if not BOT_NAME and TOKEN:
        BOT_NAME = _api(TOKEN, "getMe")["result"]["username"]
    return BOT_NAME


def make_link(ctxs):
    """앱의 [텔레그램 연결] → 10분짜리 1회용 링크. 그 기기에 연결된 계정 전부를 한 번에 묶는다."""
    if not TOKEN:
        raise ValueError("서버에 텔레그램 봇이 설정돼 있지 않아요.")
    now = time.time()
    for k in [k for k, (_, exp) in LINKS.items() if exp < now]:
        LINKS.pop(k, None)
    code = secrets.token_urlsafe(18)
    LINKS[code] = ([c.uid for c in ctxs], now + 600)
    return f"https://t.me/{bot_name()}?start={code}"


def set_active(chat, uid):
    ACTIVE[str(chat)] = uid
    try:
        with open(ACTIVE_FILE, "w") as f:
            json.dump(ACTIVE, f)
    except OSError as e:
        bot.log(f"텔레그램 지금 계정 저장 실패: {e}")


def current(store, chat, accs, uid=None):
    """버튼에 적힌 계정 > 이 채팅의 지금 계정 > 첫 계정"""
    by = {a.uid: a for a in accs}
    return by.get(uid) or by.get(ACTIVE.get(str(chat))) or accs[0]


def setup(token):
    """명령 메뉴·소개 문구 등록 (한 번 해두면 텔레그램에 남는다)."""
    try:
        _api(token, "setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS]})
        _api(token, "setMyDescription", {"description": DESCRIPTION})
        _api(token, "setMyShortDescription", {"short_description": SHORT})
        _api(token, "setChatMenuButton", {"menu_button": {"type": "commands"}})
    except Exception as e:
        bot.log(f"텔레그램 메뉴 등록 실패: {e}")


def loop(store):
    if not TOKEN:
        return
    setup(TOKEN)
    threading.Thread(target=brief_loop, args=(store,), daemon=True).start()
    offset = 0
    while True:
        try:
            res = _api(TOKEN, "getUpdates", {"timeout": 50, "offset": offset,
                                             "allowed_updates": ["message", "callback_query"]}, timeout=60)
            for u in res.get("result", []):
                offset = u["update_id"] + 1
                try:
                    handle(store, u)
                except Exception as e:
                    bot.log(f"텔레그램 처리 오류: {e}")
        except Exception as e:
            bot.log(f"텔레그램 수신 오류: {e}")
            time.sleep(10)


def _err(e):
    return str(e).removeprefix("HTTP Error ")


def handle(store, u):
    cq = u.get("callback_query")
    msg = (cq or {}).get("message") or u.get("message") or {}
    chat = str(msg.get("chat", {}).get("id", ""))
    send = lambda text, kb=None: _api(TOKEN, "sendMessage", {"chat_id": chat, "text": text, **({"reply_markup": kb} if kb else {})})
    text = "" if cq else (msg.get("text") or "").strip()
    if cq:
        _api(TOKEN, "answerCallbackQuery", {"callback_query_id": cq["id"]})

    # ── 앱에서 받은 1회용 링크로 계정 연결: /start <코드> ──
    parts = text.split()
    if len(parts) == 2 and parts[0].split("@")[0].lower() == "/start":
        uids, exp = LINKS.pop(parts[1], ([], 0))
        new = [c for c in (store.get(u) for u in uids) if c] if exp > time.time() else []
        if not new:
            send("⚠️ 연결 링크가 만료됐거나 이미 쓰였어요.\nKBTC 앱 → API → [텔레그램 연결] 을 다시 눌러 주세요.")
            return
        for c in new:
            store.link_tg(c, chat)
        ctx = new[0]
        set_active(chat, ctx.uid)
        accs = store.chat_accounts(chat)
        bot.log(f"텔레그램 연결 {len(new)}개 · " + ", ".join(users.label(c.cfg) for c in new) + f" (이 채팅 계정 {len(accs)}개)")
        send("✅ 텔레그램 연결 완료\n\n" + "\n".join(f"• {head(c)}  ·  키 …{c.cfg['key'][-4:]}" for c in new) +
             "\n\n이 계정들의 진입·청산 알림이 여기로 와요. 메시지 맨 위에 어느 계정인지 표시돼요.\n"
             "맨 위 [🔀 계정 선택] 으로 볼 계정을 바꿀 수 있어요.\n앱에서 계정을 더 추가하면 자동으로 여기에도 연결돼요.",
             panel(ctx, len(accs) > 1))
        return

    accs = store.chat_accounts(chat)
    if not accs:
        owner = store.get(store.owner_uid)
        if not owner.tg.chat and not os.getenv("TELEGRAM_CHAT_ID") and text.startswith("/start"):
            bot.log(f"텔레그램 chat id = {chat} (TELEGRAM_CHAT_ID 로 설정하세요)")
        send("👋 KBTC 봇이에요.\n\n계정을 연결하려면 KBTC 앱 → API → [텔레그램 연결] 을 누르세요.\n"
             "링크를 누르면 이 채팅에 계정이 연결되고, 진입·청산 알림이 와요.",
             {"inline_keyboard": [[{"text": "📱 KBTC 앱 열기", "url": APP_URL}]]} if APP_URL else None)
        return

    data, _, cb_uid = (cq.get("data", "") if cq else "").partition("|")
    ctx = current(store, chat, accs, cb_uid or None)
    many = len(accs) > 1
    h = head(ctx)
    sendc = lambda t, kb=None: send(f"{h}\n{t}", kb)
    edit = lambda t, kb: _api(TOKEN, "editMessageText", {"chat_id": chat, "message_id": msg["message_id"],
                                                         "text": f"{h}\n{t}", "reply_markup": kb})
    if cq:
        if data.startswith("use:"):  # 계정 이동
            nxt = current(store, chat, accs, data[4:])
            set_active(chat, nxt.uid)
            send(f"🔀 지금 계정: {head(nxt)}\n이제 명령·버튼은 이 계정에 적용돼요.", panel(nxt, many))
            return
        if data.startswith("b:"):  # 브리핑 일정 버튼
            try:
                b = parse_brief([data[2:]])
                for a in accs:          # 브리핑 일정은 이 채팅의 계정 전부에 같이
                    set_brief(a, b)
            except Exception as e:
                sendc(f"실패: {e}")
            edit(text_brief(ctx), brief_kb(ctx))
            return
        if data == "noop":
            return
        if data[:3] in ("tp:", "tq:", "sp:", "sq:") or data in ("ta", "tx"):  # TP/SL 화면
            d = draft(chat, ctx)
            k, _, v = data.partition(":")
            try:
                if k in ("tp", "sp"):
                    d["tp" if k == "tp" else "sl"] = float(v) or None
                    d["tpx" if k == "tp" else "slx"] = None
                elif k in ("tq", "sq"):
                    d[k] = float(v)
                else:
                    edit(apply_tpsl(ctx, chat, clear=k == "tx"), pos_kb(ctx, many, True))
                    return
                try:
                    edit(text_tpsl(ctx, chat), tpsl_kb(ctx, chat))
                except urllib.error.HTTPError as e:
                    if e.code != 400:  # 400 = 같은 버튼 다시 눌러 내용이 그대로
                        raise
            except Exception as e:
                sendc(f"⚠️ 실패: {_err(e)}", pos_kb(ctx, many, True))
            return
        if data[:3] in ("cl:", "cy:", "cz:"):  # Close: 비율 → 확인 → 체결
            r = float(data[3:])
            try:
                if data.startswith("cl:"):
                    edit(text_close_confirm(ctx, r), close_confirm_kb(ctx, r))
                else:
                    edit(do_close(ctx, r, data.startswith("cz:")), panel(ctx, many))
            except Exception as e:
                sendc(f"⚠️ 실패: {_err(e)}", panel(ctx, many))
            return
        if ":" in data:  # 설정 버튼
            k, v = data.split(":", 1)
            try:
                web.change(ctx, **{{"w": "weight", "l": "leverage", "p": "persona"}[k]: v}, via="텔레그램")
            except Exception as e:
                sendc(f"실패: {e}")
            edit(text_settings(ctx), settings_kb(ctx))
            return
        cmd, args = "/" + data, []
    else:
        if not text.startswith("/"):
            sendc("버튼이나 명령어로 말해 주세요 👇", panel(ctx, many))
            return
        cmd, *args = text.split()
        cmd = cmd.split("@")[0].lower()
    try:
        if cmd in ("/start", "/help", "/menu"):
            sendc(HELP if cmd != "/menu" else "무엇을 볼까요?", panel(ctx, many))
        elif cmd == "/accounts":
            send(f"🔀 계정 선택 (연결된 계정 {len(accs)}개)\n볼 계정을 고르세요. 다른 계정의 자동매매와 알림은 그대로 계속돼요.\n\n"
                 "➕ 계정 추가: KBTC 앱에서 계정을 추가하면 이 채팅에 자동으로 연결돼요.\n"
                 "(다른 기기에서 추가한 계정은 그 기기 앱 → API → [텔레그램 연결])", accounts_kb(accs, ctx))
        elif cmd == "/unlink":
            store.unlink_tg(ctx)
            ACTIVE.pop(chat, None)
            send(f"🔌 {h}\n이 계정을 이 채팅에서 끊었어요. 알림이 더 오지 않아요. (자동매매는 그대로)")
        elif cmd == "/status":
            sendc(text_status(ctx), panel(ctx, many))
        elif cmd == "/signal":
            send(text_signal(ctx), panel(ctx, many))
        elif cmd == "/position":
            t = text_position(ctx)
            sendc(t, pos_kb(ctx, many, "포지션 없음" not in t and "조회 실패" not in t))
        elif cmd == "/tpsl":
            DRAFT.pop((chat, ctx.uid), None)
            sendc(text_tpsl(ctx, chat), tpsl_kb(ctx, chat))
        elif cmd in ("/tp", "/sl") and args:
            v = float(args[0].replace(",", ""))
            d = draft(chat, ctx)
            d["tpx" if cmd == "/tp" else "slx"] = v or None
            d["tp" if cmd == "/tp" else "sl"] = None
            sendc(text_tpsl(ctx, chat), tpsl_kb(ctx, chat))
        elif cmd == "/close":
            sendc(text_close(ctx), close_kb(ctx))
        elif cmd == "/settings":
            sendc(text_settings(ctx), settings_kb(ctx))
        elif cmd == "/brief" and args:
            b = parse_brief(args)
            for a in accs:
                set_brief(a, b)
            sendc(f"⏰ 브리핑 일정: {brief_desc(b)}", panel(ctx, many))
        elif cmd == "/brief":
            sendc(text_brief(ctx), brief_kb(ctx))
        elif cmd == "/pause":
            web.pause(ctx, True, "텔레그램")
            sendc("⏸ 퀀트 트레이딩을 멈췄어요. 열린 포지션은 그대로예요.", panel(ctx, many))
        elif cmd == "/resume":
            web.pause(ctx, False, "텔레그램")
            sendc("▶️ 퀀트 트레이딩 시작! 매일 09:00 일봉 마감 직후 판단해요.", panel(ctx, many))
        elif cmd == "/weight" and args:
            web.change(ctx, weight=args[0].rstrip("%"), via="텔레그램")
        elif cmd == "/lev" and args:
            web.change(ctx, leverage=args[0].rstrip("xX배"), via="텔레그램")
        elif cmd == "/persona" and args:
            web.change(ctx, persona=args[0], via="텔레그램")
        elif cmd == "/backtest":
            send(text_backtest(ctx), panel(ctx, many))
        elif cmd == "/app" and not APP_URL:
            send("앱 주소가 설정되지 않았어요. 서버 변수 APP_URL 에 대시보드 주소를 넣어 주세요.")
        elif cmd == "/app":
            send(f"📱 KBTC 앱: {APP_URL}\n폰에서 열고 '홈 화면에 추가'하면 앱처럼 쓸 수 있어요.",
                 {"inline_keyboard": [[{"text": "📱 앱 열기", "url": APP_URL}]]})
        elif cmd == "/users" and any(a.owner for a in accs):
            n = len(store.all()) - 1
            on = sum(1 for c in store.all() if not c.owner and not c.st.get("paused"))
            tgn = sum(1 for c in store.all() if not c.owner and c.tg.token and c.tg.chat)
            live = sum(1 for c in store.all() if not c.owner and c.cfg["mode"] == "live")
            send(f"👥 앱 사용자 {n}명 · 자동매매 중 {on}명 · 실계좌 {live}명 · 텔레그램 연결 {tgn}명")
        else:
            sendc("모르는 명령이에요. /help 를 눌러 보세요.", panel(ctx, many))
    except Exception as e:
        sendc(f"⚠️ 실패: {e}")
