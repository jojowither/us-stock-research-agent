"""Share Prices for every stored Company, each weekday after the close (ADR 0007)."""

from datetime import datetime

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

    @task(pool="tiingo")
    def ingest_prices(ticker: str) -> str:
        return run("prices", ticker)

    ingest_prices.expand(ticker=stored_companies())


ingest_share_prices()
