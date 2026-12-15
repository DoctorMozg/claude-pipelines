# Question review roles

## File contracts

Each file starts with a `#` title and has one `## Q<n>` section per question, in the same numbering throughout.

A choice that predates the change is out of scope: questions anchor on changed lines. In an audit without a diff, the anchor is any line in the audit's scope.

`questions.md`, written in ask mode, holds the questions and nothing that hints at the expected answer:

```
## Q1
- Anchor: src/client.py:42
- Category: dependency | abstraction | data structure | algorithm | error handling | concurrency | repo pattern | alternative
- Question: Why does fetch() retry in its own loop instead of using retry_with_backoff from src/util/retry.py?
```

A change with no non-obvious choice gets a `questions.md` that says `No questions.` and no rubric.

`rubric.md`, written in ask mode, is the grader's private key:

```
## Q1
- Sound answer covers: <what an answer has to say for the choice to hold up>
- Not optimal if: <the condition that makes the choice worse than an alternative>
- Alternative in mind: <the alternative, with file:line when it already exists in the repo>
```

`answers.md`, written by the answerer:

```
## Q1
- Answer: <the answer>
- Source: decisions.md "<entry title>" | <path:line> | commit <sha> | <doc path> | no recorded reason
- Inferred: no | yes — <the code evidence the inference rests on>
```

`grades.md`, written in grade mode, ends with the summary line:

```
## Q1
- Grade: sound | unclear | not optimal
- Why: <one or two sentences against the rubric>

### Finding
- Severity proposal: Critical: | Optional:
- Location: <path:line>
- TL;DR: <one line>
- Description: <what the choice is and why the answer doesn't hold>
- Better alternative: <not optimal only: the alternative, with file:line when it exists>
- Cost of current choice: <bug risk | performance | maintenance | repo-pattern mismatch>: <the concrete cost>
- Suggested fix: <what to change, or what reason to record>

questions: N, sound: N, unclear: N, not_optimal: N
```

A sound grade has no `### Finding` block.

## Grade definitions

Check the answer before grading it. An answer whose cited source doesn't say what the answer claims counts as `no recorded reason`.

- **sound**: the answer gives a reason that holds against the code and covers what the rubric's "Sound answer covers" line asks for, and the "Not optimal if" condition doesn't hold. An inferred reason counts when the code evidence it rests on checks out.
- **not optimal**: a better alternative exists, the answer doesn't defeat it, and the grader can say what the current choice costs. This grade takes precedence over `unclear`: a choice can be worse whether or not anyone wrote down why it was made.
- **unclear**: the answer gives no reason that holds, recorded or inferred, and the grader can't show a better alternative with a cost. Missing rationale, nothing more.

## Severity rule

For each finding, propose a severity using these criteria.

- A **not optimal** finding is eligible for `Critical:` on its own when it names all three of: a better alternative, a concrete cost of the current choice (a bug risk, performance, maintenance, or a mismatch with repo patterns), and a `file:line`. Missing any of the three, it is capped at `Optional:`.
- An **unclear** finding is capped at `Optional:`, because missing rationale is not a defect by itself.
