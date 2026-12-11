#!/usr/bin/env python3
"""
Monitor de chuva (Open-Meteo -> Telegram), feito para rodar no GitHub Actions.

Dois modos no mesmo script:
  1. ALERTA URGENTE: olha as próximas 12 horas e só manda mensagem se
     probabilidade >= 60% E volume > 0.1 mm na mesma hora. Senão, fica em silêncio.
  2. RESUMO DA SEMANA: grade de 7 dias estilo Google. Enviado em qualquer
     execução entre 06:00 e 10:59 (Recife) ou quando o workflow é disparado
     manualmente.

Uso local (para testar sem enviar nada ao Telegram):
    python monitor_chuva.py --dry-run
    python monitor_chuva.py --dry-run --resumo
"""

import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# Força IPv4 (evita quedas de conexão com o Telegram em runners sem IPv6 estável).
# Precisa ser definido ANTES de importar o requests.
import urllib3.util.connection as _urllib3_cn

_urllib3_cn.HAS_IPV6 = False

import requests

# =============================================================================
#  CONFIGURAÇÃO — EDITE APENAS ESTA SEÇÃO
# =============================================================================
#
#  COORDENADAS DA SUA PROPRIEDADE
#  ------------------------------
#  Como pegar: abra o Google Maps, clique com o botão direito exatamente sobre
#  o local da propriedade. O primeiro item do menu mostra algo como
#  "-8.12345, -37.12345". Clique nele para copiar.
#     • 1º número = LATITUDE   • 2º número = LONGITUDE
#  Use PONTO como separador decimal (nunca vírgula).
#  No Brasil os dois números normalmente são NEGATIVOS (Sul / Oeste).
#
LATITUDE = -8.584460     # <-- EXEMPLO (Recife). COLE AQUI A LATITUDE DA SUA PROPRIEDADE
LONGITUDE = -39.812480  # <-- EXEMPLO (Recife). COLE AQUI A LONGITUDE DA SUA PROPRIEDADE

FUSO = "America/Recife"  # fuso usado na API e para decidir a hora local

# --- Modo Alerta Urgente ---
ALERTA_JANELA_HORAS = 12    # quantas horas olhar à frente (hora atual + as seguintes)
ALERTA_PROB_MIN = 60        # probabilidade mínima (%)  -> usa >=
ALERTA_MM_MIN = 0.1         # volume mínimo (mm)        -> usa >

# --- Modo Resumo da Semana ---
# O resumo é enviado se a hora local da execução estiver nesta faixa
# (06:00 até 10:59, horário de Recife). A faixa larga existe porque o cron do
# GitHub Actions às vezes atrasa bastante.
# ATENÇÃO: com execuções às 07h e 09h, as duas caem nessa faixa, então o resumo
# chega 2x por dia. Para receber só 1x, use por ex. range(6, 9) (06:00–08:59).
HORAS_ENVIO_RESUMO = range(6, 11)
HORARIOS_GRADE = (6, 9, 12, 15, 18, 21)   # horários exibidos na linha de cada dia
DIA_SECO_ATE_MM = 1.0       # total do dia abaixo disso  -> ☀️
DIA_FORTE_A_PARTIR_MM = 10.0  # total do dia a partir disso -> 🌧️ (entre os dois: 🌦️)

# =============================================================================
#  FIM DA CONFIGURAÇÃO
# =============================================================================

API_URL = "https://api.open-meteo.com/v1/forecast"
DIAS_SEMANA = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


@dataclass
class Hora:
    dt: datetime   # horário local (naive), já no fuso America/Recife
    prob: int      # precipitation_probability (%)
    mm: float      # precipitation (mm)


# ----------------------------------------------------------------------------
#  Open-Meteo
# ----------------------------------------------------------------------------
def buscar_previsao() -> list[Hora]:
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "hourly": "precipitation_probability,precipitation",
        "timezone": FUSO,
        "forecast_days": 7,
    }
    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            resp = requests.get(API_URL, params=params, timeout=20)
            resp.raise_for_status()
            h = resp.json()["hourly"]
            horas = []
            for t, p, m in zip(h["time"], h["precipitation_probability"], h["precipitation"]):
                horas.append(Hora(datetime.fromisoformat(t), int(p or 0), float(m or 0.0)))
            if not horas:
                raise ValueError("resposta sem dados horários")
            return horas
        except (requests.RequestException, KeyError, ValueError) as exc:
            ultimo_erro = exc
            print(f"[aviso] Open-Meteo falhou (tentativa {tentativa}/3): {exc}")
            time.sleep(5 * tentativa)
    raise RuntimeError(f"Não foi possível obter a previsão da Open-Meteo: {ultimo_erro}")


# ----------------------------------------------------------------------------
#  Telegram
# ----------------------------------------------------------------------------
def enviar_telegram(texto: str, dry_run: bool = False) -> None:
    if dry_run:
        print("\n----- (dry-run) mensagem que seria enviada -----")
        print(texto)
        print("------------------------------------------------")
        return

    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("Defina as variáveis TELEGRAM_TOKEN e TELEGRAM_CHAT_ID.")

    resp = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": texto,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        },
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"Telegram respondeu {resp.status_code}: {resp.text}")
    print("[ok] Mensagem enviada ao Telegram.")


# ----------------------------------------------------------------------------
#  Utilidades de formatação
# ----------------------------------------------------------------------------
def fmt_mm(valor: float, casas: int = 1) -> str:
    return f"{valor:.{casas}f}".replace(".", ",") + " mm"


# ----------------------------------------------------------------------------
#  Modo 1: Alerta urgente
# ----------------------------------------------------------------------------
def montar_alerta(horas: list[Hora], agora: datetime) -> str | None:
    """Retorna o texto do alerta, ou None se não houver motivo para avisar."""
    inicio = agora.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    fim = inicio + timedelta(hours=ALERTA_JANELA_HORAS)
    janela = [h for h in horas if inicio <= h.dt < fim]

    gatilhos = [h for h in janela if h.prob >= ALERTA_PROB_MIN and h.mm > ALERTA_MM_MIN]
    if not gatilhos:
        return None

    linhas = ["🚨 *ALERTA DE CHUVA*", "", f"Chuva prevista nas próximas {ALERTA_JANELA_HORAS} horas:", ""]
    for h in gatilhos:
        linhas.append(f"🕐 *{h.dt:%H:%M}* — {h.prob}% de chance — {fmt_mm(h.mm, 2)}")
    return "\n".join(linhas)


# ----------------------------------------------------------------------------
#  Modo 2: Resumo da semana
# ----------------------------------------------------------------------------
def emoji_do_dia(total_mm: float) -> str:
    if total_mm < DIA_SECO_ATE_MM:
        return "☀️"
    if total_mm >= DIA_FORTE_A_PARTIR_MM:
        return "🌧️"
    return "🌦️"


def montar_resumo(horas: list[Hora]) -> str:
    por_dia: dict = {}
    for h in horas:
        por_dia.setdefault(h.dt.date(), []).append(h)

    linhas = ["📅 *Previsão de chuva — próximos 7 dias*"]
    for dia in sorted(por_dia):
        registros = por_dia[dia]
        prob_max = max(h.prob for h in registros)
        total = sum(h.mm for h in registros)
        por_hora = {h.dt.hour: h.prob for h in registros}

        cabecalho = (
            f"*{DIAS_SEMANA[dia.weekday()]} ({dia:%d/%m})* "
            f"{emoji_do_dia(total)}  máx {prob_max}% · {fmt_mm(total)}"
        )
        grade = " | ".join(
            f"{hr:02d}h: {por_hora[hr]}%" if hr in por_hora else f"{hr:02d}h: --"
            for hr in HORARIOS_GRADE
        )
        linhas.append("")
        linhas.append(cabecalho)
        linhas.append(f"`{grade}`")

    linhas.append("")
    linhas.append("☀️ seco · 🌦️ chuva moderada · 🌧️ chuva forte")
    return "\n".join(linhas)


# ----------------------------------------------------------------------------
#  Execução
# ----------------------------------------------------------------------------
def main() -> int:
    dry_run = "--dry-run" in sys.argv
    forcar_resumo = "--resumo" in sys.argv

    agora = datetime.now(ZoneInfo(FUSO))
    evento = os.environ.get("GITHUB_EVENT_NAME", "")  # "schedule" ou "workflow_dispatch"
    enviar_resumo = (
        forcar_resumo
        or evento == "workflow_dispatch"
        or agora.hour in HORAS_ENVIO_RESUMO
    )

    print(f"[info] Execução em {agora:%d/%m/%Y %H:%M} (Recife) — evento: {evento or 'local'}")
    horas = buscar_previsao()

    # 1) Alerta urgente (roda sempre; silencioso se não houver chuva relevante)
    alerta = montar_alerta(horas, agora)
    if alerta:
        enviar_telegram(alerta, dry_run)
    else:
        print("[info] Sem alerta: nenhuma das próximas horas atinge os critérios.")

    # 2) Resumo da semana (só na execução da manhã ou manual)
    if enviar_resumo:
        enviar_telegram(montar_resumo(horas), dry_run)
    else:
        print("[info] Fora do horário do resumo semanal; nada a enviar.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
