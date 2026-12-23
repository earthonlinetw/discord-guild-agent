"""Optional developer smoke test: headless browser + ASGI interception, no listener or live bot."""

import argparse
import asyncio
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from playwright.async_api import async_playwright

from src.dga.app import App
from src.dga.config import Settings
from src.dga.dashboard import create_dashboard
from src.dga.demo import sample
from src.dga.domain import Event, Scope
from src.dga.queue import enqueue
from src.dga.scheduler import schedule
from src.dga.simulation import Clock, Scripted, SimDiscord


async def seed(root: Path) -> App:
    clock = Clock()
    provider = Scripted()
    config = sample(root).model_dump()
    config["guilds"]["1"]["label"] = "星港社群"
    config["guilds"]["1"]["channels"]["11"]["label"] = "社群大廳"
    config["timezone"] = "Asia/Taipei"
    app = App(Settings.model_validate(config), SimDiscord(), provider, clock)
    await app.open(create=True)
    s = Scope(guild="1", channel="11", agent="Steward")
    for i, count in enumerate([4, 8, 6, 10, 14, 12, 5, 9, 16, 13, 8, 11]):
        clock.advance(296)
        refs = []
        for j in range(count):
            ref = await app.journal.accept(
                Event(
                    scope=s,
                    kind="message.created",
                    source_key=f"sample{i}-{j}",
                    at=clock(),
                    actor="7" if j < i % 4 else "8",
                    direct=j < i % 4,
                    text="合成對話",
                )
            )
            refs.append(ref)
        provider.answers.append(
            {
                "schema_version": 1,
                "decision": "OBSERVE",
                "priority": "normal",
                "scope": {"guild_id": s.guild, "channel_id": s.channel},
                "target_agent": s.agent,
                "event_ids": [refs[-1]],
                "reason": "一般對話，暫時不需要介入。",
            }
        )
        clock.advance(4)
        assert await app.attention.run_one() == "OBSERVE"
        if i % 4:
            provider.answers.append({"resolution": "answer", "message": "合成回覆"})
            assert (await app.queue.run_one()).state == "completed"
    case = await app.cases.submit(s, "7", "101", "合成申請", "moderator")
    ref = await app.store.read(
        lambda t: t.scalar("SELECT ref FROM case_events WHERE case_id=?", (case,))
    )
    provider.answers.append(
        {"decision": "approve", "reason": "符合範例條件。", "evidence_refs": [ref]}
    )
    assert (await app.queue.run_one()).code == "approved"
    assert (await app.queue.run_one()).code == "trial"
    await app.store.write(lambda t: schedule(t, s, "wake", "reminder", clock() + 3600, "check"))
    await app.store.write(
        lambda t: schedule(t, s, "reassess", "discussion", clock() + 600, "reassess")
    )
    await app.store.write(lambda t: enqueue(t, s, "objective", "objective", "review"))
    await app.interactions.petition(s, "9", "234", "合成請求")
    return app


async def run(output: Path, channel: str | None):
    with TemporaryDirectory(prefix="dga-ui-") as temp:
        app = await seed(Path(temp))
        demo_token = secrets.token_urlsafe(36)
        try:
            transport = httpx.ASGITransport(app=create_dashboard(app, demo_token))
            async with httpx.AsyncClient(transport=transport) as http, async_playwright() as pw:
                browser = await pw.chromium.launch(channel=channel, headless=True)
                page = await browser.new_page(viewport={"width": 1410, "height": 1030})
                page.set_default_timeout(7000)
                problems = []
                page.on("pageerror", lambda error: problems.append(type(error).__name__))

                async def offline(route):
                    request = route.request
                    if not request.url.startswith("http://127.0.0.1:8790/"):
                        return await route.abort()
                    result = await http.request(
                        request.method,
                        request.url,
                        headers=await request.all_headers(),
                        content=request.post_data_buffer,
                    )
                    await route.fulfill(
                        status=result.status_code, headers=dict(result.headers), body=result.content
                    )

                await page.route("**/*", offline)
                await page.goto("http://127.0.0.1:8790/")
                await page.locator("#token").fill(demo_token)
                await page.locator("#signin button").click()
                await page.locator(".chart").wait_for()
                output.mkdir(parents=True, exist_ok=True)
                await page.screenshot(path=output / "dashboard.png", full_page=True)
                await page.locator("td button").nth(2).click()
                await page.locator("#details table").first.wait_for()
                await page.locator("#close").click()
                await page.locator("#emergency").click()
                await page.locator("#apply").click()
                await page.locator("#notice").wait_for()
                assert await app.store.read(lambda t: t.controls("1", "Steward")[0])
                await page.locator("#emergency").click()
                await page.locator("#apply").click()
                await page.locator("#notice").wait_for(state="hidden")
                for width in (1410, 390):
                    await page.set_viewport_size({"width": width, "height": 844})
                    for item in await page.locator("#nav button").all():
                        await item.click()
                        assert await page.locator("#panels .panel").count() >= 1
                        assert await page.evaluate(
                            "document.documentElement.scrollWidth <= window.innerWidth"
                        )
                    await page.locator("#nav button").first.click()
                await page.screenshot(path=output / "dashboard-mobile.png", full_page=True)
                assert not problems, problems
                await browser.close()
                print(
                    "Dashboard smoke: 8 sections, 2 widths, detail + emergency stop/resume passed"
                )
        finally:
            await app.close()


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--channel")
    args.add_argument("--output", type=Path, default=Path("docs/images"))
    opts = args.parse_args()
    asyncio.run(run(opts.output, opts.channel))
