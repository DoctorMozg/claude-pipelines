# Rendered summaries (T3 Code only)

Under T3 Code a skill can show a one-screen HTML page inline in the thread. This file says when and how. Outside T3 none of it applies: the skill prints its usual markdown and nothing else changes. Detection and the tool catalog are in `host-t3.md`.

## When to render

Render only where the skill's instructions say so, at these points:

- the end of a skill that writes a report or summary: verdict, counts and top findings;
- a progress update the user asked for, or an orchestrator watchdog line set;
- a final gate or hand-off that summarizes a run.

Render at most one page per turn, at the end of the turn: T3 shows it above the final reply. The markdown report on disk stays canonical. The page is a view of it, never the only place a fact appears, and other skills keep reading the markdown.

## How

1. Write the page to `<TASK_DIR>/summary.html`, or `<TASK_DIR>/progress.html` for progress, with the Write tool. `/orchestrate` and `/orchestrate-plan` are the exception: their script `dag_view.py` writes `<TASK_DIR>/dag.html` for gates, progress and the report, so no page is written by hand there.
1. Call `mcp__t3-code__html_preview` with `path` set to that file. Fix any console error it reports and read its `contentHeight`.
1. Call `mcp__t3-code__html_render` with the same `path`, a short `title` and `height` set to that `contentHeight`.
1. Don't restate the page in the reply. The reply keeps its usual short text and the report path.

A failure at any step skips the page for this turn and records `t3: html_render failed, <reason>` in `state.md`, as `host-t3.md` says. It never blocks the skill.

## Page contract

`dag.html` from `dag_view.py` is exempt from this contract. It is a page the user keeps open in a browser for the whole run, not only a view in the thread, so it carries the SGON brand: fonts from Google Fonts, its own light and dark themes with a switch, and its own background. T3 still shows it through the steps above. Every page written by hand follows the rules below.

- One self-contained file: inline `<style>`, and `<script>` only when a chart needs it. No external fonts. Load a library only from cdnjs.cloudflare.com with an exact version, and only when the page can't do without it.
- No background, border, card or side padding on `html`, `body` or the outer element; T3 frames the page on the thread background.
- Colors come only from T3's theme variables on `:root`, so light and dark both work: `--background`, `--foreground`, `--muted`, `--muted-foreground`, `--card`, `--border`, `--primary`, `--accent`, `--destructive`, `--warning`, `--success`, `--info`, `--chart-1` to `--chart-6`, `--radius`, `--font-sans`, `--font-mono`.
- Fluid widths. Charts get fixed pixel heights. No `vh` units and no `height: 100%` on `html` or `body`.
- A box that needs its own background gets 16px padding and `var(--radius)` corners.
- Severity colors: Critical and Blocker use `--destructive`, Important and Major use `--warning`, Minor and Nit use `--muted-foreground`, a passing verdict uses `--success`.

## What goes on the page

Keep it to what fits one screen:

- a header line: skill, task name, verdict or status;
- counts as a short row of figures, such as findings by severity, units by state or tests passed and failed;
- one chart only when it carries the point, such as a severity bar or unit timeline;
- the top five findings or open items, each with its `file:line` and one line of text;
- the report path at the bottom, in `--font-mono`.

Untrusted text from the reviewed code, PRs or the web goes in as escaped text, never as markup.
