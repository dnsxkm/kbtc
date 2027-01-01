"""python3 test_trade.py — 보유 중 포지션 진입 시각"""
from types import SimpleNamespace as N
import trade


def ctx(uid, rows, st):
    return N(uid=uid, cfg={"leverage": 5}, st=st, ex=N(trades_hist=lambda d: rows, sync=lambda: None))


def t(i, side, qty):
    return dict(id=i, time=i * 1000, side=side, qty=qty, price="100", realizedPnl="0", commission="0")


entry = {"last_entry": dict(at=5.0, target=-1)}
c = ctx("a", [t(1, "BUY", "1"), t(2, "SELL", "2"), t(3, "SELL", "1")], entry)   # 롱 → 한 번에 숏 전환 → 추가
assert [(p["side"], p["open"], p["close"]) for p in trade.positions(c)] == [(1, 1000, 2000)]
assert trade.holding(c)[0] == dict(side=-1, open=2000)
assert trade.holding(ctx("b", [], entry)) == [dict(side=-1, open=5000)]          # 90일 넘게 보유
assert trade.holding(ctx("c", [t(1, "BUY", "1"), t(2, "SELL", "1")], {})) == []  # 다 닫음
print("OK")
