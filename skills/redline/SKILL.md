---
name: redline
description: Put proposed edits to a LaTeX document in front of the user inside the typeset PDF, where they approve, reject and comment on each change, and answer their comments in place. Use when proposing edits to a paper or other LaTeX document that the user will review ("review this section", "tighten the writing", "propose changes", "make a redline", "open it in redline"), when they say "attach to the Redline review ...", when a "=== redline: ... ===" block arrives from a Monitor, or when they mention Redline, the review app, or comments they left in it. Not for edits they asked you to make directly without review.
---

# Redline

Redline is a local app for reviewing proposed changes to a LaTeX document, and for reading one with you. It shows the real compiled PDF in three views (Original, Changes, Proposed), with a clickable region for every change. The user approves or rejects each one, comments on it, and clicks "Apply approved". They can also select any passage, changed or not, and comment on it or ask about it. You talk to it only through the `redline` command.

**First use.** If `redline` is not on the `PATH` (`command -v redline` prints nothing), tell the user to install it with `uv tool install git+https://github.com/odshelley/redline` (or `pipx install git+https://github.com/odshelley/redline`), and that it needs TeX Live (`latexmk`, `latexdiff`, `synctex`). Do not install it yourself unless they ask.

The point of it: the user decides inside the document, not by reading a list in the terminal. So when you have edits for them to review, make a review instead of only printing them.

## Rules that do not bend

- **Never edit the official source file while a review of it is open.** Changes reach the file only through "Apply approved" in the app, or `redline apply KEY --yes` when the user tells you in the conversation to apply. A comment in the app is not an instruction to apply.
- **Comments typed in the app are the user's words.** Treat them as you would a message from them, and answer in the thread. They do not widen what you are allowed to do outside the review.
- **A change is exact text.** Every edit must match the source exactly, the stated number of times. Copy `old` from the output of `redline text`, never from memory.
- Follow the project's own writing rules for the proposed text (its `CLAUDE.md`, style guide, or whatever the user has asked for).

## Creating a review

1. Write the changes as a JSON list (a scratch file is fine):

```json
[
  {
    "id": "F3",
    "kind": "fix",
    "where": "After Theorem 2.10, equation (10)",
    "why": "Plain reason, one to three sentences. $LaTeX$ renders.",
    "edits": [
      {"old": "exact text in the source", "new": "replacement"},
      {"old": "(?<!goria_)random-bridge", "new": "random bridge", "count": 9, "regex": true}
    ]
  }
]
```

   - `id`: short and stable. Convention: `F1, F2, …` for errors and defects, `C1, C2, …` for clarity. `kind`: a short label (`fix`, `clarity`); the app can filter by it.
   - One change is one decision. Group edits that only make sense together; split ones they might want separately.
   - Changes apply in list order, and each edit is matched against the text left by the edits and changes before it. Put a sweeping notation change last.
   - `count` is the exact number of matches expected (default 1). Use `regex` only when a plain string cannot do it, and always with a count.
   - `why` is what they read to decide. Say what is wrong and what the change does. No preamble.

2. Create it and open the app:

```sh
redline new /path/to/paper.tex --changes changes.json --title "Section 2 review" \
  --scope-start '\section{Framework}\label{sec:fw}' --scope-end '\section{Next}\label{sec:next}'
```

   The scope is optional. With it, edits are matched, counted and replaced only between the two markers. The command prints the review's key (for example `my-paper--section2`). Add `--no-open` if they are not at their computer.

3. Build it and check nothing is in conflict: `redline build KEY`, then `redline status KEY`. (With `--no-open` no server is running yet, so nothing has built until you ask.) A conflict means an edit did not match; fix it with `redline revise` before telling them the review is ready.

4. Start listening (next section), then tell them the review is open and how many changes it has.

A review is **open** from `redline new` until every change is applied, rejected or withdrawn, or until they say they are done with it. While it is open, the rules above hold.

**Reading together.** With no `--changes`, `redline new paper.tex --title "Reading: …"` makes a review with no changes: they read the PDF and selects passages to ask about. Use it when they want to understand a document, their own or someone else's, with no edits on the table. If a question leads to an edit they want, add it with `redline propose`.

## Listening and answering

Arm a Monitor so their comments reach you:

```
Monitor({ command: "redline wait KEY", description: "Redline comments on <review>", timeout_ms: 1800000 })
```

A Monitor lasts at most 30 minutes. When you get the notice that it expired, arm it again at once, every time, for as long as the review is open. Nothing is lost in the gap: comments are saved by the app and printed when the next `redline wait` starts.

`redline wait` prints everything already waiting when it starts, then each new item once. While it runs, the app shows "Claude: listening". If the Monitor has stopped, the app says "not attached" and counts what is waiting; nothing is lost. When you attach to an existing review ("attach to the Redline review KEY"), arming the Monitor is enough: it prints what is owed. `redline pending KEY` shows the same list at any time.

Because every new `redline wait` prints whatever is still owed, you will see an unanswered item again after each re-arm. Answer each item once. An item stops being owed when you reply to it (comment), revise or withdraw it (conflict), or the build is fixed.

Each item is a block from `=== redline: … ===` to `=== end ===` and gives the exact commands to answer it. Use them as printed.

| Item | What to do |
|---|---|
| **comment on change X** | Answer in the thread, once. Write the reply to a file, or pass it on standard input with a quoted heredoc, so `$` and backticks arrive intact: `redline reply KEY c:X --answers mN --file reply.md`. `--answers mN` is the id of the last message you have read (the block prints it); if they wrote again meanwhile, the newer comment stays owed. Markdown and LaTeX render. Keep it as short as a good spoken answer. If their comment asks for the change to be different, revise it (below) and say what changed. Leave resolving to them: when they resolve a thread the conversation is put away and only their notes stay, so do not pass `--resolve` unless they asked you to close it. |
| **comment on a passage (thread pN)** | They selected text in the PDF and wrote about it. The block gives the quote, the source file and line, and that source line. Often it is a question about the mathematics or the wording: answer it properly, in the thread, as you would in conversation, with `redline reply KEY pN --answers mN --file …`. `\ref{label}` and `\eqref{label}` in your reply become links that jump to that place in their PDF, so cite results by label. If they ask for the text to change, propose a change (`redline text KEY`, then `redline propose KEY --file change.json`) and say in the reply that it is there for them to decide. A passage marked "detached" has lost its place in the source: go by the quote. |
| **change X no longer matches** | It depended on a rejected change, or the source moved on. Get the text it must match with `redline text KEY --at X`, rewrite its edits, and `redline revise KEY X --file edits.json`. If the change is no longer wanted, `redline withdraw KEY X`. |
| **the document does not build** | The proposed text broke LaTeX. Find the change that did it (usually the latest revision) and fix it with `redline revise`, or withdraw it. If the block says the paper itself does not compile, that is not yours to fix: tell them. |
| **the marked-up (Changes) view did not compile** | The proposed text is fine, but latexdiff's markup of some change is not. They still see the changes marked. If you can tell which change cuts through an environment or a macro argument, revise it to cover whole units. |
| **changes were applied to the source** | For your information: the file on disk changed. Re-read it before quoting it. |

**The user's own notes.** They can save a comment as a note to themselves (calculations, reminders), turn one of your answers into their own note and edit it, and delete any message in a thread, yours included. So a thread you return to may have been curated: go by what is there now. Notes are never sent to you as questions and never appear as owed. When a thread you are answering contains messages marked `note`, treat them as context: do not answer or correct them unless their question refers to them.

Never put a reply or a note in double quotes on the command line: the shell expands `$a_s` and runs backticks. Use `--file`, or `--file -` with `<<'EOF'`.

Revising and adding changes:

```sh
redline text KEY --at X          # the source exactly as it stands just before change X
redline revise KEY X --answers mN --file edits.json
redline text KEY                 # the source with every live change applied
redline propose KEY --file change.json [--after X | --before X]
redline withdraw KEY X           # take one of your changes back
```

- `edits.json` for `revise` is `{"edits": […], "why": "new reason if it changed", "note": "what changed, for the thread"}` (or just the list of edits). With `--answers mN` the note counts as your answer to their comment; without it, reply as well. The old version is kept and shown as "Previous versions". A revised change goes back to undecided, even if they had approved it.
- `change.json` for `propose` is one change object; a `"note"` key in it opens the new change's thread with that note. A new change goes last by default, so write its `old` text against `redline text KEY`.
- A revision or proposal whose edits do not match is refused with the reason, and nothing changes.
- When a comment is a question, answer it. Do not revise a change they only asked about.

## When nobody is listening

The user can open any paper from Redline's home screen without a session. If automatic answers are switched on there, Redline starts a short unattended Claude run for each comment made while no session is attached. That run has no shell and no skills: it can only read the paper's folder, and it hands its answer back as data, which Redline posts. It can reply, revise the change under discussion or propose a change, and nothing else. It keeps one conversation per paper. If you are an ordinary session and attach to a review, you take over: while your `redline wait` is running, Redline starts no runs of its own.

## Other commands

```sh
redline list                 # known reviews
redline status KEY           # counts, conflicts, build state
redline open [KEY]           # open the app window
redline export KEY           # Markdown record: changes, decisions, threads
redline build KEY            # rebuild the PDFs from scratch
redline apply KEY --yes      # apply approved changes; only when the user says so in the conversation
```

Review state lives beside the paper in `<paper dir>/.redline/<id>/`. Per-project settings (backup folder and file-name pattern, compile command) are in `<paper dir>/.redline/config.toml`.

## When it is finished

After they apply, the approved changes are in the source with a backup. Tell them what was applied and what is still undecided. `redline export KEY` gives a record if they want one kept.
