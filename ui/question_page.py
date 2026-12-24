"""Asks the API one question at a time and shows its Answer."""

import os

import streamlit as st
from api_client import ApiFailed, body_of, plain, send

# An Answer takes several model and tool calls, so it can take a minute or more.
ANSWER_TIMEOUT = float(os.environ.get("STOCK_API_TIMEOUT", "180"))

EXAMPLES = [
    "What was Apple's revenue in its latest fiscal year?",
    "What does NVIDIA say about supply chain risks?",
    "微軟最近一個財年的營收是多少？",
]


def ask(question: str) -> tuple[str, list[str]]:
    """The Answer's text and its sources. Raises ApiFailed."""
    response = send("POST", "/ask", ANSWER_TIMEOUT, json={"question": question})
    if response.status_code == 422:
        raise ApiFailed("The API refused the question: it is empty or too long.")
    return body_of(response, lambda body: (body["answer"]["text"], body["sources"]))


st.set_page_config(page_title="US Stock Research Agent", page_icon=":material/query_stats:")
st.title("US Stock Research Agent")
st.caption("Answers from SEC filings and prices, with the sources behind every number.")

st.caption("Earnings calls are not covered here. Their warnings have a page of their own:")
st.page_link("signals_page.py", label="Earnings signals", icon=":material/campaign:")

example = st.pills("Examples", EXAMPLES)
with st.form("ask", border=False):
    question = st.text_input("Question", value=example or "", max_chars=1000)
    asked = st.form_submit_button("Ask", type="primary")

if asked and question.strip():
    try:
        with st.spinner("Looking up filings and prices…"):
            text, sources = ask(question)
    except ApiFailed as failure:
        st.error(plain(str(failure)))
    else:
        st.markdown(plain(text))
        if sources:
            st.subheader("Sources")
            st.markdown("\n".join(f"- {plain(source)}" for source in sources))
elif asked:
    st.warning("Type a question first.")
