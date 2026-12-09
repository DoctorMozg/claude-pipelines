# Structural Patterns

Shapes that make prose read as generated, independent of its vocabulary. The scan flags words and phrases, and this file covers the shapes a word list can't see. Each entry gives what the shape looks like, the question that detects it and the target to write toward.

## Contents

- [How to use this file](#how-to-use-this-file)
- [Document shapes](#document-shapes)
- [Paragraph shapes](#paragraph-shapes)
- [Sentence shapes](#sentence-shapes)
- [Lists and punctuation](#lists-and-punctuation)
- [Medium shapes](#medium-shapes)

## How to use this file

Apply a shape only when its question gets a clear yes on the text in front of you. A no, or a maybe, leaves the text alone. One instance of a shape is usually fine. The tell is the shape repeating until it becomes the piece's default.

The medium outranks this file. Help centers, public docs, UI text and specs need their headings, lists and steps, so a shape that comes from structure the medium requires stays.

A finding from the computed families (`aphoristic-closer`, `staccato-run`, `self-answered`, `opener-repeat`) points at a shape below. Its target in the findings file and the target here say the same thing.

## Document shapes

**Five-paragraph template.** An introduction that announces three points, one body section per point and a conclusion that announces them again, whatever the material's real shape.
Ask: would the piece lose anything if the introduction and conclusion were cut and the sections started straight on their content?
Target: open on the first thing the reader needs and stop after the last point that adds something. Let the material decide how many sections there are.

**Fractal summaries.** The introduction summarizes the piece, each section opens or closes by summarizing itself and the conclusion summarizes everything again.
Ask: does any sentence tell the reader what they're about to read, or what they just read, without adding a fact?
Target: keep one summary where a reader skimming needs it, usually at the top, and delete the rest.

**Outline-shaped headings.** Headings that follow a generic outline (introduction, background, main points, challenges, conclusion) whatever the content, every one a bare noun phrase, often in title case the project doesn't use.
Ask: could these headings sit on a different document about a different subject without change?
Target: headings that name this document's actual topics, in the project's capitalization style. A heading may be a question or a claim when that is what the section answers.

**Despite-its-challenges section.** A late section that names problems in general terms, sketches how they might be resolved and ends on an upbeat note.
Ask: does the section name a specific problem with a specific consequence, or does it name difficulty in the abstract and then reassure?
Target: state the concrete limitations where they apply, with what they cost. Cut the reassurance. If no real limitation is known, cut the section.

**Ethics section by default.** A paragraph on responsible use, fairness or broader implications attached to a piece whose subject doesn't raise them.
Ask: would a human expert writing this piece for this audience have raised the point at all?
Target: delete it. When the subject does raise an ethical question, put the specific question where it arises in the text.

**Training-date disclaimer.** A note that the information is current only up to some date, or that the writer can't browse or verify recent events.
Ask: is the sentence about the writer's limits, not the subject?
Target: delete it. If a fact may be stale, date that fact ("as of the 2.3 release") instead of hedging the whole text.

**One controlling metaphor.** A single image introduced early and returned to in paragraph after paragraph until the piece feels too tidy.
Ask: does the same figure of speech show up in more than two paragraphs?
Target: keep it once, where it explains the most, and say the other points in plain terms.

**Elegant variation.** The key term changes on each mention (the tool, the utility, the solution, the platform) to avoid repeating a word.
Ask: does one thing go by several names, so a reader could wonder whether they are different things?
Target: pick one name and repeat it. Repetition of the key term is how technical and expository prose stays clear.

**System-tour prose.** Each paragraph can be labelled with one word (background, mechanism, impact, response) and the labels barely overlap, so the piece walks around the subject without following any thread through it.
Ask: label each paragraph with one word. Does the piece read as a tour of exhibits?
Target: choose one through-line (a constraint, a mismatch, a change) and trace it, so each paragraph continues the previous one.

**Catalog prose.** Paragraphs whose most concrete content is a run of names, features, milestones or components, each named and none traced to a consequence.
Ask: if you removed the proper nouns, would any argument be left?
Target: pick the one item the reader most needs and trace what it does or changes. Mention the rest briefly, in service of that one.

## Paragraph shapes

**Uniform paragraph length.** Every paragraph runs three to five sentences, regardless of how much each has to say.
Ask: are the paragraphs close to the same length while their content varies in weight?
Target: let a paragraph be as long as its point. A one-sentence paragraph and a long one can sit next to each other.

**Topic sentence plus micro-summary.** Each paragraph opens with a neat claim, elaborates in order, then closes by restating the claim.
Ask: does the last sentence of the paragraph repeat the first in other words?
Target: drop the restatement. Open on the claim or on the evidence, whichever is stronger, and end on the last fact.

**Aphoristic closers.** Paragraphs that end on a short, quotable line drawing a moral from what came before.
Ask: does the closing sentence generalize instead of adding information, and do several paragraphs end that way?
Target: end on the paragraph's last concrete point. Keep a closing line only when it says something new.

**Staccato runs.** Three or more very short sentences in a row used for emphasis, each a fragment or near-fragment.
Ask: would the run read the same as one sentence, or with only its strongest piece kept?
Target: join the short sentences into one, or keep the one that carries the weight. Short sentences work when they are rare.

**Self-answered questions.** The writer asks a short question and answers it in the next sentence, as a setup for the point.
Ask: is anyone in the text actually asking this, or does the question only stage the answer?
Target: state the answer directly. A question stays only when the reader would ask it and the answer isn't obvious.

**Repeated openers.** Consecutive sentences, or paragraphs across the piece, starting with the same word or the same two words.
Ask: do three sentences in a paragraph share their first word?
Target: start the sentences differently, or merge the ones that make the same move.

## Sentence shapes

**Contrastive and corrective framing.** A point stated by first denying a position nobody in the text took, then asserting the real one, or by casting the real point as a correction of a weaker framing.
Ask: does the text, or a source it quotes, hold the position being denied?
Target: state the point directly. Contrast only with a position the text actually holds or names, and use the shape at most once in a piece.
The tacked-on form "X, not Y" (also with `;` or a dash) is never kept, even once: say what X is, and drop Y or give it a sentence of its own.
The same goes for the denial split across two sentences ("This isn't about speed. It's about trust.", "Not because X. Because Y."), "Not because X, but because Y" and the negator run "No X. No Y. Just Z.": state the real point once.

**Rule-of-three default.** Enumerations that come in threes by habit: three adjectives, three examples, three parallel clauses.
Ask: are there exactly three items because there are three things, or because three sounds finished?
Target: list the items that exist. Two is fine, one is often better, and four is fine when there are four.

**Hidden list work.** One sentence enumerating three or more parallel abstract items separated by commas, doing a list's job without bullets.
Ask: would the sentence lose nothing if all but one item were cut?
Target: keep the item the paragraph is about and develop it, or make it a real list when the items are discrete and the reader needs all of them.

**Comma-and-period monotone.** With dashes and semicolons gone, every sentence is built from clauses joined by commas and closed by a period, at much the same length.
Ask: do several paragraphs pass without a question, a colon, a parenthesis or a sentence that opens on a subordinate clause?
Target: vary how sentences are built, by what each one does. A real question, a colon before an explanation, a parenthetical aside or a short list each break the run. Never bring back banned punctuation to do it.

## Lists and punctuation

**Bolded-noun list items.** Every bullet opens with a bolded noun phrase followed by a colon and a sentence restating it.
Ask: does the bold label just repeat the sentence that follows?
Target: write each item as a plain sentence. Keep bold labels only when readers scan for them, as in a glossary or reference table.

**Bullets injected into prose.** Reasoning chopped into bullet points where a paragraph would carry the connections between the ideas.
Ask: do the bullets depend on each other (because, so, unless)?
Target: write connected reasoning as prose. Keep bullets for discrete, parallel items such as steps, options or requirements.

**Colon-list rhythm.** A sentence ending in a colon followed by a bulleted list, every two or three paragraphs, mechanically.
Ask: is the colon-plus-list the piece's default way of moving forward?
Target: fold the shorter lists into sentences and keep lists only where the items are truly discrete.

**Oxford comma at full consistency.** A serial comma in every list without exception, where the project's own writing is mixed or leaves it out.
Ask: does the surrounding project use the serial comma?
Target: match the project's style guide or its existing text. Without one, leave the commas as the input has them.

## Medium shapes

**Social posts: one-line paragraph ladders.** A post broken into a column of single-sentence paragraphs, each its own line, building to a reveal.
Ask: would the lines read as a normal paragraph if joined?
Target: group the sentences into paragraphs by idea. A line on its own is for the one point that earns it.

**Social posts: engagement-bait closers.** A post ending on a one- or two-word question asking readers to agree or weigh in, unrelated to anything the post left open.
Ask: is the closing question one the writer wants answered, about something specific?
Target: end on the post's last point, or ask a specific question the post sets up.

**PR descriptions that restate the diff.** A description listing files changed and functions added, which the reviewer can already see.
Ask: does the description say anything the diff doesn't show?
Target: say why the change exists, what it fixes or enables, what was considered and dropped and what the reviewer should check. Keep the file list out unless the change is large enough to need a map.

**README feature catalogs.** A README that opens with a long bulleted list of feature labels before saying what the project does or how to start.
Ask: can a new reader tell from the first screen what this is for and how to try it?
Target: open with what the project does and for whom, then installation and a first example. Features come after, each tied to what it lets the user do.

**Chat greetings and sign-off scaffolding.** A greeting alone on its line, a restatement of the request, an offer of further help at the end, in a message to a colleague or friend.
Ask: would the recipient miss the greeting, the restatement or the closing offer if they were gone?
Target: put the point in the first line, with a greeting on the same line when the relationship calls for one. End when the message ends.
