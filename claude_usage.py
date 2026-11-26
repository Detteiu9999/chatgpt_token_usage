"""Claude Code status-line integration. Never read account credentials."""

import json
import os
from pathlib import Path
import shutil
import tempfile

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
