#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Arricchimento dei trader con le metriche a 7/30/90 giorni (browser reale).

Perche' serve un browser
------------------------
La leaderboard pubblica espone solo la finestra a 30 giorni e non indica da
quanto tempo il trader opera. I dati per finestra (ROI, MDD, win rate, trade
persi, anzianita' del conto) stanno dietro a
`/v1/trigger/trace/public/cycleData` e `/v1/trigger/trace/public/traderDetailPageV2`,
che sono protetti dall'anti-bot OpenRASP: una richiesta senza la sessione
generata dal JavaScript del sito risponde `HTTP 400` con corpo vuoto.

Questo script quindi apre un browser vero (Edge o Chrome gia' installati) sulla
pagina di copy trading e chiama quegli endpoint dal contesto della pagina,
esattamente come fa il sito. Nessun token viene falsificato o decodificato.

Uso
---
    python enrich_bitget.py --limit 10          # prova su 10 trader
    python enrich_bitget.py                     # tutti i trader dello scan
    python enrich_bitget.py --cycles 7 30 90
    python enrich_bitget.py --login             # login manuale (profilo persistente)
    python enrich_bitget.py --refresh           # riscarica anche i trader gia' fatti

Il profilo del browser e' salvato in `browser_profile/`: il login fatto una
volta con --login resta valido per le esecuzioni successive.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any

from bitget_store import DEFAULT_DB, TraderStore, to_float, to_int, utc_now

LOG = logging.getLogger("enrich_bitget")

COPY_TRADING_URL = "https://www.bitget.com/copy-trading/futures"
LOGIN_URL = "https://www.bitget.com/login"
DEFAULT_PROFILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "browser_profile"
)
DEFAULT_CHANNEL = "msedge"
DEFAULT_CYCLES = (7, 30, 90)

# Chiamata eseguita nel contesto della pagina: cosi' il browser invia da solo
# cookie, fingerprint e header che il sito si aspetta.
FETCH_JS = """
async ({ path, body }) => {
  const response = await fetch(path, {
    method: 'POST',
    headers: {
      'accept': 'application/json, text/plain, */*',
      'content-type': 'application/json;charset=UTF-8',
      'website': 'copy',
      'terminaltype': '1',
    },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const text = await response.text();
  return { status: response.status, text: text };
}
"""

GET_JS = """
async (path) => {
  const response = await fetch(path, {
    headers: { 'accept': 'application/json, text/plain, */*' },
    credentials: 'include',
  });
  return await response.text();
}
"""


def setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


# --------------------------------------------------------------------------
# browser
# --------------------------------------------------------------------------
def launch_browser(playwright: Any, args: argparse.Namespace):
    """Apre un contesto persistente (il profilo conserva i cookie di sessione)."""
    return playwright.chromium.launch_persistent_context(
        user_data_dir=args.profile,
        channel=args.channel or None,
        headless=not args.headed,
        locale="en-US",
        viewport={"width": 1440, "height": 900},
        accept_downloads=False,
    )


def wait_for_anti_bot(page: Any, args: argparse.Namespace) -> bool:
    """Apre la pagina di copy trading e attende che l'anti-bot sia pronto."""
    page.goto(COPY_TRADING_URL, wait_until="domcontentloaded", timeout=args.timeout * 1000)
    page.wait_for_timeout(args.settle * 1000)

    for attempt in range(1, 4):
        probe = page.evaluate(
            FETCH_JS,
            {
                "path": "/v1/trigger/public/uta/rankingList",
                "body": {"languageType": 0, "sortRule": 5, "sortFlag": 0, "pageNo": 1, "pageSize": 1},
            },
        )
        if probe.get("status") == 200:
            return True
        LOG.warning("la pagina risponde %s (tentativo %s/3), attendo...", probe.get("status"), attempt)
        page.wait_for_timeout(args.settle * 1000)
    return False


def js_post(page: Any, path: str, body: dict[str, Any], attempts: int, delay: float) -> dict[str, Any] | None:
    """POST dal contesto della pagina; ritorna il payload completo (code + data)."""
    for attempt in range(1, attempts + 1):
        result = page.evaluate(FETCH_JS, {"path": path, "body": body})
        status = result.get("status")
        if status == 200:
            try:
                return json.loads(result.get("text") or "{}")
            except ValueError:
                return None
        if status in (400, 401, 403, 429):
            wait = delay * (2 ** attempt)
            LOG.warning("%s ha risposto %s (tentativo %s/%s), attendo %.1fs", path, status, attempt, attempts, wait)
            time.sleep(wait)
            continue
        LOG.debug("%s ha risposto %s", path, status)
        return None
    return None


def js_data(page: Any, path: str, body: dict[str, Any], attempts: int, delay: float) -> dict[str, Any] | None:
    payload = js_post(page, path, body, attempts, delay)
    if payload is None:
        return None
    return payload.get("data") or {}


# Bitget risponde 30081 per i trader che non hanno un profilo di elite trader
# (es. gli agent AI elencati nella leaderboard): non c'e' nulla da arricchire.
NOT_ELITE_TRADER_CODE = "30081"


def parse_cycle(stats: dict[str, Any]) -> dict[str, Any]:
    return {
        "roi_pct": to_float(stats.get("profitRate")),
        "mdd_pct": to_float(stats.get("maxRetracement")),
        "profit": to_float(stats.get("profit")),
        "winning_rate": to_float(stats.get("winningRate")),
        "profit_trades": to_int(stats.get("profitTrades")),
        "loss_trades": to_int(stats.get("lossTrades")),
        "total_trades": to_int(stats.get("totalTrades")),
        "largest_profit": to_float(stats.get("largestProfit")),
        "largest_loss": to_float(stats.get("largestLoss")),
        "total_follow_profit": to_float(stats.get("totalFollowProfit")),
        "total_followers": to_int(stats.get("totalFollowers")),
        "aum": to_float(stats.get("aum")),
        "trade_frequency": to_float(stats.get("tradeFrequency")),
    }


# --------------------------------------------------------------------------
# analisi della curva ROI nel tempo
# --------------------------------------------------------------------------
def extract_points(kline: dict[str, Any] | None) -> list[list[float]]:
    """[[timestamp_ms, valore], ...] dal kline giornaliero dell'endpoint."""
    rows = (kline or {}).get("rows") or []
    points = []
    for row in rows:
        value = to_float(row.get("amount"))
        timestamp = to_int(row.get("dataTime"))
        if value is None or timestamp is None:
            continue
        points.append([timestamp, value])
    points.sort(key=lambda item: item[0])
    return points


def trend_metrics(values: list[float], window: int = 30) -> dict[str, Any]:
    """Descrittori della forma della curva ROI cumulata.

    slope            pendenza della retta di regressione (punti % al giorno)
    r2               quanto la crescita e' lineare/costante (0-1)
    pos_ratio        quota di giornate in rialzo sulle giornate in movimento
    curve_dd         discesa massima dalla vetta precedente (punti %)
    underwater_ratio quota di giorni sotto un massimo precedente
    up_down_ratio    somma dei rialzi / somma dei ribassi
    down_streak      serie piu' lunga di giorni consecutivi in perdita
    last30_gain      ROI guadagnato nell'ultima finestra
    """
    count = len(values)
    if count < 3:
        return {}

    mean_x = (count - 1) / 2
    mean_y = sum(values) / count
    sxx = sum((index - mean_x) ** 2 for index in range(count))
    sxy = sum((index - mean_x) * (value - mean_y) for index, value in enumerate(values))
    slope = sxy / sxx if sxx else 0.0
    intercept = mean_y - slope * mean_x
    ss_tot = sum((value - mean_y) ** 2 for value in values)
    ss_res = sum(
        (value - (intercept + slope * index)) ** 2 for index, value in enumerate(values)
    )
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0

    diffs = [after - before for before, after in zip(values, values[1:])]
    up_days = sum(1 for diff in diffs if diff > 0)
    down_days = sum(1 for diff in diffs if diff < 0)
    pos_ratio = up_days / (up_days + down_days) if (up_days + down_days) else 0.0
    gains = sum(diff for diff in diffs if diff > 0)
    losses = -sum(diff for diff in diffs if diff < 0)
    # Il rapporto viene limitato: senza ribassi il valore sarebbe infinito.
    up_down_ratio = min(gains / losses, 10.0) if losses > 0 else (10.0 if gains > 0 else 0.0)

    peak = values[0]
    curve_dd = 0.0
    underwater = 0
    for value in values:
        peak = max(peak, value)
        drop = peak - value
        curve_dd = max(curve_dd, drop)
        if drop > 0:
            underwater += 1

    streak = 0
    down_streak = 0
    for diff in diffs:
        streak = streak + 1 if diff < 0 else 0
        down_streak = max(down_streak, streak)

    recent = values[-1] - values[-window] if count > window else values[-1] - values[0]

    return {
        "slope": round(slope, 4),
        "r2": round(r2, 4),
        "pos_ratio": round(pos_ratio, 4),
        "curve_dd": round(curve_dd, 4),
        "underwater_ratio": round(underwater / count, 4),
        "up_down_ratio": round(up_down_ratio, 4),
        "down_streak": down_streak,
        "last30_gain": round(recent, 4),
        "up_days": up_days,
        "down_days": down_days,
        "points": count,
    }


def parse_curve(data: dict[str, Any], cycle_days: int) -> tuple[dict[str, Any], list[list[float]], list[list[float]]]:
    """Metriche di trend + serie ROI e PnL del ciclo richiesto."""
    roi_points = extract_points(data.get("roiRows"))
    pnl_points = extract_points(data.get("pnlRows"))
    metrics = trend_metrics([value for _, value in roi_points], window=min(30, max(cycle_days // 3, 1)))
    return metrics, roi_points, pnl_points


def parse_detail(detail: dict[str, Any]) -> dict[str, Any]:
    items = {
        item.get("showColumnCode"): item.get("comparedValue")
        for item in (detail.get("itemVoList") or [])
    }
    settled_ms = to_int(detail.get("settledStartTime"))
    settled_at = (
        datetime.fromtimestamp(settled_ms / 1000, tz=timezone.utc).date().isoformat()
        if settled_ms
        else None
    )
    return {
        "settled_days": to_int(detail.get("settledInDays")),
        "settled_at": settled_at,
        "total_equity": to_float(detail.get("totalEquity")),
        "profit_share_pct": to_float(detail.get("distributeRatio")),
        "roi_all_pct": to_float(items.get("profit_rate")),
        "mdd_all_pct": to_float(items.get("max_retracement")),
        "total_profit_all": to_float(items.get("income")),
        "total_copiers": to_int(items.get("total_followers")) or to_int(detail.get("totalFollowers")),
        "enriched_at": utc_now(),
    }


def enrich_trader(page: Any, uid: str, cycles: tuple[int, ...], args: argparse.Namespace) -> str:
    """Arricchisce un trader e ritorna lo stato: ok, not_elite, no_data, error."""
    store = args.store
    payload = js_post(
        page,
        "/v1/trigger/trace/public/traderDetailPageV2",
        {"languageType": 0, "traderUid": uid},
        args.attempts,
        args.delay,
    )

    status = "error"
    if payload is None:
        status = "error"
    elif str(payload.get("code")) == NOT_ELITE_TRADER_CODE:
        status = "not_elite"
    elif str(payload.get("code")) in ("00000", "200"):
        status = "ok"
        record = parse_detail(payload.get("data") or {})
        record["trader_uid"] = uid
        store.upsert_trader(record)
        for cycle in cycles:
            time.sleep(args.delay)
            data = js_data(
                page,
                "/v1/trigger/trace/public/cycleData",
                {"languageType": 0, "triggerUserId": uid, "cycleTime": cycle},
                args.attempts,
                args.delay,
            )
            if data is None:
                continue
            stats = parse_cycle(data.get("statisticsDTO") or {})
            metrics, roi_points, pnl_points = parse_curve(data, cycle)
            stats.update(metrics)
            store.upsert_cycle(uid, cycle, stats)
            if roi_points:
                store.upsert_series(uid, cycle, "roi", roi_points)
            if pnl_points:
                store.upsert_series(uid, cycle, "pnl", pnl_points)
    else:
        status = "no_data"

    record = {"trader_uid": uid, "enriched_at": utc_now(), "enrich_status": status}
    if status == "ok":
        record["series_at"] = utc_now()
    store.upsert_trader(record)
    store.conn.commit()
    return status


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Arricchisce i trader con ROI/MDD per finestra temporale (7/30/90 giorni).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--db", default=DEFAULT_DB, help="percorso del database SQLite")
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help="cartella del profilo browser")
    parser.add_argument("--channel", default=DEFAULT_CHANNEL, help="canale browser (msedge, chrome)")
    parser.add_argument("--headed", action="store_true", help="mostra la finestra del browser")
    parser.add_argument(
        "--cycles",
        nargs="+",
        type=int,
        default=list(DEFAULT_CYCLES),
        help="finestre temporali in giorni da scaricare per ogni trader",
    )
    parser.add_argument("--limit", type=int, default=0, help="numero massimo di trader (0 = tutti)")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="riscarica anche i trader gia' arricchiti",
    )
    parser.add_argument("--delay", type=float, default=1.0, help="pausa in secondi tra le chiamate")
    parser.add_argument("--attempts", type=int, default=3, help="tentativi per chiamata")
    parser.add_argument("--settle", type=float, default=6.0, help="attesa iniziale per l'anti-bot")
    parser.add_argument("--timeout", type=int, default=60, help="timeout di navigazione in secondi")
    parser.add_argument("--login", action="store_true", help="apre il browser per il login manuale")
    parser.add_argument("-v", "--verbose", action="store_true", help="log dettagliato")
    return parser.parse_args(argv)


def run_login(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        context = launch_browser(playwright, args)
        page = context.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=args.timeout * 1000)
        print(
            "\nFinestra del browser aperta su Bitget.\n"
            "1. Effettua il login con utente e password (e 2FA) direttamente nella finestra.\n"
            "2. Torna qui e premi INVIO per salvare la sessione nel profilo.\n"
            f"Profilo: {os.path.abspath(args.profile)}\n"
        )
        try:
            input("Premi INVIO quando hai finito... ")
        except EOFError:
            page.wait_for_timeout(15000)
        context.close()
    print("Sessione salvata. Le prossime esecuzioni la riuseranno.")
    return 0


def main(argv: list[str] | None = None) -> int:
    setup_console()
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )

    if args.login:
        return run_login(args)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "Playwright non installato.\n"
            "Installa le dipendenze con:\n"
            "    .venv\\Scripts\\python.exe -m pip install -r requirements.txt"
        )
        return 2

    store = TraderStore(args.db)
    args.store = store
    targets = store.pending_enrichment(limit=args.limit or None, refresh=args.refresh)
    if not targets:
        print("Nessun trader da arricchire. Esegui prima scan_bitget.py, oppure usa --refresh.")
        store.close()
        return 0

    LOG.info(
        "Arricchimento di %s trader (finestre: %s)", len(targets), ", ".join(f"{c}g" for c in args.cycles)
    )

    done = 0
    failures = 0
    counts: dict[str, int] = {}
    started = time.time()
    with sync_playwright() as playwright:
        context = launch_browser(playwright, args)
        page = context.new_page()
        wait_for_anti_bot(page, args)

        for index, row in enumerate(targets, start=1):
            uid = row["trader_uid"]
            label = f"[{index}/{len(targets)}] {str(row['nick_name'])[:28]:<28}"
            try:
                status = enrich_trader(page, uid, tuple(args.cycles), args)
            except Exception as exc:  # la sessione puo' decadere: si riprova una volta
                status = "error"
                LOG.warning("%s errore: %s", label, str(exc)[:120])
                try:
                    wait_for_anti_bot(page, args)
                except Exception:
                    pass
            counts[status] = counts.get(status, 0) + 1
            if status == "ok":
                done += 1
                LOG.info("%s ok", label)
            else:
                failures += 1
                LOG.warning("%s %s", label, status)
            time.sleep(args.delay)

        context.close()
    store.close()

    elapsed = time.time() - started
    detail = ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
    print(
        f"\nArricchiti {done} trader, {failures} senza dati ({detail}), in {elapsed / 60:.1f} minuti.\n"
        f"Ora puoi classificare i trader con:  python rank_traders.py"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
