#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Genera un report HTML statico con il grafico della curva ROI di ogni trader.

Il file prodotto e' **autosufficiente**: SVG generati da Python, CSS e
JavaScript inline, nessuna CDN e nessuna chiamata di rete. Si apre con un
doppio clic e funziona anche offline.

L'ordinamento predefinito e' per **crescita graduale**: il componente `trend`
dello score di rank_traders.py, cioe' quanto la curva del ROI sale in modo
regolare (slope alta, r2 alta, poche e contenute discese) invece che a strappi.

Uso
---
    python build_report.py
    python build_report.py --preset trend --min-settled-days 180 --top 20
    python build_report.py --out report.html --sort slope
    python build_report.py --include-agents          # includi gli agent AI
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

from bitget_store import DEFAULT_DB, TraderStore
from rank_traders import (
    PRESETS,
    apply_filters,
    build_dataset,
    num,
    resolve_weights,
    score_rows,
)

LOG = logging.getLogger("build_report")

TRADER_URL = "https://www.bitget.com/copy-trading/futures-trader-v1/{uid}"

# Etichetta, chiave di ordinamento, verso (discendente se True), unita'.
SORT_OPTIONS = [
    ("Crescita graduale", "trend", True, ""),
    ("Score finale", "score", True, ""),
    ("Pendenza (slope)", "slope", True, "pt/gg"),
    ("Linearita' (r2)", "r2", True, ""),
    ("ROI 90 giorni", "r90", True, "%"),
    ("ROI 30 giorni", "r30", True, "%"),
    ("Discesa max (crescente)", "curve_dd", False, "pt"),
    ("Discesa relativa al guadagno", "dip_ratio", False, ""),
    ("Giorni di attivita'", "settled_days", True, ""),
    ("Copiatori", "copiers", True, ""),
    ("AUM", "aum", True, ""),
]

WINDOWS = (7, 30, 90)

# Il report serve a *guardare* i trader, quindi di default non applica i filtri
# stretti della classifica: mostra tutti quelli con una serie storica e lascia
# a chi legge il giudizio su anzianita', drawdown e numero di trade.
REPORT_DEFAULTS: dict[str, Any] = {
    "scan": 0,
    "preset": "trend",
    "weights": None,
    "min_settled_days": 0,
    "max_mdd": 100.0,
    "min_aum": 0.0,
    "min_trades": 0,
    "min_win_rate": 0.0,
    "min_roi_30": None,
    "min_roi_90": None,
    "min_copier_profit": 0.0,
    "min_copiers": 0,
    "max_appearances_only": False,
    "top": 0,
    "full": False,
    "include_agents": False,
    "spark_width": 22,
}


# --------------------------------------------------------------------------
# grafici SVG
# --------------------------------------------------------------------------
def _fmt(value: float, digits: int = 1) -> str:
    return f"{value:,.{digits}f}"


def _day(timestamp_ms: float) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc).strftime("%d/%m")


def _max_drawdown(values: list[float]) -> tuple[int, int, float]:
    """Indici di (vetta, fondo) della discesa massima."""
    peak_value = values[0]
    peak_index = 0
    best = (0, 0, 0.0)
    for index, value in enumerate(values):
        if value > peak_value:
            peak_value, peak_index = value, index
        drop = peak_value - value
        if drop > best[2]:
            best = (peak_index, index, drop)
    return best


def curve_svg(
    points: list[list[float]],
    y_min: float,
    y_max: float,
    width: int = 560,
    height: int = 168,
) -> str:
    """Grafico ad area della curva cumulata, in SVG."""
    values = [point[1] for point in points]
    times = [point[0] for point in points]
    count = len(values)

    label_width, pad_top, pad_bottom, pad_right = 58, 10, 24, 10
    plot_width = width - label_width - pad_right
    plot_height = height - pad_top - pad_bottom
    span = y_max - y_min

    def x_of(index: int) -> float:
        return label_width + (plot_width * index / max(count - 1, 1))

    def y_of(value: float) -> float:
        return pad_top + plot_height * (y_max - value) / span

    line = " ".join(
        f"{'M' if index == 0 else 'L'}{x_of(index):.1f},{y_of(value):.1f}"
        for index, value in enumerate(values)
    )
    base = y_of(min(max(0.0, y_min), y_max))
    area = f"M{x_of(0):.1f},{base:.1f} " + line[1:] + f" L{x_of(count - 1):.1f},{base:.1f} Z"

    rising = values[-1] >= 0
    stroke = "#34d399" if rising else "#fb7185"
    gradient = "areaUp" if rising else "areaDown"

    parts = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="curva ROI cumulato">'
    ]
    for fraction in (0.0, 0.5, 1.0):
        level = y_min + span * fraction
        y = y_of(level)
        parts.append(
            f'<line x1="{label_width}" y1="{y:.1f}" x2="{width - pad_right}" y2="{y:.1f}" '
            f'stroke="#ffffff14" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{label_width - 8}" y="{y + 4:.1f}" text-anchor="end" '
            f'class="axis">{_fmt(level, 0)}%</text>'
        )

    parts.append(f'<path d="{area}" fill="url(#{gradient})"/>')
    parts.append(f'<path d="{line}" fill="none" stroke="{stroke}" stroke-width="2" '
                 f'stroke-linejoin="round" stroke-linecap="round"/>')

    peak_index, trough_index, drop = _max_drawdown(values)
    if drop > 0:
        parts.append(
            f'<line x1="{x_of(peak_index):.1f}" y1="{y_of(values[peak_index]):.1f}" '
            f'x2="{x_of(trough_index):.1f}" y2="{y_of(values[trough_index]):.1f}" '
            f'stroke="#fb7185" stroke-width="1.4" stroke-dasharray="4 3" opacity="0.85"/>'
        )
        for index, colour in ((peak_index, "#34d399"), (trough_index, "#fb7185")):
            parts.append(
                f'<circle cx="{x_of(index):.1f}" cy="{y_of(values[index]):.1f}" r="3.4" '
                f'fill="{colour}" stroke="#0b1120" stroke-width="1.4"/>'
            )

    parts.append(
        f'<text x="{label_width}" y="{height - 7}" class="axis" text-anchor="start">'
        f'{_day(times[0])}</text>'
    )
    parts.append(
        f'<text x="{width - pad_right}" y="{height - 7}" class="axis" text-anchor="end">'
        f'{_day(times[-1])}</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


# --------------------------------------------------------------------------
# componenti della scheda
# --------------------------------------------------------------------------
def bars(row: dict[str, Any], weights: dict[str, float]) -> str:
    """Barrette dei cinque componenti dello score."""
    labels = {
        "gain": "guadagno",
        "risk": "rischio",
        "trend": "crescita",
        "solidity": "solidita'",
        "maturity": "anzianita'",
    }
    chunks = []
    for key in ("gain", "risk", "trend", "solidity", "maturity"):
        value = row.get("c_" + key)
        pct = 0.0 if value is None else value * 100
        chunks.append(
            f'<div class="bar" data-component="{key}">'
            f'<span class="bar-label">{labels[key]}</span>'
            f'<span class="bar-weight">{weights[key]:.0%}</span>'
            f'<span class="bar-track"><span class="bar-fill" style="width:{pct:.1f}%"></span></span>'
            f'<span class="bar-value">{num(value, 2)}</span></div>'
        )
    return f'<div class="bars">{"".join(chunks)}</div>'


def chips(row: dict[str, Any]) -> str:
    pos = row.get("pos_ratio")
    underwater = row.get("underwater_ratio")
    entries = [
        ("slope", f'{num(row.get("slope"), 3)} pt/gg'),
        ("r2", num(row.get("r2"), 3)),
        ("giorni su", num(pos * 100 if pos is not None else None, 0) + "%"),
        ("dip max", num(row.get("curve_dd"), 2) + " pt"),
        ("dip/guadagno", num(row.get("dip_ratio"), 2)),
        ("sotto il picco", num(underwater * 100 if underwater is not None else None, 0) + "%"),
        ("streak giu'", num(row.get("down_streak"), 0) + " gg"),
        ("up/down", num(row.get("up_down_ratio"), 2)),
        ("ROI 7g", num(row.get("r7"), 2) + "%"),
        ("ROI 30g", num(row.get("r30"), 2) + "%"),
        ("ROI 90g", num(row.get("r90"), 2) + "%"),
        ("MDD 30g", num(row.get("d30"), 2) + "%"),
        ("MDD 90g", num(row.get("d90"), 2) + "%"),
        ("win rate", num(row.get("win"), 1) + "%"),
        ("trade 30g", num(row.get("trades"), 0)),
        ("copiatori", f'{num(row.get("copiers"), 0)} / {num(row.get("max_copiers"), 0)}'),
        ("AUM", "$" + num(row.get("aum_30") or row.get("aum"), 0)),
        ("equity", "$" + num(row.get("total_equity"), 0)),
        ("quota profitti", num(row.get("profit_share_pct"), 0) + "%"),
        ("profitto copiatori", "$" + num(row.get("copier_profit_h"), 0)),
    ]
    return "".join(
        f'<span class="chip"><b>{label}</b>{value}</span>' for label, value in entries
    )


def has_series(store: TraderStore, uid: str) -> bool:
    row = store.conn.execute(
        "SELECT 1 FROM trader_series WHERE trader_uid = ? AND kind = 'roi' LIMIT 1", (uid,)
    ).fetchone()
    return row is not None


def card_html(
    store: TraderStore,
    position: int,
    row: dict[str, Any],
    weights: dict[str, float],
) -> str:
    uid = row["trader_uid"]
    name = html.escape(str(row["nick_name"]))

    charts = []
    all_points: list[list[float]] = []
    for window in WINDOWS:
        points = store.load_series(uid, window, "roi")
        if len(points) >= 2:
            charts.append((window, points))
            all_points.extend(points)

    if charts:
        values = [point[1] for point in all_points]
        low, high = min(values), max(values)
        if high == low:
            high = low + 1.0
        margin = max((high - low) * 0.08, 0.5)
        y_min, y_max = low - margin, high + margin
        default_window = max(window for window, _ in charts)
        charts_html = "".join(
            f'<div class="chart-wrap{" active" if window == default_window else ""}" '
            f'data-window="{window}">{curve_svg(points, y_min, y_max)}</div>'
            for window, points in charts
        )
        tabs = "".join(
            f'<button class="tab{" active" if window == default_window else ""}" '
            f'data-window="{window}">{window}g</button>'
            for window, _ in charts
        )
        chart_block = (
            f'<div class="chart-head"><div class="tabs">{tabs}</div>'
            f'<span class="chart-note">ROI cumulato · la linea rossa tratteggiata e\' la discesa massima</span>'
            f"</div>{charts_html}"
        )
    else:
        chart_block = '<p class="empty">Serie storica non disponibile: esegui enrich_bitget.py</p>'

    def data(value: Any) -> str:
        return "" if value is None else f"{float(value):.6f}"

    attributes = " ".join(
        [
            f'data-trend="{data(row.get("c_trend"))}"',
            f'data-score="{data(row.get("score"))}"',
            f'data-slope="{data(row.get("slope"))}"',
            f'data-r2="{data(row.get("r2"))}"',
            f'data-r90="{data(row.get("r90"))}"',
            f'data-r30="{data(row.get("r30"))}"',
            f'data-curve_dd="{data(row.get("curve_dd"))}"',
            f'data-dip_ratio="{data(row.get("dip_ratio"))}"',
            f'data-settled_days="{data(row.get("settled_days"))}"',
            f'data-mdd_max="{data(row.get("mdd_max"))}"',
            f'data-trades="{data(row.get("trades"))}"',
            f'data-trades_90="{data(row.get("trades_90"))}"',
            f'data-win="{data(row.get("win"))}"',
            f'data-copiers="{data(row.get("copiers"))}"',
            f'data-aum="{data(row.get("aum_30") or row.get("aum"))}"',
            f'data-c_gain="{data(row.get("c_gain"))}"',
            f'data-c_risk="{data(row.get("c_risk"))}"',
            f'data-c_trend="{data(row.get("c_trend"))}"',
            f'data-c_solidity="{data(row.get("c_solidity"))}"',
            f'data-c_maturity="{data(row.get("c_maturity"))}"',
            f'data-name="{html.escape(str(row["nick_name"]).lower())} {uid}"',
        ]
    )

    settled = row.get("settled_days")
    subtitle = (
        f'{html.escape(str(row.get("grade") or "-"))} · '
        f'{num(settled, 0) if settled is not None else "-"} giorni di attivita\' '
        f'({"dal " + str(row.get("settled_at")) if row.get("settled_at") else "dato non disponibile"})'
    )

    return f"""
    <article class="card" {attributes}>
      <header class="card-head">
        <span class="rank">{position}</span>
        <div class="who">
          <a class="name" href="{TRADER_URL.format(uid=uid)}" target="_blank" rel="noopener">{name} ↗</a>
          <span class="sub">{subtitle}</span>
        </div>
        <div class="scores">
          <div class="score-box primary"><span>crescita graduale</span>
            <b>{num(row.get('c_trend'), 3) if row.get('c_trend') is not None else '-'}</b></div>
          <div class="score-box"><span>score</span><b class="score-value">{num(row.get('score'), 1)}</b></div>
          <div class="score-box"><span>ROI 90g</span><b>{num(row.get('r90'), 1)}%</b></div>
        </div>
      </header>
      {chart_block}
      {bars(row, weights)}
      <div class="chips">{chips(row)}</div>
    </article>
    """


# --------------------------------------------------------------------------
# pagina
# --------------------------------------------------------------------------
CSS = """
:root{
  --bg:#0b1120; --panel:#121a2e; --panel2:#182238; --line:#243149;
  --text:#e6ecf7; --muted:#8fa2c0; --accent:#7c9cff; --good:#34d399; --bad:#fb7185;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
  font:14px/1.5 "Segoe UI",Roboto,Helvetica,Arial,sans-serif}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
header.page{position:sticky;top:0;z-index:10;background:#0b1120ee;backdrop-filter:blur(8px);
  border-bottom:1px solid var(--line);padding:16px 22px}
h1{margin:0 0 4px;font-size:19px;font-weight:650}
.meta{margin:0;color:var(--muted);font-size:12.5px}
.controls{display:flex;gap:10px;flex-wrap:wrap;margin-top:12px}
input,select{background:var(--panel2);border:1px solid var(--line);color:var(--text);
  border-radius:8px;padding:8px 11px;font-size:13px;min-width:190px}
input:focus,select:focus{outline:none;border-color:var(--accent)}
.summary{display:flex;gap:20px;flex-wrap:wrap;margin-top:12px;color:var(--muted);font-size:12.5px}
.summary b{color:var(--text);font-weight:600}
.panel{margin-top:14px;border:1px solid var(--line);border-radius:12px;background:var(--panel);
  overflow:hidden}
.panel>summary{cursor:pointer;padding:10px 14px;font-size:13px;font-weight:600;
  list-style:none;display:flex;align-items:center;gap:10px;user-select:none}
.panel>summary::-webkit-details-marker{display:none}
.panel>summary::after{content:"▾";margin-left:auto;color:var(--muted);transition:transform .15s}
.panel[open]>summary::after{transform:rotate(180deg)}
.panel-body{padding:4px 14px 14px;border-top:1px solid var(--line)}
.panel-title{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.5px;
  display:block;margin:12px 0 6px}
.presets{display:flex;gap:6px;flex-wrap:wrap}
.preset{background:var(--panel2);border:1px solid var(--line);color:var(--muted);border-radius:8px;
  padding:5px 12px;font-size:12px;cursor:pointer}
.preset:hover{border-color:var(--accent);color:var(--text)}
.preset.active{background:#7c9cff22;border-color:var(--accent);color:var(--text)}
.weights{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:4px 22px}
.wrow{display:flex;align-items:center;gap:10px;font-size:12px;color:var(--muted)}
.wrow .wlabel{width:80px;flex:none}
.wrow input[type=range]{flex:1;accent-color:#7c9cff;min-width:80px}
.wrow .wval{width:38px;text-align:right;color:var(--text);font-variant-numeric:tabular-nums}
.filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:6px 22px}
.frow{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted)}
.frow input{min-width:0;width:88px;padding:5px 8px;font-size:12px}
.frow .flabel{flex:1}
.hint{color:var(--muted);font-size:11.5px;margin:12px 0 0;line-height:1.45}
.reset{margin-left:auto;background:transparent;border:1px solid var(--line);color:var(--muted);
  border-radius:8px;padding:4px 10px;font-size:11.5px;cursor:pointer}
.reset:hover{border-color:var(--accent);color:var(--text)}
.live-weights{color:var(--text)}
.hidden-count{margin-top:8px;color:var(--muted);font-size:12px}
main{padding:18px 22px 60px;display:flex;flex-direction:column;gap:16px;max-width:1000px;margin:0 auto}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px 18px}
.card-head{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.rank{display:grid;place-items:center;width:38px;height:38px;border-radius:10px;
  background:var(--panel2);border:1px solid var(--line);font-weight:700;font-size:15px;color:var(--muted)}
.who{display:flex;flex-direction:column;flex:1;min-width:190px}
.name{font-size:16px;font-weight:650;color:var(--text)}
.sub{color:var(--muted);font-size:12px}
.scores{display:flex;gap:10px}
.score-box{background:var(--panel2);border:1px solid var(--line);border-radius:10px;
  padding:6px 12px;text-align:center;min-width:86px}
.score-box span{display:block;color:var(--muted);font-size:10.5px;text-transform:uppercase;letter-spacing:.4px}
.score-box b{font-size:15px;font-weight:650}
.score-box.primary{border-color:#7c9cff55;background:#7c9cff1a}
.score-box.primary b{color:#a9bdff}
.chart-head{display:flex;align-items:center;justify-content:space-between;gap:12px;
  margin:14px 0 4px;flex-wrap:wrap}
.tabs{display:flex;gap:6px}
.tab{background:var(--panel2);border:1px solid var(--line);color:var(--muted);border-radius:8px;
  padding:4px 12px;font-size:12px;cursor:pointer}
.tab.active{background:#7c9cff22;border-color:var(--accent);color:var(--text)}
.chart-note{color:var(--muted);font-size:11.5px}
.chart-wrap{display:none}
.chart-wrap.active{display:block}
svg.chart{width:100%;height:auto;display:block}
.axis{fill:#7b8cab;font-size:10.5px;font-family:inherit}
.empty{color:var(--muted);font-size:12.5px;margin:10px 0}
.bars{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:6px 20px;margin:10px 0 12px}
.bar{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted)}
.bar-label{width:74px;flex:none}
.bar-weight{width:34px;flex:none;text-align:right;color:#6f81a3;font-size:11px;
  font-variant-numeric:tabular-nums}
.bar-track{flex:1;height:6px;background:#ffffff12;border-radius:4px;overflow:hidden}
.bar-fill{display:block;height:100%;background:linear-gradient(90deg,#7c9cff,#34d399)}
.bar-value{width:38px;text-align:right;color:var(--text);font-variant-numeric:tabular-nums}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{background:var(--panel2);border:1px solid var(--line);border-radius:999px;
  padding:3px 10px;font-size:11.5px;color:var(--text);font-variant-numeric:tabular-nums}
.chip b{color:var(--muted);font-weight:500;margin-right:6px}
"""

SCRIPT = """
const WEIGHT_KEYS = ['gain', 'risk', 'trend', 'solidity', 'maturity'];
const WEIGHT_LABELS = {gain: 'guadagno', risk: 'rischio', trend: 'crescita',
                       solidity: 'solidita\\'', maturity: 'anzianita\\''};
const PRESETS = /*PRESETS*/{};
const INITIAL_WEIGHTS = /*INITIAL_WEIGHTS*/{};
const FILTERS = [
  {key: 'settled_days', label: 'giorni di attivita\\' ≥', step: 30, max: 5000},
  {key: 'mdd_max',      label: 'drawdown massimo ≤', unit: '%', step: 1, max: 200},
  {key: 'r90',          label: 'ROI 90g ≥', unit: '%', step: 1},
  {key: 'trades',       label: 'trade in 30g ≥', step: 1},
  {key: 'win',          label: 'win rate ≥', unit: '%', step: 1},
  {key: 'copiers',      label: 'copiatori ≥', step: 10},
];
const INITIAL_FILTERS = /*INITIAL_FILTERS*/{};

const cards = [...document.querySelectorAll('.card')];
const grid = document.getElementById('cards');
const sortSelect = document.getElementById('sort');
const searchBox = document.getElementById('q');
const weightsBox = document.getElementById('weights');
const presetsBox = document.getElementById('presets');
const filtersBox = document.getElementById('filters');
const liveBox = document.getElementById('live-weights');
const hiddenBox = document.getElementById('hidden-count');

/* ---------------- pesi e filtri: costruzione dei controlli ---------------- */
function buildWeights(){
  weightsBox.innerHTML = WEIGHT_KEYS.map(key => `
    <label class="wrow">
      <span class="wlabel">${WEIGHT_LABELS[key]}</span>
      <input type="range" min="0" max="100" step="5" data-w="${key}"
             value="${INITIAL_WEIGHTS[key] * 100}" aria-label="peso ${key}">
      <span class="wval" data-wval="${key}">${Math.round(INITIAL_WEIGHTS[key] * 100)}%</span>
    </label>`).join('');
}

function buildPresets(){
  presetsBox.innerHTML = Object.keys(PRESETS).map(name =>
    `<button class="preset" data-preset="${name}">${name}</button>`).join('');
}

function buildFilters(){
  filtersBox.innerHTML = FILTERS.map(filter => `
    <label class="frow">
      <span class="flabel">${filter.label}</span>
      <input type="number" min="0" ${filter.max ? `max="${filter.max}"` : ''}
             step="${filter.step}" data-f="${filter.key}"
             value="${INITIAL_FILTERS[filter.key] ?? ''}"
             aria-label="${filter.label}">
      ${filter.unit ? `<span>${filter.unit}</span>` : ''}
    </label>`).join('');
}

function currentWeights(){
  const raw = {};
  WEIGHT_KEYS.forEach(key => {
    const input = weightsBox.querySelector(`[data-w="${key}"]`);
    raw[key] = parseFloat(input.value) / 100;
  });
  return raw;
}

function currentFilters(){
  const raw = {};
  FILTERS.forEach(filter => {
    const input = filtersBox.querySelector(`[data-f="${filter.key}"]`);
    const value = input.value.trim();
    raw[filter.key] = value === '' ? null : parseFloat(value);
  });
  return raw;
}

/* ---------------- ricalcolo dello score ---------------- */
function refreshWeightsView(weights){
  const total = WEIGHT_KEYS.reduce((sum, key) => sum + weights[key], 0);
  WEIGHT_KEYS.forEach(key => {
    const input = weightsBox.querySelector(`[data-w="${key}"]`);
    const share = total > 0 ? weights[key] / total : 0;
    weightsBox.querySelector(`[data-wval="${key}"]`).textContent =
      `${Math.round(weights[key] * 100)}%`;
    input.setAttribute('aria-valuetext', `${Math.round(weights[key] * 100)}%`);
    document.querySelectorAll(`.bar[data-component="${key}"] .bar-weight`)
      .forEach(cell => { cell.textContent = `${Math.round(share * 100)}%`; });
  });
  liveBox.textContent = WEIGHT_KEYS.map(key =>
    `${key} ${Math.round(total > 0 ? weights[key] / total * 100 : 0)}%`).join(' · ');
}

function recomputeScores(weights){
  cards.forEach(card => {
    let weighted = 0, denominator = 0;
    WEIGHT_KEYS.forEach(key => {
      const value = card.dataset['c_' + key];
      if (value === '' || value === undefined) return;
      weighted += parseFloat(value) * weights[key];
      denominator += weights[key];
    });
    const score = denominator > 0 ? 100 * weighted / denominator : null;
    card.dataset.score = score === null ? '' : score.toFixed(6);
    card.querySelector('.score-value').textContent =
      score === null ? '-' : score.toFixed(1);
  });
}

/* ---------------- filtri ---------------- */
function passes(card, filters){
  const value = key => {
    const raw = card.dataset[key];
    return raw === '' || raw === undefined ? null : parseFloat(raw);
  };
  if (filters.settled_days) {
    const days = value('settled_days');
    if (days === null || days < filters.settled_days) return false;
  }
  if (filters.mdd_max !== null && filters.mdd_max < 100) {
    const mdd = value('mdd_max');
    if (mdd !== null && mdd > filters.mdd_max) return false;
  }
  for (const key of ['r90', 'trades', 'win', 'copiers']) {
    if (filters[key]) {
      const current = value(key);
      if (current === null || current < filters[key]) return false;
    }
  }
  return true;
}

/* ---------------- ordinamento ---------------- */
function valueOf(card, key){
  const raw = card.dataset[key];
  return raw === '' || raw === undefined ? null : parseFloat(raw);
}

function applySort(){
  const key = sortSelect.value;
  const desc = sortSelect.selectedOptions[0].dataset.dir === 'desc';
  const sorted = [...cards].sort((a, b) => {
    const va = valueOf(a, key), vb = valueOf(b, key);
    if (va === null && vb === null) return a.dataset.name.localeCompare(b.dataset.name);
    if (va === null) return 1;            // i dati mancanti finiscono in fondo
    if (vb === null) return -1;
    const diff = desc ? vb - va : va - vb;
    // A parita' di valore l'ordine resta deterministico e uguale a quello del CLI.
    return diff !== 0 ? diff : a.dataset.name.localeCompare(b.dataset.name);
  });
  sorted.forEach(card => grid.appendChild(card));
  // La numerazione segue l'ordine appena applicato, saltando le schede nascoste.
  const visible = sorted.filter(card => card.style.display !== 'none');
  visible.forEach((card, index) => { card.querySelector('.rank').textContent = index + 1; });
  hiddenBox.textContent = `Schede mostrate: ${visible.length} di ${cards.length}`;
  // Anche la media dello score segue i pesi scelti.
  const shown = visible.map(card => valueOf(card, 'score')).filter(value => value !== null);
  document.getElementById('mean-score').textContent = shown.length
    ? (shown.reduce((sum, value) => sum + value, 0) / shown.length).toFixed(1) : '-';
}

function refresh(){
  const needle = searchBox.value.trim().toLowerCase();
  const filters = currentFilters();
  cards.forEach(card => {
    const matches = !needle || card.dataset.name.includes(needle);
    card.style.display = matches && passes(card, filters) ? '' : 'none';
  });
  applySort();
}

/* ---------------- eventi ---------------- */
sortSelect.addEventListener('change', refresh);
searchBox.addEventListener('input', refresh);

weightsBox.addEventListener('input', () => {
  const weights = currentWeights();
  presetsBox.querySelectorAll('.preset').forEach(button =>
    button.classList.toggle('active', matchesPreset(weights, button.dataset.preset)));
  refreshWeightsView(weights);
  recomputeScores(weights);
  refresh();
});

function matchesPreset(weights, name){
  const preset = PRESETS[name];
  if (!preset) return false;
  return WEIGHT_KEYS.every(key => Math.abs(weights[key] - preset[key]) < 0.011);
}

presetsBox.addEventListener('click', event => {
  const button = event.target.closest('.preset');
  if (!button) return;
  const preset = PRESETS[button.dataset.preset];
  WEIGHT_KEYS.forEach(key => {
    weightsBox.querySelector(`[data-w="${key}"]`).value = Math.round(preset[key] * 100);
  });
  presetsBox.querySelectorAll('.preset').forEach(other =>
    other.classList.toggle('active', other === button));
  const weights = currentWeights();
  refreshWeightsView(weights);
  recomputeScores(weights);
  refresh();
});

filtersBox.addEventListener('input', refresh);

document.getElementById('reset').addEventListener('click', () => {
  WEIGHT_KEYS.forEach(key => {
    weightsBox.querySelector(`[data-w="${key}"]`).value = Math.round(INITIAL_WEIGHTS[key] * 100);
  });
  FILTERS.forEach(filter => {
    filtersBox.querySelector(`[data-f="${filter.key}"]`).value =
      INITIAL_FILTERS[filter.key] ?? '';
  });
  searchBox.value = '';
  const weights = currentWeights();
  presetsBox.querySelectorAll('.preset').forEach(button =>
    button.classList.toggle('active', matchesPreset(weights, button.dataset.preset)));
  refreshWeightsView(weights);
  recomputeScores(weights);
  refresh();
});

document.addEventListener('click', event => {
  const tab = event.target.closest('.tab');
  if (!tab) return;
  const card = tab.closest('.card');
  card.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t === tab));
  card.querySelectorAll('.chart-wrap').forEach(wrap =>
    wrap.classList.toggle('active', wrap.dataset.window === tab.dataset.window));
});

/* ---------------- avvio ---------------- */
buildWeights();
buildPresets();
buildFilters();
document.getElementById('count').textContent = cards.length;
const startWeights = currentWeights();
presetsBox.querySelectorAll('.preset').forEach(button =>
  button.classList.toggle('active', matchesPreset(startWeights, button.dataset.preset)));
refreshWeightsView(startWeights);
recomputeScores(startWeights);
refresh();
"""


def _filters_text(params: dict[str, Any]) -> str:
    """Descrive solo i filtri realmente attivi."""
    parts = []
    if params["min_settled_days"]:
        parts.append(f"almeno {params['min_settled_days']} giorni di attivita'")
    if params["max_mdd"] < 100:
        parts.append(f"MDD massimo {params['max_mdd']:g}%")
    if params["min_aum"]:
        parts.append(f"AUM minimo ${params['min_aum']:,.0f}")
    if params["min_trades"]:
        parts.append(f"almeno {params['min_trades']} trade in 30 giorni")
    if params["min_win_rate"]:
        parts.append(f"win rate minimo {params['min_win_rate']:g}%")
    if params["min_roi_30"] is not None:
        parts.append(f"ROI 30g minimo {params['min_roi_30']:g}%")
    if params["min_roi_90"] is not None:
        parts.append(f"ROI 90g minimo {params['min_roi_90']:g}%")
    if params["min_copier_profit"]:
        parts.append(f"profitto copiatori minimo ${params['min_copier_profit']:,.0f}")
    if params["min_copiers"]:
        parts.append(f"almeno {params['min_copiers']} copiatori")
    return " · ".join(parts) if parts else "nessun filtro: tutti i trader della scansione"


def render_page(
    rows: list[dict[str, Any]],
    cards: list[str],
    params: dict[str, Any],
    weights: dict[str, float],
    scan_id: int,
    total: int,
    notes: list[str],
    sort_key: str = "trend",
) -> str:
    generated = datetime.now().strftime("%d/%m/%Y %H:%M")
    trends = [row["c_trend"] for row in rows if row.get("c_trend") is not None]
    slopes = [float(row["slope"]) for row in rows if row.get("slope") is not None]

    summary = [
        f'Trader mostrati <b id="count">0</b>',
        f"<b>{total}</b> dopo i filtri",
        f'score medio <b id="mean-score">-</b>',
        f"crescita graduale media <b>{num(sum(trends) / len(trends), 2) if trends else '-'}</b>",
        f"slope mediana <b>{num(sorted(slopes)[len(slopes) // 2], 3) if slopes else '-'} pt/gg</b>",
    ]
    notes_html = "".join(f"<div>· {html.escape(note)}</div>" for note in notes)
    options = "".join(
        f'<option value="{key}" data-dir="{"desc" if desc else "asc"}"'
        f'{" selected" if key == sort_key else ""}>{html.escape(label)}</option>'
        for label, key, desc, _ in SORT_OPTIONS
    )

    # I controlli interattivi partono dai valori usati per generare il report.
    initial_filters = {
        "settled_days": params["min_settled_days"] or None,
        "mdd_max": params["max_mdd"] if params["max_mdd"] < 100 else None,
        "r90": params["min_roi_90"],
        "trades": params["min_trades"] or None,
        "win": params["min_win_rate"] or None,
        "copiers": params["min_copiers"] or None,
    }
    script = (
        SCRIPT.replace("/*PRESETS*/{}", json.dumps(PRESETS))
        .replace("/*INITIAL_WEIGHTS*/{}", json.dumps(weights))
        .replace("/*INITIAL_FILTERS*/{}", json.dumps(initial_filters))
    )

    return f"""<!doctype html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bitget copy trading — report trader</title>
<style>{CSS}</style>
</head>
<body>
<svg width="0" height="0" aria-hidden="true"><defs>
  <linearGradient id="areaUp" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0%" stop-color="#34d399" stop-opacity="0.34"/>
    <stop offset="100%" stop-color="#34d399" stop-opacity="0.02"/>
  </linearGradient>
  <linearGradient id="areaDown" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0%" stop-color="#fb7185" stop-opacity="0.30"/>
    <stop offset="100%" stop-color="#fb7185" stop-opacity="0.02"/>
  </linearGradient>
</defs></svg>

<header class="page">
  <h1>Trader copy trading futures — andamento del ROI nel tempo</h1>
  <p class="meta">
    Scansione #{scan_id} · preset <b>{params['preset']}</b> ·
    pesi: <span class="live-weights" id="live-weights"></span> ·
    generato il {generated}
  </p>
  <p class="meta">Filtri applicati dal generatore: {_filters_text(params)}</p>
  <div class="controls">
    <input id="q" type="search" placeholder="Cerca trader per nome...">
    <select id="sort" title="Ordina">
      {options}
    </select>
  </div>
  <details class="panel" open>
    <summary>Pesi dello score e filtri</summary>
    <div class="panel-body">
      <span class="panel-title">Pesi (normalizzati automaticamente)</span>
      <div class="presets" id="presets"></div>
      <div class="weights" id="weights" style="margin-top:10px"></div>
      <span class="panel-title">Filtri</span>
      <div class="filters" id="filters"></div>
      <button class="reset" id="reset">ripristina</button>
      <p class="hint">
        I ranghi percentile dei cinque componenti sono calcolati dal generatore sul set di
        trader della scansione: cambiare i pesi ricalcola lo score in modo esatto e riordina
        le schede, mentre i filtri qui sopra nascondono le schede senza ricalcolare i ranghi.
        Per cambiare il set di partenza serve rilanciare build_report.py.
      </p>
      <div class="hidden-count" id="hidden-count"></div>
    </div>
  </details>
  <div class="summary">{"".join(f"<span>{item}</span>" for item in summary)}</div>
  <div class="summary" style="flex-direction:column;gap:2px">{notes_html}</div>
</header>

<main id="cards">
{"".join(cards) if cards else '<p class="empty">Nessun trader passa i filtri: prova a rilassare --min-settled-days o --max-mdd.</p>'}
</main>

<script>{script}</script>
</body>
</html>
"""


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Genera un report HTML con i grafici del ROI di ogni trader.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--db", default=DEFAULT_DB, help="percorso del database SQLite")
    parser.add_argument(
        "--out",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "report_trader.html"),
        help="file HTML da scrivere",
    )
    parser.add_argument("--scan", type=int, default=0, help="scan_id da usare (0 = ultima)")
    parser.add_argument("--preset", choices=list(PRESETS), default=REPORT_DEFAULTS["preset"], help="pesi dello score")
    parser.add_argument("--weights", help="pesi manuali: gain,risk,trend,solidity,maturity")
    parser.add_argument("--min-settled-days", type=int, default=REPORT_DEFAULTS["min_settled_days"],
                        help="scarta i trader attivi da meno di N giorni (0 = tutti)")
    parser.add_argument("--max-mdd", type=float, default=REPORT_DEFAULTS["max_mdd"], help="drawdown massimo (%%)")
    parser.add_argument("--min-aum", type=float, default=REPORT_DEFAULTS["min_aum"], help="AUM minimo")
    parser.add_argument("--min-trades", type=int, default=REPORT_DEFAULTS["min_trades"], help="trade minimi a 30 giorni")
    parser.add_argument("--min-win-rate", type=float, default=REPORT_DEFAULTS["min_win_rate"], help="win rate minimo (%%)")
    parser.add_argument("--min-roi-30", type=float, default=REPORT_DEFAULTS["min_roi_30"], help="ROI minimo a 30 giorni (%%)")
    parser.add_argument("--min-roi-90", type=float, default=REPORT_DEFAULTS["min_roi_90"], help="ROI minimo a 90 giorni (%%)")
    parser.add_argument("--min-copier-profit", type=float, default=REPORT_DEFAULTS["min_copier_profit"],
                        help="profitto minimo dei copiatori")
    parser.add_argument("--min-copiers", type=int, default=REPORT_DEFAULTS["min_copiers"], help="copiatori minimi")
    parser.add_argument("--include-agents", action="store_true", help="includi i trader 'agent'")
    parser.add_argument("--include-missing", action="store_true",
                        help="includi anche i trader senza serie storica (scheda senza grafico)")
    parser.add_argument("--include-inactive", action="store_true",
                        help="includi anche i trader senza nessun trade negli ultimi 90 giorni")
    parser.add_argument("--top", type=int, default=REPORT_DEFAULTS["top"], help="numero massimo di schede (0 = tutte)")
    parser.add_argument("--sort", choices=[key for _, key, _, _ in SORT_OPTIONS], default="trend",
                        help="ordinamento iniziale della pagina")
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
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    params = dict(REPORT_DEFAULTS)
    for key in REPORT_DEFAULTS:
        attribute = key.replace("-", "_")
        if hasattr(args, attribute):
            params[key] = getattr(args, attribute)
    params["preset"] = args.preset
    params["weights"] = args.weights
    params["top"] = args.top
    weights = resolve_weights(params)

    with TraderStore(args.db) as store:
        scan_id = args.scan or store.latest_scan_id()
        if not scan_id:
            print("Nessuna scansione nel database. Esegui prima: python scan_bitget.py")
            return 1

        notes: list[str] = []
        dataset = build_dataset(store, scan_id)
        rows = score_rows(apply_filters(dataset, params, notes), weights)
        if not args.include_inactive:
            # Un conto senza trade negli ultimi 90 giorni ha curva piatta e
            # risulterebbe il "migliore" su tutte le metriche di discesa.
            active = [row for row in rows if (row.get("trades_90") or 0) > 0]
            if len(active) != len(rows):
                notes.append(f"esclusi {len(rows) - len(active)} trader inattivi negli ultimi 90 giorni")
            rows = active
        if not args.include_missing:
            rows = [row for row in rows if has_series(store, row["trader_uid"])]
            notes.append("mostrati solo i trader con serie storica (--include-missing per tutti)")
        if args.top:
            rows = rows[: args.top]

        cards = [card_html(store, index, row, weights) for index, row in enumerate(rows, start=1)]
        page = render_page(rows, cards, params, weights, scan_id, len(dataset), notes, args.sort)

    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write(page)

    missing = sum(1 for row in rows if row.get("slope") is None)
    LOG.info(
        "report scritto in %s: %s schede (%s senza serie storica)",
        os.path.abspath(args.out),
        len(cards),
        missing,
    )
    print(f"Apri con: start \"\" \"{os.path.abspath(args.out)}\"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
