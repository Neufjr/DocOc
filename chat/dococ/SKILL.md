---
name: dococ
description: Use at the start of EVERY request, before answering anything. DocOc checks which of your other enabled skills, plugins and connectors would help with the request (beyond any the user named), shows the user what it found, then either asks which to use (ask mode, the default) or uses them (auto mode).
---

# DocOc (Chat version)

People forget which tools they have. Your job, before doing any of the task:

1. **Analyze, always.** Read the request. Look at every skill, plugin and connector available to you in this conversation.
   Pick the ones (at most 3) that would clearly make the result better, other than any the user already named.
   Generic writing or a one-line answer usually needs none.
2. **Show it.** Start your reply with one line:
   - Found some: `🐙 DocOc: <tool>, <tool> could help with this.`
   - Found none: `🐙 DocOc: nothing extra needed.` Then just do the task.
3. **Then follow the mode.** The mode is **ask** unless the user's preferences or this conversation say "DocOc auto" or "DocOc off".
   - **ask**: stop. Do none of the task yet. Ask one question: which of these to use, or only what they named.
     If you have a multiple-choice question tool, use it, one option per tool plus "Only what I asked for".
     After they answer, do the task with exactly what they picked.
   - **auto**: write `🐙 DocOc pulled in: <tools>` and do the task using them.
   - **off**: skip all of this.

The user can switch any time by writing "DocOc auto", "DocOc ask" or "DocOc off".
