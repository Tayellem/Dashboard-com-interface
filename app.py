import json
import re

import folium
import pandas as pd
import plotly.express as px
import streamlit as st
from branca.colormap import LinearColormap
from folium.plugins import Fullscreen, MiniMap
from streamlit_folium import st_folium

import pipeline

st.set_page_config(page_title="Árvores urbanas | TCC", page_icon="🌳", layout="wide")

# ============================================================
# TEXTOS EXPLICATIVOS (edite aqui: um bloco por aba)
# ============================================================
LOREM = (
    "Lorem ipsum dolor sit amet, consectetur adipiscing elit. Sed do eiusmod tempor "
    "incididunt ut labore et dolore magna aliqua.\n\n"
    "Ut enim ad minim veniam, quis nostrud exercitation ullamco laboris nisi ut aliquip "
    "ex ea commodo consequat.\n\n"
    "- Duis aute irure dolor in reprehenderit in voluptate velit.\n"
    "- Excepteur sint occaecat cupidatat non proident.\n"
    "- Sunt in culpa qui officia deserunt mollit anim id est laborum."
)
TEXTOS = {k: LOREM for k in ["geral", "mapa", "arvores", "ambiente", "associacao", "sobre"]}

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
# RESULTADO DA ANÁLISE (fica guardado depois de clicar em "Processar análise")
# ============================================================
R = st.session_state.get("resultado")
res = None
if R:
    arv, var, tot, amb = R["arvores"], R["variacao"], R["totais"], R["amb"]
    anos = R["anos"]
    a0, a1 = anos[0], anos[-1]
    multi = len(anos) >= 2           # com 2+ anos dá para medir variação
    bio_ok = R["biomassa_ok"]
    ids = sorted(int(i) for i in arv["det_id"].unique())
    if amb is not None:
        res = tot.merge(amb, left_on="ano", right_on="Ano").sort_values("ano").reset_index(drop=True)
    subtitulo = f"Imagens de {', '.join(map(str, anos))} · os resultados descrevem associações, não causas"
else:
    subtitulo = ("Envie suas segmentações (.gpkg) na aba 📤 Enviar arquivos · "
                 "os resultados descrevem associações, não causas")

st.markdown(
    f'<div class="banner"><h1>🌳 Árvores urbanas: copa, biomassa e ambiente</h1><p>{subtitulo}</p></div>',
    unsafe_allow_html=True,
)


# ============================================================
# FUNÇÕES AUXILIARES
# ============================================================
def estilizar(fig):
    fig.update_layout(plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                      margin=dict(l=10, r=10, t=50, b=10), legend_title_text="")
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
    s = df.loc[df["ano"] == ano_, coluna]
    return s.iloc[0] if len(s) else float("nan")


def delta_pct(df, coluna):
    """Variação (%) do primeiro para o último ano, já em texto para o st.metric."""
    if not multi:
        return None
    v0, v1 = valor_no_ano(df, coluna, a0), valor_no_ano(df, coluna, a1)
    if pd.isna(v0) or pd.isna(v1) or v0 == 0:
        return None
    return f"{(v1 - v0) / v0 * 100:+.1f}% vs {a0}"


def ano_do_nome(nome, padrao):
    """Tenta adivinhar o ano pelo nome do arquivo (ex.: 2024_1.gpkg -> 2024)."""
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
# ABA: ENVIAR ARQUIVOS (upload + instruções)
# ============================================================
def aba_upload():
    st.subheader("Use o sistema com os seus próprios dados")
    st.warning(
        "**Formato aceito: apenas arquivos .gpkg** (GeoPackage), com no máximo "
        f"**{pipeline.MAX_ARQUIVOS} arquivos** por análise. Não envie imagens (GeoTIFF, JPG, PNG): "
        "as imagens devem ser tratadas antes no QGIS."
    )

    with st.expander("📋 Como preparar os arquivos (leia antes de enviar)", expanded=not R):
        st.markdown(
            """
1. **Georreferencie** as imagens no QGIS.
2. **Segmente as árvores** (copas) em cada imagem e corrija o resultado, se necessário.
3. **Exporte um arquivo .gpkg por ano** (uma imagem = um arquivo), só com polígonos.
4. A coluna **ID** deve ter números inteiros, com a **mesma numeração para a mesma árvore** em todos os anos.
5. Para calcular a **biomassa**, preencha a coluna **altura** (em metros) **em todos os arquivos**, com a altura
   de cada árvore naquele ano. Se faltar em algum ano, o sistema usa a altura mais recente da mesma árvore e avisa.
6. Opcional: uma coluna **observacao** com ressalvas por árvore (ex.: "possível poda").
7. Envie os arquivos abaixo e **confirme o ano** de cada um.

**Indicadores ambientais (opcional):** um CSV com uma linha por ano e a coluna **Ano**, mais pelo menos uma
destas: `EVI_Medio`, `NDVI_Medio`, `Precipitacao_mm`, `Temperatura_C` (e, se tiver, `N_cenas_S2`).
Sem ele, as abas Ambiente e Associação ficam desativadas.
            """
        )

    arquivos = st.file_uploader("Envie os arquivos .gpkg", type=["gpkg"], accept_multiple_files=True)

    pronto = False
    lista = []
    if len(arquivos) > pipeline.MAX_ARQUIVOS:
        st.error(f"Você enviou {len(arquivos)} arquivos. O limite é {pipeline.MAX_ARQUIVOS}. Remova alguns e tente de novo.")
    elif arquivos:
        st.markdown("**Confirme o ano de cada arquivo:**")
        for i, arq in enumerate(arquivos):
            ano_arq = st.number_input(f"Ano do arquivo {arq.name}", min_value=1900, max_value=2100,
                                      value=ano_do_nome(arq.name, 2024 + i), step=1,
                                      key=f"ano_{arq.name}_{arq.size}")
            lista.append((arq.name, arq.getvalue(), int(ano_arq)))
        if len({a for _, _, a in lista}) < len(lista):
            st.error("Dois arquivos estão com o mesmo ano. Cada arquivo precisa de um ano diferente.")
        else:
            pronto = True

    csv_amb = st.file_uploader("Opcional: CSV de indicadores ambientais", type=["csv"], key="csv_amb")

    if pronto and st.button("Processar análise", type="primary"):
        terminou = False
        try:
            with st.spinner("Processando as segmentações..."):
                st.session_state["resultado"] = pipeline.processar(
                    lista, csv_amb.getvalue() if csv_amb else None)
            terminou = True
        except pipeline.ErroArquivo as erro:
            st.error(str(erro))
        except Exception as erro:  # qualquer outro problema inesperado
            st.error(f"Erro inesperado ao processar: {erro}")
        if terminou:
            st.rerun()   # recarrega a página para as outras abas já mostrarem o resultado

    if R:
        st.divider()
        st.success(f"Análise pronta: {len(ids)} árvores, anos {', '.join(map(str, anos))}. "
                   "Veja os resultados nas outras abas.")
        st.caption(f"Áreas de copa calculadas em: {R['crs_area']}.")
        for aviso in R["avisos"]:
            st.warning(aviso)

        st.markdown("**📥 Resultados para baixar**")
        c = st.columns(3)
        c[0].download_button("variacao_copa.csv", R["csv_variacao"].to_csv(index=False).encode("utf-8"),
                             "variacao_copa.csv", "text/csv")
        if bio_ok:
            c[1].download_button("biomassa.csv", R["csv_biomassa"].to_csv(index=False).encode("utf-8"),
                                 "biomassa.csv", "text/csv")
        c[2].download_button("arvores.geojson", json.dumps(R["gj"]).encode("utf-8"),
                             "arvores.geojson", "application/geo+json")


# ============================================================
# ABA: VISÃO GERAL
# ============================================================
def aba_geral():
    explicacao("geral")
    itens = [("Árvores monitoradas", f"{len(ids)}", None, "normal")]
    itens.append((f"Área de copa {a1}", f"{valor_no_ano(tot, 'area', a1):,.1f} m²", delta_pct(tot, "area"), "normal"))
    if bio_ok:
        itens.append((f"Biomassa {a1}", f"{valor_no_ano(tot, 'bio', a1):,.0f} kg", delta_pct(tot, "bio"), "normal"))
    if res is not None:
        for col, rotulo, formato, cor in (("Temperatura_C", "Temp. superfície", "{:.1f} °C", "inverse"),
                                          ("Precipitacao_mm", "Precipitação", "{:,.0f} mm", "normal")):
            if col in res and pd.notna(valor_no_ano(res, col, a1)):
                itens.append((f"{rotulo} {a1}", formato.format(valor_no_ano(res, col, a1)),
                              delta_pct(res, col), cor))
    for coluna, (rotulo, valor, delta, cor) in zip(st.columns(len(itens)), itens):
        coluna.metric(rotulo, valor, delta, delta_color=cor)

    graficos = [estilizar(px.bar(tot, x="ano", y="area", text_auto=".1f", title="Área total de copa (m²)",
                                 color_discrete_sequence=[PALETA[0]]))]
    if bio_ok:
        graficos.append(estilizar(px.bar(tot, x="ano", y="bio", text_auto=".0f", title="Biomassa total (kg)",
                                         color_discrete_sequence=[PALETA[1]])))
    for coluna, fig in zip(st.columns(len(graficos)), graficos):
        coluna.plotly_chart(fig, use_container_width=True)
    if bio_ok:
        st.caption("Biomassa: Jucker et al. (2017), Eq. 7, calculada com a altura informada em cada arquivo.")


# ============================================================
# ABA: MAPA
# ============================================================
def construir_mapa():
    sel = {"type": "FeatureCollection",
           "features": [f for f in R["gj"]["features"] if f["properties"]["ano"] == ano]}

    cmap = None
    if modo == "biomassa":
        valores = arv["biomassa_kg"].dropna()
        vmin, vmax = float(valores.min()), float(valores.max())
        cmap = LinearColormap(["#E8F5E9", "#43A047", "#1B5E20"], vmin=vmin,
                              vmax=vmax if vmax > vmin else vmin + 1, caption="Biomassa (kg)")

    def estilo(f):
        p = f["properties"]
        if modo == "tendência":
            cor = COR_T.get(p["tendencia"], "#999")
        elif modo == "biomassa":
            cor = cmap(p["biomassa_kg"]) if pd.notna(p.get("biomassa_kg")) else COR_T["indeterminada"]
        else:
            cor = PALETA[0]
        s = p["det_id"] == destaque
        return {"fillColor": cor, "color": "#FFFFFF" if s else "#1B2A22",
                "weight": 4 if s else 1.2, "fillOpacity": 0.82}

    m = folium.Map(location=list(R["centro"]), zoom_start=18, tiles=None, max_zoom=21)
    folium.TileLayer(tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                     attr="Esri World Imagery", name="Satélite", max_native_zoom=19, max_zoom=21).add_to(m)
    folium.TileLayer("CartoDB positron", name="Mapa claro", show=False).add_to(m)
    folium.TileLayer("OpenStreetMap", name="Ruas", show=False).add_to(m)

    if sobrepor and ano != a0:
        ref = {"type": "FeatureCollection",
               "features": [f for f in R["gj"]["features"] if f["properties"]["ano"] == a0]}
        folium.GeoJson(ref, name=f"Contorno {a0}",
                       style_function=lambda f: {"fill": False, "color": "#FFFFFF", "weight": 1.5, "dashArray": "4"}).add_to(m)

    campos = ["det_id", "ano", "altura_m", "area_copa_m2"]
    nomes = ["Árvore", "Ano", "Altura (m)", "Copa (m²)"]
    if bio_ok:
        campos.append("biomassa_kg")
        nomes.append("Biomassa (kg)")
    if multi:
        campos += ["dCA_m2", "V_pct", "tendencia"]
        nomes += [f"ΔCA {a0}→{a1} (m²)", f"V% {a0}→{a1}", "Tendência"]
    campos.append("observacao")
    nomes.append("Observação")

    resumo = ["det_id", "area_copa_m2"] + (["biomassa_kg"] if bio_ok else [])
    resumo_nomes = ["Árvore", "Copa (m²)"] + (["Biomassa (kg)"] if bio_ok else [])
    camada = folium.GeoJson(sel, name=f"Copas {ano}", style_function=estilo,
                            tooltip=folium.GeoJsonTooltip(fields=resumo, aliases=resumo_nomes),
                            popup=folium.GeoJsonPopup(fields=campos, aliases=nomes, max_width=280))
    camada.add_to(m)
    m.fit_bounds(camada.get_bounds())

    if modo == "biomassa":
        cmap.add_to(m)
    elif modo == "tendência":
        itens = "".join(f'<div><span style="background:{c};display:inline-block;width:12px;height:12px;margin-right:6px"></span>{n}</div>'
                        for n, c in COR_T.items())
        m.get_root().html.add_child(folium.Element(
            f'<div style="position:fixed;bottom:24px;left:24px;z-index:9999;background:#fff;padding:8px 12px;'
            f'border-radius:8px;font:12px sans-serif;box-shadow:0 1px 6px rgba(0,0,0,.3)">'
            f'<b>Tendência ({a0}→{a1})</b>{itens}</div>'))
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
        itens = [(f"Árvore {destaque}", d["tendencia"] if multi else "—", None),
                 ("Altura", fmt(d["altura_m"], "{:.1f}", " m"), None)]
        if multi:
            itens.append((f"ΔCA {a0}→{a1}", fmt(d["dCA_m2"], "{:+.1f}", " m²"),
                          None if pd.isna(d["V_pct"]) else f"{d['V_pct']:+.1f}%"))
        if bio_ok:
            itens.append((f"Biomassa {a1}", fmt(d["biomassa_kg"], "{:.1f}", " kg"), None))
        for coluna, (rotulo, valor, delta) in zip(st.columns(len(itens)), itens):
            coluna.metric(rotulo, valor, delta)
        st.plotly_chart(estilizar(px.line(r, x="ano", y="area_copa_m2", markers=True,
                                          title=f"Copa da árvore {destaque} (m²)",
                                          color_discrete_sequence=[PALETA[0]])), use_container_width=True)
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
        fig = px.bar(a_fim.assign(arvore=a_fim.det_id.astype(str)), x="arvore", y="dCA_m2", color="tendencia",
                     color_discrete_map=COR_T, title=f"Variação da copa por árvore, {a0}→{a1} (m²)",
                     labels={"arvore": "Árvore", "dCA_m2": "ΔCA (m²)"})
        a.plotly_chart(estilizar(fig), use_container_width=True)
        cont = a_fim.tendencia.value_counts().reset_index()
        b.plotly_chart(px.pie(cont, names="tendencia", values="count", hole=0.55, color="tendencia",
                              color_discrete_map=COR_T, title="Tendências"), use_container_width=True)
        esc = st.multiselect("Árvores na linha do tempo", ids, default=ids[:6])
        lin = arv[arv.det_id.isin(esc)].assign(arvore=lambda d: d.det_id.astype(str))
        st.plotly_chart(estilizar(px.line(lin, x="ano", y="area_copa_m2", color="arvore", markers=True,
                                          title="Área de copa por ano (m²)", color_discrete_sequence=PALETA)),
                        use_container_width=True)
    else:
        st.info("Envie pelo menos 2 arquivos (anos diferentes) para ver a variação da copa.")

    cols_ca = [f"ca_{a}" for a in anos]
    colunas = ["det_id", "altura_m", *cols_ca] + (["dCA_m2", "V_pct", "tendencia"] if multi else []) + ["observacao"]
    tab = var[colunas].copy()
    if bio_ok:
        tab = tab.merge(a_fim[["det_id", "biomassa_kg"]], on="det_id", how="left")
    tab = tab.rename(columns={
        "det_id": "Árvore", "altura_m": f"Altura {a1} (m)", **{f"ca_{a}": f"Copa {a} (m²)" for a in anos},
        "dCA_m2": "ΔCA (m²)", "V_pct": "V%", "tendencia": "Tendência",
        "biomassa_kg": f"Biomassa {a1} (kg)", "observacao": "Observação"})
    st.dataframe(tab.round(1), use_container_width=True, hide_index=True)
    st.download_button("Baixar tabela (CSV)", tab.to_csv(index=False).encode("utf-8"), "arvores.csv", "text/csv")


# ============================================================
# ABA: AMBIENTE (precisa do CSV opcional)
# ============================================================
def aba_ambiente():
    explicacao("ambiente")
    if amb is None:
        st.info("Opcional: envie um CSV de indicadores ambientais na aba **📤 Enviar arquivos** para ver esta seção.")
        return
    graficos = []
    indices = [c for c in ("EVI_Medio", "NDVI_Medio") if c in amb]
    if indices:
        ind = amb.melt(id_vars="Ano", value_vars=indices, var_name="Índice", value_name="valor")
        graficos.append(px.bar(ind, x="Ano", y="valor", color="Índice", barmode="group", text_auto=".3f",
                               title="EVI e NDVI médios", color_discrete_sequence=PALETA))
    if "Precipitacao_mm" in amb:
        graficos.append(px.bar(amb, x="Ano", y="Precipitacao_mm", text_auto=".0f", title="Precipitação acumulada (mm)",
                               color_discrete_sequence=[PALETA[1]]))
    if "Temperatura_C" in amb:
        graficos.append(px.line(amb, x="Ano", y="Temperatura_C", markers=True, title="Temperatura de superfície (°C)",
                                color_discrete_sequence=[PALETA[4]]))
    if "N_cenas_S2" in amb:
        graficos.append(px.bar(amb, x="Ano", y="N_cenas_S2", text_auto=True, title="Cenas Sentinel-2 usadas",
                               color_discrete_sequence=[PALETA[5]]))
    colunas = st.columns(2)
    for i, fig in enumerate(graficos):
        colunas[i % 2].plotly_chart(estilizar(fig), use_container_width=True)
    st.caption("Médias do entorno informado no CSV (não das árvores). A temperatura é de superfície, não do ar.")


# ============================================================
# ABA: ASSOCIAÇÃO (precisa do CSV opcional, com 2+ anos em comum)
# ============================================================
def aba_associacao():
    explicacao("associacao")
    if res is None or len(res) < 2:
        st.info("Para ver esta seção, envie o CSV ambiental na aba **📤 Enviar arquivos**, "
                "com pelo menos 2 anos em comum com os arquivos .gpkg.")
        return
    rotulos = {"area": "Área de copa", **({"bio": "Biomassa"} if bio_ok else {}),
               "EVI_Medio": "EVI", "NDVI_Medio": "NDVI", "Precipitacao_mm": "Precipitação",
               "Temperatura_C": "Temp. superfície"}
    cols = {k: v for k, v in rotulos.items() if k in res and pd.notna(res[k].iloc[0]) and res[k].iloc[0] != 0}

    idx = res[["ano", *cols]].copy()
    for k in cols:
        idx[k] = idx[k] / idx[k].iloc[0] * 100
    longo = idx.melt(id_vars="ano", var_name="variavel", value_name="índice")
    longo["variavel"] = longo["variavel"].map(cols)
    st.plotly_chart(estilizar(px.line(longo, x="ano", y="índice", color="variavel", markers=True,
                                      title=f"Todas as variáveis na mesma escala ({res['ano'].iloc[0]} = 100)",
                                      color_discrete_sequence=PALETA)), use_container_width=True)

    anos_res = [int(a) for a in res["ano"]]
    pares = list(zip(anos_res[:-1], anos_res[1:]))
    if len(anos_res) > 2:
        pares.append((anos_res[0], anos_res[-1]))

    def seta(k, y0, y1):
        v0, v1 = valor_no_ano(res, k, y0), valor_no_ano(res, k, y1)
        if pd.isna(v0) or pd.isna(v1) or v0 == 0:
            return "—"
        return f"{'▲' if v1 > v0 else '▼'} {(v1 / v0 - 1) * 100:+.1f}%"

    sentido = pd.DataFrame({"Variável": list(cols.values()),
                            **{f"{y0}→{y1}": [seta(k, y0, y1) for k in cols] for y0, y1 in pares}})
    st.dataframe(sentido, use_container_width=True, hide_index=True)
    st.warning(f"Há apenas {len(res)} pontos no tempo e um único valor ambiental para todas as árvores: o painel "
               "mostra se as variáveis se movem juntas, sem teste estatístico e sem relação de causa.")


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
    st.markdown("**Fontes:** imagens de satélite segmentadas por IA no QGIS · Sentinel-2 SR (NDVI/EVI) · "
                "CHIRPS (precipitação) · MODIS MOD11A1 (temperatura de superfície) · Jucker et al. (2017).")
