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
COOLDOWN_MINUTOS = 30            # Espera antes de recomprar la misma moneda

# Reglas de salida por moneda (Módulo Risk)
TAKE_PROFIT_PCT = 0.25           # Vender automáticamente al subir +25%
STOP_LOSS_PCT = -0.10            # Vender si cae un -10%
TIMEOUT_MINUTOS = 60             # Cerrar si lleva 60 min estancada

# Cortafuegos global de la cuenta (Kill Switch)
OBJETIVO_GANANCIA_GLOBAL = 1.25  # Parar todo al llegar a +25% (125 €)
LIMITE_PERDIDA_GLOBAL = 0.85     # Parar todo al caer a -15% (85 €)

# Simulación realista de costes
FEE_PCT = 0.01                   # 1% comisión estimada
SLIPPAGE_PCT = 0.015             # 1.5% deslizamiento estimado

# Tiempos separados
INTERVALO_POSICIONES_SEG = 3     # Revisar monedas abiertas cada 3 segundos
INTERVALO_ESCANEO_SEG = 20       # Buscar monedas nuevas cada 20 segundos
ARCHIVO_CSV = "paper_trades_100.csv"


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
                "retorno", "pnl", "pnl_pct", "duracion_min"
            ])


def registrar_operacion(pos, retorno, motivo):
    pnl = retorno - pos["invertido"]
    pnl_pct = (pnl / pos["invertido"]) * 100
    duracion = round((time.time() - pos["entrada_ts"]) / 60, 1)
    fecha = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    operaciones_sesion.append(pnl)

    with open(ARCHIVO_CSV, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            fecha, pos["simbolo"], motivo, round(pos["invertido"], 2),
            round(retorno, 2), round(pnl, 2), round(pnl_pct, 2), duracion
        ])

    icono = "🟢" if pnl >= 0 else "🔴"
    texto = (
        f"{icono} VENTA {pos['simbolo']} ({motivo})\n"
        f"PnL: {pnl:+.2f}€ ({pnl_pct:+.1f}%) | Duración: {duracion}m\n"
        f"Efectivo: {efectivo:.2f}€"
    )
    print(
        f"[LOGGER] VENTA {pos['simbolo']} | Motivo: {motivo} | "
        f"PnL: {pnl:+.2f}€ ({pnl_pct:+.1f}%)"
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
        f"📊 RESUMEN DE SESIÓN\n"
        f"Motivo: {motivo_cierre}\n"
        f"Duración: {horas}h {minutos}m\n"
        f"Saldo: {CAPITAL_INICIAL:.2f}€ → {efectivo:.2f}€ ({pnl_total:+.2f}€ / {pnl_total_pct:+.1f}%)\n"
        f"Operaciones: {total_ops} ({ganadas} 🟢 | {perdidas} 🔴)\n"
        f"Acierto: {acierto:.1f}%\n"
        f"Mejor / Peor: {mejor:+.2f}€ / {peor:+.2f}€"
    )
    enviar_telegram(resumen)
    enviar_archivo_telegram(ARCHIVO_CSV, caption="📄 Registro de operaciones (paper_trades_100.csv)")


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
# 2. FILTER (Aplica tus mínimos y máximos)
# ==========================================
def filter_tokens(pares):
    candidatos = []
    ahora = time.time()

    for par in pares:
        pair_addr = par.get("pairAddress")
        vol_1h = float(par.get("volume", {}).get("h1", 0) or 0)
        liq_usd = float(par.get("liquidity", {}).get("usd", 0) or 0)
        cambio_1h = float(par.get("priceChange", {}).get("h1", 0) or 0)
        precio = float(par.get("priceUsd", 0) or 0)

        if not pair_addr or precio <= 0:
            continue
        if pair_addr in posiciones:
            continue
        if pair_addr in cooldowns:
            if (ahora - cooldowns[pair_addr]) < COOLDOWN_MINUTOS * 60:
                continue

        cumple_volumen = vol_1h >= MIN_VOLUMEN_1H
        cumple_liquidez = liq_usd >= MIN_LIQUIDEZ_USD
        cumple_tendencia = MIN_CAMBIO_1H_PCT <= cambio_1h <= MAX_CAMBIO_1H_PCT

        if cumple_volumen and cumple_liquidez and cumple_tendencia:
            candidatos.append(par)

    return candidatos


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

    precio_entrada_real = precio_mercado * (1 + SLIPPAGE_PCT)
    monto_neto = monto * (1 - FEE_PCT)
    cantidad_tokens = monto_neto / precio_entrada_real

    efectivo -= monto
    pair_addr = par["pairAddress"]
    simbolo = par.get("baseToken", {}).get("symbol", "UNKNOWN")

    posiciones[pair_addr] = {
        "pair_addr": pair_addr,
        "token_addr": par.get("baseToken", {}).get("address"),
        "simbolo": simbolo,
        "invertido": monto,
        "cantidad": cantidad_tokens,
        "precio_entrada": precio_entrada_real,
        "entrada_ts": time.time()
    }
    print(
        f"[EXECUTOR] COMPRA {simbolo} | Invertido: {monto:.2f}€ | "
        f"Precio: {precio_entrada_real:.8f}$"
    )
    enviar_telegram(
        f"🔵 COMPRA {simbolo}\n"
        f"Invertido: {monto:.2f}€ | Precio: {precio_entrada_real:.8f}$\n"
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
# 5. RISK (Take Profit fijo, Stop-loss y Timeout)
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
                if addr in posiciones:
                    precios[addr] = float(par.get("priceUsd", 0) or 0)
        return precios
    except Exception:
        return {}


def gestionar_riesgo():
    precios = obtener_precios_abiertos()
    ahora = time.time()
    valor_posiciones = 0.0

    for pair_addr in list(posiciones.keys()):
        pos = posiciones[pair_addr]
        precio_actual = precios.get(pair_addr, pos["precio_entrada"])

        cambio_pct = (precio_actual - pos["precio_entrada"]) / pos["precio_entrada"]
        minutos_abierta = (ahora - pos["entrada_ts"]) / 60

        if cambio_pct >= TAKE_PROFIT_PCT:
            executor_vender(pair_addr, precio_actual, "TAKE_PROFIT")
        elif cambio_pct <= STOP_LOSS_PCT:
            executor_vender(pair_addr, precio_actual, "STOP_LOSS")
        elif minutos_abierta >= TIMEOUT_MINUTOS:
            executor_vender(pair_addr, precio_actual, "TIMEOUT")
        else:
            valor_est = (
                pos["cantidad"] * precio_actual
                * (1 - SLIPPAGE_PCT) * (1 - FEE_PCT)
            )
            valor_posiciones += valor_est

    equity_total = efectivo + valor_posiciones
    return equity_total, precios


def cerrar_todo(precios, motivo):
    for pair_addr in list(posiciones.keys()):
        precio = precios.get(pair_addr, posiciones[pair_addr]["precio_entrada"])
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

    print(f"--- BOT PAPER TRADING v2 + TELEGRAM INICIADO | Capital: {CAPITAL_INICIAL}€ ---")
    print(f"Reglas: TP +{int(TAKE_PROFIT_PCT*100)}% | SL {int(STOP_LOSS_PCT*100)}% | Vigilancia: {INTERVALO_POSICIONES_SEG}s")
    print(f"Cortafuegos: Parar en {obj_eur:.0f}€ (+25%) o {lim_eur:.0f}€ (-15%)\n")

    enviar_telegram(
        f"🤖 Bot Paper Trading iniciado\n"
        f"Capital: {CAPITAL_INICIAL:.2f}€ | TP: +{int(TAKE_PROFIT_PCT*100)}% | SL: {int(STOP_LOSS_PCT*100)}%"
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
                    candidatos = filter_tokens(pares)
                    mejor = analyst(candidatos)
                    if mejor:
                        executor_comprar(mejor)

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
