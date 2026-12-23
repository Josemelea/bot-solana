import time
import csv
import os
import requests
from datetime import datetime

# ==========================================
# CONFIGURACIÓN v4 (Parámetros para 100 €)
# ==========================================
CAPITAL_INICIAL = 100.0          # Dinero ficticio inicial (€)
MONTO_FIJO_OPERACION = 15.0      # Importe fijo por moneda (€)
MAX_POSICIONES_ABIERTAS = 4      # Máximo 60 € en juego (40 € de reserva)

# Filtros de entrada (Módulo Filter)
MIN_VOLUMEN_1H = 40000.0         # Volumen mínimo en la última hora ($)
MIN_LIQUIDEZ_USD = 20000.0       # Liquidez mínima ($) calibrada para desatascar embudo
MIN_CAMBIO_1H_PCT = 5.0          # Mínimo +5% en la última hora
MAX_CAMBIO_1H_PCT = 120.0        # Máximo +120% en la última hora (el filtro 5m frena picos)
MIN_CAMBIO_5M_PCT = 1.5          # Mínimo +1.5% en los últimos 5 min (evita cuchillos cayendo)
MAX_CAMBIO_5M_PCT = 25.0         # Máximo +25% en 5 min (evita entrar en picos verticales)
MIN_RATIO_COMPRAS_1H = 1.5       # Presión compradora clara en 1h (compras >= 1.5x ventas)
MIN_COMPRAS_5M = 10              # Actividad mínima real en los últimos 5 minutos

# Filtro anti-estafa (Módulo RugCheck)
MAX_RUGCHECK_SCORE_NORM = 25     # Puntuación normalizada máxima permitida (0-100; menor = más seguro)
MAX_RUGCHECK_SCORE_RAW = 1500    # Respaldo si la API no devuelve score_normalised
RUGCHECK_CACHE_MINUTOS = 10      # Caché local para no repetir consultas del mismo token

# Reglas de salida sobre PnL NETO real (Módulo Risk)
TAKE_PROFIT_PCT = 0.22           # Toma de beneficios fija (+22% neto ≈ +3,30€)
STOP_LOSS_PCT = -0.12            # Stop inicial (-12% neto ≈ -1,80€)
ACTIVACION_BREAKEVEN_PCT = 0.10  # Al tocar +10% neto, protege en positivo
NIVEL_BREAKEVEN_PCT = 0.01       # Suelo de protección (+1% neto)
TIMEOUT_MINUTOS = 45             # Cerrar si lleva 45 min sin resolver

# Cortafuegos global de la cuenta (Kill Switch)
OBJETIVO_GANANCIA_GLOBAL = 1.25  # Parar todo al llegar a +25% (125 €)
LIMITE_PERDIDA_GLOBAL = 0.85     # Parar todo al caer a -15% (85 €)

# Simulación realista de costes
FEE_PCT = 0.01                   # 1% comisión estimada por lado
SLIPPAGE_PCT = 0.015             # 1.5% deslizamiento estimado por lado

# Tiempos separados
INTERVALO_POSICIONES_SEG = 3     # Revisar monedas abiertas cada 3 segundos
INTERVALO_ESCANEO_SEG = 20       # Buscar monedas nuevas cada 20 segundos
ARCHIVO_CSV = "paper_trades_100_v4.csv"


# ==========================================
# TELEGRAM (Lee credenciales locales)
# ==========================================
def cargar_telegram():
    try:
        with open("telegram_token.txt", "r", encoding="utf-8") as f:
            token = f.read().strip()
        with open("telegram_chat_id.txt", "r", encoding="utf-8") as f:
            chat_id = f.read().strip()
        return token, chat_id
    except FileNotFoundError:
        return None, None


TG_TOKEN, TG_CHAT_ID = cargar_telegram()


def enviar_telegram(mensaje):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    try:
        url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
        requests.post(
            url,
            json={"chat_id": TG_CHAT_ID, "text": mensaje},
            timeout=5
        )
    except Exception:
        pass


def enviar_archivo_telegram(ruta_archivo, caption=""):
    if not TG_TOKEN or not TG_CHAT_ID or not os.path.exists(ruta_archivo):
        return
    try:
        url = f"https://api.telegram.org/bot{TG_TOKEN}/sendDocument"
        with open(ruta_archivo, "rb") as f:
            requests.post(
                url,
                data={"chat_id": TG_CHAT_ID, "caption": caption},
                files={"document": f},
                timeout=15
            )
    except Exception:
        pass


# ==========================================
# ESTADO DEL BOT
# ==========================================
efectivo = CAPITAL_INICIAL
posiciones = {}
tokens_operados = set()          # Lista negra de sesión: no recompra tokens ya operados
rugcheck_cache = {}              # {token_addr: (ts, seguro_bool, score_num, motivo)}
operaciones_sesion = []


# ==========================================
# 6. LOGGER (Registro en consola, CSV y Telegram)
# ==========================================
def inicializar_csv():
    if not os.path.exists(ARCHIVO_CSV):
        with open(ARCHIVO_CSV, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "fecha_cierre", "simbolo", "motivo", "invertido",
                "retorno", "pnl", "pnl_pct", "duracion_min",
                "vol_1h_entrada", "liq_entrada", "cambio_1h_entrada",
                "cambio_5m_entrada", "ratio_compras_1h", "rug_score",
                "max_pct_alcanzado", "min_pct_sufrido"
            ])


def registrar_operacion(pos, retorno, motivo):
    pnl = retorno - pos["invertido"]
    pnl_pct = (pnl / pos["invertido"]) * 100
    duracion = round((time.time() - pos["entrada_ts"]) / 60, 1)
    fecha = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    max_pct = round(pos["max_pnl_pct"] * 100, 2)
    min_pct = round(pos["min_pnl_pct"] * 100, 2)

    operaciones_sesion.append(pnl)

    with open(ARCHIVO_CSV, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            fecha, pos["simbolo"], motivo, round(pos["invertido"], 2),
            round(retorno, 2), round(pnl, 2), round(pnl_pct, 2), duracion,
            round(pos["vol_1h_entrada"], 0), round(pos["liq_entrada"], 0),
            round(pos["cambio_1h_entrada"], 2), round(pos["cambio_5m_entrada"], 2),
            round(pos["ratio_compras_1h"], 2), pos["rug_score"],
            max_pct, min_pct
        ])

    icono = "🟢" if pnl >= 0 else "🔴"
    texto = (
        f"{icono} VENTA {pos['simbolo']} ({motivo})\n"
        f"PnL: {pnl:+.2f}€ ({pnl_pct:+.1f}%) | Duración: {duracion}m\n"
        f"Pico máx/mín: {max_pct:+.1f}% / {min_pct:+.1f}%\n"
        f"Efectivo: {efectivo:.2f}€"
    )
    print(
        f"[LOGGER] VENTA {pos['simbolo']} | Motivo: {motivo} | "
        f"PnL: {pnl:+.2f}€ ({pnl_pct:+.1f}%) | Máx: {max_pct:+.1f}% / Mín: {min_pct:+.1f}%"
    )
    enviar_telegram(texto)


def enviar_resumen_final(motivo_cierre, inicio_sesion):
    segundos = int(time.time() - inicio_sesion)
    horas = segundos // 3600
    minutos = (segundos % 3600) // 60

    pnl_total = efectivo - CAPITAL_INICIAL
    pnl_total_pct = (pnl_total / CAPITAL_INICIAL) * 100

    total_ops = len(operaciones_sesion)
    ganadas = sum(1 for x in operaciones_sesion if x >= 0)
    perdidas = total_ops - ganadas
    acierto = (ganadas / total_ops * 100) if total_ops > 0 else 0.0
    mejor = max(operaciones_sesion) if total_ops > 0 else 0.0
    peor = min(operaciones_sesion) if total_ops > 0 else 0.0

    resumen = (
        f"📊 RESUMEN DE SESIÓN (v4)\n"
        f"Motivo: {motivo_cierre}\n"
        f"Duración: {horas}h {minutos}m\n"
        f"Saldo: {CAPITAL_INICIAL:.2f}€ → {efectivo:.2f}€ ({pnl_total:+.2f}€ / {pnl_total_pct:+.1f}%)\n"
        f"Operaciones: {total_ops} ({ganadas} 🟢 | {perdidas} 🔴)\n"
        f"Acierto: {acierto:.1f}%\n"
        f"Mejor / Peor: {mejor:+.2f}€ / {peor:+.2f}€"
    )
    enviar_telegram(resumen)
    enviar_archivo_telegram(ARCHIVO_CSV, caption=f"📄 Registro v4 ({ARCHIVO_CSV})")


# ==========================================
# 1. SCOUT (Radar ampliado: boosts top/latest + profiles)
# ==========================================
def scout():
    endpoints = [
        "https://api.dexscreener.com/token-boosts/top/v1",
        "https://api.dexscreener.com/token-boosts/latest/v1",
        "https://api.dexscreener.com/token-profiles/latest/v1",
    ]
    direcciones = []

    for url in endpoints:
        try:
            r = requests.get(url, timeout=8)
            if r.status_code != 200:
                continue
            items = r.json()
            if isinstance(items, list):
                for item in items:
                    if item.get("chainId") == "solana" and item.get("tokenAddress"):
                        direcciones.append(item["tokenAddress"])
        except Exception as e:
            print(f"[SCOUT] Aviso en {url}: {e}")

    if not direcciones:
        return []

    unicas = list(dict.fromkeys(direcciones))[:60]
    mejores_pares_por_token = {}

    # DexScreener acepta hasta 30 direcciones por consulta
    for i in range(0, len(unicas), 30):
        lote = ",".join(unicas[i:i + 30])
        try:
            url_pares = f"https://api.dexscreener.com/tokens/v1/solana/{lote}"
            r_pares = requests.get(url_pares, timeout=10)
            datos = r_pares.json()
            if not isinstance(datos, list):
                continue
            for par in datos:
                token_addr = par.get("baseToken", {}).get("address")
                if not token_addr:
                    continue
                liq = float(par.get("liquidity", {}).get("usd", 0) or 0)
                previo = mejores_pares_por_token.get(token_addr)
                if previo is None or liq > float(previo.get("liquidity", {}).get("usd", 0) or 0):
                    mejores_pares_por_token[token_addr] = par
        except Exception as e:
            print(f"[SCOUT] Error obteniendo pares: {e}")

    return list(mejores_pares_por_token.values())


# ==========================================
# 2. GUARDIA ANTI-ESTAFA (RugCheck API pública, fail-closed)
# ==========================================
def verificar_rugcheck(token_addr):
    ahora = time.time()
    en_cache = rugcheck_cache.get(token_addr)
    if en_cache and (ahora - en_cache[0]) < RUGCHECK_CACHE_MINUTOS * 60:
        return en_cache[1], en_cache[2], en_cache[3]

    url = f"https://api.rugcheck.xyz/v1/tokens/{token_addr}/report/summary"
    try:
        r = requests.get(url, headers={"Accept": "application/json"}, timeout=8)
        if r.status_code != 200:
            resultado = (False, -1, f"http_{r.status_code}")
            rugcheck_cache[token_addr] = (ahora, *resultado)
            return resultado

        data = r.json()
        if not isinstance(data, dict):
            resultado = (False, -1, "json_invalido")
            rugcheck_cache[token_addr] = (ahora, *resultado)
            return resultado

        if data.get("rugged") is True:
            resultado = (False, 100, "rugged")
            rugcheck_cache[token_addr] = (ahora, *resultado)
            return resultado

        score_norm = data.get("score_normalised")
        score_raw = data.get("score")
        riesgos = data.get("risks") or []

        peligros = [
            rk.get("name", "danger")
            for rk in riesgos
            if str(rk.get("level", "")).lower() == "danger"
        ]
        if peligros:
            score_mostrar = int(score_norm) if score_norm is not None else int(score_raw or -1)
            resultado = (False, score_mostrar, f"danger:{peligros[0]}")
            rugcheck_cache[token_addr] = (ahora, *resultado)
            return resultado

        if score_norm is not None:
            score_num = int(score_norm)
            if score_num > MAX_RUGCHECK_SCORE_NORM:
                resultado = (False, score_num, f"score_{score_num}")
                rugcheck_cache[token_addr] = (ahora, *resultado)
                return resultado
            resultado = (True, score_num, "ok")
            rugcheck_cache[token_addr] = (ahora, *resultado)
            return resultado

        if score_raw is not None:
            score_num = int(score_raw)
            if score_num > MAX_RUGCHECK_SCORE_RAW:
                resultado = (False, score_num, f"raw_{score_num}")
                rugcheck_cache[token_addr] = (ahora, *resultado)
                return resultado
            resultado = (True, score_num, "ok")
            rugcheck_cache[token_addr] = (ahora, *resultado)
            return resultado

        # Fail-closed si faltan campos clave
        resultado = (False, -1, "sin_score")
        rugcheck_cache[token_addr] = (ahora, *resultado)
        return resultado

    except Exception:
        # Fail-closed: si RugCheck no responde, no compramos a ciegas
        return False, -1, "error_red"


# ==========================================
# 3. FILTER (Filtros de mercado + confirmación 5m + lista negra)
# ==========================================
def calcular_ratio_compras(par, ventana="h1"):
    txns = par.get("txns", {}).get(ventana, {}) or {}
    buys = int(txns.get("buys", 0) or 0)
    sells = int(txns.get("sells", 0) or 0)
    if sells == 0:
        return float(buys) if buys > 0 else 0.0, buys, sells
    return buys / sells, buys, sells


def filter_tokens(pares):
    candidatos = []
    descartes = {
        "volumen": 0, "liquidez": 0, "cambio_1h": 0,
        "cambio_5m": 0, "ratio": 0, "operado": 0
    }
    mejor_descartada = None

    for par in pares:
        pair_addr = par.get("pairAddress")
        token_addr = par.get("baseToken", {}).get("address")
        vol_1h = float(par.get("volume", {}).get("h1", 0) or 0)
        liq_usd = float(par.get("liquidity", {}).get("usd", 0) or 0)
        cambio_1h = float(par.get("priceChange", {}).get("h1", 0) or 0)
        cambio_5m = float(par.get("priceChange", {}).get("m5", 0) or 0)
        precio = float(par.get("priceUsd", 0) or 0)
        ratio_1h, _, _ = calcular_ratio_compras(par, "h1")
        _, buys_5m, sells_5m = calcular_ratio_compras(par, "m5")

        if not pair_addr or not token_addr or precio <= 0:
            continue
        if pair_addr in posiciones:
            continue
        if token_addr in tokens_operados:
            descartes["operado"] += 1
            continue

        motivo_descarte = None
        if vol_1h < MIN_VOLUMEN_1H:
            descartes["volumen"] += 1
            motivo_descarte = "vol"
        elif liq_usd < MIN_LIQUIDEZ_USD:
            descartes["liquidez"] += 1
            motivo_descarte = "liq"
        elif not (MIN_CAMBIO_1H_PCT <= cambio_1h <= MAX_CAMBIO_1H_PCT):
            descartes["cambio_1h"] += 1
            motivo_descarte = "1h"
        elif not (MIN_CAMBIO_5M_PCT <= cambio_5m <= MAX_CAMBIO_5M_PCT):
            descartes["cambio_5m"] += 1
            motivo_descarte = "5m"
        elif ratio_1h < MIN_RATIO_COMPRAS_1H or buys_5m < MIN_COMPRAS_5M or buys_5m < sells_5m:
            descartes["ratio"] += 1
            motivo_descarte = "ratio"

        if motivo_descarte is None:
            candidatos.append(par)
        else:
            if mejor_descartada is None or vol_1h > mejor_descartada["vol_1h"]:
                mejor_descartada = {
                    "simbolo": par.get("baseToken", {}).get("symbol", "???"),
                    "vol_1h": vol_1h,
                    "liq_usd": liq_usd,
                    "cambio_1h": cambio_1h,
                    "cambio_5m": cambio_5m,
                    "ratio": ratio_1h,
                    "motivo": motivo_descarte
                }

    diagnostico = {
        "revisados": len(pares),
        "descartes": descartes,
        "mejor_descartada": mejor_descartada,
        "bloqueados_rug": 0,
        "ultimo_rug": None
    }
    return candidatos, diagnostico


# ==========================================
# 4. ANALYST (Ordena por volumen y pasa el filtro RugCheck)
# ==========================================
def analyst(candidatos, diagnostico):
    if not candidatos:
        return None, None

    candidatos.sort(
        key=lambda x: float(x.get("volume", {}).get("h1", 0) or 0),
        reverse=True
    )

    for par in candidatos:
        token_addr = par.get("baseToken", {}).get("address")
        simbolo = par.get("baseToken", {}).get("symbol", "???")
        seguro, score, motivo = verificar_rugcheck(token_addr)
        if seguro:
            return par, score
        diagnostico["bloqueados_rug"] += 1
        diagnostico["ultimo_rug"] = f"{simbolo}({motivo})"

    return None, None


# ==========================================
# 5. EXECUTOR (Compra y venta ficticia)
# ==========================================
def executor_comprar(par, rug_score):
    global efectivo
    if len(posiciones) >= MAX_POSICIONES_ABIERTAS:
        return
    if efectivo < MONTO_FIJO_OPERACION:
        return

    monto = MONTO_FIJO_OPERACION
    precio_mercado = float(par["priceUsd"])
    vol_1h = float(par.get("volume", {}).get("h1", 0) or 0)
    liq_usd = float(par.get("liquidity", {}).get("usd", 0) or 0)
    cambio_1h = float(par.get("priceChange", {}).get("h1", 0) or 0)
    cambio_5m = float(par.get("priceChange", {}).get("m5", 0) or 0)
    ratio_1h, _, _ = calcular_ratio_compras(par, "h1")

    precio_entrada_real = precio_mercado * (1 + SLIPPAGE_PCT)
    monto_neto = monto * (1 - FEE_PCT)
    cantidad_tokens = monto_neto / precio_entrada_real

    efectivo -= monto
    pair_addr = par["pairAddress"]
    token_addr = par.get("baseToken", {}).get("address")
    simbolo = par.get("baseToken", {}).get("symbol", "UNKNOWN")

    tokens_operados.add(token_addr)

    valor_inicial_neto = cantidad_tokens * precio_mercado * (1 - SLIPPAGE_PCT) * (1 - FEE_PCT)
    pnl_inicial_pct = (valor_inicial_neto - monto) / monto

    posiciones[pair_addr] = {
        "pair_addr": pair_addr,
        "token_addr": token_addr,
        "simbolo": simbolo,
        "invertido": monto,
        "cantidad": cantidad_tokens,
        "precio_entrada": precio_entrada_real,
        "ultimo_precio": precio_mercado,
        "entrada_ts": time.time(),
        "vol_1h_entrada": vol_1h,
        "liq_entrada": liq_usd,
        "cambio_1h_entrada": cambio_1h,
        "cambio_5m_entrada": cambio_5m,
        "ratio_compras_1h": ratio_1h,
        "rug_score": rug_score,
        "max_pnl_pct": pnl_inicial_pct,
        "min_pnl_pct": pnl_inicial_pct,
        "breakeven_activo": False
    }
    print(
        f"[EXECUTOR] COMPRA {simbolo} | {monto:.2f}€ | Precio: {precio_entrada_real:.8f}$ | "
        f"Vol1h: {vol_1h:,.0f}$ | Liq: {liq_usd:,.0f}$ | 5m: {cambio_5m:+.1f}% | "
        f"B/S: {ratio_1h:.2f} | RugScore: {rug_score}"
    )
    enviar_telegram(
        f"🔵 COMPRA {simbolo} (v4)\n"
        f"Invertido: {monto:.2f}€ | Liq: {liq_usd:,.0f}$ | Vol1h: {vol_1h:,.0f}$\n"
        f"1h: {cambio_1h:+.1f}% | 5m: {cambio_5m:+.1f}% | B/S: {ratio_1h:.2f}\n"
        f"RugCheck Score: {rug_score} | Abiertas: {len(posiciones)}/{MAX_POSICIONES_ABIERTAS}"
    )


def executor_vender(pair_addr, precio_actual, motivo):
    global efectivo
    pos = posiciones.pop(pair_addr)

    precio_salida_real = precio_actual * (1 - SLIPPAGE_PCT)
    retorno_bruto = pos["cantidad"] * precio_salida_real
    retorno_neto = retorno_bruto * (1 - FEE_PCT)

    efectivo += retorno_neto
    registrar_operacion(pos, retorno_neto, motivo)


# ==========================================
# 6. RISK (Take Profit fijo, Break-even, Stop Loss y Timeout)
# ==========================================
def obtener_precios_abiertos():
    if not posiciones:
        return {}
    addrs = ",".join([p["token_addr"] for p in posiciones.values()])
    try:
        url = f"https://api.dexscreener.com/tokens/v1/solana/{addrs}"
        r = requests.get(url, timeout=10)
        datos = r.json()
        precios = {}
        if isinstance(datos, list):
            for par in datos:
                addr = par.get("pairAddress")
                precio = float(par.get("priceUsd", 0) or 0)
                if addr in posiciones and precio > 0:
                    precios[addr] = precio
        return precios
    except Exception:
        return {}


def gestionar_riesgo():
    precios = obtener_precios_abiertos()
    ahora = time.time()
    valor_posiciones = 0.0

    for pair_addr in list(posiciones.keys()):
        pos = posiciones[pair_addr]
        precio_actual = precios.get(pair_addr)

        if precio_actual is None:
            precio_ref = pos["ultimo_precio"]
            valor_posiciones += pos["cantidad"] * precio_ref * (1 - SLIPPAGE_PCT) * (1 - FEE_PCT)
            continue

        pos["ultimo_precio"] = precio_actual
        valor_neto = pos["cantidad"] * precio_actual * (1 - SLIPPAGE_PCT) * (1 - FEE_PCT)
        pnl_neto_pct = (valor_neto - pos["invertido"]) / pos["invertido"]
        minutos_abierta = (ahora - pos["entrada_ts"]) / 60

        if pnl_neto_pct > pos["max_pnl_pct"]:
            pos["max_pnl_pct"] = pnl_neto_pct
        if pnl_neto_pct < pos["min_pnl_pct"]:
            pos["min_pnl_pct"] = pnl_neto_pct

        if not pos["breakeven_activo"] and pos["max_pnl_pct"] >= ACTIVACION_BREAKEVEN_PCT:
            pos["breakeven_activo"] = True
            print(
                f"[RISK] {pos['simbolo']} activa BREAK_EVEN "
                f"(suelo: {NIVEL_BREAKEVEN_PCT*100:+.1f}% | pico: {pos['max_pnl_pct']*100:+.1f}%)"
            )

        stop_actual = NIVEL_BREAKEVEN_PCT if pos["breakeven_activo"] else STOP_LOSS_PCT
        motivo_stop = "BREAK_EVEN" if pos["breakeven_activo"] else "STOP_LOSS"

        if pnl_neto_pct >= TAKE_PROFIT_PCT:
            executor_vender(pair_addr, precio_actual, "TAKE_PROFIT")
        elif pnl_neto_pct <= stop_actual:
            executor_vender(pair_addr, precio_actual, motivo_stop)
        elif minutos_abierta >= TIMEOUT_MINUTOS:
            executor_vender(pair_addr, precio_actual, "TIMEOUT")
        else:
            valor_posiciones += valor_neto

    equity_total = efectivo + valor_posiciones
    return equity_total, precios


def cerrar_todo(precios, motivo):
    for pair_addr in list(posiciones.keys()):
        precio = precios.get(pair_addr, posiciones[pair_addr]["ultimo_precio"])
        executor_vender(pair_addr, precio, motivo)


# ==========================================
# BUCLE PRINCIPAL
# ==========================================
def main():
    inicializar_csv()
    inicio_sesion = time.time()
    obj_eur = CAPITAL_INICIAL * OBJETIVO_GANANCIA_GLOBAL
    lim_eur = CAPITAL_INICIAL * LIMITE_PERDIDA_GLOBAL
    ultimo_escaneo = 0

    print(f"--- BOT PAPER TRADING v4 + RUGCHECK + TELEGRAM INICIADO | Capital: {CAPITAL_INICIAL}€ ---")
    print(
        f"Salidas netas: TP +{int(TAKE_PROFIT_PCT*100)}% | "
        f"BE en +{int(ACTIVACION_BREAKEVEN_PCT*100)}% (+{int(NIVEL_BREAKEVEN_PCT*100)}%) | "
        f"SL {int(STOP_LOSS_PCT*100)}% | Timeout {TIMEOUT_MINUTOS}m"
    )
    print(
        f"Filtros: Vol>={MIN_VOLUMEN_1H:,.0f}$ | Liq>={MIN_LIQUIDEZ_USD:,.0f}$ | "
        f"5m:+{MIN_CAMBIO_5M_PCT}%..+{MAX_CAMBIO_5M_PCT}% | B/S>={MIN_RATIO_COMPRAS_1H} | RugScore<={MAX_RUGCHECK_SCORE_NORM}"
    )
    print(f"Cortafuegos: Parar en {obj_eur:.0f}€ (+25%) o {lim_eur:.0f}€ (-15%)\n")

    enviar_telegram(
        f"🤖 Bot Paper Trading v4 iniciado\n"
        f"TP: +{int(TAKE_PROFIT_PCT*100)}% | BE: +{int(ACTIVACION_BREAKEVEN_PCT*100)}% | SL: {int(STOP_LOSS_PCT*100)}%\n"
        f"Liq >= {MIN_LIQUIDEZ_USD:,.0f}$ | 5m > +{MIN_CAMBIO_5M_PCT}% | RugCheck activo"
    )

    try:
        while True:
            ahora = time.time()

            equity, precios = gestionar_riesgo()
            pnl_global_pct = ((equity - CAPITAL_INICIAL) / CAPITAL_INICIAL) * 100
            hora = datetime.now().strftime("%H:%M:%S")
            print(
                f"[{hora}] Efectivo: {efectivo:.2f}€ | "
                f"Total: {equity:.2f}€ ({pnl_global_pct:+.2f}%) | "
                f"Abiertas: {len(posiciones)}"
            )

            if equity >= obj_eur:
                print("\n>>> OBJETIVO ALCANZADO. Cerrando todo y deteniendo el bot.")
                cerrar_todo(precios, "KILL_SWITCH_GANANCIA")
                enviar_resumen_final("🏆 Objetivo alcanzado (+25%)", inicio_sesion)
                break

            if equity <= lim_eur:
                print("\n>>> LÍMITE DE PÉRDIDA ALCANZADO. Cerrando todo y deteniendo el bot.")
                cerrar_todo(precios, "KILL_SWITCH_PERDIDA")
                enviar_resumen_final("🛑 Límite de pérdida (-15%)", inicio_sesion)
                break

            if (ahora - ultimo_escaneo) >= INTERVALO_ESCANEO_SEG:
                ultimo_escaneo = ahora
                if len(posiciones) < MAX_POSICIONES_ABIERTAS and efectivo >= MONTO_FIJO_OPERACION:
                    pares = scout()
                    candidatos, diag = filter_tokens(pares)
                    mejor, rug_score = analyst(candidatos, diag)
                    if mejor:
                        executor_comprar(mejor, rug_score)
                    else:
                        des = diag["descartes"]
                        rug_txt = f" | RugBloq:{diag['bloqueados_rug']} ({diag['ultimo_rug']})" if diag["bloqueados_rug"] > 0 else ""
                        if diag["mejor_descartada"]:
                            d = diag["mejor_descartada"]
                            print(
                                f"   [DIAG] Rev:{diag['revisados']} | "
                                f"Desc-> vol:{des['volumen']} liq:{des['liquidez']} "
                                f"1h:{des['cambio_1h']} 5m:{des['cambio_5m']} ratio:{des['ratio']}{rug_txt} | "
                                f"Top: {d['simbolo']} (vol:{d['vol_1h']:,.0f}$ liq:{d['liq_usd']:,.0f}$ "
                                f"1h:{d['cambio_1h']:+.1f}% 5m:{d['cambio_5m']:+.1f}% B/S:{d['ratio']:.2f} falla:{d['motivo']})"
                            )
                        elif rug_txt:
                            print(f"   [DIAG] Rev:{diag['revisados']}{rug_txt}")

            if posiciones:
                time.sleep(INTERVALO_POSICIONES_SEG)
            else:
                time.sleep(INTERVALO_ESCANEO_SEG)

    except KeyboardInterrupt:
        print("\n>>> Bot detenido manualmente. Cerrando posiciones abiertas...")
        _, precios = gestionar_riesgo()
        cerrar_todo(precios, "CIERRE_MANUAL")
        enviar_resumen_final("⏹️ Cierre manual", inicio_sesion)

    print(f"\n--- BOT FINALIZADO | Saldo final: {efectivo:.2f}€ ---")


if __name__ == "__main__":
    main()
