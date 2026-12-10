"""Report which X DOM hooks this build of Xautopost can still find.

X renames testids and reshuffles the composer every few months. When posting
breaks, this script answers the only question that matters: *which selector
bank entry stopped matching?* It opens a real account in a real Chrome, walks
to the composer exactly like the poster does, and prints a pass/fail line per
selector — plus a screenshot and an HTML dump so the DOM can be inspected
offline.

It never types and never posts, so it is safe to run on a live account.

Usage (from `backend/`, with the backend venv active):

    python scripts/diagnose_x.py                 # first account in the DB
    python scripts/diagnose_x.py --account-id 4
    python scripts/diagnose_x.py --headless

Output goes to `backend/diagnostics/x-<timestamp>/`:

    report.txt     the printed report (always written, even on failure)
    home.png       /home as rendered
    home.html      only when the session is dead (the login wall we landed on)
    composer.png   the composer as rendered
    composer.html  outerHTML of the composer dialog / editor (or <body>)

Send `report.txt` + `composer.html` along when asking for a selector fix —
the bank entries in `app/services/x_ui.py` can then be updated from real data.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import traceback
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

# Allow `python scripts/diagnose_x.py` from backend/ without installing.
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from playwright.async_api import Page, async_playwright  # noqa: E402

from app.db.database import SessionLocal  # noqa: E402
from app.db.models import XAccount  # noqa: E402
from app.services import x_ui  # noqa: E402
from app.services.poster import _load_account_state  # noqa: E402

_LINES: list[str] = []


def say(line: str = "") -> None:
    print(line)
    _LINES.append(line)


async def _probe_bank(page: Page, title: str, bank: tuple[str, ...]) -> None:
    say(f"--- {title} ---")
    for sel in bank:
        try:
            loc = page.locator(sel)
            count = await loc.count()
            visible = bool(count) and await loc.first.is_visible(timeout=200)
        except Exception as e:  # noqa: BLE001
            say(f"  [err ] {sel}  ({e})")
            continue
        flag = "OK   " if visible else ("found" if count else "MISS ")
        say(f"  [{flag}] count={count:<3} {sel}")


async def _pick_account(account_id: int | None) -> int:
    with SessionLocal() as db:
        if account_id is not None:
            acc = db.get(XAccount, account_id)
            if acc is None:
                raise SystemExit(f"ไม่พบบัญชี id={account_id}")
            say(f"account: id={acc.id} handle={acc.handle}")
            return acc.id
        accounts = list(db.scalars(select(XAccount).order_by(XAccount.id)))
        if not accounts:
            raise SystemExit("ยังไม่มีบัญชี X ในฐานข้อมูล — login ก่อน")
        if len(accounts) > 1:
            say("มีหลายบัญชี — กำลังใช้บัญชีแรก (ใส่ --account-id N เพื่อเลือก):")
            for acc in accounts:
                say(f"  id={acc.id}  {acc.handle}")
        acc = accounts[0]
        say(f"account: id={acc.id} handle={acc.handle}")
        return acc.id


async def _dump_html(page: Page, out_dir: Path, name: str) -> str:
    """Save the most useful HTML for offline inspection and return a label."""
    candidates = (
        ('[role="dialog"]', "dialog"),
        ('[data-testid^="tweetTextarea_"]', "editor"),
        ('[contenteditable="true"]', "contenteditable"),
        ("body", "body"),
    )
    for sel, label in candidates:
        try:
            loc = page.locator(sel).first
            if not await loc.count():
                continue
            html = await loc.evaluate("el => el.outerHTML")
            if not html:
                continue
            (out_dir / name).write_text(html, encoding="utf-8")
            say(f"{name}: {len(html)} chars (outerHTML of {label}: {sel})")
            return label
        except Exception:  # noqa: BLE001
            continue
    say(f"{name}: nothing to dump")
    return ""


async def _run(args: argparse.Namespace) -> None:
    account_id = await _pick_account(args.account_id)
    state, proxy_kwargs, handle = _load_account_state(account_id)
    if state is None:
        raise SystemExit("บัญชีนี้ยังไม่มี session — login ใหม่ก่อน")
    say(f"handle: {handle or '(unknown)'}")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = args.out / f"x-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    say(f"output: {out_dir}")

    async with async_playwright() as pw:
        launch_kwargs: dict = {
            "headless": args.headless,
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if proxy_kwargs:
            launch_kwargs["proxy"] = proxy_kwargs
        try:
            browser = await pw.chromium.launch(channel="chrome", **launch_kwargs)
        except Exception:  # noqa: BLE001
            say("(chrome channel unavailable — using bundled chromium)")
            browser = await pw.chromium.launch(**launch_kwargs)

        try:
            context = await browser.new_context(
                storage_state=state, viewport=None, no_viewport=True
            )
            # Same init script shape as the poster (webdriver flag off).
            await context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', "
                "{ get: () => undefined });"
            )
            page = await context.new_page()

            say("\n=== /home ===")
            await page.goto("https://x.com/home", wait_until="domcontentloaded")
            await page.wait_for_timeout(3_000)
            say(f"url: {page.url}")
            login_wall = await x_ui.is_login_wall(page)
            logged_in = await x_ui.wait_for_logged_in(page, 5_000)
            say(f"login wall: {login_wall}")
            say(f"logged in : {logged_in}")
            await _probe_bank(page, "login markers", x_ui.LOGIN_MARKER_SELECTORS)
            await page.screenshot(path=str(out_dir / "home.png"))

            if not logged_in:
                login_label = await _dump_html(page, out_dir, "home.html")
                say(f"home.html dumped from: {login_label or 'nothing'}")
                say("\n=== verdict ===")
                say(
                    "session ใช้ไม่ได้ — X แสดงหน้า login / landing แทนหน้าฟีด "
                    "(cookie ของบัญชีนี้หมดอายุหรือถูก revoke)"
                )
                say(
                    "แก้ก่อน: ลบบัญชีนี้ในแอปแล้ว login ใหม่ "
                    "แล้วค่อยรัน diagnose อีกครั้ง"
                )
                say("\n(ยังไม่ได้ทดสอบ composer เพราะยังไม่ผ่านการ login)")
                return

            say("\n=== compose trigger ===")
            await _probe_bank(
                page, "compose triggers", x_ui.COMPOSE_TRIGGER_SELECTORS
            )

            say("\n=== open composer ===")
            err = await x_ui.open_composer(page)
            say(f"open_composer -> {err or 'OK'}")
            await page.wait_for_timeout(1_000)

            say(f"url: {page.url}")
            await _probe_bank(
                page, "composer scopes", x_ui.COMPOSER_SCOPE_SELECTORS
            )
            await _probe_bank(page, "editor bank", x_ui.COMPOSER_EDITOR_SELECTORS)
            current_text = await x_ui.read_editor_text(page)
            say(f"read_editor_text: {current_text!r}")
            await _probe_bank(page, "post buttons", x_ui.POST_BUTTON_SELECTORS)
            await _probe_bank(page, "reply buttons", x_ui.REPLY_BUTTON_SELECTORS)
            await _probe_bank(page, "file inputs", x_ui.FILE_INPUT_SELECTORS)
            await _probe_bank(
                page, "attachment containers", x_ui.ATTACHMENT_SELECTORS
            )

            await page.screenshot(path=str(out_dir / "composer.png"))
            await _dump_html(page, out_dir, "composer.html")

            say("\n=== verdict ===")
            editor = await x_ui.find_editor(page, timeout_ms=2_000)
            say(f"editor resolvable: {editor is not None}")
            if editor is not None and args.type_check:
                say("\n=== typing check (never sends) ===")
                marker = "xautopost selector probe"
                try:
                    try:
                        await editor.focus(timeout=3_000)
                    except Exception:  # noqa: BLE001
                        await x_ui.click_element(editor)
                    await page.keyboard.type(marker, delay=0)
                    await page.wait_for_timeout(500)
                    observed = await x_ui.read_editor_text(page)
                    say(f"typed: {marker!r}")
                    say(f"read_editor_text: {observed!r}")
                    say(f"text matches: {observed == marker}")
                    tag = await editor.evaluate("el => el.tagName.toLowerCase()")
                    say(f"editor tag: {tag}")
                    # X enables the Post button a beat after the input event,
                    # so poll instead of reading once.
                    btn = await x_ui.wait_for_post_ready(page, timeout_ms=8_000)
                    detail = "not found" if btn is None else "found"
                    if btn is not None:
                        info = await btn.evaluate(
                            "el => ({tag: el.tagName.toLowerCase(),"
                            " label: el.getAttribute('aria-label'),"
                            " text: (el.innerText || '').trim().slice(0, 40)})"
                        )
                        detail = f"found {info}"
                        say(f"post button enabled: {await x_ui._enabled(btn)}")
                    say(f"post button: {detail}")
                    await page.screenshot(
                        path=str(out_dir / "composer-typed.png")
                    )
                    # Clear the draft so closing the window can't leave text
                    # behind in a saved draft.
                    select_all = (
                        "Meta+A" if sys.platform == "darwin" else "Control+A"
                    )
                    await page.keyboard.press(select_all)
                    await page.keyboard.press("Backspace")
                except Exception as e:  # noqa: BLE001
                    say(f"typing check failed: {e}")
            if await x_ui.is_login_wall(page):
                say("composer เปิดไม่ขึ้นเพราะเจอหน้า login (session ใช้ไม่ได้)")
            elif editor is None:
                say(
                    "หา editor ไม่เจอ — ส่ง report.txt + composer.html กลับมา "
                    "เพื่ออัปเดต bank ใน app/services/x_ui.py"
                )
            else:
                say(
                    "editor เจอ — ถ้าโพสต์จริงยังพัง ให้ดูบรรทัดที่ขึ้น MISS "
                    "ในรายงานนี้ (โดยเฉพาะ post buttons / file inputs)"
                )
        finally:
            try:
                await browser.close()
            except Exception:  # noqa: BLE001
                pass


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="ตรวจว่า selector ของ X ที่แอปใช้ยัง match อยู่ไหม"
    )
    parser.add_argument("--account-id", type=int, default=None)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument(
        "--type-check",
        action="store_true",
        help="type a marker into the composer (never sends) to verify the "
        "editor and Post button actually work",
    )
    parser.add_argument(
        "--out", type=Path, default=BACKEND_DIR / "diagnostics"
    )
    args = parser.parse_args()

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = args.out / f"x-{stamp}"
    try:
        await _run(args)
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        say("\n=== crashed ===")
        say(traceback.format_exc())
        raise
    finally:
        # Always leave a report behind — a crash without one is what sent us
        # hunting for these files by hand the first time.
        if _LINES:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "report.txt").write_text(
                "\n".join(_LINES) + "\n", encoding="utf-8"
            )
            print(f"\nreport: {out_dir / 'report.txt'}")


if __name__ == "__main__":
    asyncio.run(main())
