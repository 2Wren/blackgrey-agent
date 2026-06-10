from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path


PLATFORMS = {
    "goofish": {
        "url": "https://www.goofish.com/",
        "output": "data/secrets/goofish_state.json",
        "name": "闲鱼",
    },
    "xhs": {
        "url": "https://www.xiaohongshu.com/",
        "output": "data/secrets/xhs_state.json",
        "name": "小红书",
    },
}


async def save_state(platform: str, output: str | None, headless: bool, wait_file: str = "") -> None:
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise SystemExit("未安装 playwright，请先运行：pip install playwright && playwright install chromium") from exc

    spec = PLATFORMS[platform]
    output_path = Path(output or spec["output"])
    output_path.parent.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=headless)
        context = await browser.new_context(
            locale="zh-CN",
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
            ),
        )
        page = await context.new_page()
        await page.goto(spec["url"], wait_until="domcontentloaded", timeout=60000)
        print(f"已打开{spec['name']}登录页/首页。请在弹出的浏览器里完成登录。")
        if wait_file:
            print("登录完成并确认页面已进入正常账号状态后，回到前端点击“我已登录，保存授权”。")
            await _wait_for_file(wait_file)
        else:
            print("登录完成并确认页面已进入正常账号状态后，回到终端按 Enter 保存登录态。")
            await asyncio.to_thread(input)
        await context.storage_state(path=str(output_path))
        await browser.close()

    print(f"已保存{spec['name']}登录态：{output_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="保存小红书/闲鱼合法浏览器登录态")
    parser.add_argument("--platform", choices=sorted(PLATFORMS), required=True)
    parser.add_argument("--output", default="")
    parser.add_argument("--headless", action="store_true", help="默认打开可视浏览器；仅调试时使用无头模式")
    parser.add_argument("--wait-file", default="", help="前端授权流程使用：检测到该文件后保存登录态")
    args = parser.parse_args()
    asyncio.run(save_state(args.platform, args.output or None, args.headless, args.wait_file))


async def _wait_for_file(path: str, timeout: int = 600) -> None:
    file_path = Path(path)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if file_path.exists():
            return
        await asyncio.sleep(0.5)
    raise TimeoutError("等待前端确认保存登录态超时")


if __name__ == "__main__":
    main()
