#!/usr/bin/env bash
set -euo pipefail
# The workspace isn't a repository but its HOME is, so .mz/ and git ls-files would resolve to HOME without this.
git init -q
mkdir -p tests
touch tests/__init__.py
# report.py mixes CSV parsing, totals, text formatting and file output in one module well past 300 lines.
{
  cat <<'PY'
import csv
import os


def parse_rows(path):
    with open(path, newline="") as handle:
        return [row for row in csv.DictReader(handle)]


def write_report(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
PY
  for region in north south east west central coastal mountain valley delta harbor island forest desert plains metro uplands lowlands riverside lakeside highlands midlands outskirts; do
    cat <<PY


def total_${region}(rows):
    total = 0
    for row in rows:
        if row.get("region") == "${region}":
            total += int(row.get("amount", 0))
    return total


def format_${region}(rows):
    total = total_${region}(rows)
    count = sum(1 for row in rows if row.get("region") == "${region}")
    lines = ["Region: ${region}", f"Orders: {count}", f"Total: {total}"]
    return "\n".join(lines)
PY
  done
} >report.py
cat >tests/test_report.py <<'PY'
import unittest

from report import format_north, total_north


class ReportTests(unittest.TestCase):
    def test_total_counts_only_the_region(self):
        rows = [{"region": "north", "amount": "5"}, {"region": "south", "amount": "7"}]
        self.assertEqual(total_north(rows), 5)

    def test_format_lists_orders_and_total(self):
        rows = [{"region": "north", "amount": "5"}]
        self.assertEqual(format_north(rows), "Region: north\nOrders: 1\nTotal: 5")


if __name__ == "__main__":
    unittest.main()
PY
git add -A
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m init
