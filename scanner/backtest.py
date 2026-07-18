"""回测引擎 — e0v1e / smc 两种模式。

与旧版（固定 1d/3d/7d 持有期统计）的关键差异：按策略真实出场规则
逐 bar 模拟（E0V1E 的 fastk 获利了结 + 跟踪止盈 + cci 早停；SMC 的
SL/TP bracket），胜率与平均收益以模拟出场为准；固定持有期收益仅作
对照参考。
"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from tabulate import tabulate

MODE_E0V1E = "e0v1e"
MODE_SMC = "smc"
MODE_MACD = "macd"
VALID_MODES = (MODE_E0V1E, MODE_SMC, MODE_MACD)

# 固定持有期对照（单位：bar 数 → 标签），按模式的时间框架换算
TF_BARS_PER_HOUR = {"5m": 12, "15m": 4, "30m": 2, "1h": 1}


def e0v1e_horizons(timeframe: str) -> dict[str, int]:
    """按 e0v1e 实际时间框架换算 1h/4h/24h 对照周期的 bar 数。"""
    per_hour = TF_BARS_PER_HOUR.get(timeframe, 1)
    return {"1h": max(1, per_hour), "4h": 4 * per_hour, "24h": 24 * per_hour}


SMC_HORIZONS = {"1d": 6, "3d": 18, "7d": 42}         # 4h bar
MACD_HORIZONS = {"3d": 3, "7d": 7, "14d": 14}        # 日线 bar


@dataclass
class ExitSim:
    exit_idx: int          # 相对入场 bar 的偏移（1-based，入场 bar 为 0）
    exit_price: float
    exit_reason: str       # fastk_profit | trailing | cci_loss | stop_loss | take_profit | time | no_data
    return_pct: float


@dataclass
class BacktestHit:
    symbol: str
    detect_date: str
    score: float
    signal_type: str = ""
    mode: str = MODE_E0V1E
    exit_reason: str = ""
    exit_return: float | None = None
    bars_held: int = 0
    returns: dict[str, float | None] = field(default_factory=dict)
    extras: dict = field(default_factory=dict)


# ─── 出场模拟 ────────────────────────────────────────────────────────────

def simulate_e0v1e_exit(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    fastk: np.ndarray,
    cci_arr: np.ndarray,
    entry_price: float,
    cfg: dict,
) -> ExitSim:
    """E0V1E 出场逐 bar 模拟（只做多）。

    输入序列从入场后第一根 bar 开始（不含入场 bar）。
    每 bar 判定顺序与原版 freqtrade 实现一致：
      1. 硬止损（盘中 low 触发）
      2. 跟踪止盈（峰值涨幅 ≥ offset 后启动，从峰值回撤 trailing_pct 触发）
      3. fastk > sell_fastk 且盈利 → 收盘获利了结
      4. cci > cci_loss_threshold 且收益 > cci_loss_min_profit → 收盘早停
      5. max_hold_bars 到期按收盘离场
    """
    hard_sl = entry_price * (1 - cfg["hard_stop_loss"])
    offset_price = entry_price * (1 + cfg["trailing_offset"])
    n = min(len(highs), len(lows), len(closes), cfg["max_hold_bars"])
    if n == 0:
        return ExitSim(0, entry_price, "no_data", 0.0)

    peak = entry_price
    for i in range(n):
        if lows[i] <= hard_sl:
            return ExitSim(i + 1, hard_sl, "stop_loss", (hard_sl - entry_price) / entry_price)
        peak = max(peak, highs[i])
        if peak >= offset_price:
            trail_stop = peak * (1 - cfg["trailing_pct"])
            if lows[i] <= trail_stop:
                return ExitSim(i + 1, trail_stop, "trailing", (trail_stop - entry_price) / entry_price)
        close = closes[i]
        profit = (close - entry_price) / entry_price
        if profit > 0 and fastk[i] > cfg["sell_fastk"]:
            return ExitSim(i + 1, close, "fastk_profit", profit)
        if profit > cfg["cci_loss_min_profit"] and cci_arr[i] > cfg["cci_loss_threshold"]:
            return ExitSim(i + 1, close, "cci_loss", profit)
    exit_price = closes[n - 1]
    return ExitSim(n, exit_price, "time", (exit_price - entry_price) / entry_price)


def simulate_bracket_exit(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    max_hold_bars: int,
    is_short: bool = False,
) -> ExitSim:
    """SL/TP bracket 出场模拟。同一根 bar 双触发按保守（先止损）计。"""
    n = min(len(highs), len(lows), len(closes), max_hold_bars)
    if n == 0:
        return ExitSim(0, entry_price, "no_data", 0.0)
    for i in range(n):
        if not is_short:
            if lows[i] <= stop_loss:
                return ExitSim(i + 1, stop_loss, "stop_loss", (stop_loss - entry_price) / entry_price)
            if highs[i] >= take_profit:
                return ExitSim(i + 1, take_profit, "take_profit", (take_profit - entry_price) / entry_price)
        else:
            if highs[i] >= stop_loss:
                return ExitSim(i + 1, stop_loss, "stop_loss", (entry_price - stop_loss) / entry_price)
            if lows[i] <= take_profit:
                return ExitSim(i + 1, take_profit, "take_profit", (entry_price - take_profit) / entry_price)
    exit_price = closes[n - 1]
    ret = (exit_price - entry_price) / entry_price
    return ExitSim(n, exit_price, "time", ret if not is_short else -ret)


def _fixed_horizon_returns(
    closes: np.ndarray, base_idx: int, horizons: dict[str, int], is_short: bool = False
) -> dict[str, float | None]:
    n = len(closes)
    base = closes[base_idx]
    out: dict[str, float | None] = {}
    for label, bars in horizons.items():
        j = base_idx + bars
        if j < n:
            r = (closes[j] - base) / base
            out[label] = -r if is_short else r
        else:
            out[label] = None
    return out


def _build_btc_allow(
    klines: dict[str, pd.DataFrame], gate_cfg: dict,
) -> pd.Series | None:
    """预计算 BTC 逐 bar 放行方向，索引为时间戳（供 searchsorted asof 查询）。"""
    from scanner.btc_gate import precompute_btc_allow

    btc_df = klines.get("BTC/USDT")
    if btc_df is None:
        btc_df = klines.get("BTCUSDT")
    if btc_df is None:
        return None
    allow = precompute_btc_allow(btc_df, gate_cfg)
    return pd.Series(allow.values, index=pd.to_datetime(btc_df["timestamp"]).values)


# ─── e0v1e 回测（向量化入场 + 冷却期去重） ────────────────────────────────

def _run_e0v1e_backtest(
    klines: dict[str, pd.DataFrame], config: dict,
) -> list[BacktestHit]:
    from scanner.e0v1e_detector import DEFAULT_CFG, compute_e0v1e_indicators, entry_mask, _sort_score

    e_cfg = {**DEFAULT_CFG, **(config.get("e0v1e") or {})}
    horizons = e0v1e_horizons(e_cfg.get("timeframe", "1h"))
    gate_cfg = config.get("btc_gate") or {}
    gate_enabled = gate_cfg.get("enabled", True)

    btc_allow = _build_btc_allow(klines, gate_cfg) if gate_enabled else None

    hits: list[BacktestHit] = []
    for symbol, df in klines.items():
        if len(df) < 60:
            continue
        ind = compute_e0v1e_indicators(df, e_cfg)
        buy_1, buy_new = entry_mask(ind, e_cfg)
        mask = (buy_1 | buy_new).values
        closes = ind["close"].values.astype(float)
        highs = ind["high"].values.astype(float)
        lows = ind["low"].values.astype(float)
        fastk = ind["fastk"].values.astype(float)
        cci_arr = ind["cci"].values.astype(float)
        ts = pd.to_datetime(ind["timestamp"]).values
        n = len(ind)

        cooldown = int(e_cfg["cooldown_bars"])
        last_entry = -cooldown
        for i in np.flatnonzero(mask):
            if i - last_entry < cooldown or i >= n - 1:
                continue
            if btc_allow is not None:
                # 找信号时点之前最近的 BTC bar 状态（asof 语义，避免前视）
                pos = btc_allow.index.searchsorted(ts[i], side="right") - 1
                if pos >= 0 and btc_allow.iloc[pos] in ("short", "none"):
                    continue
            last_entry = i
            entry = closes[i]
            sim = simulate_e0v1e_exit(
                highs[i + 1:], lows[i + 1:], closes[i + 1:],
                fastk[i + 1:], cci_arr[i + 1:], entry, e_cfg,
            )
            tag = "buy_1" if buy_1.iloc[i] else "buy_new"
            score, _ = _sort_score(ind.iloc[i], tag, e_cfg)   # 与扫描一致的超卖深度排序分
            hits.append(BacktestHit(
                symbol=symbol,
                detect_date=str(pd.Timestamp(ts[i])),
                score=score,
                signal_type=tag,
                mode=MODE_E0V1E,
                exit_reason=sim.exit_reason,
                exit_return=sim.return_pct if sim.exit_reason != "no_data" else None,
                bars_held=sim.exit_idx,
                returns=_fixed_horizon_returns(closes, i, horizons),
            ))
    return hits


# ─── smc 回测（单遍：自行检测 OB 首次回踩入场时点） ──────────────────────

def _run_smc_backtest(
    klines: dict[str, pd.DataFrame], config: dict,
) -> list[BacktestHit]:
    """SMC 单遍回测。

    注意 smc.ob 的 MitigatedIndex 语义是「OB 被击穿失效」的时刻
    （bullish: low<Bottom；bearish: high>Top；未击穿=0 而非 NaN），
    不是「首次触及」——不能当入场时点用（旧实现因此在支撑跌破/阻力
    突破的瞬间反向入场，做多胜率归零）。回踩时点自行检测：
    价格从区外首次进入 OB 区间、且当根未穿透对侧。无前视保障：
      - 要求 触及bar - OB形成bar ≥ swing_length（swing 需要右侧确认）；
      - 结构确认用 BrokenIndex（价格实际突破时点），且早于触及 bar。
    """
    from scanner.smc_detector import DEFAULT_CFG, MIN_BARS, SIGNAL_TYPE_LONG, SIGNAL_TYPE_SHORT
    from smartmoneyconcepts import smc

    s_cfg = {**DEFAULT_CFG, **(config.get("smc") or {})}
    gate_cfg = config.get("btc_gate") or {}
    gate_enabled = gate_cfg.get("enabled", True)
    swing_length = int(s_cfg["swing_length"])
    lookback = int(s_cfg["structure_lookback"])
    rr = float(s_cfg["rr"])
    sl_buffer = float(s_cfg["sl_buffer"])
    min_sl_dist = float(s_cfg["min_sl_dist"])
    max_hold = int(s_cfg.get("max_hold_bars", 42))      # 4h×42=7天
    dedup_gap = int(s_cfg.get("dedup_gap", 12))
    choch_score = float(s_cfg["choch_score"])
    bos_score = float(s_cfg["bos_score"])
    ob_score = float(s_cfg["ob_score"])
    fvg_bonus = float(s_cfg["fvg_bonus"])

    btc_allow = _build_btc_allow(klines, gate_cfg) if gate_enabled else None

    hits: list[BacktestHit] = []
    for symbol, df in klines.items():
        n = len(df)
        if n < MIN_BARS + 1:
            continue
        ohlc = df[["open", "high", "low", "close", "volume"]].astype(float).reset_index(drop=True)
        closes = ohlc["close"].values
        highs = ohlc["high"].values
        lows = ohlc["low"].values
        ts = pd.to_datetime(df["timestamp"]).values
        try:
            shl = smc.swing_highs_lows(ohlc, swing_length=swing_length)
            bc = smc.bos_choch(ohlc, shl)
            obs = smc.ob(ohlc, shl)
            fvgs = smc.fvg(ohlc)
        except Exception:
            continue

        # 结构确认事件（按实际突破时点排序）
        events: list[tuple[int, int, str]] = []
        for kind in ("BOS", "CHOCH"):
            col = bc[kind]
            for idx in col.dropna().index:
                broken = bc["BrokenIndex"].iloc[idx]
                if pd.notna(broken):
                    events.append((int(broken), int(col.iloc[idx]), kind))
        if not events:
            continue
        events.sort()

        # FVG 行（形成 index, 方向, 上沿, 下沿）——供评分的 FVG 叠加判定
        fvg_rows: list[tuple[int, int, float, float]] = []
        for fidx in fvgs.index:
            fv = fvgs["FVG"].iloc[fidx]
            if pd.notna(fv):
                fvg_rows.append((int(fidx), int(fv),
                                 float(fvgs["Top"].iloc[fidx]),
                                 float(fvgs["Bottom"].iloc[fidx])))

        # 候选入场：每个 OB「从区外首次回踩进入区间」的 bar（自行检测，
        # 不用 MitigatedIndex——那是击穿失效时刻）。
        candidates: list[tuple[int, int, float, float, str]] = []
        ob_rows = obs[obs["OB"].notna()]
        for ob_idx in ob_rows.index:
            direction = int(ob_rows.at[ob_idx, "OB"])
            ob_top = float(ob_rows.at[ob_idx, "Top"])
            ob_bottom = float(ob_rows.at[ob_idx, "Bottom"])
            if direction == 1:
                entered = (lows[1:] <= ob_top) & (lows[:-1] > ob_top)
            else:
                entered = (highs[1:] >= ob_bottom) & (highs[:-1] < ob_bottom)
            touch_idxs = np.flatnonzero(entered) + 1
            # swing 需要右侧 swing_length 根确认，之前 OB 不可见（防前视）
            touch_idxs = touch_idxs[
                (touch_idxs >= int(ob_idx) + swing_length) & (touch_idxs < n - 1)
            ]
            if touch_idxs.size == 0:
                continue
            i = int(touch_idxs[0])
            # 触及当根即穿透对侧（插针扫穿或收盘破位）→ 回踩失败，丢弃
            if direction == 1 and (lows[i] < ob_bottom or closes[i] < ob_bottom):
                continue
            if direction == -1 and (highs[i] > ob_top or closes[i] > ob_top):
                continue
            # 同方向结构确认需在触及前 lookback 根内发生
            confirmed = [e for e in events if e[0] <= i and i - e[0] <= lookback and e[1] == direction]
            if not confirmed:
                continue
            broken_i, _colidx, kind = confirmed[-1]
            candidates.append((i, direction, ob_top, ob_bottom, kind, i - broken_i))
        candidates.sort()

        last_hit = -dedup_gap
        for i, direction, ob_top, ob_bottom, kind, struct_age in candidates:
            if i - last_hit < dedup_gap:
                continue
            if btc_allow is not None:
                pos = btc_allow.index.searchsorted(ts[i], side="right") - 1
                if pos >= 0:
                    a = btc_allow.iloc[pos]
                    if a == "none":
                        continue
                    if (direction == 1 and a == "short") or (direction == -1 and a == "long"):
                        continue
            # 信号在回踩 bar 收盘后才产生，按该 bar 收盘价市价入场（与扫描口径一致）
            entry = closes[i]
            if direction == 1:
                sl = ob_bottom * (1 - sl_buffer)
                tp = entry + rr * (entry - sl)
                sig_type, is_short = SIGNAL_TYPE_LONG, False
            else:
                sl = ob_top * (1 + sl_buffer)
                tp = entry - rr * (sl - entry)
                sig_type, is_short = SIGNAL_TYPE_SHORT, True
            if tp <= 0:
                continue
            if abs(sl - entry) / entry < min_sl_dist:   # 薄止损信号过滤（与扫描一致）
                continue
            last_hit = i

            # FVG 叠加：i 之前形成、同向、未回补(==0)或本根触及(==i)、与 OB 区间重叠
            has_fvg = False
            for fidx, fdir, f_top, f_bottom in fvg_rows:
                if fidx > i or fdir != direction:
                    continue
                mit = fvgs["MitigatedIndex"].iloc[fidx]
                mit = 0 if pd.isna(mit) else int(mit)
                if mit not in (0, i):
                    continue
                if f_bottom <= ob_top and f_top >= ob_bottom:
                    has_fvg = True
                    break
            # 与 smc_detector._sort 一致的真实评分：结构分 × 新鲜度 + OB + FVG
            kind_score = choch_score if kind == "CHOCH" else bos_score
            freshness = max(0.0, 1.0 - struct_age / max(1, lookback))
            score = min(1.0, kind_score * (0.5 + 0.5 * freshness)
                        + ob_score + (fvg_bonus if has_fvg else 0.0))

            sim = simulate_bracket_exit(
                highs[i + 1:], lows[i + 1:], closes[i + 1:],
                entry_price=entry,
                stop_loss=sl,
                take_profit=tp,
                max_hold_bars=max_hold,
                is_short=is_short,
            )
            hits.append(BacktestHit(
                symbol=symbol,
                detect_date=str(pd.Timestamp(ts[i])),
                score=round(score, 4),
                signal_type=sig_type,
                mode=MODE_SMC,
                exit_reason=sim.exit_reason,
                exit_return=sim.return_pct if sim.exit_reason != "no_data" else None,
                bars_held=sim.exit_idx,
                returns=_fixed_horizon_returns(closes, i, SMC_HORIZONS, is_short=is_short),
                extras={"structure": kind, "ob_top": ob_top, "ob_bottom": ob_bottom},
            ))
    return hits


# ─── 顶层入口 ────────────────────────────────────────────────────────────

# ─── macd 回测（向量化入场 + SMA20 生死线出场） ─────────────────────────────

def simulate_macd_exit(
    closes: np.ndarray, sma20: np.ndarray, opens: np.ndarray,
    entry_price: float, max_hold_bars: int,
) -> ExitSim:
    """做多 SMA20 生死线出场：收盘跌破 SMA20 → 次日开盘出场；超时按末根收盘。
    入参均为入场 bar 之后（i+1 起）的前向切片。"""
    n = min(len(closes), len(sma20), len(opens), max_hold_bars)
    if n == 0:
        return ExitSim(0, entry_price, "no_data", 0.0)
    for k in range(n):
        if closes[k] < sma20[k]:
            if k + 1 < len(opens):
                px, idx = float(opens[k + 1]), k + 2
            else:
                px, idx = float(closes[k]), k + 1
            return ExitSim(idx, px, "sma_break", (px - entry_price) / entry_price)
    px = float(closes[n - 1])
    return ExitSim(n, px, "time", (px - entry_price) / entry_price)


def _run_macd_backtest(
    klines: dict[str, pd.DataFrame], config: dict,
) -> list[BacktestHit]:
    from scanner.macd_detector import (
        DEFAULT_CFG, MIN_BARS, SIGNAL_TYPE_LONG,
        compute_macd_indicators, entry_mask, _macd_score,
    )

    m_cfg = {**DEFAULT_CFG, **(config.get("macd") or {})}
    gate_cfg = config.get("btc_gate") or {}
    gate_enabled = gate_cfg.get("enabled", True)
    cooldown = int(m_cfg.get("cooldown_bars", 5))
    max_hold = int(m_cfg.get("max_hold_bars", 60))

    btc_allow = _build_btc_allow(klines, gate_cfg) if gate_enabled else None

    hits: list[BacktestHit] = []
    for symbol, df in klines.items():
        if len(df) < MIN_BARS + 1:
            continue
        ind = compute_macd_indicators(df, m_cfg)
        mask = entry_mask(ind, m_cfg).values
        closes = ind["close"].values.astype(float)
        opens = ind["open"].values.astype(float)
        sma20 = ind["sma20"].values.astype(float)
        ts = pd.to_datetime(ind["timestamp"]).values
        n = len(ind)

        last_entry = -cooldown
        for i in np.flatnonzero(mask):
            if i - last_entry < cooldown or i >= n - 1:
                continue
            if btc_allow is not None:
                pos = btc_allow.index.searchsorted(ts[i], side="right") - 1
                if pos >= 0 and btc_allow.iloc[pos] in ("short", "none"):
                    continue
            last_entry = i
            entry = closes[i]
            sim = simulate_macd_exit(
                closes[i + 1:], sma20[i + 1:], opens[i + 1:], entry, max_hold,
            )
            score, _ = _macd_score(ind.iloc[i], m_cfg)
            hits.append(BacktestHit(
                symbol=symbol,
                detect_date=str(pd.Timestamp(ts[i])),
                score=score,
                signal_type=SIGNAL_TYPE_LONG,
                mode=MODE_MACD,
                exit_reason=sim.exit_reason,
                exit_return=sim.return_pct if sim.exit_reason != "no_data" else None,
                bars_held=sim.exit_idx,
                returns=_fixed_horizon_returns(closes, i, MACD_HORIZONS),
            ))
    return hits


def run_backtest(
    klines: dict[str, pd.DataFrame],
    config: dict,
    mode: str = MODE_E0V1E,
) -> list[BacktestHit]:
    if mode == MODE_E0V1E:
        return _run_e0v1e_backtest(klines, config)
    if mode == MODE_SMC:
        return _run_smc_backtest(klines, config)
    if mode == MODE_MACD:
        return _run_macd_backtest(klines, config)
    raise ValueError(f"unknown backtest mode: {mode}; valid={VALID_MODES}")


# ─── 统计与格式化 ────────────────────────────────────────────────────────

def _exit_stats(hits: list[BacktestHit]) -> dict:
    rets = np.array([h.exit_return for h in hits if h.exit_return is not None])
    if len(rets) == 0:
        return {"count": 0}
    wins = rets[rets > 0]
    losses = rets[rets <= 0]
    profit_factor = (
        float(wins.sum() / abs(losses.sum())) if len(losses) and losses.sum() != 0 else float("inf")
    )
    return {
        "count": int(len(rets)),
        "win_rate": float(np.mean(rets > 0)),
        "mean": float(np.mean(rets)),
        "median": float(np.median(rets)),
        "profit_factor": round(profit_factor, 3),
        "avg_bars_held": float(np.mean([h.bars_held for h in hits if h.exit_return is not None])),
        "max": float(np.max(rets)),
        "min": float(np.min(rets)),
    }


def compute_stats(hits: list[BacktestHit]) -> dict:
    """出场模拟统计（主）+ 按出场原因分组 + 固定持有期对照。"""
    by_reason: dict[str, list[BacktestHit]] = {}
    for h in hits:
        by_reason.setdefault(h.exit_reason or "unknown", []).append(h)

    labels: list[str] = []
    for h in hits:
        for k in h.returns:
            if k not in labels:
                labels.append(k)
    horizon = {}
    for label in labels:
        vals = np.array([h.returns[label] for h in hits if h.returns.get(label) is not None])
        if len(vals) == 0:
            horizon[label] = {"count": 0}
            continue
        horizon[label] = {
            "count": int(len(vals)),
            "win_rate": float(np.mean(vals > 0)),
            "mean": float(np.mean(vals)),
            "median": float(np.median(vals)),
        }

    return {
        "total_hits": len(hits),
        "exit": _exit_stats(hits),
        "by_exit_reason": {k: _exit_stats(v) for k, v in sorted(by_reason.items())},
        "horizon": horizon,
    }


def split_hits_by_median_date(hits: list[BacktestHit]) -> tuple[list[BacktestHit], list[BacktestHit]]:
    """按检测日期中位数分前后两段（简易样本外对照）。"""
    if len(hits) < 2:
        return hits, []
    dated = sorted(hits, key=lambda h: h.detect_date)
    mid = len(dated) // 2
    return dated[:mid], dated[mid:]


def format_stats(stats: dict) -> str:
    lines = [f"总命中次数: {stats['total_hits']}", ""]

    e = stats["exit"]
    lines.append("=== 出场模拟统计（按策略真实出场规则） ===")
    lines.append("")
    if e.get("count", 0) == 0:
        lines.append("(无有效出场样本)")
    else:
        lines.append(tabulate([[
            e["count"], f"{e['win_rate']:.1%}", f"{e['mean']:.2%}", f"{e['median']:.2%}",
            e["profit_factor"], f"{e['avg_bars_held']:.0f}", f"{e['max']:.2%}", f"{e['min']:.2%}",
        ]], headers=["样本数", "胜率", "平均收益", "中位数", "盈亏比", "平均持仓bar", "最大收益", "最大亏损"],
            tablefmt="simple"))
    lines.append("")

    lines.append("=== 按出场原因 ===")
    lines.append("")
    table = []
    for reason, s in stats["by_exit_reason"].items():
        if s.get("count", 0) == 0:
            continue
        table.append([
            reason, s["count"], f"{s['win_rate']:.1%}", f"{s['mean']:.2%}",
            f"{s['avg_bars_held']:.0f}",
        ])
    lines.append(tabulate(table, headers=["出场原因", "样本数", "胜率", "平均收益", "平均持仓bar"],
                          tablefmt="simple"))
    lines.append("")

    lines.append("=== 固定持有期对照 ===")
    lines.append("")
    table = []
    for label, s in stats["horizon"].items():
        if s.get("count", 0) == 0:
            continue
        table.append([label, s["count"], f"{s['win_rate']:.1%}", f"{s['mean']:.2%}", f"{s['median']:.2%}"])
    lines.append(tabulate(table, headers=["周期", "样本数", "胜率", "平均收益", "中位数"], tablefmt="simple"))
    lines.append("")
    return "\n".join(lines)
