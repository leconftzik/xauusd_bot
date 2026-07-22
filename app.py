import os
import numpy as np
import pandas as pd
import requests
from flask import Flask, jsonify

app = Flask(__name__)

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
TWELVEDATA_KEY = os.environ.get("TWELVEDATA_KEY")

SYMBOL = "XAU/USD"
INTERVAL = "5min"
OUTPUT_SIZE = 1000

# ================= Parâmetros da estratégia (iguais ao Pine/MQL5) =================
SWING_LEN = 5
EQUAL_TOL = 2.0
SWEEP_LOOKBACK = 30
USE_CONSOL_FILTER = True
ATR_LEN = 14
RANGE_LEN = 20
RANGE_MIN_MULT = 2.5
TARGET_DOLLARS = 5.0

# Guarda o timestamp da última barra em que já avisamos, pra não repetir o aviso
_last_alert_time = {"buy": None, "sell": None}


def send_telegram(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram não configurado (faltam TELEGRAM_TOKEN / TELEGRAM_CHAT_ID)")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=10)
    except Exception as e:
        print("Erro ao enviar Telegram:", e)


def fetch_candles():
    url = "https://api.twelvedata.com/time_series"
    params = {
        "symbol": SYMBOL,
        "interval": INTERVAL,
        "outputsize": OUTPUT_SIZE,
        "apikey": TWELVEDATA_KEY,
        "order": "ASC",
        "timezone": "America/Sao_Paulo",
    }
    r = requests.get(url, params=params, timeout=15)
    data = r.json()
    if "values" not in data:
        raise RuntimeError(f"Erro Twelve Data: {data}")
    df = pd.DataFrame(data["values"])
    df = df.rename(columns={"datetime": "time"})
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].astype(float)
    df["time"] = pd.to_datetime(df["time"])
    df = df.sort_values("time").reset_index(drop=True)
    return df


def atr(df, length):
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.rolling(length).mean()


def find_pivots(df, length):
    """Equivalente ao ta.pivothigh/pivotlow do Pine (left=right=length)."""
    highs = df["high"].values
    lows = df["low"].values
    n = len(df)
    pivot_high = [np.nan] * n
    pivot_low = [np.nan] * n
    for i in range(length, n - length):
        window_h = highs[i - length:i + length + 1]
        if highs[i] == window_h.max() and (window_h == highs[i]).sum() == 1:
            pivot_high[i] = highs[i]
        window_l = lows[i - length:i + length + 1]
        if lows[i] == window_l.min() and (window_l == lows[i]).sum() == 1:
            pivot_low[i] = lows[i]
    return pivot_high, pivot_low


def analyze():
    df = fetch_candles()
    df["atr"] = atr(df, ATR_LEN)
    pivot_high, pivot_low = find_pivots(df, SWING_LEN)
    df["pivot_high"] = pivot_high
    df["pivot_low"] = pivot_low

    last_swing_high = prev_swing_high = None
    last_swing_low = prev_swing_low = None
    last_bull_sweep_i = None
    last_bear_sweep_i = None
    bull_reversal_alerted = False
    bear_reversal_alerted = False
    last_equal_lows_i = None
    last_equal_highs_i = None
    ob_bull = None  # (top, bot)
    ob_bear = None  # (top, bot)

    n = len(df)
    signal = None
    details = {}

    for i in range(n):
        if not np.isnan(df["pivot_high"].iloc[i]):
            prev_swing_high = last_swing_high
            last_swing_high = df["pivot_high"].iloc[i]
        if not np.isnan(df["pivot_low"].iloc[i]):
            prev_swing_low = last_swing_low
            last_swing_low = df["pivot_low"].iloc[i]

        if last_swing_high is None or last_swing_low is None:
            continue

        equal_lows = prev_swing_low is not None and abs(last_swing_low - prev_swing_low) <= EQUAL_TOL
        equal_highs = prev_swing_high is not None and abs(last_swing_high - prev_swing_high) <= EQUAL_TOL
        if equal_lows:
            last_equal_lows_i = i
        if equal_highs:
            last_equal_highs_i = i
        equal_lows_ok = last_equal_lows_i is not None and (i - last_equal_lows_i) <= SWEEP_LOOKBACK
        equal_highs_ok = last_equal_highs_i is not None and (i - last_equal_highs_i) <= SWEEP_LOOKBACK

        atr_val = df["atr"].iloc[i]
        if np.isnan(atr_val):
            continue

        window_start = max(0, i - RANGE_LEN + 1)
        recent_range = df["high"].iloc[window_start:i + 1].max() - df["low"].iloc[window_start:i + 1].min()
        is_lateral = recent_range < atr_val * RANGE_MIN_MULT
        vol_ok = (not USE_CONSOL_FILTER) or (not is_lateral)

        low_c, high_c = df["low"].iloc[i], df["high"].iloc[i]
        close_c, open_c = df["close"].iloc[i], df["open"].iloc[i]

        swept_low = low_c < last_swing_low and close_c > last_swing_low
        swept_high = high_c > last_swing_high and close_c < last_swing_high
        if swept_low:
            last_bull_sweep_i = i
            bull_reversal_alerted = False
        if swept_high:
            last_bear_sweep_i = i
            bear_reversal_alerted = False

        bull_sweep_ok = last_bull_sweep_i is not None and (i - last_bull_sweep_i) <= SWEEP_LOOKBACK
        bear_sweep_ok = last_bear_sweep_i is not None and (i - last_bear_sweep_i) <= SWEEP_LOOKBACK

        close_prev = df["close"].iloc[i - 1] if i > 0 else close_c
        bos_up = close_c > last_swing_high and close_prev <= last_swing_high
        bos_down = close_c < last_swing_low and close_prev >= last_swing_low

        contexto_acumulacao = equal_lows_ok and bull_sweep_ok and vol_ok
        contexto_distribuicao = equal_highs_ok and bear_sweep_ok and vol_ok

        if bos_up and contexto_acumulacao:
            for j in range(i - 1, max(-1, i - 16), -1):
                if df["close"].iloc[j] < df["open"].iloc[j]:
                    ob_bull = (df["high"].iloc[j], df["low"].iloc[j])
                    break
        if bos_down and contexto_distribuicao:
            for j in range(i - 1, max(-1, i - 16), -1):
                if df["close"].iloc[j] > df["open"].iloc[j]:
                    ob_bear = (df["high"].iloc[j], df["low"].iloc[j])
                    break

        price_in_long = ob_bull is not None and low_c <= ob_bull[0] and low_c >= ob_bull[1]
        price_in_short = ob_bear is not None and high_c >= ob_bear[1] and high_c <= ob_bear[0]

        rejection_bull = close_c > open_c and ob_bull is not None and close_c > ob_bull[0]
        rejection_bear = close_c < open_c and ob_bear is not None and close_c < ob_bear[1]

        # Entrada alternativa: reversão forte logo após varrer a liquidez, mesmo sem retorno ao OB antigo
        reversal_bull = bull_sweep_ok and not bull_reversal_alerted and vol_ok and close_c > open_c and close_c > last_swing_low
        reversal_bear = bear_sweep_ok and not bear_reversal_alerted and vol_ok and close_c < open_c and close_c < last_swing_high
        if reversal_bull:
            bull_reversal_alerted = True
        if reversal_bear:
            bear_reversal_alerted = True

        buy_signal = bool((price_in_long and rejection_bull and vol_ok) or reversal_bull)
        sell_signal = bool((price_in_short and rejection_bear and vol_ok) or reversal_bear)

        if i == n - 1:  # só nos interessa a última barra fechada
            details = {
                "time": str(df["time"].iloc[i]),
                "close": close_c,
                "atr": atr_val,
                "ob_bull": ob_bull,
                "ob_bear": ob_bear,
            }
            if buy_signal:
                signal = "buy"
            elif sell_signal:
                signal = "sell"

    return signal, details


@app.route("/")
def home():
    return jsonify({"status": "ok"})


@app.route("/debug")
def debug_route():
    """Mostra vela por vela o que o script calculou - para comparar com o TradingView."""
    try:
        df = fetch_candles()
        df["atr"] = atr(df, ATR_LEN)
        pivot_high, pivot_low = find_pivots(df, SWING_LEN)
        df["pivot_high"] = pivot_high
        df["pivot_low"] = pivot_low

        last_swing_high = prev_swing_high = None
        last_swing_low = prev_swing_low = None
        last_bull_sweep_i = None
        last_bear_sweep_i = None
        last_equal_lows_i = None
        last_equal_highs_i = None
        ob_bull = None
        ob_bear = None

        n = len(df)
        trace = []

        for i in range(n):
            if not np.isnan(df["pivot_high"].iloc[i]):
                prev_swing_high = last_swing_high
                last_swing_high = df["pivot_high"].iloc[i]
            if not np.isnan(df["pivot_low"].iloc[i]):
                prev_swing_low = last_swing_low
                last_swing_low = df["pivot_low"].iloc[i]

            row = {"time": str(df["time"].iloc[i]), "close": float(df["close"].iloc[i])}

            if last_swing_high is None or last_swing_low is None:
                trace.append(row)
                continue

            equal_lows = prev_swing_low is not None and abs(last_swing_low - prev_swing_low) <= EQUAL_TOL
            equal_highs = prev_swing_high is not None and abs(last_swing_high - prev_swing_high) <= EQUAL_TOL
            if equal_lows:
                last_equal_lows_i = i
            if equal_highs:
                last_equal_highs_i = i
            equal_lows_ok = last_equal_lows_i is not None and (i - last_equal_lows_i) <= SWEEP_LOOKBACK
            equal_highs_ok = last_equal_highs_i is not None and (i - last_equal_highs_i) <= SWEEP_LOOKBACK
            atr_val = df["atr"].iloc[i]
            if np.isnan(atr_val):
                trace.append(row)
                continue

            window_start = max(0, i - RANGE_LEN + 1)
            recent_range = df["high"].iloc[window_start:i + 1].max() - df["low"].iloc[window_start:i + 1].min()
            is_lateral = recent_range < atr_val * RANGE_MIN_MULT
            vol_ok = (not USE_CONSOL_FILTER) or (not is_lateral)

            low_c, high_c = df["low"].iloc[i], df["high"].iloc[i]
            close_c, open_c = df["close"].iloc[i], df["open"].iloc[i]

            swept_low = low_c < last_swing_low and close_c > last_swing_low
            swept_high = high_c > last_swing_high and close_c < last_swing_high
            if swept_low:
                last_bull_sweep_i = i
            if swept_high:
                last_bear_sweep_i = i

            bull_sweep_ok = last_bull_sweep_i is not None and (i - last_bull_sweep_i) <= SWEEP_LOOKBACK
            bear_sweep_ok = last_bear_sweep_i is not None and (i - last_bear_sweep_i) <= SWEEP_LOOKBACK

            close_prev = df["close"].iloc[i - 1] if i > 0 else close_c
            bos_up = close_c > last_swing_high and close_prev <= last_swing_high
            bos_down = close_c < last_swing_low and close_prev >= last_swing_low

            contexto_acumulacao = equal_lows_ok and bull_sweep_ok and vol_ok
            contexto_distribuicao = equal_highs_ok and bear_sweep_ok and vol_ok

            if bos_up and contexto_acumulacao:
                for j in range(i - 1, max(-1, i - 16), -1):
                    if df["close"].iloc[j] < df["open"].iloc[j]:
                        ob_bull = (df["high"].iloc[j], df["low"].iloc[j])
                        break
            if bos_down and contexto_distribuicao:
                for j in range(i - 1, max(-1, i - 16), -1):
                    if df["close"].iloc[j] > df["open"].iloc[j]:
                        ob_bear = (df["high"].iloc[j], df["low"].iloc[j])
                        break

            price_in_long = ob_bull is not None and low_c <= ob_bull[0] and low_c >= ob_bull[1]
            price_in_short = ob_bear is not None and high_c >= ob_bear[1] and high_c <= ob_bear[0]
            rejection_bull = close_c > open_c and ob_bull is not None and close_c > ob_bull[0]
            rejection_bear = close_c < open_c and ob_bear is not None and close_c < ob_bear[1]
            buy_signal = bool(price_in_long and rejection_bull and vol_ok)
            sell_signal = bool(price_in_short and rejection_bear and vol_ok)

            row.update({
                "swing_high": float(last_swing_high), "swing_low": float(last_swing_low),
                "equal_lows": bool(equal_lows), "equal_highs": bool(equal_highs),
                "vol_ok": bool(vol_ok), "bos_up": bool(bos_up), "bos_down": bool(bos_down),
                "ob_bull": [float(ob_bull[0]), float(ob_bull[1])] if ob_bull else None,
                "ob_bear": [float(ob_bear[0]), float(ob_bear[1])] if ob_bear else None,
                "buy_signal": bool(buy_signal), "sell_signal": bool(sell_signal),
            })
            trace.append(row)

        return jsonify(trace[-250:])  # cobre quase o dia inteiro de velas de 5min
    except Exception as e:
        return jsonify({"erro": str(e)}), 500


@app.route("/check")
def check():
    try:
        signal, details = analyze()
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

    fired = False

    if signal == "buy" and _last_alert_time["buy"] != details["time"]:
        sl = details["ob_bull"][1] - details["atr"] * 0.1 if details["ob_bull"] else None
        tp = details["close"] + TARGET_DOLLARS
        msg = (f"🟢 COMPRAR XAUUSD em {details['close']:.2f}\n"
               f"Stop sugerido: {sl:.2f}\nAlvo sugerido: {tp:.2f}\n"
               f"(Acumulação + captura de liquidez)")
        send_telegram(msg)
        _last_alert_time["buy"] = details["time"]
        fired = True

    if signal == "sell" and _last_alert_time["sell"] != details["time"]:
        sl = details["ob_bear"][0] + details["atr"] * 0.1 if details["ob_bear"] else None
        tp = details["close"] - TARGET_DOLLARS
        msg = (f"🔴 VENDER XAUUSD em {details['close']:.2f}\n"
               f"Stop sugerido: {sl:.2f}\nAlvo sugerido: {tp:.2f}\n"
               f"(Distribuição + captura de liquidez)")
        send_telegram(msg)
        _last_alert_time["sell"] = details["time"]
        fired = True

    return jsonify({"sinal": fired, "detalhes": details})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
