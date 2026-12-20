"""Financial Facts and Passages for the default Companies, once a week (ADR 0007)."""

from datetime import datetime

from airflow.sdk import dag, task
from airflow.timetables.trigger import CronTriggerTimetable
from ingest_task import TASK_DEFAULTS, run


@dag(
    # Saturday morning: a Company files one 10-K a year, so weekly keeps up.
    schedule=CronTriggerTimetable("0 6 * * 6", timezone="America/New_York"),
    start_date=datetime(2026, 12, 1),
    # Each run copies the latest state, so a missed run is made good by the next one.
    catchup=False,
    is_paused_upon_creation=False,
    default_args=TASK_DEFAULTS,
    tags=["ingestion"],
)
def ingest_sec_data():
    @task
    def default_companies() -> list[str]:
        return run("default-companies").split()

    # One Company at a time: the SEC's request pacing holds only within one process.
    @task(pool="sec")
    def ingest_company(ticker: str) -> str:
        return run("sec", ticker)

    ingest_company.expand(ticker=default_companies())


ingest_sec_data()
