"""Finite approved portal preparation, reusing D's local browser guards."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from enum import IntEnum
from typing import Literal, TypedDict, cast

from playwright.async_api import (
    BrowserContext,
    CDPSession,
    Download,
    ElementHandle,
    Frame,
    Page,
    Request,
)
from playwright.async_api import Error as PWError

from .d_form_diagnostics import active_diagnostics
from .d_form_flow import (
    FIELDS,
    FORM_BLOCKERS,
    MODAL,
    PASSWORD_CONTROL,
    Flow,
    FlowEmit,
    Stop,
    need,
)

_logger = logging.getLogger("uvicorn.error.d_form")
PortalFence = Callable[[float | None], Awaitable[None]]


class PortalStep(IntEnum):
    CONNECT = 3
    ENTRY = 4
    CLOSE_INFORMATION = 9
    OPEN_MENU = 12
    MAXIMIZE = 13
    WAIT_READY = 14
    FIELDS = 15


class TargetInfo(TypedDict):
    targetId: str
    browserContextId: str


CLOSE = (
    ".el-dialog__headerbtn,.ant-modal-close,.layui-layer-close,.k-i-close,.k-svg-i-x,"
    '[aria-label="Close"],[aria-label="关闭"],[title="关闭"],[title="Close"]'
)
SAFE = r"""e=>{const a=e.closest('button,input');const t=(a?.type||'').toLowerCase();
const h=e.closest('a')?.getAttribute('href')||'';
return e.isConnected&&e.getClientRects().length>0&&!['password','file','reset','image'].includes(t)
&&!(t==='submit'&&a.form)&&(!h||['javascript:void(0)','javascript:void(0);','javascript:;'].includes(h));}"""
SAFE_TYPES = (
    r"""e=>[e,e.closest('button,input'),...e.querySelectorAll("""
    r"""'button,input')].filter(Boolean).every(x=>{
const t=(x.type||'').toLowerCase();return !['password','file','reset',"""
    r"""'image'].includes(t)&&!(t==='submit'&&x.form);})"""
)
IS_CLOSE = r"""e=>['','x','X','×','关闭','Close'].includes((e.innerText||'').trim())
&&!e.querySelector('a,button,input')&&(e.innerText||'').indexOf('送祝福')<0"""
KNOWN_INFORMATION = r"""e=>!e.querySelector('form,input,textarea,select,[contenteditable="true"]')
&&[...e.querySelectorAll('a,button,span,div')].some(x=>x.isConnected&&x.getClientRects().length>0
&&x.children.length===0&&(x.innerText||'').trim()==='送祝福')
&&[...e.querySelectorAll('button')].filter(x=>x.getClientRects().length>0)
.every(x=>['','x','X','×','关闭','Close','送祝福'].includes((x.innerText||'').trim()))"""
INFORMATION_FLAGS = (
    r"""e=>{
 const visible=x=>x.isConnected&&x.getClientRects().length>0;
 const links=[...e.querySelectorAll('a,button')].filter(visible);
 const unknown=links.filter(x=>!['','x','X','×','关闭','Close','送祝福'].includes("""
    r"""(x.innerText||'').trim()));
 return {
  input_free:!e.querySelector('form,input,textarea,select,[contenteditable="true"]'),
  greeting_link:links.some(x=>(x.innerText||'').trim()==='送祝福'),
  only_known_links:links.every(x=>['','x','X','×','关闭','Close','送祝福'].includes((x.innerText||'').trim())),
  greeting_leaf:[...e.querySelectorAll('a,button,span,div')].some(x=>visible(x)&&x.children.length===0&&(x.innerText||'').trim()==='送祝福'),
  unknown_links_count:unknown.length,
  unknown_close_only:unknown.length>0&&unknown.every(x=>x.matches('.el-dialog__headerbtn,.ant-modal-close,.layui-layer-close,.k-i-close,.k-svg-i-x,[aria-label="Close"],[aria-label="关闭"],[title="关闭"],[title="Close"]')||!!x.querySelector('.k-i-close,.k-svg-i-x')),
  unknown_private_glyph_only:unknown.length>0&&unknown.every(x=>/^[\uE000-\uF8FF\s]+$/u.test((x.innerText||'').trim())),
  unknown_greeting_container:unknown.length>0&&unknown.every(x=>[...x.querySelectorAll('span,div')].some(y=>visible(y)&&y.children.length===0&&(y.innerText||'').trim()==='送祝福')),
  unknown_approved_structure:unknown.length>0&&unknown.every(x=>x.matches('[aria-label="Close"],[aria-label="关闭"],[title="关闭"],[title="Close"]')||[...x.querySelectorAll('*')].some(y=>visible(y)&&y.children.length===0&&(y.innerText||'').trim()==='送祝福')),
  unknown_text_only:unknown.length>0&&unknown.every(x=>x.children.length===0),
  unknown_close_caption_known:[...e.querySelectorAll('[aria-label="Close"],[aria-label="关闭"],[title="关闭"],[title="Close"]')].filter(visible).every(x=>['','x','X','×','关闭','Close'].includes((x.innerText||'').trim())),
  close_candidates:e.querySelectorAll('.el-dialog__headerbtn,.ant-modal-close,.layui-layer-close,.k-i-close,.k-svg-i-x,[aria-label="Close"],[aria-label="关闭"],[title="关闭"],[title="Close"]').length
 };
}"""
)


class PortalFlow(Flow):
    def __init__(
        self,
        request: object,
        emit: FlowEmit,
        cancel: asyncio.Event,
        keepalive: PortalFence,
        publish_target: Callable[[str], None],
    ) -> None:
        super().__init__(request, emit, cancel)
        self.keepalive = keepalive
        self.publish_target = publish_target
        self._diagnostics = active_diagnostics()
        self.menu_pending = False
        # One-shot fixed portal entry after verified login; independent of menu_pending.
        self.entry_attempted = False
        self.entry_settled = False
        self._reused_entry: tuple[Page, str, str] | None = None
        cast(dict[str, object], self.summary).update(
            popup_closed=False, menu_opened=False, form_ready=False
        )
        self.summary["timings"].update(
            popup_locate=0.0, popup_click=0.0, popup_disappear=0.0, menu_ready=0.0
        )

    async def measure(
        self, step: PortalStep, work: Awaitable[None], *, menu_if_missing: bool = False
    ) -> bool:
        started = time.perf_counter()
        if self._diagnostics is not None:
            self._diagnostics.mark(f"portal_{step.name.lower()}", "started")
        try:
            await work
        except Stop as error:
            elapsed = time.perf_counter() - started
            if menu_if_missing and error.code == "CONTROL_MISSING":
                self.emit(step, "MENU", elapsed, "OK")
                return False
            self.emit(step, "FAIL", elapsed, error.code or "PREP_FAILED")
            raise
        except BaseException:
            self.emit(step, "FAIL", time.perf_counter() - started, "PREP_FAILED")
            raise
        self.emit(step, "PASS", time.perf_counter() - started, "OK")
        return True

    def page_changed(
        self, code: str, frame: Frame | None = None, page: Page | None = None
    ) -> None:
        if self._diagnostics is not None:
            if code == "PAGE_MAIN_FRAME_NAV":
                self._diagnostics.mark("portal_main_frame_navigation", "observed")
            elif code == "PAGE_CONTEXT_EVENT":
                self._diagnostics.mark("portal_page_created", "observed")
        # Only a dispatched, exact approved menu may change the page/frame set;
        # origins stay guarded by the context route and per-frame checks.
        expected = {"PAGE_MAIN_FRAME_NAV", "PAGE_CHILD_FRAME_NAV", "PAGE_CONTEXT_EVENT"}
        if self.menu_pending and code in expected:
            if page is not None:
                self.watch(page)
            return
        return super().page_changed(code, frame=frame, page=page)

    def egress_phase(self) -> str:
        # connect() and the one-shot entry both run in CONNECT; split them here.
        if self.phase == "CONNECT" and self.entry_attempted:
            return "PORTAL_ENTERED" if self.entry_settled else "PORTAL_ENTRY"
        return self.phase

    def watch(self, page: Page) -> None:
        self.event(
            page,
            "framenavigated",
            lambda frame, p=page: self.page_changed(
                "PAGE_MAIN_FRAME_NAV" if frame is p.main_frame else "PAGE_CHILD_FRAME_NAV",
                frame=frame,
            ),
        )
        self.event(page, "close", lambda _, p=page: self.page_changed("PAGE_TARGET_CLOSED", page=p))

        async def download(item: Download) -> None:
            await item.cancel()

        self.event(page, "download", download)

    async def sources(self, page: Page, cdp: CDPSession) -> None:
        await self.check_page_source(page, cdp)
        for frame in page.frames:
            if not self.scan_frame(frame, page):
                continue
            self.allowed_origin(frame.url, "frame")
            need(await frame.locator(PASSWORD_CONTROL).count() == 0, "LOGIN_REQUIRED")

    async def close_information(self) -> None:
        locate_started = time.perf_counter()
        await self.sources(cast(Page, self.page), cast(CDPSession, self.cdp))
        visible: list[ElementHandle] = []
        for candidate in await cast(Page, self.page).locator(MODAL).element_handles():
            if await candidate.is_visible():
                visible.append(candidate)
        outer: list[ElementHandle] = []
        for candidate in visible:
            if not any(
                [
                    await other.evaluate("(e,c)=>e.contains(c)", candidate)
                    for other in visible
                    if other is not candidate
                ]
            ):
                outer.append(candidate)
        self.summary["popup_modal_count"] = len(outer)
        if not outer:
            self.summary["timings"]["popup_locate"] = time.perf_counter() - locate_started
            return
        need(len(outer) == 1, "UNEXPECTED_DIALOG")
        modal = outer[0]
        self.summary["popup_shape_flags"] = cast(
            dict[str, bool | int], await modal.evaluate(INFORMATION_FLAGS)
        )
        need(await modal.evaluate(KNOWN_INFORMATION), "UNEXPECTED_DIALOG")
        close: list[ElementHandle] = []
        for candidate in await modal.query_selector_all(CLOSE):
            if not await candidate.is_visible():
                continue
            node = (await candidate.evaluate_handle('e=>e.closest("button,a")||e')).as_element()
            checked_node = cast(ElementHandle, node)
            if not any([await checked_node.evaluate("(e,p)=>e===p", prior) for prior in close]):
                close.append(checked_node)
        if len(close) != 1:
            _logger.info("d_form_portal control=information_close visible=%d", len(close))
            raise Stop("CONTROL_AMBIGUOUS" if close else "CONTROL_MISSING")
        target = close[0]
        need(
            await target.evaluate(SAFE)
            and await target.evaluate(SAFE_TYPES)
            and await target.evaluate(IS_CLOSE),
            "CONTROL_CHANGED",
        )
        self.summary["timings"]["popup_locate"] = time.perf_counter() - locate_started
        self.summary["action_attempts"] += 1
        stamp = time.perf_counter()
        try:
            await target.click(timeout=10000)
            self.summary["timings"]["popup_click"] = time.perf_counter() - stamp
            hidden_started = time.perf_counter()
            await modal.wait_for_element_state("hidden", timeout=10000)
            self.summary["timings"]["popup_disappear"] = time.perf_counter() - hidden_started
        finally:
            self.summary["timings"]["action_wait"] += time.perf_counter() - stamp
        self.summary["actions_completed"] += 1
        self.summary["executed_actions"].append("POPUP_CLOSE")
        self.summary["popup_closed"] = True

    async def open_menu(self) -> None:
        await self.keepalive(10)
        await self.check()
        context = cast(BrowserContext, self.context)
        candidates: list[tuple[Frame, ElementHandle]] = []
        for frame in cast(Page, self.page).frames:
            if not self.scan_frame(frame, cast(Page, self.page)):
                continue
            for candidate in await frame.get_by_text("运维管理", exact=True).element_handles():
                if await candidate.is_visible():
                    candidates.append((frame, candidate))
        if len(candidates) != 1:
            _logger.info("d_form_portal control=menu visible=%d", len(candidates))
            raise Stop("CONTROL_AMBIGUOUS" if candidates else "CONTROL_MISSING")
        target_frame, target = candidates[0]
        self.allowed_origin(target_frame.url, "frame")
        need(
            await target.evaluate("""e=>e.isConnected&&e.getClientRects().length>0
            &&(e.innerText||'').trim()==='运维管理'&&!e.closest('form')
            &&!e.querySelector('input,textarea,select,[contenteditable="true"]')"""),
            "CONTROL_CHANGED",
        )
        need(await target.evaluate(SAFE_TYPES), "CONTROL_CHANGED")
        href = await target.evaluate('e=>e.closest("a")?.href||""')
        if href and not href.startswith("javascript:"):
            self.allowed_origin(href, "href")
        # Probe belongs to a document that may unload after this authorized click;
        # completion is proven by the unique native-owned form, not old handles.
        self.summary["action_attempts"] += 1
        stamp = time.perf_counter()
        self.menu_pending = True
        rounds = pages_scanned = frames_seen = 0
        matching_pages = 0
        best_counts = dict.fromkeys(FIELDS, 0)
        click_seconds = probe_seconds = 0.0
        try:
            try:
                await target.click(timeout=10000)
            finally:
                click_seconds = time.perf_counter() - stamp
            chosen = None
            cdps: dict[Page, CDPSession] = {
                cast(Page, self.page): cast(CDPSession, self.cdp)
            }
            for _ in range(60):
                await self.keepalive(0)
                rounds += 1
                matching_pages = best_matches = 0
                best_counts = dict.fromkeys(FIELDS, 0)
                need(self.violation is None, self.violation or "PAGE_CHANGED")
                found: list[tuple[Page, CDPSession]] = []
                probe_started = time.perf_counter()
                try:
                    for page in context.pages:
                        if page is not self.page and not self.source_in_scope(page.url):
                            continue
                        pages_scanned += 1
                        frames_seen += len(page.frames)
                        if page not in cdps:
                            cdps[page] = await context.new_cdp_session(page)
                            self.sessions.append(cdps[page])
                        cdp = cdps[page]
                        await self.check_page_source(page, cdp)
                        counts = await self.field_counts(page, blockers=PASSWORD_CONTROL)
                        if any(v > 1 for v in counts.values()):
                            self.log_field_counts("menu_target", counts)
                            raise Stop("CONTROL_AMBIGUOUS")
                        matched = sum(v == 1 for v in counts.values())
                        matching_pages += int(matched > 0)
                        if matched > best_matches:
                            best_matches, best_counts = matched, counts
                        if matched == len(FIELDS):
                            found.append((page, cdp))
                finally:
                    probe_seconds += time.perf_counter() - probe_started
                if len(found) > 1:
                    _logger.info("d_form_portal control=menu_target complete_pages=%d", len(found))
                    raise Stop("CONTROL_AMBIGUOUS")
                if found:
                    chosen = found[0]
                    break
                await asyncio.sleep(0.25)
            if chosen is None:
                raise Stop("CONTROL_MISSING")
            page, cdp = chosen
            info = cast(TargetInfo, (await cdp.send("Target.getTargetInfo"))["targetInfo"])
            if self._diagnostics is not None:
                self._diagnostics.mark(
                    "portal_menu_target", "same_page" if page is self.page else "new_page"
                )
            self.page, self.cdp = page, cdp
            self.binding = replace(self.binding, target_id=info["targetId"])
            self.pages = set(context.pages)
            self.frame_urls = {frame: frame.url for frame in self.page.frames}
        finally:
            self.menu_pending = False
            self.summary["timings"]["action_wait"] += time.perf_counter() - stamp
            if self._diagnostics is not None:
                self._diagnostics.mark(
                    "portal_menu_probe",
                    "finished",
                    rounds=rounds,
                    click_ms=round(click_seconds * 1000),
                    probe_ms=round(probe_seconds * 1000),
                )
            _logger.info(
                "d_form_portal control=menu_target rounds=%d pages_scanned=%d frames_seen=%d "
                "matching_pages=%d best_page_category=%d best_page_position=%d "
                "best_page_description=%d click_ms=%d probe_ms=%d",
                rounds,
                pages_scanned,
                frames_seen,
                matching_pages,
                *(best_counts[field] for field in FIELDS),
                int(click_seconds * 1000),
                int(probe_seconds * 1000),
            )
        self.summary["actions_completed"] += 1
        self.summary["executed_actions"].append("MENU_OPEN")
        self.summary["menu_opened"] = True
        self.summary["timings"]["menu_ready"] = time.perf_counter() - stamp

    async def prepare_page(self) -> None:
        await self.prepare()

    async def _entry_document(self) -> tuple[Page, str, str]:
        page, cdp = cast(Page, self.page), cast(CDPSession, self.cdp)
        frame = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]
        need(self.violation is None, self.violation or "PAGE_CHANGED")
        need(not self.cancel.is_set(), "CANCELLED")
        need(not page.is_closed(), "PAGE_TARGET_CLOSED")
        need(self.page is page and self.cdp is cdp, "PAGE_CHANGED")
        document_url = frame["url"]
        fragment = frame.get("urlFragment", "")
        loader = frame.get("loaderId")
        need(
            "#" not in document_url
            and isinstance(fragment, str)
            and (not fragment or fragment.startswith("#")),
            "PAGE_CHANGED",
        )
        url = document_url + fragment
        need(url == page.url and loader and not frame.get("unreachableUrl"), "PAGE_CHANGED")
        return page, url, cast(str, loader)

    async def classify_entry(
        self, entry_url: str
    ) -> Literal["outside_entry", "bare_unconfirmed", "already_ready", "home_committed"]:
        page, cdp = cast(Page, self.page), cast(CDPSession, self.cdp)
        changing = False

        def frame_navigated(frame: Frame) -> None:
            nonlocal changing
            if frame is page.main_frame:
                changing = True

        def request_started(request: Request) -> None:
            nonlocal changing
            if request.is_navigation_request():
                try:
                    if request.frame is page.main_frame:
                        changing = True
                except PWError:
                    changing = True  # The navigation cannot be attributed yet.

        page.on("framenavigated", frame_navigated)
        page.on("request", request_started)
        try:
            initial_url = page.url
            document = await self._entry_document()
            need(not changing and document[:2] == (page, initial_url), "PAGE_CHANGED")
            if initial_url == entry_url + "#/main":
                self._reused_entry = document
                return "home_committed"
            if initial_url != entry_url:
                return "outside_entry"
            ready = await self.ready_control()
            await self.sources(page, cdp)
            need(await self._entry_document() == document and not changing, "PAGE_CHANGED")
            if ready == "none":
                return "bare_unconfirmed"
            self._reused_entry = document
            return "already_ready"
        finally:
            page.remove_listener("request", request_started)
            page.remove_listener("framenavigated", frame_navigated)

    async def ready_control(self) -> Literal["menu", "form", "none"]:
        page = cast(Page, self.page)
        for frame in page.frames:
            if not self.scan_frame(frame, page):
                continue
            self.allowed_origin(frame.url, "frame")
            menu = frame.get_by_text("运维管理", exact=True)
            for index in range(await menu.count()):
                if await menu.nth(index).is_visible():
                    return "menu"
        counts = await self.field_counts(page)
        return "form" if all(count == 1 for count in counts.values()) else "none"

    async def wait_ready(self) -> None:
        """The portal renders its menu or the form after the document loads.

        A reused entry must still be ready on the same document before preparation.
        """
        page = cast(Page, self.page)
        rounds = 0
        ready = "none"
        try:
            for _ in range(60):
                await self.keepalive(0)
                rounds += 1
                need(self.violation is None, self.violation or "PAGE_CHANGED")
                need(not self.cancel.is_set(), "CANCELLED")
                if self._reused_entry is not None:
                    need(await self._entry_document() == self._reused_entry, "PAGE_CHANGED")
                try:
                    ready = await self.ready_control()
                except PWError:
                    ready = "none"  # A frame replaced while the page is still loading.
                if ready != "none":
                    if self._reused_entry is not None:
                        await self.sources(page, cast(CDPSession, self.cdp))
                        need(await self._entry_document() == self._reused_entry, "PAGE_CHANGED")
                    return
                await asyncio.sleep(0.25)
            if self._reused_entry is not None:
                raise Stop("CONTROL_MISSING")
        finally:
            if self._diagnostics is not None:
                self._diagnostics.mark("portal_ready_probe", ready, rounds=rounds)
            _logger.info(
                "d_form_portal control=ready result=%s rounds=%d frames=%d",
                ready,
                rounds,
                len(page.frames),
            )

    @staticmethod
    def log_field_counts(stage: str, counts: dict[str, int]) -> None:
        _logger.info(
            "d_form_portal control=%s category=%d position=%d description=%d",
            stage,
            *(counts[field] for field in FIELDS),
        )

    async def check_fields(self) -> None:
        page = cast(Page, self.page)
        await self.check_page_source(page, cast(CDPSession, self.cdp))
        counts = await self.field_counts(page, blockers=FORM_BLOCKERS)
        if any(count != 1 for count in counts.values()):
            self.log_field_counts("fields", counts)
            raise Stop(
                "CONTROL_AMBIGUOUS" if any(count > 1 for count in counts.values())
                else "CONTROL_MISSING"
            )

    async def prepare(self) -> None:
        self.phase = "PORTAL_PREP"
        for page in cast(BrowserContext, self.context).pages:
            self.watch(page)
        await self.measure(PortalStep.MAXIMIZE, self.maximize())
        await self.measure(PortalStep.WAIT_READY, self.wait_ready())
        await self.keepalive(20)
        await self.measure(PortalStep.CLOSE_INFORMATION, self.close_information())
        await self.keepalive(0)
        if not await self.measure(PortalStep.FIELDS, self.check_fields(), menu_if_missing=True):
            await self.measure(PortalStep.OPEN_MENU, self.open_menu())
            await self.keepalive(0)
            await self.measure(PortalStep.FIELDS, self.check_fields())
            self.publish_target(self.binding.target_id)
        self.summary["form_ready"] = True
