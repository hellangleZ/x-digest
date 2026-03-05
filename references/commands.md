# xreader Commands

## Primary script

`python3 ~/.openclaw/skills/xreader/scripts/xreader.py`

## Login

`python3 ~/.openclaw/skills/xreader/scripts/xreader.py open-login`

## Home timeline

`python3 ~/.openclaw/skills/xreader/scripts/xreader.py home --limit 10`

## Profile timeline

`python3 ~/.openclaw/skills/xreader/scripts/xreader.py profile OpenAI --limit 10`

## Search

`python3 ~/.openclaw/skills/xreader/scripts/xreader.py search "openclaw" --limit 10`

## Expected failure markers

- `LOGIN_REQUIRED` means X session is not logged in yet.
- `XREADER_ERROR` means CLI/browser/runtime error; return exact error text.
