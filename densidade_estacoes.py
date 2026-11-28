#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Adiciona linhas de densidade (100, 150, 300 km) ao cabeçalho de cada
CSV do INMET, criando cópias em uma pasta de saída.

Uso:
    python incrementa_densidade.py /pasta/csvs_inmet /pasta/saida
    python incrementa_densidade.py /pasta/csvs_inmet /pasta/saida \
        --raios 100 150 300

Requisitos: apenas biblioteca padrão.
"""

import argparse
import math
import re
import sys
from pathlib import Path


# ---------------------------------------------------------------
# Utilidades de parsing
# ---------------------------------------------------------------
def _normalize(s: str) -> str:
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


def _parse_float(txt):
    if txt is None:
        return None
    txt = txt.strip().replace(",", ".")
    if not txt:
        return None
    try:
        return float(txt)
    except ValueError:
        return None


def ler_cabecalho_e_corpo(caminho: Path):
    """
    Lê um CSV do INMET e separa:
    - linhas_cabecalho: linhas 'CHAVE:;VALOR;...' antes da linha 'Data;...'
    - linha_colunas: a linha que começa com 'Data;'
    - linhas_dados: todas as linhas após a linha de colunas

    Retorna (linhas_cabecalho, linha_colunas, linhas_dados, encoding).
    """
    texto = None
    encoding_usado = None
    for enc in ("utf-8", "latin-1"):
        try:
            texto = caminho.read_text(encoding=enc)
            encoding_usado = enc
            break
        except UnicodeDecodeError:
            continue
    if texto is None:
        raise RuntimeError(f"Codificação desconhecida: {caminho}")

    linhas = texto.splitlines()
    idx_colunas = None
    for i, linha in enumerate(linhas):
        if linha.strip().lower().startswith("data;"):
            idx_colunas = i
            break

    if idx_colunas is None:
        raise RuntimeError(f"{caminho.name}: cabeçalho de colunas não encontrado")

    linhas_cabecalho = linhas[:idx_colunas]
    linha_colunas = linhas[idx_colunas]
    linhas_dados = linhas[idx_colunas + 1:]

    return linhas_cabecalho, linha_colunas, linhas_dados, encoding_usado


def extrair_metadados(linhas_cabecalho):
    """Converte as linhas 'CHAVE:;VALOR;...' em um dict."""
    meta = {}
    for linha in linhas_cabecalho:
        if ";" in linha:
            partes = [p.strip() for p in linha.split(";") if p.strip()]
            if len(partes) >= 2:
                chave = partes[0].rstrip(":").strip()
                meta[chave] = partes[1]
    return meta


# ---------------------------------------------------------------
# Distância e densidade
# ---------------------------------------------------------------
def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = (math.sin(dphi / 2) ** 2 +
         math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2)
    return 2 * R * math.asin(math.sqrt(a))


def calcular_densidades(estacoes, raios_km):
    """
    estacoes: lista de dicts com 'codigo', 'latitude', 'longitude'
    Retorna dict: codigo -> {f'densidade_{r}km': int, 'dist_min_km': float}
    """
    resultado = {}
    for i, ref in enumerate(estacoes):
        dists = []
        for j, alvo in enumerate(estacoes):
            if i == j:
                continue
            d = haversine_km(ref["latitude"], ref["longitude"],
                             alvo["latitude"], alvo["longitude"])
            dists.append(d)
        dist_min = min(dists) if dists else None
        entrada = {"dist_min_km": round(dist_min, 2) if dist_min is not None else None}
        for r in raios_km:
            entrada[f"densidade_{r}km"] = sum(1 for d in dists if d <= r)
        resultado[ref["codigo"]] = entrada
    return resultado


# ---------------------------------------------------------------
# Injeção no cabeçalho
# ---------------------------------------------------------------
def injetar_densidade(linhas_cabecalho, dens_estacao, raios_km):
    """
    Adiciona linhas DENSIDADE_<r>KM; valor; antes da linha de colunas.
    Se já existir, substitui.
    """
    # Remove linhas antigas de densidade (para não duplicar)
    chaves_dens = {f"DENSIDADE_{r}KM" for r in raios_km}
    chaves_dens.add("DIST_MIN_KM")
    novas = []
    for linha in linhas_cabecalho:
        chave = linha.split(";")[0].rstrip(":").strip() if ";" in linha else ""
        if chave in chaves_dens:
            continue
        novas.append(linha)

    # Adiciona as novas linhas
    for r in raios_km:
        valor = dens_estacao.get(f"densidade_{r}km", "")
        novas.append(f"DENSIDADE_{r}KM:;{valor};")
    if dens_estacao.get("dist_min_km") is not None:
        novas.append(f"DIST_MIN_KM:;{dens_estacao['dist_min_km']};")

    return novas


# ---------------------------------------------------------------
# Main
# ---------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(
        description="Injeta densidade de estações no cabeçalho dos CSVs do INMET."
    )
    ap.add_argument("pasta_entrada", type=Path,
                    help="Pasta com os CSVs originais do INMET")
    ap.add_argument("pasta_saida", type=Path,
                    help="Pasta onde salvar os CSVs com densidade no cabeçalho")
    ap.add_argument("--raios", nargs="+", type=int, default=[100, 150, 300],
                    help="Raios em km (default: 100 150 300)")
    args = ap.parse_args()

    arquivos = sorted(args.pasta_entrada.glob("*.CSV")) + \
               sorted(args.pasta_entrada.glob("*.csv"))
    if not arquivos:
        sys.exit(f"Nenhum CSV encontrado em {args.pasta_entrada}")

    args.pasta_saida.mkdir(parents=True, exist_ok=True)
    raios = sorted(set(args.raios))

    # ---- 1ª passada: coletar metadados de todas as estações ----
    print(f"Lendo {len(arquivos)} CSVs ...")
    infos = []  # (caminho, cabecalho, linha_colunas, dados, encoding, meta)
    for arq in arquivos:
        try:
            cab, col, dados, enc = ler_cabecalho_e_corpo(arq)
            meta = extrair_metadados(cab)
            lat = _parse_float(meta.get("LATITUDE"))
            lon = _parse_float(meta.get("LONGITUDE"))
            cod = meta.get("CODIGO (WMO)", "?")
            if lat is None or lon is None:
                print(f"[AVISO] {arq.name}: sem lat/lon — ignorado")
                continue
            infos.append({
                "arquivo": arq,
                "cabecalho": cab,
                "linha_colunas": col,
                "dados": dados,
                "encoding": enc,
                "meta": meta,
                "codigo": cod,
                "estacao": meta.get("ESTACAO", "?"),
                "latitude": lat,
                "longitude": lon,
            })
        except Exception as e:
            print(f"[ERRO] {arq.name}: {e}")

    if not infos:
        sys.exit("Nenhuma estação válida encontrada.")

    # Remove duplicatas por código (mantém primeira ocorrência)
    vistos = set()
    infos_unicas = []
    for info in infos:
        if info["codigo"] in vistos:
            print(f"[AVISO] código {info['codigo']} duplicado — "
                  f"mantendo {info['arquivo'].name}")
            continue
        vistos.add(info["codigo"])
        infos_unicas.append(info)

    print(f"Estações únicas: {len(infos_unicas)}")

    # ---- 2ª passada: calcular densidades ----
    estacoes_para_dens = [
        {"codigo": i["codigo"], "latitude": i["latitude"], "longitude": i["longitude"]}
        for i in infos_unicas
    ]
    densidades = calcular_densidades(estacoes_para_dens, raios)

    # ---- 3ª passada: injetar e salvar ----
    print(f"\nInjetando densidades e salvando em {args.pasta_saida} ...")
    resumo = []
    for info in infos_unicas:
        cod = info["codigo"]
        dens = densidades.get(cod, {})
        novo_cab = injetar_densidade(info["cabecalho"], dens, raios)

        # Reconstrói o CSV
        linhas_finais = novo_cab + [info["linha_colunas"]] + info["dados"]
        conteudo = "\n".join(linhas_finais) + "\n"

        arq_saida = args.pasta_saida / info["arquivo"].name
        arq_saida.write_text(conteudo, encoding=info["encoding"])

        resumo.append({
            "codigo": cod,
            "estacao": info["estacao"],
            "dist_min_km": dens.get("dist_min_km"),
            **{f"densidade_{r}km": dens.get(f"densidade_{r}km") for r in raios},
            "arquivo_saida": arq_saida.name,
        })

    # ---- Resumo ----
    print(f"\n{len(resumo)} arquivos salvos.")
    header = ["Código", "Estação", "Dist.min"] + [f"D{r}km" for r in raios]
    widths = [7, 22, 9] + [6] * len(raios)
    fmt = " ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*header))
    print("-" * (sum(widths) + len(widths) - 1))
    for r in sorted(resumo, key=lambda x: x["estacao"]):
        print(fmt.format(
            r["codigo"][:7], r["estacao"][:22],
            r["dist_min_km"] if r["dist_min_km"] is not None else "—",
            *[r[f"densidade_{x}km"] for x in raios]
        ))


if __name__ == "__main__":
    main()