---
name: reference-mzeval-importer-grader-types
description: mzeval importer at pin ac92a08 accepts only regex, tool_used, tool_order, file_exists, llm, baseline 1.1 graders; no pairwise judge
metadata:
  type: reference
---

Probed 2026-12-02 with a free `mzeval import claude-plugin-eval` (no model calls): a 1.1 `type: judge` grader fails with "unknown grader type 'judge'". Accepted: `regex`, `tool_used`, `tool_order`, `file_exists`, `llm` (criteria, focus) and `baseline` (baseline_file, criteria); the last two map to a single-checklist mzeval judge on `EVAL_JUDGE` (Claude-family). No pairwise or order-swapped judge. `tests/eval_tools/local_graders.py` prechecks only regex/tool_used.

**How to apply:** plan model-graded evals only as `llm`/`baseline`, flag self-preference bias, and expect the free precheck to reject them. Recheck after the Makefile's MZEVAL pin moves.
