---
name: xreader
description: Stable read-only X/Twitter skill using local OpenClaw browser CLI scripts (not extension relay). Use when users ask to open X login, read home timeline, read a profile, or search tweets without posting/liking/replying.
---

# xreader

Use the bundled script for reliable read-only X/Twitter access.

## Scope

- Allowed: open login, read home timeline, read profile timeline, search tweets.
- Not allowed by default: post, like, repost, follow, reply.

## Commands

Script path:
`~/.openclaw/skills/xreader/scripts/xreader.py`

Open login page:
`python3 ~/.openclaw/skills/xreader/scripts/xreader.py open-login`

Read home timeline (10 by default):
`python3 ~/.openclaw/skills/xreader/scripts/xreader.py home --limit 10`

Read profile:
`python3 ~/.openclaw/skills/xreader/scripts/xreader.py profile OpenAI --limit 10`

Search:
`python3 ~/.openclaw/skills/xreader/scripts/xreader.py search "openclaw" --limit 10`

## Login Bootstrap (first-time only)

- Run `open-login`.
- Ask the user to complete login (and 2FA) in that browser profile session.
- If output contains `LOGIN_REQUIRED`, login has not been completed yet.

## Guardrails

- If user asks to publish or interact (post/like/reply/repost/follow), decline and keep read-only mode.
- If script returns `XREADER_ERROR`, report the exact error and one concrete next step.
