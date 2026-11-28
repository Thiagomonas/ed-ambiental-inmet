#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Verifica previsões (Previous Runs API) contra observações INMET,
propagando as densidades do cabeçalho dos CSVs para o resultado.

Metodologia (Seção 3.1 do artigo):
  - Agregação diária no horário de Brasília (UTC-3)
  - Dia válido = >= N horas com leitura válida (default 20)
  - Chuva forte = obs > P95 dos dias chuvosos (>1mm) da estação
  - Métricas: MAE(Tmax), MAE(precip), POD, FAR, ETS
  - Densidades: lidas do cabeçalho (DENSIDADE_*KM, DIST_MIN_KM)

Uso:
    python verifica_previsoes.py \\
        --inmet-dir /caminho/csvs_com_densidade \\
        --forecast-dir /caminho/saida_previous_runs \\
        --saida resultado_verificacao.csv
"""

import argparse
import csv
import math
import re
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------------------------------------------------------------
# Configurações
# ---------------------------------------------------------------
TIMEZONE_OFFSET_H = -3
MIN_HOURS_VALID_DAY = 20
RAIN_THRESHOLD_MM = 1.0
PERCENTILE = 95.0
MIN_RAINY_DAYS_FOR_PERCENTILE = 5

# Raios de densidade esperados no cabeçalho (configurável)
RAIOS_DENSIDADE = [100, 150, 300]


# ---------------------------------------------------------------
# Utilidades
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
    if not txt or txt == ".":
        return None
    try:
        return float(txt)
    except ValueError:
        return None


def _parse_int(txt):
    v = _parse_float(txt)
    return int(v) if v is not None else None


def _percentile(values, p):
    if not values:
        return None
    s = sorted(values)
    k = (p / 100.0) * (len(s) - 1)
    lo, hi = int(math.floor(k)), int(math.ceil(k))
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _iso_to_utc_naive(raw: str):
    raw = raw.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# ---------------------------------------------------------------
# Parsing dos CSVs do INMET (com densidade no cabeçalho)
# ---------------------------------------------------------------
def parse_inmet_csv(path: Path) -> dict:
    text = None
    for enc in ("utf-8", "latin-1"):
        try:
            text = path.read_text(encoding=enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise RuntimeError(f"Codificação desconhecida: {path}")

    lines = text.splitlines()
    meta = {}
    header_idx = None
    for i, line in enumerate(lines):
        if line.strip().lower().startswith("data;"):
            header_idx = i
            break
        if ";" in line:
            parts = [p.strip() for p in line.split(";") if p.strip()]
            if len(parts) >= 2:
                meta[parts[0].rstrip(":").strip()] = parts[1]

    if header_idx is None:
        raise RuntimeError(f"Cabeçalho de colunas não encontrado: {path}")

    # --- NOVO: extrai densidades do cabeçalho ---
    densidades = {}
    for r in RAIOS_DENSIDADE:
        chave = f"DENSIDADE_{r}KM"
        densidades[f"densidade_{r}km"] = _parse_int(meta.get(chave))
    densidades["dist_min_km"] = _parse_float(meta.get("DIST_MIN_KM"))

    header = [c.strip() for c in lines[header_idx].split(";")]
    header_norm = [_normalize(h) for h in header]

    def find_col(*cands):
        for c in cands:
            nc = _normalize(c)
            if nc in header_norm:
                return header_norm.index(nc)
        return None

    idx_data = find_col("data")
    idx_hora = find_col("hora utc")
    idx_precip = find_col(
        "precipitacao total, horario (mm)",
        "precipitacao total horaria (mm)",
    )
    idx_temp = find_col(
        "temperatura do ar - bulbo seco, horaria (°c)",
        "temperatura do ar - bulbo seco, horaria (c)",
    )

    records = []
    for i in range(header_idx + 1, len(lines)):
        line = lines[i]
        if not line.strip():
            continue
        fields = line.split(";")
        if len(fields) <= idx_data:
            continue

        raw_date = fields[idx_data].strip()
        try:
            d = datetime.strptime(raw_date, "%Y/%m/%d").date()
        except ValueError:
            continue

        raw_hora = fields[idx_hora].strip() if idx_hora is not None and idx_hora < len(fields) else ""
        m = re.match(r"(\d{4})", raw_hora)
        if not m:
            continue
        hh, mm = int(m.group(1)[:2]), int(m.group(1)[2:])
        utc_dt = datetime(d.year, d.month, d.day, hh, mm)

        precip = _parse_float(fields[idx_precip]) if idx_precip is not None and idx_precip < len(fields) else None
        temp = _parse_float(fields[idx_temp]) if idx_temp is not None and idx_temp < len(fields) else None

        records.append({"utc_dt": utc_dt, "precip": precip, "temp": temp})

    return {
        "estacao": meta.get("ESTACAO", "?"),
        "codigo": meta.get("CODIGO (WMO)", "?"),
        "records": records,
        **densidades,  # <-- NOVO: inclui densidade_100km, etc.
    }


# ---------------------------------------------------------------
# Agregação diária
# ---------------------------------------------------------------
def aggregate_daily(records, precip_key, temp_key, min_hours):
    days = defaultdict(lambda: {"precip": 0.0, "n_precip": 0, "temp_values": []})
    for r in records:
        utc = r["utc_dt"]
        local = utc + timedelta(hours=TIMEZONE_OFFSET_H)
        p = r.get(precip_key)
        if p is not None:
            day_p = (local - timedelta(minutes=1)).date()
            days[day_p]["precip"] += p
            days[day_p]["n_precip"] += 1
        t = r.get(temp_key)
        if t is not None:
            days[local.date()]["temp_values"].append(t)
    out = {}
    for day, d in days.items():
        out[day] = {
            "precip": d["precip"] if d["n_precip"] >= min_hours else None,
            "n_precip": d["n_precip"],
            "temp_max": max(d["temp_values"]) if len(d["temp_values"]) >= min_hours else None,
            "n_temp": len(d["temp_values"]),
        }
    return out


# ---------------------------------------------------------------
# Parsing dos CSVs de previsão
# ---------------------------------------------------------------
def parse_forecast_csv(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise RuntimeError(f"Arquivo vazio: {path}")
    meta = {
        "estacao": rows[0].get("estacao", "?"),
        "codigo": rows[0].get("codigo", "?"),
        "modelo": rows[0].get("modelo", "?"),
    }
    records = []
    for row in rows:
        utc_dt = _iso_to_utc_naive(row.get("time_utc", ""))
        if utc_dt is None:
            continue
        rec = {"utc_dt": utc_dt}
        for col, val in row.items():
            if col.startswith("precipitation_previous_day") or \
               col.startswith("temperature_2m_previous_day"):
                rec[col] = _parse_float(val) if val else None
        records.append(rec)
    return {"meta": meta, "records": records}


# ---------------------------------------------------------------
# Métricas
# ---------------------------------------------------------------
def compute_metrics(obs_daily: dict, fc_daily: dict) -> dict:
    common = sorted(set(obs_daily) & set(fc_daily))
    rainy = [
        obs_daily[d]["precip"]
        for d in obs_daily
        if obs_daily[d]["precip"] is not None
        and obs_daily[d]["precip"] > RAIN_THRESHOLD_MM
    ]
    threshold = (
        _percentile(rainy, PERCENTILE)
        if len(rainy) >= MIN_RAINY_DAYS_FOR_PERCENTILE
        else None
    )
    temp_err = []
    for d in common:
        o, f = obs_daily[d]["temp_max"], fc_daily[d]["temp_max"]
        if o is not None and f is not None:
            temp_err.append(abs(f - o))
    mae_temp = statistics.mean(temp_err) if temp_err else None

    precip_err = []
    for d in common:
        o, f = obs_daily[d]["precip"], fc_daily[d]["precip"]
        if o is not None and f is not None:
            precip_err.append(abs(f - o))
    mae_precip = statistics.mean(precip_err) if precip_err else None

    H = M = FA = 0
    N = 0
    if threshold is not None:
        for d in common:
            o, f = obs_daily[d]["precip"], fc_daily[d]["precip"]
            if o is None or f is None:
                continue
            N += 1
            o_ev = o > threshold
            f_ev = f > threshold
            if o_ev and f_ev:
                H += 1
            elif o_ev and not f_ev:
                M += 1
            elif not o_ev and f_ev:
                FA += 1

    pod = H / (H + M) if (H + M) > 0 else None
    far = FA / (H + FA) if (H + FA) > 0 else None
    ets = None
    if N > 0 and (H + M) > 0 and (H + FA) > 0:
        h_rand = (H + M) * (H + FA) / N
        denom = H + M + FA - h_rand
        if denom > 0:
            ets = (H - h_rand) / denom

    return {
        "n_dias_obs": len(obs_daily),
        "n_dias_fc": len(fc_daily),
        "n_dias_comum": len(common),
        "n_dias_temp": len(temp_err),
        "mae_temp": mae_temp,
        "n_dias_precip": len(precip_err),
        "mae_precip": mae_precip,
        "limiar_p95_mm": threshold,
        "n_dias_chuvosos": len(rainy),
        "n_eventos_obs": H + M,
        "n_hits": H,
        "n_misses": M,
        "n_false_alarms": FA,
        "N": N,
        "POD": pod,
        "FAR": far,
        "ETS": ets,
    }


# ---------------------------------------------------------------
# Main
# ---------------------------------------------------------------
def _fmt(v, nd=3):
    if v is None:
        return "—"
    return f"{v:.{nd}f}"


def main():
    ap = argparse.ArgumentParser(
        description="Verificação de previsões contra observações INMET "
                    "(com densidade propagada do cabeçalho)."
    )
    ap.add_argument("--inmet-dir", type=Path, required=True)
    ap.add_argument("--forecast-dir", type=Path, required=True)
    ap.add_argument("--saida", type=Path, default=None)
    ap.add_argument("--min-horas", type=int, default=MIN_HOURS_VALID_DAY)
    args = ap.parse_args()

    # Carrega observações (indexa por código WMO)
    inmet_files = sorted(args.inmet_dir.glob("*.CSV")) + \
                  sorted(args.inmet_dir.glob("*.csv"))
    obs_by_codigo = {}
    for f in inmet_files:
        try:
            d = parse_inmet_csv(f)
            obs_by_codigo[d["codigo"]] = d
        except Exception as e:
            print(f"[ERRO obs] {f.name}: {e}", file=sys.stderr)

    # Carrega previsões
    fc_files = sorted(args.forecast_dir.glob("*_previous_runs.csv"))
    fc_by_key = {}
    for f in fc_files:
        try:
            d = parse_forecast_csv(f)
            fc_by_key[(d["meta"]["codigo"], d["meta"]["modelo"])] = d
        except Exception as e:
            print(f"[ERRO fc] {f.name}: {e}", file=sys.stderr)

    if not obs_by_codigo:
        sys.exit("Nenhuma observação carregada.")
    if not fc_by_key:
        sys.exit("Nenhuma previsão carregada.")

    # Horizontes disponíveis
    horizons = set()
    for d in fc_by_key.values():
        for r in d["records"]:
            for k in r:
                m = re.match(r"(?:precipitation|temperature_2m)_previous_day(\d+)", k)
                if m:
                    horizons.add(int(m.group(1)))
    horizons = sorted(horizons)

    # Detecta quais raios de densidade estão disponíveis
    raios_disponiveis = set()
    for d in obs_by_codigo.values():
        for r in RAIOS_DENSIDADE:
            if d.get(f"densidade_{r}km") is not None:
                raios_disponiveis.add(r)
    raios_disponiveis = sorted(raios_disponiveis)

    print(f"Obs: {len(obs_by_codigo)} estações | "
          f"FC: {len(fc_by_key)} arquivos | "
          f"Horizontes: {horizons}")
    print(f"Raios de densidade no cabeçalho: "
          f"{raios_disponiveis if raios_disponiveis else 'nenhum'}")
    print("-" * 110)

    results = []
    for (codigo, modelo), fc_data in sorted(fc_by_key.items()):
        if codigo not in obs_by_codigo:
            print(f"[SKIP] {codigo} sem observação correspondente")
            continue

        obs_data = obs_by_codigo[codigo]
        obs_daily = aggregate_daily(
            obs_data["records"], "precip", "temp", args.min_horas
        )

        for h in horizons:
            fc_daily = aggregate_daily(
                fc_data["records"],
                f"precipitation_previous_day{h}",
                f"temperature_2m_previous_day{h}",
                args.min_horas,
            )
            m = compute_metrics(obs_daily, fc_daily)

            # --- NOVO: adiciona densidades ao resultado ---
            linha = {
                "estacao": obs_data["estacao"],
                "codigo": codigo,
                "modelo": modelo,
                "horizonte_dias": h,
                "dist_min_km": obs_data.get("dist_min_km"),
                **m,
            }
            for r in RAIOS_DENSIDADE:
                linha[f"densidade_{r}km"] = obs_data.get(f"densidade_{r}km")
            results.append(linha)

    if not results:
        sys.exit("Nenhum resultado.")

    # Tabela no terminal (compacta, só horizontes de 1 dia para caber)
    print("\n=== AMOSTRA (horizonte = 1 dia) ===")
    header = ["Estação", "Cod", "Modelo", "MAE T", "MAE P",
              "D100", "D150", "D300"]
    widths = [15, 6, 22, 7, 7, 5, 5, 5]
    fmt = " ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*header))
    print("-" * (sum(widths) + len(widths) - 1))
    for r in results:
        if r["horizonte_dias"] != 1:
            continue
        print(fmt.format(
            r["estacao"][:15], r["codigo"][:6], r["modelo"][:22],
            _fmt(r["mae_temp"], 2), _fmt(r["mae_precip"], 2),
            str(r.get("densidade_100km", "—")),
            str(r.get("densidade_150km", "—")),
            str(r.get("densidade_300km", "—")),
        ))

    # Resumo agregado (mediana entre estações)
    print("\n=== RESUMO AGREGADO (mediana entre estações) ===")
    print(f"{'Modelo':<24} {'H':>3} {'n':>4} "
          f"{'MAE T':>8} {'MAE P':>8} {'POD':>8} {'FAR':>8} {'ETS':>8}")
    print("-" * 78)
    by_key = defaultdict(list)
    for r in results:
        by_key[(r["modelo"], r["horizonte_dias"])].append(r)
    for key in sorted(by_key):
        rows = by_key[key]
        med = lambda xs: statistics.median(xs) if xs else None
        mae_t = [r["mae_temp"] for r in rows if r["mae_temp"] is not None]
        mae_p = [r["mae_precip"] for r in rows if r["mae_precip"] is not None]
        pod = [r["POD"] for r in rows if r["POD"] is not None]
        far = [r["FAR"] for r in rows if r["FAR"] is not None]
        ets = [r["ETS"] for r in rows if r["ETS"] is not None]
        print(f"{key[0]:<24} {key[1]:>3} {len(rows):>4} "
              f"{_fmt(med(mae_t)):>8} {_fmt(med(mae_p)):>8} "
              f"{_fmt(med(pod), 2):>8} {_fmt(med(far), 2):>8} "
              f"{_fmt(med(ets), 2):>8}")

    # Salva CSV
    if args.saida:
        fieldnames = [
            "estacao", "codigo", "modelo", "horizonte_dias",
            "dist_min_km",
            "densidade_100km", "densidade_150km", "densidade_300km",
            "n_dias_obs", "n_dias_fc", "n_dias_comum",
            "n_dias_temp", "mae_temp",
            "n_dias_precip", "mae_precip",
            "limiar_p95_mm", "n_dias_chuvosos",
            "n_eventos_obs", "n_hits", "n_misses", "n_false_alarms", "N",
            "POD", "FAR", "ETS",
        ]
        with args.saida.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            w.writeheader()
            w.writerows(results)
        print(f"\nCSV salvo em {args.saida}")


if __name__ == "__main__":
    main()