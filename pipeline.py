"""
pipeline.py: análise das segmentações (.gpkg). Nada de Streamlit aqui.

Fluxo:
    ler_gpkg()        -> lê e valida cada arquivo (um por ano)
    juntar_e_medir()  -> junta os anos e mede a área de cada copa em m²
    montar_tabelas()  -> variação de copa, biomassa e totais por ano
    processar()       -> faz tudo isso de uma vez e devolve o resultado para o app
"""
from __future__ import annotations

import io
import json
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

MAX_ARQUIVOS = 5
CRS_GEOGRAFICO = "EPSG:4326"

# ============================================================
# REGRAS DO NOTEBOOK (iguais às usadas no TCC)
# ============================================================
CRS_METRICO_FIXO = None        # None = escolhe o UTM pela localização; ou force, ex.: "EPSG:31980"
LIMITE_BASE_M2 = 5.0           # área inicial abaixo disso: V% não confiável (indeterminada)
TOLERANCIA_PCT = 10.0          # |V%| menor que isso = "estável"


def agb_jucker(h, cd):
    """Biomassa acima do solo (kg), Jucker et al. (2017), Eq. 7, angiospermas.
    h = altura (m); cd = diâmetro equivalente da copa (m)."""
    return 0.016 * ((h * cd) ** 2.013) * np.exp(0.204 ** 2 / 2)


def classificar_tendencia(v_pct, base_m2):
    """'aumento', 'estável', 'redução' ou 'indeterminada' (base pequena ou sem dado)."""
    if pd.isna(v_pct) or pd.isna(base_m2) or base_m2 < LIMITE_BASE_M2:
        return "indeterminada"
    if v_pct > TOLERANCIA_PCT:
        return "aumento"
    if v_pct < -TOLERANCIA_PCT:
        return "redução"
    return "estável"


# ============================================================
# LEITURA E VALIDAÇÃO DOS ARQUIVOS
# ============================================================
class ErroArquivo(Exception):
    """Problema nos arquivos enviados (a mensagem é mostrada ao usuário)."""


COLUNAS_ID = ("id", "det_id")
COLUNAS_ALTURA = ("altura", "altura_m", "h", "height")
COLUNAS_OBS = ("observacao", "observação", "obs")

INDICADORES = {
    "EVI_Medio": "EVI",
    "NDVI_Medio": "NDVI",
    "Precipitacao_mm": "Precipitação",
    "Temperatura_C": "Temp. superfície",
}


def _achar_coluna(colunas, candidatas):
    """Procura uma coluna ignorando maiúsculas/minúsculas."""
    mapa = {str(c).lower(): c for c in colunas}
    for nome in candidatas:
        if nome in mapa:
            return mapa[nome]
    return None


def ler_gpkg(conteudo: bytes, nome: str, ano: int):
    """Lê um .gpkg, valida e devolve (GeoDataFrame em lat/lon com det_id, ano, altura_m, observacao; avisos)."""
    import geopandas as gpd

    with tempfile.TemporaryDirectory() as pasta:
        caminho = Path(pasta) / "entrada.gpkg"
        caminho.write_bytes(conteudo)
        try:
            gdf = gpd.read_file(caminho)
        except Exception as erro:
            raise ErroArquivo(f"**{nome}**: não consegui abrir como GeoPackage ({erro}).") from erro

    if gdf.crs is None:
        raise ErroArquivo(f"**{nome}**: a camada está sem sistema de coordenadas (CRS). "
                          "No QGIS, defina o CRS da camada e exporte de novo.")
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].copy()
    if gdf.empty:
        raise ErroArquivo(f"**{nome}**: o arquivo não tem nenhuma copa (polígono).")
    if not gdf.geom_type.isin(["Polygon", "MultiPolygon"]).all():
        raise ErroArquivo(f"**{nome}**: a camada deve ter apenas polígonos (as copas das árvores).")

    col_id = _achar_coluna(gdf.columns, COLUNAS_ID)
    if col_id is None:
        raise ErroArquivo(f"**{nome}**: não encontrei a coluna **ID**. Crie essa coluna no QGIS "
                          "com a numeração das árvores e exporte de novo.")
    ids = pd.to_numeric(gdf[col_id], errors="coerce")
    if ids.isna().any() or (ids % 1 != 0).any():
        raise ErroArquivo(f"**{nome}**: a coluna ID deve ter números inteiros em todas as linhas.")
    gdf["det_id"] = ids.astype(int)
    repetidos = sorted(gdf.loc[gdf["det_id"].duplicated(), "det_id"].unique())

    col_h = _achar_coluna(gdf.columns, COLUNAS_ALTURA)
    gdf["altura_m"] = pd.to_numeric(gdf[col_h], errors="coerce") if col_h else np.nan
    col_o = _achar_coluna(gdf.columns, COLUNAS_OBS)
    gdf["observacao"] = gdf[col_o].fillna("").astype(str) if col_o else ""
    gdf["ano"] = int(ano)

    gdf["geometry"] = gdf.geometry.make_valid()
    gdf = gdf[["det_id", "ano", "altura_m", "observacao", "geometry"]]
    avisos = []
    if repetidos:  # mesmo ID em mais de um polígono: une numa copa só (dissolve), como no notebook
        gdf = gdf.dissolve(by="det_id", as_index=False)
        avisos.append(f"{nome}: IDs repetidos ({', '.join(map(str, repetidos))}) foram unidos em uma única copa.")
    gdf = gdf.to_crs(CRS_GEOGRAFICO)
    return gdf[["det_id", "ano", "altura_m", "observacao", "geometry"]], avisos


def juntar_e_medir(gdfs):
    """Junta os anos e calcula a área de cada copa (m²) num sistema métrico (UTM) escolhido pela localização."""
    import geopandas as gpd
    import pyproj

    todos = gpd.GeoDataFrame(pd.concat(gdfs, ignore_index=True), geometry="geometry", crs=CRS_GEOGRAFICO)
    crs_metrico = CRS_METRICO_FIXO or todos.estimate_utm_crs()
    todos["area_copa_m2"] = todos.to_crs(crs_metrico).geometry.area
    return todos, pyproj.CRS.from_user_input(crs_metrico)


# ============================================================
# TABELAS (só pandas: não precisa de geopandas)
# ============================================================
def montar_tabelas(base: pd.DataFrame) -> dict:
    """
    base: uma linha por árvore e ano, com det_id, ano, altura_m, area_copa_m2 (e observacao, se houver).
    Devolve as tabelas de árvores (por ano), variação de copa, totais por ano, CSVs e avisos.
    """
    base = base.sort_values(["ano", "det_id"]).reset_index(drop=True)
    if "observacao" not in base:
        base["observacao"] = ""
    avisos = []
    anos = sorted(int(a) for a in base["ano"].unique())
    a0, a1 = anos[0], anos[-1]

    # --- altura: cada ano usa a altura do próprio arquivo ---
    # Se faltar em algum ano, usa a mais recente da mesma árvore (e avisa).
    mais_recente = base.groupby("det_id")["altura_m"].last()    # último valor preenchido (anos crescentes)
    faltou = base["altura_m"].isna() & base["det_id"].map(mais_recente).notna()
    if faltou.any():
        anos_afetados = ", ".join(map(str, sorted(base.loc[faltou, "ano"].unique())))
        avisos.append(f"Altura ausente em {int(faltou.sum())} registros (árvore/ano; anos {anos_afetados}). "
                      "Foi usada a altura mais recente da mesma árvore. "
                      "Para evitar isso, preencha a altura em todos os arquivos.")
        base.loc[faltou, "altura_m"] = base.loc[faltou, "det_id"].map(mais_recente)
    altura = base.groupby("det_id")["altura_m"].last()          # altura de referência (ano mais recente)
    sem_altura = sorted(altura[altura.isna()].index)
    if sem_altura:
        avisos.append("Árvores sem altura (a biomassa delas não foi calculada): "
                      + ", ".join(map(str, sem_altura)) + ".")

    # --- diâmetro equivalente da copa e biomassa (Jucker et al., 2017, Eq. 7) ---
    base["cd_m"] = 2 * np.sqrt(base["area_copa_m2"] / np.pi)
    base["biomassa_kg"] = agb_jucker(base["altura_m"], base["cd_m"])
    biomassa_ok = bool(base["biomassa_kg"].notna().any())
    if not biomassa_ok:
        avisos.append("Nenhuma árvore tem altura (coluna 'altura' em metros), então a biomassa não foi calculada.")

    # --- variação de copa: ΔCA = CA_final − CA_inicial ; V(%) = ΔCA / CA_inicial × 100 ---
    larga = base.pivot(index="det_id", columns="ano", values="area_copa_m2")
    larga.columns = [f"ca_{a}" for a in larga.columns]
    variacao = larga.copy()
    variacao.insert(0, "altura_m", altura)
    variacao["dCA_m2"] = np.nan
    variacao["V_pct"] = np.nan
    variacao["base_pequena"] = False
    if len(anos) >= 2:
        ca0, ca1 = larga[f"ca_{a0}"], larga[f"ca_{a1}"]
        variacao["dCA_m2"] = ca1 - ca0
        variacao["V_pct"] = (ca1 - ca0) / ca0.where(ca0 > 0) * 100
        variacao["base_pequena"] = ca0 < LIMITE_BASE_M2
        pequenas = sorted(variacao.index[variacao["base_pequena"]])
        if pequenas:
            avisos.append(f"Copa menor que {LIMITE_BASE_M2:g} m² em {a0} (variação indeterminada): "
                          + ", ".join(map(str, pequenas)) + ".")
        ausentes = sorted(variacao.index[ca0.isna() | ca1.isna()])
        if ausentes:
            avisos.append(f"Árvores ausentes no primeiro ({a0}) ou no último ({a1}) ano: "
                          + ", ".join(map(str, ausentes)) + ". A variação delas ficou indeterminada.")
    variacao["tendencia"] = [
        classificar_tendencia(v, b)
        for v, b in zip(variacao["V_pct"], variacao[f"ca_{a0}"])
    ]
    variacao["observacao"] = base.groupby("det_id")["observacao"].agg(
        lambda s: next((x for x in s if x), ""))
    variacao = variacao.reset_index()

    # --- árvores por ano (uma linha por árvore e ano) ---
    extras = variacao[["det_id", "dCA_m2", "V_pct", "base_pequena", "tendencia", "observacao"]]
    arvores = base.drop(columns="observacao").merge(extras, on="det_id", how="left")
    arvores = arvores.sort_values(["ano", "det_id"]).reset_index(drop=True)

    # --- totais por ano ---
    totais = base.groupby("ano").agg(
        n=("det_id", "nunique"),
        area=("area_copa_m2", "sum"),
        bio=("biomassa_kg", lambda s: s.sum(min_count=1)),
    ).reset_index()

    resultado = {"anos": anos, "arvores": arvores, "variacao": variacao, "totais": totais,
                 "biomassa_ok": biomassa_ok, "avisos": avisos}
    resultado["csv_variacao"] = variacao_para_csv(resultado)
    resultado["csv_biomassa"] = biomassa_para_csv(resultado)
    return resultado


def _pares_de_anos(anos):
    """Primeiro→último (indicador principal) e depois cada ano com o seguinte."""
    pares = list(zip(anos[:-1], anos[1:]))
    if len(anos) > 2:
        pares.insert(0, (anos[0], anos[-1]))
    return pares


def variacao_para_csv(r: dict) -> pd.DataFrame:
    """Mesmo formato do variacao_copa.csv do notebook (colunas ca_ANO, dCA_A_B_m2, V_A_B_pct...)."""
    anos, v = r["anos"], r["variacao"]
    h = r["arvores"].pivot(index="det_id", columns="ano", values="altura_m")
    h.columns = [f"altura_{a}_m" for a in h.columns]
    df = v[["det_id"]].merge(h, left_on="det_id", right_index=True, how="left")
    for a in anos:
        df[f"ca_{a}"] = v[f"ca_{a}"].to_numpy()
    for y0, y1 in _pares_de_anos(anos):
        d = df[f"ca_{y1}"] - df[f"ca_{y0}"]
        df[f"dCA_{y0}_{y1}_m2"] = d
        df[f"V_{y0}_{y1}_pct"] = d / df[f"ca_{y0}"].where(df[f"ca_{y0}"] > 0) * 100
    if len(anos) >= 2:
        df["base_pequena"] = v["base_pequena"]
    df["tendencia"] = v["tendencia"]
    df["observacao"] = v["observacao"]
    return df


def biomassa_para_csv(r: dict) -> pd.DataFrame:
    """Mesmo formato do biomassa_3anos.csv do notebook (area_copa_ANO_m2, cd_ANO_m, agb_ANO_kg...)."""
    anos, arv = r["anos"], r["arvores"]
    df = r["variacao"][["det_id"]].copy()
    for ano in anos:
        parte = arv.loc[arv["ano"] == ano, ["det_id", "altura_m", "area_copa_m2", "cd_m", "biomassa_kg"]].rename(columns={
            "altura_m": f"altura_{ano}_m", "area_copa_m2": f"area_copa_{ano}_m2",
            "cd_m": f"cd_{ano}_m", "biomassa_kg": f"agb_{ano}_kg"})
        df = df.merge(parte, on="det_id", how="left")
    if len(anos) >= 2:
        a0, a1 = anos[0], anos[-1]
        df[f"dAGB_{a0}_{a1}_kg"] = df[f"agb_{a1}_kg"] - df[f"agb_{a0}_kg"]
        df[f"V_AGB_{a0}_{a1}_pct"] = df[f"dAGB_{a0}_{a1}_kg"] / df[f"agb_{a0}_kg"].where(df[f"agb_{a0}_kg"] > 0) * 100
    return df


# ============================================================
# INDICADORES AMBIENTAIS (CSV opcional, formato do Earth Engine)
# ============================================================
def carregar_ambiente(conteudo: bytes, nome: str = "CSV ambiental") -> pd.DataFrame:
    try:
        amb = pd.read_csv(io.BytesIO(conteudo))
    except Exception as erro:
        raise ErroArquivo(f"**{nome}**: não consegui ler o CSV ({erro}).") from erro
    amb = amb.drop(columns=[".geo", "system:index"], errors="ignore")
    if "Ano" not in amb.columns:
        raise ErroArquivo(f"**{nome}**: o CSV precisa ter uma coluna chamada **Ano**.")
    if not any(c in amb.columns for c in INDICADORES):
        raise ErroArquivo(f"**{nome}**: não encontrei nenhuma destas colunas: " + ", ".join(INDICADORES) + ".")
    amb["Ano"] = amb["Ano"].astype(str).str.extract(r"(\d{4})")[0]
    amb = amb.dropna(subset=["Ano"])
    amb["Ano"] = amb["Ano"].astype(int)
    if amb["Ano"].duplicated().any():
        raise ErroArquivo(f"**{nome}**: há mais de uma linha para o mesmo ano. Use uma linha por ano.")
    return amb.sort_values("Ano").reset_index(drop=True)


# ============================================================
# TUDO DE UMA VEZ
# ============================================================
def processar(arquivos, ambiente_csv: bytes | None = None) -> dict:
    """
    arquivos: lista de (nome, conteudo_em_bytes, ano).
    Devolve um dicionário com tudo que o dashboard precisa.
    """
    if not arquivos:
        raise ErroArquivo("Envie pelo menos 1 arquivo .gpkg.")
    if len(arquivos) > MAX_ARQUIVOS:
        raise ErroArquivo(f"O limite é de {MAX_ARQUIVOS} arquivos por análise.")
    anos = [ano for _, _, ano in arquivos]
    if len(set(anos)) < len(anos):
        raise ErroArquivo("Dois arquivos estão com o mesmo ano. Cada arquivo precisa de um ano diferente.")

    lidos = [ler_gpkg(conteudo, nome, ano) for nome, conteudo, ano in arquivos]
    todos, crs_metrico = juntar_e_medir([gdf for gdf, _ in lidos])
    tabelas = montar_tabelas(pd.DataFrame(todos.drop(columns="geometry")))
    tabelas["avisos"] = [a for _, avs in lidos for a in avs] + tabelas["avisos"]

    # GeoJSON para o mapa: geometria + todas as colunas calculadas
    geo = todos[["det_id", "ano", "geometry"]].merge(tabelas["arvores"], on=["det_id", "ano"])
    for col in ("altura_m", "area_copa_m2", "cd_m", "biomassa_kg", "dCA_m2", "V_pct"):
        geo[col] = geo[col].round(2)
    gj = json.loads(geo.to_json())

    minx, miny, maxx, maxy = todos.total_bounds
    return {**tabelas, "gj": gj, "centro": ((miny + maxy) / 2, (minx + maxx) / 2),
            "crs_area": crs_metrico.name,
            "amb": carregar_ambiente(ambiente_csv) if ambiente_csv else None}
