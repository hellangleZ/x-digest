#!/usr/bin/env python3
"""
Daily X digest runner (serial, low-memory) -> Feishu.

Design:
- Reads groups from a text file (one group per line, comma-separated handles).
- Runs groups serially, sleeps between groups to spread load.
- Uses x_digest_to_feishu.py to do: xreader digest (with --close-tabs) + Feishu send.
"""

import argparse
import subprocess
import sys
import time
from pathlib import Path
from typing import List
import os
import shutil


def _run(cmd: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True)

def _resolve_openclaw_bin() -> str:
    candidates = [
        "openclaw",
        "/home/root123/.local/bin/openclaw",
        os.path.expanduser("~/.local/bin/openclaw"),
    ]
    for c in candidates:
        if c == "openclaw":
            if shutil.which(c):
                return c
            continue
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return "openclaw"

OPENCLAW_BIN = _resolve_openclaw_bin()


def _wait_for_gateway(timeout_s: int) -> bool:
    # xreader uses `openclaw browser` which requires the gateway to be reachable.
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        proc = _run([OPENCLAW_BIN, "health", "--timeout", "3000"])
        if proc.returncode == 0:
            return True
        time.sleep(1.0)
    return False


def _read_groups(path: Path) -> List[str]:
    if not path.exists():
        raise FileNotFoundError(str(path))
    groups: List[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        # normalize: strip @, collapse spaces
        handles = [h.strip().lstrip("@") for h in s.split(",") if h.strip()]
        if handles:
            groups.append(",".join(handles))
    return groups


def main() -> int:
    p = argparse.ArgumentParser(description="Run grouped X digests serially and deliver to Feishu.")
    p.add_argument("--chat", required=True, help="Feishu target, e.g. chat:oc_... or oc_...")
    p.add_argument("--tz", default="Asia/Shanghai")
    p.add_argument(
        "--groups-file",
        default="/home/root123/.openclaw/x-digest/groups.txt",
        help="Group file: one group per line, comma-separated handles.",
    )
    p.add_argument("--pause-seconds", type=int, default=90, help="Sleep between groups.")
    p.add_argument("--max-scrolls", type=int, default=12)
    p.add_argument("--max-tweets-per-handle", type=int, default=60)
    p.add_argument("--max-items-per-handle", type=int, default=8)
    p.add_argument("--gateway-wait-seconds", type=int, default=90)
    p.add_argument(
        "--translate",
        action="store_true",
        help="Translate digest to Chinese via `openclaw agent` before delivery (best-effort).",
    )
    p.add_argument(
        "--translate-agent",
        default="orch",
        help="Agent id used for translation when --translate is set (default: orch).",
    )
    p.add_argument(
        "--translate-timeout-seconds",
        type=int,
        default=240,
        help="Timeout seconds for the translation agent call (default: 240).",
    )
    p.add_argument(
        "--include-original",
        action="store_true",
        help="Include the English original after the Chinese translation (only meaningful with --translate).",
    )
    args = p.parse_args()

    groups = _read_groups(Path(args.groups_file))
    if not groups:
        print("no groups configured", file=sys.stderr)
        return 2

    if not _wait_for_gateway(int(args.gateway_wait_seconds)):
        # Best-effort notify.
        _run(
            [
                OPENCLAW_BIN,
                "message",
                "send",
                "--channel",
                "feishu",
                "--target",
                str(args.chat),
                "--message",
                "[x-digest] gateway not reachable; skip run",
            ]
        )
        return 1

    tool = "/home/root123/.openclaw/skills/xreader/scripts/x_digest_to_feishu.py"
    for idx, handles in enumerate(groups, 1):
        header = f"[x-digest] group {idx}/{len(groups)}: {handles}"
        _run(
            [
                OPENCLAW_BIN,
                "message",
                "send",
                "--channel",
                "feishu",
                "--target",
                str(args.chat),
                "--message",
                header,
            ]
        )

        cmd = [
            tool,
            "--chat",
            str(args.chat),
            "--handles",
            handles,
            "--tz",
            str(args.tz),
            "--max-scrolls",
            str(int(args.max_scrolls)),
            "--max-tweets-per-handle",
            str(int(args.max_tweets_per_handle)),
            "--max-items-per-handle",
            str(int(args.max_items_per_handle)),
        ]
        if bool(args.translate):
            cmd.extend(
                [
                    "--translate",
                    "--translate-agent",
                    str(args.translate_agent),
                    "--translate-timeout-seconds",
                    str(int(args.translate_timeout_seconds)),
                ]
            )
            if bool(args.include_original):
                cmd.append("--include-original")
        proc = _run(cmd)
        if bool(args.translate):
            # x_digest_to_feishu.py emits a single-line marker to stderr.
            marker = ""
            if proc.stderr:
                for line in proc.stderr.splitlines():
                    if line.strip().startswith("X_DIGEST_TRANSLATE="):
                        marker = line.strip()
                        break
            if marker:
                print(f"[x-digest] {marker} handles={handles}", file=sys.stderr)
            else:
                print(f"[x-digest] X_DIGEST_TRANSLATE=unknown handles={handles}", file=sys.stderr)
        if proc.returncode != 0:
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            msg = "[x-digest] group failed\n"
            msg += (out or err)[:1500]
            _run(
                [
                    OPENCLAW_BIN,
                    "message",
                    "send",
                    "--channel",
                    "feishu",
                    "--target",
                    str(args.chat),
                    "--message",
                    msg,
                ]
            )
            # Stop early on login failure.
            if "LOGIN_REQUIRED" in out or "LOGIN_REQUIRED" in err:
                return 2

        if idx != len(groups) and int(args.pause_seconds) > 0:
            time.sleep(int(args.pause_seconds))

    _run(
        [
            OPENCLAW_BIN,
            "message",
            "send",
            "--channel",
            "feishu",
            "--target",
            str(args.chat),
            "--message",
            "[x-digest] done",
        ]
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
