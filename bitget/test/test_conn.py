import base64
import hashlib
import hmac
import math
import time
import requests

# CONFIGURAZIONE CREDENZIALI
API_KEY = "bg_3ee71e05aeb2dcad9cb2d32f6576b7e5"
#API_KEY="bg_bc420d960e50100a91b6793f93aead7d"
#SECRET_KEY = "17bb8e6e5a126e6c7a547ea1a797d5a09ed22932371468ba84692e112c2301cf " #
SECRET_KEY="e0ad0192019ae717806b8fcd6e424525c9c1ebaf833da52e10b45922a3665c88"
PASSPHRASE ="FilippoViola1"


API_KEY="bg_06d80a89c441909c6204c89806d6cad0"
SECRET_KEY="30f5c07a9be462edf3fd4a9c0eae93b01fd968882a055d173a7e90510b4a7629"


BASE_URL = "https://api.bitget.com"

def current_follower():
    """Endpoint classico per il Copy Trading Futures (USDT-M)."""
    method = "GET"
    # Endpoint compatibile con Classic Account Mode
    endpoint = "/api/v3/copy/futures/current-follower"#"/api/v3/copy/mix-trader/query-trader-list"
    #params = "?productType=USDT-FUTURES&pageSize=50&pageNo=1"
    request_path = endpoint #+ params

    headers = get_headers(method, request_path)
    url = BASE_URL + request_path

    print(url)
    print(headers)
    try:
        response = requests.get(url, headers=headers, timeout=10)
        res_data = response.json()

        if res_data.get("code") == "00000":
            return res_data.get("data", {}).get("traderList", [])
        else:
            print(f"Errore Bitget [{res_data.get('code')}]: {res_data.get('msg')}")
            return []
    except Exception as e:
        print(f"Errore durante la connessione: {e}")
        return []


def generate_signature(timestamp, method, request_path, body=""):
    """Generazione firma HMAC-SHA256 compatibile con Classic Mode."""
    message = str(timestamp) + str(method).upper() + request_path + str(body)
    mac = hmac.new(
        bytes(SECRET_KEY, encoding="utf-8"),
        bytes(message, encoding="utf-8"),
        digestmod=hashlib.sha256,
    )
    return base64.b64encode(mac.digest()).decode("utf-8")


def get_headers(method, request_path, body=""):
    timestamp = str(int(time.time() * 1000))
    signature = generate_signature(timestamp, method, request_path, body)

    return {
        "ACCESS-KEY": API_KEY,
        "ACCESS-SIGN": signature,
        "ACCESS-TIMESTAMP": timestamp,
        "ACCESS-PASSPHRASE": PASSPHRASE,
        "Content-Type": "application/json",
        "locale": "it-IT",
    }


def fetch_classic_copy_traders():
    """Endpoint classico per il Copy Trading Futures (USDT-M)."""
    method = "GET"
    # Endpoint compatibile con Classic Account Mode
    endpoint = "/api/v3/copy/futures/position-summary"#"/api/v3/copy/mix-trader/query-trader-list"
    params = "?productType=USDT-FUTURES&pageSize=50&pageNo=1"
    request_path = endpoint + params

    headers = get_headers(method, request_path)
    url = BASE_URL + request_path

    print(url)
    print(headers)
    try:
        response = requests.get(url, headers=headers, timeout=10)
        res_data = response.json()

        if res_data.get("code") == "00000":
            return res_data.get("data", {}).get("traderList", [])
        else:
            print(f"Errore Bitget [{res_data.get('code')}]: {res_data.get('msg')}")
            return []
    except Exception as e:
        print(f"Errore durante la connessione: {e}")
        return []


def evaluate_history_days(days):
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


def analyze_traders(trader_list):
    ranked = []

    for t in trader_list:
        days = int(t.get("traderDays", 0))
        roi = float(t.get("roi", 0)) * 100
        max_dd = float(t.get("maxDrawdown", 0)) * 100
        aum = float(t.get("aum", 0))
        nick_name = t.get("nickName", "Unknown")

        score_days, label_days = evaluate_history_days(days)
        if score_days is None:
            continue

        if max_dd > 25.0 or max_dd <= 0 or aum < 5000:
            continue

        calmar = roi / max_dd
        score = (score_days * 2.5) + (calmar * 4.0) + math.log10(aum)

        ranked.append({
            "nickname": nick_name,
            "days": days,
            "status": label_days,
            "roi": round(roi, 2),
            "max_dd": round(max_dd, 2),
            "aum": round(aum, 2),
            "score": round(score, 2),
        })

    return sorted(ranked, key=lambda x: x["score"], reverse=True)


if __name__ == "__main__":
    current_follower()
    traders = fetch_classic_copy_traders()
    if traders:
        results = analyze_traders(traders)
        print(f"\n--- TRADER TROVATI ({len(results)}) ---")
        for idx, r in enumerate(results[:10], start=1):
            print(
                f"{idx}. [{r['status']}] {r['nickname']} | Score: {r['score']} "
                f"| Giorni: {r['days']} | ROI: {r['roi']}% | MaxDD: {r['max_dd']}% | AUM: ${r['aum']:,.0f}"
            )
