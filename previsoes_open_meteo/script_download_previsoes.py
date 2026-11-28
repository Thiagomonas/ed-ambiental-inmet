#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Baixa previsões retrospectivas (Previous Runs API) da Open-Meteo
para cada estação INMET encontrada em uma pasta de CSVs.

Uso:
    python baixa_previous_runs.py /pasta/dos/csvs /pasta/de/saida \
        --inicio 2026-01-01 --fim 2026-10-31

Requisitos:
    pip install requests

Saída:
    - Um CSV por estação: <CODIGO>_<ESTACAO>_previous_runs.csv
    - Um índice consolidado: indice_estacoes.csv
"""

import argparse
import csv
import re
import sys
import time
from pathlib import Path
from datetime import date

import requests

# ---------------------------------------------------------------
# Configurações
# ---------------------------------------------------------------
BASE_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"

# Variáveis a baixar. Ajuste conforme necessidade do artigo.
# O artigo usa precipitação acumulada em 24 h e temperatura máxima diária.
# Aqui baixamos precipitação e temperatura horárias; a agregação diária
# pode ser feita a jusante.
VARIAVEIS_HORARIAS = [
    "precipitation_previous_day1",
    "precipitation_previous_day2",
    "precipitation_previous_day3",
    "temperature_2m_previous_day1",
    "temperature_2m_previous_day2",
    "temperature_2m_previous_day3",
]

# Modelo: "ecmwf_ifs025" (físico) ou "ecmwf_aifs025" (IA).
# A API aceita &models=... ; se omitido, usa o padrão (melhor modelo disponível).
# Para o artigo, recomenda-se rodar duas vezes, uma por modelo.
MODELO_PADRAO = "ecmwf_ifs025"   # troque para "ecmwf_aifs025" para o modelo de IA

# Pausa entre requisições (segundos) para não sobrecarregar a API
PAUSA = 0.5

# Timeout da requisição (segundos)
TIMEOUT = 60

# ---------------------------------------------------------------
# Parsing dos CSVs do INMET
# ---------------------------------------------------------------
def normaliza(s: str) -> str:
    s = s.strip().lower()
    subs = {
        "á": "a", "à": "a", "ã": "a", "â": "a", "ä": "a",
        "é": "e", "ê": "e", "è": "e", "ë": "e",
        "í": "i", "î": "i", "ì": "i", "ï": "i",
        "ó": "o", "ô": "o", "õ": "o", "ò": "o", "ö": "o",
        "ú": "u", "û": "u", "ù": "u", "ü": "u",
        "ç": "c",
    }
    for a, b in subs.items():
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", s).strip()


def parse_coord(txt: str):
    """Converte '-1,41111111' -> -1.41111111 ; vazio/inválido -> None."""
    if txt is None:
        return None
    txt = txt.strip().replace(",", ".")
    if txt == "":
        return None
    try:
        return float(txt)
    except ValueError:
        return None


def ler_metadados_estacao(caminho: Path) -> dict:
    """
    Lê o cabeçalho de um CSV do INMET e retorna:
    {estacao, codigo, latitude, longitude, altitude, uf, regiao}
    """
    texto = None
    for enc in ("utf-8", "latin-1"):
        try:
            texto = caminho.read_text(encoding=enc)
            break
        except UnicodeDecodeError:
            continue
    if texto is None:
        raise RuntimeError(f"Não foi possível decodificar {caminho}")

    meta = {}
    for linha in texto.splitlines():
        if linha.strip().lower().startswith("data;"):
            break
        if ";" in linha:
            partes = [p.strip() for p in linha.split(";") if p.strip()]
            if len(partes) >= 2:
                chave = partes[0].rstrip(":").strip()
                valor = partes[1]
                meta[chave] = valor

    estacao = meta.get("ESTACAO", "?")
    codigo = meta.get("CODIGO (WMO)", "?")
    lat = parse_coord(meta.get("LATITUDE"))
    lon = parse_coord(meta.get("LONGITUDE"))
    alt = parse_coord(meta.get("ALTITUDE"))
    uf = meta.get("UF", "?")
    regiao = meta.get("REGIAO", "?")

    return {
        "arquivo": caminho.name,
        "estacao": estacao,
        "codigo": codigo,
        "latitude": lat,
        "longitude": lon,
        "altitude": alt,
        "uf": uf,
        "regiao": regiao,
    }


def coleta_estacoes(pasta: Path) -> list:
    arquivos = sorted(pasta.glob("*.CSV")) + sorted(pasta.glob("*.csv"))
    estacoes = []
    for arq in arquivos:
        try:
            m = ler_metadados_estacao(arq)
            if m["latitude"] is None or m["longitude"] is None:
                print(f"[AVISO] {arq.name}: sem lat/lon — ignorado")
                continue
            estacoes.append(m)
        except Exception as e:
            print(f"[ERRO] {arq.name}: {e}")
    return estacoes


# ---------------------------------------------------------------
# Consulta à Previous Runs API
# ---------------------------------------------------------------
def consulta_previous_runs(lat: float, lon: float,
                           inicio: date, fim: date,
                           modelo: str,
                           variaveis: list) -> dict:
    """
    Faz uma requisição à Previous Runs API e retorna o JSON.
    Levanta exceção em caso de erro HTTP.
    """
    params = {
        "latitude": f"{lat:.6f}",
        "longitude": f"{lon:.6f}",
        "start_date": inicio.isoformat(),
        "end_date": fim.isoformat(),
        "hourly": ",".join(variaveis),
        "models": modelo,
        "timezone": "UTC",       # manter UTC para alinhar com o INMET
        "timeformat": "iso8601",
    }
    r = requests.get(BASE_URL, params=params, timeout=TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(
            f"HTTP {r.status_code} para ({lat},{lon}) — {r.text[:300]}"
        )
    return r.json()


def json_para_linhas(dados: dict, meta: dict, modelo: str) -> list:
    """
    Converte o JSON da API em uma lista de dicionários (uma linha por hora).
    Cada linha traz metadados da estação + modelo + todas as variáveis.
    """
    hourly = dados.get("hourly", {})
    tempos = hourly.get("time", [])
    if not tempos:
        return []

    # nomes das variáveis na ordem em que aparecem
    nomes = [k for k in hourly.keys() if k != "time"]

    linhas = []
    for i, t in enumerate(tempos):
        linha = {
            "estacao": meta["estacao"],
            "codigo": meta["codigo"],
            "latitude": meta["latitude"],
            "longitude": meta["longitude"],
            "modelo": modelo,
            "time_utc": t,
        }
        for nome in nomes:
            valores = hourly.get(nome, [])
            linha[nome] = valores[i] if i < len(valores) else None
        linhas.append(linha)
    return linhas


def nome_arquivo_saida(meta: dict, modelo: str) -> str:
    cod = re.sub(r"[^A-Za-z0-9_-]", "", meta["codigo"] or "SEMCOD")
    est = re.sub(r"[^A-Za-z0-9_-]", "", meta["estacao"] or "SEMEST")
    return f"{cod}_{est}_{modelo}_previous_runs.csv"


# ---------------------------------------------------------------
# Main
# ---------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(
        description="Baixa Previous Runs da Open-Meteo para estações INMET."
    )
    ap.add_argument("pasta_csvs", type=Path,
                    help="Pasta com os CSVs do INMET")
    ap.add_argument("pasta_saida", type=Path,
                    help="Pasta onde salvar os CSVs de previsão")
    ap.add_argument("--inicio", required=True,
                    help="Data inicial (YYYY-MM-DD)")
    ap.add_argument("--fim", required=True,
                    help="Data final (YYYY-MM-DD)")
    ap.add_argument("--modelo", default=MODELO_PADRAO,
                    help=f"Modelo Open-Meteo (default: {MODELO_PADRAO}). "
                         "Use 'ecmwf_aifs025' para o modelo de IA.")
    ap.add_argument("--variaveis", nargs="+", default=VARIAVEIS_HORARIAS,
                    help="Lista de variáveis horárias a baixar.")
    args = ap.parse_args()

    inicio = date.fromisoformat(args.inicio)
    fim = date.fromisoformat(args.fim)
    if fim < inicio:
        sys.exit("ERRO: --fim anterior a --inicio")

    args.pasta_saida.mkdir(parents=True, exist_ok=True)

    estacoes = coleta_estacoes(args.pasta_csvs)
    if not estacoes:
        sys.exit(f"Nenhuma estação encontrada em {args.pasta_csvs}")

    print(f"Encontradas {len(estacoes)} estações.")
    print(f"Período: {inicio} a {fim}")
    print(f"Modelo: {args.modelo}")
    print(f"Variáveis: {', '.join(args.variaveis)}")
    print("-" * 70)

    indice = []
    erros = []

    for k, meta in enumerate(estacoes, start=1):
        nome = f"{meta['estacao']} ({meta['codigo']})"
        print(f"[{k}/{len(estacoes)}] {nome} @ "
              f"({meta['latitude']:.4f}, {meta['longitude']:.4f}) ...",
              end=" ", flush=True)

        try:
            dados = consulta_previous_runs(
                meta["latitude"], meta["longitude"],
                inicio, fim, args.modelo, args.variaveis,
            )
            linhas = json_para_linhas(dados, meta, args.modelo)

            if not linhas:
                print("SEM DADOS")
                erros.append((meta["estacao"], meta["codigo"], "sem dados"))
                continue

            arq_saida = args.pasta_saida / nome_arquivo_saida(meta, args.modelo)
            with arq_saida.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(linhas[0].keys()))
                w.writeheader()
                w.writerows(linhas)

            # estatísticas rápidas de completude
            total = len(linhas)
            preenchidas = {
                v: sum(1 for ln in linhas if ln.get(v) is not None)
                for v in args.variaveis
            }
            print(f"{total} horas -> {arq_saida.name}")
            for v, n in preenchidas.items():
                if n < total:
                    print(f"     {v}: {n}/{total} preenchidas "
                          f"({100*n/total:.1f}%)")

            indice.append({
                "estacao": meta["estacao"],
                "codigo": meta["codigo"],
                "latitude": meta["latitude"],
                "longitude": meta["longitude"],
                "modelo": args.modelo,
                "inicio": inicio.isoformat(),
                "fim": fim.isoformat(),
                "n_horas": total,
                **{f"n_{v}": preenchidas[v] for v in args.variaveis},
                "arquivo_saida": arq_saida.name,
            })

        except Exception as e:
            print(f"ERRO: {e}")
            erros.append((meta["estacao"], meta["codigo"], str(e)))

        time.sleep(PAUSA)

    # índice consolidado
    if indice:
        arq_idx = args.pasta_saida / f"indice_estacoes_{args.modelo}.csv"
        with arq_idx.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(indice[0].keys()))
            w.writeheader()
            w.writerows(indice)
        print("-" * 70)
        print(f"Índice salvo em: {arq_idx}")

    if erros:
        print("\nERROS:")
        for est, cod, msg in erros:
            print(f"  - {est} ({cod}): {msg}")

    print(f"\nConcluído: {len(indice)} estações com dados, {len(erros)} erros.")


if __name__ == "__main__":
    main()