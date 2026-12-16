import json

import httpx
from conftest import AAPL_TEN_K_URL
from pydantic_ai.exceptions import ModelHTTPError

from stock_agent import db, ingestion
from stock_agent.facts import FinancialMetric
from stock_agent.filings import SUBMISSIONS_URL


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


def test_a_10k_without_item_1a_still_stores_the_financial_facts(
    ingest, empty_database, sec_responses, capsys
):
    sec_responses[AAPL_TEN_K_URL] = sec_responses[AAPL_TEN_K_URL].replace(b"Item 1A", b"Item 9Z")

    exit_code = ingest("AAPL")

    out, err = capsys.readouterr()
    assert exit_code == 1
    assert "AAPL: stored 36 Financial Facts" in out
    assert err.strip() == (
        "stock-ingest: AAPL: Passages not updated: its 10-K has no Item 1A Risk Factors heading"
    )
    with db.connect(empty_database) as conn:
        assert db.find_facts(conn, FinancialMetric.REVENUE, "AAPL")
        assert db.find_passages(conn, "AAPL") == []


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
