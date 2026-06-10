from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blackgrey_agent.models import new_id


PLATFORMS = {
    "goofish": {
        "name": "闲鱼",
        "state_path": "data/secrets/goofish_state.json",
        "cookie_path": "data/secrets/goofish_cookie.txt",
        "script_platform": "goofish",
    },
    "xhs": {
        "name": "小红书",
        "state_path": "data/secrets/xhs_state.json",
        "cookie_path": "data/secrets/xhs_cookie.txt",
        "script_platform": "xhs",
    },
}


@dataclass
class AuthSession:
    id: str
    platform: str
    wait_file: Path
    log_file: Path
    process: subprocess.Popen[str]
    created_at: float


class BrowserAuthManager:
    def __init__(self) -> None:
        self.sessions: dict[str, AuthSession] = {}

    def status(self, platform: str | None = None) -> dict[str, Any]:
        if platform:
            return self._platform_status(platform)
        return {key: self._platform_status(key) for key in PLATFORMS}

    def start(self, platform: str) -> dict[str, Any]:
        spec = _platform(platform)
        self._cleanup(platform)
        session_id = new_id("auth")
        wait_file = Path(os.getenv("TMPDIR", "/tmp")) / f"blackgrey_{platform}_{session_id}.done"
        log_file = Path(os.getenv("TMPDIR", "/tmp")) / f"blackgrey_{platform}_{session_id}.log"
        output_path = Path(spec["state_path"])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable,
            "scripts/save_browser_state.py",
            "--platform",
            str(spec["script_platform"]),
            "--output",
            str(output_path),
            "--wait-file",
            str(wait_file),
        ]
        log = log_file.open("w", encoding="utf-8")
        try:
            process = subprocess.Popen(
                cmd,
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                cwd=Path.cwd(),
                env={**os.environ, "PYTHONPATH": os.environ.get("PYTHONPATH", "backend")},
            )
        finally:
            log.close()
        self.sessions[platform] = AuthSession(session_id, platform, wait_file, log_file, process, time.time())
        return {"status": "started", "message": f"已尝试打开{spec['name']}登录窗口。登录完成后点击保存登录态。", **self._platform_status(platform)}

    def complete(self, platform: str) -> dict[str, Any]:
        session = self.sessions.get(platform)
        if not session:
            return {"status": "missing", "message": "没有正在进行的网页登录授权。", **self._platform_status(platform)}
        session.wait_file.write_text("done", encoding="utf-8")
        deadline = time.time() + 12
        while time.time() < deadline:
            if session.process.poll() is not None:
                break
            if Path(_platform(platform)["state_path"]).exists():
                break
            time.sleep(0.4)
        status = self._platform_status(platform)
        if status["has_storage_state"]:
            self._cleanup(platform)
            return {"status": "completed", "message": f"已保存{status['name']}登录态。", **status}
        return {"status": "pending", "message": "正在等待浏览器保存登录态，请稍后刷新状态。", **status}

    def save_cookie(self, platform: str, cookie: str) -> dict[str, Any]:
        spec = _platform(platform)
        value = (cookie or "").strip()
        if "=" not in value:
            raise ValueError("Cookie 内容不完整，至少应包含 name=value。")
        path = Path(spec["cookie_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return {"status": "completed", "message": f"已保存{spec['name']} Cookie 授权。", **self._platform_status(platform)}

    def clear(self, platform: str) -> dict[str, Any]:
        self._cleanup(platform, terminate=True)
        spec = _platform(platform)
        for key in ["state_path", "cookie_path"]:
            path = Path(spec[key])
            if path.exists():
                path.unlink()
        return {"status": "completed", "message": f"已清除{spec['name']}授权。", **self._platform_status(platform)}

    def _platform_status(self, platform: str) -> dict[str, Any]:
        spec = _platform(platform)
        state_path = Path(spec["state_path"])
        cookie_path = Path(spec["cookie_path"])
        session = self.sessions.get(platform)
        session_status = ""
        if session:
            poll = session.process.poll()
            session_status = "running" if poll is None else f"exited:{poll}"
        return {
            "platform": platform,
            "name": spec["name"],
            "storage_state_path": str(state_path),
            "cookie_path": str(cookie_path),
            "has_storage_state": state_path.exists() and state_path.stat().st_size > 0,
            "has_cookie": cookie_path.exists() and cookie_path.stat().st_size > 0,
            "session_id": session.id if session else "",
            "session_status": session_status,
            "log_tail": _tail(session.log_file) if session and session.log_file.exists() else "",
        }

    def _cleanup(self, platform: str, terminate: bool = False) -> None:
        session = self.sessions.pop(platform, None)
        if not session:
            return
        if terminate and session.process.poll() is None:
            session.process.terminate()
        if session.wait_file.exists():
            session.wait_file.unlink()


def _platform(platform: str) -> dict[str, str]:
    if platform not in PLATFORMS:
        raise ValueError(f"不支持的平台: {platform}")
    return PLATFORMS[platform]


def _tail(path: Path, limit: int = 1600) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    return text[-limit:]


AUTH_MANAGER = BrowserAuthManager()
