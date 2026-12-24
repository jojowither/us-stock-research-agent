"""Run inside the Airflow image: the DAGs load, and each matches ADR 0007."""

import sys
from datetime import timedelta

from airflow.dag_processing.dagbag import DagBag

DAGS = "/opt/airflow/dags"

RETRIES = {"retries": 3, "retry_delay": timedelta(minutes=5), "retry_exponential_backoff": 2.0}

# Tasks that wait longer before a retry: a round of Share Prices per hour (ADR 0007).
OWN_RETRIES = {
    "ingest_share_prices.ingest_prices": {
        "retries": 3,
        "retry_delay": timedelta(minutes=65),
        "retry_exponential_backoff": 0,
    }
}

# Per DAG: its schedule, then its ingesting task and that task's pool.
EXPECTED = {
    "ingest_share_prices": ("0 20 * * 1-5", "America/New_York", "ingest_prices", "tiingo"),
    "ingest_sec_data": ("0 6 * * 6", "America/New_York", "ingest_company", "sec"),
    "ingest_earnings_calls": ("0 21 * * *", "America/New_York", "ingest_calls", "default_pool"),
}


def problems(bag: DagBag) -> list[str]:
    found = [f"{path}: {error.splitlines()[-1]}" for path, error in bag.import_errors.items()]
    if set(bag.dags) != set(EXPECTED):
        found.append(f"DAGs {sorted(bag.dags)}, expected {sorted(EXPECTED)}")
    for dag_id, (cron, timezone, mapped, pool) in EXPECTED.items():
        dag = bag.dags.get(dag_id)
        if dag is None:
            continue
        timetable = dag.timetable
        actual = (
            getattr(timetable, "_expression", None),
            str(getattr(timetable, "_timezone", None)),
            dag.catchup,
            dag.is_paused_upon_creation,
        )
        if actual != (cron, timezone, False, False):
            found.append(f"{dag_id}: schedule, timezone, catchup, paused are {actual}")
        for task in dag.tasks:
            settings = {name: getattr(task, name) for name in RETRIES}
            name = f"{dag_id}.{task.task_id}"
            if settings != OWN_RETRIES.get(name, RETRIES):
                found.append(f"{name}: retries are {settings}")
        if dag.task_dict.get(mapped) is None or dag.task_dict[mapped].pool != pool:
            found.append(f"{dag_id}.{mapped}: not in the {pool} pool")
    return found


if __name__ == "__main__":
    # As in Airflow's own processes, the DAG folder is importable, for the shared helper.
    sys.path.insert(0, DAGS)
    found = problems(DagBag(dag_folder=DAGS))
    for problem in found:
        print(f"check_dags: {problem}", file=sys.stderr)
    print("check_dags: the DAGs match ADR 0007" if not found else "", end="")
    sys.exit(1 if found else 0)
