"""Series detail view: every Suie field, patches, checks, cover letter, actions."""

from __future__ import annotations

import json

from rich.markup import escape
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Collapsible, DataTable, Footer, Header, Static

from ..gitops import cover_body
from ..mail import message_body
from ..models import Check, Patch, Series, fmt_hours
from ..queue.store import QueueEntry
from ..sources.lore import parse_message


def _names(items: list[str]) -> str:
    return escape(", ".join(items)) if items else "-"


def patch_badge(p: Patch) -> str:
    parts = [f"✓{p.checks_passing}"]
    fail = [c for c in p.checks_failed if c.state == "fail"]
    warn = [c for c in p.checks_failed if c.state != "fail"]
    if fail:
        parts.append(f"✗{len(fail)}")
    if warn:
        parts.append(f"⚠{len(warn)}")
    if p.checks_missing:
        parts.append(f"?{len(p.checks_missing)}")
    return " ".join(parts)


def patch_acks(p: Patch) -> str:
    out = []
    for r in p.reviewers:
        tag = "" if r.source == "original" else " (c)"
        out.append(f"{r.name}{' Ⓜ' if r.internal else ''}{tag}")
    return ", ".join(out) or "-"


class SeriesScreen(Screen):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("c", "act('cr')", "Changes req."),
        Binding("u", "act('awaiting')", "Awaiting upstream"),
        Binding("n", "act('na')", "Not applicable"),
        Binding("a", "act('queue')", "Add to queue"),
    ]

    def __init__(self, series: Series, entry: QueueEntry | None = None):
        super().__init__()
        self.series, self.entry = series, entry
        self.check_rows: dict[str, Check] = {}

    # -- layout -----------------------------------------------------------------
    def compose(self) -> ComposeResult:
        s = self.series
        yield Header()
        yield Static(self._header_text(), id="series-header")
        with Horizontal():
            with Vertical(id="left"):
                with Vertical(id="patches-box", classes="box") as b:
                    b.border_title = f"Patches ({len(s.patches)})  [enter: view patch]"
                    yield DataTable(id="patches", cursor_type="row", zebra_stripes=True)
                with Vertical(id="checks-box", classes="box") as b:
                    b.border_title = "Failed / warning / missing checks  [enter: fetch log]"
                    yield DataTable(id="checks", cursor_type="row", zebra_stripes=True)
            with VerticalScroll(id="right"):
                if self.entry:
                    yield Static(self._queue_text(), id="queue-block")
                yield Static(self._status_text(), id="status-block")
                yield Static(self._timing_text(), id="timing-block")
                yield Static(self._score_text(), id="score-block")
                yield Static(self._people_text(), id="people-block")
                yield Static("", id="patch-detail")
                with Collapsible(title="Cover letter", collapsed=False):
                    yield Static("loading…", id="cover")
                with Collapsible(title="Other Suie fields", collapsed=True):
                    yield Static(self._other_text(), id="other")
        with Horizontal(id="actions"):
            yield Button("Changes requested [c]", id="cr", variant="warning")
            yield Button("Awaiting upstream [u]", id="awaiting")
            yield Button("Not applicable [n]", id="na")
            yield Button("Add to apply queue [a]", id="queue", variant="success")
        yield Footer()

    def on_mount(self) -> None:
        s = self.series
        pt = self.query_one("#patches", DataTable)
        pt.add_columns("#", "Name", "Author", "Delegate", "Score", "Checks", "Acks / reviews")
        n = len(s.patches)
        for i, p in enumerate(s.patches, 1):
            pt.add_row(f"{i}/{n}", p.name, p.author or "-", p.delegate or "-", f"{p.score:.0f}",
                       patch_badge(p), patch_acks(p), key=str(p.id))
        ct = self.query_one("#checks", DataTable)
        ct.add_columns("Patch", "Check", "State", "Description")
        for i, p in enumerate(s.patches, 1):
            for j, c in enumerate(p.checks_failed + p.checks_missing):
                key = f"{p.id}:{j}"
                self.check_rows[key] = c
                ct.add_row(f"{i}/{n}", c.context, c.state or "-", c.description[:120], key=key)
        if not self.check_rows:
            ct.add_row("-", "no failed, warning or missing checks", "", "", key="none")
        pt.focus()
        self.load_cover()

    # -- texts ------------------------------------------------------------------
    def _header_text(self) -> str:
        s = self.series
        company = f" ({escape(s.author_company)})" if s.author_company else ""
        prev = ", ".join(f"v{p.get('version')}: {p.get('lore_url')}" for p in s.prev_versions) or "-"
        return (f"[b]{escape(s.title)}[/b]\n"
                f"Series {s.id}  v{s.version or 1}  tree [b]{escape(s.tree or '-')}[/b]  "
                f"by {escape(s.author or '-')}{company}  posted {escape(s.date)}\n"
                f"lore: {escape(s.lore_url)}   patchwork: {escape(s.patchwork_url)}\n"
                f"previous versions: {escape(prev)}")

    def _queue_text(self) -> str:
        e = self.entry
        return (f"[b]Apply queue[/b]: {e.state} {escape(e.step or '')}\n"
                f"base {e.base_sha[:12] or '-'} head {e.head_sha[:12] or '-'}\n"
                f"{escape(e.note or '')}\n[red]{escape(e.error.strip()[:500])}[/red]")

    def _status_text(self) -> str:
        s = self.series
        return (f"[b]Status[/b]\nstate: {escape(s.state or '-')}   delegates: {_names(s.delegates)}\n"
                f"needs ack: {'YES' if s.needs_ack else 'no'}   "
                f"inactive: {'yes' if s.is_inactive else 'no'}\n"
                f"checks: passing {s.n_passing}, failed {_names(s.checks_summary.get('failed') or [])}, "
                f"warning {_names(s.checks_summary.get('warning') or [])}, "
                f"pending {_names(s.checks_summary.get('pending') or [])}, "
                f"missing {_names(s.checks_summary.get('missing') or [])}")

    def _timing_text(self) -> str:
        s = self.series
        return (f"[b]Timing[/b]\nage {fmt_hours(s.age_total_hours)} "
                f"(weekdays {fmt_hours(s.age_weekday_hours)}, weekend {fmt_hours(s.age_weekend_hours)})"
                f"   idle {fmt_hours(s.idle_hours)}\n"
                f"score reaches zero at {escape(s.machine_score_zero_at or '-')}")

    def _score_text(self) -> str:
        s = self.series
        lines = [f"[b]Score[/b] {s.score:.1f}"]
        for sl in s.score_lines:
            emoji = f"{sl.emoji} " if sl.emoji else ""
            lines.append(f"  {sl.adjustment:+g}  {emoji}{escape(sl.comment)}")
        return "\n".join(lines)

    def _people_text(self) -> str:
        s = self.series
        return (f"[b]People[/b]\nfull review, in posting: {_names(s.reviewers_full_original)}\n"
                f"full review, in comments: {_names(s.reviewers_full_comment)}\n"
                f"partial review: {_names(s.reviewers_partial)}\n"
                f"commenters: {_names(s.commenters)}")

    def _other_text(self) -> str:
        other = self.series.other_fields()
        if not other:
            return "(none: every Suie field is shown above)"
        return escape("\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in other.items()))

    def _patch_detail(self, p: Patch) -> str:
        lines = [f"[b]Patch[/b] {escape(p.name)}",
                 f"maintainers: {_names(p.maintainers)}",
                 f"commenters: {_names(p.commenters)}",
                 f"score {p.score:.1f}"]
        for sl in p.score_lines:
            emoji = f"{sl.emoji} " if sl.emoji else ""
            lines.append(f"  {sl.adjustment:+g}  {emoji}{escape(sl.comment)}")
        return "\n".join(lines)

    # -- events -----------------------------------------------------------------
    @work(group="cover")
    async def load_cover(self) -> None:
        cover = self.query_one("#cover", Static)
        try:
            s = await self.app.pw.get_series(self.series.id)
            c = s.get("cover_letter")
            if not c:
                cover.update("(no cover letter)")
                return
            msg = parse_message((await self.app.pw.get_text(c["mbox"])).encode())
            cover.update(escape(cover_body(message_body(msg))))
        except Exception as e:  # noqa: BLE001
            cover.update(f"[red]cannot load the cover letter: {escape(str(e))}[/red]")

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "patches" or event.row_key is None:
            return
        pid = int(event.row_key.value)
        p = next((p for p in self.series.patches if p.id == pid), None)
        if p:
            self.query_one("#patch-detail", Static).update(self._patch_detail(p))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id == "patches":
            pid = int(event.row_key.value)
            p = next((p for p in self.series.patches if p.id == pid), None)
            if p:
                from .patch_screen import PatchScreen
                self.app.push_screen(PatchScreen(self.series, p))
        elif event.data_table.id == "checks":
            c = self.check_rows.get(event.row_key.value)
            if c:
                self.app.show_check_log(c)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.action_act(event.button.id)

    def action_act(self, what: str) -> None:
        app, s = self.app, self.series
        if what == "cr":
            app.do_changes_requested(s)
        elif what == "awaiting":
            app.do_set_state(s, "awaiting-upstream", "Awaiting upstream")
        elif what == "na":
            app.do_set_state(s, "not-applicable", "Not applicable")
        elif what == "queue":
            app.do_add_to_queue(s)
