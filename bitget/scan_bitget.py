#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Scanner della leaderboard "Copy Trading Futures" di Bitget (endpoint pubblico).

Cosa fa
-------
1. Interroga l'endpoint JSON pubblico usato dal sito
   (https://www.bitget.com/v1/trigger/public/uta/rankingList) senza browser:
   il payload e' identico a quello che la pagina invia quando clicchi sulle
   intestazioni di colonna.
2. Scarica tre classifiche ordinate per Total profit, Copiers' profit e ROI,
   paginando fino all'esaurimento dei risultati.
3. Fa il merge dei tre risultati (rank per criterio, presenze, punteggio di
   consenso) e salva tutto in SQLite tramite bitget_store.

Ordine dei criteri (sortRule) usati dal frontend Bitget:
    5  -> Total profit
    10 -> Copiers' profit
    2  -> ROI
    8  -> Max copiers (disponibile via --criteria)

Questa leaderboard e' pubblica e mostra una finestra di 30 giorni. Per ottenere
ROI/MDD a 7, 30 e 90 giorni e l'anzianita' del trader serve enrich_bitget.py,
perche' quegli endpoint sono protetti dall'anti-bot (OpenRASP) e richiedono una
sessione di browser reale.

Esempi
------
    python scan_bitget.py                        # scan completo + report
    python scan_bitget.py --pages 2 --top 15     # solo 2 pagine per criterio
    python scan_bitget.py --auth-check           # verifica API key Bitget
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import logging
import os
import sys
import time
from typing import Any, Iterator
from urllib.parse import urlencode

import requests

from bitget_store import DEFAULT_DB, TraderStore, to_float, to_int, utc_now

LOG = logging.getLogger("scan_bitget")

LEADERBOARD_URL = "https://www.bitget.com/v1/trigger/public/uta/rankingList"
WEB_ORIGIN = "https://www.bitget.com"
REFERER = "https://www.bitget.com/copy-trading/futures"
API_BASE = "https://api.bitget.com"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Il backend tronca pageSize a 30 elementi.
MAX_PAGE_SIZE = 30

CRITERIA: dict[str, dict[str, Any]] = {
    "total_profit": {"label": "Total profit", "sort_rule": 5},
    "copier_profit": {"label": "Copiers' profit", "sort_rule": 10},
    "roi": {"label": "ROI", "sort_rule": 2},
    "max_copiers": {"label": "Max copiers", "sort_rule": 8},
}

# Endpoint usato per verificare che le API key siano valide (sola lettura).
AUTH_CHECK_ENDPOINT = "/api/v2/mix/account/accounts"
AUTH_CHECK_PARAMS = {"productType": "USDT-FUTURES"}


def setup_console() -> None:
    """Evita UnicodeEncodeError sui nickname non latini nei terminali Windows."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


# --------------------------------------------------------------------------
# client HTTP verso l'endpoint pubblico della leaderboard
# --------------------------------------------------------------------------
class LeaderboardClient:
    """Client per l'endpoint pubblico della leaderboard copy trading."""

    def __init__(
        self,
        page_size: int = MAX_PAGE_SIZE,
        timeout: int = 30,
        delay: float = 0.6,
        retries: int = 3,
        cookie: str | None = None,
        user_agent: str = USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        self.page_size = min(page_size, MAX_PAGE_SIZE)
        self.timeout = timeout
        self.delay = delay
        self.retries = retries
        self.requests_made = 0
        # Totale di trader nella classifica dell'ultimo criterio scansionato
        # (campo maxShowSizes della risposta).
        self.last_total_available: int | None = None
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "accept": "application/json, text/plain, */*",
                "content-type": "application/json",
                "accept-language": "en-US,en;q=0.9",
                "origin": WEB_ORIGIN,
                "referer": REFERER,
                "user-agent": user_agent,
            }
        )
        if cookie:
            self.session.headers["cookie"] = cookie

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                if self.delay:
                    time.sleep(self.delay)
                response = self.session.post(
                    LEADERBOARD_URL, json=payload, timeout=self.timeout
                )
                self.requests_made += 1
                response.raise_for_status()
                data = response.json()
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                wait = min(2 ** attempt, 15)
                LOG.warning(
                    "richiesta fallita (tentativo %s/%s): %s - riprovo tra %ss",
                    attempt,
                    self.retries,
                    exc,
                    wait,
                )
                time.sleep(wait)
                continue

            code = str(data.get("code"))
            if code not in ("200", "00000"):
                raise RuntimeError(
                    f"Bitget ha risposto con code={code} msg={data.get('msg')!r}"
                )
            return data.get("data") or {}

        raise RuntimeError(f"impossibile contattare la leaderboard: {last_error}")

    def fetch_page(self, sort_rule: int, page_no: int) -> dict[str, Any]:
        return self._post(
            {
                "languageType": 0,
                "sortRule": sort_rule,
                "sortFlag": 0,
                "pageNo": page_no,
                "pageSize": self.page_size,
            }
        )

    def iter_criterion(
        self, criterion: str, max_pages: int | None = None
    ) -> Iterator[tuple[dict[str, Any], int, int]]:
        """Genera (row, rank globale, page_no) per un criterio di ordinamento."""
        sort_rule = CRITERIA[criterion]["sort_rule"]
        label = CRITERIA[criterion]["label"]
        page_no = 1
        seen = 0
        total_available: int | None = None
        self.last_total_available = None

        while True:
            data = self.fetch_page(sort_rule, page_no)
            rows = data.get("rows") or []

            if total_available is None:
                total_available = to_int(data.get("maxShowSizes"))
                self.last_total_available = total_available
                if total_available:
                    LOG.info("  %s: %s trader disponibili", label, total_available)

            for index, row in enumerate(rows):
                yield row, seen + index + 1, page_no
            seen += len(rows)

            page_no += 1
            if not rows or not data.get("nextFlag"):
                break
            if max_pages is not None and page_no > max_pages:
                break
            if total_available and seen >= total_available:
                break

        LOG.info("  %s: raccolti %s trader in %s pagine", label, seen, page_no - 1)


# --------------------------------------------------------------------------
# normalizzazione delle righe
# --------------------------------------------------------------------------
def parse_trader(row: dict[str, Any], fetched_at: str) -> dict[str, Any]:
    """Trasforma una riga grezza della leaderboard in un record piatto."""
    items = {
        item.get("showColumnCode"): item.get("comparedValue")
        for item in (row.get("itemVoList") or [])
    }
    view = row.get("viewDataVO") or {}
    grade = row.get("traderGrade") or {}
    labels = [
        label.get("name")
        for label in (row.get("newLabels") or [])
        if label.get("name")
    ]

    # klineProfit contiene 30 punti per trader: escluso dal raw per non
    # gonfiare il database.
    raw = {key: value for key, value in row.items() if key != "klineProfit"}

    return {
        "trader_uid": str(row.get("traderUid") or row.get("userName") or ""),
        "nick_name": row.get("traderNickName")
        or row.get("displayName")
        or row.get("userName"),
        "grade": grade.get("gradeName"),
        "copiers": to_int(row.get("followCount")),
        "max_copiers": to_int(row.get("maxFollowCount")),
        "roi_pct": to_float(items.get("profit_rate")) or to_float(view.get("profitRate")),
        "total_profit": to_float(view.get("totalProfit"))
        or to_float(items.get("total_income")),
        "copier_profit": to_float(items.get("total_follow_profit")),
        "aum": to_float(items.get("total_follow_trade_amount")),
        "mdd_pct": to_float(items.get("max_retracement")),
        "pnl_30d": to_float(items.get("total_income")),
        "trade_frequency": to_int(view.get("tradeFrequency")),
        "labels": ", ".join(labels) if labels else None,
        "open_symbols": ", ".join(row.get("openFollowProducts") or []) or None,
        "trader_type": to_int(row.get("type")),
        "is_exclusive": int(bool(row.get("isExclusiveTrader"))),
        "can_trace": int(bool(row.get("canTrace"))),
        "first_seen_at": fetched_at,
        "last_seen_at": fetched_at,
        "raw_json": json.dumps(raw, ensure_ascii=False, separators=(",", ":")),
    }


# --------------------------------------------------------------------------
# scansione
# --------------------------------------------------------------------------
def scan(
    client: LeaderboardClient,
    store: TraderStore,
    criteria: list[str],
    pages: int,
    page_size: int,
) -> int:
    scan_id = store.start_scan(criteria, pages, page_size)
    fetched_at = utc_now()
    traders: dict[str, dict[str, Any]] = {}

    for criterion in criteria:
        sort_rule = CRITERIA[criterion]["sort_rule"]
        LOG.info("Scansione criterio '%s' (sortRule=%s)", CRITERIA[criterion]["label"], sort_rule)
        collected = 0
        for row, rank, page_no in client.iter_criterion(criterion, max_pages=pages or None):
            record = parse_trader(row, fetched_at)
            uid = record["trader_uid"]
            if not uid:
                LOG.debug("riga senza traderUid ignorata: %s", record.get("nick_name"))
                continue
            collected += 1
            traders[uid] = record
            store.upsert_trader(record)
            store.upsert_rank(scan_id, criterion, uid, rank, page_no, sort_rule, fetched_at)
        store.save_criterion_stats(
            scan_id, criterion, sort_rule, collected, client.last_total_available
        )
        store.conn.commit()

    merged_count = store.build_merged(scan_id)
    store.finish_scan(scan_id, client.requests_made, len(traders))
    LOG.info(
        "Scansione %s completata: %s trader distinti, %s righe nel merge, %s richieste HTTP",
        scan_id,
        len(traders),
        merged_count,
        client.requests_made,
    )
    return scan_id


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------
def money(value: float | None) -> str:
    return "-" if value is None else f"{value:,.2f}"


def percent(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}%"


def rank_text(value: int | None) -> str:
    return "-" if value is None else str(value)


def print_criteria(
    store: TraderStore, scan_id: int, criteria: list[str], top: int
) -> None:
    for criterion in criteria:
        rows = store.conn.execute(
            """SELECT r.rank, t.nick_name, t.total_profit, t.copier_profit,
                      t.roi_pct, t.aum, t.mdd_pct
               FROM trader_ranks r
               JOIN traders t USING (trader_uid)
               WHERE r.scan_id = ? AND r.criterion = ?
               ORDER BY r.rank ASC LIMIT ?""",
            (scan_id, criterion, top),
        ).fetchall()
        print()
        print(
            f"--- {CRITERIA[criterion]['label']} "
            f"(sortRule={CRITERIA[criterion]['sort_rule']}) ---"
        )
        for row in rows:
            print(
                f"{row['rank']:>4}. {str(row['nick_name'])[:26]:<26} "
                f"tot {money(row['total_profit']):>12} | "
                f"cop {money(row['copier_profit']):>12} | "
                f"roi {percent(row['roi_pct']):>8} | "
                f"mdd {percent(row['mdd_pct']):>7} | "
                f"aum {money(row['aum']):>12}"
            )


def print_merged(
    store: TraderStore, scan_id: int, top: int, min_appearances: int
) -> None:
    rows = store.conn.execute(
        """SELECT m.*, t.nick_name, t.copiers, t.roi_pct, t.total_profit,
                  t.copier_profit, t.aum, t.mdd_pct
           FROM trader_merged m
           JOIN traders t USING (trader_uid)
           WHERE m.scan_id = ? AND m.appearances >= ?
           ORDER BY m.merge_score DESC, m.appearances DESC, m.best_rank ASC
           LIMIT ?""",
        (scan_id, min_appearances, top),
    ).fetchall()
    print()
    print(f"=== MERGE DEI CRITERI (scan_id={scan_id}) - top {len(rows)} ===")
    header = (
        f"{'#':>3}  {'trader':<24} {'score':>6} {'pres':>4} "
        f"{'rk tot':>6} {'rk cop':>6} {'rk roi':>6} "
        f"{'tot profit':>12} {'cop profit':>12} {'roi':>8} {'mdd':>7} "
        f"{'aum':>12} {'copiers':>8}"
    )
    print(header)
    print("-" * len(header))
    for index, row in enumerate(rows, start=1):
        copiers = row["copiers"]
        print(
            f"{index:>3}  {str(row['nick_name'])[:24]:<24} {row['merge_score']:>6.1f} "
            f"{row['appearances']:>4} "
            f"{rank_text(row['rank_total_profit']):>6} "
            f"{rank_text(row['rank_copier_profit']):>6} "
            f"{rank_text(row['rank_roi']):>6} "
            f"{money(row['total_profit']):>12} {money(row['copier_profit']):>12} "
            f"{percent(row['roi_pct']):>8} {percent(row['mdd_pct']):>7} "
            f"{money(row['aum']):>12} {copiers if copiers is not None else '-':>8}"
        )


def export_json(store: TraderStore, scan_id: int, path: str) -> None:
    payload = store.export_rows(
        """SELECT m.*, t.nick_name, t.grade, t.copiers, t.max_copiers, t.roi_pct,
                  t.total_profit, t.copier_profit, t.aum, t.mdd_pct, t.pnl_30d,
                  t.trade_frequency, t.labels, t.open_symbols
           FROM trader_merged m
           JOIN traders t USING (trader_uid)
           WHERE m.scan_id = ?
           ORDER BY m.merge_score DESC""",
        (scan_id,),
    )
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(store.to_json(payload))
    LOG.info("esportati %s record in %s", len(payload), path)


# --------------------------------------------------------------------------
# autenticazione (API key ufficiali)
# --------------------------------------------------------------------------
def load_credentials(config_path: str | None = None) -> dict[str, str] | None:
    """Legge le API key Bitget da variabili d'ambiente o da config.json.

    Variabili: BITGET_API_KEY, BITGET_API_SECRET, BITGET_PASSPHRASE
    config.json: {"bitget": {"api_key": "...", "api_secret": "...",
                             "passphrase": "..."}}
    """
    credentials = {
        "api_key": os.environ.get("BITGET_API_KEY", ""),
        "api_secret": os.environ.get("BITGET_API_SECRET", ""),
        "passphrase": os.environ.get("BITGET_PASSPHRASE", ""),
    }
    path = config_path or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "config.json"
    )
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as handle:
                section = (json.load(handle) or {}).get("bitget") or {}
        except (OSError, ValueError) as exc:
            LOG.warning("config.json non leggibile (%s)", exc)
            section = {}
        for key in credentials:
            credentials[key] = credentials[key] or str(section.get(key) or "")

    if not all(credentials.values()):
        return None
    return credentials


def signed_get(
    credentials: dict[str, str], path: str, params: dict[str, str] | None = None
) -> dict[str, Any]:
    """GET firmato verso api.bitget.com (non logga mai le credenziali)."""
    query = ("?" + urlencode(sorted(params.items()))) if params else ""
    timestamp = str(int(time.time() * 1000))
    signature = base64.b64encode(
        hmac.new(
            credentials["api_secret"].encode(),
            (timestamp + "GET" + path + query).encode(),
            hashlib.sha256,
        ).digest()
    ).decode()

    response = requests.get(
        API_BASE + path + query,
        headers={
            "ACCESS-KEY": credentials["api_key"],
            "ACCESS-SIGN": signature,
            "ACCESS-TIMESTAMP": timestamp,
            "ACCESS-PASSPHRASE": credentials["passphrase"],
            "Content-Type": "application/json",
            "locale": "it-IT",
        },
        timeout=30,
    )
    return response.json()


def run_auth_check(config_path: str | None = None) -> int:
    credentials = load_credentials(config_path)
    if not credentials:
        print(
            "Credenziali non trovate.\n"
            "Imposta BITGET_API_KEY / BITGET_API_SECRET / BITGET_PASSPHRASE\n"
            'oppure aggiungi a config.json:  "bitget": {"api_key": "...", '
            '"api_secret": "...", "passphrase": "..."}'
        )
        return 2

    print(f"Verifico le API key (key ...{credentials['api_key'][-6:]})")
    result = signed_get(credentials, AUTH_CHECK_ENDPOINT, AUTH_CHECK_PARAMS)
    code = str(result.get("code"))
    if code in ("200", "00000"):
        accounts = result.get("data") or []
        print(f"OK - credenziali valide, {len(accounts)} account futures restituiti")
        return 0
    print(f"KO - code={code} msg={result.get('msg')!r}")
    return 1


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Scansiona la leaderboard Copy Trading Futures di Bitget "
            "e salva i risultati in SQLite."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--db", default=DEFAULT_DB, help="percorso del database SQLite")
    parser.add_argument(
        "--criteria",
        nargs="+",
        default=["total_profit", "copier_profit", "roi"],
        choices=list(CRITERIA),
        help="criteri di ordinamento da scansionare",
    )
    parser.add_argument("--pages", type=int, default=0, help="pagine per criterio (0 = tutte)")
    parser.add_argument(
        "--page-size",
        type=int,
        default=MAX_PAGE_SIZE,
        help=f"elementi per pagina (max {MAX_PAGE_SIZE})",
    )
    parser.add_argument("--delay", type=float, default=0.6, help="pausa in secondi tra le richieste")
    parser.add_argument("--retries", type=int, default=3, help="tentativi per richiesta")
    parser.add_argument("--timeout", type=int, default=30, help="timeout HTTP in secondi")
    parser.add_argument("--top", type=int, default=25, help="righe mostrate nei report")
    parser.add_argument(
        "--min-appearances",
        type=int,
        default=1,
        help="minimo numero di classifiche in cui deve comparire un trader",
    )
    parser.add_argument("--export-json", metavar="PATH", help="esporta il merge in JSON")
    parser.add_argument("--cookie", help="cookie di sessione web (opzionale)")
    parser.add_argument("--user-agent", default=USER_AGENT, help="User-Agent da usare")
    parser.add_argument(
        "--auth-check", action="store_true", help="verifica le API key Bitget e termina"
    )
    parser.add_argument("--config", help="percorso alternativo di config.json per le API key")
    parser.add_argument("--no-report", action="store_true", help="salta la stampa dei report")
    parser.add_argument("-v", "--verbose", action="store_true", help="log dettagliato")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    setup_console()
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.auth_check:
        return run_auth_check(args.config)

    client = LeaderboardClient(
        page_size=args.page_size,
        timeout=args.timeout,
        delay=args.delay,
        retries=args.retries,
        cookie=args.cookie,
        user_agent=args.user_agent,
    )

    with TraderStore(args.db) as store:
        scan_id = scan(client, store, args.criteria, args.pages, client.page_size)
        if args.export_json:
            export_json(store, scan_id, args.export_json)
        if not args.no_report:
            print_criteria(store, scan_id, args.criteria, args.top)
            print_merged(store, scan_id, args.top, args.min_appearances)
            print()
            print(f"Database: {os.path.abspath(args.db)}")
            total = store.conn.execute("SELECT COUNT(*) FROM traders").fetchone()[0]
            print(f"Trader nel database: {total}")
            print("Suggerimento: esegui enrich_bitget.py per ROI/MDD a 7/30/90 giorni.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
