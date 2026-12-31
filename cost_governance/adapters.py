"""Input adapters: CSV rows -> canonical usage records.

Canonical record (dict):

    date          ISO date (YYYY-MM-DD)
    provider      "aws" | "anthropic"
    service       "Amazon Bedrock" | "Claude Code"
    source        "cur" | "claude_code"
    usage_type    CUR line_item_usage_type, verbatim ("" for Claude Code)
    line_item_type
                  CUR line_item_line_item_type, verbatim, if exported
    is_usage      False for CUR adjustment rows (credits, refunds, taxes, ...)
    principal_id  IAM principal ARN (CUR) or user ID (Claude Code), verbatim
    usage_amount  CUR line_item_usage_amount (float); for Claude Code, the
                  sum of input + output tokens
    cost_usd      float
    model         only when the source provides it (Claude Code); never
                  derived from usage_type
    input_tokens / output_tokens
                  int, or None when the source does not provide them
    session_id    optional (Claude Code)
    cost_additive True when cost counts toward billed totals

team / project / developer / mapped_by are added later by identity mapping.
"""
import csv
import math
import re
from sys import intern
from collections import defaultdict
from datetime import date

# Repeated values (dates, principals, usage types) are interned so a large
# export keeps one copy of each string in memory.

# Column names from the CUR 2.0 table definition in manual_setup.md.
CUR_REQUIRED = (
    "line_item_usage_start_date",
    "line_item_usage_type",
    "line_item_iam_principal",
    "line_item_usage_amount",
    "line_item_unblended_cost",
)
CUR_OPTIONAL = ("line_item_product_code", "line_item_line_item_type")
BEDROCK_PRODUCT_CODES = ("AmazonBedrock", "AmazonBedrockService")

# The toolkit's own Claude Code import format. This is NOT a native
# Anthropic export; users produce it from their telemetry / usage report.
CLAUDE_CODE_REQUIRED = (
    "date", "user_id", "model", "input_tokens", "output_tokens", "cost_usd",
)
CLAUDE_CODE_OPTIONAL = ("session_id",)

CLAUDE_CODE_BILLING_MODES = ("bedrock", "anthropic")

# YYYY-MM-DD, optionally followed by a time part ("T..." or " ...").
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ][0-9:.+\-Z ]*)?")  # used with fullmatch


RECORD_FIELDS = (
    "date", "provider", "service", "source", "usage_type", "line_item_type", "is_usage",
    "principal_id", "usage_amount", "cost_usd", "model", "input_tokens", "output_tokens",
    "session_id", "cost_additive", "team", "project", "developer", "mapped_by",
)


class Record(object):
    """Compact canonical record (about a quarter of the memory of a dict).

    Supports the dict-style access the toolkit uses: record["field"],
    record.get("field", default), record["field"] = value, record.update(mapping).
    """
    __slots__ = RECORD_FIELDS

    def __init__(self, **fields):
        for name in RECORD_FIELDS:
            object.__setattr__(self, name, fields.pop(name, None))
        if fields:
            raise TypeError("unknown record field(s): %s" % ", ".join(sorted(fields)))

    def __getitem__(self, name):
        try:
            return getattr(self, name)
        except (AttributeError, TypeError):
            raise KeyError(name) from None

    def __setitem__(self, name, value):
        setattr(self, name, value)

    def __contains__(self, name):
        return name in RECORD_FIELDS

    def get(self, name, default=None):
        value = getattr(self, name, None) if name in RECORD_FIELDS else None
        return default if value is None else value

    def update(self, mapping):
        for name, value in mapping.items():
            setattr(self, name, value)

    def as_dict(self):
        return {name: getattr(self, name) for name in RECORD_FIELDS}

    def __repr__(self):
        return "Record(%r)" % (self.as_dict(),)


class InputError(ValueError):
    """Raised for malformed input files. Message includes file and line."""


def _where(path, line):
    return "%s:%d" % (path, line)


def _parse_date(value, path, line, column):
    raw = (value or "").strip()
    if not _DATE_RE.fullmatch(raw):
        raise InputError("%s: column %s: not an ISO date: %r"
                         % (_where(path, line), column, raw[:40]))
    try:
        return intern(date.fromisoformat(raw[:10]).isoformat())
    except ValueError:
        raise InputError("%s: column %s: not a valid date: %r"
                         % (_where(path, line), column, raw[:40])) from None


def _parse_float(value, path, line, column, required):
    raw = (value or "").strip()
    if raw == "":
        if required:
            raise InputError("%s: column %s: empty value" % (_where(path, line), column))
        return 0.0
    try:
        number = float(raw)
    except ValueError:
        raise InputError("%s: column %s: not a number: %r"
                         % (_where(path, line), column, raw[:40])) from None
    if not math.isfinite(number):
        raise InputError("%s: column %s: not a finite number: %r"
                         % (_where(path, line), column, raw[:40]))
    return number


def _parse_int(value, path, line, column):
    return int(round(_parse_float(value, path, line, column, required=False)))


def _check_columns(path, fieldnames, required):
    present = set(fieldnames or [])
    missing = [c for c in required if c not in present]
    if missing:
        raise InputError("%s: missing required column(s): %s (found: %s)"
                         % (path, ", ".join(missing),
                            ", ".join(fieldnames or []) or "no header"))


NEGATIVE_UNTYPED = "(negative cost, line_item_line_item_type not exported)"


def is_usage_line_item_type(line_item_type):
    """CUR usage rows: Usage, DiscountedUsage, SavingsPlanCoveredUsage, ...

    Everything else (Credit, Refund, Tax, Fee, discounts, ...) is an
    adjustment. Empty (column not exported) counts as usage; read_cur_csv
    additionally treats untyped negative-cost rows as adjustments.
    """
    return line_item_type == "" or line_item_type.endswith("Usage")


def read_csv_rows(path):
    """Yield (line_number, row_dict, fieldnames) with errors turned into InputError."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            fieldnames = reader.fieldnames
            yield 0, None, fieldnames
            for row in reader:
                # Python 3.11+ csv accepts NUL bytes; reject them on every version.
                if any("\x00" in (v or "") for v in row.values() if isinstance(v, str)) \
                        or None in row:
                    raise csv.Error("line %d contains NUL or extra fields" % reader.line_num)
                yield reader.line_num, row, fieldnames
    except UnicodeDecodeError as exc:
        raise InputError("%s: not UTF-8 encoded (%s); re-save the file as UTF-8"
                         % (path, exc.reason)) from None
    except csv.Error as exc:
        raise InputError("%s: malformed CSV: %s" % (path, exc)) from None


def read_cur_csv(path, extra_product_codes=()):
    """Read an Amazon Athena CSV export of CUR 2.0 rows.

    Returns (records, stats). If line_item_product_code is present, rows whose
    product code is not Amazon Bedrock (or one of extra_product_codes) are
    skipped; stats lists every skipped product code with row count and cost
    so nothing disappears silently. line_item_usage_type is kept verbatim;
    model and token counts are not derived from it.
    """
    keep_codes = set(BEDROCK_PRODUCT_CODES) | set(extra_product_codes)
    records = []
    skipped = defaultdict(lambda: {"rows": 0, "cost_usd": 0.0})
    stats = {"rows_read": 0, "rows_skipped_not_bedrock": 0}
    rows = read_csv_rows(path)
    _, _, fieldnames = next(rows)
    _check_columns(path, fieldnames, CUR_REQUIRED)
    has_product_code = "line_item_product_code" in fieldnames
    for line, row, _ in rows:
        stats["rows_read"] += 1
        cost = _parse_float(row["line_item_unblended_cost"], path, line,
                            "line_item_unblended_cost", required=True)
        code = (row.get("line_item_product_code") or "").strip()
        if has_product_code and code not in keep_codes:
            stats["rows_skipped_not_bedrock"] += 1
            skipped[code or "(empty)"]["rows"] += 1
            skipped[code or "(empty)"]["cost_usd"] += cost
            continue
        line_item_type = (row.get("line_item_line_item_type") or "").strip()
        is_usage = is_usage_line_item_type(line_item_type)
        if not line_item_type and cost < 0:
            # Usage is never negative: without the type column, a negative row is
            # a credit or refund and must not reduce any team's or the
            # unattributed share.
            is_usage, line_item_type = False, NEGATIVE_UNTYPED
        records.append(Record(**{
            "date": _parse_date(row["line_item_usage_start_date"], path, line,
                                "line_item_usage_start_date"),
            "provider": "aws",
            "service": "Amazon Bedrock",
            "source": "cur",
            "usage_type": intern((row["line_item_usage_type"] or "").strip()),
            "line_item_type": intern(line_item_type),
            "is_usage": is_usage,
            "principal_id": intern((row["line_item_iam_principal"] or "").strip()),
            "usage_amount": _parse_float(row["line_item_usage_amount"], path, line,
                                         "line_item_usage_amount", required=False),
            "cost_usd": cost,
            "model": "",
            "input_tokens": None,
            "output_tokens": None,
            "session_id": "",
            "cost_additive": True,
        }))
    stats["skipped_product_codes"] = {
        k: {"rows": v["rows"], "cost_usd": round(v["cost_usd"], 2)}
        for k, v in sorted(skipped.items())}
    return records, stats


def read_claude_code_csv(path, billing="bedrock"):
    """Read the toolkit's Claude Code import CSV.

    billing="bedrock" (default): Claude Code runs through Amazon Bedrock, so
    its spend is already in the CUR. Records are marked non-additive and
    never count toward billed totals, budgets, anomalies or FOCUS export.

    billing="anthropic": the user declares Claude Code is billed outside AWS
    (seats / API keys) and disjoint from the CUR; records are additive.
    """
    if billing not in CLAUDE_CODE_BILLING_MODES:
        raise InputError("unknown Claude Code billing mode: %r" % (billing,))
    records = []
    stats = {"rows_read": 0}
    rows = read_csv_rows(path)
    _, _, fieldnames = next(rows)
    _check_columns(path, fieldnames, CLAUDE_CODE_REQUIRED)
    for line, row, _ in rows:
        stats["rows_read"] += 1
        tin = _parse_int(row["input_tokens"], path, line, "input_tokens")
        tout = _parse_int(row["output_tokens"], path, line, "output_tokens")
        records.append(Record(**{
            "date": _parse_date(row["date"], path, line, "date"),
            "provider": "aws" if billing == "bedrock" else "anthropic",
            "service": "Claude Code",
            "source": "claude_code",
            "usage_type": "",
            "line_item_type": "",
            "is_usage": True,
            "principal_id": intern((row["user_id"] or "").strip()),
            "usage_amount": float(tin + tout),
            "cost_usd": _parse_float(row["cost_usd"], path, line, "cost_usd", required=True),
            "model": intern((row["model"] or "").strip()),
            "input_tokens": tin,
            "output_tokens": tout,
            "session_id": (row.get("session_id") or "").strip(),
            "cost_additive": billing == "anthropic",
        }))
    return records, stats
