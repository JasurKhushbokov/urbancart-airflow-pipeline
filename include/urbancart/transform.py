"""T4: read one POS file into valid rows and rejects."""
from __future__ import annotations

import csv
import datetime as dt
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import parsing


@dataclass
class Batch:
    """The result of reading one POS file (given: don't change it)."""
    file_name: str
    rows: list[dict] = field(default_factory=list)       # valid, de-duplicated lines
    rejects: list[tuple[int, str]] = field(default_factory=list)   # (line_number, reason)
    rows_read: int = 0
    duplicates: int = 0


def load_catalog(landing_dir) -> dict[str, str]:
    """sku -> unit ('pcs' or 'kg'). Given."""
    with open(Path(landing_dir) / "catalog" / "products.csv", newline="", encoding="utf-8") as f:
        return {r["sku"].strip().upper(): r["unit"].strip() for r in csv.DictReader(f)}


def normalise_sku(text: str) -> str:
    """' sku-10035 ' -> 'SKU-10035': no spaces at all, upper case."""
    return "".join((text or "").split()).upper()


def _data_rows(f):
    """Yield (line_number, {column: text}) for each data row. The header is line 1."""
    header_line = f.readline()
    delimiter = ";" if ";" in header_line else ","
    header = [name.strip() for name in next(csv.reader([header_line], delimiter=delimiter), [])]

    reader = csv.reader(f, delimiter=delimiter)
    line_number = 2
    for values in reader:
        if values:                                          # [] is a blank line, not a data row
            values += [""] * (len(header) - len(values))    # a cut-off row: missing cells are empty
            yield line_number, dict(zip(header, values))
        line_number = reader.line_num + 2                   # the reader doesn't count the header


def _parse_row(raw: dict[str, str], business_date: dt.date, catalog: dict[str, str]) -> tuple[dict | None, str | None]:
    """(row, None) for a valid row, (None, reason) for a reject. The ORDER of the checks is a rule."""
    try:
        sold_at = parsing.parse_sold_at(raw["sold_at"])
        sold_on = parsing.business_date_of(sold_at)
    except ValueError:
        return None, "BAD_TIMESTAMP"
    if sold_on != business_date:
        return None, "WRONG_DATE"

    sku = normalise_sku(raw["sku"])
    if sku not in catalog:
        return None, "UNKNOWN_SKU"
    try:
        qty = parsing.parse_qty(raw["qty"], catalog[sku])
    except ValueError:
        return None, "BAD_QTY"
    try:
        unit_price = parsing.parse_price(raw["unit_price"])
    except ValueError:
        return None, "BAD_PRICE"
    try:
        discount = parsing.parse_discount(raw["discount"])
    except ValueError:
        return None, "BAD_DISCOUNT"

    return {
        "receipt_id": raw["receipt_id"],
        "line_no": int(raw["line_no"]),
        "sold_at": sold_at,
        "sku": sku,
        "qty": qty,
        "unit_price": unit_price,
        "discount": discount,
        "amount": (qty * unit_price * (1 - discount)).quantize(Decimal("0.01"), ROUND_HALF_UP),
        "payment": raw["payment"].upper(),
    }, None


def read_sales_file(path, business_date: dt.date, catalog: dict[str, str]) -> Batch:
    """T4. Read one POS file: valid de-duplicated rows, rejects with line numbers (DATASET.md §2)."""
    path = Path(path)
    batch = Batch(file_name=path.name)
    seen: set[tuple[str, int]] = set()

    with open(path, newline="", encoding="utf-8-sig") as f:      # utf-8-sig also accepts plain UTF-8
        for line_number, raw in _data_rows(f):
            batch.rows_read += 1
            row, reason = _parse_row(raw, business_date, catalog)
            if row is None:
                batch.rejects.append((line_number, reason))
                continue
            # Only VALID rows are remembered: a rejected line never makes a later good one a duplicate.
            key = (row["receipt_id"], row["line_no"])
            if key in seen:
                batch.duplicates += 1
                continue
            seen.add(key)
            batch.rows.append(row)
    return batch
