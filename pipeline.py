"""
pipeline.py: análise das segmentações (.gpkg) restrita à zona de Manaus (EPSG:31980).
Exige altura preenchida em todos os arquivos sem substituição automática e gera
o retângulo de entorno de ~1,1 km centralizado nas árvores.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

MAX_ARQUIVOS = 5
CRS_GEOGRAFICO = "EPSG:4326"
CRS_METRICO_FIXO = "EPSG:31980"

MANAUS_BOUNDS = (-60.35, -3.25, -59.75, -2.80)

LIMITE_BASE_M2 = 5.0
TOLERANCIA_PCT = 10.0


def agb_jucker(h, cd):
    return 0.016 * ((h * cd) ** 2.013) * np.exp(0.204 ** 2 / 2)


def classificar_tendencia(v_pct, base_m2):
    if pd.isna(v_pct) or pd.isna(base_m2) or base_m2 < LIMITE_BASE_M2:
        return "indeterminada"
    if v_pct > TOLERANCIA_PCT:
        return "aumento"
    if v_pct < -TOLERANCIA_PCT:
        return "redução"
    return "estável"


class ErroArquivo(Exception):
    """Problema nos arquivos enviados."""


COLUNAS_ID = ("id", "det_id")
COLUNAS_ALTURA = ("altura", "altura_m", "h", "height")
COLUNAS_OBS = ("observacao", "observação", "obs")


def _achar_coluna(colunas, candidatas):
    mapa = {str(c).lower(): c for c in colunas}
    for nome in candidatas:
        if nome in mapa:
            return mapa[nome]
    return None


def _validar_zona_manaus(gdf, nome: str):
    minx, miny, maxx, maxy = gdf.total_bounds
    b_minx, b_miny, b_maxx, b_maxy = MANAUS_BOUNDS
    if not (
        b_minx <= minx <= b_maxx
        and b_minx <= maxx <= b_maxx
        and b_miny <= miny <= b_maxy
        and b_miny <= maxy <= b_maxy
    ):
        raise ErroArquivo(
            f"**{nome}**: as coordenadas geográficas estão fora da zona de Manaus-AM. "
            "Verifique se o georreferenciamento no QGIS foi feito em SIRGAS 2000 / UTM 20S (EPSG:31980)."
        )


def ler_gpkg(conteudo: bytes, nome: str, ano: int):
    import geopandas as gpd

    with tempfile.TemporaryDirectory() as pasta:
        caminho = Path(pasta) / "entrada.gpkg"
        caminho.write_bytes(conteudo)
        try:
            gdf = gpd.read_file(caminho)
        except Exception as erro:
            raise ErroArquivo(f"**{nome}**: não consegui abrir como GeoPackage ({erro}).") from erro

    if gdf.crs is None:
        raise ErroArquivo(
            f"**{nome}**: a camada está sem sistema de coordenadas (CRS). "
            "No QGIS, defina o CRS (ex.: EPSG:31980) e exporte de novo."
        )

    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].copy()
    if gdf.empty:
        raise ErroArquivo(f"**{nome}**: o arquivo não tem nenhuma copa (polígono).")
    if not gdf.geom_type.isin(["Polygon", "MultiPolygon"]).all():
        raise ErroArquivo(f"**{nome}**: a camada deve ter apenas polígonos (as copas das árvores).")

    col_id = _achar_coluna(gdf.columns, COLUNAS_ID)
    if col_id is None:
        raise ErroArquivo(
            f"**{nome}**: não encontrei a coluna **ID**. Crie essa coluna no QGIS "
            "com a numeração das árvores e exporte de novo."
        )
    ids = pd.to_numeric(gdf[col_id], errors="coerce")
    if ids.isna().any() or (ids % 1 != 0).any():
        raise ErroArquivo(f"**{nome}**: a coluna ID deve ter números inteiros em todas as linhas.")
    gdf["det_id"] = ids.astype(int)
    repetidos = sorted(gdf.loc[gdf["det_id"].duplicated(), "det_id"].unique())

    col_h = _achar_coluna(gdf.columns, COLUNAS_ALTURA)
    if col_h is None:
        raise ErroArquivo(
            f"**{nome}**: não encontrei a coluna **altura** (ou `altura_m`). "
            "Preencha a altura (em metros) em todos os arquivos para calcular a biomassa."
        )
    alturas = pd.to_numeric(gdf[col_h], errors="coerce")
    if alturas.isna().any() or (alturas <= 0).any():
        ids_invalidos = sorted(gdf.loc[alturas.isna() | (alturas <= 0), "det_id"].unique())
        raise ErroArquivo(
            f"**{nome}**: há árvores sem altura preenchida ou com valor menor/igual a zero "
            f"(IDs: {', '.join(map(str, ids_invalidos))}). Preencha a altura em todos os arquivos e envie novamente."
        )
    gdf["altura_m"] = alturas.astype(float)

    col_o = _achar_coluna(gdf.columns, COLUNAS_OBS)
    gdf["observacao"] = gdf[col_o].fillna("").astype(str) if col_o else ""
    gdf["ano"] = int(ano)

    gdf["geometry"] = gdf.geometry.make_valid()
    gdf = gdf[["det_id", "ano", "altura_m", "observacao", "geometry"]]

    avisos = []
    if repetidos:
        gdf = gdf.dissolve(
            by="det_id",
            as_index=False,
            aggfunc={"ano": "first", "altura_m": "mean", "observacao": "first"},
        )
        avisos.append(f"{nome}: IDs repetidos ({', '.join(map(str, repetidos))}) foram unidos em uma única copa.")

    gdf = gdf.to_crs(CRS_GEOGRAFICO)
    _validar_zona_manaus(gdf, nome)

    return gdf[["det_id", "ano", "altura_m", "observacao", "geometry"]], avisos


def juntar_e_medir(gdfs):
    import geopandas as gpd
    import pyproj

    todos = gpd.GeoDataFrame(pd.concat(gdfs, ignore_index=True), geometry="geometry", crs=CRS_GEOGRAFICO)
    todos["area_copa_m2"] = todos.to_crs(CRS_METRICO_FIXO).geometry.area
    return todos, pyproj.CRS.from_user_input(CRS_METRICO_FIXO)


def gerar_retangulo_entorno(gdf_4326, lado_minimo_m: float = 1100.0) -> dict:
    import geopandas as gpd
    from shapely.geometry import box

    gdf_metrico = gdf_4326.to_crs(CRS_METRICO_FIXO)
    minx, miny, maxx, maxy = gdf_metrico.total_bounds

    cx = (minx + maxx) / 2.0
    cy = (miny + maxy) / 2.0

    largura_atual = maxx - minx
    altura_atual = maxy - miny

    meia_largura = max(largura_atual / 2.0 + 150.0, lado_minimo_m / 2.0)
    meia_altura = max(altura_atual / 2.0 + 150.0, lado_minimo_m / 2.0)

    retangulo_metrico = box(cx - meia_largura, cy - meia_altura, cx + meia_largura, cy + meia_altura)
    gdf_retangulo = gpd.GeoDataFrame(geometry=[retangulo_metrico], crs=CRS_METRICO_FIXO).to_crs(CRS_GEOGRAFICO)
    return json.loads(gdf_retangulo.to_json())


def montar_tabelas(base: pd.DataFrame) -> dict:
    base = base.sort_values(["ano", "det_id"]).reset_index(drop=True)
    if "observacao" not in base:
        base["observacao"] = ""
    avisos = []
    anos = sorted(int(a) for a in base["ano"].unique())
    a0, a1 = anos[0], anos[-1]

    altura_ref = base.groupby("det_id")["altura_m"].last()

    base["cd_m"] = 2 * np.sqrt(base["area_copa_m2"] / np.pi)
    base["biomassa_kg"] = agb_jucker(base["altura_m"], base["cd_m"])
    biomassa_ok = bool(base["biomassa_kg"].notna().any())

    larga = base.pivot(index="det_id", columns="ano", values="area_copa_m2")
    larga.columns = [f"ca_{a}" for a in larga.columns]
    variacao = larga.copy()
    variacao.insert(0, "altura_m", altura_ref)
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
            avisos.append(
                f"Copa menor que {LIMITE_BASE_M2:g} m² em {a0} (variação indeterminada): "
                + ", ".join(map(str, pequenas))
                + "."
            )
        ausentes = sorted(variacao.index[ca0.isna() | ca1.isna()])
        if ausentes:
            avisos.append(
                f"Árvores ausentes no primeiro ({a0}) ou no último ({a1}) ano: "
                + ", ".join(map(str, ausentes))
                + ". A variação delas ficou indeterminada."
            )

    variacao["tendencia"] = [
        classificar_tendencia(v, b)
        for v, b in zip(variacao["V_pct"], variacao[f"ca_{a0}"])
    ]
    variacao["observacao"] = base.groupby("det_id")["observacao"].agg(
        lambda s: next((x for x in s if x), "")
    )
    variacao = variacao.reset_index()

    extras = variacao[["det_id", "dCA_m2", "V_pct", "base_pequena", "tendencia", "observacao"]]
    arvores = base.drop(columns="observacao").merge(extras, on="det_id", how="left")
    arvores = arvores.sort_values(["ano", "det_id"]).reset_index(drop=True)

    totais = base.groupby("ano").agg(
        n=("det_id", "nunique"),
        area=("area_copa_m2", "sum"),
        bio=("biomassa_kg", lambda s: s.sum(min_count=1)),
    ).reset_index()

    resultado = {
        "anos": anos,
        "arvores": arvores,
        "variacao": variacao,
        "totais": totais,
        "biomassa_ok": biomassa_ok,
        "avisos": avisos,
    }
    resultado["csv_variacao"] = variacao_para_csv(resultado)
    resultado["csv_biomassa"] = biomassa_para_csv(resultado)
    return resultado


def _pares_de_anos(anos):
    pares = list(zip(anos[:-1], anos[1:]))
    if len(anos) > 2:
        pares.insert(0, (anos[0], anos[-1]))
    return pares


def variacao_para_csv(r: dict) -> pd.DataFrame:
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
    anos, arv = r["anos"], r["arvores"]
    df = r["variacao"][["det_id"]].copy()
    for ano in anos:
        parte = arv.loc[arv["ano"] == ano, ["det_id", "altura_m", "area_copa_m2", "cd_m", "biomassa_kg"]].rename(
            columns={
                "altura_m": f"altura_{ano}_m",
                "area_copa_m2": f"area_copa_{ano}_m2",
                "cd_m": f"cd_{ano}_m",
                "biomassa_kg": f"agb_{ano}_kg",
            }
        )
        df = df.merge(parte, on="det_id", how="left")
    if len(anos) >= 2:
        a0, a1 = anos[0], anos[-1]
        df[f"dAGB_{a0}_{a1}_kg"] = df[f"agb_{a1}_kg"] - df[f"agb_{a0}_kg"]
        df[f"V_AGB_{a0}_{a1}_pct"] = df[f"dAGB_{a0}_{a1}_kg"] / df[f"agb_{a0}_kg"].where(df[f"agb_{a0}_kg"] > 0) * 100
    return df


def processar(arquivos, df_ambiente: pd.DataFrame | None = None) -> dict:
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

    geo = todos[["det_id", "ano", "geometry"]].merge(tabelas["arvores"], on=["det_id", "ano"])
    for col in ("altura_m", "area_copa_m2", "cd_m", "biomassa_kg", "dCA_m2", "V_pct"):
        geo[col] = geo[col].round(2)
    gj = json.loads(geo.to_json())

    minx, miny, maxx, maxy = todos.total_bounds
    centro = ((miny + maxy) / 2, (minx + maxx) / 2)
    retangulo_entorno = gerar_retangulo_entorno(todos, lado_minimo_m=1100.0)

    return {
        **tabelas,
        "gj": gj,
        "centro": centro,
        "retangulo_entorno": retangulo_entorno,
        "crs_area": f"{crs_metrico.name} ({CRS_METRICO_FIXO})",
        "amb": df_ambiente,
    }
