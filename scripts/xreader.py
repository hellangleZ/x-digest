#!/usr/bin/env python3
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from datetime import datetime, timedelta, timezone

try:
    # Python 3.9+
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None  # type: ignore

# Browser port used by xreader (OpenClaw browser default)
BROWSER_PORT = 18800

def _resolve_openclaw_bin() -> str:
    """
    Prefer PATH, but provide a stable fallback for systemd/cron shells that may
    not have ~/.local/bin on PATH.
    """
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

def cleanup_browser_port() -> None:
    """Clean up any stray browser processes holding the port before starting.
    This prevents PortInUseError from previous crashed runs.
    """
    try:
        # Only kill the *listener* on the Chrome DevTools port.
        # Some other processes (e.g. the gateway) may hold client connections to
        # the port; killing them would break the whole systemd service.
        result = subprocess.run(
            ["lsof", "-nP", "-t", f"-iTCP:{BROWSER_PORT}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=5
        )
        pids = (result.stdout or "").strip().split()
        if pids:
            import os
            for pid in pids:
                if pid.isdigit():
                    try:
                        os.kill(int(pid), 9)
                        print(f"[xreader] Cleaned up stray browser process: PID {pid}")
                    except ProcessLookupError:
                        pass
    except FileNotFoundError:
        # lsof not available, try alternative
        pass
    except Exception:
        # Best-effort cleanup, don't fail if we can't clean
        pass


def run_browser(profile: str, args: List[str]) -> Dict[str, Any]:
    cmd = [OPENCLAW_BIN, "browser", "--browser-profile", profile, "--json"] + args
    proc = subprocess.run(cmd, capture_output=True, text=True)
    out = (proc.stdout or "").strip()
    if proc.returncode != 0:
        err = (proc.stderr or out or "browser command failed").strip()
        raise RuntimeError(err)
    try:
        return json.loads(out)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid browser json: {out[:300]}") from exc


def ensure_browser_running(profile: str) -> None:
    # Important: do NOT proactively kill the CDP port.
    # The OpenClaw gateway manages Chrome; killing it every run makes X login
    # flaky and increases memory churn. Only clean up if start fails.
    status = run_browser(profile, ["status"])
    if status.get("running") and status.get("cdpReady"):
        return
    try:
        run_browser(profile, ["start"])
        return
    except Exception as exc:
        msg = str(exc)
        # Heuristic: only attempt cleanup on address-in-use style errors.
        if any(s in msg.lower() for s in ["eaddrinuse", "address already in use", "portinuse", "port in use"]):
            cleanup_browser_port()
            time.sleep(0.3)
            run_browser(profile, ["start"])
            return
        raise


def extract_tweets(profile: str, target_id: str) -> Dict[str, Any]:
    fn = r'''() => {
  const href = location.href;
  const title = document.title || "";
  const retryButton = Array.from(document.querySelectorAll('button')).find((b) => {
    const t = (b.textContent || '').trim().toLowerCase();
    return t === 'retry' || t === '重试';
  });
  const hasError = !!document.body?.innerText?.includes('Something went wrong');

  const articles = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
  const tweets = [];
  for (const article of articles) {
    const textNode = article.querySelector('div[data-testid="tweetText"]');
    const text = (textNode?.textContent || '').trim();

    const timeNode = article.querySelector('time');
    const createdAt = timeNode?.getAttribute('datetime') || '';

    const linkNode = article.querySelector('a[href*="/status/"]');
    const url = linkNode?.href || '';

    let author = '';
    const userBlock = article.querySelector('div[data-testid="User-Name"]');
    if (userBlock) {
      const spans = Array.from(userBlock.querySelectorAll('span'));
      for (const s of spans) {
        const t = (s.textContent || '').trim();
        if (t.startsWith('@')) {
          author = t;
          break;
        }
      }
      if (!author && spans.length > 0) {
        author = (spans[0].textContent || '').trim();
      }
    }

    if (text && url) tweets.push({ author, text, createdAt, url });
  }

  return {
    href,
    title,
    hasError,
    canRetry: !!retryButton,
    tweets,
  };
}'''
    res = run_browser(profile, ["evaluate", "--target-id", target_id, "--fn", fn])
    result = res.get("result")
    if not isinstance(result, dict):
        return {"href": "", "tweets": [], "hasError": False, "canRetry": False, "title": ""}
    return result


def click_retry_if_present(profile: str, target_id: str) -> None:
    fn = r'''() => {
  const btn = Array.from(document.querySelectorAll('button')).find((b) => {
    const t = (b.textContent || '').trim().toLowerCase();
    return t === 'retry' || t === '重试';
  });
  if (btn) {
    btn.click();
    return { clicked: true };
  }
  return { clicked: false };
}'''
    run_browser(profile, ["evaluate", "--target-id", target_id, "--fn", fn])


def scroll_once(profile: str, target_id: str) -> None:
    fn = "() => { window.scrollBy(0, 2400); return { ok: true }; }"
    run_browser(profile, ["evaluate", "--target-id", target_id, "--fn", fn])


def format_tweets(tweets: List[Dict[str, Any]], limit: int) -> str:
    rows: List[str] = []
    for idx, t in enumerate(tweets[:limit], 1):
        author = (t.get("author") or "").strip() or "(unknown)"
        text = " ".join((t.get("text") or "").split())
        url = (t.get("url") or "").strip()
        if len(text) > 160:
            text = text[:160] + "..."
        rows.append(f"{idx}. {author} - {text}\n   {url}")
    return "\n".join(rows) if rows else "(no tweets found)"


def _parse_created_at(raw: str) -> Optional[datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _tzinfo(tz_name: str) -> timezone:
    name = (tz_name or "").strip() or "Asia/Shanghai"
    if ZoneInfo is None:
        return datetime.now().astimezone().tzinfo or timezone.utc
    return ZoneInfo(name)  # type: ignore[return-value]


def _yesterday_range(tz_name: str) -> Tuple[datetime, datetime, str]:
    tz = _tzinfo(tz_name)
    now = datetime.now(tz)
    start_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = start_today - timedelta(days=1)
    end = start_today
    label = start.strftime("%Y-%m-%d")
    return start, end, label


def _filter_by_range(tweets: List[Dict[str, Any]], start: datetime, end: datetime) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for t in tweets:
        dt = _parse_created_at(str(t.get("createdAt") or ""))
        if not dt:
            continue
        local_dt = dt.astimezone(start.tzinfo)
        if start <= local_dt < end:
            out.append(t)
    return out


def _open_and_collect(
    profile: str,
    url: str,
    min_count: int,
    max_scrolls: int,
    *,
    stop_before: Optional[datetime] = None,
    close_tab: bool = False,
) -> Tuple[List[Dict[str, Any]], str]:
    ensure_browser_running(profile)
    opened = run_browser(profile, ["open", url])
    target_id = opened.get("targetId", "")

    tweets: List[Dict[str, Any]] = []
    href = ""
    try:
        for _ in range(max_scrolls):
            state = extract_tweets(profile, target_id)
            href = state.get("href", "")
            if state.get("hasError") and state.get("canRetry"):
                click_retry_if_present(profile, target_id)
                time.sleep(1.2)
                continue
            tweets = state.get("tweets") or []
            if stop_before is not None and tweets:
                # If we've already reached content older than the cutoff, further scrolling
                # will only go farther back in time; stop early to avoid deep scrolling.
                oldest: Optional[datetime] = None
                for t in tweets:
                    dt = _parse_created_at(str(t.get("createdAt") or ""))
                    if not dt:
                        continue
                    local_dt = dt.astimezone(stop_before.tzinfo)
                    if oldest is None or local_dt < oldest:
                        oldest = local_dt
                if oldest is not None and oldest < stop_before:
                    break
            if len(tweets) >= min_count:
                break
            scroll_once(profile, target_id)
            time.sleep(1.0)
    finally:
        if close_tab and target_id:
            try:
                run_browser(profile, ["close", target_id])
            except Exception:
                # Best-effort cleanup; don't fail the caller for a close error.
                pass
    return tweets, href


def _format_digest_section(handle: str, tweets: List[Dict[str, Any]], max_items: int) -> str:
    h = handle.strip().lstrip("@")
    if not tweets:
        return f"## @{h}\n(昨天无推文或未抓到)\n"
    shown = min(len(tweets), max_items)
    suffix = f"（显示前{shown}条）" if shown < len(tweets) else ""
    lines = [f"## @{h} ({len(tweets)}条){suffix}"]
    for t in tweets[:shown]:
        text = " ".join((t.get("text") or "").split())
        if len(text) > 180:
            text = text[:180] + "..."
        url = (t.get("url") or "").strip()
        lines.append(f"- {text}\n  {url}")
    return "\n".join(lines) + "\n"


def cmd_open_login(profile: str) -> int:
    ensure_browser_running(profile)
    opened = run_browser(profile, ["open", "https://x.com/i/flow/login"])
    target_id = opened.get("targetId", "")
    print(f"LOGIN_PAGE_OPENED target={target_id} url=https://x.com/i/flow/login")
    print("请在该会话完成登录（含2FA），完成后再运行 home/profile/search 命令。")
    return 0


def cmd_home(profile: str, limit: int) -> int:
    tweets, href = _open_and_collect(profile, "https://x.com/home", limit, 8)
    if "/i/flow/login" in href or href.endswith("/login"):
        print("LOGIN_REQUIRED: 当前会话未登录 X，请先运行 open-login 并完成登录。")
        return 2
    print(format_tweets(tweets, limit))
    return 0


def cmd_profile(profile: str, handle: str, limit: int) -> int:
    h = handle.strip().lstrip("@")
    tweets, href = _open_and_collect(profile, f"https://x.com/{h}", limit, 8)
    if "/i/flow/login" in href or href.endswith("/login"):
        print("LOGIN_REQUIRED: 当前会话未登录 X，请先运行 open-login 并完成登录。")
        return 2
    print(format_tweets(tweets, limit))
    return 0


def cmd_search(profile: str, query: str, limit: int) -> int:
    q = query.strip()
    tweets, href = _open_and_collect(profile, f"https://x.com/search?q={q}&src=typed_query&f=live", limit, 8)
    if "/i/flow/login" in href or href.endswith("/login"):
        print("LOGIN_REQUIRED: 当前会话未登录 X，请先运行 open-login 并完成登录。")
        return 2
    print(format_tweets(tweets, limit))
    return 0


def cmd_digest(
    profile: str,
    handles: List[str],
    tz_name: str,
    max_tweets_per_handle: int,
    max_scrolls: int,
    max_items_per_handle: int,
    close_tabs: bool,
) -> int:
    start, end, label = _yesterday_range(tz_name)
    hdr = f"# X 昨日摘要 ({label}, {tz_name or 'Asia/Shanghai'})\n"

    sections: List[str] = []
    for raw in handles:
        h = raw.strip()
        if not h:
            continue
        h2 = h.lstrip("@")
        tweets, href = _open_and_collect(
            profile,
            f"https://x.com/{h2}",
            max_tweets_per_handle,
            max_scrolls,
            stop_before=start,
            close_tab=close_tabs,
        )
        if "/i/flow/login" in href or href.endswith("/login"):
            print("LOGIN_REQUIRED: 当前会话未登录 X，请先运行 open-login 并完成登录。")
            return 2
        y = _filter_by_range(tweets, start, end)
        sections.append(_format_digest_section(h2, y, max_items_per_handle))

    print(hdr + "\n".join(sections).rstrip() + "\n")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="xreader: stable X/Twitter reader via OpenClaw browser")
    parser.add_argument("--profile", default="openclaw", help="OpenClaw browser profile (default: openclaw)")
    parser.add_argument("--tz", default="Asia/Shanghai", help="Timezone for digest date math (default: Asia/Shanghai)")

    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("open-login", help="Open X login page in browser profile")

    p_home = sub.add_parser("home", help="Read home timeline")
    p_home.add_argument("--limit", type=int, default=10)

    p_profile = sub.add_parser("profile", help="Read a profile timeline")
    p_profile.add_argument("handle", help="@handle or handle")
    p_profile.add_argument("--limit", type=int, default=10)

    p_search = sub.add_parser("search", help="Search X and list tweets")
    p_search.add_argument("query", help="search query")
    p_search.add_argument("--limit", type=int, default=10)

    p_digest = sub.add_parser("digest", help="Yesterday digest for one or more handles")
    p_digest.add_argument(
        "handles",
        help="Comma-separated handles, e.g. 'OpenAI,sama,elonmusk' or repeat with spaces",
        nargs="+",
    )
    p_digest.add_argument("--max-tweets-per-handle", type=int, default=60)
    p_digest.add_argument("--max-scrolls", type=int, default=18)
    p_digest.add_argument("--max-items-per-handle", type=int, default=8)
    p_digest.add_argument(
        "--close-tabs",
        action="store_true",
        help="Close each tab after collecting (recommended for long-running/cron digests)",
    )

    args = parser.parse_args()

    try:
        if args.cmd == "open-login":
            return cmd_open_login(args.profile)
        if args.cmd == "home":
            return cmd_home(args.profile, max(1, min(50, args.limit)))
        if args.cmd == "profile":
            return cmd_profile(args.profile, args.handle, max(1, min(50, args.limit)))
        if args.cmd == "search":
            return cmd_search(args.profile, args.query, max(1, min(50, args.limit)))
        if args.cmd == "digest":
            raw: List[str] = []
            for part in args.handles:
                raw.extend([p.strip() for p in str(part).split(",") if p.strip()])
            return cmd_digest(
                args.profile,
                raw,
                args.tz,
                max(10, min(200, int(args.max_tweets_per_handle))),
                max(4, min(60, int(args.max_scrolls))),
                max(1, min(30, int(args.max_items_per_handle))),
                bool(args.close_tabs),
            )
        return 1
    except Exception as exc:
        print(f"XREADER_ERROR: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
