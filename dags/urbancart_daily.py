"""
UrbanCart daily sales pipeline (Week 3).

Every day at 06:00 Tashkent time, load yesterday's POS files into the warehouse, check the data
quality, publish the mart and write the daily report. Requirements: TASKS.md, T8-T10.

Tasks:   [wait_for_sales, create_tables] >> load_sales >> check_quality >> build_daily_summary >> write_report

Every task is safe to re-run: it replaces the data of its own business day and nothing else.
"""
from __future__ import annotations

import datetime as dt

import pendulum
from airflow.providers.standard.sensors.python import PythonSensor
from airflow.sdk import DAG, Variable, task

TIMEZONE = "Asia/Tashkent"
CONN_ID = "urbancart_dw"


# ---------------------------------------------------------------- helpers, called only inside tasks
def get_business_date(dag_run) -> dt.date:
    """The run of 6 December 06:00 loads business day 5 December."""
    # Both dates are stored with the run, so a re-run gets the same day. logical_date is None only
    # for some manual / API runs.
    run_date = dag_run.logical_date or dag_run.run_after
    return pendulum.instance(run_date).in_timezone(TIMEZONE).date() - dt.timedelta(days=1)


def landing_dir() -> str:
    return Variable.get("urbancart_landing_dir", default="/opt/airflow/data/landing")


def warehouse_connection():
    """`with warehouse_connection() as conn:` closes the connection at the end of the task."""
    from contextlib import closing

    from airflow.providers.postgres.hooks.postgres import PostgresHook

    return closing(PostgresHook(postgres_conn_id=CONN_ID).get_conn())


def enough_stores_arrived(dag_run, **_) -> bool:
    from urbancart import files

    min_share = float(Variable.get("urbancart_min_store_share", default="0.8"))
    return files.sales_ready(landing_dir(), get_business_date(dag_run), min_share)


# ---------------------------------------------------------------- the DAG
with DAG(
    dag_id="urbancart_daily",
    description="Load yesterday's POS files, check them, publish the mart and the report",
    schedule="0 6 * * *",                                        # in the time zone of start_date
    start_date=pendulum.datetime(2026, 12, 2, tz=TIMEZONE),
    end_date=pendulum.datetime(2026, 12, 15, 6, tz=TIMEZONE),
    catchup=True,
    max_active_runs=1,
    default_args={
        "owner": "data-team",
        "retries": 2,
        "retry_delay": dt.timedelta(minutes=5),
    },
    tags=["urbancart"],
) as dag:

    wait_for_sales = PythonSensor(
        task_id="wait_for_sales",
        python_callable=enough_stores_arrived,
        mode="reschedule",                                       # frees the worker slot between checks
        poke_interval=10 * 60,
        timeout=3 * 60 * 60,
    )

    @task(task_id="create_tables")
    def create_tables_task() -> None:
        from urbancart import warehouse

        with warehouse_connection() as conn:
            warehouse.create_tables(conn)

    @task(task_id="load_sales")
    def load_sales_task(dag_run=None) -> dict:
        from urbancart import files, transform, warehouse

        day = get_business_date(dag_run)
        landing = landing_dir()
        expected = files.expected_stores(landing, day)
        catalog = transform.load_catalog(landing)
        batches = {
            store_id: transform.read_sales_file(path, day, catalog)
            for store_id, path in files.list_sales_files(landing, day).items()
            if store_id in expected
        }
        with warehouse_connection() as conn:
            warehouse.load_sales(conn, day, batches)
        return {
            "business_date": day.isoformat(),
            "stores": len(batches),
            "rows_loaded": sum(len(batch.rows) for batch in batches.values()),
        }

    @task(task_id="check_quality")
    def check_quality_task(dag_run=None) -> None:
        from airflow.sdk.exceptions import AirflowFailException
        from urbancart import warehouse

        day = get_business_date(dag_run)
        max_reject_rate = float(Variable.get("urbancart_max_reject_rate", default="0.05"))
        with warehouse_connection() as conn:
            problems = warehouse.check_quality(conn, day, max_reject_rate)
        if problems:
            # Not a normal exception: a retry can't fix bad data, so fail at once.
            raise AirflowFailException(f"Quality check failed for {day}: {', '.join(problems)}")

    @task(task_id="build_daily_summary")
    def build_daily_summary_task(dag_run=None) -> None:
        from urbancart import warehouse

        with warehouse_connection() as conn:
            warehouse.build_daily_summary(conn, get_business_date(dag_run))

    @task(task_id="write_report")
    def write_report_task(dag_run=None) -> str:
        import json
        from pathlib import Path

        from urbancart import files, report

        day = get_business_date(dag_run)
        landing = landing_dir()
        with warehouse_connection() as conn:
            content = report.build_report(
                conn, day, files.expected_stores(landing, day), files.list_sales_files(landing, day)
            )

        reports_dir = Path(Variable.get("urbancart_reports_dir", default="/opt/airflow/reports"))
        reports_dir.mkdir(parents=True, exist_ok=True)
        target = reports_dir / f"{day.isoformat()}.json"
        # Write next to the target, then rename: nobody ever reads a half-written report.
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(target)
        return str(target)

    (
        [wait_for_sales, create_tables_task()]
        >> load_sales_task()
        >> check_quality_task()
        >> build_daily_summary_task()
        >> write_report_task()
    )
