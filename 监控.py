import time
import json
import threading
import requests
from typing import Any, Dict, Tuple, Optional
from websocket import WebSocketApp

# 从配置文件读取敏感信息
try:
    from config_local import WS_URL, INFO_URL, HL_USER, TG_BOT_TOKEN, TG_CHAT_ID
except ImportError:
    print("❌ 错误：找不到 config_local.py")
    print("请先复制 config_example.py 为 config_local.py，然后填入你的真实配置")
    raise

# ===== 参数（不懂先别动）=====
SUMMARY_EVERY_SEC = 600          # 10分钟检查一次（但仅当 szi 变化才发）
ALERT_COOLDOWN_SEC = 20          # 减仓/清仓/反手 冷却
SNAPSHOT_COOLDOWN_SEC = 15       # 快照冷却（避免短时间刷屏）

MIN_NOTIONAL_TO_WATCH = 20000.0  # 小仓位不显示
REDUCE_USD_THRESHOLD = 10000.0   # 估算减仓名义>=1万U 提醒（前提：szi 变小）
REDUCE_PCT_THRESHOLD = 0.12      # 或减仓比例>=12% 提醒
STATE_FILE = "hl_state_cache.json"

SZI_EPS = 1e-12
DEBUG_WS = False
# ============================


def tg_send(text: str) -> None:
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            json={"chat_id": TG_CHAT_ID, "text": text, "disable_web_page_preview": True},
            timeout=10,
        )
        if r.status_code != 200:
            print("[TG ERROR]", r.status_code, r.text)
    except Exception as e:
        print("[TG EXC]", repr(e))


def fetch_http_state(user: str) -> Dict[str, Any]:
    r = requests.post(INFO_URL, json={"type": "clearinghouseState", "user": user}, timeout=15)
    r.raise_for_status()
    return r.json()


def normalize_state(x: Any) -> Dict[str, Any]:
    if isinstance(x, dict):
        if "assetPositions" in x:
            return x
        for k in ("state", "result", "data", "clearinghouseState"):
            v = x.get(k)
            if isinstance(v, dict) and "assetPositions" in v:
                return v
        return x
    if isinstance(x, list):
        for item in reversed(x):
            if isinstance(item, dict):
                if "assetPositions" in item:
                    return item
                for k in ("state", "result", "data", "clearinghouseState"):
                    v = item.get(k)
                    if isinstance(v, dict) and "assetPositions" in v:
                        return v
    return {}


def safe_float(x: Any, default: float = 0.0) -> float:
    try:
        if x is None:
            return default
        return float(x)
    except Exception:
        return default


def fmt_usd(x: float) -> str:
    ax = abs(x)
    if ax >= 1_000_000:
        return f"{x/1_000_000:.2f}M"
    if ax >= 1_000:
        return f"{x/1_000:.2f}K"
    return f"{x:.2f}"


def side_cn(szi: float) -> str:
    if szi > 0:
        return "做多"
    if szi < 0:
        return "做空"
    return "空仓"


def num(x: Any, nd: int = 6) -> str:
    try:
        return f"{float(x):.{nd}f}"
    except Exception:
        return "N/A"


def parse_positions(st: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for ap in st.get("assetPositions", []) or []:
        pos = (ap or {}).get("position") or {}
        coin = pos.get("coin")
        if not coin:
            continue

        szi = safe_float(pos.get("szi"))
        notional = abs(safe_float(pos.get("positionValue")))
        abs_szi = abs(szi)
        est_px = (notional / abs_szi) if abs_szi > 0 else 0.0

        out[str(coin)] = {
            "szi": szi,
            "abs_szi": abs_szi,
            "notional": notional,
            "est_px": est_px,
            "entry": pos.get("entryPx"),
            "liq": pos.get("liquidationPx"),
            "upnl": safe_float(pos.get("unrealizedPnl")),
            "roe": safe_float(pos.get("returnOnEquity")),
            "marginUsed": safe_float(pos.get("marginUsed")),
        }
    return out


# ✅ signature：只看 szi（任何币 szi 变化就触发快照）
def make_sig(pos: Dict[str, Dict[str, Any]]) -> Tuple[Tuple[str, str], ...]:
    items = []
    for coin, p in pos.items():
        if float(p["notional"]) < MIN_NOTIONAL_TO_WATCH:
            continue
        items.append((coin, f"{float(p['szi']):.8f}"))
    return tuple(sorted(items))


def snapshot_szi_only(user: str, st: Dict[str, Any], title: str) -> str:
    pos = parse_positions(st)
    lines = [title, f"地址：{user}"]

    shown = 0
    for coin, p in sorted(pos.items()):
        if float(p["notional"]) < MIN_NOTIONAL_TO_WATCH:
            continue
        shown += 1
        szi = float(p["szi"])
        lines.append(f"{coin} {side_cn(szi)} szi={num(abs(szi), 6)}")

    if shown == 0:
        lines.append("（当前无持仓 / 或持仓过小被过滤）")
    return "\n".join(lines)


def reduce_event(prev: Dict[str, Any], cur: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    prev_szi = float(prev["szi"])
    cur_szi = float(cur["szi"])

    # 方向变了：交给反手
    if prev_szi * cur_szi < 0:
        return None

    prev_abs = float(prev["abs_szi"])
    cur_abs = float(cur["abs_szi"])

    # ✅ 只看数量变小才算减仓
    if (prev_abs - cur_abs) <= SZI_EPS:
        return None

    delta_abs = prev_abs - cur_abs
    pct = (delta_abs / prev_abs) if prev_abs > 0 else 0.0

    px = float(cur.get("est_px") or 0.0) or float(prev.get("est_px") or 0.0)
    est_reduce_notional = delta_abs * px

    if pct >= REDUCE_PCT_THRESHOLD or est_reduce_notional >= REDUCE_USD_THRESHOLD:
        return {"delta_abs_szi": delta_abs, "pct": pct, "est_reduce_notional": est_reduce_notional}
    return None


class Monitor:
    def __init__(self, user: str):
        self.user = user
        self.latest_state: Optional[Dict[str, Any]] = None
        self.last_positions: Dict[str, Dict[str, Any]] = {}
        self.last_alert_ts: Dict[Tuple[str, str], float] = {}
        self.last_snapshot_check_ts: float = 0.0
        self.last_sent_sig: Tuple[Tuple[str, str], ...] = tuple()
        self.last_sent_ts: float = 0.0

        cache = self.load_cache()
        if cache.get("user") == self.user and isinstance(cache.get("last_positions"), dict):
            self.last_positions = cache["last_positions"]
        self.last_snapshot_check_ts = float(cache.get("last_snapshot_check_ts", 0.0)) or 0.0
        self.last_sent_ts = float(cache.get("last_sent_ts", 0.0)) or 0.0
        if isinstance(cache.get("last_sent_sig"), list):
            self.last_sent_sig = tuple(tuple(x) for x in cache["last_sent_sig"])

    def cooldown_ok(self, coin: str, kind: str) -> bool:
        now = time.time()
        key = (coin, kind)
        if now - self.last_alert_ts.get(key, 0.0) >= ALERT_COOLDOWN_SEC:
            self.last_alert_ts[key] = now
            return True
        return False

    def snapshot_cooldown_ok(self) -> bool:
        return (time.time() - self.last_sent_ts) >= SNAPSHOT_COOLDOWN_SEC

    def maybe_send_snapshot_if_szi_changed(self, st: Dict[str, Any], title: str) -> None:
        sig = make_sig(parse_positions(st))

        if not self.last_sent_sig:
            tg_send(snapshot_szi_only(self.user, st, "📊 持仓快照（首次）"))
            self.last_sent_sig = sig
            self.last_sent_ts = time.time()
            self.save_cache()
            return

        if sig != self.last_sent_sig and self.snapshot_cooldown_ok():
            tg_send(snapshot_szi_only(self.user, st, title))
            self.last_sent_sig = sig
            self.last_sent_ts = time.time()
            self.save_cache()

    def on_state(self, st: Dict[str, Any]) -> None:
        self.latest_state = st
        cur = parse_positions(st)
        prev = self.last_positions or {}

        coins = set(prev.keys()) | set(cur.keys())
        for coin in coins:
            p = prev.get(coin)
            c = cur.get(coin)

            prev_notional = float(p["notional"]) if p else 0.0
            cur_notional = float(c["notional"]) if c else 0.0
            if max(prev_notional, cur_notional) < MIN_NOTIONAL_TO_WATCH:
                continue

            # 清仓
            if p and (not c or float(c["abs_szi"]) < SZI_EPS):
                if self.cooldown_ok(coin, "清仓"):
                    tg_send(f"🧯 清仓提醒\n地址：{self.user}\n币种：{coin}\n原szi={num(abs(float(p['szi'])),6)} -> 现szi=0")
                continue

            # 反手
            if p and c and float(p["szi"]) * float(c["szi"]) < 0:
                if self.cooldown_ok(coin, "反手"):
                    tg_send(
                        f"🔁 反手提醒\n地址：{self.user}\n币种：{coin}\n"
                        f"原方向：{side_cn(float(p['szi']))} szi={num(abs(float(p['szi'])),6)}\n"
                        f"现方向：{side_cn(float(c['szi']))} szi={num(abs(float(c['szi'])),6)}"
                    )
                continue

            # 减仓
            if p and c:
                ev = reduce_event(p, c)
                if ev and self.cooldown_ok(coin, "减仓"):
                    tg_send(
                        f"📉 减仓提醒\n地址：{self.user}\n币种：{coin}\n"
                        f"减少数量：{num(ev['delta_abs_szi'], 6)}（≈{num(ev['pct']*100,2)}%）\n"
                        f"估算名义：≈{fmt_usd(ev['est_reduce_notional'])}\n"
                        f"szi：{num(abs(float(p['szi'])),6)} -> {num(abs(float(c['szi'])),6)}"
                    )

        # ✅ 任何币的 szi 变化 -> 发快照（只输出 szi 列表）
        self.maybe_send_snapshot_if_szi_changed(st, "📌 持仓变化快照（szi变化触发）")

        self.last_positions = cur
        self.save_cache()

    def summary_loop(self):
        while True:
            time.sleep(2)
            if not self.latest_state:
                continue
            now = time.time()
            if now - self.last_snapshot_check_ts >= SUMMARY_EVERY_SEC:
                self.maybe_send_snapshot_if_szi_changed(self.latest_state, "📊 持仓快照（定时检查：szi变化才发）")
                self.last_snapshot_check_ts = now
                self.save_cache()

    def load_cache(self) -> Dict[str, Any]:
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def save_cache(self) -> None:
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "user": self.user,
                        "last_positions": self.last_positions,
                        "last_snapshot_check_ts": self.last_snapshot_check_ts,
                        "last_sent_ts": self.last_sent_ts,
                        "last_sent_sig": list(self.last_sent_sig),
                    },
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
        except Exception as e:
            print("[CACHE SAVE ERR]", repr(e))


def main():
    mon = Monitor(HL_USER)

    def on_open(ws):
        ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "clearinghouseState", "user": HL_USER}}))

        # 启动先 HTTP 拉一次：保证立刻有快照（但仍遵循"只看 szi 变化"规则）
        try:
            st0 = fetch_http_state(HL_USER)
            mon.on_state(st0)
        except Exception as e:
            print("[INIT HTTP ERR]", repr(e))

        tg_send("✅ 监控启动：任何币 szi 变化才发快照（快照仅输出 szi 列表）；减仓/清仓/反手实时提醒。")
        threading.Thread(target=mon.summary_loop, daemon=True).start()

    def on_message(ws, message: str):
        try:
            msg = json.loads(message)
        except Exception:
            return
        if msg.get("channel") == "subscriptionResponse":
            return
        if msg.get("channel") == "clearinghouseState":
            data = msg.get("data")
            if DEBUG_WS:
                print("RAW_WS_DATA =", data)
            st = normalize_state(data)
            if isinstance(st, dict) and st:
                mon.on_state(st)

    def on_error(ws, error):
        print("[WS ERROR]", error)

    def on_close(ws, code, reason):
        print("[WS CLOSE]", code, reason)

    while True:
        ws = WebSocketApp(WS_URL, on_open=on_open, on_message=on_message, on_error=on_error, on_close=on_close)
        ws.run_forever(ping_interval=20, ping_timeout=10)
        time.sleep(3)


if __name__ == "__main__":
    main()
