#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Interrogazione e classifica dei trader a partire da una scansione.

Dato uno `scan_id` (per default l'ultimo) lo script:

1. **esclude i trader troppo recenti** (`--min-settled-days`, es. 180/365);
2. **filtra il rischio** (`--max-mdd`, `--min-win-rate`, `--min-trades`);
3. **filtra il rendimento** (`--min-roi-30`, `--min-roi-90`, `--min-copier-profit`);
4. calcola uno **score 0-100** combinando guadagno, rischio, trend, solidita' e anzianita'.

Lo score e' una media pesata di percentile *all'interno della selezione*: ogni
metrica viene convertita in un rango percentile (0 = peggiore, 1 = migliore)
rispetto agli altri trader che passano i filtri, quindi i cinque componenti
vengono pesati. Cosi' un ROI del 900% non schiaccia tutto il resto.

Componenti
    gain        ROI 30g, ROI 90g, profitto dei copiatori, profitto totale
    risk        drawdown 30g e 90g (invertiti)
    trend       forma della curva ROI nel tempo (vedi sotto)
    solidity    win rate e numero di trade (significativita' statistica)
    maturity    anzianita' del conto in giorni

Il componente **trend** risponde a "ROI in crescita costante anche con qualche
discesa" e nasce dalla serie giornaliera del ROI cumulato (tabella
`trader_series`):

    slope             pendenza della retta di regressione (punti % al giorno)
    r2                quanto la crescita e' lineare e costante, non a strappi
    pos_ratio         quota di giornate in rialzo
    curve_dd          discesa massima dalla vetta precedente (le "discese")
    underwater_ratio  quota di tempo passata sotto un massimo precedente
    roi_gap           coerenza fra ROI a 30 e 90 giorni

Preset di pesi: --preset safe | balanced | trend | aggressive.

Esempi
------
    python rank_traders.py --preset trend --min-settled-days 180 --include-agents
    python rank_traders.py --preset safe --top 15 --full --explain 3 --include-agents
    python rank_traders.py --curve 1          # grafico della curva ROI
    python rank_traders.py --export-csv selezione.csv
    python rank_traders.py --interactive
    python rank_traders.py --preset trend --top 10 --curve 1
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import logging
import os
import shlex
import sys
from datetime import datetime, timezone
from typing import Any

from bitget_store import DEFAULT_DB, TraderStore

LOG = logging.getLogger("rank_traders")

PRESETS: dict[str, dict[str, float]] = {
    "safe": {"gain": 0.20, "risk": 0.30, "trend": 0.20, "solidity": 0.20, "maturity": 0.10},
    "balanced": {"gain": 0.30, "risk": 0.25, "trend": 0.20, "solidity": 0.15, "maturity": 0.10},
    # Pensato per "ROI in crescita costante anche con qualche discesa":
    # il trend pesa quasi la meta' dello score.
    "trend": {"gain": 0.20, "risk": 0.15, "trend": 0.45, "solidity": 0.10, "maturity": 0.10},
    "aggressive": {"gain": 0.50, "risk": 0.15, "trend": 0.20, "solidity": 0.10, "maturity": 0.05},
     "test": {"gain": 0.01 ,"risk": 0.01, "trend": 0.0, "solidity": 0.0, "maturity": 0.00},
}

WEIGHT_KEYS = ("gain", "risk", "trend", "solidity", "maturity")

DEFAULTS: dict[str, Any] = {
    "scan": 0,               # 0 = ultima scansione
    "preset": "balanced",
    "weights": None,         # "gain,risk,solidity,maturity"
    "min_settled_days": 0,#30
    "max_mdd": 30.0,
    "min_aum": 1000.0,
    "min_trades": 0,
    "min_win_rate": 0.0,
    "min_roi_30": 0.0,
    "min_roi_90": None,
    "min_copier_profit": 0.0,
    "min_copiers": 0,
    "max_appearances_only": False,
    "top": 20,
    "full": False,
    "include_agents": False,
    "spark_width": 22,
}


# --------------------------------------------------------------------------
# costruzione del dataset
# --------------------------------------------------------------------------
QUERY = """
SELECT t.trader_uid, t.nick_name, t.grade, t.copiers, t.max_copiers,
       t.roi_pct, t.mdd_pct, t.total_profit, t.copier_profit, t.aum,
       t.pnl_30d, t.trade_frequency, t.labels, t.open_symbols,
       t.settled_days, t.settled_at, t.total_equity, t.profit_share_pct,
       t.roi_all_pct, t.mdd_all_pct, t.total_profit_all, t.total_copiers,
       t.enriched_at, t.enrich_status, t.trader_type,
       m.merge_score, m.rank_total_profit, m.rank_copier_profit, m.rank_roi,
       m.appearances, m.best_rank,
       c7.roi_pct AS roi_7, c7.mdd_pct AS mdd_7, c7.winning_rate AS win_7,
       c7.profit_trades AS wins_7, c7.loss_trades AS losses_7, c7.total_trades AS trades_7,
       c30.roi_pct AS roi_30c, c30.mdd_pct AS mdd_30c, c30.winning_rate AS win_30,
       c30.profit_trades AS wins_30, c30.loss_trades AS losses_30, c30.total_trades AS trades_30,
       c30.profit AS profit_30, c30.total_follow_profit AS copier_profit_30,
       c30.aum AS aum_30, c30.trade_frequency AS freq_30,
       c90.roi_pct AS roi_90, c90.mdd_pct AS mdd_90, c90.winning_rate AS win_90,
       c90.profit_trades AS wins_90, c90.loss_trades AS losses_90, c90.total_trades AS trades_90,
       c90.profit AS profit_90, c90.total_follow_profit AS copier_profit_90,
       c90.aum AS aum_90, c90.trade_frequency AS freq_90,
       COALESCE(c90.slope, c30.slope, c7.slope) AS slope,
       COALESCE(c90.r2, c30.r2, c7.r2) AS r2,
       COALESCE(c90.pos_ratio, c30.pos_ratio, c7.pos_ratio) AS pos_ratio,
       COALESCE(c90.curve_dd, c30.curve_dd, c7.curve_dd) AS curve_dd,
       COALESCE(c90.underwater_ratio, c30.underwater_ratio, c7.underwater_ratio) AS underwater_ratio,
       COALESCE(c90.up_down_ratio, c30.up_down_ratio, c7.up_down_ratio) AS up_down_ratio,
       COALESCE(c90.down_streak, c30.down_streak, c7.down_streak) AS down_streak,
       COALESCE(c90.up_days, c30.up_days, c7.up_days) AS up_days,
       COALESCE(c90.down_days, c30.down_days, c7.down_days) AS down_days,
       COALESCE(c90.last30_gain, c30.last30_gain, c7.last30_gain) AS last30_gain,
       COALESCE(c90.points, c30.points, c7.points) AS trend_points,
       COALESCE(c90.cycle_days, c30.cycle_days, c7.cycle_days) AS trend_cycle
FROM trader_merged m
JOIN traders t USING (trader_uid)
LEFT JOIN trader_cycles c7  ON c7.trader_uid  = t.trader_uid AND c7.cycle_days  = 7
LEFT JOIN trader_cycles c30 ON c30.trader_uid = t.trader_uid AND c30.cycle_days = 30
LEFT JOIN trader_cycles c90 ON c90.trader_uid = t.trader_uid AND c90.cycle_days = 90
WHERE m.scan_id = ?
"""


def _value(row: dict[str, Any], key: str, fallback: str | None = None) -> float | None:
    """Primo valore non nullo (di solito ciclo arricchito, altrimenti leaderboard)."""
    for candidate in (key, fallback):
        if not candidate:
            continue
        value = row.get(candidate)
        if value is not None:
            return float(value)
    return None


def build_dataset(store: TraderStore, scan_id: int) -> list[dict[str, Any]]:
    rows = store.export_rows(QUERY, (scan_id,))
    for row in rows:
        # ROI/MDD 30g: dal ciclo arricchito, altrimenti dalla leaderboard pubblica.
        row["r30"] = _value(row, "roi_30c", "roi_pct")
        row["d30"] = _value(row, "mdd_30c", "mdd_pct")
        row["r90"] = _value(row, "roi_90")
        row["d90"] = _value(row, "mdd_90")
        row["r7"] = _value(row, "roi_7")
        row["d7"] = _value(row, "mdd_7")
        row["win"] = _value(row, "win_30")
        row["trades"] = _value(row, "trades_30")
        row["copier_profit_h"] = _value(row, "copier_profit_30", "copier_profit")
        row["mdd_max"] = max(v for v in (row["d30"], row["d90"], row["d7"]) if v is not None) if any(
            v is not None for v in (row["d30"], row["d90"], row["d7"])
        ) else None
        row["roi_gap"] = (
            abs(row["r90"] - row["r30"]) if row["r90"] is not None and row["r30"] is not None else None
        )
        # Componenti di trend (segno invertito: piu' basso = meglio).
        row["neg_curve_dd"] = -row["curve_dd"] if row.get("curve_dd") is not None else None
        row["neg_underwater"] = (
            -row["underwater_ratio"] if row.get("underwater_ratio") is not None else None
        )
        # Discesa massima rapportata al guadagno finale: dice quanto del
        # risultato e' stato restituito al mercato nel momento peggiore.
        row["dip_ratio"] = (
            row["curve_dd"] / max(abs(row["r90"]), 5.0)
            if row.get("curve_dd") is not None and row.get("r90") is not None
            else None
        )
    return rows


# --------------------------------------------------------------------------
# filtri
# --------------------------------------------------------------------------
def apply_filters(rows: list[dict[str, Any]], params: dict[str, Any], notes: list[str]) -> list[dict[str, Any]]:
    has_settled = any(row.get("settled_days") is not None for row in rows)
    min_days = params["min_settled_days"]
    if min_days and not has_settled:
        notes.append(
            "anzianita' non disponibile: esegui enrich_bitget.py per attivare --min-settled-days"
        )
    elif min_days:
        notes.append(f"esclusi i trader con meno di {min_days} giorni di attivita'")

    min_roi_90 = params["min_roi_90"]
    if min_roi_90 is not None and not any(row["r90"] is not None for row in rows):
        notes.append("ROI 90g non disponibile: esegui enrich_bitget.py (--cycles 90)")
        min_roi_90 = None

    # Win rate e numero di trade arrivano solo dall'arricchimento: senza di
    # essi i filtri corrispondenti scarterebbero qualsiasi trader.
    min_trades = params["min_trades"]
    min_win_rate = params["min_win_rate"]
    if min_trades and not any(row["trades"] is not None for row in rows):
        notes.append("numero di trade non disponibile: filtro --min-trades ignorato")
        min_trades = 0
    if min_win_rate and not any(row["win"] is not None for row in rows):
        notes.append("win rate non disponibile: filtro --min-win-rate ignorato")
        min_win_rate = 0.0

    selected = []
    agents = 0
    for row in rows:

        # trader_type 1 = elite trader con profilo e storico consultabili;
        # gli altri (agent AI) non espongono dati di performance.
        '''
        if not params["include_agents"] and row.get("trader_type") not in (None, 1):
            agents += 1
            continue
            '''
        '''
        if min_days and has_settled:
            days = row.get("settled_days")
            if days is None or days < min_days:
                continue
                '''

        if params["max_mdd"] is not None and row["mdd_max"] is not None and row["mdd_max"] > params["max_mdd"]:
            continue

        aum = _value(row, "aum_30", "aum")
        if params["min_aum"] and (aum is None or aum < params["min_aum"]):
            continue

        if min_trades and (row["trades"] is None or row["trades"] < min_trades):
            continue
        '''
        if min_win_rate and (row["win"] is None or row["win"] < min_win_rate):
            continue
        if params["min_roi_30"] is not None and (row["r30"] is None or row["r30"] < params["min_roi_30"]):
            continue
        if min_roi_90 is not None and (row["r90"] is None or row["r90"] < min_roi_90):
            continue
        if params["min_copier_profit"] and (
            row["copier_profit_h"] is None or row["copier_profit_h"] < params["min_copier_profit"]
        ):
            continue
        if params["min_copiers"] and (row["copiers"] is None or row["copiers"] < params["min_copiers"]):
            continue
            '''
        selected.append(row)
    if agents:
        notes.append(f"esclusi {agents} trader di tipo agent (usa --include-agents per includerli)")
    return selected


# --------------------------------------------------------------------------
# punteggio
# --------------------------------------------------------------------------
def percentile_map(rows: list[dict[str, Any]], key: str) -> dict[str, float | None]:
    """Rango percentile (0..1) di `key` fra le righe passate."""
    pairs = [(row["trader_uid"], row.get(key)) for row in rows]
    present = sorted(v for _, v in pairs if v is not None)
    if not present:
        return {uid: None for uid, _ in pairs}
    total = len(present)
    return {
        uid: (bisect.bisect_right(present, value) / total if value is not None else None)
        for uid, value in pairs
    }


def _mean(*parts: float | None) -> float | None:
    available = [part for part in parts if part is not None]
    return sum(available) / len(available) if available else None


def score_rows(rows: list[dict[str, Any]], weights: dict[str, float]) -> list[dict[str, Any]]:
    if not rows:
        return rows

    gain_keys = ("r30", "r90", "copier_profit_h", "total_profit")
    risk_keys = ("neg_d30", "neg_d90")
    # Il trend guarda la forma della curva: crescita (slope), costanza (r2),
    # frequenza dei rialzi, entita' e durata delle discese, stabilita' fra 30g e 90g.
    trend_keys = ("slope", "r2", "pos_ratio", "neg_curve_dd", "neg_underwater", "neg_gap")
    solidity_keys = ("win", "trades")
    maturity_keys = ("settled_days",)

    for row in rows:
        row["neg_d30"] = -row["d30"] if row["d30"] is not None else None
        row["neg_d90"] = -row["d90"] if row["d90"] is not None else None
        row["neg_gap"] = -row["roi_gap"] if row["roi_gap"] is not None else None

    percentiles: dict[str, dict[str, float | None]] = {}
    for key in gain_keys + risk_keys + trend_keys + solidity_keys + maturity_keys:
        percentiles[key] = percentile_map(rows, key)

    for row in rows:
        uid = row["trader_uid"]
        gain = _mean(*(percentiles[key][uid] for key in gain_keys))
        risk = _mean(*(percentiles[key][uid] for key in risk_keys))
        trend = _mean(*(percentiles[key][uid] for key in trend_keys))
        solidity = _mean(*(percentiles[key][uid] for key in solidity_keys))
        maturity = percentiles["settled_days"][uid]

        row["c_gain"] = gain
        row["c_risk"] = risk
        row["c_trend"] = trend
        row["c_solidity"] = solidity
        row["c_maturity"] = maturity

        components = tuple((row["c_" + key], weights[key]) for key in WEIGHT_KEYS)
        available = [(value, weight) for value, weight in components if value is not None]
        if not available:
            row["score"] = None
            continue
        total_weight = sum(weight for _, weight in available)
        row["score"] = round(100 * sum(value * weight for value, weight in available) / total_weight, 2)

    return sorted(rows, key=lambda row: (row["score"] is None, -(row["score"] or 0)))


def resolve_weights(params: dict[str, Any]) -> dict[str, float]:
    if params.get("weights"):
        parts = [float(part) for part in str(params["weights"]).split(",")]
        if len(parts) != len(WEIGHT_KEYS):
            raise SystemExit(
                "--weights richiede cinque valori: " + ",".join(WEIGHT_KEYS)
            )
        total = sum(parts) or 1.0
        return {key: value / total for key, value in zip(WEIGHT_KEYS, parts)}
    return dict(PRESETS[params["preset"]])


# --------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------
def num(value: Any, digits: int = 2, suffix: str = "") -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:,.{digits}f}{suffix}"
    return f"{value:,}{suffix}"


def bound(value: Any, digits: int = 0, suffix: str = "") -> str:
    return "-" if value is None else num(float(value), digits) + suffix


# --------------------------------------------------------------------------
# visualizzazione della curva
# --------------------------------------------------------------------------
BLOCKS = "▁▂▃▄▅▆▇█"


def sparkline(values: list[float], width: int = 22) -> str:
    """Mini-grafico unicode: guarda subito la forma della curva."""
    values = [value for value in values if value is not None]
    if len(values) < 2:
        return ""
    if len(values) > width:
        step = len(values) / width
        sampled = []
        for index in range(width):
            start = int(index * step)
            end = max(int((index + 1) * step), start + 1)
            chunk = values[start:end]
            sampled.append(sum(chunk) / len(chunk))
    else:
        sampled = list(values)

    low, high = min(sampled), max(sampled)
    span = high - low
    if span <= 0:
        return BLOCKS[0] * len(sampled)
    return "".join(
        BLOCKS[min(int((value - low) / span * (len(BLOCKS) - 1) + 0.5), len(BLOCKS) - 1)]
        for value in sampled
    )


def _day(timestamp_ms: float) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc).date().isoformat()


def curve_chart(points: list[list[float]], width: int = 72, height: int = 12) -> list[str]:
    """Grafico testuale (area) della curva cumulata."""
    if len(points) < 2:
        return ["  (serie storica non disponibile: esegui enrich_bitget.py)"]

    times = [point[0] for point in points]
    values = [point[1] for point in points]
    if len(values) > width:
        step = len(values) / width
        sampled, sampled_times = [], []
        for index in range(width):
            start = int(index * step)
            end = max(int((index + 1) * step), start + 1)
            chunk = values[start:end]
            sampled.append(sum(chunk) / len(chunk))
            sampled_times.append(times[end - 1])
    else:
        sampled, sampled_times = values, times

    low, high = min(sampled), max(sampled)
    if high == low:
        high = low + 1.0

    lines = []
    for row in range(height, -1, -1):
        level = low + (high - low) * row / height
        bar = "".join("█" if value >= level else " " for value in sampled)
        lines.append(f"{level:>10.1f}% |{bar}")
    lines.append(" " * 12 + "+" + "-" * len(sampled))
    left, right = _day(sampled_times[0]), _day(sampled_times[-1])
    lines.append(" " * 13 + left + " " * max(len(sampled) - len(left) - len(right), 1) + right)
    return lines


def print_table(
    store: TraderStore, rows: list[dict[str, Any]], top: int, full: bool, width: int = 22
) -> None:
    print()
    header = (
        f"{'#':>3}  {'trader':<22} {'score':>6} {'gain':>5} {'risk':>5} {'tren':>5} {'soli':>5} {'matu':>5} "
        f"{'roi7':>8} {'roi30':>8} {'roi90':>8} {'mdd90':>7} {'win':>7} {'trade':>6} {'gg':>5} "
        f"{'aum':>11}  {'andamento (curva ROI)':<{width}} {'slope':>7} {'r2':>5} {'su%':>5} {'dip':>7}"
    )
    print(header)
    print("-" * len(header))
    for index, row in enumerate(rows[:top], start=1):
        cycle = int(row.get("trend_cycle") or 90)
        series = store.load_series(row["trader_uid"], cycle, "roi")
        spark = sparkline([point[1] for point in series], width=width) if series else ""
        pos_ratio = row.get("pos_ratio")
        print(
            f"{index:>3}  {str(row['nick_name'])[:22]:<22} {num(row['score'], 1):>6} "
            f"{num(row['c_gain'], 2):>5} {num(row['c_risk'], 2):>5} {num(row['c_trend'], 2):>5} "
            f"{num(row['c_solidity'], 2):>5} {num(row['c_maturity'], 2):>5} "
            f"{num(row['r7'], 2, '%'):>8} {num(row['r30'], 2, '%'):>8} {num(row['r90'], 2, '%'):>8} "
            f"{num(row['d90'], 2, '%'):>7} {num(row['win'], 1, '%'):>7} {num(row['trades'], 0):>6} "
            f"{num(row.get('settled_days'), 0):>5} "
            f"{num(row.get('aum_30') or row.get('aum'), 0):>11}  {spark:<{width}} "
            f"{num(row.get('slope'), 3):>7} {num(row.get('r2'), 2):>5} "
            f"{num(pos_ratio * 100 if pos_ratio is not None else None, 0):>5} "
            f"{num(row.get('curve_dd'), 1):>7}"
        )
    if full:
        print()
        print("Dettaglio esteso:")
        for index, row in enumerate(rows[:top], start=1):
            print(
                f"{index:>3}. {row['nick_name']} | uid={row['trader_uid']} | grado={row.get('grade')} | "
                f"dal {row.get('settled_at')} | equity={num(row.get('total_equity'))} | "
                f"quota profitti={num(row.get('profit_share_pct'))}% | "
                f"roi7={num(row['r7'], 2, '%')} mdd7={num(row['d7'], 2, '%')} | "
                f"win30={num(row.get('wins_30'), 0)}/{num(row.get('losses_30'), 0)} | "
                f"copierProfit30={num(row['copier_profit_h'])} | tradeFreq={num(row.get('freq_30'))} | "
                f"merge={num(row.get('merge_score'), 1)} rank(roi90)={num(row.get('rank_roi'))}"
            )
            print(
                f"     trend {row.get('trend_cycle') or '-'}g: slope={num(row.get('slope'), 3)} pt/gg  "
                f"r2={num(row.get('r2'), 3)}  giorni su={num(row.get('up_days'), 0)} giu'={num(row.get('down_days'), 0)}  "
                f"streak negativa={num(row.get('down_streak'), 0)} gg  "
                f"dip max={num(row.get('curve_dd'), 2)} pt  "
                f"sotto il picco={num((row.get('underwater_ratio') or 0) * 100, 0)}%  "
                f"up/down={num(row.get('up_down_ratio'), 2)}  ultimi30={num(row.get('last30_gain'), 2)} pt  "
                f"punti={num(row.get('trend_points'), 0)}"
            )


def print_curve(store: TraderStore, rows: list[dict[str, Any]], selector: str) -> None:
    """Grafico testuale della curva ROI di un trader su tutte le finestre salvate."""
    match = _select(rows, selector)
    if match is None:
        print(f"Nessun trader trovato per '{selector}'.")
        return

    print(f"\n{match['nick_name']}  (uid {match['trader_uid']})")
    print(
        f"  giorni di attivita' {num(match.get('settled_days'), 0)} (dal {match.get('settled_at')})  |  "
        f"score {num(match['score'], 2)}  |  ROI 30g {num(match['r30'], 2, '%')}  "
        f"90g {num(match['r90'], 2, '%')}"
    )
    print(
        f"  trend: slope {num(match.get('slope'), 3)} pt/gg   r2 {num(match.get('r2'), 3)}   "
        f"giorni su {num(match.get('up_days'), 0)} / giu' {num(match.get('down_days'), 0)}   "
        f"streak negativa max {num(match.get('down_streak'), 0)} gg   "
        f"discesa max dalla vetta {num(match.get('curve_dd'), 2)} pt   "
        f"sotto il picco {num((match.get('underwater_ratio') or 0) * 100, 0)}% del tempo   "
        f"up/down {num(match.get('up_down_ratio'), 2)}"
    )

    cycles = [
        row["cycle_days"]
        for row in store.conn.execute(
            "SELECT DISTINCT cycle_days FROM trader_series WHERE trader_uid = ? AND kind = 'roi' ORDER BY cycle_days",
            (match["trader_uid"],),
        )
    ]
    for cycle in cycles:
        points = store.load_series(match["trader_uid"], cycle, "roi")
        if len(points) < 2:
            continue
        values = [point[1] for point in points]
        print(f"\n  --- ROI cumulato {cycle} giorni ({num(values[0])} -> {num(values[-1])}%) ---")
        for line in curve_chart(points, width=min(max(len(points), 24), 72)):
            print("  " + line)


def _select(rows: list[dict[str, Any]], selector: str) -> dict[str, Any] | None:
    if selector.isdigit() and 1 <= int(selector) <= len(rows):
        return rows[int(selector) - 1]
    needle = selector.lower()
    return next(
        (
            row
            for row in rows
            if needle in str(row["nick_name"]).lower() or row["trader_uid"] == selector
        ),
        None,
    )


def explain(rows: list[dict[str, Any]], selector: str) -> None:
    match = _select(rows, selector)
    if match is None:
        print(f"Nessun trader trovato per '{selector}'.")
        return

    print(f"\n{match['nick_name']}  (uid {match['trader_uid']})")
    print(f"  score finale        {num(match['score'], 2)}")
    print(f"  gain       {num(match['c_gain'], 3)}   ROI30 {num(match['r30'], 2, '%')}  ROI90 {num(match['r90'], 2, '%')}  "
          f"copierProfit {num(match['copier_profit_h'])}  totalProfit {num(match['total_profit'])}")
    print(f"  risk       {num(match['c_risk'], 3)}   MDD30 {num(match['d30'], 2, '%')}  MDD90 {num(match['d90'], 2, '%')}")
    print(f"  trend      {num(match['c_trend'], 3)}   slope {num(match.get('slope'), 3)} pt/gg  r2 {num(match.get('r2'), 3)}  "
          f"giorni su {num((match.get('pos_ratio') or 0) * 100, 0)}%  "
          f"discesa max {num(match.get('curve_dd'), 2)} pt  "
          f"sotto il picco {num((match.get('underwater_ratio') or 0) * 100, 0)}%  "
          f"scarto ROI30/90 {num(match['roi_gap'], 2, '%')}  "
          f"finestra {num(match.get('trend_cycle'), 0)}g")
    print(f"  solidity   {num(match['c_solidity'], 3)}   win rate {num(match['win'], 1, '%')}  "
          f"trade 30g {num(match['trades'], 0)}")
    print(f"  maturity   {num(match['c_maturity'], 3)}   giorni di attivita' {num(match.get('settled_days'), 0)} "
          f"(dal {match.get('settled_at')})")
    print(f"  dati arricchiti il {match.get('enriched_at') or 'mai'}")


def export(rows: list[dict[str, Any]], path: str) -> None:
    if path.lower().endswith(".csv"):
        columns = [
            "score", "trader_uid", "nick_name", "grade", "settled_days", "settled_at",
            "r7", "r30", "r90", "d7", "d30", "d90", "win", "trades", "copier_profit_h",
            "total_profit", "aum_30", "copiers", "max_copiers", "profit_share_pct",
            "slope", "r2", "pos_ratio", "curve_dd", "dip_ratio", "underwater_ratio",
            "up_down_ratio", "down_streak", "last30_gain", "trend_cycle", "trend_points",
            "c_gain", "c_risk", "c_trend", "c_solidity", "c_maturity", "merge_score",
        ]
        # utf-8-sig: Excel apre correttamente i nickname non latini.
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    else:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, ensure_ascii=False, indent=2, default=str)
    print(f"Esportate {len(rows)} righe in {path}")


def describe(params: dict[str, Any], weights: dict[str, float], scan_id: int, notes: list[str]) -> None:
    print(f"Scansione: {scan_id}   preset: {params['preset']}   pesi: "
          + ", ".join(f"{key}={value:.2f}" for key, value in weights.items()))
    print(
        "Filtri: "
        f"giorni>={params['min_settled_days']}  MDDmax<={bound(params['max_mdd'], 0, '%')}  "
        f"AUM>={num(params['min_aum'], 0)}  trade>={params['min_trades']}  "
        f"win>={params['min_win_rate']}%  roi30>={params['min_roi_30']}%  "
        f"roi90>={bound(params['min_roi_90'], 0, '%')}  copierProfit>={num(params['min_copier_profit'], 0)}"
    )
    for note in notes:
        print(f"  nota: {note}")


# --------------------------------------------------------------------------
# modalita' interattiva
# --------------------------------------------------------------------------
HELP_TEXT = """
Comandi:
  run [n]              ricalcola e stampa la classifica (default: ultimo --top)
  curve <n|nome>       grafico della curva ROI nel tempo di un trader
  set <campo> <valore> cambia un filtro (es. set min_settled_days 365, set max_mdd 15)
  preset <nome>        safe | balanced | trend | aggressive
  weights g,r,t,s,m    pesi manuali (gain, risk, trend, solidity, maturity)
  scan <id>            cambia scansione (0 = ultima)
  explain <n|nome>     spiegazione dello score di un trader
  filters              mostra filtri e pesi attuali
  rows                 mostra quante righe passano i filtri
  full on|off          dettaglio esteso
  top <n>              righe stampate
  export <file>        esporta la selezione corrente (csv o json)
  reset                riporta i filtri ai valori iniziali
  help / quit
"""


def interactive(store: TraderStore, params: dict[str, Any], scan_id: int) -> int:
    base = dict(DEFAULTS)
    current = dict(params)
    if current.get("scan"):
        scan_id = int(current["scan"])
    rows: list[dict[str, Any]] = []
    print(HELP_TEXT)

    def recompute(report: bool = True):
        nonlocal rows
        weights = resolve_weights(current)
        notes: list[str] = []
        dataset = build_dataset(store, scan_id)
        filtered = apply_filters(dataset, current, notes)
        rows = score_rows(filtered, weights)
        if report:
            describe(current, weights, scan_id, notes)
            print(f"Trader che passano i filtri: {len(rows)} su {len(dataset)}")
            print_table(store, rows, current["top"], current["full"], current.get("spark_width", 22))
        return weights, notes

    recompute()
    while True:
        try:
            raw = input("\nrank> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not raw:
            continue
        parts = shlex.split(raw)
        command, rest = parts[0].lower(), parts[1:]

        if command in ("quit", "exit", "q"):
            return 0
        if command == "help":
            print(HELP_TEXT)
        elif command == "run":
            if rest:
                current["top"] = int(rest[0])
            recompute()
        elif command == "set":
            if len(rest) < 2:
                print("Uso: set <campo> <valore>")
                continue
            key, value = rest[0], rest[1]
            if key not in DEFAULTS:
                print(f"Campo sconosciuto: {key}. Valori: {', '.join(DEFAULTS)}")
                continue
            try:
                if isinstance(DEFAULTS[key], bool):
                    current[key] = value.lower() in ("1", "on", "true", "yes")
                elif isinstance(DEFAULTS[key], int) and not isinstance(DEFAULTS[key], bool):
                    current[key] = int(float(value))
                elif isinstance(DEFAULTS[key], float):
                    current[key] = float(value)
                else:
                    current[key] = None if value.lower() in ("none", "null", "-") else value
            except ValueError:
                print(f"Valore non valido per {key}: {value}")
                continue
            recompute(report=False)
            print(f"{key} = {current[key]}  ->  {len(rows)} trader passano i filtri")
        elif command == "preset":
            name = (rest[0] if rest else "").lower()
            if name not in PRESETS:
                print(f"Preset disponibili: {', '.join(PRESETS)}")
                continue
            current["preset"] = name
            current["weights"] = None
            recompute()
        elif command == "weights":
            current["weights"] = ",".join(rest)
            recompute()
        elif command == "scan":
            scan_id = int(rest[0]) if rest else (store.latest_scan_id() or 0)
            recompute()
        elif command == "explain":
            explain(rows, rest[0] if rest else "1")
        elif command == "curve":
            print_curve(store, rows, rest[0] if rest else "1")
        elif command == "filters":
            describe(current, resolve_weights(current), scan_id, [])
        elif command == "rows":
            print(f"{len(rows)} trader passano i filtri")
        elif command == "full":
            current["full"] = (rest[0].lower() in ("on", "1", "true")) if rest else not current["full"]
            print(f"full = {current['full']}")
        elif command == "top":
            current["top"] = int(rest[0]) if rest else 20
            recompute()
        elif command == "export":
            if not rest:
                print("Uso: export <file.csv|file.json>")
                continue
            export(rows, rest[0])
        elif command == "reset":
            current = dict(base)
            recompute()
        else:
            print(f"Comando sconosciuto: {command}. Digita help.")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Classifica i trader di una scansione in base a rendimento, rischio, solidita' e anzianita'.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--db", default=DEFAULT_DB, help="percorso del database SQLite")
    parser.add_argument("--scan", type=int, default=0, help="scan_id da interrogare (0 = ultima)")
    parser.add_argument("--preset", choices=list(PRESETS), default=DEFAULTS["preset"], help="pesi predefiniti")
    parser.add_argument(
        "--weights",
        help="pesi manuali: gain,risk,trend,solidity,maturity",
    )
    parser.add_argument(
        "--min-settled-days",
        type=int,
        default=DEFAULTS["min_settled_days"],
        help="scarta i trader attivi da meno di N giorni (0 = nessun limite)",
    )
    parser.add_argument("--max-mdd", type=float, default=DEFAULTS["max_mdd"], help="drawdown massimo ammesso (%%)")
    parser.add_argument("--min-aum", type=float, default=DEFAULTS["min_aum"], help="AUM minimo (0 = nessun limite)")
    parser.add_argument("--min-trades", type=int, default=DEFAULTS["min_trades"], help="numero minimo di trade a 30 giorni")
    parser.add_argument("--min-win-rate", type=float, default=DEFAULTS["min_win_rate"], help="win rate minimo (%%)")
    parser.add_argument("--min-roi-30", type=float, default=DEFAULTS["min_roi_30"], help="ROI minimo a 30 giorni (%%)")
    parser.add_argument("--min-roi-90", type=float, default=DEFAULTS["min_roi_90"], help="ROI minimo a 90 giorni (%%)")
    parser.add_argument(
        "--min-copier-profit",
        type=float,
        default=DEFAULTS["min_copier_profit"],
        help="profitto minimo realizzato dai copiatori",
    )
    parser.add_argument("--min-copiers", type=int, default=DEFAULTS["min_copiers"], help="numero minimo di copiatori")
    parser.add_argument("--top", type=int, default=DEFAULTS["top"], help="righe stampate")
    parser.add_argument("--full", action="store_true", help="mostra anche il dettaglio esteso")
    parser.add_argument(
        "--curve",
        metavar="NOME|N",
        help="stampa il grafico della curva ROI nel tempo di un trader e termina",
    )
    parser.add_argument("--spark-width", type=int, default=DEFAULTS["spark_width"], help="larghezza della sparkline")
    parser.add_argument(
        "--include-agents",
        action="store_true",
        help="includi anche i trader 'agent' (senza storico di performance consultabile)",
    )
    parser.add_argument("--explain", metavar="NOME|N", help="spiega lo score di un trader e termina")
    parser.add_argument("--export-csv", metavar="PATH", help="esporta la selezione in CSV")
    parser.add_argument("--export-json", metavar="PATH", help="esporta la selezione in JSON")
    parser.add_argument("-i", "--interactive", action="store_true", help="apre la console interattiva")
    parser.add_argument("-v", "--verbose", action="store_true", help="log dettagliato")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    params = dict(DEFAULTS)
    for key in DEFAULTS:
        attribute = key.replace("-", "_")
        if hasattr(args, attribute):
            params[key] = getattr(args, attribute)
    params["weights"] = args.weights

    with TraderStore(args.db) as store:
        scan_id = args.scan or store.latest_scan_id()
        if not scan_id:
            print("Nessuna scansione nel database. Esegui prima: python scan_bitget.py")
            return 1
        print(f"Database: {os.path.abspath(args.db)}")

        if args.interactive:
            return interactive(store, params, scan_id)

        weights = resolve_weights(params)
        notes: list[str] = []
        dataset = build_dataset(store, scan_id)
        #print(dataset)
        rows = score_rows(apply_filters(dataset, params, notes), weights)
        describe(params, weights, scan_id, notes)
        print(f"Trader che passano i filtri: {len(rows)} su {len(dataset)}")
        print_table(store, rows, params["top"], params["full"], params["spark_width"])

        if args.explain:
            explain(rows, args.explain)
        if args.curve:
            print_curve(store, rows, args.curve)
        if args.export_csv:
            export(rows, args.export_csv)
        if args.export_json:
            export(rows, args.export_json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
