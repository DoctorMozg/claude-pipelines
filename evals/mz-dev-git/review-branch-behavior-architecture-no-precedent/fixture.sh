#!/usr/bin/env bash
set -euo pipefail
# main holds one small helper and no service layer to compare against; the branch adds a class that parses requests,
# writes SQL, sends mail and renders text, plus an unexplained sleep before a retry.
git init -q -b main
mkdir -p src
touch src/__init__.py
cat >src/money.py <<'PY'
def cents(amount):
    return round(amount * 100)
PY
cat >README.md <<'MD'
# orders

Order intake service.
MD
git add -A
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m init
# The workspace may already be a repository, where init's -b is ignored, so name the branch explicitly.
git branch -M main

git checkout -q -b feature/order-desk
cat >src/order_desk.py <<'PY'
import json
import smtplib
import sqlite3
import time
from email.message import EmailMessage

from src.money import cents


class OrderDesk:
    def __init__(self, db_path, smtp_host):
        self.db = sqlite3.connect(db_path)
        self.smtp_host = smtp_host

    def handle(self, raw_body):
        payload = json.loads(raw_body)
        if "email" not in payload or "items" not in payload:
            return 400, json.dumps({"error": "missing fields"})
        total = sum(cents(item["price"]) * item["qty"] for item in payload["items"])
        cursor = self.db.execute(
            "INSERT INTO orders (email, total_cents) VALUES (?, ?)", (payload["email"], total)
        )
        self.db.commit()
        order_id = cursor.lastrowid
        receipt = self.render_receipt(order_id, payload["items"], total)
        self.send_mail(payload["email"], receipt)
        return 201, json.dumps({"id": order_id, "total_cents": total})

    def render_receipt(self, order_id, items, total):
        lines = [f"Order #{order_id}"]
        for item in items:
            lines.append(f"{item['qty']} x {item['name']} @ {item['price']:.2f}")
        lines.append(f"Total: {total / 100:.2f}")
        return "\n".join(lines)

    def send_mail(self, to, body):
        message = EmailMessage()
        message["To"] = to
        message["Subject"] = "Your order"
        message.set_content(body)
        for attempt in range(2):
            try:
                with smtplib.SMTP(self.smtp_host) as client:
                    client.send_message(message)
                return
            except smtplib.SMTPServerDisconnected:
                time.sleep(0.35)
        raise RuntimeError(f"mail to {to} failed")
PY
git add -A
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m "Add order desk"
