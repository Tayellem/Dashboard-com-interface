import json
import re

import folium
import pandas as pd
import plotly.express as px
import streamlit as st
from branca.colormap import LinearColormap
from folium.plugins import Fullscreen, MiniMap
from streamlit_folium import st_folium

import ambiente_api
import pipeline

st.set_page_config(page_title="Árvores urbanas | TCC", page_icon="🌳", layout="wide")

# ============================================================
# TEXTOS EXPLICATIVOS POR ABA (edite aqui os textos finais do TCC)
# ============================================================
TEXTOS = {
    "geral": (
        "**Resumo dos indicadores consolidados:**\n\n"
        "- **Área de copa (m²):** soma da projeção horizontal das copas segmentadas na zona de Manaus (`EPSG:31980`).\n"
        "- **Biomassa aérea (kg):** estimada pela equação alométrica de Jucker et al. (2017), combinando a altura informada em cada ano e o diâmetro equivalente da copa.\n"
        "- **Variação percentual:** compara o primeiro ano enviado com o ano mais recente."
    ),
    "mapa": (
        "**Como interpretar o mapa interativo:**\n\n"
        "- Utilize o menu lateral para alternar entre os anos, colorir por **tendência de crescimento** ou **biomassa** e sobrepor o contorno do ano inicial.\n"
        "- O retângulo tracejado em vermelho representa a **área de entorno de ~1,1 km** centrada nas árvores, utilizada para extrair os indicadores ambientais e atmosféricos.\n"
        "- Clique sobre qualquer copa para inspecionar ID, altura, área, biomassa e observações de campo."
    ),
    "arvores": (
        "**Análise individual das árvores:**\n\n"
        "- **ΔCA (m²):** diferença absoluta da área de copa entre o primeiro e o último ano.\n"
        "- **V%:** variação relativa. Árvores com copa inicial inferior a 5,0 m² são classificadas como *indeterminadas* para evitar distorções percentuais."
    ),
    "ambiente": (
        "**Indicadores ambientais e qualidade do ar (entorno retangular de ~1,1 km):**\n\n"
        "- **NDVI e EVI (Sentinel-2):** índices de vigor vegetativo no entorno urbano, calculados na mesma janela mensal para todos os anos.\n"
        "- **Precipitação (CHIRPS) e Temperatura de Superfície (MODIS LST):** contexto climático local.\n"
        "- **CAMS / Copernicus via Open-Meteo:** concentrações médias de material particulado (PM2.5 e PM10) na região, extraídas da base CAMS por meio da API do Open-Meteo."
    ),
    "associacao": (
        "**Análise comparativa (escala normalizada, ano inicial = 100):**\n\n"
        "- Este painel permite observar se a variação estrutural das árvores (copa e biomassa) acompanha as oscilações climáticas e atmosféricas no mesmo período.\n"
        "- Por se tratar de uma série temporal curta e uma média espacial única para o entorno, os resultados indicam **associações exploratórias**, não relação de causalidade."
    ),
    "sobre": (
        "**Metodologia e Fontes de Dados:**\n\n"
        "- **Segmentação e Georreferenciamento:** QGIS em SIRGAS 2000 / UTM zone 20S (`EPSG:31980`), restrito ao município de Manaus-AM.\n"
        "- **Equação Alométrica:** Jucker et al. (2017), Eq. 7 para angiospermas.\n"
        "- **Sensoriamento Remoto (Google Earth Engine API):** Sentinel-2 SR Harmonized (NDVI/EVI), CHIRPS Daily (precipitação) e MODIS MOD11A1 (LST).\n"
        "- **Qualidade do Ar (CAMS / Copernicus via Open-Meteo):** dados atmosféricos da base CAMS (Copernicus) extraídos pelo Open-Meteo."
    ),
}

COR_T = {"aumento": "#2E9E5B", "estável": "#8A8F98", "redução": "#F28C28", "indeterminada": "#B8BCC4"}
PALETA = ["#2E9E5B", "#2F80ED", "#F28C28", "#9B51E0", "#E63946", "#00A8A8"]

st.markdown(
    """<style>
.banner{background:linear-gradient(120deg,#2E9E5B,#2F80ED);color:#fff;padding:22px 26px;border-radius:16px;margin-bottom:14px}
.banner h1{margin:0;font-size:1.7rem}.banner p{margin:4px 0 0;opacity:.92}
[data-testid="stMetric"]{background:#fff;border:1px solid #DDE8E0;border-radius:14px;padding:12px 14px;box-shadow:0 2px 8px rgba(0,0,0,.05)}
.stTabs [data-baseweb="tab"]{font-weight:600}
</style>""",
    unsafe_allow_html=True,
)

# ============================================================
# RESULTADO DA ANÁLISE
# ============================================================
R = st.session_state.get("resultado")
res = None

if R:
    arv, var, tot, amb = R["arvores"], R["variacao"], R["totais"], R["amb"]
    anos = R["anos"]
    a0, a1 = anos[0], anos[-1]
    multi = len(anos) >= 2
    bio_ok = R["biomassa_ok"]
    ids = sorted(int(i) for i in arv["det_id"].unique())
    janela_lbl = R.get("janela_label", "Jan–Set")
    if amb is not None and not amb.empty:
        res = tot.merge(amb, left_on="ano", right_on="Ano", how="left").sort_values("ano").reset_index(drop=True)
    subtitulo = (
        f"Manaus-AM (EPSG:31980) · Imagens de {', '.join(map(str, anos))} ({janela_lbl}) · "
        "os resultados descrevem associações, não causas"
    )
else:
    subtitulo = (
        "Manaus-AM (EPSG:31980) · Envie suas segmentações (.gpkg) na aba 📤 Enviar arquivos · "
        "os resultados descrevem associações, não causas"
    )

st.markdown(
    f'<div class="banner"><h1>🌳 Árvores urbanas: copa, biomassa e ambiente</h1><p>{subtitulo}</p></div>',
    unsafe_allow_html=True,
)


# ============================================================
# FUNÇÕES AUXILIARES
# ============================================================
def estilizar(fig):
    fig.update_layout(
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=10, r=10, t=50, b=10),
        legend_title_text="",
    )
    fig.update_xaxes(type="category")
    return fig


def explicacao(chave):
    with st.expander("ℹ️ Como ler esta seção", expanded=True):
        st.markdown(TEXTOS[chave])


def sem_dados():
    st.info("Envie os arquivos .gpkg na aba **📤 Enviar arquivos** e clique em **Processar análise**.")


def fmt(valor, formato="{:.1f}", sufixo=""):
    return "—" if pd.isna(valor) else formato.format(valor) + sufixo


def valor_no_ano(df, coluna, ano_):
    if coluna not in df.columns:
        return float("nan")
    s = df.loc[df["ano"] == ano_, coluna]
    return s.iloc[0] if len(s) else float("nan")


def delta_pct(df, coluna):
    if not multi:
        return None
    v0, v1 = valor_no_ano(df, coluna, a0), valor_no_ano(df, coluna, a1)
    if pd.isna(v0) or pd.isna(v1) or v0 == 0:
        return None
    return f"{(v1 - v0) / v0 * 100:+.1f}% vs {a0}"


def ano_do_nome(nome, padrao):
    m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", nome)
    return int(m.group(1)) if m else padrao


# ============================================================
# BARRA LATERAL
# ============================================================
ano, modo, sobrepor, destaque = None, "cor única", False, None
if R:
    st.sidebar.header("Filtros do mapa")
    ano = st.sidebar.select_slider("Ano", anos, value=a1) if multi else a1
    modos = (["tendência"] if multi else []) + (["biomassa"] if bio_ok else [])
    if len(modos) > 1:
        modo = st.sidebar.radio("Colorir por", modos)
    elif modos:
        modo = modos[0]
    if multi:
        sobrepor = st.sidebar.checkbox(f"Sobrepor contorno de {a0}", value=True)
    escolha = st.sidebar.selectbox("Destacar árvore", ["—"] + ids)
    destaque = None if escolha == "—" else int(escolha)


# ============================================================
# ABA: ENVIAR ARQUIVOS
# ============================================================
def aba_upload():
    st.subheader("Use o sistema com os seus próprios dados (Zona de Manaus)")
    st.warning(
        "**Regras obrigatórias:** apenas arquivos **.gpkg** (GeoPackage), georreferenciados na zona de **Manaus-AM** "
        f"(limite de **{pipeline.MAX_ARQUIVOS} arquivos** por análise). Não envie imagens raster (GeoTIFF, JPG, PNG)."
    )

    with st.expander("📋 Como preparar os arquivos no QGIS (leia antes de enviar)", expanded=not R):
        st.markdown(
            """
1. **Georreferencie** as imagens no QGIS em **SIRGAS 2000 / UTM zone 20S (`EPSG:31980`)**.
2. **Segmente as copas das árvores** em cada imagem e valide os polígonos.
3. **Exporte um arquivo .gpkg por ano** contendo apenas polígonos.
4. A coluna **ID** deve conter números inteiros, mantendo a **mesma numeração para a mesma árvore** em todos os anos.
5. **Altura obrigatória:** preencha a coluna **`altura`** (em metros) para **todas as árvores em todos os arquivos**. Arquivos com alturas ausentes ou zeradas serão recusados.
6. Opcional: coluna **`observacao`** com ressalvas por árvore (ex.: "poda drástica").
7. Ao clicar em **Processar análise**, o sistema gerará um retângulo de entorno de ~1,1 km centrado nas árvores e buscará **automaticamente** os indicadores ambientais (Google Earth Engine) e atmosféricos do **CAMS/Copernicus via Open-Meteo**.
            """
        )

    arquivos = st.file_uploader("Envie os arquivos .gpkg", type=["gpkg"], accept_multiple_files=True)

    pronto = False
    lista = []
    if len(arquivos) > pipeline.MAX_ARQUIVOS:
        st.error(f"Você enviou {len(arquivos)} arquivos. O limite é {pipeline.MAX_ARQUIVOS}.")
    elif arquivos:
        st.markdown("**Confirme o ano de cada arquivo:**")
        for i, arq in enumerate(arquivos):
            ano_arq = st.number_input(
                f"Ano do arquivo {arq.name}",
                min_value=1900,
                max_value=2100,
                value=ano_do_nome(arq.name, 2024 + i),
                step=1,
                key=f"ano_{arq.name}_{arq.size}",
            )
            lista.append((arq.name, arq.getvalue(), int(ano_arq)))
        if len({a for _, _, a in lista}) < len(lista):
            st.error("Dois arquivos estão com o mesmo ano. Cada arquivo precisa de um ano diferente.")
        else:
            pronto = True

    mes_final_solicitado = st.selectbox(
        "Mês final desejado (janela sempre de Janeiro até este mês, igual para todos os anos)",
        options=list(range(1, 13)),
        index=ambiente_api.MES_FINAL_PADRAO - 1,
        format_func=lambda m: f"Até {ambiente_api.NOMES_CURTOS[m]} ({ambiente_api.rotulo_janela(m)})",
        help=(
            "Se o mês escolhido ainda não estiver disponível em algum ano, o sistema recua automaticamente "
            "para o último mês disponível em comum e aplica a mesma janela a todos os anos."
        ),
    )

    if pronto and st.button("Processar análise", type="primary"):
        terminou = False
        try:
            with st.spinner("Validando polígonos, calculando biomassa e consultando APIs (GEE e Open-Meteo/CAMS)..."):
                res_temp = pipeline.processar(lista, df_ambiente=None)
                anos_detectados = res_temp["anos"]
                centro_latlon = res_temp["centro"]

                df_amb, avisos_api, mes_efetivo = ambiente_api.obter_dados_ambientais(
                    anos_detectados,
                    centro_latlon,
                    res_temp["retangulo_entorno"],
                    mes_final_solicitado=mes_final_solicitado,
                )

                res_temp["amb"] = df_amb
                res_temp["mes_final_efetivo"] = mes_efetivo
                res_temp["janela_label"] = ambiente_api.rotulo_janela(mes_efetivo)
                res_temp["avisos"].extend(avisos_api)

                st.session_state["resultado"] = res_temp
            terminou = True
        except pipeline.ErroArquivo as erro:
            st.error(str(erro))
        except Exception as erro:
            st.error(f"Erro inesperado ao processar: {erro}")
        if terminou:
            st.rerun()

    if R:
        st.divider()
        st.success(
            f"Análise concluída: {len(ids)} árvores processadas para os anos {', '.join(map(str, anos))} "
            f"(janela ambiental: {R.get('janela_label', 'Jan–Set')}). Navegue pelas abas acima para explorar os resultados."
        )
        st.caption(f"Sistema de referência métrico aplicado: {R['crs_area']}.")
        for aviso in R["avisos"]:
            st.warning(aviso)

        st.markdown("**📥 Resultados e dados coletados para download**")
        cols_dl = st.columns(4)
        cols_dl[0].download_button(
            "variacao_copa.csv",
            R["csv_variacao"].to_csv(index=False).encode("utf-8"),
            "variacao_copa.csv",
            "text/csv",
        )
        cols_dl[1].download_button(
            "biomassa.csv",
            R["csv_biomassa"].to_csv(index=False).encode("utf-8"),
            "biomassa.csv",
            "text/csv",
        )
        cols_dl[2].download_button(
            "arvores.geojson",
            json.dumps(R["gj"]).encode("utf-8"),
            "arvores.geojson",
            "application/geo+json",
        )
        if R["amb"] is not None and not R["amb"].empty:
            cols_dl[3].download_button(
                "indicadores_gee_cams.csv",
                R["amb"].to_csv(index=False).encode("utf-8"),
                "indicadores_gee_cams.csv",
                "text/csv",
            )


# ============================================================
# ABA: VISÃO GERAL
# ============================================================
def aba_geral():
    explicacao("geral")
    janela = R.get("janela_label", "Jan–Set")
    itens = [("Árvores monitoradas", f"{len(ids)}", None, "normal")]
    itens.append((f"Área de copa {a1}", f"{valor_no_ano(tot, 'area', a1):,.1f} m²", delta_pct(tot, "area"), "normal"))
    if bio_ok:
        itens.append((f"Biomassa {a1}", f"{valor_no_ano(tot, 'bio', a1):,.0f} kg", delta_pct(tot, "bio"), "normal"))
    if res is not None:
        for col, rotulo, formato, cor in (
            ("Temperatura_C", f"Temp. sup. ({janela})", "{:.1f} °C", "inverse"),
            ("Precipitacao_mm", f"Precip. ({janela})", "{:,.0f} mm", "normal"),
            ("PM25_ugm3", f"PM2.5 CAMS/Open-Meteo ({janela})", "{:.1f} µg/m³", "inverse"),
        ):
            val = valor_no_ano(res, col, a1)
            if pd.notna(val):
                itens.append((f"{rotulo} {a1}", formato.format(val), delta_pct(res, col), cor))

    for coluna, (rotulo, valor, delta, cor) in zip(st.columns(len(itens)), itens):
        coluna.metric(rotulo, valor, delta, delta_color=cor)

    graficos = [
        estilizar(
            px.bar(
                tot, x="ano", y="area", text_auto=".1f", title="Área total de copa (m²)", color_discrete_sequence=[PALETA[0]]
            )
        )
    ]
    if bio_ok:
        graficos.append(
            estilizar(
                px.bar(
                    tot, x="ano", y="bio", text_auto=".0f", title="Biomassa total (kg)", color_discrete_sequence=[PALETA[1]]
                )
            )
        )
    for coluna, fig in zip(st.columns(len(graficos)), graficos):
        coluna.plotly_chart(fig, use_container_width=True)
    st.caption("Biomassa: Jucker et al. (2017), Eq. 7, calculada individualmente com a altura informada em cada arquivo.")


# ============================================================
# ABA: MAPA
# ============================================================
def construir_mapa():
    sel = {
        "type": "FeatureCollection",
        "features": [f for f in R["gj"]["features"] if f["properties"]["ano"] == ano],
    }

    cmap = None
    if modo == "biomassa":
        valores = arv["biomassa_kg"].dropna()
        vmin, vmax = float(valores.min()), float(valores.max())
        cmap = LinearColormap(
            ["#E8F5E9", "#43A047", "#1B5E20"],
            vmin=vmin,
            vmax=vmax if vmax > vmin else vmin + 1,
            caption="Biomassa (kg)",
        )

    def estilo(f):
        p = f["properties"]
        if modo == "tendência":
            cor = COR_T.get(p["tendencia"], "#999")
        elif modo == "biomassa":
            cor = cmap(p["biomassa_kg"]) if pd.notna(p.get("biomassa_kg")) else COR_T["indeterminada"]
        else:
            cor = PALETA[0]
        s = p["det_id"] == destaque
        return {
            "fillColor": cor,
            "color": "#FFFFFF" if s else "#1B2A22",
            "weight": 4 if s else 1.2,
            "fillOpacity": 0.82,
        }

    m = folium.Map(location=list(R["centro"]), zoom_start=18, tiles=None, max_zoom=21)
    folium.TileLayer(
        tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        attr="Esri World Imagery",
        name="Satélite",
        max_native_zoom=19,
        max_zoom=21,
    ).add_to(m)
    folium.TileLayer("CartoDB positron", name="Mapa claro", show=False).add_to(m)
    folium.TileLayer("OpenStreetMap", name="Ruas", show=False).add_to(m)

    if R.get("retangulo_entorno"):
        folium.GeoJson(
            R["retangulo_entorno"],
            name="Área de entorno GEE / CAMS (Open-Meteo, retângulo ≈1,1 km)",
            style_function=lambda f: {"fill": False, "color": "#E63946", "weight": 2.5, "dashArray": "8"},
        ).add_to(m)

    if sobrepor and ano != a0:
        ref = {
            "type": "FeatureCollection",
            "features": [f for f in R["gj"]["features"] if f["properties"]["ano"] == a0],
        }
        folium.GeoJson(
            ref,
            name=f"Contorno {a0}",
            style_function=lambda f: {"fill": False, "color": "#FFFFFF", "weight": 1.5, "dashArray": "4"},
        ).add_to(m)

    campos = ["det_id", "ano", "altura_m", "area_copa_m2", "biomassa_kg"]
    nomes = ["Árvore", "Ano", "Altura (m)", "Copa (m²)", "Biomassa (kg)"]
    if multi:
        campos += ["dCA_m2", "V_pct", "tendencia"]
        nomes += [f"ΔCA {a0}→{a1} (m²)", f"V% {a0}→{a1}", "Tendência"]
    campos.append("observacao")
    nomes.append("Observação")

    resumo = ["det_id", "area_copa_m2", "biomassa_kg"]
    resumo_nomes = ["Árvore", "Copa (m²)", "Biomassa (kg)"]
    camada = folium.GeoJson(
        sel,
        name=f"Copas {ano}",
        style_function=estilo,
        tooltip=folium.GeoJsonTooltip(fields=resumo, aliases=resumo_nomes),
        popup=folium.GeoJsonPopup(fields=campos, aliases=nomes, max_width=280),
    )
    camada.add_to(m)
    m.fit_bounds(camada.get_bounds())

    if modo == "biomassa":
        cmap.add_to(m)
    elif modo == "tendência":
        itens = "".join(
            f'<div><span style="background:{c};display:inline-block;width:12px;height:12px;margin-right:6px"></span>{n}</div>'
            for n, c in COR_T.items()
        )
        m.get_root().html.add_child(
            folium.Element(
                f'<div style="position:fixed;bottom:24px;left:24px;z-index:9999;background:#fff;padding:8px 12px;'
                f'border-radius:8px;font:12px sans-serif;box-shadow:0 1px 6px rgba(0,0,0,.3)">'
                f"<b>Tendência ({a0}→{a1})</b>{itens}</div>"
            )
        )
    Fullscreen().add_to(m)
    MiniMap(toggle_display=True).add_to(m)
    folium.LayerControl().add_to(m)
    return m


def aba_mapa():
    explicacao("mapa")
    st_folium(construir_mapa(), height=580, use_container_width=True, returned_objects=[])
    if destaque is not None:
        r = arv[arv.det_id == destaque].sort_values("ano")
        d = r.iloc[-1]
        itens = [
            (f"Árvore {destaque}", d["tendencia"] if multi else "—", None),
            (f"Altura ({a1})", fmt(d["altura_m"], "{:.1f}", " m"), None),
        ]
        if multi:
            itens.append(
                (
                    f"ΔCA {a0}→{a1}",
                    fmt(d["dCA_m2"], "{:+.1f}", " m²"),
                    None if pd.isna(d["V_pct"]) else f"{d['V_pct']:+.1f}%",
                )
            )
        itens.append((f"Biomassa ({a1})", fmt(d["biomassa_kg"], "{:.1f}", " kg"), None))
        for coluna, (rotulo, valor, delta) in zip(st.columns(len(itens)), itens):
            coluna.metric(rotulo, valor, delta)
        st.plotly_chart(
            estilizar(
                px.line(
                    r,
                    x="ano",
                    y="area_copa_m2",
                    markers=True,
                    title=f"Copa da árvore {destaque} (m²)",
                    color_discrete_sequence=[PALETA[0]],
                )
            ),
            use_container_width=True,
        )
        if d["observacao"]:
            st.warning(d["observacao"])


# ============================================================
# ABA: ÁRVORES
# ============================================================
def aba_arvores():
    explicacao("arvores")
    a_fim = arv[arv["ano"] == a1].sort_values("det_id")
    if multi:
        a, b = st.columns([3, 2])
        fig = px.bar(
            a_fim.assign(arvore=a_fim.det_id.astype(str)),
            x="arvore",
            y="dCA_m2",
            color="tendencia",
            color_discrete_map=COR_T,
            title=f"Variação da copa por árvore, {a0}→{a1} (m²)",
            labels={"arvore": "Árvore", "dCA_m2": "ΔCA (m²)"},
        )
        a.plotly_chart(estilizar(fig), use_container_width=True)
        cont = a_fim.tendencia.value_counts().reset_index()
        b.plotly_chart(
            px.pie(
                cont,
                names="tendencia",
                values="count",
                hole=0.55,
                color="tendencia",
                color_discrete_map=COR_T,
                title="Tendências",
            ),
            use_container_width=True,
        )
        esc = st.multiselect("Árvores na linha do tempo", ids, default=ids[:6])
        lin = arv[arv.det_id.isin(esc)].assign(arvore=lambda d: d.det_id.astype(str))
        st.plotly_chart(
            estilizar(
                px.line(
                    lin,
                    x="ano",
                    y="area_copa_m2",
                    color="arvore",
                    markers=True,
                    title="Área de copa por ano (m²)",
                    color_discrete_sequence=PALETA,
                )
            ),
            use_container_width=True,
        )
    else:
        st.info("Envie pelo menos 2 arquivos (anos diferentes) para ver a variação da copa.")

    cols_ca = [f"ca_{a}" for a in anos]
    colunas = ["det_id", "altura_m", *cols_ca] + (["dCA_m2", "V_pct", "tendencia"] if multi else []) + ["observacao"]
    tab = var[colunas].copy()
    tab = tab.merge(a_fim[["det_id", "biomassa_kg"]], on="det_id", how="left")
    tab = tab.rename(
        columns={
            "det_id": "Árvore",
            "altura_m": f"Altura {a1} (m)",
            **{f"ca_{a}": f"Copa {a} (m²)" for a in anos},
            "dCA_m2": "ΔCA (m²)",
            "V_pct": "V%",
            "tendencia": "Tendência",
            "biomassa_kg": f"Biomassa {a1} (kg)",
            "observacao": "Observação",
        }
    )
    st.dataframe(tab.round(1), use_container_width=True, hide_index=True)
    st.download_button("Baixar tabela (CSV)", tab.to_csv(index=False).encode("utf-8"), "arvores.csv", "text/csv")


# ============================================================
# ABA: AMBIENTE (GEE + CAMS via Open-Meteo Automático)
# ============================================================
def aba_ambiente():
    explicacao("ambiente")
    if amb is None or amb.empty:
        st.warning(
            "Não foi possível obter os dados ambientais automaticamente. "
            "Verifique as credenciais do GEE e a conexão com o Open-Meteo (CAMS/Copernicus)."
        )
        return

    janela = R.get("janela_label", "Jan–Set")
    graficos = []
    indices = [c for c in ("EVI_Medio", "NDVI_Medio") if c in amb and amb[c].notna().any()]
    if indices:
        ind = amb.melt(id_vars="Ano", value_vars=indices, var_name="Índice", value_name="valor")
        graficos.append(
            px.bar(
                ind,
                x="Ano",
                y="valor",
                color="Índice",
                barmode="group",
                text_auto=".3f",
                title=f"EVI e NDVI médios (Sentinel-2, {janela})",
                color_discrete_sequence=PALETA,
            )
        )
    if "Precipitacao_mm" in amb and amb["Precipitacao_mm"].notna().any():
        graficos.append(
            px.bar(
                amb,
                x="Ano",
                y="Precipitacao_mm",
                text_auto=".0f",
                title=f"Precipitação acumulada (CHIRPS, mm, {janela})",
                color_discrete_sequence=[PALETA[1]],
            )
        )
    if "Temperatura_C" in amb and amb["Temperatura_C"].notna().any():
        graficos.append(
            px.line(
                amb,
                x="Ano",
                y="Temperatura_C",
                markers=True,
                title=f"Temperatura de superfície diurna (MODIS LST, °C, {janela})",
                color_discrete_sequence=[PALETA[4]],
            )
        )

    poluentes = [c for c in ("PM25_ugm3", "PM10_ugm3") if c in amb and amb[c].notna().any()]
    if poluentes:
        pol = amb.melt(id_vars="Ano", value_vars=poluentes, var_name="Poluente", value_name="valor")
        graficos.append(
            px.bar(
                pol,
                x="Ano",
                y="valor",
                color="Poluente",
                barmode="group",
                text_auto=".1f",
                title=f"Qualidade do Ar - CAMS / Copernicus via Open-Meteo (µg/m³, {janela})",
                color_discrete_sequence=[PALETA[2], PALETA[3]],
            )
        )

    colunas = st.columns(2)
    for i, fig in enumerate(graficos):
        colunas[i % 2].plotly_chart(estilizar(fig), use_container_width=True)

    st.caption(
        f"Médias do entorno retangular de ≈1,1 km centrado nas árvores (recorte {janela} igual em todos os anos; "
        "dados CAMS/Copernicus extraídos via Open-Meteo)."
    )
    st.subheader("Tabela consolidada (Earth Engine + CAMS via Open-Meteo)")
    st.dataframe(amb.round(3), use_container_width=True, hide_index=True)
    st.download_button(
        "Baixar dados ambientais e atmosféricos (CSV)",
        amb.to_csv(index=False).encode("utf-8"),
        "indicadores_gee_cams.csv",
        "text/csv",
    )


# ============================================================
# ABA: ASSOCIAÇÃO
# ============================================================
def aba_associacao():
    explicacao("associacao")
    if res is None or len(res) < 2:
        st.info("Necessário pelo menos 2 anos processados com dados ambientais disponíveis.")
        return

    rotulos = {
        "area": "Área de copa",
        "bio": "Biomassa",
        "EVI_Medio": "EVI",
        "NDVI_Medio": "NDVI",
        "Precipitacao_mm": "Precipitação",
        "Temperatura_C": "Temp. superfície",
        "PM25_ugm3": "PM2.5 (CAMS / Open-Meteo)",
        "PM10_ugm3": "PM10 (CAMS / Open-Meteo)",
    }
    cols = {k: v for k, v in rotulos.items() if k in res and pd.notna(res[k].iloc[0]) and res[k].iloc[0] != 0}

    idx = res[["ano", *cols]].copy()
    for k in cols:
        idx[k] = idx[k] / idx[k].iloc[0] * 100
    longo = idx.melt(id_vars="ano", var_name="variavel", value_name="índice")
    longo["variavel"] = longo["variavel"].map(cols)
    st.plotly_chart(
        estilizar(
            px.line(
                longo,
                x="ano",
                y="índice",
                color="variavel",
                markers=True,
                title=f"Todas as variáveis na mesma escala ({res['ano'].iloc[0]} = 100)",
                color_discrete_sequence=PALETA,
            )
        ),
        use_container_width=True,
    )

    anos_res = [int(a) for a in res["ano"]]
    pares = list(zip(anos_res[:-1], anos_res[1:]))
    if len(anos_res) > 2:
        pares.append((anos_res[0], anos_res[-1]))

    def seta(k, y0, y1):
        v0, v1 = valor_no_ano(res, k, y0), valor_no_ano(res, k, y1)
        if pd.isna(v0) or pd.isna(v1) or v0 == 0:
            return "—"
        return f"{'▲' if v1 > v0 else '▼'} {(v1 / v0 - 1) * 100:+.1f}%"

    sentido = pd.DataFrame(
        {"Variável": list(cols.values()), **{f"{y0}→{y1}": [seta(k, y0, y1) for k in cols] for y0, y1 in pares}}
    )
    st.dataframe(sentido, use_container_width=True, hide_index=True)

    st.subheader("Qualidade do ar e correlação")
    if any(c in res.columns and res[c].notna().any() for c in ("PM25_ugm3", "PM10_ugm3")):
        st.info(
            "Os dados de material particulado do CAMS (Copernicus) extraídos pelo Open-Meteo foram integrados à série acima. "
            "Com séries temporais mais longas (5+ anos), é possível habilitar a regressão linear multivariada nesta seção."
        )
    else:
        st.info(
            "Espaço reservado para os indicadores atmosféricos do CAMS (Copernicus via Open-Meteo) "
            "e análise de regressão linear."
        )


# ============================================================
# ABAS
# ============================================================
t_up, t1, t2, t3, t4, t5, t6 = st.tabs(
    ["📤 Enviar arquivos", "🏠 Visão geral", "🗺️ Mapa", "🌿 Árvores", "🌍 Ambiente", "🔗 Associação", "📖 Sobre"]
)

with t_up:
    aba_upload()
with t1:
    if R:
        aba_geral()
    else:
        sem_dados()
with t2:
    if R:
        aba_mapa()
    else:
        sem_dados()
with t3:
    if R:
        aba_arvores()
    else:
        sem_dados()
with t4:
    if R:
        aba_ambiente()
    else:
        sem_dados()
with t5:
    if R:
        aba_associacao()
    else:
        sem_dados()
with t6:
    explicacao("sobre")
