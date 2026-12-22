# Airflow with the stock-agent package in a virtual environment of its own: its locked
# dependencies (OpenTelemetry among them) differ from the versions Airflow pins, so the two
# never share one environment. Tasks run the package's stock-ingest-task command.
FROM apache/airflow:slim-3.4.1-python3.14@sha256:bdc8874486b6ebae6c94880511050f095101c0bc9d726796d2b1bd43666b48a0

# The slim image has no Postgres driver for Airflow's own database; its version follows
# Airflow's constraints, so Airflow's environment stays as Airflow tested it.
RUN uv pip install --no-cache "psycopg[binary]" \
        --constraint https://raw.githubusercontent.com/apache/airflow/constraints-3.4.1/constraints-3.14.txt \
    && pip check

ENV UV_PROJECT_ENVIRONMENT=/opt/stock-agent/.venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1

COPY --chown=airflow:0 pyproject.toml uv.lock README.md /opt/stock-agent/
COPY --chown=airflow:0 src /opt/stock-agent/src
RUN cd /opt/stock-agent \
    && uv sync --frozen --no-default-groups --no-editable --no-cache --python "$(command -v python)" \
    && /opt/stock-agent/.venv/bin/stock-ingest-task --help > /dev/null

COPY --chown=airflow:0 airflow/dags /opt/airflow/dags
COPY --chown=airflow:0 airflow/check_dags.py /opt/airflow/check_dags.py
