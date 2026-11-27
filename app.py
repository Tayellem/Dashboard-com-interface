mes_final_solicitado = st.selectbox(
        "Mês final desejado (janela sempre de Janeiro até este mês, igual para todos os anos)",
        options=list(range(1, 13)),
        index=ambiente_api.MES_FINAL_PADRAO - 1,
        format_func=lambda m: f"Até {ambiente_api.NOMES_CURTOS[m]} ({ambiente_api.rotulo_janela(m)})",
        help="Se o mês escolhido ainda não estiver disponível em algum ano, o sistema recua automaticamente para o último mês disponível em comum e aplica a mesma janela a todos os anos.",
    )

    if pronto and st.button("Processar análise", type="primary"):
        terminou = False
        try:
            with st.spinner("Validando polígonos, calculando biomassa e consultando APIs (GEE e CAMS)..."):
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
