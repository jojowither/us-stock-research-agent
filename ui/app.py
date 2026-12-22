"""The local web page: asks the API one question at a time and shows its Answer."""

import os

import httpx
import streamlit as st

API_URL = os.environ.get("STOCK_API_URL", "http://127.0.0.1:8000")
# An Answer takes several model and tool calls, so it can take a minute or more.
ANSWER_TIMEOUT = float(os.environ.get("STOCK_API_TIMEOUT", "180"))

EXAMPLES = [
    "What was Apple's revenue in its latest fiscal year?",
    "What does NVIDIA say about supply chain risks?",
    "微軟最近一個財年的營收是多少？",
]


class AskFailed(Exception):
    """The API gave no Answer; the message says why in one line."""


def ask(question: str) -> tuple[str, list[str]]:
    """The Answer's text and its sources. Raises AskFailed."""
    try:
        response = httpx.post(
            f"{API_URL}/ask",
            json={"question": question},
            timeout=httpx.Timeout(ANSWER_TIMEOUT, connect=5),
        )
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        raise AskFailed(f"The API at {API_URL} cannot be reached. Is it running?") from error
    except httpx.TimeoutException as error:
        raise AskFailed(f"The API gave no answer within {ANSWER_TIMEOUT:g} seconds.") from error
    except httpx.TransportError as error:
        raise AskFailed("The connection to the API was lost.") from error
    if response.status_code == 422:
        raise AskFailed("The API refused the question: it is empty or too long.")
    try:
        body = response.json()
        if response.is_success:
            return body["answer"]["text"], body["sources"]
        detail = body["detail"]
    except (ValueError, KeyError, TypeError) as error:
        raise AskFailed(
            f"The API answered HTTP {response.status_code} with a body this page cannot read."
        ) from error
    raise AskFailed(detail)


def plain(text: str) -> str:
    """Streamlit's Markdown reads text between two dollar signs as a formula."""
    return text.replace("$", "\\$")


st.set_page_config(page_title="US Stock Research Agent", page_icon=":material/query_stats:")
st.title("US Stock Research Agent")
st.caption("Answers from SEC filings and prices, with the sources behind every number.")

example = st.pills("Examples", EXAMPLES)
with st.form("ask", border=False):
    question = st.text_input("Question", value=example or "", max_chars=1000)
    asked = st.form_submit_button("Ask", type="primary")

if asked and question.strip():
    try:
        with st.spinner("Looking up filings and prices…"):
            text, sources = ask(question)
    except AskFailed as failure:
        st.error(plain(str(failure)))
    else:
        st.markdown(plain(text))
        if sources:
            st.subheader("Sources")
            st.markdown("\n".join(f"- {plain(source)}" for source in sources))
elif asked:
    st.warning("Type a question first.")
