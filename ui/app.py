"""The local web page: questions for the agent, earnings signals and their validation. It
calls the API over HTTP and does not import the package."""

import streamlit as st

st.navigation(
    [
        st.Page("question_page.py", title="Ask a question", icon=":material/query_stats:"),
        st.Page(
            "signals_page.py",
            title="Earnings signals",
            icon=":material/campaign:",
            url_path="signals",
        ),
        st.Page(
            "validation_page.py",
            title="Validation",
            icon=":material/fact_check:",
            url_path="validation",
        ),
    ]
).run()
