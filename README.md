# 🐙 DocOc

https://github.com/user-attachments/assets/c2574f6c-82bb-47b4-a617-5d7f46521f89

**You asked for one plugin. Your task needed three.** DocOc reads every prompt, scans every plugin,
skill, slash command, agent and MCP server you have installed, and grabs the extra ones that would help,
like Doc Ock reaching for everything at once.

Works with **Claude Code** (native plugin), **Codex** and **Cursor**. One Python file, standard library only, no API calls, no tokens spent on the matching.

```
You:    use firecrawl to research AI video tools and make a pitch deck about it
DocOc:  also matches → pptx, ppt-master (decks), deep-research (multi-source reports)
        Already named: firecrawl
Claude: "Want me to also use ppt-master for the deck and deep-research for the sourcing?"
```

## How it behaves

**The analysis always runs, on every prompt, with no permission needed.** That's the point: people forget what they have
installed. You always see one line from DocOc:

```
🐙 DocOc analyzed your prompt: pptx, ppt-master, google-workspace could help (asking you first).
🐙 DocOc checked your 75 tools: nothing extra needed for this one.
```

What happens next depends on the mode:

| Mode | What happens after the analysis | Switch |
|---|---|---|
| `ask` (default) | Claude stops before doing anything and asks you: use these plugins (pick any), or only the one you named? Nothing extra runs and no tokens are spent on them until you choose. | `/dococ ask` |
| `auto` | Claude says which plugins it pulled in and starts building with them right away. | `/dococ auto` |
| `off` | DocOc stays quiet. | `/dococ off` |

The mode is saved in `~/.dococ/config.json` and shared by all three agents. `DOCOC_MODE=auto` overrides it for one session.
Set `"announce_empty": false` there to hide the "nothing extra needed" line.

## Install

### Claude Code

```bash
claude plugin marketplace add neufjr/dococ
```

```bash
claude plugin install dococ@dococ
```

A `SessionStart` hook learns your tools, and a `UserPromptSubmit` hook analyzes every prompt. `/dococ list` shows everything it can see.

### Codex

```bash
git clone https://github.com/neufjr/dococ && python3 dococ/dococ.py install codex
```

Adds a DocOc block to `~/.codex/AGENTS.md` and a `dococ` skill in `~/.codex/skills/`, telling Codex to run DocOc at the start of each task.

### Cursor

```bash
python3 dococ/dococ.py install cursor --project /path/to/your/project
```

Writes an always-applied rule to `.cursor/rules/dococ.mdc` in that project.

### Claude app, Chat tab (and claude.ai)

Chat doesn't run plugin hooks or Python, and it can't see what's installed on your computer. So for Chat, DocOc is an
instruction-only skill: at the start of each request, Claude checks the skills and connectors enabled in Chat, shows a
🐙 line, then asks or acts according to the mode. Upload `chat/dococ-chat-skill.zip` in Chat's skills settings.

This is best effort: Claude decides when to load a skill. To make it run every time, add this line to your personal
preferences in Settings: *"At the start of every request, use the dococ skill (mode: ask)."* Change `ask` to `auto`
whenever you like.

## What it scans

| Agent | Places |
|---|---|
| Claude Code | `~/.claude/plugins/**` (installed only), `~/.claude/skills`, `commands`, `agents`, project `.claude/`, MCP servers in `~/.claude.json`, `.mcp.json` and plugin `.mcp.json` files |
| Cursor | `~/.cursor/plugins`, `~/.cursor/skills`, project `.cursor/rules`, `~/.cursor/mcp.json` |
| Codex | `~/.codex/skills`, `~/.agents/skills`, `[mcp_servers.*]` in `~/.codex/config.toml` |

## How it works

**1. It learns your tools first.** When a session starts, DocOc reads every plugin, skill, command, agent and MCP server
you have, in full: the whole skill instructions, their reference docs, the plugin's README. It doesn't stop at the
one-line description. It keeps the words that set each tool apart (a skill described as "Research the last 30 days"
turns out to cover Reddit, TikTok, Polymarket and X), and saves them to `~/.dococ/index.json`. Learning 75 tools takes
under a second and costs no tokens. It re-learns automatically when you add, remove or update a plugin
(`/dococ learn` forces it).

It then gives Claude a compact card of your tools, once per session (about 1,100 tokens for 25 plugins).

**2. Claude finds the core need of every prompt.** Not the topic, but what would make the result better: a blog post
needs attention and persuasion, a prompt for an image AI needs prompt engineering, "what's trending" needs fresh social
research. Claude then picks up to 3 tools whose expertise serves that need, even when their topic is different (a
blog post can use an offers-and-copy skill). Keyword matching only supplies hints. About 400 tokens per prompt.

- Tools that only decide *where* the output goes (Docs, Drive, Word, Excel, PowerPoint, PDF, browsers) are suggested
  only when you ask for that format.
- Short replies ("yes", "do it") and trivial questions are skipped. Nothing is added to them.

| Prompt | DocOc suggested |
|---|---|
| write me a blog post about coffee | ai-humanizer, hormozi-agent (hook, persuasion), 30days (current trends) |
| write me a prompt for an image AI: Buzz on a horse, Pixar style | prompt-master |
| what are the most trending topics online this week | 30days, firecrawl, deep-research |
| write me 100 words on LLMs | nothing extra needed |

Tune it in `~/.dococ/config.json`:

```json
{ "mode": "ask", "max_suggestions": 3, "min_score": 0.46, "announce_empty": true, "ignore": ["dococ", "caveman"] }
```

Try it without any agent:

```bash
python3 dococ.py suggest "find 50 B2B leads and write a cold email offer"
```

## Notes

- Needs `python3` on your PATH (Windows users: install Python from python.org and tick "Add to PATH").
- Hooks never block your prompt: if a scan fails, DocOc stays silent.
- Codex and Cursor don't let a hook inject context the way Claude Code does, so there DocOc works through an always-on instruction that has the agent run it first. That's a shell command, so allow-list `python3 ~/.dococ/dococ.py` in their command settings if you don't want a prompt each time.

MIT licensed.
