import math
import requests

# Base URL per le API REST V2 di Bitget
BASE_URL = "https://api.bitget.com"


def current_follower():
    """Richiesta HTTP all'endpoint della documentazione Bitget Copy Trading:

    GET /api/v3/copy/mix-trader/query-trader-list
    """
    endpoint = "/api/v3/copy/futures/current-follower"
    url = BASE_URL + endpoint

    params = {
      #  "productType": product_type,  # USDT-FUTURES o COIN-FUTURES
     #   "pageSize": str(page_size),
        "pageNo": "1",
    }

    try:
        response = requests.get(url, params=params, timeout=10)
        res_json = response.json()

        print(res_json)

        if res_json.get("code") == "00000":
            return res_json.get("data", {}).get("traderList", [])
        else:
            print(f"Errore Bitget API [{res_json.get('code')}]: {res_json.get('msg')}")
            return []
    except Exception as e:
        print(f"Errore di connessione: {e}")
        return []

def get_lead_traders(product_type="USDT-FUTURES", page_size=50):
    """Richiesta HTTP all'endpoint della documentazione Bitget Copy Trading:

    GET /api/v3/copy/mix-trader/query-trader-list
    """
    endpoint = "/api/v3/copy/mix-trader/query-trader-list"
    url = BASE_URL + endpoint

    params = {
        "productType": product_type,  # USDT-FUTURES o COIN-FUTURES
        "pageSize": str(page_size),
        "pageNo": "1",
    }

    try:
        response = requests.get(url, params=params, timeout=10)
        res_json = response.json()

        print(res_json)

        if res_json.get("code") == "00000":
            return res_json.get("data", {}).get("traderList", [])
        else:
            print(f"Errore Bitget API [{res_json.get('code')}]: {res_json.get('msg')}")
            return []
    except Exception as e:
        print(f"Errore di connessione: {e}")
        return []


def evaluate_history_days(days):
    """Mappatura esatta delle fasce temporali richieste."""
    if days < 7:
        return None, "IGNORA"
    elif 7 <= days < 30:
        return 1, "Osservazione"
    elif 30 <= days < 90:
        return 3, "Interessante"
    elif 90 <= days < 180:
        return 6, "Buono"
    elif 180 <= days <= 365:
        return 8, "Molto interessante"
    else:
        return 10, "Eccellente"


def process_trader_selection(trader_list):
    selected_traders = []

    for t in trader_list:
        # Estrazione campi secondo lo schema REST Bitget V2 Copy Trading
        days = int(t.get("traderDays", 0))
        roi = float(t.get("roi", 0)) * 100
        max_dd = float(t.get("maxDrawdown", 0)) * 100
        aum = float(t.get("aum", 0))
        copier_pnl = float(t.get("copierTotalProfit", 0))
        nick_name = t.get("nickName", "Unknown")

        # 1. Applicazione Regola Anzianità
        score_days, label_days = evaluate_history_days(days)
        if score_days is None:
            continue  # < 7 giorni -> IGNORA

        # 2. Hard Drop: Drawdown massimo accettato (es. 25%) o AUM troppo piccolo
        if max_dd > 25.0 or max_dd <= 0:
            continue
        if aum < 5000:
            continue

        # 3. Calcolo Risk-Adjusted Ratio (Calmar Ratio modificato)
        calmar_ratio = roi / max_dd

        # 4. Score Totale Composto
        final_score = (score_days * 2.5) + (calmar_ratio * 4.0) + math.log10(aum)

        selected_traders.append({
            "nickname": nick_name,
            "days": days,
            "status": label_days,
            "roi": round(roi, 2),
            "max_dd": round(max_dd, 2),
            "aum": round(aum, 2),
            "copier_pnl": round(copier_pnl, 2),
            "score": round(final_score, 2),
        })

    # Ordina i risultati dal punteggio più alto al più basso
    return sorted(selected_traders, key=lambda x: x["score"], reverse=True)


if __name__ == "__main__":
    current_follower();
'''
    raw_traders = get_lead_traders()
    filtered_list = process_trader_selection(raw_traders)

    print(f"\n--- SELEZIONE TRADER PROMETTENTI ({len(filtered_list)}) ---")
    for row in filtered_list[:10]:
        print(
            f"[{row['status']}] {row['nickname']} | Score: {row['score']} "
            f"| Giorni: {row['days']} | ROI: {row['roi']}% | MaxDD: {row['max_dd']}% "
            f"| AUM: ${row['aum']:,.0f}"
        )
'''
