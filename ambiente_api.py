"""
ambiente_api.py: extração automatizada de indicadores ambientais (Google Earth Engine)
e qualidade do ar (CAMS / Copernicus ADS) para o retângulo de ~1,1 km centrado nas árvores.
Aplica automaticamente o último mês disponível em comum a todos os anos analisados.
"""

from __future__ import annotations

import calendar
import json
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

MES_FINAL_PADRAO = 9  # Setembro como sugestão inicial padrão

NOMES_CURTOS = {
    1: "Jan",
    2: "Fev",
    3: "Mar",
    4: "Abr",
    5: "Mai",
    6: "Jun",
    7: "Jul",
    8: "Ago",
    9: "Set",
    10: "Out",
    11: "Nov",
    12: "Dez",
}


def rotulo_janela(mes_final: int) -> str:
  m = max(1, min(12, int(mes_final)))
  return "Jan" if m == 1 else f"Jan–{NOMES_CURTOS[m]}"


def _intervalo_ano_mes(ano: int, mes_final: int) -> tuple[str, str, list[str]]:
  m = max(1, min(12, int(mes_final)))
  _, ultimo_dia = calendar.monthrange(int(ano), m)
  ini = f"{ano}-01-01"
  fim = f"{ano}-{m:02d}-{ultimo_dia:02d}"
  meses = [f"{i:02d}" for i in range(1, m + 1)]
  return ini, fim, meses


def inicializar_gee() -> bool:
  """Autentica no Google Earth Engine usando Service Account configurada em st.secrets."""
  try:
    import ee

    if "gee_service_account" in st.secrets:
      info = dict(st.secrets["gee_service_account"])
      credentials = ee.ServiceAccountCredentials(
          info["client_email"], key_data=json.dumps(info)
      )
      ee.Initialize(credentials)
      return True
    ee.Initialize()
    return True
  except Exception:
    return False


def _ultimo_mes_disponivel_gee(
    anos: list[int], geom, mes_final_solicitado: int, hoje: date | None = None
) -> int:
  """
    Descobre o último mês (1..mes_final_solicitado) que possui dados disponíveis
    em TODOS os anos enviados, respeitando a data atual.
    """
  import ee

  ref = hoje or date.today()
  teto = min(max(1, int(mes_final_solicitado)), 12)

  ultimo_comum = 1
  for m in range(1, teto + 1):
    disponivel_em_todos = True
    for ano in anos:
      if int(ano) > ref.year:
        disponivel_em_todos = False
        break
      if int(ano) == ref.year and m > ref.month:
        disponivel_em_todos = False
        break

      _, ultimo_dia = calendar.monthrange(int(ano), m)
      m_ini = f"{ano}-{m:02d}-01"
      m_fim = f"{ano}-{m:02d}-{ultimo_dia:02d}"

      modis_n = (
          ee.ImageCollection("MODIS/061/MOD11A1")
          .filterBounds(geom)
          .filterDate(m_ini, m_fim)
          .size()
          .getInfo()
      )
      chirps_n = (
          ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY")
          .filterBounds(geom)
          .filterDate(m_ini, m_fim)
          .size()
          .getInfo()
      )
      if modis_n == 0 or chirps_n == 0:
        disponivel_em_todos = False
        break

    if disponivel_em_todos:
      ultimo_comum = m
    else:
      break

  return ultimo_comum


def extrair_gee_automatico(
    anos: list[int],
    retangulo_geojson: dict,
    mes_final_solicitado: int = MES_FINAL_PADRAO,
    usar_mascara_scl: bool = False,
) -> tuple[pd.DataFrame, int]:
  """
    Extrai NDVI, EVI, Precipitação e LST usando o retângulo de ~1,1 km centrado nas árvores.
    Aplica automaticamente o último mês disponível em comum em todos os anos.
    Retorna (DataFrame, mes_efetivo_aplicado).
    """
  import ee

  anos_ordenados = sorted(int(a) for a in anos)
  coords = retangulo_geojson["features"][0]["geometry"]["coordinates"]
  geom = ee.Geometry.Polygon(coords)

  mes_efetivo = _ultimo_mes_disponivel_gee(
      anos_ordenados, geom, mes_final_solicitado
  )
  janela_str = rotulo_janela(mes_efetivo)

  def add_ndvi(img):
    return img.addBands(img.normalizedDifference(["B8", "B4"]).rename("NDVI"))

  def add_evi(img):
    s = img.select(["B2", "B4", "B8"]).divide(10000)
    evi = s.expression(
        "2.5 * ((NIR - RED) / (NIR + 6 * RED - 7.5 * BLUE + 1))",
        {
            "NIR": s.select("B8"),
            "RED": s.select("B4"),
            "BLUE": s.select("B2"),
        },
    ).rename("EVI")
    return img.addBands(evi)

  def mascara_scl(img):
    scl = img.select("SCL")
    ok = (
        scl.neq(3)
        .And(scl.neq(8))
        .And(scl.neq(9))
        .And(scl.neq(10))
        .And(scl.neq(11))
    )
    return img.updateMask(ok)

  linhas = []
  for ano in anos_ordenados:
    ini, fim, _ = _intervalo_ano_mes(ano, mes_efetivo)

    s2 = (
        ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
        .filterBounds(geom)
        .filterDate(ini, fim)
        .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 20))
    )
    if usar_mascara_scl:
      s2 = s2.map(mascara_scl)

    n_cenas = s2.size().getInfo()
    ndvi_img = s2.map(add_ndvi).select("NDVI").mean()
    evi_img = s2.map(add_evi).select("EVI").mean()

    precip_img = (
        ee.ImageCollection("UCSB-CHG/CHIRPS/DAILY")
        .filterBounds(geom)
        .filterDate(ini, fim)
        .select("precipitation")
        .sum()
    )

    temp_img = (
        ee.ImageCollection("MODIS/061/MOD11A1")
        .filterBounds(geom)
        .filterDate(ini, fim)
        .select("LST_Day_1km")
        .mean()
        .multiply(0.02)
        .subtract(273.15)
        .rename("Temp_C")
    )

    ndvi_val = (
        ndvi_img.reduceRegion(ee.Reducer.mean(), geom, 10, maxPixels=1e9)
        .get("NDVI")
        .getInfo()
    )
    evi_val = (
        evi_img.reduceRegion(ee.Reducer.mean(), geom, 10, maxPixels=1e9)
        .get("EVI")
        .getInfo()
    )
    precip_val = (
        precip_img.reduceRegion(ee.Reducer.mean(), geom, 5500, maxPixels=1e9)
        .get("precipitation")
        .getInfo()
    )
    temp_val = (
        temp_img.reduceRegion(ee.Reducer.mean(), geom, 1000, maxPixels=1e9)
        .get("Temp_C")
        .getInfo()
    )

    linhas.append({
        "Ano": int(ano),
        "Periodo": janela_str,
        "NDVI_Medio": ndvi_val,
        "EVI_Medio": evi_val,
        "Precipitacao_mm": precip_val,
        "Temperatura_C": temp_val,
        "N_cenas_S2": n_cenas,
    })

  return pd.DataFrame(linhas), mes_efetivo


@st.cache_data(show_spinner=False)
def _consultar_cams_cacheado(
    anos_tuple: tuple[int, ...],
    lat: float,
    lon: float,
    mes_final: int,
    ads_url: str,
    ads_key: str,
) -> tuple[pd.DataFrame | None, int | None, str | None]:
  import cdsapi
  import xarray as xr

  client = cdsapi.Client(url=ads_url, key=ads_key, quiet=True)
  anos_ordenados = sorted(int(a) for a in anos_tuple)
  area = [lat + 0.1, lon - 0.1, lat - 0.1, lon + 0.1]
  ultimo_erro: str | None = None

  for m_tentativa in range(int(mes_final), 0, -1):
    datasets_por_ano: dict[int, tuple[float | None, float | None]] = {}
    falhou_algum_ano = False

    with tempfile.TemporaryDirectory() as tmpdir:
      for ano in anos_ordenados:
        _, _, meses_ano = _intervalo_ano_mes(ano, m_tentativa)
        arquivo_nc = Path(tmpdir) / f"cams_{ano}_{m_tentativa}.nc"
        try:
          client.retrieve(
              "cams-global-reanalysis-eac4-monthly",
              {
                  "format": "netcdf",
                  "variable": [
                      "particulate_matter_2.5um",
                      "particulate_matter_10um",
                      "nitrogen_dioxide",
                      "ozone",
                  ],
                  "year": str(ano),
                  "month": meses_ano,
                  "product_type": "monthly_mean",
                  "area": area,
              },
              str(arquivo_nc),
          )
          ds = xr.open_dataset(arquivo_nc)
          try:
            pm25 = (
                float(ds["pm2p5"].mean().values) * 1e9
                if "pm2p5" in ds
                else None
            )
            pm10 = (
                float(ds["pm10"].mean().values) * 1e9
                if "pm10" in ds
                else None
            )
          finally:
            ds.close()

          datasets_por_ano[ano] = (
              round(pm25, 2) if pm25 is not None else None,
              round(pm10, 2) if pm10 is not None else None,
          )
        except Exception as e:
          ultimo_erro = str(e)
          falhou_algum_ano = True
          break

    if not falhou_algum_ano:
      linhas = [
          {
              "Ano": ano,
              "PM25_ugm3": datasets_por_ano[ano][0],
              "PM10_ugm3": datasets_por_ano[ano][1],
          }
          for ano in anos_ordenados
      ]
      return pd.DataFrame(linhas), m_tentativa, None

  return None, None, ultimo_erro


def extrair_cams_automatico(
    anos: list[int],
    centro_latlon: tuple[float, float],
    mes_final: int = MES_FINAL_PADRAO,
) -> tuple[pd.DataFrame | None, int | None, str | None]:
  """
    Busca dados atmosféricos do CAMS (EAC4) usando os mesmos meses (01..mes_final)
    em todos os anos. Se algum ano ainda não tiver o mês final publicado, recua
    para o último mês disponível em comum entre todos os anos.
    """
  if "ads_api" not in st.secrets:
    return None, None, "Seção [ads_api] não configurada em st.secrets."

  ads_cfg = st.secrets["ads_api"]
  url = ads_cfg.get("url", "https://ads.atmosphere.copernicus.eu/api")
  key = ads_cfg.get("key", "")
  if not key:
    return None, None, "Chave ausente em st.secrets['ads_api']['key']."

  try:
    lat, lon = centro_latlon
    anos_tuple = tuple(sorted(int(a) for a in anos))
    return _consultar_cams_cacheado(
        anos_tuple, float(lat), float(lon), int(mes_final), str(url), str(key)
    )
  except Exception as e:
    return None, None, str(e)


def obter_dados_ambientais(
    anos: list[int],
    centro_latlon: tuple[float, float],
    retangulo_geojson: dict,
    mes_final_solicitado: int = MES_FINAL_PADRAO,
) -> tuple[pd.DataFrame | None, list[str], int]:
  """
    Consulta GEE e CAMS até mes_final_solicitado. Se algum mês ainda não estiver
    disponível em algum dos anos, aplica automaticamente o último mês disponível
    em comum a todos os anos e gera um aviso claro.
    """
  avisos: list[str] = []
  df_gee = None
  mes_gee = mes_final_solicitado

  if inicializar_gee():
    try:
      df_gee, mes_gee = extrair_gee_automatico(
          anos, retangulo_geojson, mes_final_solicitado=mes_final_solicitado
      )
      if mes_gee < mes_final_solicitado:
        avisos.append(
            f"O mês final solicitado ({NOMES_CURTOS[mes_final_solicitado]}) ainda"
            " não estava disponível em todos os anos. A janela foi ajustada"
            f" automaticamente para **{rotulo_janela(mes_gee)}** em todos os"
            " anos para manter a comparação justa."
        )
    except Exception as e:
      avisos.append(
          f"Aviso GEE: não foi possível atualizar os dados via API ({e})."
      )
  else:
    avisos.append(
        "API do Google Earth Engine não autenticada em `st.secrets`."
    )

  df_cams, mes_cams, cams_err = extrair_cams_automatico(
      anos, centro_latlon, mes_final=mes_gee
  )
  if df_cams is None:
    detalhe = f" ({cams_err})" if cams_err else ""
    avisos.append(
        "API do CAMS (Copernicus ADS) não configurada ou indisponível para o"
        f" período{detalhe}."
    )
  elif mes_cams is not None and mes_cams < mes_gee:
    mes_gee = mes_cams
    if df_gee is not None and not df_gee.empty:
      df_gee, mes_gee = extrair_gee_automatico(
          anos, retangulo_geojson, mes_final_solicitado=mes_cams
      )
    avisos.append(
        "O CAMS dispunha de dados apenas até"
        f" **{NOMES_CURTOS[mes_cams]}** em todos os anos; a janela comum foi"
        f" alinhada em **{rotulo_janela(mes_cams)}**."
    )

  if df_gee is not None and df_cams is not None:
    df_final = df_gee.merge(df_cams, on="Ano", how="left")
  elif df_gee is not None:
    df_final = df_gee
  elif df_cams is not None:
    df_final = df_cams
  else:
    df_final = None

  return df_final, avisos, mes_gee
