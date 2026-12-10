#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Schema e accesso al database SQLite condiviso dagli strumenti Bitget.

Tabelle
-------
scans           una riga per esecuzione di scan_bitget.py
scan_criteria   quanti trader sono stati raccolti per ogni criterio
traders         anagrafica + metriche pubbliche (30 giorni) + dati arricchiti
trader_ranks    posizione di ogni trader in ogni classifica, per scansione
trader_merged   merge dei criteri: rank per criterio, presenze, merge_score
trader_cycles   metriche per finestra temporale (7/30/90 giorni) per trader

I campi di `traders` fino a `raw_json` arrivano dall'endpoint pubblico della
leaderboard; i campi `settled_*`, `*_all_*`, `total_equity`, `profit_share_pct`,
`enrich_status` e `trader_type` vengono gestiti da enrich_bitget.py (browser) o
da scan_bitget.py e restano NULL finche' non vengono popolati.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any, Iterable

DEFAULT_DB = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "bitget_traders.db"
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    scan_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    criteria      TEXT NOT NULL,
    pages         INTEGER,
    page_size     INTEGER,
    requests      INTEGER DEFAULT 0,
    traders_seen  INTEGER DEFAULT 0,
    notes         TEXT
);

CREATE TABLE IF NOT EXISTS scan_criteria (
    scan_id         INTEGER NOT NULL REFERENCES scans(scan_id) ON DELETE CASCADE,
    criterion       TEXT    NOT NULL,
    sort_rule       INTEGER,
    rows_collected  INTEGER,
    total_available INTEGER,
    PRIMARY KEY (scan_id, criterion)
);

CREATE TABLE IF NOT EXISTS traders (
    trader_uid       TEXT PRIMARY KEY,
    nick_name        TEXT,
    grade            TEXT,
    copiers          INTEGER,
    max_copiers      INTEGER,
    roi_pct          REAL,
    total_profit     REAL,
    copier_profit    REAL,
    aum              REAL,
    mdd_pct          REAL,
    pnl_30d          REAL,
    trade_frequency  INTEGER,
    labels           TEXT,
    open_symbols     TEXT,
    is_exclusive     INTEGER,
    can_trace        INTEGER,
    first_seen_at    TEXT,
    last_seen_at     TEXT,
    raw_json         TEXT
);

CREATE TABLE IF NOT EXISTS trader_ranks (
    scan_id     INTEGER NOT NULL REFERENCES scans(scan_id) ON DELETE CASCADE,
    criterion   TEXT    NOT NULL,
    trader_uid  TEXT    NOT NULL,
    rank        INTEGER NOT NULL,
    page_no     INTEGER,
    sort_rule   INTEGER,
    scraped_at  TEXT,
    PRIMARY KEY (scan_id, criterion, trader_uid)
);

CREATE TABLE IF NOT EXISTS trader_merged (
    scan_id             INTEGER NOT NULL REFERENCES scans(scan_id) ON DELETE CASCADE,
    trader_uid          TEXT    NOT NULL,
    rank_total_profit   INTEGER,
    rank_copier_profit  INTEGER,
    rank_roi            INTEGER,
    appearances         INTEGER NOT NULL,
    best_rank           INTEGER,
    avg_percentile      REAL,
    merge_score         REAL,
    PRIMARY KEY (scan_id, trader_uid)
);

CREATE TABLE IF NOT EXISTS trader_cycles (
    trader_uid          TEXT    NOT NULL,
    cycle_days          INTEGER NOT NULL,
    roi_pct             REAL,
    mdd_pct             REAL,
    profit              REAL,
    winning_rate        REAL,
    profit_trades       INTEGER,
    loss_trades         INTEGER,
    total_trades        INTEGER,
    largest_profit      REAL,
    largest_loss        REAL,
    total_follow_profit REAL,
    total_followers     INTEGER,
    aum                 REAL,
    trade_frequency     REAL,
    fetched_at          TEXT,
    PRIMARY KEY (trader_uid, cycle_days)
);

-- Serie giornaliera della curva ROI/profitto (una riga per trader/ciclo/tipo).
-- `points` e' un JSON [[timestamp_ms, valore], ...].
CREATE TABLE IF NOT EXISTS trader_series (
    trader_uid  TEXT    NOT NULL,
    cycle_days  INTEGER NOT NULL,
    kind        TEXT    NOT NULL,
    points      TEXT,
    updated_at  TEXT,
    PRIMARY KEY (trader_uid, cycle_days, kind)
);

CREATE INDEX IF NOT EXISTS idx_ranks_trader ON trader_ranks (trader_uid, criterion);
CREATE INDEX IF NOT EXISTS idx_cycles_trader ON trader_cycles (trader_uid);
CREATE INDEX IF NOT EXISTS idx_series_trader ON trader_series (trader_uid);

CREATE VIEW IF NOT EXISTS latest_merged AS
SELECT m.*, t.nick_name, t.grade, t.copiers, t.max_copiers, t.roi_pct,
       t.total_profit, t.copier_profit, t.aum, t.mdd_pct, t.pnl_30d,
       t.trade_frequency, t.labels, t.open_symbols, t.settled_days,
       t.last_seen_at
FROM trader_merged m
JOIN traders t USING (trader_uid)
WHERE m.scan_id = (SELECT MAX(scan_id) FROM scans);
"""

# Colonne aggiunte dopo la prima versione: il DB viene migrato in automatico.
TRADER_COLUMNS_ADDED = {
    "enrich_status": "TEXT",
    "trader_type": "INTEGER",
    "series_at": "TEXT",
    "settled_days": "INTEGER",
    "settled_at": "TEXT",
    "total_equity": "REAL",
    "profit_share_pct": "REAL",
    "roi_all_pct": "REAL",
    "mdd_all_pct": "REAL",
    "total_profit_all": "REAL",
    "total_copiers": "INTEGER",
    "enriched_at": "TEXT",
}

# Colonne di trend aggiunte a trader_cycles (curva ROI nel tempo).
CYCLE_COLUMNS_ADDED = {
    "slope": "REAL",
    "r2": "REAL",
    "pos_ratio": "REAL",
    "curve_dd": "REAL",
    "underwater_ratio": "REAL",
    "up_down_ratio": "REAL",
    "down_streak": "INTEGER",
    "last30_gain": "REAL",
    "up_days": "INTEGER",
    "down_days": "INTEGER",
    "points": "INTEGER",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class TraderStore:
    """Wrapper SQLite usato da scanner, arricchimento e interrogazione."""

    def __init__(self, path: str = DEFAULT_DB) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        existing = {row["name"] for row in self.conn.execute("PRAGMA table_info(traders)")}
        for column, column_type in TRADER_COLUMNS_ADDED.items():
            if column not in existing:
                self.conn.execute(f"ALTER TABLE traders ADD COLUMN {column} {column_type}")

        existing_cycle = {row["name"] for row in self.conn.execute("PRAGMA table_info(trader_cycles)")}
        for column, column_type in CYCLE_COLUMNS_ADDED.items():
            if column not in existing_cycle:
                self.conn.execute(f"ALTER TABLE trader_cycles ADD COLUMN {column} {column_type}")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "TraderStore":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    # ---------------- scansioni ----------------

    def start_scan(self, criteria: Iterable[str], pages: int, page_size: int) -> int:
        cursor = self.conn.execute(
            "INSERT INTO scans (started_at, criteria, pages, page_size) VALUES (?, ?, ?, ?)",
            (utc_now(), ",".join(criteria), pages, page_size),
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def finish_scan(
        self, scan_id: int, requests_made: int, traders_seen: int, notes: str = ""
    ) -> None:
        self.conn.execute(
            """UPDATE scans
               SET finished_at = ?, requests = ?, traders_seen = ?, notes = ?
               WHERE scan_id = ?""",
            (utc_now(), requests_made, traders_seen, notes or None, scan_id),
        )
        self.conn.commit()

    def latest_scan_id(self) -> int | None:
        row = self.conn.execute("SELECT MAX(scan_id) AS scan_id FROM scans").fetchone()
        return row["scan_id"] if row and row["scan_id"] is not None else None

    def save_criterion_stats(
        self,
        scan_id: int,
        criterion: str,
        sort_rule: int,
        rows_collected: int,
        total_available: int | None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO scan_criteria
                   (scan_id, criterion, sort_rule, rows_collected, total_available)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(scan_id, criterion) DO UPDATE SET
                   rows_collected = excluded.rows_collected,
                   total_available = excluded.total_available""",
            (scan_id, criterion, sort_rule, rows_collected, total_available),
        )
        self.conn.commit()

    def criterion_totals(self, scan_id: int) -> dict[str, int]:
        """Numerosita' di ogni classifica (serve per calcolare i percentili)."""
        rows = self.conn.execute(
            "SELECT criterion, rows_collected, total_available FROM scan_criteria WHERE scan_id = ?",
            (scan_id,),
        ).fetchall()
        return {
            row["criterion"]: row["total_available"] or row["rows_collected"] or 1
            for row in rows
        }

    # ---------------- trader ----------------

    def upsert_trader(self, record: dict[str, Any]) -> None:
        """Inserisce o aggiorna i campi presenti nel record, senza azzerare gli altri."""
        columns = list(record.keys())
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(
            f"{column} = excluded.{column}"
            for column in columns
            if column not in ("trader_uid", "first_seen_at")
        )
        sql = f"""INSERT INTO traders ({', '.join(columns)}) VALUES ({placeholders})
                  ON CONFLICT(trader_uid) DO UPDATE SET {updates}"""
        if not updates:
            sql = f"""INSERT INTO traders ({', '.join(columns)}) VALUES ({placeholders})
                      ON CONFLICT(trader_uid) DO NOTHING"""
        self.conn.execute(sql, [record.get(column) for column in columns])

    def upsert_rank(
        self,
        scan_id: int,
        criterion: str,
        trader_uid: str,
        rank: int,
        page_no: int,
        sort_rule: int,
        scraped_at: str,
    ) -> None:
        self.conn.execute(
            """INSERT INTO trader_ranks
                   (scan_id, criterion, trader_uid, rank, page_no, sort_rule, scraped_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(scan_id, criterion, trader_uid) DO UPDATE SET
                   rank = MIN(trader_ranks.rank, excluded.rank)""",
            (scan_id, criterion, trader_uid, rank, page_no, sort_rule, scraped_at),
        )

    def build_merged(self, scan_id: int) -> int:
        """Unisce i ranking: rank per criterio, presenze e punteggio di consenso."""
        rows = self.conn.execute(
            "SELECT criterion, trader_uid, rank FROM trader_ranks WHERE scan_id = ?",
            (scan_id,),
        ).fetchall()
        if not rows:
            return 0

        totals = self.criterion_totals(scan_id)
        merged: dict[str, dict[str, Any]] = {}
        for row in rows:
            entry = merged.setdefault(
                row["trader_uid"], {"ranks": {}, "percentiles": [], "appearances": 0}
            )
            entry["ranks"][row["criterion"]] = row["rank"]
            entry["appearances"] += 1
            size = totals.get(row["criterion"], 1)
            # percentile 1.0 = primo in classifica, 0.0 = ultimo.
            entry["percentiles"].append(1.0 - (row["rank"] - 1) / max(size - 1, 1))

        payload = []
        for trader_uid, entry in merged.items():
            ranks = entry["ranks"]
            avg_percentile = sum(entry["percentiles"]) / len(entry["percentiles"])
            payload.append(
                (
                    scan_id,
                    trader_uid,
                    ranks.get("total_profit"),
                    ranks.get("copier_profit"),
                    ranks.get("roi"),
                    entry["appearances"],
                    min(ranks.values()),
                    round(avg_percentile, 4),
                    round(avg_percentile * 100, 2),
                )
            )

        self.conn.executemany(
            """INSERT INTO trader_merged
                   (scan_id, trader_uid, rank_total_profit, rank_copier_profit,
                    rank_roi, appearances, best_rank, avg_percentile, merge_score)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(scan_id, trader_uid) DO UPDATE SET
                   rank_total_profit = excluded.rank_total_profit,
                   rank_copier_profit = excluded.rank_copier_profit,
                   rank_roi = excluded.rank_roi,
                   appearances = excluded.appearances,
                   best_rank = excluded.best_rank,
                   avg_percentile = excluded.avg_percentile,
                   merge_score = excluded.merge_score""",
            payload,
        )
        self.conn.commit()
        return len(payload)

    # ---------------- arricchimento ----------------

    CYCLE_COLUMNS = (
        "trader_uid", "cycle_days", "roi_pct", "mdd_pct", "profit", "winning_rate",
        "profit_trades", "loss_trades", "total_trades", "largest_profit",
        "largest_loss", "total_follow_profit", "total_followers", "aum",
        "trade_frequency", "fetched_at",
        "slope", "r2", "pos_ratio", "curve_dd", "underwater_ratio", "up_down_ratio",
        "down_streak", "last30_gain", "up_days", "down_days", "points",
    )

    def upsert_cycle(self, trader_uid: str, cycle_days: int, stats: dict[str, Any]) -> None:
        record = dict(stats)
        record["trader_uid"] = trader_uid
        record["cycle_days"] = cycle_days
        record["fetched_at"] = utc_now()
        updates = ", ".join(
            f"{column} = excluded.{column}"
            for column in self.CYCLE_COLUMNS
            if column not in ("trader_uid", "cycle_days")
        )
        self.conn.execute(
            f"""INSERT INTO trader_cycles ({', '.join(self.CYCLE_COLUMNS)})
                VALUES ({', '.join('?' for _ in self.CYCLE_COLUMNS)})
                ON CONFLICT(trader_uid, cycle_days) DO UPDATE SET {updates}""",
            [record.get(column) for column in self.CYCLE_COLUMNS],
        )

    def upsert_series(
        self, trader_uid: str, cycle_days: int, kind: str, points: list[list[float]]
    ) -> None:
        """Salva la curva giornaliera di un trader (kind: roi | pnl)."""
        self.conn.execute(
            """INSERT INTO trader_series (trader_uid, cycle_days, kind, points, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(trader_uid, cycle_days, kind) DO UPDATE SET
                   points = excluded.points, updated_at = excluded.updated_at""",
            (trader_uid, cycle_days, kind, json.dumps(points, separators=(",", ":")), utc_now()),
        )

    def load_series(self, trader_uid: str, cycle_days: int, kind: str = "roi") -> list[list[float]]:
        row = self.conn.execute(
            "SELECT points FROM trader_series WHERE trader_uid = ? AND cycle_days = ? AND kind = ?",
            (trader_uid, cycle_days, kind),
        ).fetchone()
        if not row or not row["points"]:
            return []
        try:
            return json.loads(row["points"])
        except ValueError:
            return []

    def pending_enrichment(self, limit: int | None = None, refresh: bool = False) -> list[sqlite3.Row]:
        """Trader da arricchire, dal piu' promettente (merge_score) in giu'."""
        scan_id = self.latest_scan_id()
        if scan_id is None:
            return []
        sql = """SELECT t.trader_uid, t.nick_name, m.merge_score
                 FROM trader_merged m
                 JOIN traders t USING (trader_uid)
                 WHERE m.scan_id = ?"""
        params: list[Any] = [scan_id]
        if not refresh:
            # Serve anche a recuperare i trader arricchiti prima dell'introduzione
            # dell'analisi del trend (serie storica mancante).
            sql += " AND (t.enriched_at IS NULL OR t.series_at IS NULL)"
        # I trader di tipo diverso da 1 (gli "agent") non hanno un profilo di
        # elite trader: l'endpoint di dettaglio risponde 30081 e non c'e' nulla
        # da arricchire.
        sql += " AND (t.trader_type IS NULL OR t.trader_type = 1)"
        sql += " ORDER BY m.merge_score DESC"
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        return self.conn.execute(sql, params).fetchall()

    # ---------------- utilità ----------------

    def export_rows(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.conn.execute(sql, tuple(params)).fetchall()]

    def to_json(self, payload: Any) -> str:
        return json.dumps(payload, ensure_ascii=False, indent=2)
