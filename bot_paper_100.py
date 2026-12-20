import time
import csv
import os
import requests
from datetime import datetime

# ==========================================
# CONFIGURACIÓN (Parámetros para 100 €)
# ==========================================
CAPITAL_INICIAL = 100.0          # Dinero ficticio inicial (€)
MONTO_FIJO_OPERACION = 15.0      # Importe fijo por moneda (€)
MAX_POSICIONES_ABIERTAS = 4      # Máximo 60 € en juego (40 € de reserva)

# Filtros de entrada (Módulo Filter)
MIN_VOLUMEN_1H = 40000.0         # Volumen mínimo en la última hora ($)
MIN_LIQUIDEZ_USD = 15000.0       # Liquidez mínima ($)
MIN_CAMBIO_1H_PCT = 5.0          # Mínimo +5% en la última hora
MAX_CAMBIO_1H_PCT = 60.0         # Máximo +60% en la última hora
MIN_RATIO_COMPRAS_1H = 1.05      # Más compras que ventas en la última hora
COOLDOWN_MINUTOS = 30            # Espera antes de recomprar la misma moneda

# Reglas de salida sobre PnL NETO real (Módulo Risk)
STOP_LOSS_PCT = -0.12            # Stop inicial (-12% neto ≈ -1,80€)
ACTIVACION_BREAKEVEN_PCT = 0.12  # Al tocar +12% neto, protege en positivo
NIVEL_BREAKEVEN_PCT = 0.01       # Suelo de protección (+1% neto)
ACTIVACION_TRAILING_PCT = 0.20   # Al tocar +20% neto, persigue el máximo
DISTANCIA_TRAILING_PCT = 0.08    # Vende si cae 8 puntos desde su pico máximo
TIMEOUT_MINUTOS = 60             # Cerrar si lleva 60 min abierta

# Cortafuegos global de la cuenta (Kill Switch)
OBJETIVO_GANANCIA_GLOBAL = 1.25  # Parar todo al llegar a +25% (125 €)
LIMITE_PERDIDA_GLOBAL = 0.85     # Parar todo al caer a -15% (85 €)

# Simulación realista de costes
FEE_PCT = 0.01                   # 1% comisión estimada por lado
SLIPPAGE_PCT = 0.015             # 1.5% deslizamiento estimado por lado

# Tiempos separados
INTERVALO_POSICIONES_SEG = 3     # Revisar monedas abiertas cada 3 segundos
INTERVALO_ESCANEO_SEG = 20       # Buscar monedas nuevas cada 20 segundos
ARCHIVO_CSV = "paper_trades_100_v3.csv"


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
cooldowns = {}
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
                "ratio_compras_1h", "max_pct_alcanzado", "min_pct_sufrido"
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
            round(pos["cambio_1h_entrada"], 2), round(pos["ratio_compras_1h"], 2),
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
        f"📊 RESUMEN DE SESIÓN (v3)\n"
        f"Motivo: {motivo_cierre}\n"
        f"Duración: {horas}h {minutos}m\n"
        f"Saldo: {CAPITAL_INICIAL:.2f}€ → {efectivo:.2f}€ ({pnl_total:+.2f}€ / {pnl_total_pct:+.1f}%)\n"
        f"Operaciones: {total_ops} ({ganadas} 🟢 | {perdidas} 🔴)\n"
        f"Acierto: {acierto:.1f}%\n"
        f"Mejor / Peor: {mejor:+.2f}€ / {peor:+.2f}€"
    )
    enviar_telegram(resumen)
    enviar_archivo_telegram(ARCHIVO_CSV, caption=f"📄 Registro v3 ({ARCHIVO_CSV})")


# ==========================================
# 1. SCOUT (Busca tokens recientes en Solana)
# ==========================================
def scout():
    try:
        url_perfiles = "https://api.dexscreener.com/token-profiles/latest/v1"
        r = requests.get(url_perfiles, timeout=10)
        perfiles = r.json()
        direcciones = [
            p["tokenAddress"]
            for p in perfiles
            if p.get("chainId") == "solana"
        ]
        if not direcciones:
            return []

        unicas = list(dict.fromkeys(direcciones))[:30]
        lote = ",".join(unicas)
        url_pares = f"https://api.dexscreener.com/tokens/v1/solana/{lote}"
        r_pares = requests.get(url_pares, timeout=10)
        datos = r_pares.json()
        return datos if isinstance(datos, list) else []
    except Exception as e:
        print(f"[SCOUT] Error de red: {e}")
        return []


# ==========================================
# 2. FILTER (Filtros + diagnóstico de descartes)
# ==========================================
def calcular_ratio_compras(par):
    txns_h1 = par.get("txns", {}).get("h1", {}) or {}
    buys = int(txns_h1.get("buys", 0) or 0)
    sells = int(txns_h1.get("sells", 0) or 0)
    if sells == 0:
        return float(buys) if buys > 0 else 0.0
    return buys / sells


def filter_tokens(pares):
    candidatos = []
    descartes = {"volumen": 0, "liquidez": 0, "tendencia": 0, "ratio": 0}
    mejor_descartada = None
    ahora = time.time()

    for par in pares:
        pair_addr = par.get("pairAddress")
        vol_1h = float(par.get("volume", {}).get("h1", 0) or 0)
        liq_usd = float(par.get("liquidity", {}).get("usd", 0) or 0)
        cambio_1h = float(par.get("priceChange", {}).get("h1", 0) or 0)
        precio = float(par.get("priceUsd", 0) or 0)
        ratio = calcular_ratio_compras(par)

        if not pair_addr or precio <= 0:
            continue
        if pair_addr in posiciones:
            continue
        if pair_addr in cooldowns:
            if (ahora - cooldowns[pair_addr]) < COOLDOWN_MINUTOS * 60:
                continue

        motivo_descarte = None
        if vol_1h < MIN_VOLUMEN_1H:
            descartes["volumen"] += 1
            motivo_descarte = "vol"
        elif liq_usd < MIN_LIQUIDEZ_USD:
            descartes["liquidez"] += 1
            motivo_descarte = "liq"
        elif not (MIN_CAMBIO_1H_PCT <= cambio_1h <= MAX_CAMBIO_1H_PCT):
            descartes["tendencia"] += 1
            motivo_descarte = "cambio"
        elif ratio < MIN_RATIO_COMPRAS_1H:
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
                    "ratio": ratio,
                    "motivo": motivo_descarte
                }

    diagnostico = {
        "revisados": len(pares),
        "descartes": descartes,
        "mejor_descartada": mejor_descartada
    }
    return candidatos, diagnostico


# ==========================================
# 3. ANALYST (Ordena por mayor volumen)
# ==========================================
def analyst(candidatos):
    if not candidatos:
        return None
    candidatos.sort(
        key=lambda x: float(x.get("volume", {}).get("h1", 0) or 0),
        reverse=True
    )
    return candidatos[0]


# ==========================================
# 4. EXECUTOR (Compra y venta ficticia)
# ==========================================
def executor_comprar(par):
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
    ratio = calcular_ratio_compras(par)

    precio_entrada_real = precio_mercado * (1 + SLIPPAGE_PCT)
    monto_neto = monto * (1 - FEE_PCT)
    cantidad_tokens = monto_neto / precio_entrada_real

    efectivo -= monto
    pair_addr = par["pairAddress"]
    simbolo = par.get("baseToken", {}).get("symbol", "UNKNOWN")

    valor_inicial_neto = cantidad_tokens * precio_mercado * (1 - SLIPPAGE_PCT) * (1 - FEE_PCT)
    pnl_inicial_pct = (valor_inicial_neto - monto) / monto

    posiciones[pair_addr] = {
        "pair_addr": pair_addr,
        "token_addr": par.get("baseToken", {}).get("address"),
        "simbolo": simbolo,
        "invertido": monto,
        "cantidad": cantidad_tokens,
        "precio_entrada": precio_entrada_real,
        "ultimo_precio": precio_mercado,
        "entrada_ts": time.time(),
        "vol_1h_entrada": vol_1h,
        "liq_entrada": liq_usd,
        "cambio_1h_entrada": cambio_1h,
        "ratio_compras_1h": ratio,
        "max_pnl_pct": pnl_inicial_pct,
        "min_pnl_pct": pnl_inicial_pct,
        "estado_stop": "STOP_LOSS"
    }
    print(
        f"[EXECUTOR] COMPRA {simbolo} | {monto:.2f}€ | Precio: {precio_entrada_real:.8f}$ | "
        f"Vol1h: {vol_1h:,.0f}$ | Liq: {liq_usd:,.0f}$ | Ratio B/S: {ratio:.2f}"
    )
    enviar_telegram(
        f"🔵 COMPRA {simbolo}\n"
        f"Invertido: {monto:.2f}€ | Vol1h: {vol_1h:,.0f}$ | Liq: {liq_usd:,.0f}$\n"
        f"Cambio 1h: {cambio_1h:+.1f}% | Compras/Ventas: {ratio:.2f}\n"
        f"Abiertas: {len(posiciones)}/{MAX_POSICIONES_ABIERTAS}"
    )


def executor_vender(pair_addr, precio_actual, motivo):
    global efectivo
    pos = posiciones.pop(pair_addr)

    precio_salida_real = precio_actual * (1 - SLIPPAGE_PCT)
    retorno_bruto = pos["cantidad"] * precio_salida_real
    retorno_neto = retorno_bruto * (1 - FEE_PCT)

    efectivo += retorno_neto
    cooldowns[pair_addr] = time.time()
    registrar_operacion(pos, retorno_neto, motivo)


# ==========================================
# 5. RISK (Stop Loss, Break-even, Trailing Stop y Timeout)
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

        stop_actual = STOP_LOSS_PCT
        motivo_stop = "STOP_LOSS"

        if pos["max_pnl_pct"] >= ACTIVACION_TRAILING_PCT:
            stop_trailing = pos["max_pnl_pct"] - DISTANCIA_TRAILING_PCT
            if stop_trailing > stop_actual:
                stop_actual = stop_trailing
                motivo_stop = "TRAILING_STOP"
        elif pos["max_pnl_pct"] >= ACTIVACION_BREAKEVEN_PCT:
            stop_actual = NIVEL_BREAKEVEN_PCT
            motivo_stop = "BREAK_EVEN"

        if motivo_stop != pos["estado_stop"]:
            pos["estado_stop"] = motivo_stop
            print(
                f"[RISK] {pos['simbolo']} cambia a {motivo_stop} "
                f"(suelo actual: {stop_actual*100:+.1f}% | pico: {pos['max_pnl_pct']*100:+.1f}%)"
            )

        if pnl_neto_pct <= stop_actual:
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

    print(f"--- BOT PAPER TRADING v3 + TELEGRAM INICIADO | Capital: {CAPITAL_INICIAL}€ ---")
    print(
        f"Salidas netas: SL {int(STOP_LOSS_PCT*100)}% | "
        f"BE en +{int(ACTIVACION_BREAKEVEN_PCT*100)}% | "
        f"Trailing en +{int(ACTIVACION_TRAILING_PCT*100)}% (-{int(DISTANCIA_TRAILING_PCT*100)}%)"
    )
    print(f"Cortafuegos: Parar en {obj_eur:.0f}€ (+25%) o {lim_eur:.0f}€ (-15%)\n")

    enviar_telegram(
        f"🤖 Bot Paper Trading v3 iniciado\n"
        f"Capital: {CAPITAL_INICIAL:.2f}€ | SL: {int(STOP_LOSS_PCT*100)}% | "
        f"Trailing desde +{int(ACTIVACION_TRAILING_PCT*100)}%"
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
                    mejor = analyst(candidatos)
                    if mejor:
                        executor_comprar(mejor)
                    elif diag["mejor_descartada"]:
                        d = diag["mejor_descartada"]
                        des = diag["descartes"]
                        print(
                            f"   [DIAG] Revisados: {diag['revisados']} | "
                            f"Descartes -> vol:{des['volumen']} liq:{des['liquidez']} "
                            f"cambio:{des['tendencia']} ratio:{des['ratio']} | "
                            f"Más cerca: {d['simbolo']} (vol:{d['vol_1h']:,.0f}$ liq:{d['liq_usd']:,.0f}$ "
                            f"1h:{d['cambio_1h']:+.1f}% B/S:{d['ratio']:.2f} falla:{d['motivo']})"
                        )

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
