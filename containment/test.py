from dataclasses import dataclass, field
from typing import Dict, Optional, List
import re
from datetime import datetime


# ---------- Basic Data Structures ----------

@dataclass
class Interval:
    """One-dimensional interval [lo, hi]. None means unbounded."""
    lo: Optional[str] = None
    hi: Optional[str] = None

    def contains(self, other: "Interval") -> bool:
        """
        Check whether this interval fully contains another interval.
        (Here we compare strings directly; dates should already be normalized
         into ISO format strings before comparison.)
        """
        if self.lo is not None and other.lo is not None and other.lo < self.lo:
            return False
        if self.hi is not None and other.hi is not None and other.hi > self.hi:
            return False
        return True


@dataclass
class Query:
    """Simplified parsed query representation: single table + interval predicates per column."""
    table: str
    predicates: Dict[str, Interval] = field(default_factory=dict)


@dataclass
class CoverageInterval:
    """
    An entry in the coverage table:
    For a given table and column, the data within [lo, hi] is fully complete in the local cache.
    """
    table: str
    column: str
    lo: Optional[str] = None
    hi: Optional[str] = None

    def contains_interval(self, iv: Interval) -> bool:
        outer = Interval(lo=self.lo, hi=self.hi)
        return outer.contains(iv)


# ---------- Utility Functions ----------

def normalize_literal(val: str) -> str:
    """
    Normalize literal values into comparable strings:
    - remove quotes
    - if it parses as a date, convert into unified 'YYYY-MM-DD HH:MM:SS'
    - otherwise return as-is (e.g., number strings)
    """
    val = val.strip()

    # Remove surrounding quotes
    if (val.startswith("'") and val.endswith("'")) or (
        val.startswith('"') and val.endswith('"')
    ):
        val = val[1:-1]

    # Try date parsing
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(val, fmt)
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass

    return val


def parse_simple_sql(sql: str) -> Query:
    """
    A very simplified SQL parser for demo purposes:
    - Only supports single-table queries: FROM table
    - WHERE supports only AND-connected atomic comparisons
    - Supported atomics: col = / > / >= / < / <= constant
    - Does NOT support BETWEEN / OR / subqueries / functions
    """
    s = sql.strip().rstrip(";")

    # Find FROM table name
    m = re.search(r"from\s+([a-zA-Z_][\w]*)", s, re.IGNORECASE)
    if not m:
        raise ValueError("Cannot find FROM table in SQL")
    table = m.group(1)

    # Extract WHERE clause
    where_match = re.search(r"where\s+(.+)$", s, re.IGNORECASE)
    preds: Dict[str, Interval] = {}

    if where_match:
        where = where_match.group(1)

        # Remove any trailing GROUP BY / ORDER BY
        where = re.split(
            r"\bgroup\s+by\b|\border\s+by\b", where, flags=re.IGNORECASE
        )[0]

        # Split atomic predicates by AND
        parts = re.split(r"\s+AND\s+", where, flags=re.IGNORECASE)
        for p in parts:
            p = p.strip()
            # pattern: col op value
            m = re.match(r"([a-zA-Z_][\w]*)\s*(>=|<=|>|<|=)\s*(.+)", p)
            if not m:
                continue
            col, op, val = m.group(1), m.group(2), normalize_literal(m.group(3))
            iv = preds.get(col, Interval())

            if op == "=":
                # equality collapses interval to a single point
                if iv.lo is None or val > iv.lo:
                    iv.lo = val
                if iv.hi is None or val < iv.hi:
                    iv.hi = val
            elif op in (">", ">="):
                if iv.lo is None or val > iv.lo:
                    iv.lo = val
            elif op in ("<", "<="):
                if iv.hi is None or val < iv.hi:
                    iv.hi = val

            preds[col] = iv

    return Query(table=table, predicates=preds)


# ---------- Query Containment ----------

def query_contained(inner: Query, outer: Query) -> bool:
    """
    Determine whether query `inner` is semantically contained in query `outer`:
    - Only supports: single-table + interval predicates
    - Tables must match
    - For each column, outer's interval must be equal or wider than inner's
    """
    if inner.table.lower() != outer.table.lower():
        return False

    for col, iv_inner in inner.predicates.items():
        iv_outer = outer.predicates.get(col)
        if not iv_outer:
            # outer has no predicate on this column → treated as full domain
            continue
        if not iv_outer.contains(iv_inner):
            return False

    return True


# ---------- Local Cache Coverage Checking ----------

def is_query_fully_covered(q: Query, coverage: List[CoverageInterval]) -> bool:
    """
    Determine whether a query is fully covered by local cache coverage entries.
    For each column predicate:
        - There must exist at least one coverage interval that fully contains it.
    (Simplified version: does not perform union/merge of multiple intervals.)
    """
    for col, iv in q.predicates.items():
        relevant = [
            c
            for c in coverage
            if c.table.lower() == q.table.lower()
            and c.column.lower() == col.lower()
        ]
        if not relevant:
            return False
        if not any(c.contains_interval(iv) for c in relevant):
            return False
    return True


# ---------- Example ----------

if __name__ == "__main__":
    sql_small = "SELECT * FROM orders WHERE date >= '2025-01-10' AND date <= '2025-01-20'"
    sql_big   = "SELECT * FROM orders WHERE date >= '2025-01-01' AND date <= '2025-01-31'"
    sql_overlap = "SELECT * FROM orders WHERE date >= '2025-01-15' AND date <= '2025-02-01'"

    q_small = parse_simple_sql(sql_small)
    q_big = parse_simple_sql(sql_big)
    q_overlap = parse_simple_sql(sql_overlap)

    print("q_small:", q_small)
    print("q_big  :", q_big)
    print("q_overlap:", q_overlap)
    print()

    print("q_small ⊆ q_big   ?", query_contained(q_small, q_big))      # True
    print("q_big   ⊆ q_small ?", query_contained(q_big, q_small))      # False
    print("q_small ⊆ q_overlap?", query_contained(q_small, q_overlap)) # False
    print()

    # Coverage example: local cache fully covers 2025-01-01 ~ 2025-01-31
    coverage_list = [
        CoverageInterval(
            table="orders",
            column="date",
            lo="2025-01-01 00:00:00",
            hi="2025-01-31 00:00:00",
        )
    ]

    print("q_small fully covered?  ", is_query_fully_covered(q_small, coverage_list))   # True
    print("q_big   fully covered?  ", is_query_fully_covered(q_big, coverage_list))     # True
    print("q_overlap fully covered?", is_query_fully_covered(q_overlap, coverage_list)) # False
