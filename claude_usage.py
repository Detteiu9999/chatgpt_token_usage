"""Claude plan usage via the official Claude Code CLI. Never read account credentials.

Primary source: run Claude Code headless with the SDK control request ``get_usage`` (the data of
``/usage``). It starts no conversation and makes no model call; Claude Code itself holds the login.
Fallback: the values a Claude Code statusLine command saved (only works in the terminal CLI).
"""

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request

from usage import Usage, UsageWindow, number


USAGE_URL = "https://claude.ai/settings/usage"
COMMAND = ('powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned '
           '-Command "& ([IO.Path]::Combine([Environment]::GetFolderPath(\'LocalApplicationData\'),'
           "'CodexUsage','claude-status.ps1'))\"")


def enable_statusline(data_dir, settings):
    settings.parent.mkdir(parents=True, exist_ok=True)
    try:
        config = json.loads(settings.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        config = {}
    entry = {"type": "command", "command": COMMAND}
    if not isinstance(config, dict) or ("statusLine" in config and config["statusLine"] != entry):
        raise ValueError("既存のClaude Code設定を変更できません。statusLineの設定を確認してください。")
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("claude-status.ps1"), data_dir / "claude-status.ps1")
    if config.get("statusLine") == entry:
        return
    config["statusLine"] = entry
    with tempfile.NamedTemporaryFile(dir=settings.parent, delete=False) as tmp:
        path = Path(tmp.name)
    try:
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(path, settings)
    finally:
        path.unlink(missing_ok=True)


def read_usage(data_dir):
    try:
        with (data_dir / "claude-usage.json").open(encoding="utf-8-sig") as stream:
            fetched = os.fstat(stream.fileno()).st_mtime
            limits = json.load(stream)
    except FileNotFoundError:
        return None
    if not isinstance(limits, dict):
        raise ValueError("Invalid Claude usage")

    def window(key):
        item = limits.get(key)
        if isinstance(item, dict):
            used = number(item.get("used_percentage"))
            if used is not None and 0 <= used <= 100:
                return UsageWindow(used, number(item.get("resets_at")))
        return None

    return Usage(window("five_hour"), window("seven_day"), None, None, "Claude", fetched)


class NotLoggedIn(Exception):
    """Claude Code has no Claude subscription login."""


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CLI_ARGS = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--setting-sources", "", "--strict-mcp-config", "--tools", "", "--no-session-persistence"]


def _version_key(path):
    parts = [int(n) for n in re.findall(r"\d+", path.parent.parent.name)]
    return parts, path.stat().st_mtime


def find_cli():
    """Claude Code CLI: PATH, the native installer, then the copy the Claude desktop app keeps."""
    found = shutil.which("claude.exe") or shutil.which("claude")
    if found and found.lower().endswith(".exe"):
        return Path(found)
    native = Path.home() / ".local/bin/claude.exe"
    if native.is_file():
        return native
    local = os.environ.get("LOCALAPPDATA")
    if local:
        bundled = [p for p in Path(local).glob("Claude-Data/*/claude-code/*/*/claude.exe") if p.is_file()]
        if bundled:
            return max(bundled, key=_version_key)
    return None


def cli_env():
    """Run as a plain user CLI: drop host-session and API-key variables, keep CLAUDE_CONFIG_DIR."""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("CLAUDE", "ANTHROPIC", "AI_AGENT"))}
    if "CLAUDE_CONFIG_DIR" in os.environ:
        env["CLAUDE_CONFIG_DIR"] = os.environ["CLAUDE_CONFIG_DIR"]
    return env


def query_cli(exe, timeout=45):
    """Return the get_usage control response of a headless Claude Code."""
    proc = subprocess.Popen([str(exe), *CLI_ARGS], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=cli_env(), cwd=tempfile.gettempdir(),
                            text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    timer = threading.Timer(timeout, proc.kill)
    timer.start()
    try:
        for request_id, subtype in (("init", "initialize"), ("usage", "get_usage")):
            request = {"subtype": subtype}
            if subtype == "get_usage":
                request["skip_behaviors"] = True
            proc.stdin.write(json.dumps({"type": "control_request", "request_id": request_id,
                                         "request": request}) + "\n")
        proc.stdin.flush()
        for line in proc.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict) or message.get("type") != "control_response":
                continue
            response = message.get("response")
            if not isinstance(response, dict) or response.get("request_id") != "usage":
                continue
            if response.get("subtype") != "success" or not isinstance(response.get("response"), dict):
                raise ValueError("Claude Codeが利用枠を返しませんでした")
            return response["response"]
        raise TimeoutError("Claude Codeから応答がありませんでした")
    finally:
        timer.cancel()
        proc.kill()
        proc.wait(timeout=10)


def _timestamp(value):
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return number(value)


def parse_cli_usage(response, now=None):
    if not isinstance(response, dict):
        raise ValueError("Invalid Claude usage")
    limits = response.get("rate_limits")
    if not response.get("rate_limits_available"):
        raise NotLoggedIn()
    if not isinstance(limits, dict):  # logged in, but the usage endpoint did not answer this time
        raise ValueError("Claudeの利用枠を一時的に取得できませんでした")

    def window(key):
        item = limits.get(key)
        if isinstance(item, dict):
            used = number(item.get("utilization"))
            if used is not None and 0 <= used <= 100:
                return UsageWindow(used, _timestamp(item.get("resets_at")))
        return None

    plan = response.get("subscription_type")
    return Usage(window("five_hour"), window("seven_day"), None, None,
                 plan if isinstance(plan, str) else "", time.time() if now is None else now)


def fetch_usage(exe=None):
    exe = exe or find_cli()
    if exe is None:
        raise FileNotFoundError("Claude Codeが見つかりません")
    return parse_cli_usage(query_cli(exe))


def open_login(exe=None):
    """Official OAuth of Claude Code in its own console window (the browser opens from there)."""
    exe = exe or find_cli()
    if exe is None:
        raise FileNotFoundError("Claude Codeが見つかりません")
    subprocess.Popen([str(exe), "auth", "login", "--claudeai"], env=cli_env(),
                     cwd=str(Path.home()), creationflags=subprocess.CREATE_NEW_CONSOLE)


# --- Limit-reset grants ("cedar_ember" block of the claude.ai usage endpoint) -------------------
# The only data source for reset counts. The access token Claude Code saved is read just for this
# request, kept in memory only, and never logged or stored. The app identifies itself honestly;
# today the server answers eligible=false (reason "surface") to clients other than Claude Code,
# in which case the manually recorded count is shown instead. Nothing here ever claims a reset.

RESET_URL = "https://api.anthropic.com/api/oauth/usage?cedar_ember=1&skip_spend=1"
USER_AGENT = "CodexUsage-widget/1.0"


@dataclass(frozen=True)
class ResetStatus:
    eligible: bool
    reason: str | None
    resets_left: int | None
    next_expiry: float | None
    cooldown_until: float | None


def credentials_file():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / ".credentials.json"


def _access_token():
    try:
        data = json.loads(credentials_file().read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise NotLoggedIn() from None
    token = data.get("claudeAiOauth", {}).get("accessToken") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise NotLoggedIn()
    return token


def parse_reset_status(block, now=None):
    """Return None when the server sent no status block."""
    if not isinstance(block, dict) or not isinstance(block.get("eligible"), bool):
        return None
    now = time.time() if now is None else now
    reason = block.get("ineligible_reason")
    reason = reason if isinstance(reason, str) else None
    cooldown = _timestamp(block.get("cooldown_until"))
    if not block["eligible"]:
        return ResetStatus(False, reason, None, None, cooldown)
    left, expiries = 0, []
    for grant in block.get("grants") or []:
        if not isinstance(grant, dict) or grant.get("paused") is True:
            continue
        n = number(grant.get("resets_left"))
        if n is None or n < 0 or not n.is_integer():
            continue
        ends = _timestamp(grant.get("ends_at"))
        if ends is not None and ends <= now:
            continue
        left += int(n)
        if n > 0 and ends is not None:
            expiries.append(ends)
    return ResetStatus(True, reason, left, min(expiries, default=None), cooldown)


def fetch_reset_status(timeout=20):
    request = urllib.request.Request(RESET_URL, headers={
        "Authorization": f"Bearer {_access_token()}", "anthropic-beta": "oauth-2025-04-20",
        "Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise NotLoggedIn() from None
        raise
    return parse_reset_status(payload.get("cedar_ember") if isinstance(payload, dict) else None)
