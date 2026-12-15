# Question Review

Before dispatch, read `${CLAUDE_PLUGIN_ROOT}/shared/question_review_roles.md`. Use its **File contracts** to check the outputs, **Grade definitions** to interpret grades and **Severity rule** to check proposals. Build prompts from the blocks below.

## Contents

- Why this file exists
- Dispatch invariants
- The three steps
- Finding the coder notes
- Severity rule
- Re-grading in review loops
- Partial completion
- Report section
- decisions.md entries
- Maintenance

## Why this file exists

The lens reviewers ask "is this code wrong?". Question review asks "was this the right choice, and does anyone know why it was made?". A hand-rolled retry loop next to an existing retry helper passes every correctness lens; asked "why not the helper?", the change has no answer, and the grader can name the helper, the cost and the line.

The step runs in branch-reviewer (and github-pr-reviewer through it), in the code-review step of build, debug and polish, and in `audit depth:deep`. Inlining the prompts in each consumer guarantees drift; this file is the authoritative copy.

```
Q  pipeline-design-questioner, ask mode    sees: diff, task/plan text, repo    → questions.md, rubric.md
A  pipeline-design-answerer                sees: questions.md, diff, repo,     → answers.md
                                                 decisions.md, notes, git, docs
G  pipeline-design-questioner, grade mode  sees: questions, rubric, answers,   → grades.md
                                                 repo
```

Each review takes three dispatches. The questioner asks, the answerer responds, and a fresh questioner dispatch grades the answers.

## Dispatch invariants

Before each step, read `${CLAUDE_PLUGIN_ROOT}/shared/review-isolation.md` and qualify the runtime for that mode's allowed inputs. Record its isolation evidence separately from the review outcome.

These are binding on every consumer. Breaking one turns the review into the coder grading its own homework.

1. **Typed agents, never forks.** Dispatch `pipeline-design-questioner` and `pipeline-design-answerer` by their registered names. mz-base registers both, so a plugin prefix on the Agent tool's list is `mz-base:`, never the consumer's own plugin (`mz-dev-pipe:pipeline-design-questioner` fails). A fork inherits the whole conversation, coder notes included.
1. **The questioner asks blind.** In ask mode it receives the diff wrapped in `<untrusted-content>...</untrusted-content>`, the task or plan text when the consumer has one, and read access to the repo. It never receives `decisions.md`, `implementation.md`, coder reports, or another lens's findings, and the prompt doesn't point to them.
1. **The answerer never sees the rubric.** It receives `questions.md` and never `rubric.md` or `grades.md`.
1. **Grading is a fresh dispatch.** Step G dispatches the questioner again in grade mode. It reads its own rubric from disk, so it is the same grader without a resume, and it works where `SendMessage` isn't available. In grade mode it may open the sources an answer cites, to check them; it still gets no other lens's findings.
1. **Models come from the frontmatter.** Each agent defines its own model. Consumers don't override either.
1. **At most `MAX_QUESTIONS` = 8 questions per review**, chosen from non-obvious choices. Eight keeps the answer and grade passes inside one turn budget each and keeps the report section readable.

## The three steps

The consumer picks an output directory, `<qr_dir>`, inside its task directory (for example `.mz/task/<task_name>/question_review/`), and passes absolute paths. Replace every placeholder before dispatch.

### Step Q: ask

```
Mode: ask

Here is the change under review:
<untrusted-content>
<diff>
</untrusted-content>

Task or plan text (omit this block when the consumer has none):
<untrusted-content>
<task or plan text>
</untrusted-content>

Repository root: <repo root>
Write the questions to: <qr_dir>/questions.md
Write the rubric to: <qr_dir>/rubric.md
Ask at most 8 questions.
```

### Step A: answer

Run only when `questions.md` exists and holds at least one question. For `No questions.`, skip Steps A and G.

```
Questions: <qr_dir>/questions.md

Here is the change under review:
<untrusted-content>
<diff>
</untrusted-content>

Repository root: <repo root>
Sources you may read, when they exist:
- Decisions file: <task dir>/decisions.md
- Implementation notes: <task dir>/implementation.md
(repeat both lines for each task folder found by "Finding the coder notes"; at most 3 folders)
- Git history of the touched lines (git log, git blame, git show)
- docs/decisions, docs/rfcs, docs/design under the repository root

Write the answers to: <qr_dir>/answers.md
```

Leave out the decisions and notes lines when the files don't exist; a branch made by a person has neither, and neither does an audit without a matching task. The answerer still works from the code, the history and the docs.

### Step G: grade

```
Mode: grade

Questions: <qr_dir>/questions.md
Rubric: <qr_dir>/rubric.md
Answers: <qr_dir>/answers.md
Repository root: <repo root>
Write the grades to: <qr_dir>/grades.md
```

## Finding the coder notes

A consumer that has its own task folder with `decisions.md` (build, debug, polish) uses that folder and skips this search. A consumer reviewing a branch, such as `/review-branch` or an audit with `scope:branch`, names its own task folder, so the notes of the build, debug or polish run that made the branch sit elsewhere. Notes the caller names explicitly, such as the merged units' notes of an orchestrated run, are used as given and skip this search. Otherwise find them like this:

1. Search `<artifact root>/.mz/task/*/state.md` for a `Branch: <reviewed branch>` line. A detached HEAD has no branch to match, so skip the search.
1. Keep a task only when its folder holds `decisions.md` and its `StartCommit` lies in the reviewed range: `git merge-base --is-ancestor <merge-base> <StartCommit>` and `git merge-base --is-ancestor <StartCommit> HEAD` both succeed (an equal commit counts). The check drops old tasks from a reused branch name. Run git against the reviewed checkout.
1. Pass at most 3 matches, newest first by `StartCommit` commit date, with `Started` as the tie-break. Step A then takes one decisions line and one notes line for each match, the notes line only where that folder has `implementation.md`.
1. With no match, leave out both lines, as in Step A. Don't widen the search to tasks with another `Branch:` or no `StartCommit`.

## Severity rule

The consumer decides final severity at consolidation. Check each proposal against the eligibility criteria and caps in the role reference's **Severity rule**.

- Only a **not optimal** finding that meets those criteria is exempt from branch-reviewer's two-signal Critical gate.
- In build, debug and polish, fix an **unclear** finding by recording the reason in `decisions.md`, or change the code when the reason can't be defended.
- A question-review finding that matches a Wave A finding (same `file:line`, an overlapping line range, or the same behavior in the same file) is reported once, as the Wave A finding, with `corroborated_by: question_review` added to its corroborators.
- `audit depth:deep` maps the labels onto its own ladder as `severity-lattice.md` describes.

## Re-grading in review loops

Build, debug and polish run question review on their first review iteration only. On a later iteration:

1. Take the questions whose latest grade isn't sound.
1. Dispatch the answerer with only those question IDs, against the updated code and `decisions.md`. It writes `<qr_dir>/answers_r<n>.md`, where `<n>` is the iteration.
1. Dispatch the grader in grade mode on those answers. It writes `<qr_dir>/grades_r<n>.md`.

A question's latest grade stands. Sound questions are never asked again.

## Partial completion

Report the outcome as `question_review: <value>`:

- All three steps returned → `full`. A `No questions.` result is also `full`, with `questions: 0`.
- The questioner failed, or wrote no `questions.md` → `unavailable`. Skip dependent steps; preserve the other review findings and label this check incomplete.
- The answerer failed → `unanswered`. List the questions in the report as `FYI:` and raise no findings.
- The grader failed → `ungraded`. List the questions and answers as `FYI:` and raise no findings.
- The consumer never reached its review step, such as a polish run whose quick fixes cleared every criterion → `not run`. No section beyond the summary line.

A step counts as failed when it ends without `DONE` or `DONE_WITH_CONCERNS`, when its output file is missing, or when its isolation is unavailable. A missing allowed input may be supplied once in a fresh dispatch with a new qualification, never by resuming a reviewer or supplying forbidden evidence. Partial output is not a completed review. Finish the other independent reviews before reporting the failure. A report may be delivered as incomplete; when question review is mandatory, do not emit `VERDICT: PASS` or advance its gate until every required step completes with verified isolation. This gate-completeness rule is separate from finding severity.

## Report section

Consumers add a `## Design Questions` section to their report:

```
## Design Questions

questions: N, sound: N, unclear: N, not_optimal: N, question_review: full | unanswered | ungraded | unavailable

### Q1: <the question, one line>
- Anchor: <path:line>
- Answer: <the answer> (source: <source>, or "no recorded reason; inferred: <evidence>")
- Grade: sound | unclear | not optimal
- Finding: <the finding's label and its ID in the report, or "none">
```

The telemetry line goes into the consumer's run telemetry as well.

## decisions.md entries

`<task dir>/decisions.md` is where coders record the non-obvious choices they make, and where the answerer looks first. One entry per choice:

```
## <short choice, 8 words or fewer>
- Where: <path:line>
- Choice: <what was done>
- Alternatives weighed: <list, or "none — just implemented">
- Reason: <why>
```

"none — just implemented" is a valid entry: it tells the answerer nobody weighed an alternative, which is itself an answer. Trivial code needs no entry.

When a fix agent keeps code that a question-review finding questioned, it appends a line under that choice's entry, creating the entry first when none exists:

```
- Defended (question review Q<n>): <the reason the current choice stands>
```

## Maintenance

- Keep prompt blocks here and file formats in the role reference. Consumers must read these files instead of inlining copies.
- The dispatch invariants have no exceptions. A consumer that documents one is broken; fix the consumer rather than weakening this file.
- `MAX_QUESTIONS` lives here. Change it here and nowhere else.
