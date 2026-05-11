import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import type { DigestData, DigestSignal } from "../api/client";
import { fetchDigest } from "../api/client";
import LoadingSpinner from "../components/LoadingSpinner";

const formatPrice = (n: number): string => {
  if (n === 0) return "$0";
  if (n < 1) return `$${n.toFixed(6)}`;
  if (n < 100) return `$${n.toFixed(4)}`;
  return `$${n.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
};

const formatPct = (entry: number, target: number): string => {
  if (entry <= 0) return "—";
  return `${(Math.abs(target - entry) / entry * 100).toFixed(1)}%`;
};

interface SignalCardProps {
  rank: number;
  sig: DigestSignal;
}

function SignalCard({ rank, sig }: SignalCardProps) {
  const rrColor = sig.rr >= 3 ? "text-emerald-400" : sig.rr >= 1.5 ? "text-yellow-400" : "text-slate-400";
  const modeBadge = sig.mode === "divergence" ? "bg-purple-500/15 text-purple-300" : "bg-blue-500/15 text-blue-300";

  return (
    <Link
      to={`/coin/${encodeURIComponent(sig.symbol)}`}
      className="block bg-slate-900/60 border border-slate-800 rounded-xl p-5 hover:border-slate-700 transition-colors"
    >
      <div className="flex items-start justify-between mb-4">
        <div className="flex items-center gap-3">
          <span className="text-2xl font-bold text-slate-500">#{rank}</span>
          <div>
            <div className="text-lg font-semibold text-slate-100">{sig.symbol}</div>
            <div className="flex items-center gap-2 mt-1">
              <span className={`text-xs px-2 py-0.5 rounded ${modeBadge}`}>
                {sig.mode}{sig.signal_type ? ` ${sig.signal_type}` : ""}
              </span>
              <span className="text-xs text-slate-500">score {sig.score.toFixed(2)}</span>
            </div>
          </div>
        </div>
        <div className="text-right">
          <div className={`text-xl font-bold ${rrColor}`}>R:R 1:{sig.rr.toFixed(1)}</div>
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-sm">
        <div>
          <div className="text-xs text-slate-500 mb-0.5">当前价</div>
          <div className="text-slate-200">{formatPrice(sig.price)}</div>
        </div>
        <div>
          <div className="text-xs text-slate-500 mb-0.5">入场区</div>
          <div className="text-slate-200">{formatPrice(sig.entry_price)}</div>
        </div>
        <div>
          <div className="text-xs text-red-400/70 mb-0.5">止损 ({formatPct(sig.entry_price, sig.stop_loss_price)})</div>
          <div className="text-red-300">{formatPrice(sig.stop_loss_price)}</div>
        </div>
        <div>
          <div className="text-xs text-emerald-400/70 mb-0.5">止盈 ({formatPct(sig.entry_price, sig.take_profit_price)})</div>
          <div className="text-emerald-300">{formatPrice(sig.take_profit_price)}</div>
        </div>
      </div>
    </Link>
  );
}

interface BtcRegimeCardProps {
  btc: DigestData["btc"];
}

function BtcRegimeCard({ btc }: BtcRegimeCardProps) {
  if (btc.price === null || btc.bullish === null) {
    return (
      <div className="bg-slate-900/60 border border-slate-800 rounded-xl p-5">
        <div className="text-slate-400">⚠️ BTC 数据获取失败,跳过 regime 判断</div>
      </div>
    );
  }
  const bg = btc.bullish ? "bg-emerald-500/10 border-emerald-500/30" : "bg-red-500/10 border-red-500/30";
  const badge = btc.bullish ? "bg-emerald-500/20 text-emerald-300" : "bg-red-500/20 text-red-300";
  return (
    <div className={`border rounded-xl p-5 ${bg}`}>
      <div className="flex items-center justify-between mb-3">
        <h2 className="text-base font-semibold text-slate-200">BTC 大盘 Regime</h2>
        <span className={`text-xs px-2 py-1 rounded font-medium ${badge}`}>
          {btc.bullish ? "🟢 牛市 (BTC > EMA)" : "🔴 熊市 (BTC < EMA)"}
        </span>
      </div>
      <div className="grid grid-cols-2 gap-4 text-sm">
        <div>
          <div className="text-xs text-slate-500 mb-0.5">BTC 价格</div>
          <div className="text-lg font-semibold text-slate-100">
            ${btc.price.toLocaleString(undefined, { maximumFractionDigits: 0 })}
          </div>
        </div>
        <div>
          <div className="text-xs text-slate-500 mb-0.5">EMA{btc.ema_period}</div>
          <div className="text-lg font-semibold text-slate-100">
            ${btc.ema?.toLocaleString(undefined, { maximumFractionDigits: 0 })}
          </div>
        </div>
      </div>
      {!btc.bullish && (
        <div className="mt-3 text-xs text-red-300 bg-red-500/10 rounded px-3 py-2">
          ⚠️ 熊市状态: 信号兑现率显著降低,建议观望或减半仓位
        </div>
      )}
    </div>
  );
}

export default function Digest() {
  const [data, setData] = useState<DigestData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [minRr, setMinRr] = useState("1.5");
  const [topN, setTopN] = useState("5");

  const load = (): void => {
    setLoading(true);
    setError(null);
    fetchDigest({ top: topN, min_rr: minRr })
      .then((d) => setData(d))
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (error) {
    return (
      <div className="text-center py-20 text-red-400">
        <p className="text-lg mb-2">加载失败</p>
        <p className="text-sm text-slate-500">{error}</p>
        <button
          onClick={load}
          className="mt-4 px-4 py-2 rounded-lg bg-blue-500/15 text-blue-400 text-sm hover:bg-blue-500/25 transition-colors"
        >
          重试
        </button>
      </div>
    );
  }

  if (loading || !data) return <LoadingSpinner />;

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-slate-100">每日晨报</h1>
          <p className="text-sm text-slate-400 mt-1">
            {data.is_today ? `今日扫描 ${data.date}` : `最近扫描 ${data.scan_label}`} ·
            accumulation + divergence 合并按 score 排序
          </p>
        </div>
        <div className="flex items-center gap-3">
          <label className="flex items-center gap-2 text-xs text-slate-400">
            R:R 门槛
            <input
              type="number"
              step="0.5"
              min="0"
              max="10"
              value={minRr}
              onChange={(e) => setMinRr(e.target.value)}
              className="w-16 bg-slate-900 border border-slate-800 rounded px-2 py-1 text-slate-200"
            />
          </label>
          <label className="flex items-center gap-2 text-xs text-slate-400">
            Top
            <input
              type="number"
              min="1"
              max="20"
              value={topN}
              onChange={(e) => setTopN(e.target.value)}
              className="w-14 bg-slate-900 border border-slate-800 rounded px-2 py-1 text-slate-200"
            />
          </label>
          <button
            onClick={load}
            className="px-3 py-1.5 rounded bg-blue-500/15 text-blue-400 text-xs hover:bg-blue-500/25"
          >
            刷新
          </button>
        </div>
      </header>

      <BtcRegimeCard btc={data.btc} />

      <div className="text-xs text-slate-500">
        过滤过程: 入库 {data.counts.raw} → 有效字段 {data.counts.valid_format} →
        R:R ≥ {data.min_rr} 后 {data.counts.after_rr_filter}
      </div>

      {data.signals.length === 0 ? (
        <div className="text-center py-12 text-slate-500 bg-slate-900/40 rounded-xl border border-slate-800">
          <p>无符合条件的信号</p>
          <p className="text-xs mt-2">调低 R:R 门槛或等待下一次扫描</p>
        </div>
      ) : (
        <div className="space-y-3">
          {data.signals.map((sig, i) => (
            <SignalCard key={`${sig.symbol}-${i}`} rank={i + 1} sig={sig} />
          ))}
        </div>
      )}

      <div className="bg-slate-900/40 border border-slate-800 rounded-xl p-5 text-sm space-y-2">
        <h3 className="font-semibold text-slate-200 mb-2">风控提醒</h3>
        <ul className="space-y-1.5 text-slate-400 text-xs list-disc pl-5">
          <li>
            <strong className="text-slate-300">持仓周期 ≤ 3 天</strong>
            （回测甜区: accumulation 3d 中位 +2.42%, divergence 3d 中位 +2.13%）
          </li>
          <li>触及 entry + 1.5×ATR 后, 止损上移到 entry + 0.5×ATR (锁盈)</li>
          <li>不要扛 14 天+, 期望转负</li>
          <li>熊市禁开多, 等 BTC 站回 EMA50 再恢复</li>
        </ul>
      </div>
    </div>
  );
}
