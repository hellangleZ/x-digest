# x-digest (xreader skill)

Read-only X/Twitter digest skill for OpenClaw.  
Runs grouped handle digests and can deliver to Feishu.

## What this repo includes

- `scripts/xreader.py`: read-only X reader (profile/home/search/digest)
- `scripts/x_digest_to_feishu.py`: digest to Feishu bridge
- `scripts/x_daily_digest_runner.py`: serial grouped runner
- `groups.example.txt`: safe generic template for handle groups
- `INSTALL.md`: setup and systemd timer instructions

## How `groups.txt` works

- Path used by default: `~/.openclaw/x-digest/groups.txt`
- Format: one group per line, comma-separated handles, no `@`
- Recommended: 3-6 handles per line
- Example:

```txt
open_source_ai,ml_engineering,infra_updates
china_ai_news,china_tech_media,startup_watch
```

## Privacy tip

Do not commit your personal `groups.txt` if you do not want to expose who you follow.  
Commit `groups.example.txt` only, and keep real groups local.
