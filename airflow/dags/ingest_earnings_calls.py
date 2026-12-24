"""Earnings call transcripts and EPS results, within the free plan's daily requests (ADR 0008)."""

from datetime import datetime

from airflow.sdk import dag, task
from airflow.timetables.trigger import CronTriggerTimetable
from ingest_task import TASK_DEFAULTS, run


@dag(
    # Every day, weekends too: the daily requests that go unused are lost.
    schedule=CronTriggerTimetable("0 21 * * *", timezone="America/New_York"),
    start_date=datetime(2026, 12, 1),
    # Each run fetches what is still missing, so a missed run is made good by the next one.
    catchup=False,
    # Two runs at once would ask for the same calls.
    max_active_runs=1,
    is_paused_upon_creation=False,
    default_args=TASK_DEFAULTS,
    tags=["ingestion"],
)
def ingest_earnings_calls():
    # One task for every Company, unlike the other DAGs: they share the daily requests, and
    # the step picks the most useful ones. A retry skips what is already stored.
    @task
    def ingest_calls() -> str:
        return run("calls")

    ingest_calls()


ingest_earnings_calls()
