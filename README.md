# Agent Trace Analyzer

Ask LangChain's **raven-1** trajectory model your own questions about your local coding-agent
sessions (Claude Code and Codex). It answers each question per session and quotes the evidence,
with the transcript line and timestamp each quote came from.

## 🎄Claude Code/Codex Wrapped🎄

Use **raven-1** to help produce a "wrapped" report of your coding agent usage

```
Install the skills from here and run agent wrapped: https://github.com/hwchase17/agent-trace-analyzer
```

<img width="412" height="504" alt="image (19)" src="https://github.com/user-attachments/assets/adb2ab66-de3e-4ded-ad32-ee9288f2c7d8" />

## Install

### Claude Code

```
/plugin marketplace add hwchase17/agent-trace-analyzer
/plugin install agent-trace-analyzer@agent-trace-analyzer
```
Or copy `skills/agent-trace-analyzer/` into `~/.claude/skills/`.

### Codex

Run both commands in your terminal, outside the Codex chat. The first adds the
marketplace and the second installs the plugin.

```bash
codex plugin marketplace add hwchase17/agent-trace-analyzer
codex plugin add agent-trace-analyzer@agent-trace-analyzer
```

After setting the OpenRouter key below, start a new Codex session from that same terminal.

For a manual install, copy the `skills/agent-trace-analyzer/` directory from this
repository into `~/.codex/skills/`.

## Set up

You need Python 3.8+ (no packages) and an [OpenRouter](https://openrouter.ai/settings/keys) key.
Set the key **in your own terminal, outside the agent**:

```
export OPENROUTER_API_KEY=...
```

Never paste the key into an agent chat: the chat is recorded in the transcripts this tool uploads.

## Use

Ask your agent, e.g. *"Use agent-trace-analyzer to see where my last week of Claude Code sessions
went wrong."* It will ask what you want to learn, offer example questions (or help you write your
own), do a dry run, and ask before uploading anything.

Or run the script directly:
```
python3 skills/agent-trace-analyzer/scripts/analyze_traces.py --list-examples
python3 skills/agent-trace-analyzer/scripts/analyze_traces.py --source codex --dry-run --exclude-current
python3 skills/agent-trace-analyzer/scripts/analyze_traces.py --questions perceived_error --since 7d --limit 5 --exclude-current
```

Answers already in `--out` are reused, so reruns upload only what is new. `--turns N` judges every
N user messages separately, which shows where in a long session things went wrong.

## Agent Wrapped

Ask Claude Code or Codex: *“Make my 2026 Agent Wrapped from both Claude Code and Codex.”*
The same plugin includes the `agent-wrapped` skill. For a manual install, copy
`skills/agent-wrapped/` alongside `skills/agent-trace-analyzer/`.

By default, Wrapped **uploads all eligible transcripts** in scope to OpenRouter and
LangChain's raven-1 service (US), one request per session.
Use `--preview` to check the scope first, or `--limit N` to review a smaller sample.
Raven asks preset questions about what you worked on, how you delegated (scored by Raven on how much you plan up front and how much you steer), what you kept
teaching the agent, setup friction, skills to fix, unfinished work, tone (and, for sessions where you got frustrated, a second Raven look at why: what set it off and whether the agent or your own request was at fault), and standout sessions. After the run, the agent reads private excerpts and adds short descriptors (ready-to-paste `CLAUDE.md` lines, suggested skill edits), then re-renders locally without uploading again. Wrapped writes a private HTML slideshow with one insight per slide and
transcript evidence. **View trace** opens the cited entry and nearby transcript context offline.
The last slide is a share card with aggregate categories only, no quotes, paths, or project names. Use **Save image** to download it as a PNG, or **Post on X** to open a prefilled aggregate-only post.

To see what would be sent without uploading anything:

```bash
python3 skills/agent-wrapped/scripts/wrapped.py --year 2026 --preview
```

Omit `--preview` to generate the report and open the private HTML in your default browser.
Use `--no-open` to save both files without launching a browser. Wrapped uses complete sessions within the selected
UTC dates. Use `--start`, `--end`, `--source`, `--limit`, or `--exclude` to narrow the review.
Use `--exclude-project NAME` to leave out an exact project (repeat as needed).
When running inside an agent, pass `--active-source` with the host agent; Wrapped leaves out that
agent's newest transcript (the running session). No report is created if Raven can't review any selected sessions.

## Privacy: read this

- Both skills **upload selected transcripts** (prompts, file contents, tool output) to OpenRouter
  and LangChain's raven-1 service (US). The trace analyzer CLI prompts unless you use `--yes`.
  Wrapped runs directly when requested; use `--preview` for a local-only dry run.
- Common API key and token patterns, URL passwords and email addresses are redacted before upload. This is a safety net, not a
  guarantee: passwords in prose, customer data and proprietary code are not caught.
- The trace analyzer uses `--exclude-current` to skip the newest transcript for that source.
  Wrapped uses `--active-source` as described above.
- Result files (`raven_results*.jsonl`, `report*.md`) contain quotes from your sessions. Keep them
  out of git and do not share them unchecked.

## Limits

- raven-1 is in beta (free until 2027-01-01 at time of writing; check current pricing).
- Codex: current transcript format only. Sessions with legacy `function_call` items are skipped
  and reported. Skill loads may not be visible in Codex transcripts.
- Long sessions may return answers without evidence quotes.
- Request limit 40 MB; 1 to 10 questions per run.

## License

MIT. See [LICENSE](LICENSE).
