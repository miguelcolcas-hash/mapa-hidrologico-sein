import streamlit as st
import streamlit.components.v1 as components

from mapa import armar_html, firma_datos

st.set_page_config(page_title="Monitoreo hidrológico · Centrales del SEIN", page_icon="💧",
                   layout="wide", initial_sidebar_state="collapsed")
st.markdown(
    "<style>header[data-testid='stHeader']{display:none}"
    ".block-container{padding:0 !important;max-width:100% !important}"
    "footer{display:none}</style>", unsafe_allow_html=True)


@st.cache_data(show_spinner=False)
def html_del_mapa(firma):          # se vuelve a armar solo cuando cambia data/datos.json
    return armar_html()


@st.fragment(run_every=600)        # revisa cada 10 min si hay datos nuevos, sin recargar la página
def mostrar():
    html = html_del_mapa(firma_datos())
    if html is None:
        st.info("Aún no hay datos descargados. En GitHub abra la pestaña **Actions** → "
                "**Actualizar datos SENAMHI** → **Run workflow**, y luego recargue esta página.")
        return
    components.html(html, height=900, scrolling=False)


mostrar()
