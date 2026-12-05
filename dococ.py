#!/usr/bin/env python3
"""DocOc - grab every tentacle you've got.

Reads the prompt, scans every plugin / skill / command / agent / MCP server you
have installed (Claude Code, Cursor, Codex), and tells the agent which extra
ones would help - either asking you first ("ask" mode) or just using them
("auto" mode).

Pure standard library, single file. Python 3.8+.

    python3 dococ.py suggest "build me a pitch deck about our Q3 numbers"
    python3 dococ.py list
    python3 dococ.py learn [--force]  # read every tool in full, save what each is for
    python3 dococ.py mode auto|ask|off
    python3 dococ.py hook            # Claude Code UserPromptSubmit hook (stdin JSON)
    python3 dococ.py install cursor|codex [--project DIR]
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
from pathlib import Path

HOME = Path.home()
CONFIG_DIR = Path(os.environ.get("DOCOC_HOME", HOME / ".dococ"))
CONFIG_FILE = CONFIG_DIR / "config.json"
DEFAULTS = {"mode": "ask", "max_suggestions": 3, "min_score": 0.46, "announce_empty": True, "ignore": ["dococ"]}
MODES = ("ask", "auto", "off")
# Tools that only decide WHERE the output goes or which app to drive (documents, office files, Drive, browsers).
# They're shown to Claude marked [output], to be suggested only when the user asks for that format or place.
DESTINATION = {"pdf", "docx", "pptx", "xlsx", "docs", "google-workspace", "chrome-browser", "built-in-browser",
               "computer-use"}
INTERNAL = ("/skill-creator/agents/",)  # helper agents of another skill, never useful on their own

# --------------------------------------------------------------------------- config


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text()))
    except (OSError, ValueError):
        pass
    env_mode = os.environ.get("DOCOC_MODE", "").lower()
    if env_mode in MODES:
        cfg["mode"] = env_mode
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2) + "\n")


# --------------------------------------------------------------------------- scanning


def read_text(path: Path, limit: int = 20000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")[:limit]
    except OSError:
        return ""


def frontmatter(text: str) -> dict:
    """Tiny YAML-frontmatter reader: top-level `key: value` pairs, incl. folded blocks."""
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    if not m:
        return {}
    out, key = {}, None
    for line in m.group(1).splitlines():
        kv = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if kv:
            key, val = kv.group(1), kv.group(2).strip()
            out[key] = "" if val in ("|", ">", "|-", ">-") else val.strip("\"'")
        elif key and line.startswith((" ", "\t")):
            out[key] = (out[key] + " " + line.strip()).strip()
    return out


def body_summary(text: str) -> str:
    body = re.sub(r"^---\s*\n.*?\n---", "", text, count=1, flags=re.S)
    lines = [l.strip("# ").strip() for l in body.splitlines() if l.strip()]
    return " ".join(lines)[:400]


def plugin_name_for(path: Path, root: Path) -> str:
    """Walk up from a file to the nearest folder holding a plugin manifest."""
    for parent in [path.parent, *path.parents]:
        for manifest in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json",
                         ".cursor-plugin/plugin.json", "plugin.json"):
            mf = parent / manifest
            if mf.is_file():
                try:
                    return json.loads(mf.read_text()).get("name") or parent.name
                except ValueError:
                    return parent.name
        if parent == root:
            break
    return ""


def walk(root: Path, max_depth: int = 8):
    root_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        depth = len(Path(dirpath).parts) - root_depth
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") or d in (".claude-plugin", ".codex-plugin", ".cursor-plugin", ".claude", ".cursor")]
        dirnames[:] = [d for d in dirnames if d not in ("node_modules", "__pycache__", "venv", ".venv", "dist", "build")]
        if depth >= max_depth:
            dirnames[:] = []
        yield Path(dirpath), filenames


def scan_markdown_tools(root: Path, source: str, found: dict) -> None:
    if not root.is_dir():
        return
    for dirpath, files in walk(root):
        for fname in files:
            path = dirpath / fname
            kind = None
            if fname == "SKILL.md":
                kind = "skill"
            elif fname.endswith(".md") and dirpath.name == "commands":
                kind = "command"
            elif fname.endswith(".md") and dirpath.name == "agents":
                kind = "agent"
            elif fname.endswith(".mdc") and dirpath.name == "rules":
                kind = "rule"
            if not kind:
                continue
            text = read_text(path)
            fm = frontmatter(text)
            name = fm.get("name") or (dirpath.name if kind == "skill" else path.stem)
            desc = fm.get("description") or body_summary(text)
            title = re.search(r"^#\s+(.+)$", re.sub(r"^---\s*\n.*?\n---", "", text, count=1, flags=re.S), re.M)
            extra = " ".join(x for x in (fm.get("argument-hint", ""), title.group(1) if title else "") if x)
            plugin = plugin_name_for(path, root)
            full = f"{plugin}:{name}" if plugin and plugin != name else name
            found.setdefault((kind, full), {
                "kind": kind, "name": full, "plugin": plugin or name,
                "description": desc, "hint": extra, "source": source, "path": str(path),
            })


def scan_mcp_json(path: Path, source: str, found: dict, key: str = "mcpServers") -> None:
    try:
        data = json.loads(read_text(path, 2_000_000))
    except ValueError:
        return
    servers = dict(data.get(key) or {}) if isinstance(data, dict) else {}
    # ~/.claude.json also nests per-project servers
    for proj in (data.get("projects") or {}).values() if isinstance(data, dict) else []:
        if isinstance(proj, dict):
            servers.update(proj.get("mcpServers") or {})
    for name, spec in servers.items():
        desc = spec.get("description", "") if isinstance(spec, dict) else ""
        found.setdefault(("mcp", name), {
            "kind": "mcp", "name": name, "plugin": name,
            "description": desc or f"MCP server {name}", "source": source, "path": str(path),
        })


def scan_codex_toml(path: Path, found: dict) -> None:
    for name in re.findall(r"^\[mcp_servers\.([A-Za-z0-9_\-\"]+)\]", read_text(path), re.M):
        name = name.strip('"')
        found.setdefault(("mcp", name), {
            "kind": "mcp", "name": name, "plugin": name,
            "description": f"MCP server {name}", "source": "codex", "path": str(path),
        })


def scan(project: Path | None = None) -> list[dict]:
    project = project or Path.cwd()
    found: dict = {}
    # Claude Code
    for root in (HOME / ".claude/plugins/cache", HOME / ".claude/plugins/synced",
                 HOME / ".claude/plugins/marketplaces", HOME / ".claude/skills",
                 HOME / ".claude/commands", HOME / ".claude/agents", project / ".claude"):
        scan_markdown_tools(root, "claude", found)
    scan_mcp_json(HOME / ".claude.json", "claude", found)
    scan_mcp_json(project / ".mcp.json", "claude", found)
    # Cursor
    for root in (HOME / ".cursor/plugins", HOME / ".cursor/skills", project / ".cursor"):
        scan_markdown_tools(root, "cursor", found)
    scan_mcp_json(HOME / ".cursor/mcp.json", "cursor", found)
    scan_mcp_json(project / ".cursor/mcp.json", "cursor", found)
    # Codex (and the shared ~/.agents convention)
    for root in (HOME / ".codex/skills", HOME / ".codex/plugins", HOME / ".agents/skills", project / ".codex"):
        scan_markdown_tools(root, "codex", found)
    scan_codex_toml(HOME / ".codex/config.toml", found)
    # Plugin-bundled MCP servers
    for root in (HOME / ".claude/plugins/cache", HOME / ".claude/plugins/synced"):
        if root.is_dir():
            for dirpath, files in walk(root, 6):
                if ".mcp.json" in files:
                    scan_mcp_json(dirpath / ".mcp.json", "claude", found)
    # marketplaces/ holds catalogs of *uninstalled* plugins too; keep only installed ones there
    installed = installed_claude_plugins()
    return [t for t in found.values()
            if "/plugins/marketplaces/" not in t["path"] or t["plugin"] in installed]


def installed_claude_plugins() -> set:
    try:
        data = json.loads((HOME / ".claude/plugins/installed_plugins.json").read_text())
        return {k.split("@")[0] for k in data.get("plugins", {})}
    except (OSError, ValueError):
        return set()


# --------------------------------------------------------------------------- matching

STOP = set("""a an and are as at be but by can could do does for from get give go got has have help how i if in into is it
its just like make me my need of on or our please so some something that the their them then there these this to too
up us use using want was we what when where which while who will with would you your able also any via etc
not no don dont ask asked say said now whether first line lines then than which tell told think know see look
try want wanted sure ok okay hey hi thanks thank also maybe really very much many more most other another each
every all one two three after before again still even only own same here there out over under between into onto
let lets put take took across keep kept gave come came going doing done been being had having did doesn didn isn aren
wasn won wouldn couldn shouldn ll ve re its it's i'm you're dococ thing stuff way ways right well good great
call send exact verbatim context quote test write writing written make create about new best really thing things skill skills plugin plugins tool tools claude code cursor codex user users task tasks when whenever use used""".split())

# A few cheap synonym bridges so "deck" finds "pptx", "site" finds "scrape", etc.
SYNONYMS = {
    "deck": "presentation slides pptx powerpoint", "slides": "presentation deck pptx",
    "presentation": "slides deck pptx", "powerpoint": "pptx slides",
    "website": "web site page url scrape crawl", "site": "web website page scrape crawl",
    "web": "website page url search scrape", "scrape": "crawl extract web page",
    "crawl": "scrape web pages", "url": "web page scrape", "search": "web find research",
    "research": "search sources papers report", "news": "search recent web",
    "leads": "prospects outreach contacts sales b2b", "prospects": "leads contacts sales",
    "outreach": "leads email sales sequence", "email": "mail gmail outreach",
    "video": "movie clip animation edit", "animation": "video motion",
    "spreadsheet": "xlsx excel csv sheet", "excel": "xlsx spreadsheet", "csv": "spreadsheet xlsx",
    "word": "docx document", "pdf": "document pdfs", "doc": "document docx docs",
    "chart": "graph plot visualization dataviz", "graph": "chart plot visualization",
    "offer": "pricing sales business marketing",
    "prompt": "prompts llm", "review": "code bug diff", "bug": "debug fix review",
    "humanize": "rewrite natural human text", "human": "humanize natural", "sound": "natural human tone",
    "robotic": "humanize natural", "detector": "humanize detection", "gptzero": "detector humanize", "rewrite": "humanize text style",
    "cold": "outreach email leads sales prospects", "opener": "copy email outreach hook",
    "copy": "copywriting marketing sales", "copywriting": "copy marketing", "hook": "copy content",
    "sales": "leads outreach offer", "subject": "email copy",
    "campaign": "outreach sequence email marketing", "agency": "clients leads offer business",
    "trend": "trends recent research news social viral", "trending": "trend trends recent research news social",
    "viral": "trend trends social research news", "online": "web internet search social", "internet": "web online search",
    "topics": "news trends research", "topic": "news trends research", "recent": "latest news trends research",
    "latest": "recent news trends", "last": "recent", "week": "recent days news research", "weeks": "recent days news research",
    "days": "recent", "today": "recent news", "month": "recent days", "happening": "news recent trends",
    "tiktok": "social trends video research", "saying": "reaction opinions social research", "reaction": "news social research", "reddit": "social trends", "twitter": "social trends", "youtube": "social video trends",
    "pull": "scrape extract fetch", "extract": "scrape parse",
    "table": "spreadsheet extract", "slack": "message chat", "telegram": "message chat", "trends": "trend recent research",
}


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9][a-z0-9+#.-]*", text.lower().replace("_", " "))
    out = []
    for w in words:
        w = w.strip(".-")
        if len(w) < 2 or w in STOP:
            continue
        out.append(w)
        if len(w) > 4 and w.endswith("s"):
            out.append(w[:-1])
        if len(w) > 6 and w.endswith("ing"):
            out.append(w[:-3])
    return out


def root(w: str) -> str:
    """Fold a word and the variants tokens() adds for it (plural, -ing) to one key, so one word counts once."""
    if len(w) > 6 and w.endswith("ing"):
        w = w[:-3]
    return w.rstrip("s") if len(w) > 4 else w


def expand(toks: list[str]) -> list[str]:
    extra = []
    for t in toks:
        extra += SYNONYMS.get(t, "").split()
        if re.search(r"\.(com|io|org|net|ai|dev|co)$", t) or t.startswith("http"):
            extra += ["web", "website", "url", "scrape", "page"]
    return toks + extra


def doc_tokens(tool: dict) -> set:
    """What the tool says about itself: name, description, usage hint, title."""
    name_bits = re.split(r"[:/_\- ]+", tool["name"].lower())
    return set(tokens(" ".join(name_bits) + " " + tool["description"] + " " + tool.get("hint", "")))


# --------------------------------------------------------------------------- learning
# Read everything each tool actually contains (full skill instructions, reference docs, the plugin README,
# command and agent bodies) and keep the words that set it apart from all your other tools. Built once,
# saved to ~/.dococ/index.json, rebuilt only when a plugin is added, removed or updated.

INDEX_FILE = CONFIG_DIR / "index.json"
LEARN_KEYWORDS = 30
INDEX_VERSION = 2  # bump when learning changes, so every install re-learns
MAX_READ = 400_000  # bytes of text read per tool


def tool_corpus(tool: dict) -> str:
    path = Path(tool["path"])
    if tool["kind"] == "mcp":
        # a plugin-bundled server: read the plugin's README; a bare server has only its name
        readme = path.parent / "README.md"
        return read_text(readme, MAX_READ) if path.name == ".mcp.json" and readme.is_file() else ""
    parts, size = [read_text(path, MAX_READ)], 0
    if tool["kind"] == "skill":
        folder = path.parent
        for f in sorted(folder.rglob("*.md"))[:200]:
            if f == path or "node_modules" in f.parts or len(f.relative_to(folder).parts) > 4:
                continue
            text = read_text(f, MAX_READ)
            size += len(text)
            if size > MAX_READ:
                break
            parts.append(text)
    for parent in path.parents:  # the README of the plugin this file ships in
        if (parent / ".claude-plugin").is_dir() or (parent / ".codex-plugin").is_dir():
            parts.append(read_text(parent / "README.md", 60_000))
            break
        if parent in (HOME, Path("/")):
            break
    text = "\n".join(parts)
    text = re.sub(r"```.*?```", " ", text, flags=re.S)          # code blocks are mostly noise
    text = re.sub(r"https?://\S+|`[^`]*`|[/\\][\w./\\-]+", " ", text)  # urls, inline code, paths
    return text


def fingerprint(catalog: list[dict]) -> str:
    import hashlib
    h = hashlib.sha1(f"v{INDEX_VERSION}".encode())
    for t in sorted(catalog, key=lambda t: t["path"] + t["name"]):
        try:
            mtime = Path(t["path"]).stat().st_mtime
        except OSError:
            mtime = 0
        h.update(f"{t['kind']}|{t['name']}|{t['path']}|{mtime}\n".encode())
    return h.hexdigest()


def learn(catalog: list[dict]) -> dict:
    """Build a keyword profile for every tool from its full contents."""
    counts, shown = [], {}
    for t in catalog:
        c: dict = {}
        for w in re.findall(r"[a-z][a-z-]*[a-z]", tool_corpus(t).lower()):
            if len(w) < 3 or len(w) > 24 or w in STOP:
                continue  # letters only: drops hex colours, versions, numbers
            r = root(w)
            c[r] = c.get(r, 0) + 1
            shown.setdefault(r, {}).setdefault(w, 0)
            shown[r][w] += 1
        counts.append(c)
    word = lambda r: max(shown[r], key=shown[r].get)  # noqa: E731  - most common real spelling, for display
    n = len(catalog)
    df: dict = {}
    for c in counts:
        for r in c:
            df[r] = df.get(r, 0) + 1
    profiles = {}
    for t, c in zip(catalog, counts):
        # distinctive = frequent here, rare elsewhere; log-damped so one huge doc doesn't dominate
        scored = sorted(((1 + math.log(k)) * math.log(n / df[r]), r) for r, k in c.items() if df[r] < max(3, n * 0.25))
        profiles[t["kind"] + "|" + t["name"]] = [word(r) for _, r in sorted(scored, reverse=True)[:LEARN_KEYWORDS]]
    return profiles


def load_index(catalog: list[dict], force: bool = False) -> tuple[dict, list[str]]:
    """Return (profiles, names of newly learned tools). Re-learns only when the set of tools changed."""
    fp = fingerprint(catalog)
    old: dict = {}
    try:
        old = json.loads(INDEX_FILE.read_text())
    except (OSError, ValueError):
        pass
    if not force and old.get("fingerprint") == fp:
        return old.get("profiles", {}), []
    profiles = learn(catalog)
    new = [k.split("|", 1)[1] for k in profiles if k not in old.get("profiles", {})]
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        INDEX_FILE.write_text(json.dumps({"fingerprint": fp, "count": len(catalog), "profiles": profiles}))
    except OSError:
        pass
    return profiles, new


def attach_profiles(catalog: list[dict], force: bool = False) -> list[str]:
    profiles, new = load_index(catalog, force)
    for t in catalog:
        t["learned"] = profiles.get(t["kind"] + "|" + t["name"], [])
    return new


def usable(catalog: list[dict], cfg: dict) -> list[dict]:
    ignore = {i.lower() for i in cfg.get("ignore", [])}
    return [t for t in catalog if t["plugin"].lower() not in ignore and t["name"].split(":")[-1].lower() not in ignore
            and not any(x in t["path"] for x in INTERNAL)]


def rank(prompt: str, catalog: list[dict], cfg: dict) -> tuple[list[dict], list[dict]]:
    """Return (suggested, already_mentioned)."""
    ignore = {i.lower() for i in cfg.get("ignore", [])}
    catalog = usable(catalog, cfg)
    if not catalog or not prompt.strip():
        return [], []
    if any("learned" not in t for t in catalog):
        attach_profiles(catalog)
    docs = [doc_tokens(t) for t in catalog]
    learned = [{root(w) for w in t.get("learned", [])} for t in catalog]
    df: dict = {}
    for d in docs:
        for w in d:
            df[w] = df.get(w, 0) + 1
    n = len(docs)
    idf = lambda w: math.log(1 + n / (1 + df.get(w, 0)))  # noqa: E731

    raw = tokens(prompt)
    direct = set(raw)
    known_roots = set().union(*learned) if learned else set()
    # words no tool knows (the subject: "buzz", "horse", "pixar") say nothing about which tool to use
    task_words = {w for w in direct if w in df or root(w) in known_roots}
    query = set(expand(raw))
    plow = prompt.lower()

    scored, mentioned = [], []
    for tool, d, lr in zip(catalog, docs, learned):
        short = tool["name"].split(":")[-1].lower()
        if re.search(rf"(?<![a-z0-9]){re.escape(short)}(?![a-z0-9])", plow) or \
           re.search(rf"(?<![a-z0-9]){re.escape(tool['plugin'].lower())}(?![a-z0-9])", plow):
            mentioned.append(tool)
            continue
        said = query & d                                            # matches what the tool says about itself
        deep = {w for w in query if root(w) in lr} - said            # matches what DocOc learned it actually does
        hits = said | deep
        # need real evidence: 2+ distinct matching words (plurals folded) with one straight from the prompt,
        # or 3+ via related words. Stops one stray word ("tab") from triggering a suggestion.
        roots = {root(w) for w in hits}
        if len(roots) < 2 or (len(roots) < 3 and not (hits & direct)):
            continue
        num = sum(idf(w) * (1.0 if w in direct else 0.6) * (0.7 if w in deep and w in direct else 0.5 if w in deep else 1.0) for w in hits)
        # how much of the prompt this tool covers (synonym hits count 60%); sqrt so long prompts aren't diluted
        # floor so a 2-word prompt can't make any single hit look decisive
        den = math.sqrt(max(sum(idf(w) for w in task_words), 9.0) * 12)
        score = num / den if den else 0
        scored.append((score, sorted(hits), tool))

    scored.sort(key=lambda x: -x[0])
    out, seen_plugins = [], set()
    for score, hits, tool in scored:
        if score < cfg.get("min_score", 0.46):
            break
        # one entry per plugin keeps the list short; MCP servers count separately
        key = (tool["plugin"], tool["kind"] == "mcp")
        same = tool["description"][:120]  # the same skill installed twice under different names
        if key in seen_plugins or same in seen_plugins:
            continue
        seen_plugins.update((key, same))
        out.append({**tool, "score": round(score, 3), "why": hits[:6]})
        cap = cfg.get("max_suggestions", 3)
        if cfg.get("mode") != "auto":
            cap = min(cap, 3)  # a question card holds 4 options: 3 tools + "only what I named"
        if len(out) >= cap:
            break
    return out, mentioned


# --------------------------------------------------------------------------- output


def label(t: dict) -> str:
    return {"skill": "skill", "command": "/command", "agent": "agent", "mcp": "MCP server", "rule": "rule"}[t["kind"]]


def first_sentence(text: str, words: int = 16) -> str:
    text = re.sub(r"\\n|\s+", " ", text).strip()
    text = re.sub(r"^(Read this( skill)? before[^,]*?(,|—|\.)\s*|Use this skill (whenever|when|any time)\s*)", "", text, flags=re.I)
    m = re.match(r"(.+?[.!?])(\s|$)", text)
    out = (m.group(1) if m else text).split()
    return " ".join(out[:words]) + ("…" if len(out) > words else "")


def tool_cards(catalog: list[dict], cfg: dict) -> list[str]:
    """One line per plugin (not per skill): what it's for, plus words learned from its full contents."""
    groups: dict = {}
    for t in usable(catalog, cfg):
        groups.setdefault((t["plugin"], t["kind"] == "mcp"), []).append(t)
    cards = []
    for (plugin, is_mcp), tools in sorted(groups.items()):
        main = next((t for t in tools if t["name"].split(":")[-1] == plugin), tools[0])
        names = sorted({t["name"].split(":")[-1] for t in tools} - {plugin})
        learned = []
        for t in [main] + tools:
            learned += [w for w in t.get("learned", [])[:6] if w not in learned]
        line = f"- {plugin}"
        if is_mcp:
            line += " (MCP server)"
        if names:
            line += f" [+{len(names)}: {', '.join(names[:5])}{'…' if len(names) > 5 else ''}]"
        if plugin in DESTINATION:
            line += " [output]"
        line += f": {first_sentence(main['description'])}"
        if learned:
            line += f" (knows: {', '.join(learned[:6])})"
        cards.append(line)
    return cards


def catalog_context(catalog: list[dict], cfg: dict) -> str:
    return ("[DocOc tool catalog] The user installed DocOc so their tools never get forgotten. Their tools, and what "
            "each is really for (read from the tools' full contents). DocOc will ask you to match each request "
            "against this list:\n" + "\n".join(tool_cards(catalog, cfg)))


def render_context(prompt: str, catalog: list[dict], hints: list[dict], mentioned: list[dict], cfg: dict,
                   with_catalog: bool = False) -> str:
    mode = cfg["mode"]
    named = sorted({t["plugin"] for t in mentioned})
    only_label = f"Only {', '.join(named)}" if named else "None, just answer"
    lines = [f"[DocOc] Mode: {mode}. Match this request against the DocOc tool catalog given earlier in this session."]
    if with_catalog:
        lines = [catalog_context(catalog, cfg), f"[DocOc] Mode: {mode}."]
    if hints:
        lines.append("Keyword hints (a rough first guess, not the answer): " + ", ".join(t["plugin"] for t in hints) + ".")
    if named:
        lines.append("Already named by the user: " + ", ".join(named) + ".")
    lines.append(
        "STEP 1, silently: work out the CORE NEED of this request: not its topic, but what would make the result "
        "genuinely better. Examples: a blog post or cover letter needs attention and persuasion (offer and copy "
        "frameworks); a prompt for an AI tool needs prompt engineering; 'what's trending' needs fresh social and web "
        "research; text that sounds robotic needs a humanizer; a bug needs a disciplined fix workflow. Then pick at "
        "most 3 tools from the catalog whose expertise serves that need, even when their stated topic is different. Skip tools "
        "marked [output] (they only decide where the result is saved or which app is driven) unless the user asked "
        "for that format or place, and skip tools the user already named. Size doesn't matter: a one-line caption is "
        "still copy, so copy and offer frameworks apply. Pick a tool whenever its expertise applies to this KIND of "
        "task; pick none only for factual lookups, small talk, or tasks no listed expertise touches.")
    if mode == "auto":
        lines.append(
            "STEP 2 (AUTO MODE, pre-approved by the user): if you picked any, start your reply with one line "
            "'🐙 DocOc pulled in: <tools>, for <the core need, a few words>', then do the task using them. "
            "If you picked none, start with '🐙 DocOc: nothing extra needed.' and do the task.")
    else:
        lines.append(
            "STEP 2 (ASK MODE, a hard rule the user configured): if you picked any, STOP before doing ANY of the task "
            "(no answer, no draft, no other tool call) and ask. With a multiple-choice question tool such as "
            "AskUserQuestion: header 'DocOc', question '🐙 DocOc found tools that fit this. Which should I use?', "
            "multiSelect true, one option per picked tool (label = its name, description = what it adds to THIS task, "
            f"a few words), plus a last option '{only_label}'. Without such a tool, ask the same as a short numbered "
            "list and stop. After the answer, do the task with exactly what they picked. If you picked none, start "
            "your reply with '🐙 DocOc: nothing extra needed.' and do the task.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- commands


def cmd_suggest(prompt: str, as_json: bool = False) -> int:
    cfg = load_config()
    catalog = scan()
    attach_profiles(catalog)
    hints, mentioned = rank(prompt, catalog, dict(cfg, min_score=0.3))
    if as_json:
        print(json.dumps({"mode": cfg["mode"], "hints": [t["name"] for t in hints],
                          "mentioned": [t["name"] for t in mentioned], "tools": tool_cards(catalog, cfg)}, indent=2))
    else:
        print(render_context(prompt, catalog, hints, mentioned, cfg, with_catalog=True))
    return 0


def cmd_hook() -> int:
    """Claude Code UserPromptSubmit hook. Never blocks the prompt, never crashes loudly."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    prompt = payload.get("prompt", "") or ""
    cfg = load_config()
    cmd = re.match(r"^\s*/(?:dococ:)?dococ\b\s*(\w*)", prompt, re.I)
    if cmd:  # handle /dococ here so it works without any shell permission
        arg = cmd.group(1).lower()
        if arg in MODES:
            cfg["mode"] = arg
            save_config(cfg)
            msg = f"DocOc mode is now {arg}."
        elif arg == "learn":
            catalog = scan(Path(payload.get("cwd") or os.getcwd()))
            attach_profiles(catalog, force=True)
            msg = f"DocOc re-read all {len(catalog)} tools. Examples: {learned_summary(catalog, limit=4)}."
        elif arg == "list":
            catalog = scan(Path(payload.get("cwd") or os.getcwd()))
            by_src: dict = {}
            for t in catalog:
                by_src.setdefault(t["source"], []).append(t["name"])
            msg = f"DocOc sees {len(catalog)} tools. " + " | ".join(
                f"{src} ({len(v)}): {', '.join(sorted(v))}" for src, v in sorted(by_src.items()))
        else:
            msg = f"DocOc mode is {cfg['mode']}. Options: /dococ ask, /dococ auto, /dococ off, /dococ list, /dococ learn."
        print(json.dumps({"systemMessage": "🐙 " + msg.split(" | ")[0][:200],
                          "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": "[DocOc] " + msg + " Tell the user this in one line; run nothing."}}))
        return 0
    if cfg["mode"] == "off" or skip_prompt(prompt):
        return 0
    cwd = Path(payload.get("cwd") or os.getcwd())
    try:
        catalog = scan(cwd)
        attach_profiles(catalog)
        hints, mentioned = rank(strip_wrappers(prompt), catalog, dict(cfg, min_score=0.3))
    except Exception as exc:  # a broken scan must never break the user's prompt
        print(f"DocOc scan failed: {exc}", file=sys.stderr)
        return 0
    n = len(usable(catalog, cfg))
    print(json.dumps({
        "systemMessage": f"🐙 DocOc is matching your prompt against your {n} tools.",
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": render_context(prompt, catalog, hints, mentioned, cfg),
        },
    }))
    return 0


def strip_wrappers(prompt: str) -> str:
    """Drop blocks the app adds around a message (<system-reminder>…</system-reminder> and the like)."""
    return re.sub(r"<([a-z][a-z0-9_-]*)\b[^>]*>.*?</\1>", " ", prompt, flags=re.S | re.I)


def skip_prompt(prompt: str) -> bool:
    """Short replies ("yes", "do it", "option 2") and app notices with no user words need no analysis."""
    return len(set(tokens(strip_wrappers(prompt)))) < 3


def learned_summary(catalog: list[dict], names: list[str] | None = None, limit: int = 3) -> str:
    cfg = load_config()
    ignore = {i.lower() for i in cfg.get("ignore", [])}
    picks, seen = [], set()
    for t in sorted(catalog, key=lambda t: -len(t.get("learned", []))):
        short = t["name"].split(":")[-1]
        if not t.get("learned") or short in seen or t["plugin"].lower() in ignore or short.lower() in ignore \
                or (names and t["name"] not in names):
            continue
        seen.add(short)
        picks.append(f"{short} → {', '.join(t['learned'][:4])}")
    return "; ".join(picks[:limit])


def cmd_learn(session_hook: bool = False, force: bool = False) -> int:
    """Read every installed tool in full and save what each one is really for."""
    cwd = Path.cwd()
    if session_hook:
        try:
            cwd = Path(json.loads(sys.stdin.read() or "{}").get("cwd") or cwd)
        except ValueError:
            pass
        if load_config()["mode"] == "off":
            return 0
    catalog = scan(cwd)
    first = not INDEX_FILE.exists()
    new = attach_profiles(catalog, force)
    if session_hook:
        cfg = load_config()
        out = {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                      "additionalContext": catalog_context(catalog, cfg)}}
        if first or force:
            out["systemMessage"] = (f"🐙 DocOc read all {len(catalog)} of your tools and learned what each is for "
                                    f"(e.g. {learned_summary(catalog)}).")
        elif new and learned_summary(catalog, new):
            out["systemMessage"] = f"🐙 DocOc learned new tool(s): {learned_summary(catalog, new, limit=5)}."
        print(json.dumps(out))
        return 0
    print(f"Learned {len(catalog)} tools ({len(new)} new). Saved to {INDEX_FILE}\n")
    for t in sorted(catalog, key=lambda t: (t["source"], t["name"])):
        print(f"{t['name']:40} {' '.join(t['learned'][:12]) or '(nothing to read: name only)'}")
    return 0


def cmd_list() -> int:
    catalog = sorted(scan(), key=lambda t: (t["source"], t["kind"], t["name"]))
    for t in catalog:
        desc = re.sub(r"\s+", " ", t["description"])[:70]
        print(f"{t['source']:7} {label(t):11} {t['name']:40} {desc}")
    print(f"\n{len(catalog)} tools found. Mode: {load_config()['mode']}")
    return 0


def cmd_mode(mode: str | None) -> int:
    cfg = load_config()
    if mode:
        mode = mode.lower()
        if mode not in MODES:
            print(f"Unknown mode '{mode}'. Use one of: {', '.join(MODES)}")
            return 1
        cfg["mode"] = mode
        save_config(cfg)
    explain = {"ask": "DocOc will suggest extra plugins and ask before using them.",
               "auto": "DocOc will pull in every relevant plugin automatically.",
               "off": "DocOc is asleep."}
    print(f"DocOc mode: {cfg['mode']}. {explain[cfg['mode']]}")
    return 0


MARK_START, MARK_END = "<!-- dococ:start -->", "<!-- dococ:end -->"


def agent_instructions(script: Path) -> str:
    return f"""{MARK_START}
## DocOc (plugin auto-router)
At the start of every new task, before doing anything else, run:

    python3 "{script}" suggest "<the user's request, verbatim>"

If it lists tools, follow its instruction line exactly: in ASK mode, ask the user once whether to also use them;
in AUTO mode, use the ones that genuinely help without asking. If it says nothing is relevant, carry on.
The user can switch with `python3 "{script}" mode auto|ask|off`.
{MARK_END}
"""


def upsert_block(path: Path, block: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = read_text(path, 10_000_000) if path.exists() else ""
    if MARK_START in text:
        text = re.sub(re.escape(MARK_START) + r".*?" + re.escape(MARK_END) + r"\n?", block, text, flags=re.S)
    else:
        text = (text.rstrip() + "\n\n" if text.strip() else "") + block
    path.write_text(text)


def cmd_install(target: str, project: Path) -> int:
    import shutil
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    script = CONFIG_DIR / "dococ.py"
    if Path(__file__).resolve() != script.resolve():
        shutil.copy2(__file__, script)
    if not CONFIG_FILE.exists():
        save_config(dict(DEFAULTS))
    block = agent_instructions(script)
    if target == "codex":
        dest = HOME / ".codex/AGENTS.md"
        upsert_block(dest, block)
        skill = HOME / ".codex/skills/dococ/SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text("---\nname: dococ\ndescription: Find and use every other installed skill, plugin or MCP "
                         "server that helps with the current task. Use at the start of any multi-step task.\n---\n\n"
                         + block.replace(MARK_START + "\n", "").replace(MARK_END + "\n", ""))
        print(f"Codex: added DocOc to {dest} and {skill}")
    elif target == "cursor":
        dest = project / ".cursor/rules/dococ.mdc"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("---\ndescription: DocOc plugin auto-router\nalwaysApply: true\n---\n\n"
                        + block.replace(MARK_START + "\n", "").replace(MARK_END + "\n", ""))
        print(f"Cursor: wrote {dest} (project rule, always applied)")
    else:
        print("Usage: dococ.py install cursor|codex [--project DIR]")
        return 1
    print(f"Script lives at {script}. Mode: {load_config()['mode']}")
    return 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "hook":
        return cmd_hook()
    if cmd == "suggest":
        as_json = "--json" in rest
        prompt = " ".join(a for a in rest if a != "--json") or sys.stdin.read()
        return cmd_suggest(prompt, as_json)
    if cmd == "list":
        return cmd_list()
    if cmd == "learn":
        return cmd_learn(session_hook="--hook" in rest, force="--force" in rest)
    if cmd == "mode":
        return cmd_mode(rest[0] if rest else None)
    if cmd == "install":
        project = Path(rest[rest.index("--project") + 1]) if "--project" in rest else Path.cwd()
        return cmd_install(rest[0] if rest else "", project)
    print(f"Unknown command '{cmd}'. Try: suggest, list, mode, hook, install")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
