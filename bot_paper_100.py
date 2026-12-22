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
MIN_LIQUIDEZ_USD = 30000.0       # Liquidez mínima ($) subida para reducir rug pulls/slippage
MIN_CAMBIO_1H_PCT = 5.0          # Mínimo +5% en la última hora
MAX_CAMBIO_1H_PCT = 60.0         # Máximo +60% en la última hora
MIN_CAMBIO_5M_PCT = 1.5          # Mínimo +1.5% en los últimos 5 min (evita cuchillos cayendo)
MAX_CAMBIO_5M_PCT = 25.0         # Máximo +25% en 5 min (evita entrar en picos verticales)
MIN_RATIO_COMPRAS_1H = 2.0       # Presión compradora clara en 1h (compras >= 2x ventas)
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
            url
