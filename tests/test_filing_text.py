import json
import re

import httpx
import pytest
from conftest import AAPL_TEN_K_URL, SNAPSHOT
from pydantic_ai.embeddings.test import TestEmbeddingModel
from pydantic_ai.exceptions import ModelHTTPError

from stock_agent import db, ingestion
from stock_agent.evaluation import read_snapshot
from stock_agent.facts import FinancialMetric
from stock_agent.filings import SUBMISSIONS_URL, latest_ten_k
from stock_agent.passages import (
    EMBED_CONCURRENCY,
    EMBEDDING_DIMENSIONS,
    DocumentEmbedder,
    PassageText,
)


def test_ingesting_a_company_stores_the_passages_of_its_latest_10k_risk_factors(
    ingest, empty_database, capsys
):
    assert ingest("AAPL") == 0

    out = capsys.readouterr().out
    assert "AAPL: stored " in out
    assert "Passages of Item 1A from the 10-K filed 2026-11-03" in out
    with db.connect(empty_database) as conn:
        passages = db.find_passages(conn, "AAPL")
        assert db.find_facts(conn, FinancialMetric.REVENUE, "AAPL")
    assert len(passages) > 10
    first, last = passages[0], passages[-1]
    # Item 1A's own opening, not the table of contents or the forward-looking statements.
    assert first.text.startswith("The following summarizes factors")
    assert all("Item 1B" not in passage.text for passage in passages)
    # The footer on every page ("Apple Inc. | 2026 Form 10-K | 19") is not Risk Factors text.
    assert all("Form 10-K |" not in passage.text for passage in passages)
    assert {p.section for p in passages} == {"1A"}
    assert {p.filing.filed_on.isoformat() for p in passages} == {"2026-11-03"}
    assert {p.accession_number for p in passages} == {"0000320193-26-000026"}
    assert last.position == len(passages) - 1


# Each Company's Item 1A as its 10-K prints it: the opening of its first paragraph and the
# end of its last, read in the 10-K itself. Their layouts differ: MSFT repeats "Item 1A" on
# every page and heads the next page "Item 1B, 1C"; JPM heads it "Parts I and II"; WMT
# writes "ITEM 1B.UNRESOLVED" with no space.
RISK_FACTORS_BOUNDS = [
    ("MSFT", 789019, "Our operations and financial results are subject to various risks",
     "to establish new relationships with worker representatives."),
    ("NVDA", 1045810, "The following risk factors should be considered in addition to",
     "and to cause us to take other corporate actions they desire."),
    ("TSLA", 1318605, "You should carefully consider the risks described below",
     "that some investors are willing to pay for our common stock."),
    ("WMT", 104169, "The risks described below could, in ways we may or may not be able",
     "associate morale or customer or shareholder support."),
    ("JPM", 19617, "The following discussion sets forth the material risk factors",
     "a negative impact on JPMorganChase’s business and operations."),
]  # fmt: skip


@pytest.mark.parametrize(
    ("ticker", "cik", "opening", "ending"), RISK_FACTORS_BOUNDS, ids=lambda v: str(v)[:8]
)
def test_each_companys_item_1a_is_cut_at_its_own_bounds(
    ingest, empty_database, sec_responses, ticker, cik, opening, ending
):
    serve_snapshot_filing(sec_responses, cik)

    assert ingest(ticker) == 0

    with db.connect(empty_database) as conn:
        passages = db.find_passages(conn, ticker)
    assert passages[0].text.startswith(opening)
    assert passages[-1].text.endswith(ending)
    assert not any(re.search(r"item\s*1b", p.text, re.IGNORECASE) for p in passages)


def serve_snapshot_filing(sec_responses: dict[str, bytes], cik: int) -> None:
    """Serve the Company's Financial Facts, submissions listing and latest 10-K from the
    evaluation snapshot."""
    facts_url = ingestion.COMPANY_FACTS_URL.format(cik=cik)
    sec_responses[facts_url] = read(facts_url)
    listing_url = SUBMISSIONS_URL.format(cik=cik)
    listing = read(listing_url)
    ten_k = latest_ten_k(cik, json.loads(listing))
    assert ten_k is not None
    sec_responses[listing_url] = listing
    sec_responses[ten_k.url] = read(ten_k.url)


def read(url: str) -> bytes:
    content = read_snapshot(SNAPSHOT, url)
    assert content is not None, url
    return content


def test_passages_are_embedded_a_few_requests_at_a_time_each_with_its_own_vector(
    ingest, empty_database, embedding_model
):
    assert ingest("AAPL") == 0

    assert embedding_model.most_in_flight == EMBED_CONCURRENCY
    with db.connect(empty_database) as conn:
        passages = db.find_passages(conn, "AAPL")
        keys = {
            p.text: PassageText(p.section, p.position, p.text).embedding_key("test")
            for p in passages
        }
        stored = db.stored_embeddings(conn, list(keys.values()))
    assert all(
        stored[key] == pytest.approx(embedding_model.vector(text)) for text, key in keys.items()
    )


def test_re_ingesting_an_unchanged_10k_makes_no_embedding_request(ingest, embedding_model, capsys):
    assert ingest("AAPL") == 0
    first_run = len(embedding_model.embedded)

    assert ingest("AAPL") == 0

    assert first_run > 10
    assert len(embedding_model.embedded) == first_run
    assert "(0 newly embedded)" in capsys.readouterr().out


def test_a_newer_10k_replaces_the_passages_and_embeds_only_changed_text(
    ingest, empty_database, embedding_model, sec_responses, capsys
):
    assert ingest("AAPL") == 0
    first_run = len(embedding_model.embedded)
    listing = json.loads(sec_responses[SUBMISSIONS_URL.format(cik=320193)])
    recent = listing["filings"]["recent"]
    for column, value in [
        ("accessionNumber", "0000320193-27-000001"),
        ("form", "10-K"),
        ("primaryDocument", "aapl-20270925.htm"),
        ("filingDate", "2027-10-30"),
        ("reportDate", "2027-09-25"),
    ]:
        recent[column].insert(0, value)
    sec_responses[SUBMISSIONS_URL.format(cik=320193)] = json.dumps(listing).encode()
    # Next year's 10-K: the same Risk Factors except their opening sentence.
    newer = sec_responses[AAPL_TEN_K_URL].replace(
        b"The following summarizes factors", b"The following describes factors"
    )
    sec_responses[
        "https://www.sec.gov/Archives/edgar/data/320193/000032019327000001/aapl-20270925.htm"
    ] = newer

    assert ingest("AAPL") == 0

    with db.connect(empty_database) as conn:
        passages = db.find_passages(conn, "AAPL")
    assert {p.accession_number for p in passages} == {"0000320193-27-000001"}
    assert passages[0].text.startswith("The following describes factors")
    assert len(embedding_model.embedded) == first_run + 1
    assert "from the 10-K filed 2027-10-30 (1 newly embedded)" in capsys.readouterr().out


def test_a_failed_embedding_request_keeps_the_previous_passages_and_stores_the_facts(
    ingest, empty_database, embedding_model, sec_responses, capsys
):
    assert ingest("AAPL") == 0
    with db.connect(empty_database) as conn:
        before = db.find_passages(conn, "AAPL")
    sec_responses[AAPL_TEN_K_URL] = sec_responses[AAPL_TEN_K_URL].replace(
        b"The following summarizes factors", b"The following describes factors"
    )
    embedding_model.failure = ModelHTTPError(
        503, "gemini-embedding-2", {"error": {"message": "The model is overloaded."}}
    )
    capsys.readouterr()

    exit_code = ingest("AAPL")

    err = capsys.readouterr().err
    assert exit_code == 1
    assert err.strip() == (
        "stock-ingest: AAPL: Passages not updated: embedding failed: the model request "
        "failed (HTTP 503: The model is overloaded.). Try again later."
    )
    with db.connect(empty_database) as conn:
        assert db.find_passages(conn, "AAPL") == before
        assert db.find_facts(conn, FinancialMetric.REVENUE, "AAPL")


SHORT_ITEM_1A = (
    b"<html><body><div>Item 1A. Risk Factors</div><div>See our website.</div>"
    b"<div>Item 1B. Unresolved Staff Comments</div><div>None.</div></body></html>"
)


@pytest.mark.parametrize(
    ("break_10k", "reason"),
    [
        (lambda html: html.replace(b"Item 1A", b"Item 9Z"),
         "its 10-K has no Item 1A Risk Factors heading"),
        (lambda html: SHORT_ITEM_1A,
         "its 10-K's Item 1A is only 3 words, too short to be the Risk Factors"),
    ],
    ids=["no Item 1A", "Item 1A too short"],
)  # fmt: skip
def test_an_item_1a_that_cannot_be_cut_keeps_the_previous_passages_and_the_other_companies(
    ingest, empty_database, sec_responses, capsys, break_10k, reason
):
    assert ingest("AAPL") == 0
    with db.connect(empty_database) as conn:
        before = db.find_passages(conn, "AAPL")
    sec_responses[AAPL_TEN_K_URL] = break_10k(sec_responses[AAPL_TEN_K_URL])
    capsys.readouterr()

    exit_code = ingest("AAPL", "WMT")

    out, err = capsys.readouterr()
    assert exit_code == 1
    assert err.strip() == f"stock-ingest: AAPL: Passages not updated: {reason}"
    assert "AAPL: stored 36 Financial Facts" in out
    assert "WMT: stored " in out and "Passages of Item 1A" in out
    with db.connect(empty_database) as conn:
        assert db.find_passages(conn, "AAPL") == before
        assert db.find_facts(conn, FinancialMetric.REVENUE, "AAPL")
        assert db.find_passages(conn, "WMT")


def test_missing_model_credentials_fail_before_any_request(empty_database, monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "stock-agent tests tests@example.com")
    requested: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(500)

    exit_code = ingestion.main(["AAPL"], transport=httpx.MockTransport(record), request_gap=0)

    err = capsys.readouterr().err
    assert exit_code == 2
    assert "stock-ingest: GOOGLE_API_KEY is not set" in err
    assert "Traceback" not in err
    assert requested == []


AAPL_SUBMISSIONS_URL = SUBMISSIONS_URL.format(cik=320193)


def _without_10k(listing: bytes) -> bytes:
    submissions = json.loads(listing)
    recent = submissions["filings"]["recent"]
    recent["form"] = ["10-Q" if form == "10-K" else form for form in recent["form"]]
    return json.dumps(submissions).encode()


def _with_a_short_column(listing: bytes) -> bytes:
    submissions = json.loads(listing)
    submissions["filings"]["recent"]["form"].pop()
    return json.dumps(submissions).encode()


@pytest.mark.parametrize(
    ("url", "serve", "reason"),
    [
        (AAPL_SUBMISSIONS_URL, b"<html>Service unavailable</html>",
         "the SEC answered with something other than JSON"),
        (AAPL_SUBMISSIONS_URL, _with_a_short_column,
         "the SEC's list of its Filings has an entry Ingestion cannot read"),
        (AAPL_SUBMISSIONS_URL, _without_10k, "the SEC lists no 10-K for it"),
        (AAPL_TEN_K_URL, None, "the SEC answered 404 Not Found"),
    ],
    ids=["listing not JSON", "listing unreadable", "no 10-K", "10-K not found"],
)  # fmt: skip
def test_a_10k_the_sec_cannot_give_keeps_the_previous_passages_and_the_other_companies(
    ingest, empty_database, sec_responses, capsys, url, serve, reason
):
    assert ingest("AAPL") == 0
    with db.connect(empty_database) as conn:
        before = db.find_passages(conn, "AAPL")
    if serve is None:
        del sec_responses[url]
    else:
        sec_responses[url] = serve(sec_responses[url]) if callable(serve) else serve
    capsys.readouterr()

    exit_code = ingest("AAPL", "WMT")

    out, err = capsys.readouterr()
    assert exit_code == 1
    assert err.strip() == f"stock-ingest: AAPL: Passages not updated: {reason}"
    assert "AAPL: stored 36 Financial Facts" in out
    assert "WMT: stored " in out and "Passages of Item 1A" in out
    with db.connect(empty_database) as conn:
        assert db.find_passages(conn, "AAPL") == before
        assert db.find_passages(conn, "WMT")


def test_a_database_refusing_the_passages_keeps_the_previous_ones_and_the_facts(
    ingest, empty_database, capsys
):
    assert ingest("AAPL") == 0
    with db.connect(empty_database) as conn:
        before = db.find_passages(conn, "AAPL")
        conn.execute(
            "CREATE OR REPLACE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS"
            " $$ BEGIN RAISE EXCEPTION 'passages are read-only'; END $$"
        )
        conn.execute("CREATE TRIGGER refuse BEFORE INSERT ON passages EXECUTE FUNCTION refuse()")
    capsys.readouterr()

    exit_code = ingest("AAPL")

    out, err = capsys.readouterr()
    assert exit_code == 1
    assert err.strip() == (
        "stock-ingest: AAPL: Passages not updated: the database refused its Passages "
        "(passages are read-only)"
    )
    assert "AAPL: stored 36 Financial Facts" in out
    with db.connect(empty_database) as conn:
        assert db.find_passages(conn, "AAPL") == before
        assert db.find_facts(conn, FinancialMetric.REVENUE, "AAPL")


def test_a_database_error_reading_stored_embeddings_is_one_line_and_spares_other_companies(
    ingest, empty_database, capsys
):
    assert ingest("AAPL") == 0
    with db.connect(empty_database) as conn:
        # The embeddings can no longer be looked up by their key.
        conn.execute("ALTER TABLE passages RENAME COLUMN embedding_key TO renamed_key")
    capsys.readouterr()

    exit_code = ingest("AAPL", "WMT")

    out, err = capsys.readouterr()
    assert exit_code == 1
    assert "Traceback" not in err
    assert err.splitlines() == [
        f"stock-ingest: {ticker}: Passages not updated: the database could not read the "
        'stored embeddings (column "embedding_key" does not exist)'
        for ticker in ("AAPL", "WMT")
    ]
    # The failed read rolls back only itself: both Companies' Financial Facts are stored.
    assert "WMT: stored " in out
    with db.connect(empty_database) as conn:
        assert db.find_facts(conn, FinancialMetric.REVENUE, "WMT")
        assert db.find_facts(conn, FinancialMetric.REVENUE, "AAPL")


def test_embedding_outside_a_with_statement_is_refused_even_under_python_O():
    embedder = DocumentEmbedder(TestEmbeddingModel(dimensions=EMBEDDING_DIMENSIONS))

    with pytest.raises(RuntimeError, match="needs a with statement"):
        embedder.embed(["A risk."])
