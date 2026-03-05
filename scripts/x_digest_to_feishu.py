#!/usr/bin/env python3
"""
Serial X digest -> Feishu delivery (no agentTurn / no LLM).

Why:
- Browser automation can be memory-heavy; run serially and close tabs.
- Avoid long-running agent turns that can hang on model 429/timeouts.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
import shutil
import hashlib
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import List


def _run(cmd: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True)

def _resolve_openclaw_bin() -> str:
    candidates = [
        "openclaw",
        "/home/root123/.local/bin/openclaw",
        str(Path("~/.local/bin/openclaw").expanduser()),
    ]
    for c in candidates:
        if c == "openclaw":
            if shutil.which(c):
                return c
            continue
        if Path(c).is_file() and os.access(c, os.X_OK):
            return c
    return "openclaw"

OPENCLAW_BIN = _resolve_openclaw_bin()

def _load_simple_env_file(path: str) -> None:
    """
    Minimal dotenv loader for our own runtime.
    We only need a couple of keys; keep parsing conservative.
    """
    try:
        p = Path(path).expanduser()
        if not p.exists():
            return
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip("'").strip('"')
            if k and v and k not in os.environ:
                os.environ[k] = v
    except Exception:
        return

def _ensure_xai_env_loaded() -> None:
    # For systemd runs, EnvironmentFile usually sets this already.
    if (os.environ.get("XAI_API_KEY") or "").strip():
        return
    _load_simple_env_file("/home/root123/.openclaw/xai.env")
    _load_simple_env_file("~/.openclaw/xai.env")

def _looks_like_internal_error(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return True
    # Common gateway/JS runtime errors that sometimes leak as "text payloads".
    needles = [
        "Cannot read properties of null",
        "gateway closed (1006",
        "Playwright is not available in this gateway build",
        "errorCode=UNAVAILABLE",
        "XREADER_ERROR:",
        "Internal Server Error",
    ]
    return any(n in s for n in needles)


def _chunk_text(s: str, limit: int) -> List[str]:
    s = s.replace("\r\n", "\n")
    if len(s) <= limit:
        return [s]
    out: List[str] = []
    buf: List[str] = []
    size = 0
    # Chunk by paragraphs first, then hard-split as last resort.
    for para in s.split("\n\n"):
        part = para + "\n\n"
        if len(part) > limit:
            # flush
            if buf:
                out.append("".join(buf).rstrip() + "\n")
                buf, size = [], 0
            # hard split
            start = 0
            while start < len(part):
                out.append(part[start : start + limit])
                start += limit
            continue
        if size + len(part) > limit and buf:
            out.append("".join(buf).rstrip() + "\n")
            buf, size = [], 0
        buf.append(part)
        size += len(part)
    if buf:
        out.append("".join(buf).rstrip() + "\n")
    return out


def _normalize_for_feishu_text(s: str) -> str:
    """
    Feishu "text" messages have their own markdown-ish rendering.
    If the payload contains Markdown headings (#/##) without line breaks,
    Feishu can render the whole message in a huge font.
    To keep digest readable, demote headings to plain-text markers and
    restore basic newlines for headings/bullets when the model collapsed them.
    """
    s = (s or "").replace("\r\n", "\n")
    if not s.strip():
        return s

    # If the model collapsed newlines, headings/bullets may appear mid-line.
    # Insert line breaks before common structures.
    s = re.sub(r"[ \t]+(#{1,6})[ \t]+", r"\n\1 ", s)
    s = re.sub(r"(?<!\n)[ \t]+-[ \t]+", r"\n- ", s)

    out_lines: List[str] = []
    for raw in s.split("\n"):
        line = raw.rstrip()
        m = re.match(r"^\s*(#{1,6})\s+(.*)\s*$", line)
        if m:
            title = m.group(2).strip()
            # Replace Markdown heading with a plain-text bracket title.
            out_lines.append(f"【{title}】" if title else "")
            continue
        out_lines.append(line)

    # Avoid too many consecutive blank lines.
    normalized = "\n".join(out_lines)
    # Absolute safety: any remaining heading markers at line start can still
    # trigger huge-font rendering in Feishu. Replace them with fullwidth chars.
    normalized = re.sub(r"(^|\n)(\s*)(#{1,6})(\s+)", lambda m: m.group(1) + m.group(2) + ("＃" * len(m.group(3))) + m.group(4), normalized)
    normalized = re.sub(r"\n{4,}", "\n\n\n", normalized).strip() + "\n"
    return normalized


def _stamp_yyyymmdd(tz: str) -> str:
    try:
        z = ZoneInfo(tz)
    except Exception:
        z = ZoneInfo("Asia/Shanghai")
    return datetime.now(z).strftime("%Y%m%d")


def _safe_slug(s: str, max_len: int = 60) -> str:
    s = (s or "").strip()
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    if not s:
        return "digest"
    return s[:max_len]


def _archive_digest(*, tz: str, handles: str, text: str) -> None:
    """
    Persist a copy of what we sent to Feishu so downstream weekly reports can
    use local archives as the only source of truth.
    """
    try:
        stamp = _stamp_yyyymmdd(tz)
        base_dir = Path("~/.openclaw/digests/x-digest/daily").expanduser()
        base_dir.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha1(handles.encode("utf-8")).hexdigest()[:10]
        name = f"x-digest-{stamp}-{_safe_slug(handles, 40)}-{h}.md"
        out = base_dir / name
        out.write_text(text.strip() + "\n", encoding="utf-8")
    except Exception:
        return


def _translate_via_openclaw_agent(
    *,
    agent_id: str,
    text: str,
    timeout_seconds: int,
) -> str | None:
    """
    Best-effort translation using the Gateway-backed agent (`openclaw agent`).
    Returns translated text on success; None on failure.
    """
    agent_id = (agent_id or "").strip()
    if not agent_id:
        return None

    return _translate_impl(
        prompt=_build_translate_prompt(text),
        agent_id=agent_id,
        timeout_seconds=timeout_seconds,
    )


def _build_translate_prompt(text: str) -> str:
    # Keep prompt tight and deterministic: preserve structure + URLs.
    return (
        "把下面的 X 摘要翻译成中文，读着舒服一些。\n"
        "如果原文里已经是中文的句子/段落，请原样保留，不要改写。\n"
        "\n"
        "硬性要求：\n"
        "- 保留原有 Markdown 结构（标题、列表、分段）。\n"
        "- 必须保留换行（不要把多行内容压成一行）。\n"
        "- 所有 URL 必须原样保留，不要改写/加参数。\n"
        "- @handle、数量（例如“(5条)”）原样保留。\n"
        "- 不要新增事实、不要脑补。\n"
        "- 只输出翻译后的 Markdown 文本本身（不要解释你做了什么）。\n"
        "\n"
        "原文：\n"
        "-----\n"
        f"{text}\n"
        "-----\n"
    )


def _translate_via_xai(
    *,
    prompt: str,
    timeout_seconds: int,
) -> str | None:
    """
    Best-effort translation via xAI OpenAI-compatible API.
    Enabled only when XAI_API_KEY is present.
    """
    _ensure_xai_env_loaded()
    api_key = (os.environ.get("XAI_API_KEY") or "").strip()
    if not api_key:
        return None
    base_url = (os.environ.get("XAI_BASE_URL") or "https://api.x.ai/v1").strip().rstrip("/")
    model = (os.environ.get("XAI_MODEL") or "grok-4-1-fast-reasoning").strip()
    if not model:
        return None

    url = f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "stream": False,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": "You are a translation engine. Output ONLY the translated Markdown text."},
            {"role": "user", "content": prompt},
        ],
    }
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )

    # Small retry on 429/5xx.
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=max(5, int(timeout_seconds))) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            choices = data.get("choices") if isinstance(data, dict) else None
            if isinstance(choices, list) and choices:
                msg = choices[0].get("message") if isinstance(choices[0], dict) else None
                content = msg.get("content") if isinstance(msg, dict) else None
                if isinstance(content, str) and content.strip():
                    return content.strip()
            return None
        except urllib.error.HTTPError as e:
            # Read body for diagnostics, but do not leak secrets.
            try:
                err_body = e.read().decode("utf-8", errors="replace")
            except Exception:
                err_body = ""
            if e.code in (429,) or 500 <= int(e.code) <= 599:
                if attempt < 2:
                    time.sleep(1.5 * (2**attempt))
                    continue
            print(
                f"[x-digest][translate] xai failed http={e.code} body={(err_body or '')[:200].replace(chr(10),' ')}",
                file=sys.stderr,
            )
            return None
        except Exception as e:
            if attempt < 2:
                time.sleep(1.0 * (2**attempt))
                continue
            print(f"[x-digest][translate] xai exception: {type(e).__name__}", file=sys.stderr)
            return None
    return None


def _translate_impl(*, prompt: str, agent_id: str, timeout_seconds: int) -> str | None:
    """
    Translation strategy:
    1) Try OpenClaw agent (fast path).
    2) If it fails (429/gateway churn/json issues), fall back to xAI if configured.
    """
    agent_id = (agent_id or "").strip()
    if not agent_id:
        # No agent configured; allow xAI-only mode.
        return _translate_via_xai(prompt=prompt, timeout_seconds=timeout_seconds)

    proc = _run(
        [
            OPENCLAW_BIN,
            "agent",
            "--agent",
            agent_id,
            "--thinking",
            "minimal",
            "--timeout",
            str(int(timeout_seconds)),
            "--json",
            "--message",
            prompt,
        ]
    )
    if proc.returncode != 0:
        # Keep this short; it goes to systemd journal.
        err = (proc.stderr or proc.stdout or "").strip().replace("\n", " ")
        if err:
            err = err[:400]
        print(f"[x-digest][translate] openclaw agent failed rc={proc.returncode} err={err}", file=sys.stderr)
        fallback = _translate_via_xai(prompt=prompt, timeout_seconds=timeout_seconds)
        if fallback:
            print("[x-digest][translate] fallback=xai ok", file=sys.stderr)
        return fallback
    raw = (proc.stdout or "").strip()
    if not raw:
        print("[x-digest][translate] openclaw agent returned empty stdout", file=sys.stderr)
        fallback = _translate_via_xai(prompt=prompt, timeout_seconds=timeout_seconds)
        if fallback:
            print("[x-digest][translate] fallback=xai ok", file=sys.stderr)
        return fallback

    # `openclaw agent --json` should emit a single JSON blob to stdout, but in
    # practice stdout may contain extra noise (warnings/log lines). Be robust:
    # try parsing the last JSON-looking line first, then fall back to whole text.
    data = None
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if not (ln.startswith("{") and ln.endswith("}")):
            continue
        try:
            data = json.loads(ln)
            break
        except Exception:
            continue
    if data is None:
        try:
            data = json.loads(raw)
        except Exception:
            tail = " | ".join(lines[-3:])[:400] if lines else ""
            print(f"[x-digest][translate] json parse failed (fallback) stdout_tail={tail}", file=sys.stderr)
            fallback = _translate_via_xai(prompt=prompt, timeout_seconds=timeout_seconds)
            if fallback:
                print("[x-digest][translate] fallback=xai ok", file=sys.stderr)
            return fallback
    result = data.get("result") if isinstance(data, dict) else None
    payloads = result.get("payloads") if isinstance(result, dict) else None
    if not isinstance(payloads, list) or not payloads:
        fallback = _translate_via_xai(prompt=prompt, timeout_seconds=timeout_seconds)
        if fallback:
            print("[x-digest][translate] fallback=xai ok", file=sys.stderr)
        return fallback
    parts: List[str] = []
    for p in payloads:
        if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"].strip():
            parts.append(p["text"].strip())
    merged = "\n\n".join(parts).strip()
    if not merged or _looks_like_internal_error(merged):
        # Treat this as a translation failure so we can fall back.
        preview = (merged or "").replace("\n", " ")[:200]
        print(f"[x-digest][translate] suspicious agent output; fallback (preview={preview})", file=sys.stderr)
        fallback = _translate_via_xai(prompt=prompt, timeout_seconds=timeout_seconds)
        if fallback:
            print("[x-digest][translate] fallback=xai ok", file=sys.stderr)
        return fallback
    return merged


def _translate_chunked_via_openclaw_agent(
    *,
    agent_id: str,
    text: str,
    timeout_seconds: int,
    chunk_limit: int,
) -> str | None:
    """
    Translate in smaller chunks to reduce timeouts on long digests.
    All-or-nothing: if any chunk fails, return None.
    """
    chunk_limit = int(chunk_limit)
    if chunk_limit <= 500:
        chunk_limit = 500
    chunks = _chunk_text(text, chunk_limit)
    if not chunks:
        return None
    if len(chunks) == 1:
        return _translate_via_openclaw_agent(
            agent_id=agent_id,
            text=text,
            timeout_seconds=int(timeout_seconds),
        )

    out: List[str] = []
    per_chunk_timeout = max(30, int(timeout_seconds) // max(1, len(chunks)))
    for i, ch in enumerate(chunks, 1):
        translated = _translate_via_openclaw_agent(
            agent_id=agent_id,
            text=f"[第{i}/{len(chunks)}段]\n{ch}",
            timeout_seconds=int(per_chunk_timeout),
        )
        if not translated:
            return None
        out.append(translated.strip())
    merged = "\n\n".join(out).strip()
    return merged or None


def _best_effort_write_text(path: str, text: str) -> None:
    try:
        p = Path(path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + f".{p.stat().st_mtime_ns if p.exists() else 0}.tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(p)
    except Exception:
        # best-effort; do not block delivery
        return


def main() -> int:
    p = argparse.ArgumentParser(description="Run xreader digest serially and deliver to Feishu.")
    p.add_argument("--profile", default="openclaw", help="OpenClaw browser profile (default: openclaw)")
    p.add_argument("--tz", default="Asia/Shanghai", help="Timezone for digest date math (default: Asia/Shanghai)")
    p.add_argument(
        "--chat",
        required=True,
        help="Feishu target chat id. Use `chat:oc_...` (DM) or `oc_...`.",
    )
    p.add_argument(
        "--handles",
        required=True,
        help="Comma-separated handles, e.g. OpenAI,sama,elonmusk",
    )
    p.add_argument("--max-tweets-per-handle", type=int, default=60)
    p.add_argument("--max-scrolls", type=int, default=18)
    p.add_argument("--max-items-per-handle", type=int, default=8)
    p.add_argument(
        "--chunk-limit",
        type=int,
        default=1700,
        help="Max chars per Feishu message (safety under platform limits).",
    )
    p.add_argument(
        "--debug-out",
        default="~/.openclaw/x-digest/last_sent.md",
        help="Best-effort: write the final message body to this path (default: ~/.openclaw/x-digest/last_sent.md).",
    )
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
        "--translate-chunk-limit",
        type=int,
        default=6000,
        help="Chunk size (chars) used to retry translation for long digests (default: 6000).",
    )
    p.add_argument(
        "--include-original",
        action="store_true",
        help="Include the English original after the Chinese translation (only meaningful with --translate).",
    )
    args = p.parse_args()

    chat = str(args.chat).strip()
    if chat.startswith("chat:"):
        chat = chat[len("chat:") :]
    if not chat.startswith("oc_"):
        print(f"bad --chat: expected chat:oc_... or oc_..., got: {args.chat}", file=sys.stderr)
        return 2

    handles = ",".join([h.strip().lstrip("@") for h in str(args.handles).split(",") if h.strip()])
    if not handles:
        print("no handles", file=sys.stderr)
        return 2

    xreader = "/home/root123/.openclaw/skills/xreader/scripts/xreader.py"
    digest_cmd = [
        "python3",
        xreader,
        "--profile",
        args.profile,
        "--tz",
        args.tz,
        "digest",
        handles,
        "--max-tweets-per-handle",
        str(args.max_tweets_per_handle),
        "--max-scrolls",
        str(args.max_scrolls),
        "--max-items-per-handle",
        str(args.max_items_per_handle),
        "--close-tabs",
    ]
    proc = _run(digest_cmd)
    original = (proc.stdout or "").strip()
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        if "LOGIN_REQUIRED" in original or "LOGIN_REQUIRED" in err:
            original = "X 登录失效，需要重新登录（xreader open-login）"
        else:
            original = f"xreader failed (code={proc.returncode})\n{(original or err)[:1800]}"

    # Always keep a local copy of the raw digest for troubleshooting (never blocks delivery).
    _best_effort_write_text("~/.openclaw/x-digest/last_original.md", "[x-digest]\n" + original)

    # Optional: translate via model, but never block delivery.
    body = original
    translate_status: str | None = None
    if bool(args.translate) and original.strip():
        translated = _translate_via_openclaw_agent(
            agent_id=str(args.translate_agent),
            text=original,
            timeout_seconds=int(args.translate_timeout_seconds),
        )
        if not translated:
            # Retry in chunks: helps when the digest is long or the agent times out.
            translated = _translate_chunked_via_openclaw_agent(
                agent_id=str(args.translate_agent),
                text=original,
                timeout_seconds=int(args.translate_timeout_seconds),
                chunk_limit=int(args.translate_chunk_limit),
            )
        if translated:
            translate_status = "ok"
            if bool(args.include_original):
                body = "## 中文译文\n" + translated.strip() + "\n\n## English (Original)\n" + original.strip()
            else:
                body = translated.strip()
        else:
            translate_status = "failed"

    # Single-line marker for higher-level runners (no content).
    if bool(args.translate):
        status = translate_status or "skipped"
        print(f"X_DIGEST_TRANSLATE={status}", file=sys.stderr)

    # If translation is enabled but failed, fall back to English (original).
    # User preference: do NOT send bilingual content; send only one version.
    if bool(args.translate) and translate_status == "failed":
        body = original.strip()

    # Always include a small header so multiple sends are recognizable.
    header = "[x-digest]\n"
    # Feishu text rendering can make Markdown headings huge; normalize before send.
    body = _normalize_for_feishu_text(body)
    # Local debug: write the final body we intend to send (header included).
    if isinstance(args.debug_out, str) and args.debug_out.strip():
        _best_effort_write_text(str(args.debug_out), header + body)

    # Archive the final version (same as what we send), for weekly reports/retention.
    _archive_digest(tz=str(args.tz), handles=handles, text=header + body)

    chunks = _chunk_text(header + body, int(args.chunk_limit))
    for i, chunk in enumerate(chunks, 1):
        prefix = f"({i}/{len(chunks)})\n" if len(chunks) > 1 else ""
        send_cmd = [
            OPENCLAW_BIN,
            "message",
            "send",
            "--channel",
            "feishu",
            "--target",
            chat,
            "--message",
            prefix + chunk,
        ]
        sent = _run(send_cmd)
        if sent.returncode != 0:
            print((sent.stderr or sent.stdout or "send failed").strip(), file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
