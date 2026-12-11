"""Version-resilient access to X's web UI.

X ships front-end changes constantly: testids get renamed, the composer moves,
the Post button gains/loses ``aria-disabled``, the side navigation collapses to
a floating button on narrow windows. When that happens a bot hard-wired to one
``[data-testid="..."]`` string dies with "หา editor ไม่เจอ" even though X still
works fine for a human.

This module keeps *all* of that knowledge in ordered banks of strategies and
resolves them at runtime:

* **Compose trigger** — the side-nav Post button, the floating action button
  (small/responsive layout), or the ``/compose/post`` link. If none of them can
  be found or clicked, the composer is opened by *navigating* straight to
  ``https://x.com/compose/post``, which does not depend on any button at all.
* **Editor** — ``tweetTextarea_0`` first, then the generic shape X's rich-text
  editor has had for years (``div[role="textbox"][contenteditable="true"]``),
  then any contenteditable on the page.
* **Post button** — testid first, then accessible name in the locales this app
  ships to (Post / โพสต์ / 投稿 / …). Enabled/disabled is read with
  ``is_enabled()``, which understands both ``disabled`` and ``aria-disabled``
  (X used to rely on the latter only, so the old
  ``:not([aria-disabled="true"])`` selector silently broke when that changed).
* **Sending** — Ctrl/Cmd+Enter first, then a real click, then an in-page
  ``el.click()``, because X overlays a pointer-event-blocking
  ``<div data-testid="mask">`` during the composer animation.

Adding a new selector to a bank below is usually the only change needed when X
renames something. ``scripts/diagnose_x.py`` prints which bank entries currently
match on a real account, which is the fastest way to find out what to add.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import re
from typing import Any

log = logging.getLogger(__name__)

# X's built-in keyboard shortcut for sending the composed tweet.
POST_HOTKEY = "Meta+Enter" if platform.system() == "Darwin" else "Control+Enter"

# --- Selector banks (ordered: most specific / most likely first) -----------

# Buttons that open the composer. The floating action button is what the
# responsive layout shows when the sidebar is collapsed — which is exactly
# what happens at the small tile sizes the parallel scheduler uses.
COMPOSE_TRIGGER_SELECTORS: tuple[str, ...] = (
    '[data-testid="SideNav_NewTweet_Button"]',
    '[data-testid="FloatingActionButtons_Tweet_Button"]',
    'a[href="/compose/post"]',
    'a[href="/compose/tweet"]',
    'div[role="button"][aria-label="Post"]',
    'div[role="button"][aria-label="โพสต์"]',
)

# The tweet editor inside the composer. `tweetTextarea_0` is the stable one;
# then the newer "xds" composer, which is a plain <textarea> with no testids at
# all (X rolled this out in late 2026); then the shapes the old Draft.js/rich-
# text editor presented.
COMPOSER_EDITOR_SELECTORS: tuple[str, ...] = (
    '[data-testid="tweetTextarea_0"]',
    '[data-testid="tweetTextarea_0RichTextInputContainer"]',
    'textarea[aria-multiline="true"]',
    'textarea',
    'div[role="textbox"][contenteditable="true"]',
    'div[contenteditable="true"][data-text="true"]',
    "[data-testid^='tweetTextarea_']",
    'div[contenteditable="true"]',
)

# Locators used to *read* the composed text. Order matters: the container
# variant includes the placeholder, so it must never win over the real editor.
COMPOSER_TEXT_SELECTORS: tuple[str, ...] = (
    '[data-testid="tweetTextarea_0"]',
    'textarea[aria-multiline="true"]',
    "textarea",
    'div[role="textbox"][contenteditable="true"]',
    "[data-testid^='tweetTextarea_']",
    'div[contenteditable="true"][data-text="true"]',
    'div[contenteditable="true"]',
)

# Post button inside the modal composer (new tweet). The new "xds" design
# system ships no testid at all, so these banks only cover the legacy markup;
# find_post_button additionally matches the accessible name ("Post"/"โพสต์"/
# "ตอบกลับ"/…) *inside the composer container*. Do not add a class-based
# selector like `.bg-btn-primary` here: on a status page that same style is used
# by the "Follow" button, and the reply flow would click that instead.
POST_BUTTON_SELECTORS: tuple[str, ...] = (
    '[data-testid="tweetButton"]',
    '[data-testid="tweetButtonInline"]',
    '[data-testid="toolBar"] [role="button"]',
)

# Post button for an inline reply. `tweetButtonInline` must win here — when a
# reply composer sits on a status page that also carries quote-tweet buttons,
# picking the wrong one would reply to the wrong place.
REPLY_BUTTON_SELECTORS: tuple[str, ...] = (
    '[data-testid="tweetButtonInline"]',
    '[data-testid="tweetButton"]',
    '[data-testid="toolBar"] [role="button"]',
)

# Hidden <input type="file"> the composer uses for attachments.
FILE_INPUT_SELECTORS: tuple[str, ...] = (
    '[data-testid="fileInput"]',
    'input[type="file"][multiple]',
    'input[type="file"]',
)

# Containers X renders attachment thumbnails into.
ATTACHMENT_SELECTORS: tuple[str, ...] = (
    '[data-testid="attachments"]',
    '[data-testid="attachmentList"]',
    '[data-testid="tweetPhoto"]',
    '[data-testid="videoPlayer"]',
)

# Anything that proves the page is an *authenticated* X session. The side-nav
# Post button alone is not enough (responsive layouts hide it), and neither is
# "an article is present" (logged-out landing pages show posts too).
LOGIN_MARKER_SELECTORS: tuple[str, ...] = (
    '[data-testid="SideNav_AccountSwitcher_Button"]',
    '[data-testid="SideNav_NewTweet_Button"]',
    '[data-testid="FloatingActionButtons_Tweet_Button"]',
    '[data-testid="AppTabBar_Profile_Link"]',
    'a[href="/compose/post"]',
    '[data-testid="AppTabBar_Home_Link"]',
)

# Containers X wraps the composer in when it opens it as a layer/modal.
# Scoping the editor lookup to these first matters because x.com/home also
# carries an inline "What is happening?!" composer with the *same* testid —
# a page-level `.first` can resolve to that one instead of the modal the user
# (and we) just opened.
COMPOSER_SCOPE_SELECTORS: tuple[str, ...] = (
    '[role="dialog"]',
    '[aria-modal="true"]',
    '[data-testid="modalDialog"]',
)

# Login walls X bounces an expired session to.
_LOGIN_URL_RE = re.compile(r"/(?:i/flow/)?login\b", re.IGNORECASE)

# How the logged-out wall looks. X's newer "xds" login surface has no
# "Sign in to X" heading — it says "See what's happening" and offers
# "Continue with phone / Google / Apple" — so text-only detection missed it and
# expired sessions surfaced as "หา editor ไม่เจอ" instead of "session หมดอายุ".
_LOGIN_WALL_TEXT: tuple[str, ...] = (
    "sign in to x",
    "log in to x",
    "เข้าสู่ระบบ x",
    "see what's happening",
    "select an option below",
    "continue with phone",
    "continue with google",
    "continue with apple",
    "email or username",
)

# Structural hints that only a login/signup form renders.
_LOGIN_WALL_SELECTORS: tuple[str, ...] = (
    '[aria-label="Log in to X"]',
    '[aria-label="Sign in to X"]',
    '[aria-label="เข้าสู่ระบบ X"]',
    'input[name="username_or_email"]',
    '[data-testid="loginButton"]',
    '[data-testid="signupButton"]',
)

# Accessible names of the send button across the locales this app ships to.
# "ตอบกลับ"/"Reply" is the send label of the inline reply composer in the new
# xds UI (a new-post composer says "โพสต์"/"Post"). The action-bar reply button
# is named "243 การตอบกลับ. ตอบกลับ", so the anchors below deliberately reject it.
_SEND_LABEL_RE = re.compile(
    r"^(?:post|post all|tweet|reply|reply all|"
    r"โพสต์|โพสท์|โพส|ทวีต|ตอบกลับ|ตอบ|"
    r"投稿|ポスト|返信|"
    r"publicar|postar|responder|publier|répondre|posten|antworten|"
    r"veröffentlichen|enviar|responder|"
    r"posting|posting semua|balas|balas semua|hantar|"
    r"đăng|đăng tất cả|trả lời|"
    r"게시하기|게시|답글|답글 달기|"
    r"发帖|发布|回复|發佈|發文|回覆|全部发布|"
    r"i-post|tumugon|gönder|yanıtla|pubblica|rispondi|"
    r"опубликовать|ответить|نشر|رد|पोस्ट करें|जवाब दें)$",
    re.IGNORECASE,
)


# --- Generic helpers -------------------------------------------------------


def _combined(selectors: tuple[str, ...] | list[str]) -> str:
    """Fold a bank into one CSS selector so a single Playwright round-trip can
    wait for whichever variant X currently renders."""
    return ", ".join(selectors)


# Ready-made combined selectors for callers that just need to wait for "any
# composer editor" or "any authenticated page" without resolving a locator.
EDITOR_COMBINED_SELECTOR = _combined(COMPOSER_EDITOR_SELECTORS)
LOGIN_COMBINED_SELECTOR = _combined(LOGIN_MARKER_SELECTORS)


async def _visible(loc: Any, timeout_ms: int = 150) -> bool:
    try:
        return bool(await loc.is_visible(timeout=timeout_ms))
    except Exception:  # noqa: BLE001 — detached / navigated away
        return False


async def _enabled(loc: Any) -> bool:
    """Is the element clickable-right-now?

    X's send button has flip-flopped between a real ``disabled`` attribute and
    ``aria-disabled="true"`` on a ``div[role="button"]``. Reading both in one
    in-page check covers either build (and is one round-trip, not two).
    """
    try:
        return bool(
            await loc.evaluate(
                "el => !(el.disabled === true || "
                "el.getAttribute('aria-disabled') === 'true')"
            )
        )
    except Exception:  # noqa: BLE001
        return False


async def click_element(loc: Any, *, timeout_ms: int = 4_000) -> bool:
    """Click, falling back to an in-page el.click() so a transient
    pointer-event-blocking mask can't swallow the interaction."""
    try:
        await loc.click(timeout=timeout_ms)
        return True
    except Exception:  # noqa: BLE001
        pass
    try:
        await loc.evaluate("el => el.click()")
        return True
    except Exception:  # noqa: BLE001
        return False


# --- Login / session state -------------------------------------------------


def is_login_url(page: Any) -> bool:
    """Cheap, synchronous check: is the page URL a login route?"""
    try:
        return bool(_LOGIN_URL_RE.search(page.url or ""))
    except Exception:  # noqa: BLE001
        return False


async def is_login_wall(page: Any) -> bool:
    """True when X has bounced us to the login flow (expired cookies)."""
    if is_login_url(page):
        return True
    for sel in _LOGIN_WALL_SELECTORS:
        try:
            if await page.locator(sel).first.is_visible(timeout=150):
                return True
        except Exception:  # noqa: BLE001
            continue
    try:
        body = await page.locator("body").inner_text(timeout=1_000)
    except Exception:  # noqa: BLE001
        return False
    lowered = body.lower()
    return any(token in lowered for token in _LOGIN_WALL_TEXT)


async def wait_for_logged_in(page: Any, timeout_ms: int = 15_000) -> bool:
    """Wait for an authenticated marker *and* confirm we're not on the wall.

    Markers alone are not conclusive: the responsive layout hides the side-nav,
    and the logged-out landing page is one click away from an editor-less
    /compose/post. Requiring "marker present, login wall absent" is what keeps
    an expired session from being misreported as a broken selector.
    """
    deadline = asyncio.get_running_loop().time() + max(timeout_ms, 0) / 1000
    while True:
        if await has_login_markers(page) and not await is_login_wall(page):
            return True
        # Narrow tiled windows render X's new layout with none of the markers
        # above, so fall back to the session cookie: X deletes auth_token when
        # the session dies. Still require that no login wall is on screen.
        if (
            not is_login_url(page)
            and await _has_auth_cookie(page)
            and not await is_login_wall(page)
        ):
            return True
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.25)


async def _has_auth_cookie(page: Any) -> bool:
    try:
        cookies = await page.context.cookies("https://x.com")
    except Exception:  # noqa: BLE001
        return False
    return any(c.get("name") == "auth_token" and c.get("value") for c in cookies)


async def has_login_markers(page: Any, timeout_ms: int = 750) -> bool:
    """Non-blocking variant: is any authenticated marker on the page?"""
    for sel in LOGIN_MARKER_SELECTORS:
        loc = page.locator(sel).first
        if await _visible(loc, timeout_ms):
            return True
    return False


async def detect_handle(page: Any) -> str | None:
    """Resolve the signed-in handle (``@name``) from the current page.

    The old hooks (account switcher / mobile tab bar) were removed by the 2026
    "xds" redesign, which is why a login after that change could only save a
    placeholder ``@unknown_<random>``. The user's own avatar still carries the
    handle in ``img[alt="@handle"]`` and the sidebar renders it before any
    timeline content.
    """
    for sel in (
        '[data-testid="SideNav_AccountSwitcher_Button"]',
        '[data-testid="AppTabBar_Profile_Link"]',
        'a[href][aria-label*="โปรไฟล์"]',
        'a[href][aria-label*="Profile"]',
    ):
        try:
            el = page.locator(sel).first
            if not await el.count():
                continue
            href = await el.get_attribute("href")
            if href and href.startswith("/") and "?" not in href:
                handle = href.strip("/").split("/")[0]
                if handle and handle not in {"home", "explore", "compose"}:
                    return f"@{handle}"
        except Exception:  # noqa: BLE001
            continue
    try:
        alt = await page.locator('img[alt^="@"]').first.get_attribute(
            "alt", timeout=3_000
        )
        if alt:
            return alt.split()[0].strip()
    except Exception:  # noqa: BLE001
        pass
    return None


# --- Composer --------------------------------------------------------------


async def _active_composer_dialog(page: Any) -> Any | None:
    """The visible layer/modal that currently contains a tweet editor."""
    for scope in COMPOSER_SCOPE_SELECTORS:
        try:
            dialogs = page.locator(scope)
            count = await dialogs.count()
        except Exception:  # noqa: BLE001
            continue
        for i in range(min(count, 5)):
            dialog = dialogs.nth(i)
            if not await _visible(dialog, 150):
                continue
            if await _visible(dialog.locator(EDITOR_COMBINED_SELECTOR).first, 150):
                return dialog
    return None


async def _editor_in_dialog(page: Any) -> Any | None:
    """The editor inside a visible composer dialog/layer, if there is one.

    Returns None when X is composing inline (status-page reply box) or when no
    dialog is open — callers then fall back to the page-level bank.
    """
    dialog = await _active_composer_dialog(page)
    if dialog is None:
        return None
    return dialog.locator(EDITOR_COMBINED_SELECTOR).first


async def find_editor(page: Any, *, timeout_ms: int = 20_000) -> Any | None:
    """Resolve the tweet editor, or None if X rendered something we don't know."""
    combined = EDITOR_COMBINED_SELECTOR
    try:
        await page.locator(combined).first.wait_for(
            state="visible", timeout=timeout_ms
        )
    except Exception:  # noqa: BLE001
        return None
    # A composer layer wins over the page-level box (see COMPOSER_SCOPE_...).
    scoped = await _editor_in_dialog(page)
    if scoped is not None:
        return scoped
    # Resolve in bank order so the specific testid wins over the generic
    # contenteditable (which could otherwise pick a different text box).
    for sel in COMPOSER_EDITOR_SELECTORS:
        loc = page.locator(sel).first
        if await _visible(loc, 200):
            return loc
    return page.locator(combined).first


async def composer_present(page: Any, timeout_ms: int = 300) -> bool:
    """Is a composer editor on screen right now (cheap, non-blocking)?"""
    try:
        await page.locator(EDITOR_COMBINED_SELECTOR).first.wait_for(
            state="visible", timeout=timeout_ms
        )
        return True
    except Exception:  # noqa: BLE001
        return False


# Placeholder X shows on the collapsed inline reply box ("Post your reply").
_REPLY_PLACEHOLDER_RE = re.compile(
    r"^\s*(?:post your reply|โพสต์คำตอบ|โพสต์การตอบกลับ|เขียนคำตอบ|posting balasan)",
    re.IGNORECASE
)


async def open_reply_composer(page: Any, *, timeout_ms: int = 15_000) -> str | None:
    """Make sure the inline reply editor is mounted.

    On a status page the reply composer mounts asynchronously and can also sit
    collapsed behind a "Post your reply" placeholder. Returns None when an
    editor is available, or a user-facing Thai error string.
    """
    if await find_editor(page, timeout_ms=2_000) is not None:
        return None

    # Prefer the placeholder text — clicking it expands the box without
    # navigating anywhere. The action-bar reply icon is a last resort.
    try:
        placeholder = page.get_by_text(_REPLY_PLACEHOLDER_RE).first
        if await placeholder.count() and await _visible(placeholder, 150):
            await click_element(placeholder)
    except Exception:  # noqa: BLE001
        pass

    if await find_editor(page, timeout_ms=min(timeout_ms, 5_000)) is not None:
        return None

    # Narrow (tiled) windows get X's mobile layout: there is no inline reply
    # box at all, only a floating "ตอบกลับ"/"Reply" button that opens
    # /compose/post?in_reply_to=<id>. Its accessible name is exactly the send
    # label, unlike the action-bar icon ("0 การตอบกลับ. ตอบกลับ").
    try:
        fab = page.get_by_role("button", name=_SEND_LABEL_RE)
        for i in range(min(await fab.count(), 6)):
            cand = fab.nth(i)
            if await _visible(cand, 150):
                await click_element(cand)
                break
    except Exception:  # noqa: BLE001
        pass

    if await find_editor(page, timeout_ms=timeout_ms) is not None:
        return None
    if await is_login_wall(page):
        return "session หมดอายุ — ลบบัญชีนี้แล้วเพิ่มใหม่ค่ะ"
    return (
        "หา editor ของ reply ไม่เจอ — X อาจเปลี่ยนช่องตอบกลับ · "
        "รัน `python scripts/diagnose_x.py --account-id <id> --type-check` "
        "เพื่อดู selector ที่ยังใช้ได้"
    )


async def _element_text(loc: Any) -> str:
    """Text/value of an editor node.

    The old composer was a ``contenteditable`` div (``inner_text``); the new
    "xds" composer is a real ``<textarea>`` (``input_value``). ``inner_text``
    on a textarea only returns its initial content, so reading it the old way
    made a typed draft look empty — which silently downgraded every send to
    "hotkey sent" and every success check to true.
    """
    try:
        tag = await loc.evaluate("el => (el.tagName || '').toLowerCase()")
    except Exception:  # noqa: BLE001
        tag = ""
    try:
        if tag in ("textarea", "input"):
            return ((await loc.input_value(timeout=750)) or "").strip()
        return ((await loc.inner_text(timeout=750)) or "").strip()
    except Exception:  # noqa: BLE001
        try:
            present = await loc.count() > 0
        except Exception:  # noqa: BLE001
            present = False
        if not present:
            return ""
        # ponytail: unreadable-but-present editor counts as "still has text" so it never fakes a successful send
        return "?"


async def _editor_locator(page: Any) -> Any | None:
    """Current editor (dialog-scoped first), or None when no composer is open."""
    scoped = await _editor_in_dialog(page)
    if scoped is not None and await _visible(scoped, 150):
        return scoped
    for sel in COMPOSER_TEXT_SELECTORS:
        loc = page.locator(sel).first
        if await _visible(loc, 200):
            return loc
    return None


async def read_editor_text(page: Any) -> str:
    """Current text of the composer, or "" when the composer is gone.

    "" is intentionally ambiguous (empty box vs. closed composer) because that
    is exactly the "send went through" signal the caller polls for. While
    composing, the caller checks ``.strip()`` on the non-empty text instead.
    """
    editor = await _editor_locator(page)
    if editor is not None:
        return await _element_text(editor)
    return ""



async def _find_compose_trigger(page: Any, timeout_ms: int = 3_000) -> Any | None:
    try:
        await page.locator(_combined(COMPOSE_TRIGGER_SELECTORS)).first.wait_for(
            state="visible", timeout=timeout_ms
        )
    except Exception:  # noqa: BLE001
        return None
    for sel in COMPOSE_TRIGGER_SELECTORS:
        loc = page.locator(sel).first
        if await _visible(loc, 200):
            return loc
    return None


async def dismiss_mask(page: Any) -> None:
    """Press Escape when X's transient overlay mask is up, so it stops
    intercepting the next click."""
    try:
        mask = page.locator('[data-testid="mask"]').first
        if await _visible(mask, 100):
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.4)
    except Exception:  # noqa: BLE001
        pass


async def open_composer(page: Any, *, settle_seconds: float = 1.0) -> str | None:
    """Bring the new-post composer up. Returns None on success or a
    user-facing (Thai) error string.

    Two independent strategies: click whatever compose trigger exists, and if
    that fails for *any* reason (renamed button, collapsed sidebar, mask over
    the button) navigate to /compose/post, which bypasses buttons entirely.
    The navigation fallback is what keeps posting alive across layout changes.
    """
    await dismiss_mask(page)

    trigger = await _find_compose_trigger(page)
    if trigger is not None:
        await click_element(trigger, timeout_ms=5_000)
        if await find_editor(page, timeout_ms=8_000) is not None:
            await asyncio.sleep(settle_seconds)
            return None
        log.info(
            "compose trigger found but no editor appeared — trying /compose/post"
        )

    try:
        await page.goto(
            "https://x.com/compose/post", wait_until="domcontentloaded"
        )
    except Exception as e:  # noqa: BLE001
        return f"เปิดหน้าเขียนโพสต์ไม่ได้: {e}"

    if await find_editor(page, timeout_ms=20_000) is not None:
        await asyncio.sleep(settle_seconds)
        return None

    if await is_login_wall(page):
        return f"session หมดอายุ — ลบบัญชีนี้แล้วเพิ่มใหม่ค่ะ (URL: {page.url})"
    return (
        f"หา editor ไม่เจอ (URL: {page.url}) — "
        "X อาจเปลี่ยนหน้าจอเขียนโพสต์ · "
        "รัน `python scripts/diagnose_x.py` ในโฟลเดอร์ backend "
        "เพื่อดู selector ที่ยังใช้ได้"
    )


# --- Post button / sending -------------------------------------------------


async def _first_enabled_button(root: Any, selectors: tuple[str, ...]) -> Any | None:
    """Best match for the send button inside `root` (a Page or a dialog)."""
    fallback: Any | None = None
    for sel in selectors:
        loc = root.locator(sel)
        try:
            count = await loc.count()
        except Exception:  # noqa: BLE001
            continue
        for i in range(min(count, 6)):
            cand = loc.nth(i)
            if not await _visible(cand, 150):
                continue
            if await _enabled(cand):
                return cand
            if fallback is None:
                fallback = cand
    try:
        by_name = root.get_by_role("button", name=_SEND_LABEL_RE)
        count = await by_name.count()
    except Exception:  # noqa: BLE001
        return fallback
    for i in range(min(count, 8)):
        cand = by_name.nth(i)
        if not await _visible(cand, 150):
            continue
        if await _enabled(cand):
            return cand
        if fallback is None:
            fallback = cand
    return fallback


async def find_post_button(
    page: Any, selectors: tuple[str, ...] = POST_BUTTON_SELECTORS
) -> Any | None:
    """Resolve the send button. Prefers an enabled match, then any visible
    match, then a button whose accessible name is the localized "Post"/"Reply".

    The composer's own container is searched first: on /home the timeline's
    inline composer also exposes a send button, and on a status page the
    "Follow" button is styled like a primary button, so a page-wide hunt would
    click the wrong thing.
    """
    root = await _composer_root(page)
    scoped = await _first_enabled_button(root, selectors)
    if scoped is not None:
        return scoped
    if root is not page:
        # Language-independent xds primary button; scoped because page-wide it matches "Follow".
        loc = root.locator('button[data-slot="xds-button"].bg-btn-primary')
        try:
            n = await loc.count()
        except Exception:  # noqa: BLE001
            n = 0
        vis = [loc.nth(i) for i in range(min(n, 6))]
        vis = [c for c in vis if await _visible(c, 150)]
        for c in vis:
            if await _enabled(c):
                return c
        if vis:
            return vis[0]
        return await _first_enabled_button(page, selectors)
    return None


async def wait_for_post_ready(
    page: Any,
    *,
    selectors: tuple[str, ...] = POST_BUTTON_SELECTORS,
    timeout_ms: int = 20_000,
    poll_ms: int = 250,
) -> Any | None:
    """Wait until X has registered the composed content (send button enabled).

    Returns the button, or None when it never flipped in time. Callers must
    *not* treat None as fatal: the keyboard shortcut can still send, and X has
    shipped button variants without ``data-testid`` before. They should verify
    the editor holds text and then call :func:`send_composer`.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_ms / 1000
    last: Any | None = None
    while loop.time() < deadline:
        btn = await find_post_button(page, selectors)
        if btn is not None:
            last = btn
            if await _enabled(btn):
                return btn
        if is_login_url(page):
            return last
        await asyncio.sleep(poll_ms / 1000)
    return last


async def _editor_tag(page: Any) -> str:
    editor = await _editor_locator(page)
    if editor is None:
        return ""
    try:
        return (await editor.evaluate("el => (el.tagName || '').toLowerCase()")) or ""
    except Exception:  # noqa: BLE001
        return ""


async def send_composer(
    page: Any,
    button: Any | None,
    *,
    hotkey: str = POST_HOTKEY,
    grace_seconds: float = 3.0,
) -> str:
    """Send the composed tweet, escalating only as far as needed.

    Returns a short label for the logs: ``hotkey``, ``click``, ``js-click``,
    or ``hotkey-unconfirmed``. Callers still poll the page for the real
    outcome — this only guarantees a send was *attempted*.

    The escalation is deliberately guarded: after the hotkey we wait for the
    composer to react (text cleared / gone / button disabled). Only if the
    composer is untouched *and* the button is still enabled do we click, so a
    working hotkey can never turn into a double post.

    The new textarea composer skips the hotkey entirely: Cmd/Ctrl+Enter there
    inserts a newline instead of sending, and that text change would look like
    a successful send to the guard below. Clicking the (verified enabled) Post
    button is both simpler and unambiguous.
    """
    tag = await _editor_tag(page)
    baseline = await read_editor_text(page)
    used_hotkey = tag not in ("textarea", "input")

    if used_hotkey:
        try:
            await page.keyboard.press(hotkey)
        except Exception:  # noqa: BLE001
            pass

        loop = asyncio.get_running_loop()
        deadline = loop.time() + grace_seconds
        while loop.time() < deadline:
            await asyncio.sleep(0.25)
            now = await read_editor_text(page)
            # Require a baseline: with no text to clear, "" is not evidence.
            if baseline and (
                now == "" or (baseline != "?" and now != "?" and now != baseline)
            ):
                return "hotkey"

    if button is None:
        return "hotkey-unconfirmed" if used_hotkey else "no-button"

    if used_hotkey:
        try:
            if not await _enabled(button):
                # Disabled = X is submitting; the hotkey landed.
                return "hotkey"
            if not await _visible(button, 150):
                return "hotkey"
        except Exception:  # noqa: BLE001
            return "hotkey"
    else:
        # Click path (new textarea composer): X may still be processing media,
        # so give the button a moment to enable. A still-disabled button is
        # *not* evidence of a send — report it so the caller can fail loudly.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while loop.time() < deadline and not await _enabled(button):
            await asyncio.sleep(0.25)
        if not await _enabled(button):
            return "not-ready"

    if await click_element(button, timeout_ms=2_500):
        # The JS fallback inside _click is reported separately only when the
        # real pointer click didn't happen; either way the send was attempted.
        return "click"
    return "hotkey-unconfirmed" if used_hotkey else "click-failed"


async def dismiss_autocomplete(page: Any) -> None:
    """Close X's hashtag/mention suggestion list — only if one is open.

    The typing loop presses this after every hashtag. In the old
    ``contenteditable`` composer a stray Escape was harmless, but the new
    ``<textarea>`` composer treats Escape as "close the modal", so pressing it
    blindly would throw away the draft mid-typing.
    """
    for sel in (
        '[role="listbox"]',
        '[role="option"]',
        '[data-testid="typeaheadDropdown"]',
        '[data-testid="spaceExplorerFinderPanel"]',
    ):
        try:
            if await page.locator(sel).first.is_visible(timeout=100):
                await page.keyboard.press("Escape")
                await asyncio.sleep(0.2)
                return
        except Exception:  # noqa: BLE001
            continue


# --- Media -----------------------------------------------------------------


async def _composer_root(page: Any) -> Any:
    """The narrowest container holding the composer controls.

    Priority: the open composer dialog (new-post modal) → the ``<form>`` around
    the editor (inline reply composer) → the page. Searching inside this root
    first is what stops the reply flow from grabbing a "Follow" button or the
    timeline's reply icon instead of the composer's send button.
    """
    dialog = await _active_composer_dialog(page)
    if dialog is not None:
        return dialog
    editor = await _editor_locator(page)
    if editor is not None:
        try:
            form = editor.locator("xpath=ancestor::form[1]")
            if await form.count():
                return form.first
        except Exception:  # noqa: BLE001
            pass
    return page


async def _media_preview_count(scope: Any, sel: str) -> int:
    try:
        return await scope.locator(sel).count()
    except Exception:  # noqa: BLE001
        return 0


async def attach_files(page: Any, paths: list[str]) -> str | None:
    """Upload attachments through the composer's hidden file input. Returns
    None on success or a Thai error string."""
    root = await _composer_root(page)
    roots = [root, page] if root is not page else [page]
    file_input = None
    for candidate_root in roots:
        for sel in FILE_INPUT_SELECTORS:
            loc = candidate_root.locator(sel).first
            try:
                if await loc.count():
                    file_input = loc
                    break
            except Exception:  # noqa: BLE001
                continue
        if file_input is not None:
            break
    if file_input is None:
        return "หา input สำหรับแนบไฟล์ไม่เจอ — X อาจเปลี่ยนหน้าจอเขียนโพสต์"

    preview_sel = "img, video, " + _combined(ATTACHMENT_SELECTORS)
    scope = root
    if root is page:
        # Nearest ancestor of the file input that also holds an editor, never body/html.
        anc = file_input.locator(
            'xpath=ancestor::*[not(self::body) and not(self::html)]'
            '[.//textarea or .//*[@contenteditable="true"]][1]'
        )
        try:
            if await anc.count():
                scope = anc.first
        except Exception:  # noqa: BLE001
            pass
        if scope is page:
            # ponytail: no composer container found; img/video would count lazy timeline media
            preview_sel = _combined(ATTACHMENT_SELECTORS)

    before = await _media_preview_count(scope, preview_sel)
    try:
        await file_input.set_input_files(paths, timeout=30_000)
    except Exception as e:  # noqa: BLE001
        log.exception("set_input_files failed")
        return f"แนบไฟล์ไม่สำเร็จ: {e}"

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 20.0
    while loop.time() < deadline:
        if await _media_preview_count(scope, preview_sel) > before:
            return None
        await asyncio.sleep(0.5)

    return (
        "X ยังไม่ได้รับไฟล์แนบหลังจากรอ 20 วิ — "
        "อาจเปลี่ยน layout หรือไฟล์ใหญ่เกิน"
    )

