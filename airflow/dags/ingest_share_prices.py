"""Share Prices for every stored Company, each weekday after the close (ADR 0007)."""

from datetime import datetime, timedelta

from airflow.sdk import dag, task
from airflow.timetables.trigger import CronTriggerTimetable
from ingest_task import TASK_DEFAULTS, run


@dag(
    schedule=CronTriggerTimetable("0 20 * * 1-5", timezone="America/New_York"),
    start_date=datetime(2026, 12, 1),
    # Each run copies the latest state, so a missed run is made good by the next one.
    catchup=False,
    is_paused_upon_creation=False,
    default_args=TASK_DEFAULTS,
    tags=["ingestion"],
)
def ingest_share_prices():
    @task
    def stored_companies() -> list[str]:
        return run("stored-companies").split()

    # Tiingo allows 50 requests an hour, fewer than there are Companies. The ones it refuses
    # wait until the hour has passed, so each round of attempts gets 50 more done. 200 Companies
    # take four rounds; two more are for second requests after a dividend and for a
    # signals-catch-up that uses the same hour.
    @task(
        pool="tiingo",
        retries=5,
        retry_delay=timedelta(minutes=65),
        retry_exponential_backoff=0,
    )
    def ingest_prices(ticker: str) -> str:
        return run("prices", ticker)

    ingest_prices.expand(ticker=stored_companies())


ingest_share_prices()
