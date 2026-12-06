"""BTCUSDT USD-M futures desk. Run with python futures_app.py."""
import time
import os
import tkinter as tk
from decimal import Decimal as D
from statistics import mean
from tkinter import ttk, messagebox

from quant_floor.binance import BinanceClient

SYMBOL = "BTCUSDT"
LEVELS = ("Lv.1  50일 추세",)


class Exchange(BinanceClient):
    def __init__(self, demo, key, secret):
        super().__init__(key, secret)
        self.base_url = "https://demo-fapi.binance.com" if demo else "https://fapi.binance.com"

    def get(self, route, params=None, private=False):
        return self._request("GET", "/fapi/" + route, params, signed=private)

    def position(self):
        rows = self.get("v3/positionRisk", {"symbol": SYMBOL}, True)
        if any(r["positionSide"] != "BOTH" for r in rows):
            raise ValueError("단방향 포지션 모드가 필요합니다.")
        return sum((D(r["positionAmt"]) for r in rows), D(0))

    def leverage(self):
        rows = self.get("v2/positionRisk", {"symbol": SYMBOL}, True)
        return D(rows[0]["leverage"])

    def set_leverage(self, lev):
        data = self._request("POST", "/fapi/v1/leverage", {"symbol": SYMBOL, "leverage": lev}, signed=True)
        return int(data["leverage"])

    def snapshot(self):
        pos = self.get("v2/positionRisk", {"symbol": SYMBOL}, True)[0]
        return pos, self.get("v3/account", private=True)

    def usdt_available(self):
        rows = self.get("v3/balance", private=True)
        return next((D(b["availableBalance"]) for b in rows if b["asset"] == "USDT"), D(0))


class Desk:
    def __init__(self, root):
        self.root = root
        root.title("KBTC")
        root.configure(bg="#0e202d")
        root.geometry("810x650")
        from quant_floor.server import Server
        self.server = Server()
        self.public = Exchange(True, "", "")  # 공개 시세만 (주문 없음)
        self.linked = False
        self.refresh_busy = False
        self.stats_at = 0
        self.seen = set()
        self.events_ready = False
        self.syncing = False
        self.server_bubble = None
        self.running = False
        self.expected = D(0)
        self.last_day = None
        self.job = None
        self.refresh_job = None
        self.refresh_err = None
        self.market_err = None
        self.market_job = None
        self.closes = None
        self.closes_at = 0
        self.last_close_time = None
        self.ndx, self.ndx_at, self.ndx_busy = None, 0, False
        self.eth_1h, self.majors = [], []
        self.toggle_api = lambda show=None: None
        self.mode = tk.StringVar(value="Demo")
        self.exch = tk.StringVar(value="Binance")
        self.acct_mode, self.acct_name = "demo", "Binance Demo"
        self.level = tk.StringVar(value=LEVELS[0])
        self.persona = tk.StringVar(value="에겐")
        self.state = tk.StringVar(value="계좌 연결 대기")
        self.metrics = tk.StringVar(value="최근 24시간   —")
        from quant_floor.floor_view import build
        build(self, LEVELS)
        self.persona.trace_add("write", lambda *_: (self.push_persona(), self.closes and self.update_bubble(self.last_price, force=True)))
        self.select.configure(values=["Demo","Live"])  # 연결할 계좌 환경 (Live = 실계좌)
        self.amount.bind("<Return>", self.apply_weight)
        self.last_price = None
        self.market()
        if self.server.logged_in:
            self.state.set("저장된 로그인으로 서버에 연결 중…")
            self.refresh()

    def fetch_ndx(self):
        """나스닥 종합지수(^IXIC)를 별도 스레드에서 받아온다 (Yahoo Finance 공개 차트)."""
        import json, urllib.request
        try:
            req=urllib.request.Request("https://query1.finance.yahoo.com/v8/finance/chart/%5EIXIC?range=1d&interval=5m",
                                       headers={"User-Agent":"Mozilla/5.0"})
            with urllib.request.urlopen(req,timeout=10) as r:
                res=json.loads(r.read())["chart"]["result"][0]
            m=res["meta"]; price=m["regularMarketPrice"]; prev=m.get("chartPreviousClose") or m.get("previousClose")
            closes=[c for c in res["indicators"]["quote"][0]["close"] if c]
            self.ndx=dict(price=price,chg=(price/prev-1)*100 if prev else None,closes=closes,
                          live=time.time()-m.get("regularMarketTime",0)<900)
        except Exception:
            pass
        finally:
            self.ndx_busy=False

    def market(self):
        """5초마다 시세/본부 모니터/말풍선 갱신. 계좌 연결 없이도 동작."""
        import threading
        if self.market_job is not None:
            self.root.after_cancel(self.market_job)
        self.market_job=None
        try:
            from quant_floor.floor_view import show_price
            c=self.public
            t=c.get("v1/ticker/24hr",{"symbol":SYMBOL})
            eth=c.get("v1/ticker/24hr",{"symbol":"ETHUSDT"})
            prem=c.get("v1/premiumIndex",{"symbol":SYMBOL})
            mark=D(prem["markPrice"])
            price=D(t["lastPrice"])
            self.last_price=price
            show_price(self,price,D(t["priceChangePercent"]),mark)
            if self.closes is None or time.time()-self.closes_at>60:
                now=int(c.get("v1/time")["serverTime"])
                bars=c.get("v1/klines",{"symbol":SYMBOL,"interval":"1d","limit":100})
                closed=[b for b in bars if b[6]<now]
                self.closes=[D(b[4]) for b in closed]
                self.last_close_time=closed[-1][6]
                self.eth_1h=[float(b[4]) for b in c.get("v1/klines",{"symbol":"ETHUSDT","interval":"1h","limit":48})]
                majors={r["symbol"]:r for r in c.get("v1/ticker/24hr") if r["symbol"] in ("SOLUSDT","XRPUSDT","BNBUSDT","DOGEUSDT")}
                self.majors=[(k[:-4],float(majors[k]["lastPrice"]),float(majors[k]["priceChangePercent"])) for k in ("SOLUSDT","XRPUSDT","BNBUSDT","DOGEUSDT") if k in majors]
                self.closes_at=time.time()
            if not self.ndx_busy and time.time()-self.ndx_at>60:
                self.ndx_busy=True; self.ndx_at=time.time()
                threading.Thread(target=self.fetch_ndx,daemon=True).start()
            sma=mean(self.closes[-50:])
            left=max(0,(self.last_close_time+86400000-time.time()*1000)/1000)
            nf=max(0,(int(prem["nextFundingTime"])-time.time()*1000)/1000)
            ec=float(eth["priceChangePercent"]); bc=float(t["priceChangePercent"])
            tape=[f"BTC {float(price):,.1f} {bc:+.2f}%", f"ETH {float(eth['lastPrice']):,.2f} {ec:+.2f}%"]
            if self.ndx:
                tape.append(f"NASDAQ {self.ndx['price']:,.0f} {self.ndx['chg']:+.2f}%")
            tape+=[f"{n} {p:,.4g} {ch:+.2f}%" for n,p,ch in self.majors]
            tape.append(f"FUNDING {float(prem['lastFundingRate'])*100:+.4f}%  ({int(nf//3600)}h{int(nf%3600//60):02d}m)")
            self.floor.data=dict(btc=float(price),btc_chg=bc,eth=float(eth["lastPrice"]),eth_chg=ec,
                                 btc_daily=[float(x) for x in self.closes],eth_1h=self.eth_1h,ndx=self.ndx,
                                 signal=1 if self.closes[-1]>sma else -1,gap=float((self.closes[-1]/sma-1)*100),
                                 next=f"{int(left//3600)}h {int(left%3600//60)}m",funding=float(prem["lastFundingRate"]),
                                 mark=float(mark),tape=tape)
            if not self.running or self.floor.signals[0]=="대기":
                self.floor.signals=[{1:"롱",-1:"숏"}[self.floor.data["signal"]]]
            self.floor.paint()
            self.update_bubble(price)
            self.market_err=None
        except Exception as e:
            msg=f"시세 조회 실패 · {e}"
            if msg!=self.market_err:
                self.note(msg)
            self.market_err=msg
        self.market_job=self.root.after(5000,self.market)

    def update_bubble(self,price,force=False):
        """말풍선 문구를 만든다. 말투: 에겐(다정·귀여움) / 테토(직설·자신감)."""
        closes=self.closes
        last,sma=closes[-1],mean(closes[-50:])
        gap=(last/sma-1)*100
        sig=1 if last>sma else -1
        name={1:"롱",-1:"숏"}
        teto=self.persona.get()=="테토"
        if not self.running or self.floor.signals[0]=="대기":
            self.floor.signals=[name[sig]]
        sb=self.server_bubble  # 서버가 방금 진입했으면(30분) 서버 브리핑 문구 그대로
        if sb:
            kind,title,lines=sb["kind"],sb["title"],sb.get("lines",[])
        else:
            kind="wait"
            hold=int(self.expected>0)-int(self.expected<0)
            left=max(0,(self.last_close_time+86400000-time.time()*1000)/1000)
            when=f"{int(left//3600)}시간 {int(left%3600//60)}분"
            state=("noacct" if not self.linked else "off" if not self.running else "hold" if hold==sig else "wait9")
            contra=(price>sma)!=(sig>0)
            if teto:
                title,why={"noacct":("계좌 연결해. 바로.","키 없으면 아무것도 못 한다"),
                           "off":("대기 중. 버튼 눌러.","[퀀트 트레이딩 시작] 누르면 바로 간다"),
                           "hold":(f"{name[sig]} 홀딩. {'상승' if sig>0 else '하락'} 추세 견고해보임.","신호 그대로다. 추가 진입 없음"),
                           "wait9":("9시까지 대기.","종가 확정 전엔 안 움직인다")}[state]
                lines=[f"신호 {name[sig]}. 종가가 50일선 {abs(gap):.1f}% {'위' if sig>0 else '아래'}다", why, f"다음 판단 {when} 뒤"]
                if contra:
                    lines.append("장중 흔들림? 종가 아니면 무시한다")
            else:
                title,why={"noacct":("계좌를 기다리는 중이에요 ♪","계좌부터 연결해 주세요~"),
                           "off":("출근 대기 중이에요 ☕︎","[퀀트 트레이딩 시작] 눌러주시면 일할게요!"),
                           "hold":(f"{name[sig]} 꼭 쥐고 있어요 ♡","신호 그대로라 더 들어가진 않을게요"),
                           "wait9":("아침 9시를 기다려요 ☾","종가 확정되면 그때 들어갈게요")}[state]
                lines=[f"신호는 {name[sig]}! 어제 종가가 50일선보다 {abs(gap):.1f}% {'위' if sig>0 else '아래'}예요", why, f"다음 판단까지 {when} 남았어요"]
                if contra:
                    lines.append("지금 가격은 반대쪽인데… 종가가 아니라 무시할게요")
        old=self.floor.bubble
        self.floor.bubble=(kind,title,lines,"teto" if teto else "egen")
        if force or old is None or old[0]!=kind or old[1]!=title:
            self.floor.show()
        elif not self.floor.typing:
            self.floor.draw_bubble()

    def note(self,s):
        self.log.configure(state="normal")
        self.log.insert("end",time.strftime("%H:%M:%S  ")+s+"\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # ───────── 서버 연동 (폰 앱과 같은 계정 · 같은 상태) ─────────
    def refresh(self):
        """5초마다 서버 상태를 받아 포지션·계좌·설정·시작/중지·활동 기록을 폰 앱과 맞춘다."""
        if self.refresh_job is not None:
            self.root.after_cancel(self.refresh_job)
        self.refresh_job=None
        if not self.server.logged_in:
            return
        import threading
        if not self.refresh_busy:
            self.refresh_busy=True
            def work():
                try:
                    st=self.server.state(); err=None
                    if time.time()-self.stats_at>60:
                        self.stats_at=time.time()
                        try:
                            st["_orders"]=self.server._call("GET","/api/history?kind=orders")["data"]
                            st["_positions"]=self.server._call("GET","/api/history?kind=positions")["data"]
                        except Exception:
                            pass
                except Exception as e:
                    st,err=None,e
                self.root.after(0,lambda: self.apply_state(st,err))
            threading.Thread(target=work,daemon=True).start()
        self.refresh_job=self.root.after(5000,self.refresh)

    def apply_state(self,st,err=None):
        from quant_floor.server import LoginRequired
        self.refresh_busy=False
        if err is not None:
            if isinstance(err,LoginRequired):
                self.linked=False
                self.state.set("서버 로그인 필요 · API 키로 다시 연결하세요")
                self.acct_btn.configure(text="계정 연결 ▾",bg="#2a2d34",fg="#c9cbd1")
                self.toggle_api(True)
            msg=f"서버 조회 실패 · {err}"
            if msg!=self.refresh_err:
                self.note(msg)
            self.refresh_err=msg
            return
        self.refresh_err=None
        self.acct_mode=(st.get("settings") or {}).get("mode","demo")
        self.acct_name=st.get("account_name") or "Binance Demo"
        live=self.acct_mode=="live"
        self.acct_btn.configure(text=f"{'LIVE' if live else 'DEMO'} · {st.get('exchange_name','Binance')} ▾",
                                bg="#d6455d" if live else "#2a2d34",fg="#ffffff" if live else "#c9cbd1")
        if not self.linked:
            self.note(f"서버 연결됨 · {st.get('account_name') or st.get('exchange_name','Binance')} · 키 {st.get('key_hint','')} · 폰 앱과 같은 계정")
            self.root.after(1500,lambda: self.toggle_api(False))
        self.linked=True
        from quant_floor.floor_view import show_account
        pos,acct=st.get("pos"),st.get("acct")
        if pos and acct:
            show_account(self,{"positionAmt":str(pos["amt"]),"leverage":str(pos["lev"]),
                               "marginType":pos["mode"].lower(),"entryPrice":str(pos["entry"]),
                               "markPrice":str(pos["mark"]),"unRealizedProfit":str(pos["upnl"]),
                               "liquidationPrice":str(pos["liq"]),"notional":str(pos["notional"])},
                          {"totalMarginBalance":str(acct["equity"]),"totalWalletBalance":str(acct["wallet"]),
                           "totalUnrealizedProfit":str(acct["upnl"]),"availableBalance":str(acct["avail"]),
                           "totalInitialMargin":str(acct["used"]),"totalMaintMargin":str(acct["maint"])})
            self.expected=D(str(pos["amt"]))
        elif st.get("acct_err"):
            self.note(f"계좌 조회 실패(서버) · {st['acct_err']}")
        # 설정 동기화 (입력 중인 칸은 건드리지 않는다)
        cfg=st.get("settings") or {}
        focus=self.root.focus_get()
        def put(entry,val):
            if focus is entry:
                return
            prev=entry.cget("state"); entry.configure(state="normal")
            entry.delete(0,"end"); entry.insert(0,val); entry.configure(state=prev)
        if "weight" in cfg:
            put(self.amount,f"{cfg['weight']:g}")
            try: self.weight_slider.from_entry()
            except Exception: pass
        if "leverage" in cfg:
            put(self.lev_entry,str(cfg["leverage"]))
        if cfg.get("persona") and cfg["persona"]!=self.persona.get():
            self.syncing=True; self.persona.set(cfg["persona"]); self.syncing=False
        running=not st.get("paused")
        if running!=self.running:
            self.set_running(running)
        # 활동 기록 (서버 = 폰·텔레그램·자동매매 공용)
        for when,text in reversed(st.get("events") or []):
            if (when,text) not in self.seen:
                self.seen.add((when,text))
                if self.events_ready:
                    self.note(f"[{when}] "+text.replace("\n"," · "))
                    if "체결" in text or "진입" in text:
                        self.root.bell()
        if not self.events_ready:
            for when,text in list(reversed(st.get("events") or []))[-5:]:
                self.note(f"[{when}] "+text.replace("\n"," · "))
            self.events_ready=True
        b=st.get("briefing") or {}
        self.server_bubble=b if b.get("kind") in ("long","short") and b.get("title") else None
        if "_orders" in st:
            self.stats(st)
        sig={1:"롱",-1:"숏"}.get(b.get("signal"),"—")
        hold=("롱" if self.expected>0 else "숏" if self.expected<0 else "포지션 없음")
        self.state.set(f"서버 {'자동매매 중' if running else '중지'} · {LEVELS[0].split()[0]} · 신호 {sig} · {hold} {abs(self.expected)} BTC"
                       f"   |   비중 {cfg.get('weight',0):g}% · {cfg.get('leverage','—')}x · 폰과 동기화")

    def stats(self,st):
        now=time.time()*1000
        rows=[o for o in st.get("_orders") or [] if o.get("qty") and now-o.get("time",0)<=86400000 and o.get("status")=="FILLED"]
        counts=[sum(1 for o in rows if o["side"]==s) for s in ("BUY","SELL")]
        closed=[p for p in st.get("_positions") or [] if now-p.get("close",0)<=86400000]
        pnl=sum(p["net"] for p in closed)
        basis=sum(p["qty"]*p["entry"]/p["lev"] for p in closed if p.get("lev"))
        roi=f"{100*pnl/basis:+.2f}%" if basis else "—"
        for tile,value in zip(self.tiles[1:],(f"{counts[0]}  /  {counts[1]}",f"{pnl:+,.2f}",roi)):
            tile.configure(text=value)
        self.metrics.set(f"24h 매수 {counts[0]} · 매도 {counts[1]}   |   실현 {pnl:+.2f} USDT   |   {roi}")

    def read_leverage(self):
        text=self.lev_entry.get().strip().lower().rstrip("x")
        if not text.isdigit() or not 1<=int(text)<=15:
            raise ValueError("배율은 1~15배까지만 가능해요.")
        return int(text)

    def read_weight(self):
        w=D(self.amount.get().strip().rstrip("%") or "0")
        if not w.is_finite() or not 0<w<=100:
            raise ValueError("비중은 0보다 크고 100 이하인 %로 입력하세요.")
        return float(w)

    def call(self,label,fn,ok=None):
        """서버 호출을 백그라운드에서 하고 결과로 화면을 갱신한다."""
        import threading
        def work():
            try:
                st=fn(); err=None
            except Exception as e:
                st,err=None,e
            def done():
                if err is not None:
                    self.note(f"{label} 실패 · {err}")
                    if self.refresh_err is None and not self.server.logged_in:
                        self.apply_state(None,err)
                    return
                if ok:
                    self.note(ok)
                self.apply_state(st)
            self.root.after(0,done)
        threading.Thread(target=work,daemon=True).start()

    def apply_leverage(self,event=None):
        """배율 입력칸에서 Enter → 서버에 저장하고 바이낸스에도 바로 적용 (폰에도 반영)."""
        try:
            if not self.linked:
                raise ValueError("계좌를 먼저 연결하세요.")
            lev=self.read_leverage()
        except Exception as e:
            return self.note(f"배율 설정 실패 · {e}")
        self.call("배율 설정",lambda: self.server.settings(leverage=lev),f"배율 설정 요청 · {lev}x")

    def apply_weight(self,event=None):
        try:
            if not self.linked:
                raise ValueError("계좌를 먼저 연결하세요.")
            w=self.read_weight()
        except Exception as e:
            return self.note(f"비중 설정 실패 · {e}")
        self.call("비중 설정",lambda: self.server.settings(weight=w),f"비중 설정 요청 · {w:g}%")

    def push_persona(self):
        if self.syncing or not self.linked:
            return
        p=self.persona.get()
        self.call("말투 설정",lambda: self.server.settings(persona=p))

    def connect(self):
        key,secret=self.key.get().strip(),self.secret.get().strip()
        if not key or not secret:
            if self.server.logged_in:
                self.note("저장된 서버 로그인으로 다시 조회합니다.")
                return self.refresh()
            return self.note("API Key와 Secret Key를 넣어 주세요.")
        mode="live" if self.mode.get()=="Live" else "demo"
        exchange=self.exch.get().lower()
        pp=self.pp.get().strip()
        if exchange=="okx" and not pp:
            return self.note("OKX 는 API 키 만들 때 정한 Passphrase 도 넣어 주세요.")
        if mode=="live" and not messagebox.askyesno("실계좌 연결",
                "실계좌는 진짜 돈으로 매매해요. 손실은 되돌릴 수 없고 레버리지 때문에 청산될 수 있어요.\n"
                "API 키는 출금 권한을 끈 채로 만드세요 (켜져 있으면 연결이 거부돼요).\n처음엔 소액으로 확인하세요. 연결할까요?"):
            return
        self.state.set("서버에 연결 중…")
        import threading
        def work():
            try:
                st=self.server.connect(key,secret,mode,mode=="live",exchange,pp if exchange=="okx" else ""); err=None
            except Exception as e:
                st,err=None,e
            def done():
                if err is not None:
                    self.state.set("연결 실패")
                    return self.note(f"API 연결 실패 · {err}")
                self.key.delete(0,"end"); self.secret.delete(0,"end"); self.pp.delete(0,"end")
                self.reset_view()
                self.apply_state(st)
                self.refresh()
            self.root.after(0,done)
        threading.Thread(target=work,daemon=True).start()

    def set_running(self,running):
        self.running=running
        for w in (self.strategy,):
            w.configure(state="disabled" if running else "readonly")
        for w in (self.amount,self.lev_entry):
            w.configure(state="disabled" if running else "normal")
        if not running and self.floor.signals[0]!="대기":
            pass

    def stop(self):
        if not self.linked:
            return self.note("계좌를 먼저 연결하세요.")
        self.call("중지",lambda: self.server.pause(True),"중지 요청 · 새 매매를 멈춥니다 (열린 포지션 유지)")

    def start(self):
        if self.running:
            return self.note("이미 서버에서 자동매매 중이에요.")
        try:
            if not self.linked:
                raise ValueError("계좌를 먼저 연결하세요.")
            w,lev=self.read_weight(),self.read_leverage()
        except Exception as e:
            return self.note(str(e))
        if not messagebox.askyesno("퀀트 트레이딩 시작",
                ("⚠️ 실계좌 · 진짜 돈으로 매매합니다.\n" if self.acct_mode=="live" else "")+
                f"서버(폰 앱과 같은 계정) · {self.acct_name} BTCUSDT · {LEVELS[0]}\n진입 비중 {w:g}% · 배율 {lev}x\n"
                "다음 09:00 일봉 마감부터 서버가 24시간 매매합니다. 맥을 꺼도 계속돼요.\n"
                "기존 BTCUSDT 포지션도 전략에 따라 청산될 수 있습니다. 시작할까요?"):
            return
        def go():
            self.server.settings(weight=w,leverage=lev)
            return self.server.pause(False)
        self.call("시작",go,f"시작 요청 · 비중 {w:g}% · {lev}x")

    # ───────── 계정 이동 (폰 앱과 같은 방식: 이 맥에 여러 계정) ─────────
    def reset_view(self):
        """다른 계정으로 바뀔 때 이전 계정의 기록·통계가 섞이지 않게 비운다."""
        self.linked=False
        self.events_ready=False
        self.server_bubble=None
        self.stats_at=0
        for t in self.tiles[1:]:
            t.configure(text="—")

    def account_menu(self,anchor=None):
        anchor=anchor or self.acct_btn
        if not self.server.logged_in:
            self.toggle_api(True)
            return self.note("먼저 API 키로 계정을 연결하세요.")
        import threading
        def work():
            try:
                rows,err=self.server.accounts(),None
            except Exception as e:
                rows,err=None,e
            self.root.after(0,lambda: self.show_account_menu(anchor,rows,err))
        threading.Thread(target=work,daemon=True).start()

    def show_account_menu(self,anchor,rows,err):
        if err is not None:
            return self.note(f"계정 목록 실패 · {err}")
        m=tk.Menu(self.root,tearoff=0)
        for a in rows:
            tag="LIVE" if a["mode"]=="live" else "DEMO"
            text=f"{'✓ ' if a['active'] else '   '}[{tag}] {a['label']}   키 {a['key_hint']} · {'일시정지' if a['paused'] else '매매 중'}"
            m.add_command(label=text,command=(lambda u=a["uid"],l=a["label"],on=a["active"]: None if on else self.switch_account(u,l)))
        m.add_separator()
        m.add_command(label="+ 계정 추가…",command=lambda: (self.toggle_api(True),self.key.focus_set()))
        m.add_command(label="이 계정 로그아웃 (이 맥에서만)",command=self.logout)
        m.tk_popup(anchor.winfo_rootx(),anchor.winfo_rooty()+anchor.winfo_height())

    def switch_account(self,uid,label):
        self.reset_view()
        self.note(f"── 계정 이동 · {label} ──")
        def go():
            st=self.server.switch(uid)
            self.root.after(0,self.refresh)
            return st
        self.call("계정 이동",go)

    def logout(self):
        import threading
        self.reset_view()
        def work():
            try:
                more,err=self.server.logout(),None
            except Exception as e:
                more,err=False,e
            def done():
                if err is not None:
                    return self.note(f"로그아웃 실패 · {err}")
                self.note("이 계정 로그아웃 (서버 매매는 계속)")
                if more:
                    return self.refresh()
                self.state.set("계정 연결 대기")
                self.acct_btn.configure(text="계정 연결 ▾",bg="#2a2d34",fg="#c9cbd1")
                self.toggle_api(True)
            self.root.after(0,done)
        threading.Thread(target=work,daemon=True).start()

if __name__=="__main__":
    root=tk.Tk()
    Desk(root)
    root.mainloop()
