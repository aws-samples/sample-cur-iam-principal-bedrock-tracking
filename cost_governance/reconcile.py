"""Reconcile the toolkit's export against reference totals from Amazon Athena.

The toolkit reads a per-day, per-principal export. To check that nothing was
lost or changed on the way (a filter that differs, an edited or truncated
file, a CUR revision between queries), run the reference query in
``examples/athena_reconcile_totals.sql`` with the same billing periods and
product codes, and pass its CSV with ``--reconcile``. The toolkit sums its
own ingested CUR rows by the same keys and reports every difference.

Reference CSV columns (names as produced by the example query):

    billing_period                 required
    line_item_line_item_type       required
    unblended_cost                 required
    line_item_usage_account_id     optional; compared when the export has it too
    line_item_currency_code        optional; compared when the export has it too
    net_unblended_cost             optional; compared when the export has it too
"""
import math
from collections import defaultdict
from contextlib import closing

from .adapters import InputError, _check_columns, _parse_float, _parse_period, read_csv_rows

REFERENCE_REQUIRED = ("billing_period", "line_item_line_item_type", "unblended_cost")
_OPTIONAL_DIMS = (("line_item_usage_account_id", "account_id"),
                  ("line_item_currency_code", "currency"))


def _close(a, b):
    # Sums of the same doubles in a different order differ by far less than this.
    return abs(a - b) <= max(1e-6, 1e-9 * max(abs(a), abs(b)))


def load_reference(path):
    with closing(read_csv_rows(path)) as rows:
        _, _, fieldnames = next(rows)
        _check_columns(path, fieldnames, REFERENCE_REQUIRED)
        dims = [(col, field) for col, field in _OPTIONAL_DIMS if col in fieldnames]
        has_net = "net_unblended_cost" in fieldnames
        out = []
        for line, row, _ in rows:
            net_raw = (row.get("net_unblended_cost") or "").strip() if has_net else ""
            out.append({
                "billing_period": _parse_period(row["billing_period"], path, line, "billing_period"),
                "line_item_type": (row["line_item_line_item_type"] or "").strip(),
                "dims": {field: (row.get(col) or "").strip().upper() if field == "currency"
                         else (row.get(col) or "").strip() for col, field in dims},
                "unblended": _parse_float(row["unblended_cost"], path, line, "unblended_cost",
                                          required=True),
                "net": (_parse_float(net_raw, path, line, "net_unblended_cost", required=True)
                        if net_raw else None),
            })
        if not out:
            raise InputError("%s: reference totals file has no rows" % path)
        # A blank after-discount total (NULL in Athena) means net cannot be compared.
        has_net = has_net and all(r["net"] is not None for r in out)
        return {"rows": out, "dims": [field for _, field in dims], "has_net": has_net}


def reconcile(records, reference, export_columns):
    """Compare ingested CUR rows with reference totals.

    export_columns is the ``columns`` dict from read_cur_csv stats; a
    dimension is compared only when both sides have it.
    """
    if not export_columns.get("billing_period"):
        raise InputError("--reconcile needs the billing_period column in the CUR export (see "
                         "examples/athena_bedrock_export.sql): the usage date's month is not "
                         "always the billing period, for example for credits and refunds")
    dims = [f for f in reference["dims"]
            if export_columns.get({"account_id": "usage_account_id",
                                   "currency": "currency_code"}[f])]
    by_type = export_columns.get("line_item_type", False)
    compare_net = (reference["has_net"] and export_columns.get("net_unblended_cost", False)
                   and all(r["net_cost"] is not None for r in records if r["source"] == "cur"))

    def key(period, line_item_type, dim_values):
        return (period, line_item_type if by_type else "(all)") + tuple(
            dim_values.get(f, "") for f in dims)

    ours = defaultdict(lambda: {"unblended": [], "net": []})
    for r in records:
        if r["source"] != "cur":
            continue
        k = key(r["billing_period"], r["line_item_type"],
                {"account_id": r.get("account_id") or "", "currency": r.get("currency") or ""})
        ours[k]["unblended"].append(r["unblended_cost"])
        if compare_net:
            ours[k]["net"].append(r["net_cost"])
    theirs = defaultdict(lambda: {"unblended": [], "net": []})
    for row in reference["rows"]:
        k = key(row["billing_period"], row["line_item_type"], row["dims"])
        theirs[k]["unblended"].append(row["unblended"])
        if compare_net:
            theirs[k]["net"].append(row["net"])

    key_names = ["billing_period", "line_item_type"] + dims
    lines, differences = [], 0
    for k in sorted(set(ours) | set(theirs)):
        mine, ref = ours.get(k), theirs.get(k)
        entry = dict(zip(key_names, k))
        entry["export_unblended"] = round(math.fsum(mine["unblended"]), 6) if mine else None
        entry["reference_unblended"] = round(math.fsum(ref["unblended"]), 6) if ref else None
        if compare_net:
            entry["export_net"] = round(math.fsum(mine["net"]), 6) if mine else None
            entry["reference_net"] = round(math.fsum(ref["net"]), 6) if ref else None
        if mine is None:
            entry["status"] = "missing_from_export"
            entry["explanation"] = ("In the reference totals but not in the export. Check that "
                                    "both queries use the same billing periods, product codes "
                                    "and accounts.")
        elif ref is None:
            entry["status"] = "missing_from_reference"
            entry["explanation"] = ("In the export but not in the reference totals. Check the "
                                    "reference query's filters.")
        elif not _close(math.fsum(mine["unblended"]), math.fsum(ref["unblended"])) or (
                compare_net and not _close(math.fsum(mine["net"]), math.fsum(ref["net"]))):
            entry["status"] = "amount_differs"
            entry["explanation"] = ("Amounts differ. Check that both queries ran on the same "
                                    "data (the CUR may have been updated between them), use "
                                    "the same filters, and that the export file was not edited "
                                    "or truncated.")
        else:
            entry["status"] = "match"
            entry["explanation"] = ""
        differences += entry["status"] != "match"
        lines.append(entry)
    return {
        "status": "match" if not differences else "differences",
        "compared_by": key_names,
        "compared_net": compare_net,
        "not_compared": [f for f in reference["dims"] if f not in dims]
                        + ([] if by_type else ["line_item_type"])
                        + ([] if compare_net else ["net_unblended_cost"]),
        "difference_count": differences,
        "lines": lines,
    }
