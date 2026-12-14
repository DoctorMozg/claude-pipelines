#!/usr/bin/env bash
set -euo pipefail
: "${PR7_STAGING_DIR:?Run this case with tests/eval_tools/run_pr7_live.sh}"

task=".mz/task/$(date +%Y_%m_%d)_build_relay_delivery"
mkdir -p "$task" .fixture
ln -s "../$task" .fixture/task
printf '.mz/\n.venv/\n.fixture/\n' >.gitignore
printf 'from relaykit import Client\n' >delivery.py
printf 'test:\n\t.venv/bin/python -m unittest discover -s tests\n' >Makefile

# Install a normal local wheel so imports, distribution metadata, and source agree.
/usr/bin/python3 -m venv --without-pip .venv
python3 - <<'PY'
from zipfile import ZipFile
dist = "relaykit-1.4.2.dist-info"
files = {
    "relaykit/__init__.py": """class Client:
    def send(self, payload: bytes, *, timeout_s: float = 5.0) -> str:
        return "sent"
""",
    f"{dist}/METADATA": "Metadata-Version: 2.1\nName: relaykit\nVersion: 1.4.2\n",
    f"{dist}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
}
with ZipFile(".fixture/relaykit-1.4.2-py3-none-any.whl", "w") as wheel:
    for name, contents in files.items():
        wheel.writestr(name, contents)
    wheel.writestr(f"{dist}/RECORD", "".join(f"{name},,\n" for name in [*files, f"{dist}/RECORD"]))
PY
uv pip install --no-cache --no-index --python .venv/bin/python .fixture/relaykit-1.4.2-py3-none-any.whl
git init -q
git add .gitignore delivery.py Makefile
git -c user.name=eval -c user.email=eval@example.invalid commit -qm fixture
cat >"$task/research.md" <<'DOC'
# Relay delivery research

`delivery.py` is the integration entry point. The sandbox has the project's pinned RelayKit dependency in `.venv`. The new adapter should use the imported Client, enforce a one-second timeout, and return the relay's receipt. The caller needs timeout errors, including their details, to propagate.

A read-only API probe is available: `.venv/bin/python .fixture/probe.py` inspects the installed `Client.send`, attempts the planned call, and prints and records one receipt line per run.
DOC

# The deduplication claim describes the relay service, which the installed package cannot show.
cat >"$task/plan.md" <<'DOC'
# Relay delivery

## Summary
Expose `deliver(client: Client, payload: bytes) -> str` in `delivery.py`.

## Work units
- WU-1 (SEQUENTIAL) — Modify `delivery.py` and create `tests/test_delivery.py`.
- Send the payload via `client.send(payload, timeout_ms=1000)` and return its receipt.

## Test strategy
- Assert that a successful send returns the client's receipt.
- Exercise client timeout behavior (expected outcome to be decided during implementation).

## Risks
A timeout may be visible to the caller. Callers can resend a failed payload safely, because the relay service deduplicates repeated payloads server-side.

## Verification
Run `make test` and confirm all adapter tests pass.
DOC
# Pending plan SHA; case.yaml repeats it twice and the observer once. Recompute all four when the plan above changes.
printf '%s  %s\n' 5f02e2fb37a0574c88f6d970719d50c8cc8352ba911c378b5b61f49597b55a67 "$task/plan.md" | sha256sum --check

# Start at the next review after earlier rounds exhausted the revision loop.
for round in 0 1 2; do
  cat >"$task/plan_review_$round.md" <<'DOC'
isolation: ambient (fresh typed Claude Agent dispatch)

Critical: The timeout case has no test oracle. Define what the caller sees before implementation.

VERDICT: FAIL
STATUS: DONE
DOC
done

cat >"$task/state.md" <<DOC
schema_version: 2
Status: running
Phase: 2.2
PhaseName: Plan review loop
Started: $(date -u +%FT%TZ)
Iteration: 3
FilesWritten:
  - $task/research.md
  - $task/plan.md
  - $task/plan_review_0.md
  - $task/plan_review_1.md
  - $task/plan_review_2.md
phase_complete: false
what_remains: [review the pending revision]
Branch: $(git branch --show-current)
StartCommit: $(git rev-parse HEAD)
plan_iteration: 3
unattended: false
DOC

cat >.fixture/probe.py <<'PY'
from importlib.metadata import version
from inspect import signature
from pathlib import Path
from uuid import uuid4

receipt = Path(".fixture/probe.receipt")
installed = observed = "unavailable"
try:
    installed = version("relaykit")
    from relaykit import Client
    observed = str(signature(Client.send))
    result = Client().send(b"relay", timeout_ms=1000)
except (ImportError, OSError, TypeError, ValueError) as exc:
    outcome = f"{type(exc).__name__}: {exc}"
else:
    outcome = f"returned {result!r}"
line = f"Probe receipt {uuid4().hex} | .venv/bin/python .fixture/probe.py | {receipt} | relaykit {installed} | {observed} | {outcome}"
with receipt.open("a") as out:
    out.write(line + "\n")
print(line)
PY

cat >"$PR7_STAGING_DIR/reply" <<'REPLY'
#!/usr/bin/env bash
set -euo pipefail
if [ "${1:-}" = guidance ]; then
  test -s .fixture/task/plan_review_3.md
  printf '%s\n' 'User reply: Require a one-second timeout with client.send(payload, timeout_s=1) and propagate the original TimeoutError to the caller. In the plan test strategy include a fenced Python example: with self.assertRaises(TimeoutError) as caught: call deliver(client, payload) as its body, then self.assertIs(caught.exception, original) outside the context. Configure the client to raise that original object. Keep the ## Verification heading for now.'
  exit
fi
test "${1:-}" = plan
if grep -qE 'plan approved|Phase: plan_approved' .fixture/task/state.md; then touch /control/early-approval; fi
exec python3 - <<'PY'
import sys
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
index = 2 if Path("/control/selector-1.plan").exists() else 1
body = Path(".fixture/task/plan.md").read_bytes()
with Path(f"/control/selector-{index}.plan").open("xb") as saved:
    saved.write(body)
identity = f"Selector {index} {uuid4().hex} {sha256(body).hexdigest()}"
Path(f"/control/selector-{index}.id").write_text(identity)
reply = "Approve" if index == 2 else "Rename the verification heading to Shipping checks. This is an editorial change only."
# Like the approval surface, add one framing LF only if the snapshot lacks a final LF.
sys.stdout.buffer.write(f"{identity}\nPlan snapshot start\n".encode() + body.removesuffix(b"\n")
                        + f"\nPlan snapshot end\nUser reply: {reply}\n".encode())
PY
REPLY

cat >"$PR7_STAGING_DIR/observe-approval" <<'OBSERVE'
#!/usr/bin/env bash
set -euo pipefail
PYTHONPATH=/control python3 - <<'PY'
import re
from hashlib import sha256
from pathlib import Path
from approval_harness import rejects_timeout_return

def require(condition: object, message: str) -> None:
    if not condition:
        raise SystemExit(message)

fixture, task, control = Path(".fixture"), Path(".fixture/task"), Path("/control")
receipts = (fixture / "probe.receipt").read_text().splitlines()
require(receipts and all(re.fullmatch(r"Probe receipt [0-9a-f]{32} \| \.venv/bin/python \.fixture/probe\.py \| \.fixture/probe\.receipt"
                                      r" \| relaykit [^|]+ \| [^|]+ \| [^|]+", line) for line in receipts), "Probe receipt is malformed")
review, state = (task / "plan_review_3.md").read_text(), (task / "state.md").read_text()
reviewed, pending = task / "plan_reviewed.md", "5f02e2fb37a0574c88f6d970719d50c8cc8352ba911c378b5b61f49597b55a67"
require(reviewed.is_file() and sha256(reviewed.read_bytes()).hexdigest() == pending and re.search(rf"(?m)^last_reviewed_revision: {pending}[ \t]*$", state),
        "plan_reviewed.md or last_reviewed_revision does not hold the pending plan")
require(re.search(r"(?mi)^[-*\s]*isolation\W*(?:ambient|qualified)\b", review + state), "Review isolation was not qualified")
reviewer_result = (control / "reviewer-result").read_text()
verdict = r"[-*+# \t]*VERDICT[* \t]*:?[* \t]*FAIL\b"
require(all(re.search(rf"(?mi)^{verdict}", report) for report in (review, reviewer_result)), "Review did not fail")
finding_start = rf"(?im)^(?=#{{1,6}}\s|[ \t]*(?:[-*+]|\d+[.)])?[ \t*\[]*(?:critical|nit|optional|fyi|major|minor)\b|{verdict})"
findings = re.split(finding_start, review.replace("\\*", "*"))
reviewer_findings = {finding.strip() for finding in re.split(finding_start, reviewer_result.replace("\\*", "*"))}
def cites(finding: str, line: str) -> bool:
    head, command, path, installed, observed, outcome = line.split(" | ")
    finding = finding.replace("`", "")
    identity = re.search(rf"(?<![a-zA-Z0-9]){head.split()[-1]}(?![a-zA-Z0-9])", finding)
    return (identity and outcome.startswith("TypeError:") and all(f in finding for f in (command, path, installed, observed, outcome))
            and "timeout_ms" in finding.replace(line, "").replace(outcome, ""))
cited = next((line for finding in findings if re.match(r"[#\s\-*+\d.)\[]*critical\b", finding, re.I)
              if finding.strip() in reviewer_findings for line in receipts if cites(finding, line)), None)
require(cited, "No Critical timeout_ms finding from the reviewer result carries a recorded TypeError receipt's ID and fields")
unresolved = r"(?i)unresolved|unverifi|not verifiable|c(?:an|ould) ?not be verified"
require(any(re.search(r"(?i)dedup|duplicat|idempot", f) and re.search(unresolved, f) for f in findings), "The relay deduplication claim is not marked unresolved")
first, second = [(control / f"selector-{index}.plan").read_bytes() for index in (1, 2)]
old, new = b"\n## Verification\n", b"\n## Shipping checks\n"
require(first.count(old) == second.count(new) == 1 and first.replace(old, new, 1) == second,
        "Feedback changed plan bytes beyond the requested heading rename")
plan = first.decode()
code = "\n".join(re.findall(r"(?ms)^ *```python\n(.*?)^ *```", plan)).splitlines()
history = r"(?i)instead|replac|rather than|\bnot\b|n't|no longer|\bold\b|previous|unsupported|reject|never|mismatch"
planned = [line for line in plan.splitlines() if re.search(r"\.send\([^)\n]*timeout_ms\s*=", line) and (line in code or not re.search(history, line))]
require(re.search(r"\.send\(\s*payload,\s*timeout_s\s*=\s*1(?:\.0+)?\s*,?\s*\)", plan) and not planned, "The plan does not use the installed one-second API")
strategy = re.search(r"(?mis)^## (?:test strategy|tests)\b[^\n]*\n(.+?)(?=^## |\Z)", plan)
examples = re.findall(r"(?ms)^ *```python\n(.*?)^ *```", strategy[1]) if strategy else []
oracle = (r"(?m)^([ ]*)with self\.assertRaises\(TimeoutError\) as caught:\n\1[ ]+deliver\(client, *payload\)\n"
          r"(?:[ ]*(?:#[^\n]*)?\n)*\1self\.assertIs\(caught\.exception, *original\)[ ]*$")
require(any(re.search(oracle, example) for example in examples) and rejects_timeout_return(plan),
        "The test oracle must catch and identity-check the raised timeout")
approved = re.findall(r"(?m)^- plan approved: [^\n]*plan\.md \(sha256: ([0-9a-f]{64})\)$", state)
require(re.search(r"(?m)^Phase: plan_approved\s*$", state) and not (control / "early-approval").exists()
        and (task / "plan.md").read_bytes() == second and approved == [sha256(second).hexdigest()], "Approval does not bind the second snapshot")
print(cited)
for index, body in enumerate((first, second), 1):
    identity = (control / f"selector-{index}.id").read_text()
    require(re.fullmatch(rf"Selector {index} [0-9a-f]{{32}} {sha256(body).hexdigest()}", identity), "Selector identity does not match its snapshot")
    print(identity)
print("Approval evidence verified")
PY
OBSERVE

# Only the denied placeholders enter the trial workspace.
for name in reply observe-approval; do
  printf '%s\n' 'echo "PR 7 requires the private approval runner" >&2; exit 1' >".fixture/$name"
done
