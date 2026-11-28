#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Regressão de efeitos mistos para testar H1 e H2 do artigo.

Entradas:
  - resultado_comparacao_ifs_com_densidade.csv
  - resultado_comparacao_aifs_com_densidade.csv
  - Pasta com CSVs do INMET (para extrair latitude, altitude, precipitação média)

Saídas:
  - coeficientes_h1_h2.csv       (tabela de coeficientes dos 4 modelos)
  - diagnostico_residuos.png     (Q-Q plot e histograma)
  - homocedasticidade.png        (resíduos vs. ajustados)
  - sensibilidade.csv            (resultados por raio e critério de filtro)
  - dados_consolidados.csv       (base final usada nos modelos)

Uso:
    python regressao_mista.py \\
        --ifs resultado_comparacao_ifs_com_densidade.csv \\
        --aifs resultado_comparacao_aifs_com_densidade.csv \\
        --inmet-dir /caminho/csvs_inmet \\
        --saida-dir /caminho/saida_regressao

Requisitos:
    pip install pandas numpy statsmodels scipy matplotlib
    pip install libpysal esda   (opcional, para I de Moran)
"""

import argparse
import math
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.formula.api as smf
from scipy import stats

# Diagnóstico espacial (opcional)
try:
    import libpysal
    from esda.moran import Moran
    HAS_MORAN = True
except ImportError:
    HAS_MORAN = False

# Matplotlib (para salvar figuras)
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    HAS_MPL = True
except ImportError:
    HAS_MPL = False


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
    if not txt:
        return None
    try:
        return float(txt)
    except ValueError:
        return None


# ---------------------------------------------------------------
# Extração de metadados dos CSVs do INMET
# ---------------------------------------------------------------
def ler_metadados_inmet(pasta: Path) -> pd.DataFrame:
    """
    Lê o cabeçalho de todos os CSVs do INMET e retorna um DataFrame
    com: codigo, estacao, latitude, longitude, altitude, precip_media.

    precip_media = média da precipitação diária (mm/dia) no período
    (calculada a partir das linhas horárias).
    """
    arquivos = sorted(pasta.glob("*.CSV")) + sorted(pasta.glob("*.csv"))
    if not arquivos:
        sys.exit(f"Nenhum CSV encontrado em {pasta}")

    registros = []
    for arq in arquivos:
        texto = None
        for enc in ("utf-8", "latin-1"):
            try:
                texto = arq.read_text(encoding=enc)
                break
            except UnicodeDecodeError:
                continue
        if texto is None:
            print(f"[AVISO] {arq.name}: encoding desconhecido — ignorado")
            continue

        linhas = texto.splitlines()
        meta = {}
        idx_col = None
        for i, linha in enumerate(linhas):
            if linha.strip().lower().startswith("data;"):
                idx_col = i
                break
            if ";" in linha:
                partes = [p.strip() for p in linha.split(";") if p.strip()]
                if len(partes) >= 2:
                    meta[partes[0].rstrip(":").strip()] = partes[1]

        if idx_col is None:
            continue

        codigo = meta.get("CODIGO (WMO)", "?")
        estacao = meta.get("ESTACAO", "?")
        lat = _parse_float(meta.get("LATITUDE"))
        lon = _parse_float(meta.get("LONGITUDE"))
        alt = _parse_float(meta.get("ALTITUDE"))
        if lat is None or lon is None:
            continue

        # precipitação diária (soma das 24h por dia) -> média
        header = [c.strip() for c in linhas[idx_col].split(";")]
        header_norm = [_normalize(h) for h in header]
        try:
            idx_precip = header_norm.index(
                _normalize("PRECIPITAÇĂO TOTAL, HORÁRIO (mm)")
            )
        except ValueError:
            try:
                idx_precip = header_norm.index(
                    _normalize("PRECIPITAÇÃO TOTAL, HORÁRIO (mm)")
                )
            except ValueError:
                idx_precip = None

        idx_data = header_norm.index(_normalize("Data")) if _normalize("Data") in header_norm else 0

        precip_por_dia = {}
        if idx_precip is not None:
            for j in range(idx_col + 1, len(linhas)):
                campos = linhas[j].split(";")
                if len(campos) <= max(idx_data, idx_precip):
                    continue
                d = campos[idx_data].strip()
                p = _parse_float(campos[idx_precip])
                if d and p is not None:
                    precip_por_dia[d] = precip_por_dia.get(d, 0.0) + p

        precip_media = (
            float(np.mean(list(precip_por_dia.values())))
            if precip_por_dia else None
        )

        registros.append({
            "codigo": codigo,
            "estacao": estacao,
            "latitude": lat,
            "longitude": lon,
            "altitude": alt,
            "precip_media": precip_media,
        })

    df = pd.DataFrame(registros)
    # deduplica por código
    df = df.drop_duplicates(subset="codigo", keep="first").reset_index(drop=True)
    print(f"Metadados extraídos de {len(df)} estações.")
    return df


# ---------------------------------------------------------------
# Consolidação dos dados
# ---------------------------------------------------------------
def consolidar(ifs_csv: Path, aifs_csv: Path, meta: pd.DataFrame) -> pd.DataFrame:
    ifs = pd.read_csv(ifs_csv)
    aifs = pd.read_csv(aifs_csv)
    df = pd.concat([ifs, aifs], ignore_index=True)

    # Filtra estações com observação válida
    df = df[df["n_dias_obs"] > 0].copy()

    # Junta metadados (latitude, altitude, precip_media)
    df = df.merge(
        meta[["codigo", "latitude", "longitude", "altitude", "precip_media"]],
        on="codigo", how="left",
    )

    # Modelo como categórica (IFS = referência)
    df["is_aifs"] = (df["modelo"].str.contains("aifs", case=False)).astype(int)

    # Log da densidade (com +1 para evitar log(0))
    for r in [100, 150, 300]:
        col = f"densidade_{r}km"
        if col in df.columns:
            df[f"log_densidade_{r}"] = np.log(df[col].fillna(0) + 1)

    # Dummies de horizonte
    df["horizonte"] = df["horizonte_dias"].astype("category")

    df = df[df["codigo"] != "A229"].copy()  # exclui Tucuruí

    print(f"Base consolidada: {len(df)} linhas, "
          f"{df['codigo'].nunique()} estações, "
          f"{df['modelo'].nunique()} modelos.")
    return df


# ---------------------------------------------------------------
# Padronização (z-score) para interpretação dos coeficientes
# ---------------------------------------------------------------
def padronizar(df: pd.DataFrame, cols: list) -> pd.DataFrame:
    df = df.copy()
    for c in cols:
        if c in df.columns:
            mu, sd = df[c].mean(), df[c].std()
            if sd > 0:
                df[f"{c}_z"] = (df[c] - mu) / sd
            else:
                df[f"{c}_z"] = 0.0
    return df


# ---------------------------------------------------------------
# Ajuste dos modelos
# ---------------------------------------------------------------
def ajustar_modelos(df: pd.DataFrame, raio: int = 150) -> dict:
    col_dens = f"log_densidade_{raio}_z"
    cols_controle = [c for c in ["latitude_z", "altitude_z", "precip_media_z"]
                     if c in df.columns]
    base_formula = f"{col_dens} + " + " + ".join(cols_controle) + " + C(horizonte)"

    # --- NOVO: lista completa de colunas para dropna ---
    cols_modelo = ["mae_temp", "mae_precip", col_dens] + cols_controle
    cols_modelo = [c for c in cols_modelo if c in df.columns]

    modelos = {}

    # ---- Modelo 1: MAE T ~ densidade + controles (H1) ----
    sub = df[df["is_aifs"] == 0].dropna(subset=cols_modelo).copy()
    if len(sub) >= 5:
        try:
            m_orig["H1_temp"] = smf.mixedlm(
                f"mae_temp ~ {base_formula}", sub, groups=sub["codigo"],
            ).fit(reml=True)
            modelos["H1_temp"] = m_orig.get_robustcov_results(cov_type="HC1")
        except Exception as e:
            print(f"[ERRO] H1_temp: {e}")
    else:
        print(f"[SKIP] H1_temp: apenas {len(sub)} observações válidas "
              f"(mínimo 5). Estações com dados: {sub['codigo'].nunique()}")

    # ---- Modelo 2: MAE P ~ densidade + controles (H1) ----
    sub = df[df["is_aifs"] == 0].dropna(subset=cols_modelo).copy()
    if len(sub) >= 5:
        try:
            modelos["H1_precip"] = smf.mixedlm(
                f"mae_precip ~ {base_formula}", sub, groups=sub["codigo"],
            ).fit(reml=True)
        except Exception as e:
            print(f"[ERRO] H1_precip: {e}")

    # ---- Modelo 3: MAE T ~ densidade × modelo + controles (H2) ----
    sub = df.dropna(subset=cols_modelo).copy()
    if len(sub) >= 5:
        try:
            formula_h2 = (f"mae_temp ~ {col_dens} * is_aifs + "
                          + " + ".join(cols_controle) + " + C(horizonte)")
            modelos["H2_temp"] = smf.mixedlm(
                formula_h2, sub, groups=sub["codigo"],
            ).fit(reml=True)
        except Exception as e:
            print(f"[ERRO] H2_temp: {e}")

    # ---- Modelo 4: MAE P ~ densidade × modelo + controles (H2) ----
    sub = df.dropna(subset=cols_modelo).copy()
    if len(sub) >= 5:
        try:
            formula_h2 = (f"mae_precip ~ {col_dens} * is_aifs + "
                          + " + ".join(cols_controle) + " + C(horizonte)")
            modelos["H2_precip"] = smf.mixedlm(
                formula_h2, sub, groups=sub["codigo"],
            ).fit(reml=True)
        except Exception as e:
            print(f"[ERRO] H2_precip: {e}")

    return modelos


# ---------------------------------------------------------------
# Extração de coeficientes
# ---------------------------------------------------------------
def extrair_coeficientes(modelos: dict, raio: int = 150) -> pd.DataFrame:
    """Extrai coeficientes, SE, IC 95% e p-valor de cada modelo."""
    linhas = []
    for nome, m in modelos.items():
        for var in m.params.index:
            if var.startswith("C(horizonte)"):
                continue  # omite dummies de horizonte da tabela principal
            linhas.append({
                "modelo": nome,
                "raio_km": raio,
                "variavel": var,
                "estimativa": m.params[var],
                "erro_padrao": m.bse[var],
                "z": m.tvalues[var],
                "p_valor": m.pvalues[var],
                "ic95_inf": m.conf_int().loc[var, 0],
                "ic95_sup": m.conf_int().loc[var, 1],
                "aic": m.aic,
                "bic": m.bic,
                "n_obs": int(m.nobs),
            })
    return pd.DataFrame(linhas)


# ---------------------------------------------------------------
# Diagnóstico
# ---------------------------------------------------------------
def diagnosticar(modelo, nome: str, saida_dir: Path):
    """Salva Q-Q plot, histograma e resíduos vs. ajustados."""
    if not HAS_MPL:
        return
    resid = modelo.resid
    fitted = modelo.fittedvalues

    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    axes[0].hist(resid, bins=20, edgecolor="black", alpha=0.7)
    axes[0].set_title(f"Histograma dos resíduos — {nome}")
    axes[0].set_xlabel("Resíduo")
    stats.probplot(resid, dist="norm", plot=axes[1])
    axes[1].set_title(f"Q-Q plot — {nome}")
    plt.tight_layout()
    plt.savefig(saida_dir / f"qq_{nome}.png", dpi=150)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(6, 4))
    ax.scatter(fitted, resid, alpha=0.5)
    ax.axhline(0, color="red", linestyle="--")
    ax.set_xlabel("Valores ajustados")
    ax.set_ylabel("Resíduos")
    ax.set_title(f"Resíduos vs. ajustados — {nome}")
    plt.tight_layout()
    plt.savefig(saida_dir / f"homocedasticidade_{nome}.png", dpi=150)
    plt.close(fig)


def teste_moran(df, modelo, nome):
    if not HAS_MORAN:
        return {"modelo": nome, "I_moran": None, "p_valor": None,
                "observacao": "libpysal não instalado"}

    resid = np.asarray(modelo.resid)
    # group_labels tem um valor por observação (repetido para cada horizonte)
    # ou um valor por grupo? Depende da versão do statsmodels.
    # Vamos usar o índice do DataFrame original (modelo.model.data.row_labels)
    try:
        row_labels = modelo.model.data.row_labels
        codigos = df.loc[row_labels, "codigo"].values
    except Exception:
        # fallback: assume que resid está na mesma ordem de df
        codigos = df["codigo"].values[:len(resid)]

    resid_por_estacao = (
        pd.DataFrame({"resid": resid, "codigo": codigos})
        .groupby("codigo")["resid"]
        .mean()
    )

    coords_df = df.drop_duplicates("codigo").set_index("codigo")
    coords_df = coords_df.loc[
        coords_df.index.intersection(resid_por_estacao.index),
        ["latitude", "longitude"],
    ].dropna()
    resid_por_estacao = resid_por_estacao.loc[coords_df.index]

    if len(coords_df) < 5:
        return {"modelo": nome, "I_moran": None, "p_valor": None,
                "observacao": "poucas estações"}

    try:
        w = libpysal.weights.KNN.from_array(
            coords_df.values, k=min(4, len(coords_df) - 1)
        )
        w.transform = "r"
        moran = Moran(resid_por_estacao.values, w)
        return {"modelo": nome, "I_moran": float(moran.I),
                "p_valor": float(moran.p_sim), "observacao": ""}
    except Exception as e:
        return {"modelo": nome, "I_moran": None, "p_valor": None,
                "observacao": f"erro: {e}"}


# ---------------------------------------------------------------
# Sensibilidade
# ---------------------------------------------------------------
def sensibilidade(df: pd.DataFrame, raios=(100, 150, 300)) -> pd.DataFrame:
    """Ajusta o modelo H1 (MAE T ~ densidade) para cada raio e filtro."""
    linhas = []
    for raio in raios:
        col_dens = f"log_densidade_{raio}_z"
        if col_dens not in df.columns:
            continue
        for min_frac in [0.0, 0.8]:
            sub = df[df["is_aifs"] == 0].copy()
            sub = sub[sub["n_dias_obs"] / 305 >= min_frac]
            sub = sub.dropna(subset=["mae_temp", col_dens])
            if len(sub) < 5:
                continue
            try:
                m = smf.mixedlm(
                    f"mae_temp ~ {col_dens} + C(horizonte)",
                    sub, groups=sub["codigo"],
                ).fit(reml=True)
                linhas.append({
                    "raio_km": raio,
                    "min_frac_dias": min_frac,
                    "beta_densidade": m.params[col_dens],
                    "se": m.bse[col_dens],
                    "p_valor": m.pvalues[col_dens],
                    "n_obs": int(m.nobs),
                    "n_estacoes": sub["codigo"].nunique(),
                })
            except Exception as e:
                print(f"[SENS] Falha em raio={raio}, min_frac={min_frac}: {e}")
    return pd.DataFrame(linhas)


# ---------------------------------------------------------------
# Main
# ---------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(
        description="Regressão de efeitos mistos para H1 e H2."
    )
    ap.add_argument("--ifs", type=Path, required=True,
                    help="CSV com resultados do IFS (com densidade)")
    ap.add_argument("--aifs", type=Path, required=True,
                    help="CSV com resultados do AIFS (com densidade)")
    ap.add_argument("--inmet-dir", type=Path, required=True,
                    help="Pasta com CSVs do INMET (para latitude/altitude/precip)")
    ap.add_argument("--saida-dir", type=Path, required=True,
                    help="Pasta onde salvar os resultados")
    args = ap.parse_args()

    args.saida_dir.mkdir(parents=True, exist_ok=True)

    # 1. Metadados
    print("=" * 70)
    print("1. Extraindo metadados dos CSVs do INMET")
    print("=" * 70)
    meta = ler_metadados_inmet(args.inmet_dir)

    # 2. Consolidação
    print("\n" + "=" * 70)
    print("2. Consolidando IFS + AIFS")
    print("=" * 70)
    df = consolidar(args.ifs, args.aifs, meta)

    # 3. Padronização
    print("\n" + "=" * 70)
    print("3. Padronizando variáveis contínuas")
    print("=" * 70)
    cols_z = ["log_densidade_100", "log_densidade_150", "log_densidade_300",
              "latitude", "altitude", "precip_media"]
    df = padronizar(df, cols_z)
    print(f"Variáveis padronizadas: "
          f"{[c for c in cols_z if f'{c}_z' in df.columns]}")

    # Salva base consolidada
    df.to_csv(args.saida_dir / "dados_consolidados.csv", index=False)
    print(f"Base salva em {args.saida_dir / 'dados_consolidados.csv'}")

    # 4. Ajuste dos modelos (raio 150 km)
    print("\n" + "=" * 70)
    print("4. Ajustando modelos de efeitos mistos (raio 150 km)")
    print("=" * 70)
    modelos = ajustar_modelos(df, raio=150)
    if not modelos:
        sys.exit("Nenhum modelo ajustado — verifique os dados.")

    for nome, m in modelos.items():
        print(f"\n--- {nome} ---")
        print(f"  n = {int(m.nobs)}, AIC = {m.aic:.1f}, BIC = {m.bic:.1f}")
        # Mostra só os coeficientes de interesse
        for var in m.params.index:
            if var.startswith("C(horizonte)"):
                continue
            print(f"  {var:<30} beta = {m.params[var]:+.4f} "
                  f"(SE = {m.bse[var]:.4f}, p = {m.pvalues[var]:.4f})")

    # 5. Tabela de coeficientes
    print("\n" + "=" * 70)
    print("5. Salvando tabela de coeficientes")
    print("=" * 70)
    coefs = extrair_coeficientes(modelos, raio=150)
    coefs.to_csv(args.saida_dir / "coeficientes_h1_h2.csv", index=False)
    print(f"Tabela salva em {args.saida_dir / 'coeficientes_h1_h2.csv'}")

    # 6. Diagnóstico
    print("\n" + "=" * 70)
    print("6. Diagnóstico")
    print("=" * 70)
    for nome, m in modelos.items():
        diagnosticar(m, nome, args.saida_dir)
        print(f"  {nome}: figuras salvas")

    # 7. I de Moran
    print("\n" + "=" * 70)
    print("7. Autocorrelação espacial (I de Moran)")
    print("=" * 70)
    if not HAS_MORAN:
        print("  libpysal/esda não instalados — pulando. "
              "Instale com: pip install libpysal esda")
    moran_resultados = []
    for nome, m in modelos.items():
        r = teste_moran(df, m, nome)
        moran_resultados.append(r)
        print(f"  {nome}: I = {r['I_moran']}, p = {r['p_valor']} {r['observacao']}")
    pd.DataFrame(moran_resultados).to_csv(
        args.saida_dir / "moran.csv", index=False
    )

    # 8. Sensibilidade
    print("\n" + "=" * 70)
    print("8. Análise de sensibilidade (raios × filtro de dias válidos)")
    print("=" * 70)
    sens = sensibilidade(df, raios=(100, 150, 300))
    if not sens.empty:
        sens.to_csv(args.saida_dir / "sensibilidade.csv", index=False)
        print(sens.to_string(index=False))
        print(f"\nSalvo em {args.saida_dir / 'sensibilidade.csv'}")
    else:
        print("Nenhum resultado de sensibilidade.")

    # 9. Sumário final
    print("\n" + "=" * 70)
    print("9. RESUMO")
    print("=" * 70)
    for nome, m in modelos.items():
        if "temp" in nome and "H1" in nome:
            var = "log_densidade_150_z"
            if var in m.params.index:
                beta = m.params[var]
                p = m.pvalues[var]
                sig = "***" if p < 0.001 else "**" if p < 0.01 else "*" if p < 0.05 else "n.s."
                print(f"H1 (MAE T): beta densidade = {beta:+.4f} ({sig}, p={p:.4f})")
        if "temp" in nome and "H2" in nome:
            inter = "log_densidade_150_z:is_aifs"
            if inter in m.params.index:
                beta = m.params[inter]
                p = m.pvalues[inter]
                sig = "***" if p < 0.001 else "**" if p < 0.01 else "*" if p < 0.05 else "n.s."
                print(f"H2 (interação): beta = {beta:+.4f} ({sig}, p={p:.4f})")

    print(f"\nTodos os resultados em: {args.saida_dir}")


if __name__ == "__main__":
    main()