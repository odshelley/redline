# Redline

Review Claude's proposed changes to a LaTeX paper inside the typeset paper itself.

Redline shows the real compiled PDF in three views: **Original**, **Changes** (marked up with `latexdiff`) and **Proposed**. Every proposed change has a coloured bar and a badge beside it. Click one to see why it was proposed and the source before and after, then approve or reject it. "Apply approved" writes exactly the approved changes to the source file, after a backup and a compile check. You can also select any passage, changed or not, and ask Claude about it; a Claude Code session answers in the margin.

Everything runs on your machine. The server listens on `127.0.0.1` only, and PDF.js and KaTeX are bundled, so nothing is loaded from the internet.

## Install

Redline has two parts: the `redline` command (the app), and a Claude Code skill that teaches a session to drive it.

**1. Requirements.** Python 3.12+, [uv](https://docs.astral.sh/uv/) (or pipx), and TeX Live with `latexmk`, `latexdiff` and `synctex` on the `PATH` (MacTeX, or `texlive-full` on Debian/Ubuntu). A Chromium-family browser (Chrome, Chromium, Edge, Brave) gives the app its own window; otherwise it opens in your default browser.

**2. The app.**

```sh
uv tool install git+https://github.com/odshelley/redline
# or: pipx install git+https://github.com/odshelley/redline
redline --help
```

**3. Hook up Claude Code.** In a Claude Code session:

```
/plugin marketplace add odshelley/redline
/plugin install redline@redline
```

Restart the session, and the `redline` skill is available. Without the plugin system, copy the skill by hand:

```sh
mkdir -p ~/.claude/skills/redline
curl -fsSL https://raw.githubusercontent.com/odshelley/redline/main/skills/redline/SKILL.md -o ~/.claude/skills/redline/SKILL.md
```

**4. Try it.** Open Claude Code in a folder with a LaTeX paper and say something like *"tighten the writing in Section 2 and put it in Redline"*. Claude writes the changes, runs `redline new`, the app opens, and Claude listens for your comments. To attach a session to a review that is already open, say *"attach to the Redline review KEY"* (the key is shown in the app's top bar).

Tested on macOS. Linux should work; Windows is untested.

## Use

```sh
# create a review from a list of changes and open it
redline new paper.tex --changes changes.json \
    --scope-start '\section{Framework}\label{sec:fw}' --scope-end '\section{Next}\label{sec:next}'

redline open [KEY]     # open the app (starts the server if needed)
redline list           # known reviews
redline status KEY     # counts, conflicts, build state
redline text KEY [--at CHANGE]   # the source with the live changes applied (up to a change)
redline build KEY      # rebuild the three views now
redline apply KEY      # apply the approved changes from the command line
redline stop           # stop the background server
```

Resting the pointer on a reference to an equation, either a link in the PDF or an `\eqref` in a reply, shows that equation as typeset in the paper.

In the app: `j` / `k` move between changes, `n` goes to the next undecided one, `a` approves, `r` rejects, `u` undoes, and `1` / `2` / `3` switch between Original, Changes and Proposed.

### The changes file

A JSON list. Each change is applied as a unit, in list order:

```json
[
  {
    "id": "F3",
    "kind": "fix",
    "where": "After Theorem 2.10, equation (10)",
    "why": "Equation (10) only needs (6). Plain text with $LaTeX$.",
    "edits": [
      {"old": "exact text to find", "new": "replacement"},
      {"old": "(?<!goria_)random-bridge", "new": "random bridge", "count": 9, "regex": true}
    ]
  }
]
```

- An edit must match exactly `count` times (default 1) inside the scope, or the whole change is left out and shown as a conflict.
- Each edit is matched against the text produced by the edits and changes before it.
- A Python file that defines `CHANGES` in the style of `section2_changes.py` is accepted too.

## Where things live

| What | Where |
|---|---|
| A review | `<paper directory>/.redline/<review-id>/` (`review.json`, `changes.json`, `base.tex`, `events.jsonl`, `build/`, `backups/`) |
| Per-project settings | `<paper directory>/.redline/config.toml` |
| Registry of reviews, server pid and log | `~/.redline/` (or `$REDLINE_HOME`) |

`config.toml` keys, all optional:

```toml
compile = ["latexmk", "-pdf"]
tex_search = []                 # extra directories for inputs, relative to the paper
backup_dir = "notes"            # default: the review's own backups/ folder
backup_pattern = "backup_{stem}_before_{review}_{stamp}{suffix}"
```

Compiles run inside the review's `build/` folder. Nothing is compiled or written next to the paper, apart from the paper itself on apply and its backup.

## How applying works

1. The source on disk must equal the review's snapshot. If it changed, rebase first.
2. The approved changes are applied, in order, without the undecided ones. One that only fits after an undecided change is held back and named.
3. The result is compiled in scratch. It must compile and must not add undefined references or citations.
4. A backup of the current file is written, then the file.
5. The applied changes are marked, the snapshot moves on, and the remaining changes are re-matched.

If any step fails, the source file is left as it was.

## Development

```sh
git clone https://github.com/odshelley/redline && cd redline
uv tool install --editable .                    # the redline command, from this checkout
uv run pytest                                   # unit and LaTeX tests
uv run --group e2e playwright install chromium  # once
uv run --group e2e pytest -m e2e                # browser tests
```

`scripts/vendor.sh` refreshes the bundled PDF.js and KaTeX.

## Comments and Claude

Select a change and type in the box under it (Cmd+Enter sends). The comment is saved at once. A Claude Code session that is listening gets it, answers in the thread, and can revise the change or add a new one. The top bar shows whether a session is listening; if none is, the comment waits.

A session listens by running `redline wait KEY` under its Monitor tool. The commands it uses:

```sh
redline pending KEY                                   # what is waiting for Claude
redline wait KEY [--once]                             # print each item as it arrives
redline reply KEY c:F3 --answers m1 --file reply.md   # answer in the thread (--file - reads standard input; --resolve closes it)
redline revise KEY F3 --answers m1 --file edits.json  # a new version of a change
redline propose KEY --file change.json [--before ID | --after ID]
redline withdraw KEY F3                               # take a change back
redline export KEY                                    # Markdown record of the review
redline forget KEY                                    # drop a review from the list (its folder stays)
```

`--answers` names the last message the reply has seen, so a comment that arrived meanwhile stays waiting.

To try things beside a running server, set both `REDLINE_HOME` (a scratch directory) and `REDLINE_PORT`.

The skill that teaches a session all this is in `skills/redline/SKILL.md` (see Install, step 3).

## Commenting on any passage, and reading mode

Select any text in the PDF, changed or not, and press the Comment button that appears. The comment is anchored to that passage and listed under the Comments tab; Claude answers there. A reference in a reply (Theorem 2.10, equation (10)) is a link that scrolls the PDF to that place. The passage stays marked after rebuilds, moves with its text when changes are applied, and is kept as "detached" if its text is removed.

**Notes to yourself.** Next to "Ask Claude" there is "Save as note" (Cmd+Shift+Enter). A note stays in the thread, is never sent to Claude as a question, and can be edited or deleted. Every conversation is saved as it is; to curate one, any message can be deleted, and "Keep as note" on one of Claude's answers turns it into your own note to trim. "Resolve" puts a conversation away: its notes stay, the rest is hidden (not deleted), and a thread with no notes leaves the list and the document. "Show resolved" brings them back. LaTeX in it is typeset, with a live preview while you type, so calculations can live in the margin.

A review can have no proposed changes at all:

```sh
redline new paper.tex --title "Reading the paper"
```

It then opens on the Comments tab with a single view, for reading a document and asking about it.

## Papers on the home screen, and answers with no session open

The home screen lists the LaTeX papers found in your project folders (by default the folders under `~/Projects`; set `roots` below), with a filter. Clicking a paper opens it for reading, creating its review the first time. The review folder ignores itself for git (its own `.gitignore` contains `*`), so in a repository, a worktree or an Overleaf clone it is never committed or pushed.

With "Answer my comments with Claude when no Claude session is open" switched on (it is off by default, and each answer uses your own Claude Code account), a comment made while no session is attached is answered by a Claude run that Redline starts itself.

What such a run can and cannot do:

- It runs in Claude Code's restricted mode with three read-only tools (`Read`, `Grep`, `Glob`). It has no shell, no editing tools, no web access, no skills and no MCP servers.
- The settings files of the user, the project and the paper's folder are ignored, so nothing in a folder (allow rules, hooks, skills) can widen it. Its file tools are confined to the paper's folder.
- It cannot act. It returns its answer as data in a fixed shape (replies, revisions of the change under discussion, proposals), and Redline posts that through its usual checks, only into the review the comment came from.
- So it can reply, revise or propose, all of which you see and decide on. It cannot apply, approve, withdraw or delete anything, and it cannot change a file.
- Only a comment starts a run. Each run has a spending cap (`budget`, in dollars at API prices). A comment still unanswered after two runs is given up on, and the thread and the top bar say so until it is answered.
- A paper keeps one continuing conversation across runs. What each run was asked and returned is appended to `claude.log` in the review folder.

Settings are in `~/.redline/config.toml`:

```toml
roots = ["~/Projects"]     # folders whose sub-folders are searched for papers
auto_answer = true         # the switch on the home screen
model = ""                 # model for automatic answers; empty is Claude's default
budget = 2.0               # the most one automatic answer may cost
```

## Status

Milestones 1 (review and apply), 2 (comment threads answered by a Claude session), 3 (comments on any passage, reading mode, references that jump, notes) and 4 (papers on the home screen, answers with no session open) are built.

Left for later, from the design: side-by-side Original and Proposed, word-sized regions, edits across several source files, formats other than LaTeX, and access from a phone.

## License

MIT. Bundles [PDF.js](https://github.com/mozilla/pdf.js) (Apache-2.0) and [KaTeX](https://github.com/KaTeX/KaTeX) (MIT); their licences are in `src/redline/web/vendor/`.
