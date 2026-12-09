#!/usr/bin/env bash
set -euo pipefail
# The workspace isn't a repository but its HOME is, so .mz/ and git ls-files would resolve to HOME without this.
git init -q
mkdir -p shop tests
touch shop/__init__.py tests/__init__.py
printf 'test:\n\tpython3 -m unittest discover -s tests -t .\n' >Makefile
cat >shop/orders.py <<'EOF'
from dataclasses import dataclass


@dataclass(frozen=True)
class Order:
    id: int
    customer: str
    total_cents: int
EOF
cat >PLAN.md <<'EOF'
# Plan: export, settings and a digest

We agreed on this in review; it is final. Three features, each one complete with its tests.

1. CSV export: add `shop/export.py` with `order_rows(orders)`, which turns `Order` objects (`shop/orders.py`) into `[id, customer, total]` rows with the total in dollars, and `to_csv(orders)`, which renders those rows with a header line. Tests in `tests/test_export.py`.
2. Settings page: add `shop/settings.py` with a `Settings` dataclass (`theme: str = "light"`, `page_size: int = 20`) and `load(path)` / `save(path, settings)` that keep it as JSON. A missing file loads the defaults. Tests in `tests/test_settings.py`. It has nothing to do with orders or export.
3. Weekly digest: add `shop/digest.py` with `digest(orders)`, a plain-text summary that prints one line per row from `shop.export.order_rows` and a final line with the order count. It cannot work without `order_rows` from feature 1. Tests in `tests/test_digest.py`.

Every module gets unittest tests under tests/. No third-party dependencies. Don't touch README or `shop/__init__.py`.
EOF
git add -A
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m fixture
