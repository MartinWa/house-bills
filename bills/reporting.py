"""Read live approved reports in a single, read-only SQLite snapshot."""

import sqlite3
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path

from django.db import connection

from .categories import CATEGORY_LABELS, subcategory_label
from .models import Service, Usage
from .power_reporting import summarize_billed_power
from .reporting_data import ReportingSnapshot, bounded_facts, exact_total, grouped
from .waste_reporting import read_waste_details, read_waste_report

SELECTION_REASONS = {
    "unspecified_source": "The electricity source needs review before consumption selection.",
    "same_source_overlap": "Overlapping consumption from the same source needs review.",
    "network_source_overlap": "Overlapping network consumption prevents source selection.",
    "partial_network_coverage": "Network readings cover only part of this supply period.",
}

MAX_INVOICE_PARAMETERS = 900


@contextmanager
def reporting_reader():
    """DEFERRED reads keep one snapshot without acquiring an IMMEDIATE write lock."""
    database = Path(connection.settings_dict["NAME"]).resolve().as_uri()
    with closing(sqlite3.connect(f"{database}?mode=ro", uri=True, timeout=10)) as reader:
        reader.row_factory = sqlite3.Row
        reader.execute("PRAGMA query_only=ON")
        reader.execute("BEGIN")
        yield reader


def report_filters(property_id=None, category=None, date_from=None, date_to=None):
    """One filter shape for every section reader and the API analytics helpers."""
    return {
        "property_id": [property_id] if property_id is not None else [],
        "category": category,
        "date_from": date_from,
        "date_to": date_to,
    }


def _filters(property_id, date_from, date_to):
    clauses, params = [], []
    if property_id is not None:
        clauses.append("property_id = ?")
        params.append(property_id)
    if date_from is not None:
        clauses.append("invoice_date >= ?")
        params.append(date_from.isoformat())
    if date_to is not None:
        clauses.append("invoice_date <= ?")
        params.append(date_to.isoformat())
    return " AND ".join(clauses) or "1 = 1", params


def _rows(reader, sql, params):
    return [dict(row) for row in reader.execute(sql, params)]


def cost_rows(allocations):
    """Group allocation rows in Python so a total equals the sum of its own details."""
    keys = ("property_id", "property_name", "category", "service", "subcategory", "currency")
    rows = []
    for key, sources in sorted(
        grouped(allocations, keys).items(),
        key=lambda pair: (pair[0][1], pair[0][0], pair[0][2], pair[0][4] or ""),
    ):
        rows.append(
            {
                **dict(zip(keys, key, strict=True)),
                **{
                    field: exact_total(sources, field)
                    for field in ("net_minor", "vat_minor", "gross_minor")
                },
            }
        )
    return rows


def label_costs(rows, catalogue):
    for row in rows:
        row["service_label"] = Service(row["service"]).label
        row["category_label"] = CATEGORY_LABELS[row["service"]]
        row["subcategory_label"] = (
            subcategory_label(row["service"], row["subcategory"], catalogue=catalogue)
            if row["service"] != "waste" or row["subcategory"]
            else ""
        )
    return rows


def read_consumption_report(reader, filters):
    """Derive every consumption table from one read of the selected facts."""
    rows = reader.selected(filters, "consumption")
    # Electricity keeps one combined row; other utilities keep their subcategory.
    totals_keys = ("property_id", "property_name", "utility", "unit", "subcategory")
    totals = grouped(
        [row if row["utility"] != "electricity" else {**row, "subcategory": ""} for row in rows],
        totals_keys,
    )
    consumption = [
        {
            **dict(zip(totals_keys, key, strict=True)),
            "quantity_milli": sum(row["quantity_milli"] for row in sources),
        }
        for key, sources in sorted(
            totals.items(),
            key=lambda pair: (pair[0][1], pair[0][0], pair[0][2], pair[0][4] or ""),
        )
    ]
    breakdown_keys = (
        "property_id",
        "property_name",
        "utility",
        "unit",
        "source_service",
        "subcategory",
        "basis",
        "source_selection",
    )
    breakdown = [
        {
            **dict(zip(breakdown_keys, key, strict=True)),
            "quantity_milli": sum(row["quantity_milli"] for row in sources),
        }
        for key, sources in sorted(
            grouped(rows, breakdown_keys).items(),
            key=lambda pair: (
                pair[0][1],
                pair[0][0],
                pair[0][2],
                pair[0][4],
                pair[0][5] or "",
                pair[0][6],
            ),
        )
    ]
    issues = sorted(
        reader.selected(filters, "issues"),
        key=lambda row: (
            row["property_name"],
            row["property_id"],
            row["period_start"],
            row["invoice_id"],
            row["usage_id"],
        ),
    )
    billed_power = sorted(
        reader.selected(filters, "power"),
        key=lambda row: (
            row["property_name"],
            row["property_id"],
            row["invoice_id"],
            row["usage_id"],
        ),
    )
    billed_power.sort(key=lambda row: row["period_start"], reverse=True)
    billed_power = bounded_facts(billed_power)
    catalogue = {
        row["key"]: row["name"] for row in reader.execute("SELECT key, name FROM bills_subcategory")
    }
    for row in [*consumption, *breakdown]:
        row["utility_label"] = Usage.Utility(row["utility"]).label
        row["unit_label"] = "m³" if row["unit"] == "m3" else row["unit"]
        row["subcategory_label"] = subcategory_label(
            row.get("source_service", row["utility"]), row["subcategory"], catalogue=catalogue
        )
    for row in breakdown:
        row["source_label"] = Service(row["source_service"]).label
        row["basis_label"] = Usage.Basis(row["basis"]).label
    for row in issues:
        row["source_label"] = Service(row["source_service"]).label
        row["reason"] = SELECTION_REASONS[row["selection_reason"]]
        row["period_start"] = date.fromisoformat(row["period_start"])
        row["period_end"] = date.fromisoformat(row["period_end"])
    for row in billed_power:
        for field in ("invoice_date", "period_start", "period_end"):
            row[field] = date.fromisoformat(row[field])
        start, end = row["period_start"], row["period_end"]
        row["is_calendar_month"] = (
            start.day == end.day == 1
            and (end.year - start.year) * 12 + end.month - start.month == 1
        )
    return {
        "consumption": consumption,
        "breakdown": breakdown,
        "issues": bounded_facts(issues),
        "billed_power": billed_power,
        "billed_power_summary": summarize_billed_power(billed_power),
        "invoice_ids": {row["invoice_id"] for row in [*rows, *issues, *billed_power]},
    }


def read_invoice_counts(reader, invoice_ids):
    """Resolve sources for invoice ids already in memory, in bounded chunks."""
    ids = sorted(invoice_ids)
    rows = []
    for start in range(0, len(ids), MAX_INVOICE_PARAMETERS):
        chunk = ids[start : start + MAX_INVOICE_PARAMETERS]
        rows.extend(
            _rows(
                reader,
                "SELECT i.id AS invoice_id, i.document_id, d.source FROM bills_invoice AS i "
                "JOIN bills_document AS d ON d.id = i.document_id "
                f"WHERE i.id IN ({','.join('?' for _ in chunk)})",
                chunk,
            )
        )
    manual = [row for row in rows if row["source"] == "manual"]
    return {
        "total_invoices": len(rows),
        "pdf_invoices": len(rows) - len(manual),
        "manual_invoices": len(manual),
        "manual_document_ids": sorted({row["document_id"] for row in manual}),
    }


def consumption_month_bars(rows, filters):
    """One month graph per utility and unit, on the page's own comparison windows."""
    from .analytics_reporting import cost_windows, quantity_month_bars

    windows = cost_windows(filters, None)
    series = [
        {
            "utility": utility,
            "unit_label": "m³" if unit == "m3" else unit,
            "utility_label": Usage.Utility(utility).label,
            "bars": quantity_month_bars(group, windows),
        }
        for (utility, unit), group in sorted(grouped(rows, ("utility", "unit")).items())
    ]
    return series, [window["year"] for window in windows]


def utility_totals(consumption):
    """Sum selected consumption per utility and unit for the page headline."""
    totals = {}
    for row in consumption:
        key = (row["utility"], row["unit_label"], row["utility_label"])
        totals[key] = totals.get(key, 0) + row["quantity_milli"]
    return [
        {
            "utility": utility,
            "unit_label": unit,
            "utility_label": label,
            "quantity_milli": quantity,
        }
        for (utility, unit, label), quantity in sorted(totals.items())
    ]


def read_consumption_page(*, filters):
    """Consumption totals, breakdown, billed power and review issues in one snapshot."""
    with reporting_reader() as database:
        reader = ReportingSnapshot(database, filters)
        report = read_consumption_report(reader, filters)
        rows = reader.selected(filters, "consumption")
        counts = read_invoice_counts(reader, report.pop("invoice_ids"))
    report["consumption_totals"] = utility_totals(report["consumption"])
    report["monthly"], report["years"] = consumption_month_bars(rows, filters)
    return {**report, **counts}


def read_waste_page(*, filters):
    """Waste totals, breakdown and invoice details; unchanged queries, one snapshot."""
    property_id = filters["property_id"][0] if filters["property_id"] else None
    cost_where, cost_params = _filters(
        property_id, filters.get("date_from"), filters.get("date_to")
    )
    with reporting_reader() as database:
        reader = ReportingSnapshot(database, filters)
        waste = read_waste_report(reader, cost_where, cost_params, filters=filters)
        waste.update(read_waste_details(reader, cost_where, cost_params))
        counts = read_invoice_counts(
            reader,
            {
                row["invoice_id"]
                for row in reader.execute(
                    f"SELECT DISTINCT invoice_id FROM reporting_waste_costs WHERE {cost_where}",
                    cost_params,
                )
            },
        )
    for row in waste["waste_details"]:
        for source in (row, *row["weights"]):
            for field in ("invoice_date", "period_start", "period_end"):
                source[field] = date.fromisoformat(source[field]) if source[field] else None
    return {**waste, **counts}


def read_report(*, property_id=None, date_from=None, date_to=None):
    """Filter after source selection; whole usage intervals are never prorated."""
    cost_where, cost_params = _filters(property_id, date_from, date_to)
    filters = report_filters(property_id, None, date_from, date_to)
    with reporting_reader() as database:
        reader = ReportingSnapshot(database, filters)
        waste = read_waste_report(reader, cost_where, cost_params, filters=filters)
        waste.update(read_waste_details(reader, cost_where, cost_params))
        consumption = read_consumption_report(reader, filters)
        allocations = reader.selected(filters, "costs")
        catalogue = {
            row["key"]: row["name"]
            for row in reader.execute("SELECT key, name FROM bills_subcategory")
        }
        counts = read_invoice_counts(
            reader, {row["invoice_id"] for row in allocations} | consumption.pop("invoice_ids")
        )
    for row in waste["waste_details"]:
        for source in (row, *row["weights"]):
            for field in ("invoice_date", "period_start", "period_end"):
                source[field] = date.fromisoformat(source[field]) if source[field] else None
    return {
        **waste,
        "costs": label_costs(cost_rows(allocations), catalogue),
        **consumption,
        **counts,
    }
