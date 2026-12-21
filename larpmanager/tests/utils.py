# LarpManager - https://larpmanager.com
# Copyright (C) 2025 Scanagatta Mauro
#
# This file is part of LarpManager and is dual-licensed:
#
# 1. Under the terms of the GNU Affero General Public License (AGPL) version 3,
#    as published by the Free Software Foundation. You may use, modify, and
#    distribute this file under those terms.
#
# 2. Under a commercial license, allowing use in closed-source or proprietary
#    environments without the obligations of the AGPL.
#
# If you have obtained this file under the AGPL, and you make it available over
# a network, you must also make the complete source code available under the same license.
#
# For more information or to purchase a commercial license, contact:
# commercial@larpmanager.com
#
# SPDX-License-Identifier: AGPL-3.0-or-later OR Proprietary

import io
import logging
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import parse_qs, urlparse

import pandas as pd
from django.utils import translation
from playwright.sync_api import Error as PlaywrightError, expect

logger = logging.getLogger(__name__)

password = "banana"
orga_user = "orga@test.it"
test_user = "user@test.it"

EXPAND_ATTEMPTS = 5
SHORT_TIMEOUT = 10_000
LONG_TIMEOUT = 60_000

def logout(page: Any) -> None:
    page.locator("#sidebar a.logout-link").click()


def login_orga(page: Any, live_server: Any) -> None:
    login(page, live_server, orga_user)


def login_user(page: Any, live_server: Any) -> None:
    login(page, live_server, test_user)


def login(page: Any, live_server: Any, name: Any) -> None:
    go_to(page, live_server, "/login")

    page.locator("#id_username").fill(name)
    page.locator("#id_password").fill(password)
    submit_confirm(page)
    expect(page.locator("#banner")).not_to_contain_text("Login")


def handle_error(page: Any, e: Any, test_name: Any) -> NoReturn:
    logger.error("Error on %s: %s\n", test_name, page.url)
    logger.error(e)

    # uid = timezone.now().strftime("%Y%m%d_%H%M%S")
    # page.screenshot(path=f"test_screenshots/{test_name}_{uid}.png")

    raise e


def print_text(page: Any) -> None:
    visible_text = page.evaluate("""
        () => {
            function getVisibleText(element) {
                return [...element.querySelectorAll('*')]
                    .filter(el => el.offsetParent !== null) // Filter only visible elements
                    .map(el => el.innerText.trim()) // Extract text
                    .filter(text => text.length > 0) // Remove empty strings
                    .join('\\n'); // Join with new lines
            }
            return getVisibleText(document.body);
        }
    """)

    logger.debug(visible_text)


def go_to(page: Any, live_server: Any, path: Any) -> None:
    go_to_check(page, f"{live_server}/{path.lstrip('/')}")


def _wait_lm_ready(page: Any, timeout: int = 3000) -> None:
    # Playwright's click/goto already wait for initiated navigations to commit,
    # so the readiness flags below always refer to the new document; the flags
    # cover everything networkidle used to (datatables/question ajax) without
    # its mandatory 500ms of network silence.
    page.wait_for_load_state("domcontentloaded", timeout=timeout)

    page.wait_for_function("() => window._lmReady === true", timeout=timeout)

    page.wait_for_function(
        "() => !window._datatablesInitPending || window._datatablesInitPending <= 0",
        timeout=timeout,
    )

    page.wait_for_function(
        "() => !window._questionLoadPending || window._questionLoadPending <= 0",
        timeout=timeout,
    )

    ooops_check(page)


def go_to_check(page: Any, path: Any) -> None:
    page.goto(path)
    _wait_lm_ready(page)
    body_class = page.locator("body").get_attribute("class") or ""
    parsed = urlparse(page.url)
    url_path = parsed.path.rstrip("/")
    has_frame = "frame" in parse_qs(parsed.query)
    if "manage" in body_class and not url_path.endswith("/manage") and not has_frame:
        info = page.locator("#info_bar #info")
        assert info.count() > 0, f"#info_bar #info missing on {page.url}"
        assert info.inner_text().strip(), f"#info_bar #info empty on {page.url}"


def get_request(page: Any, live_server: Any, path: Any) -> dict:
    api_context = page.request
    response = api_context.get(f"{live_server}/{path}")
    assert response.ok
    return response.json()


def submit(page: Any) -> None:
    submit_confirm(page)
    page.wait_for_load_state("load")
    page.wait_for_load_state("domcontentloaded")
    ooops_check(page)


def ooops_check(page: Any) -> None:
    banner = page.locator("#banner")
    if banner.count() > 0:
        try:
            expect(banner).not_to_contain_text("Oops")
            expect(banner).not_to_contain_text("404")
        except AssertionError:
            raise Exception(f"Error on {page.url}: {banner.inner_text()}")


def check_download(page: Any, link: str, locator: Any = None) -> None:
    max_tries = 3
    current_try = 0

    while current_try < max_tries:
        try:
            with page.expect_download(timeout=LONG_TIMEOUT) as download_info:
                if locator is not None:
                    locator.click()
                else:
                    # auto-waits for either, instead of counting before the page has loaded
                    target = page.get_by_role("link", name=link).or_(page.get_by_role("button", name=link))
                    target.first.click()
            download = download_info.value
            download_path = download.path()
            assert download_path is not None, "Download failed"

            with open(download_path, "rb") as f:
                content = f.read()

            file_size = os.path.getsize(download_path)
            assert file_size > 0, "File empty"

            # handle zip: extract CSVs, read with pandas
            if zipfile.is_zipfile(io.BytesIO(content)) or zipfile.is_zipfile(download_path):
                with zipfile.ZipFile(io.BytesIO(content)) as zf:
                    csv_members = [m for m in zf.namelist() if m.lower().endswith(".csv")]
                    assert csv_members, "ZIP contains no CSV files"
                    for member in csv_members:
                        with zf.open(member) as f:
                            df = pd.read_csv(f)
                            assert not df.empty, f"Empty csv {member}"
                return

            # if plain CSV, read with pandas
            lower_name = str(Path(download.suggested_filename or download_path).name.lower())
            if lower_name.endswith(".csv"):
                df = pd.read_csv(io.BytesIO(content))
                assert not df.empty, f"Empty csv {lower_name}"
                return

            return

        except Exception as err:
            logger.warning("Download attempt %s/%s failed: %s", current_try + 1, max_tries, err)
            current_try += 1
            if current_try >= max_tries:
                raise


def check_pdf_zip_download(page: Any, link: str, locator: Any = None) -> None:
    """Download a ZIP and verify it contains at least one PDF file."""
    max_tries = 3
    current_try = 0
    while current_try < max_tries:
        try:
            with page.expect_download(timeout=LONG_TIMEOUT) as download_info:
                if locator is not None:
                    locator.click()
                else:
                    # auto-waits for either, instead of counting before the page has loaded
                    target = page.get_by_role("link", name=link).or_(page.get_by_role("button", name=link))
                    target.first.click()
            download = download_info.value
            download_path = download.path()
            assert download_path is not None, "Download failed"
            with open(download_path, "rb") as f:
                content = f.read()
            assert zipfile.is_zipfile(io.BytesIO(content)), "Downloaded file is not a ZIP"
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                pdf_members = [m for m in zf.namelist() if m.lower().endswith(".pdf")]
                assert pdf_members, "ZIP contains no PDF files"
            return
        except Exception as err:
            logger.warning("PDF zip download attempt %s/%s failed: %s", current_try + 1, max_tries, err)
            current_try += 1
            if current_try >= max_tries:
                raise


def fill_tinymce(page, iframe_id, text, show=True) -> None:
    """In test setting tinymce is not rendered, just fill the textarea.

    With show, the field is expanded first if it is collapsed behind its "Show" link.
    """

    input_element = page.locator(f"#{iframe_id}")

    if show:
        show_link_selector = f'a.my_toggle[tog="f_{iframe_id}"]'
        show_link = page.locator(show_link_selector)
        # short texts of the player form are already expanded, without link
        expect(show_link.or_(input_element).filter(visible=True).first).to_be_visible()
        if not input_element.is_visible():
            show_link.click()
        input_element.wait_for(state="visible")

    input_element.fill(f"<p>{text}</p>", force=True)


def _checkboxes(page: Any, check: Any = True) -> None:
    checkboxes = page.locator('input[type="checkbox"]')
    count = checkboxes.count()
    for i in range(count):
        checkbox = checkboxes.nth(i)
        if checkbox.is_visible() and checkbox.is_enabled():
            if check:
                if not checkbox.is_checked():
                    checkbox.check(force=True)
            elif checkbox.is_checked():
                checkbox.uncheck(force=True)

    submit_confirm(page)


def _submit_labels_pattern(page: Any) -> re.Pattern:
    """Match the labels of the submit buttons, in English and in the page language."""
    labels = ["Confirm", "Submit", "Execute"]
    language = page.locator("html").first.get_attribute("lang") or "en"
    with translation.override(language):
        labels += [translation.gettext(label) for label in labels]
    return re.compile(rf"^\s*({'|'.join(re.escape(label) for label in labels)})\s*$", re.IGNORECASE)


def submit_confirm(page: Any, container_id: str = None) -> None:
    scope = page
    if container_id:
        scope = page.locator(f"#{container_id}")

    # Ensure any blocking loading screen is gone before searching for elements
    overlay = page.locator("#overlay")
    if overlay.is_visible():
        expect(overlay).to_be_hidden(timeout=SHORT_TIMEOUT)

    # Match the labels in the page language, or in English when not translated
    submit_btn = (
        scope.locator("button, input[type='submit'], a")
        .filter(has_text=_submit_labels_pattern(page))
        .first
    )

    submit_btn.scroll_into_view_if_needed()
    expect(submit_btn).to_be_visible()

    # Click normally to ensure actionability, fallback to forced action if styling dictates
    if submit_btn.evaluate("el => !!el.closest('#main_bulk')"):
        # bulk operations post via ajax, then reload the page: wait for the reload
        with page.expect_navigation(timeout=LONG_TIMEOUT):
            submit_btn.click(force=True)
    else:
        submit_btn.click(force=True)

    _wait_lm_ready(page, timeout=SHORT_TIMEOUT)


def submit_register(page: Any) -> None:
    # Settle late init
    _wait_lm_ready(page)
    url_before = page.url

    page.get_by_role("button", name="Continue").click()
    page.locator("#riepilogo").wait_for(state="visible", timeout=SHORT_TIMEOUT)

    # Click the real submit button by id
    register_go = page.locator("#register_go")
    register_go.scroll_into_view_if_needed()
    expect(register_go).to_be_visible()
    register_go.click()

    # Assert the navigation actually happened
    page.wait_for_url(lambda url: url != url_before, timeout=SHORT_TIMEOUT)
    _wait_lm_ready(page)
    ooops_check(page)


def wait_for_inline_edit(page: Any) -> Any:
    page.wait_for_selector("#excel-edit.visible #form-excel", timeout=SHORT_TIMEOUT)
    return page.locator("#excel-edit")


def submit_inline_edit(page: Any) -> None:
    submit_btn = page.get_by_role("button", name=re.compile(r"^(Confirm|Submit|Conferma)$", re.IGNORECASE))
    submit_btn.scroll_into_view_if_needed()
    expect(submit_btn).to_be_visible()
    count_before = page.evaluate("() => window._datatablesRefreshCount || 0")
    submit_btn.click(force=True)
    page.wait_for_function(
        f"() => (window._datatablesRefreshCount || 0) > {count_before}",
        timeout=LONG_TIMEOUT,
    )


def save_modal(page: any, frame: Any) -> None:
    submit_btn = frame.get_by_role("button", name=re.compile(r"^(Confirm|Submit|Conferma)$", re.IGNORECASE))
    submit_btn.scroll_into_view_if_needed()
    expect(submit_btn).to_be_visible()
    url_before = page.url
    count_before = page.evaluate("() => window._datatablesRefreshCount || 0")
    submit_btn.click(force=True)
    page.wait_for_function(
        f"() => (window._datatablesRefreshCount || 0) > {count_before} || window.location.href !== {repr(url_before)}",
        timeout=LONG_TIMEOUT,
    )
    page.locator("#lm-modal").wait_for(state="hidden")

def confirm_modal(page: Any) -> None:
    """Open the confirmation modal and confirm."""
    frame = get_modal_iframe(page)
    save_modal(page, frame)


def delete_modal(page: Any, trash_locator: Any = None, name: str = None) -> None:
    """Open the v21 delete confirmation modal, optionally check the element name, and confirm.

    Clicks the trash icon (the first one on the page when no locator is given), waits for the
    iframe modal to appear, verifies the confirmation message contains the expected name when
    provided, then clicks Confirm and waits for the listing to refresh and the modal to close.
    """
    if trash_locator is None:
        trash_locator = page.locator("a:has(i.fa-trash)").first
    trash_locator.click(force=True)
    frame = get_modal_iframe(page)
    if name is not None:
        expect(frame.locator(".delete-confirm-message")).to_contain_text(name)
    save_modal(page, frame)


def add_links_to_visit(links_to_visit: Any, page: Any, visited_links: Any) -> None:
    new_links = page.eval_on_selector_all("a", "elements => elements.map(e => e.href)")
    for link in new_links:
        if "logout" in link:
            continue
        if link.endswith(("#", "#menu", "#sidebar", "print", ".jpg")):
            continue
        if any(s in link for s in ["features", "pdf", "backup", "guides", "privacy", "tutorials"]):
            continue
        if re.search(r"/manage/upload/[\w-]+/template/", link):
            continue
        if re.search(r"/manage/membership/[\w-]+/request/", link):
            continue
        parsed_url = urlparse(link)
        if parsed_url.hostname not in ("localhost", "127.0.0.1"):
            continue
        if link not in visited_links and link not in links_to_visit:
            links_to_visit.append(link)


def check_feature(page: Any, name: Any) -> None:
    block = page.locator(".feature_checkbox").filter(has=page.get_by_text(name, exact=True))
    block.get_by_role("checkbox").check()


def load_image(page: Any, element_id: Any) -> None:
    image_path = Path(__file__).parent / "image.jpg"
    upload(page, element_id, image_path)


def load_image_hidden(page: Any, element_id: str) -> None:
    """Set files on a hidden file input (e.g. inside an avatar dropzone widget)."""
    image_path = Path(__file__).parent / "image.jpg"
    sel = element_id.lstrip("#")
    page.evaluate(f"document.getElementById('{sel}').style.display = 'block'")
    inp = page.locator(element_id)
    inp.set_input_files(str(image_path))


def upload(page: Any, element_id: Any, image_path: Any) -> None:
    inp = page.locator(element_id)
    inp.scroll_into_view_if_needed()
    expect(inp).to_be_visible(timeout=LONG_TIMEOUT)
    inp.set_input_files(str(image_path))


def normalize_whitespace(text: str) -> str:
    """Normalize whitespace by removing newlines and collapsing multiple spaces."""

    text = re.sub(r"<[^>]+>", "", text)

    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        line_lower = line.lower()
        # Filter out JavaScript code patterns
        js_patterns = [
            "addeventlistener",
            "preventdefault",
            "window.location",
            ".split(",
            ".href",
            "let ",
            "const ",
            "var ",
        ]
        if line_lower.startswith("document.") or any(pattern in line_lower for pattern in js_patterns):
            continue
        lines.append(line)

    text = " ".join(" ".join(lines).split())

    # Remove pipes separator
    text = text.replace("|", "")
    # Replace newlines and tabs with spaces
    text = text.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    # Collapse multiple spaces into single space
    text = re.sub(r"\s+", " ", text)
    # Strip leading/trailing whitespace
    return text.strip().lower()


def _normalized_snapshot(locator) -> str:
    """Collect the normalized visible text of a locator, including form field values
    and same-origin iframe bodies."""
    raw_parts = []

    # main text element
    raw_parts.append(locator.inner_text() or "")

    # field values
    try:
        field_values = locator.evaluate(
            """(el) => Array.from(el.querySelectorAll('input, textarea, select'))
                .map(f => f.tagName === 'SELECT'
                    ? Array.from(f.selectedOptions).map(o => o.text).join(' ')
                    : f.value)
                .join(' ')"""
        )
        raw_parts.append(field_values or "")
    except:
        pass

    # iframe discendenti (same-origin)
    iframes = locator.locator("iframe")
    count = iframes.count()

    for i in range(count):
        frame_locator = iframes.nth(i).frame_locator(":scope")
        try:
            raw_parts.append(frame_locator.locator("body").inner_text())
        except:
            pass  # iframe non accessibile / cross-origin

    return normalize_whitespace("\n".join(raw_parts))


def expect_normalized(page, locator, expected: str, timeout=SHORT_TIMEOUT):
    """Assert that the normalized text of a locator contains the expected string.

    Polls until the timeout, since content may still be filled in asynchronously
    (e.g. DataTables ajax rows) after the page load event."""
    locator.wait_for(state="visible", timeout=timeout)

    page.wait_for_load_state("load")
    page.wait_for_load_state("domcontentloaded")

    exp = normalize_whitespace(expected)
    deadline = time.monotonic() + timeout / 1000
    while True:
        try:
            actual = _normalized_snapshot(locator)
        except PlaywrightError:
            actual = ""
        if exp in actual:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"Text mismatch\n\nEXPECTED:\n{exp}\n\nACTUAL:\n{actual}")
        page.wait_for_timeout(250)


def click_option(input_locator):
    """Toggle a radio/checkbox whose native input is visually hidden by lm.css.

    Inline registration/character options hide the native input with zero size
    (see .reg-checkbox-class / .reg-radio-class in lm.css), so Playwright cannot
    click it directly; click the wrapping label, which forwards the toggle."""
    input_locator.locator("xpath=ancestor::label[1]").click()


def expand_options(scope):
    """Reveal the options hidden by the collapse-unselected choice widgets.

    When a form edits an already saved registration or character, single and
    multiple choice questions render only the selected options; the remaining
    ones are hidden behind a "Show other options" link, and must be expanded
    before they can be read or clicked. ``scope`` may be a page, a frame or a
    locator; every still-collapsed link inside it is expanded."""
    links = scope.locator(".opt-show-more")
    # the links are rendered by the server: once the document is parsed, they are all there
    if isinstance(scope, FrameLocatorWithPage):
        document = scope._get_frame()
    elif hasattr(scope, "wait_for_load_state"):
        document = scope
    else:
        document = scope.page
    document.wait_for_load_state("domcontentloaded")
    for index in range(links.count()):
        link = links.nth(index)
        # the link is served by a delegated listener, retry until larpmanager.js is bound
        for _attempt in range(EXPAND_ATTEMPTS):
            if not link.is_visible() or not link.locator(".sl-show").is_visible():
                break
            link.click()
            try:
                expect(link.locator(".sl-hide")).to_be_visible(timeout=1000)
            except AssertionError:
                continue
            break


def drag_reorder(page, source, target):
    """Drag a reorder handle onto a target row and persist the new order.

    Both the DataTables ``rowReorder`` widget (mouse events) and the inline-option
    editor (native HTML5 drag-and-drop) listen for a real pointer sequence. Playwright's
    ``Locator.drag_to`` is flaky for the HTML5 path because Chromium only emits
    ``dragstart``/``dragover`` after several intermediate moves. Drive the mouse manually
    with the documented multi-move pattern instead so both mechanisms fire reliably.

    source/target may be main-page or frame locators; ``bounding_box`` returns
    main-viewport coordinates either way, so ``page.mouse`` works for both."""
    source.scroll_into_view_if_needed()
    src_box = source.bounding_box()
    tgt_box = target.bounding_box()
    sx = src_box["x"] + src_box["width"] / 2
    sy = src_box["y"] + src_box["height"] / 2
    tx = tgt_box["x"] + tgt_box["width"] / 2
    ty = tgt_box["y"] + tgt_box["height"] / 2

    page.mouse.move(sx, sy)
    page.mouse.down()
    # First move past the drag threshold to trigger dragstart, then onto the
    # target so dragover/row-reorder fires; extra steps keep Chromium happy.
    page.mouse.move(sx, sy + 8, steps=5)
    page.mouse.move(tx, ty, steps=10)
    page.mouse.move(tx, ty, steps=5)
    page.mouse.up()
    just_wait(page)


def just_wait(page, big=False):
    if not hasattr(page, "wait_for_timeout"):
        return
    wait = 2000 if big else 500
    page.wait_for_timeout(wait)
    page.wait_for_load_state("load")
    page.wait_for_load_state("domcontentloaded")

def click_and_wait_accounting(page):
    """Wait until the accounting AJAX call in registrations.html has completed."""
    page.get_by_role("link", name="accounting", exact=True).click()
    page.locator("#load_accounting.select").wait_for()


def wait_question_load(page: Any, key: str) -> None:
    """Wait until a specific question column AJAX call in load.js has completed.

    key: the q_uuid / key attribute value on the .load_que link that was clicked.
    """
    page.wait_for_function(f"typeof window.done !== 'undefined' && ('{key}' in window.done)")


def wait_questions_page_ready(page: Any) -> None:
    """Wait until any pending navigation settled and load.js finished initializing.

    Retries because a navigation started just before (e.g. a form submit) can
    destroy the execution context mid-wait.
    """
    last_error = None
    for _attempt in range(3):
        try:
            page.wait_for_load_state("load")
            page.wait_for_function("window._questionsPageReady === true", timeout=SHORT_TIMEOUT)
            return
        except PlaywrightError as exc:
            last_error = exc
    raise last_error


def click_and_wait_question(page: Any, name: str) -> None:
    """Click a question column link and wait if it triggers AJAX.

    Retried as a whole: if called right after a form submit, the readiness checks
    can pass on the old page and the click gets lost when navigation completes,
    so on timeout the click is attempted again on the settled page.
    """
    last_error = None
    for _attempt in range(3):
        try:
            wait_questions_page_ready(page)
            load_que = page.locator("a.load_que", has_text=name)
            if load_que.count() > 0:
                key = load_que.get_attribute("key")
                # columns shown by default are already loaded: clicking would hide them
                if "select" not in (load_que.get_attribute("class") or "").split():
                    load_que.click()
                wait_question_load(page, key)
            else:
                toggle = page.locator("a.table_toggle", has_text=name)
                tog = toggle.get_attribute("tog")
                page.evaluate("window._tableToggleDone = null")
                toggle.click()
                just_wait(page)
                page.wait_for_function(f"window._tableToggleDone === '{tog}'", timeout=SHORT_TIMEOUT)
            return
        except PlaywrightError as exc:
            logger.warning("click_and_wait_question %s attempt %s failed: %s", name, _attempt + 1, exc)
            last_error = exc
    raise last_error


def fill_slug(locator, value):
    """Open the collapsed slug field and fill it."""
    locator.locator(".slug_change").click()
    locator.locator("#slug").fill(value)


def fill_date(locator, selector, value):
    """Fill a native date / datetime-local input by setting its ISO value via JS."""
    locator.locator(selector).evaluate(
        "(el, v) => { if (el.type === 'datetime-local' && !v.includes('T')) v += 'T00:00';"
        " el.value = v; el.dispatchEvent(new Event('change', {bubbles: true})); }",
        value,
    )


class FrameLocatorWithPage:
    """Wraps a FrameLocator with the real Page so helpers can call keyboard/wait methods."""

    def __init__(self, frame_locator, page, iframe_locator=None):
        object.__setattr__(self, "_frame", frame_locator)
        object.__setattr__(self, "_real_page", page)
        object.__setattr__(self, "_iframe_locator", iframe_locator)

    def _get_frame(self):
        """Return the actual Frame object for JS evaluation in this iframe's context."""
        if self._iframe_locator is not None:
            return self._iframe_locator.element_handle().content_frame()
        return self._real_page

    def wait_for_function(self, *args, **kwargs):
        return self._get_frame().wait_for_function(*args, **kwargs)

    def evaluate(self, *args, **kwargs):
        return self._get_frame().evaluate(*args, **kwargs)

    def __getattr__(self, name):
        try:
            return getattr(self._frame, name)
        except AttributeError:
            return getattr(self._real_page, name)

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)


class InlineOptionRow:
    """Compatibility wrapper for the inline options editor.

    Exposes the same selector API (#id_name, #id_price, ...) that tests used
    with the old modal-iframe flow, mapping it onto one row of the inline
    editor. Fields living in the expandable details row are reached by
    expanding it on demand.
    """

    PRIMARY_FIELDS = {
        "#id_name": "input[name=name]",
        "#id_price": "input[name=price]",
        "#id_max_available": "input[name=max_available]",
    }
    DETAILS_FIELDS = {
        "#id_description": "textarea[name=description]",
    }

    def __init__(self, page, row):
        self.page = page
        self.row = row
        self.details = row.locator("xpath=following-sibling::tr[1]")

    def _ensure_details(self):
        if "hide" in (self.details.get_attribute("class") or ""):
            self.row.locator(".io-toggle-details").click()
            self.page.wait_for_timeout(200)

    def locator(self, selector):
        if selector in self.PRIMARY_FIELDS:
            return self.row.locator(self.PRIMARY_FIELDS[selector])
        # The select2 dropdown is portaled to the page body
        if "select2-results" in selector or "select2-dropdown" in selector:
            return self.page.locator(selector)
        self._ensure_details()
        if selector in self.DETAILS_FIELDS:
            return self.details.locator(self.DETAILS_FIELDS[selector])
        return self.details.locator(selector)

    def get_by_role(self, role, *args, **kwargs):
        # The select2 dropdown is portaled to the page body
        if role == "option":
            return self.page.get_by_role(role, *args, **kwargs)
        self._ensure_details()
        return self.details.get_by_role(role, *args, **kwargs)

    def searchbox(self, field):
        """Return the select2 search field of an M2M column (requirements / tickets)."""
        self._ensure_details()
        container = self.details.locator(f"select[name={field}] ~ .select2")
        return container.get_by_role("searchbox")


def new_option(page):
    count_before = page.locator("#inline-options-body tr.inline-option").count()
    page.locator("#inline-options .add-inline-option").click()
    page.locator("#inline-options-body tr.inline-option").nth(count_before).wait_for(state="visible")
    row = page.locator("#inline-options-body tr.inline-option").last
    return InlineOptionRow(page, row)


def get_option(page, uuid):
    """Return the inline editor row for an existing option."""
    row = page.locator(f'#inline-options-body tr.inline-option[data-uuid="{uuid}"]')
    return InlineOptionRow(page, row)


def submit_option(page, option):
    # The inline editor autosaves: blur the fields and wait for the row
    # to receive its uuid (i.e. for the server to confirm the save)
    page.keyboard.press("Tab")
    expect(option.row).to_have_attribute("data-uuid", re.compile(".+"), timeout=SHORT_TIMEOUT)


def get_modal_iframe(page):
    iframe_locator = page.locator("#lm-modal iframe")
    iframe_locator.wait_for(state="visible")
    frame_handle = iframe_locator.element_handle()
    if frame_handle:
        frame = frame_handle.content_frame()
        if frame:
            frame.wait_for_load_state("domcontentloaded")
    return FrameLocatorWithPage(iframe_locator.content_frame, page, iframe_locator)

def topbar(page, link):
    icon_link("#topbar", page, link)

def sidebar(page, link):
    open_sidebar_module(page, link)
    icon_link("#sidebar", page, link)


def open_sidebar_module(page: Any, link: str) -> None:
    """Open the closed sidebar module holding a link, so the link can be clicked."""
    exact_pattern = re.compile(f"^{re.escape(link)}$", re.IGNORECASE)
    has_link = page.locator("a").filter(has=page.locator("span", has_text=exact_pattern))
    page.locator("#sidebar").locator("a").filter(has=page.locator("span", has_text=exact_pattern)).first.wait_for(
        state="attached"
    )
    if (
        page.locator("#sidebar .sidebar-link")
        .filter(has=page.locator("span", has_text=exact_pattern))
        .filter(visible=True)
        .count()
    ):
        return
    closed = page.locator("#sidebar .sidebar-module:not(.is-open)").filter(
        has=page.locator(".sidebar-module-children").filter(has=has_link)
    )
    if page.locator("#sidebar.sidebar-collapsed").count():
        # collapsed sidebar: the pages of a module are shown in a flyout on hover
        page.locator("#sidebar .sidebar-module").filter(
            has=page.locator(".sidebar-module-children").filter(has=has_link)
        ).first.locator(".sidebar-module-head").hover()
    elif closed.count():
        closed.first.locator(".sidebar-module-toggle").click()


def icon_link(container, page, link):
    exact_pattern = re.compile(f"^{re.escape(link)}$", re.IGNORECASE)

    locator = (
        page.locator(container)
        .locator("a")
        .filter(has=page.locator("span", has_text=exact_pattern))
    )

    locator.wait_for(state="visible")
    locator.click()
    _wait_lm_ready(page)


def _wait_select2_results(page):
    page.locator(".select2-results__option").first.wait_for(state="visible")
    expect(page.locator(".select2-results__option")).not_to_have_count(0)


def _select2_search_and_pick(searchbox, iframe, value):
    # fill() skips the "stable" check that click() requires, handling toggle animations
    searchbox.fill(value)
    iframe.locator(".select2-results__option").first.wait_for(state="visible")
    expect(iframe.locator(".select2-results__option")).not_to_have_count(0)
    iframe.locator(".select2-results__option").first.click()
    iframe.locator(".select2-dropdown").wait_for(state="hidden")


def char_dual_pick(context, term, name):
    """Select a character by name in a CharacterDualListWidget.

    context: a Playwright Locator or Page scoped to the widget's container (e.g. edit_iframe).
    term: search string to type in the available-side search box.
    name: the character name text to match and click in the available list.
    """
    search = context.locator(".char-dual-available .char-dual-search").first
    search.wait_for(state="visible")
    search.fill(term)
    item = context.locator(".char-dual-avail-list .char-dual-item").filter(has_text=name).first
    item.wait_for(state="visible", timeout=SHORT_TIMEOUT)
    item.click()
    context.locator(".char-dual-sel-list .char-dual-item").filter(has_text=name).wait_for(state="visible", timeout=SHORT_TIMEOUT)
