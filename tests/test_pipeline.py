"""My own tests: the edge cases of DATASET.md on small hand-made files.

The database tests need URBANCART_TEST_DSN (see test_examples.py). They wipe the `urbancart` schema!
"""
import datetime as dt
import os
from decimal import Decimal

import pytest

from urbancart import files, parsing, report, transform, warehouse

DAY = dt.date(2026, 12, 5)
CATALOG = {"SKU-1": "pcs", "SKU-2": "kg"}
HEADER = "receipt_id,line_no,sold_at,sku,qty,unit_price,discount,payment"
NOON = "2026-12-05 12:00:00"


@pytest.fixture
def landing(tmp_path):
    (tmp_path / "sales" / "2026-12-05").mkdir(parents=True)
    (tmp_path / "stores.csv").write_text(
        "store_id,name,city,opened_on,closed_on\n"
        "S02,b,x,2026-12-05,\n"                # opens today: expected
        "S01,a,x,2024-01-01,\n"
        "S03,c,x,2024-01-01,2026-12-05\n"      # first closed day is today: not expected
        "S04,d,x,2024-01-01,2026-12-06\n"      # last open day is today: expected
        "S05,e,x,2026-12-06,\n", encoding="utf-8")
    return tmp_path


def put(landing, name, text="x"):
    path = landing / "sales" / "2026-12-05" / name
    path.write_text(text, encoding="utf-8")
    return path


def read(landing, *lines, header=HEADER):
    return transform.read_sales_file(put(landing, "S01.csv", "\n".join([header, *lines]) + "\n"), DAY, CATALOG)


# ---------------------------------------------------------------- T1-T2
def test_file_names(landing):
    for name in ["S01.csv", "S01_v2.csv", "S01_v10.csv", "s02.CSV", "S04.csv.part", "README.txt",
                 ".DS_Store", "summary.csv", "S01_final.csv"]:
        put(landing, name)
    put(landing, "S01_v11.csv", "")            # an empty upload doesn't hide the good version 10
    put(landing, "S06.csv", "")
    found = files.list_sales_files(str(landing), DAY)
    assert {s: p.name for s, p in found.items()} == {"S01": "S01_v10.csv", "S02": "s02.CSV"}
    assert files.list_sales_files(landing, dt.date(2030, 1, 1)) == {}


def test_expected_and_ready(landing):
    assert files.expected_stores(landing, DAY) == ["S01", "S02", "S04"]
    put(landing, "S01.csv")
    put(landing, "S03.csv")                    # not expected: doesn't count
    assert files.sales_ready(landing, DAY, 1 / 3)
    assert not files.sales_ready(landing, DAY, 0.5)
    assert files.sales_ready(landing, dt.date(2020, 1, 1), 1.0)       # nobody expected


# ---------------------------------------------------------------- T3
@pytest.mark.parametrize("text", ["", "yesterday", "2026-12-05", "2026-13-05 10:00:00", "2026-12-05 25:00:00",
                                  "2026-12-5 9:00:00", "12/05/2026 10:00:00", "0001-01-01T00:00:00+14:00"])
def test_bad_timestamps(text):
    with pytest.raises(ValueError):
        parsing.parse_sold_at(text)


def test_other_offset_and_business_day_edges():
    assert parsing.parse_sold_at("2026-12-05T09:00:00+03:00").hour == 11
    assert parsing.business_date_of(parsing.parse_sold_at("2026-12-06 03:59:59")) == DAY
    assert parsing.business_date_of(dt.datetime(2026, 12, 5, 23, 0, tzinfo=dt.timezone.utc)) == dt.date(2026, 12, 6)


@pytest.mark.parametrize("text", ["", "-", "abc", " 5", "1 000", "1,000.5", "1.", ".5", "+5", "1e3", "NaN", "٣"])
def test_bad_numbers(text):
    with pytest.raises(ValueError):
        parsing.parse_decimal(text)


@pytest.mark.parametrize("text", ["1", "1.5", "-0.1", "100%", "120%", "-5%", "%", "abc"])
def test_bad_discounts(text):
    with pytest.raises(ValueError):
        parsing.parse_discount(text)


# ---------------------------------------------------------------- T4
def test_first_reason_wins(landing):
    b = read(landing,
             "R1,1,yesterday,BAD,0,-,9,cash",
             "R1,2,2026-12-05 03:59:59,BAD,0,-,9,cash",
             f"R1,3,{NOON},BAD,0,-,9,cash",
             f"R1,4,{NOON},SKU-1,1.5,-,9,cash",
             f"R1,5,{NOON},SKU-1,1,-,9,cash",
             f"R1,6,{NOON},SKU-1,1,5,9,cash")
    assert b.rejects == [(2, "BAD_TIMESTAMP"), (3, "WRONG_DATE"), (4, "UNKNOWN_SKU"),
                         (5, "BAD_QTY"), (6, "BAD_PRICE"), (7, "BAD_DISCOUNT")]
    assert (b.rows_read, b.rows, b.duplicates) == (6, [], 0)


def test_duplicates_only_among_valid_rows(landing):
    b = read(landing,
             f"R1,1,{NOON},SKU-1,0,10,,cash",      # rejected, so the next line is the first valid one
             f"R1,1,{NOON},SKU-1,1,10,,cash",
             f"R1,1,{NOON},SKU-1,2,10,,cash",      # duplicate
             f"R1,1,{NOON},SKU-1,0,10,,cash")      # invalid again: a reject, not a duplicate
    assert b.rejects == [(2, "BAD_QTY"), (5, "BAD_QTY")]
    assert b.duplicates == 1
    assert [r["qty"] for r in b.rows] == [1]


def test_values_and_rounding(landing):
    b = read(landing,
             f"R1,1,{NOON}, sku - 1 ,2,100,15%,cash",
             f"R1R,1,{NOON},SKU-2,-0.5,0.01,,Card")
    assert b.rows[0]["sku"] == "SKU-1" and b.rows[0]["payment"] == "CASH"
    assert b.rows[0]["amount"] == Decimal("170.00")
    assert b.rows[1]["amount"] == Decimal("-0.01")             # half up


def test_eu_format_and_line_numbers_with_blank_line(landing):
    b = read(landing, "05.12.2026 12:00:00;R1;1;SKU-2;0,848;12500;0,15;CARD", "", "x;R1;2;SKU-2;1;1;;CARD",
             header="sold_at;receipt_id;line_no;sku;qty;unit_price;discount;payment")
    assert b.rows[0]["amount"] == Decimal("9010.00")
    assert b.rejects == [(4, "BAD_TIMESTAMP")] and b.rows_read == 2


def test_header_only(landing):
    b = read(landing)
    assert (b.rows_read, b.rows, b.rejects) == (0, [], [])


# ---------------------------------------------------------------- T5-T7 (need a database)
DSN = os.environ.get("URBANCART_TEST_DSN")
needs_db = pytest.mark.skipif(not DSN, reason="set URBANCART_TEST_DSN to run the database tests")


@pytest.fixture
def conn():
    import psycopg2
    connection = psycopg2.connect(DSN)
    with connection.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS urbancart CASCADE")
    connection.commit()
    warehouse.create_tables(connection)
    yield connection
    connection.close()


def line(receipt="R1", line_no=1, qty="1", amount="10"):
    return {"receipt_id": receipt, "line_no": line_no, "sold_at": parsing.parse_sold_at(NOON), "sku": "SKU-1",
            "qty": Decimal(qty), "unit_price": Decimal(10), "discount": Decimal(0), "amount": Decimal(amount),
            "payment": "CASH"}


def batch(rows, rejects=(), duplicates=0):
    return transform.Batch("S01.csv", list(rows), list(rejects), len(rows) + len(rejects) + duplicates, duplicates)


def query(conn, sql):
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()


@needs_db
def test_rerun_replaces_the_day_and_only_that_day(conn):
    other = dt.date(2026, 12, 4)
    warehouse.load_sales(conn, other, {"S01": batch([line("OLD")])})
    warehouse.load_sales(conn, DAY, {"S01": batch([line()], [(3, "BAD_QTY")]), "S02": batch([line()])})
    warehouse.load_sales(conn, DAY, {"S01": batch([line("R2")])})
    assert query(conn, "SELECT store_id, receipt_id FROM urbancart.sales_lines ORDER BY 2") == [
        ("S01", "OLD"), ("S01", "R2")]
    assert query(conn, "SELECT count(*) FROM urbancart.rejects") == [(0,)]
    assert query(conn, "SELECT count(*) FROM urbancart.load_audit") == [(2,)]


@needs_db
def test_crash_keeps_the_previous_state(conn):
    warehouse.load_sales(conn, DAY, {"S01": batch([line()])})
    with pytest.raises(Exception):
        warehouse.load_sales(conn, DAY, {"S01": batch([line("X"), line("X")])})      # breaks the primary key
    assert query(conn, "SELECT receipt_id FROM urbancart.sales_lines") == [("R1",)]


@needs_db
def test_mart_quality_and_report(conn):
    rows = [line("R1", 1, "2", "20"), line("R1", 2, "1", "10"), line("R1R", 1, "-1", "-10")]
    warehouse.load_sales(conn, DAY, {"S01": batch(rows, [(5, "BAD_QTY")]), "S02": batch([])})
    warehouse.build_daily_summary(conn, DAY)
    warehouse.build_daily_summary(conn, DAY)
    assert query(conn, """SELECT store_id, receipts, items, gross_amount, refunds_amount, net_amount
                          FROM urbancart.daily_store_sales ORDER BY 1""") == [
        ("S01", 1, 3, 30, 10, 20), ("S02", 0, 0, 0, 0, 0)]

    assert warehouse.check_quality(conn, DAY, 0.25) == []                  # exactly the maximum is fine
    assert warehouse.check_quality(conn, DAY, 0.24) == ["HIGH_REJECTS:S01"]
    assert warehouse.check_quality(conn, dt.date(2020, 1, 1), 0.05) == ["NO_DATA"]

    from pathlib import Path
    found = {"S01": Path("S01.csv"), "S02": Path("S02.csv"), "S13": Path("S13_v2.csv")}
    assert report.build_report(conn, DAY, ["S01", "S02", "S04"], found) == {
        "business_date": "2026-12-05", "expected_stores": ["S01", "S02", "S04"], "loaded_stores": ["S01", "S02"],
        "missing_stores": ["S04"], "ignored_files": ["S13_v2.csv"], "rows_loaded": 3, "rows_rejected": 1,
        "duplicates": 0, "rejects_by_reason": {"BAD_QTY": 1}, "net_amount": "20.00"}
