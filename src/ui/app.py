"""The Textual application and its action flows."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

import httpx
from textual import work
from textual.app import App, SuspendNotSupported
from textual.binding import Binding
from textual.screen import Screen

from .. import mail
from ..config import Config
from ..mail import Draft, MailError, build_reply, clean_after_edit
from ..models import Check, Series, fmt_hours
from ..queue.manager import B4PatchworkSource, QueueError, QueueManager
from ..queue.remote import RemoteRunner
from ..queue.store import Store
from ..sources.http import RequestLog, make_client
from ..sources.lore import Lore, parse_message
from ..sources.patchwork import Patchwork
from ..sources.suie import SuieClient, SuieSnapshot, filter_series
from .main_screen import MainScreen
from .modals import ApplyModal, ConfirmModal, MailPreviewModal, MessageModal
from .series_screen import SeriesScreen

TAG_RE = re.compile(r"<[^>]+>")


class ApplyEmAllApp(App):
    CSS_PATH = "styles.tcss"
    TITLE = "applyemall"
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh Suie"),
        Binding("L", "actions_log", "Actions log"),
    ]

    def __init__(self, cfg: Config, transport: httpx.AsyncBaseTransport | None = None,
                 start_queue: bool = True, source=None):
        super().__init__()
        self.cfg = cfg
        self.request_log = RequestLog()
        self.http = make_client(self.request_log, transport)
        self.store = Store(cfg.db_path)
        self.pw = Patchwork(cfg.patchwork, self.http, cfg.dry_run)
        self.lore = Lore(self.http)
        self.suie = SuieClient(cfg.suie, self.http, cfg.cache_dir)
        self.runner = RemoteRunner(cfg.remote_build, cfg.state_dir / "ssh")
        self.qm = QueueManager(cfg, self.store, self.runner,
                               source or B4PatchworkSource(cfg, self.pw),
                               on_change=self._queue_changed, log=self.log_line)
        self.snapshot: SuieSnapshot | None = None
        self.series_by_id: dict[int, Series] = {}
        self.filter_text = ""
        self.start_queue = start_queue
        self.lines: list[str] = []

    # -- lifecycle -----------------------------------------------------------------
    def get_default_screen(self) -> Screen:
        self.main = MainScreen()
        return self.main

    def on_mount(self) -> None:
        self.sub_title = "DRY-RUN" if self.cfg.dry_run else "LIVE"
        for w in self.cfg.warnings:
            self.notify(w, severity="warning", timeout=10)
        self.refresh_suie()
        if self.start_queue and self.cfg.remote_build.configured:
            self.run_worker(self.qm.run(), group="queue", exit_on_error=False)
        self.set_interval(max(60, self.cfg.suie.refresh_minutes * 60), self.refresh_suie)

    async def on_unmount(self) -> None:
        self.qm.stop()
        await self.http.aclose()
        self.store.close()

    def log_line(self, msg: str) -> None:
        self.lines.append(f"{time.strftime('%H:%M:%S')} {msg}")
        del self.lines[:-500]

    def _queue_changed(self) -> None:
        self.call_later(self._refresh_main)

    def _refresh_main(self) -> None:
        try:
            self.main.refresh_queue()
        except Exception:  # noqa: BLE001 - not mounted yet
            pass

    def pop_to_main(self) -> None:
        while len(self.screen_stack) > 1:
            self.pop_screen()

    # -- data ------------------------------------------------------------------
    @work(exclusive=True, group="suie")
    async def refresh_suie(self, force: bool = False) -> None:
        try:
            snap = await self.suie.fetch(force)
        except Exception as e:  # noqa: BLE001
            self.notify(f"Suie fetch failed: {e}", severity="error", timeout=10)
            return
        self.snapshot = snap
        self.series_by_id = {s.id: s for s in snap.series}
        self._refresh_main()

    def action_refresh(self) -> None:
        self.refresh_suie(force=True)

    def to_review(self) -> list[Series]:
        if not self.snapshot:
            return []
        exclude = {e.series_id for e in self.store.list()} | self.store.handled_ids()
        return filter_series(self.snapshot.series, self.cfg.suie, exclude, self.filter_text)

    def queue_status(self) -> str:
        if not self.cfg.remote_build.configured:
            return "apply queue disabled (no remote_build)"
        n = len(self.store.list())
        return f"queue: {n} entr{'y' if n == 1 else 'ies'}, build host {self.cfg.remote_build.dest}"

    def find_series(self, sid: int) -> Series | None:
        s = self.series_by_id.get(sid)
        if s is None:
            e = self.store.get(sid)
            s = e.series if e else None
        return s

    # -- navigation ------------------------------------------------------------
    def open_series(self, sid: int) -> None:
        s = self.find_series(sid)
        if s:
            self.push_screen(SeriesScreen(s, self.store.get(sid)))

    def open_entry(self, sid: int) -> None:
        e = self.store.get(sid)
        s = self.find_series(sid)
        if s and e:
            self.push_screen(SeriesScreen(s, e))

    def show_entry_log(self, sid: int) -> None:
        e = self.store.get(sid)
        if e:
            self.push_screen(MessageModal(f"Series {sid}: {e.title}", self.entry_log_text(e)))

    def entry_log_text(self, e, tail: int = 200) -> str:
        parts = [f"state: {e.state}  step: {e.step or '-'}",
                 f"base: {e.base_sha or '-'}\nhead: {e.head_sha or '-'}\nupstream: {e.upstream_sha or '-'}"]
        if e.note:
            parts.append(f"note: {e.note}")
        if e.error:
            parts.append(f"error:\n{e.error}")
        for r in e.results.get("results", []):
            parts.append(f"  {r.get('name')}: {r.get('status')} {r.get('detail', '')}")
        if e.job_id:
            d = self.cfg.logs_dir / e.job_id
            for f in sorted(d.glob("*.log")) if d.is_dir() else []:
                lines = f.read_text(errors="replace").splitlines()
                if not lines:
                    continue
                parts.append(f"===== {f.name} (last {min(tail, len(lines))} of {len(lines)} lines)")
                parts.append("\n".join(lines[-tail:]))
        return "\n".join(parts)

    def show_actions_log(self) -> None:
        rows = []
        for a in self.store.actions(300):
            ts = time.strftime("%m-%d %H:%M", time.localtime(a["ts"]))
            flag = ("ok " if a["ok"] else "ERR") + (" dry" if a["dry_run"] else "")
            rows.append(f"{ts} {flag} {a['series_id'] or '-'} {a['action']}: {a['detail']}")
        self.push_screen(MessageModal("Actions log (newest first)", "\n".join(rows) or "(empty)"))

    def action_actions_log(self) -> None:
        self.show_actions_log()

    @work(group="checklog")
    async def show_check_log(self, check: Check) -> None:
        if not check.target_url:
            self.push_screen(MessageModal(check.context, f"{check.state}: {check.description}\n(no log URL)"))
            return
        try:
            r = await self.http.get(check.target_url)
            text = r.text
            if "html" in r.headers.get("content-type", ""):
                text = TAG_RE.sub("", text)
        except Exception as e:  # noqa: BLE001
            text = f"cannot fetch {check.target_url}: {e}"
        lines = text.splitlines()
        self.push_screen(MessageModal(f"{check.context}: {check.state}",
                                      f"{check.target_url}\n{check.description}\n\n"
                                      + "\n".join(lines[-400:])))

    def error(self, title: str, text: str) -> None:
        self.push_screen(MessageModal(title, text))

    # -- patchwork state actions -----------------------------------------------------
    @work(group="action")
    async def do_set_state(self, series: Series, state: str, label: str) -> None:
        dry = "\n\n[DRY-RUN: patchwork is not changed]" if self.cfg.dry_run else ""
        ok = await self.push_screen_wait(ConfirmModal(
            f"Set all {len(series.patches)} patches of\n  {series.title}\nto '{state}' "
            f"in patchwork?{dry}", title=label))
        if not ok:
            return
        try:
            results = await self.pw.set_series_state(series.id, state)
        except Exception as e:  # noqa: BLE001
            self.store.log_action(series.id, f"state:{state}", str(e), ok=False, dry_run=self.cfg.dry_run)
            self.error("Patchwork update failed", str(e))
            return
        bad = [r for r in results if not r.ok]
        self.store.log_action(series.id, f"state:{state}",
                              "; ".join(r.message for r in results)[:2000],
                              ok=not bad, dry_run=self.cfg.dry_run)
        if bad:
            self.error("Some patches were not updated",
                       "\n".join(f"patch {r.patch_id}: {r.message}" for r in bad))
            return
        if not self.cfg.dry_run:
            self.store.mark_handled(series.id, state)
        self.notify(f"{label}: {series.title}" + (" (dry-run)" if self.cfg.dry_run else ""))
        self._refresh_main()
        self.pop_to_main()

    # -- Changes Requested ---------------------------------------------------------
    async def run_editor(self, path: Path) -> None:
        editor = (self.cfg.mail.editor or os.environ.get("VISUAL")
                  or os.environ.get("EDITOR") or "vim")
        argv = shlex.split(editor) + [str(path)]
        try:
            with self.suspend():
                subprocess.run(argv)
        except SuspendNotSupported:
            await asyncio.to_thread(subprocess.run, argv)

    async def _original_message(self, series: Series, patch_id: int | None):
        s = await self.pw.get_series(series.id)
        if patch_id is not None:
            target = next((p for p in s.get("patches", []) if p["id"] == patch_id), None)
            if target is None:
                raise MailError(f"patch {patch_id} is not in series {series.id}")
        else:
            target = s.get("cover_letter") or (s.get("patches") or [None])[0]
            if target is None:
                raise MailError("series has no messages")
        try:
            return await self.lore.get_message(target["msgid"])
        except Exception:  # noqa: BLE001 - fall back to the patchwork mbox
            return parse_message((await self.pw.get_text(target["mbox"])).encode())

    @work(group="action")
    async def do_changes_requested(self, series: Series, patch_id: int | None = None,
                                   preface: str = "", drop_entry: bool = False) -> None:
        cfg = self.cfg
        if not cfg.mail.from_:
            self.error("Changes requested", "Set mail.from in the config first.")
            return
        try:
            orig = await self._original_message(series, patch_id)
        except Exception as e:  # noqa: BLE001
            self.error("Cannot fetch the original message", str(e))
            return
        draft = build_reply(orig, cfg.mail.from_, cfg.mail.cc_always, cfg.mail.add_pw_bot_tag,
                            preface)
        cfg.drafts_dir.mkdir(parents=True, exist_ok=True)
        path = cfg.drafts_dir / f"{series.id}-{patch_id or 'series'}-{int(time.time())}.eml"
        path.write_text(draft.as_text())
        then = (f"After sending, all {len(series.patches)} patches of the series are set to "
                f"'changes-requested'.")
        while True:
            await self.run_editor(path)
            try:
                edited = Draft.parse(path.read_text())
            except MailError as e:
                if await self.push_screen_wait(ConfirmModal(f"{e}\n\nEdit again?")):
                    continue
                return
            body = clean_after_edit(edited.body, draft.body, cfg.mail.snip_quotes)
            if body is None:
                self.notify(f"Draft unchanged, nothing sent (kept at {path})", severity="warning")
                return
            edited.body = body
            choice = await self.push_screen_wait(MailPreviewModal(edited, cfg.dry_run, then))
            if choice == "edit":
                continue
            if choice != "send":
                self.notify(f"Cancelled; draft kept at {path}")
                return
            break
        try:
            report = await mail.send(edited, cfg.mail, cfg.dry_run)
        except Exception as e:  # noqa: BLE001
            self.store.log_action(series.id, "mail-cr", str(e), ok=False, dry_run=cfg.dry_run)
            self.error("Mail NOT sent",
                       f"{e}\n\nThe patchwork state was not changed. Draft kept at {path}")
            return
        self.store.log_action(series.id, "mail-cr", report, dry_run=cfg.dry_run)
        while True:
            try:
                results = await self.pw.set_series_state(series.id, "changes-requested")
                bad = [r for r in results if not r.ok]
                err = "\n".join(f"patch {r.patch_id}: {r.message}" for r in bad)
            except Exception as e:  # noqa: BLE001
                results, bad, err = [], [True], str(e)
            self.store.log_action(series.id, "state:changes-requested",
                                  err or "; ".join(r.message for r in results)[:2000],
                                  ok=not bad, dry_run=cfg.dry_run)
            if not bad:
                break
            if not await self.push_screen_wait(ConfirmModal(
                    f"The mail was sent, but patchwork was not fully updated:\n{err}\n\n"
                    "Retry the patchwork update (the mail is not sent again)?")):
                break
        if not cfg.dry_run:
            self.store.mark_handled(series.id, "changes-requested")
        if drop_entry and self.store.get(series.id):
            self.qm.drop(series.id)
        self.notify(f"Changes requested: {series.title}\n{report}")
        self._refresh_main()
        self.pop_to_main()

    def failure_preface(self, sid: int, tail: int = 20) -> str:
        e = self.store.get(sid)
        if e is None:
            return ""
        tree = self.cfg.trees.get(e.tree)
        where = f"{e.tree}/{tree.branch}" if tree else e.tree
        if not e.results.get("results"):
            err = "\n".join((e.error or "").strip().splitlines()[-tail:])
            return f"The series does not apply / build on top of {where}:\n\n{err}\n"
        out = [f"The series fails the pre-merge checks on top of {where}:", ""]
        logs = self.cfg.logs_dir / e.job_id
        for r in e.results.get("results", []):
            if r.get("status") != "fail":
                continue
            out.append(f"{r.get('name')}: {r.get('detail', '')}")
            name = {"build": "build.log", "warnings": "warn-head.log"}.get(
                r.get("name"), f"{r.get('name')}.log")
            f = logs / name
            if f.exists():
                lines = [ln for ln in f.read_text(errors="replace").splitlines() if ln.strip()]
                if r.get("name") == "warnings":
                    lines = [ln for ln in lines if re.search(r"(warning|error):", ln)]
                out.extend("  " + ln for ln in lines[-tail:])
            out.append("")
        return "\n".join(out)

    def changes_requested_for_failed(self, sid: int) -> None:
        s = self.find_series(sid)
        if s:
            self.do_changes_requested(s, preface=self.failure_preface(sid), drop_entry=True)

    # -- apply queue -------------------------------------------------------------
    @work(group="action")
    async def do_add_to_queue(self, series: Series) -> None:
        if not self.cfg.remote_build.configured:
            self.error("Apply queue", "remote_build host/dir are not configured.")
            return
        if (series.tree or "") not in self.cfg.trees:
            self.error("Apply queue", f"No [trees.{series.tree}] section in the config.")
            return
        warn = []
        if series.n_failed:
            warn.append("FAILED NIPA checks: " + ", ".join(series.checks_summary.get("failed") or []))
        if series.age_weekday_hours < self.cfg.git.min_age_hours:
            warn.append(f"posted {fmt_hours(series.age_weekday_hours)} ago (weekdays), under "
                        f"{self.cfg.git.min_age_hours}h: have reviewers had enough time?")
        if series.needs_ack:
            warn.append("Suie says the series still needs an ack")
        text = f"Add to the {series.tree} apply queue?\n  {series.title}"
        if warn:
            text += "\n\nWARNING:\n  " + "\n  ".join(warn)
        if not await self.push_screen_wait(ConfirmModal(text, title="Add to apply queue")):
            return
        try:
            self.qm.add(series)
        except QueueError as e:
            self.error("Apply queue", str(e))
            return
        self.notify(f"Queued: {series.title}")
        self._refresh_main()
        self.pop_to_main()

    @work(group="action")
    async def do_apply(self, sid: int) -> None:
        try:
            pv = await self.qm.preview(sid)
        except Exception as e:  # noqa: BLE001
            self.error("Apply", str(e))
            return
        lines = [pv.entry.title, "",
                 f"push to: {pv.push_target}  branch: {pv.branch}", "", "commits:"]
        lines += [f"  {sha[:12]} {subj}" for sha, subj in pv.commits]
        if not pv.base_is_upstream:
            lines += ["", "Tested on a base that is not the current upstream tip: "
                          "it will be cherry-picked onto upstream."]
        pending = [x for x in pv.earlier]
        if pending:
            lines += ["", "Earlier queue entries not applied yet:"]
            lines += [f"  [{x.state}] {x.series_id} {x.title}" for x in pending]
        can_upto = any(x.state == "ready" for x in pending)
        choice = await self.push_screen_wait(ApplyModal("\n".join(lines), can_upto, self.cfg.dry_run))
        if not choice:
            return
        try:
            msgs = await self.qm.apply(sid, upto=(choice == "upto"))
        except Exception as e:  # noqa: BLE001
            self.error("Apply failed", str(e))
            return
        self.notify("\n".join(msgs), timeout=10)
        self._refresh_main()

    @work(group="action")
    async def do_drop(self, sid: int) -> None:
        e = self.store.get(sid)
        if e and await self.push_screen_wait(ConfirmModal(
                f"Drop from the apply queue?\n  {e.title}\n(patchwork is not changed)")):
            self.qm.drop(sid)
