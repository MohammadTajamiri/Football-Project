"""Football match-stat engine: the app.

Run from the Modeling folder:   streamlit run app/app.py
Sections (sidebar) -> tabs (top of each section). The tabs' code is in app/views, one script per tab:
add a tab by writing a script there and listing it in its section file (app/sections).
"""
import streamlit as st

st.set_page_config(page_title="Football engine", page_icon="⚽", layout="wide")
nav = st.navigation([
    st.Page("sections/prediction.py", title="Prediction", icon=":material/query_stats:", default=True),
    st.Page("sections/teams.py", title="Teams", icon=":material/groups:"),
    st.Page("sections/players.py", title="Players", icon=":material/person:"),
])
nav.run()
