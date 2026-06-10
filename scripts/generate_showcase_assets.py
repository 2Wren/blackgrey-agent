from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCREENSHOT_DIR = ROOT / "docs" / "assets" / "screenshots"
DEMO_DIR = ROOT / "docs" / "assets" / "demo"
TMP_DIR = ROOT / "docs" / "assets" / "showcase-tmp"
QUESTION = "有没有关于 “TRAE” 的相关线索？"


SAMPLE_ITEMS = [
    {
        "source_type": "manual_upload",
        "name": "闲鱼采集",
        "target": "TRAE",
        "items": [
            {
                "source_name": "闲鱼采集",
                "content": "标题：TRAE 国际版账号 3 美刀额度，低价出，支持接码换绑，联系 @trae_seller，链接 https://example.com/goofish/trae-account",
                "url": "https://example.com/goofish/trae-account",
                "author": "seller_x",
                "published_at": "2026-06-08T16:20:26+08:00",
            }
        ],
    },
    {
        "source_type": "manual_upload",
        "name": "小红书采集",
        "target": "TRAE",
        "items": [
            {
                "source_name": "小红书采集",
                "content": "TRAE 豆包即梦 Seedance 真人脸使用教程来啦，评论区引导私信进群，备用联系方式 vx: trae8888",
                "url": "https://example.com/xhs/trae-seedance",
                "author": "ai_tool_note",
                "published_at": "2026-06-08T16:21:11+08:00",
            }
        ],
    },
    {
        "source_type": "manual_upload",
        "name": "运营上传",
        "target": "TRAE",
        "items": [
            {
                "source_name": "运营上传",
                "content": "群内招募 TRAE 批量注册、账号买卖、引流任务，垫付后返佣，联系 Telegram @trae_task_bot",
                "url": "https://t.me/trae_task_bot",
                "author": "operator",
                "published_at": "2026-06-08T16:22:02+08:00",
            }
        ],
    },
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate README screenshots and demo media for 黑灰产情报分析 Agent.")
    parser.add_argument("--base-url", default=os.getenv("SHOWCASE_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--no-seed", action="store_true", help="Skip sample data import and Agent run.")
    parser.add_argument("--video", action=argparse.BooleanOptionalAction, default=True, help="Record demo video and convert to MP4/GIF when ffmpeg exists.")
    args = parser.parse_args()

    ensure_dirs()
    wait_for_server(args.base_url)

    if not args.no_seed:
        seed_showcase_data(args.base_url)
        run_showcase_agent(args.base_url)

    generate_browser_assets(args.base_url, record_video=args.video)
    if args.video:
        convert_video()
    print(f"Showcase assets written under {SCREENSHOT_DIR.relative_to(ROOT)} and {DEMO_DIR.relative_to(ROOT)}")
    return 0


def ensure_dirs() -> None:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    DEMO_DIR.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)


def wait_for_server(base_url: str, timeout: float = 25.0) -> None:
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url.rstrip('/')}/api/health", timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Server is not reachable at {base_url}: {last_error}")


def post_json(base_url: str, path: str, payload: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def seed_showcase_data(base_url: str) -> None:
    for payload in SAMPLE_ITEMS:
        post_json(base_url, "/api/sources/collect", payload | {"process": True})
    post_json(base_url, "/api/pipeline/process", {}, timeout=60.0)


def run_showcase_agent(base_url: str) -> None:
    # README assets must be reproducible without depending on an external model provider.
    # Temporarily disable the OpenAI-compatible endpoint for this process; the app process
    # keeps its own environment, but the direct harness path below uses fallback reasoner.
    for key in ["AGENT_BASE_URL", "AGENT_API_KEY", "AGENT_MODEL", "LLM_BASE_URL", "LLM_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_KEY"]:
        os.environ.pop(key, None)
    try:
        from blackgrey_agent.agent import AgentHarness
        from blackgrey_agent.storage import SQLiteStore

        db_path = Path(os.getenv("BLACKGREY_DB", "data/blackgrey.db"))
        config_path = Path(os.getenv("SOURCE_CONFIG_PATH", "config/sources.json"))
        AgentHarness(SQLiteStore(db_path), config_path, max_steps=10).run(QUESTION, [], "showcase_trae")
        return
    except Exception as exc:
        print(f"Direct harness seeding failed, falling back to HTTP API: {type(exc).__name__}: {exc}", file=sys.stderr)
    post_json(
        base_url,
        "/api/agent/chat",
        {
            "message": QUESTION,
            "run_id": "showcase_trae",
            "max_steps": 10,
            "history": [],
        },
        timeout=90.0,
    )


def generate_browser_assets(base_url: str, record_video: bool) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright is required. Run inside the Docker app container or install `playwright` and Chromium locally.") from exc

    video_dir = TMP_DIR / "video"
    if video_dir.exists():
        shutil.rmtree(video_dir)
    video_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context_kwargs: dict[str, Any] = {
            "viewport": {"width": 1440, "height": 1080},
            "device_scale_factor": 1,
        }
        if record_video:
            context_kwargs["record_video_dir"] = str(video_dir)
            context_kwargs["record_video_size"] = {"width": 1440, "height": 1080}
        context = browser.new_context(**context_kwargs)
        page = context.new_page()
        page.goto(base_url, wait_until="networkidle")
        page.wait_for_selector("#run-list .run-item", timeout=15000)
        page.locator("#run-list .run-item").first.click()
        page.wait_for_timeout(600)

        capture(page, "01-chat-agent-loop.png")
        click_tab(page, "report")
        capture(page, "02-risk-report.png")
        click_tab(page, "evidence")
        capture(page, "03-evidence-chain.png")
        click_tab(page, "config")
        capture(page, "04-source-config-auth.png")
        click_tab(page, "report")
        page.wait_for_timeout(300)
        capture(page, "05-history-sidebar.png")

        if record_video:
            record_demo_flow(page)
        context.close()
        browser.close()


def click_tab(page: Any, name: str) -> None:
    page.locator(f'[data-tab="{name}"]').click()
    page.wait_for_timeout(450)


def capture(page: Any, filename: str) -> None:
    page.screenshot(path=str(SCREENSHOT_DIR / filename), full_page=False)


def record_demo_flow(page: Any) -> None:
    page.locator("#run-list .run-item").first.click()
    page.wait_for_timeout(1000)
    click_tab(page, "report")
    page.wait_for_timeout(1800)
    click_tab(page, "evidence")
    page.wait_for_timeout(2200)
    click_tab(page, "config")
    page.wait_for_timeout(1800)
    page.locator("#run-list .run-item").first.click()
    page.wait_for_timeout(2000)


def convert_video() -> None:
    webm_files = sorted((TMP_DIR / "video").glob("*.webm"), key=lambda item: item.stat().st_mtime, reverse=True)
    if not webm_files:
        print("No WebM recording found; screenshots were generated.", file=sys.stderr)
        return

    source = webm_files[0]
    shutil.copy2(source, DEMO_DIR / "demo.webm")
    ffmpeg = ffmpeg_executable()
    if not ffmpeg:
        print("ffmpeg not found; kept docs/assets/demo/demo.webm. Install ffmpeg or `pip install imageio-ffmpeg` and rerun to create demo.mp4/demo.gif.", file=sys.stderr)
        return

    run([ffmpeg, "-y", "-i", str(source), "-t", "28", "-vf", "scale=1440:-2", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(DEMO_DIR / "demo.mp4")])
    palette = TMP_DIR / "palette.png"
    run([ffmpeg, "-y", "-i", str(source), "-t", "28", "-vf", "fps=10,scale=960:-1:flags=lanczos,palettegen", str(palette)])
    run([ffmpeg, "-y", "-i", str(source), "-i", str(palette), "-t", "28", "-filter_complex", "fps=10,scale=960:-1:flags=lanczos[x];[x][1:v]paletteuse", str(DEMO_DIR / "demo.gif")])


def run(command: list[str]) -> None:
    subprocess.run(command, check=True)


def ffmpeg_executable() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    try:
        import imageio_ffmpeg

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return ""


if __name__ == "__main__":
    raise SystemExit(main())
