"""Main screen: To review / Testing / Ready / Failed."""

from __future__ import annotations

import time

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Input, Static

from ..models import fmt_hours
from ..queue.store import QueueEntry

QUEUE_TABLES = {
    "testing": ("queued", "preparing", "building", "stale", "applying"),
    "ready": ("ready",),
    "failed": ("failed",),
}


def selected_key(table: DataTable) -> int | None:
    if table.row_count == 0:
        return None
    try:
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
    except Exception:  # noqa: BLE001
        return None
    return int(key.value) if key and key.value is not None else None


def refill(table: DataTable, rows: list[tuple[str, tuple]]) -> None:
    """Replace all rows, keeping the cursor on the same key when possible."""
    keep = selected_key(table)
    row = table.cursor_row
    table.clear()
    for key, cells in rows:
        table.add_row(*cells, key=key)
    if not rows:
        return
    keys = [k for k, _ in rows]
    if keep is not None and str(keep) in keys:
        table.move_cursor(row=keys.index(str(keep)))
    else:
        table.move_cursor(row=min(row, len(rows) - 1))


class MainScreen(Screen):
    BINDINGS = [
        Binding("/", "filter", "Filter"),
        Binding("a", "apply", "Apply+push"),
        Binding("l", "log", "Log"),
        Binding("c", "changes_requested", "Changes req."),
        Binding("t", "retest", "Retest"),
        Binding("d", "drop", "Drop"),
        Binding("escape", "clear_filter", "Clear filter", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical(id="review-box", classes="box"):
            yield DataTable(id="review", cursor_type="row", zebra_stripes=True)
        with Horizontal(id="queue-row"):
            for tid in QUEUE_TABLES:
                with Vertical(id=f"{tid}-box", classes="box"):
                    yield DataTable(id=tid, cursor_type="row", zebra_stripes=True)
        yield Input(placeholder="filter: id, title, author, tree", id="filter")
        yield Static(id="statusbar")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#review", DataTable).add_columns(
            "ID", "Tree", "Title", "Author", "v", "Age", "Idle", "Score", "Checks", "Rev")
        self.query_one("#testing", DataTable).add_columns("ID", "Tree", "Title", "State", "Step", "For")
        self.query_one("#ready", DataTable).add_columns("ID", "Tree", "Title", "Commits", "Note")
        self.query_one("#failed", DataTable).add_columns("ID", "Tree", "Title", "Reason")
        self.refresh_all()
        self.query_one("#review", DataTable).focus()

    # -- refresh ----------------------------------------------------------------
    def refresh_all(self) -> None:
        self.refresh_review()
        self.refresh_queue()

    def refresh_review(self) -> None:
        app = self.app
        series = app.to_review()
        rows = []
        for s in series:
            flag = " ⚑" if s.needs_ack else ""
            rows.append((str(s.id), (
                str(s.id), s.tree or "-", s.title + flag, s.author or "-", str(s.version or 1),
                fmt_hours(s.age_weekday_hours), fmt_hours(s.idle_hours), f"{s.score:.0f}",
                s.checks_badge(), str(s.n_reviews))))
        refill(self.query_one("#review", DataTable), rows)
        snap = app.snapshot
        flt = f"  filter: '{app.filter_text}'" if app.filter_text else ""
        self.query_one("#review-box").border_title = f"To review ({len(rows)}){flt}"
        gen = snap.generated_at[:19].replace("T", " ") if snap and snap.generated_at else "never"
        self.query_one("#statusbar", Static).update(
            f"Suie generated {gen} UTC | {'DRY-RUN' if app.cfg.dry_run else 'LIVE'} | "
            f"{app.queue_status()}")

    def _queue_row(self, tid: str, e: QueueEntry) -> tuple:
        title = e.title
        if tid == "testing":
            age = fmt_hours((time.time() - e.updated) / 3600) if e.state == "building" else ""
            return (str(e.series_id), e.tree, title, e.state, e.step or "", age)
        if tid == "ready":
            n = len(e.series.patches) if e.series else "?"
            return (str(e.series_id), e.tree, title, str(n), e.note[:60])
        reason = (e.error or "").strip().split("\n", 1)[0]
        return (str(e.series_id), e.tree, title, reason[:80])

    def refresh_queue(self) -> None:
        store = self.app.store
        for tid, states in QUEUE_TABLES.items():
            entries = store.list(states=states)
            rows = [(str(e.series_id), self._queue_row(tid, e)) for e in entries]
            refill(self.query_one(f"#{tid}", DataTable), rows)
            label = {"testing": "Testing", "ready": "Ready to apply", "failed": "Failed"}[tid]
            self.query_one(f"#{tid}-box").border_title = f"{label} ({len(rows)})"
        self.refresh_review()

    # -- events -----------------------------------------------------------------
    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        sid = int(event.row_key.value)
        if event.data_table.id == "review":
            self.app.open_series(sid)
        else:
            self.app.open_entry(sid)

    def _focused(self) -> tuple[str | None, int | None]:
        w = self.focused
        if isinstance(w, DataTable):
            return w.id, selected_key(w)
        return None, None

    def action_filter(self) -> None:
        inp = self.query_one("#filter", Input)
        inp.add_class("visible")
        inp.value = self.app.filter_text
        inp.focus()

    def action_clear_filter(self) -> None:
        inp = self.query_one("#filter", Input)
        inp.remove_class("visible")
        if self.app.filter_text:
            self.app.filter_text = ""
            self.refresh_review()
        self.query_one("#review", DataTable).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        self.app.filter_text = event.value
        self.refresh_review()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.input.remove_class("visible")
        self.query_one("#review", DataTable).focus()

    def action_apply(self) -> None:
        tid, sid = self._focused()
        if tid != "ready" or sid is None:
            self.notify("Select a series in 'Ready to apply' first", severity="warning")
            return
        self.app.do_apply(sid)

    def action_log(self) -> None:
        tid, sid = self._focused()
        if tid in QUEUE_TABLES and sid is not None:
            self.app.show_entry_log(sid)
        elif tid == "review":
            self.app.show_actions_log()

    def action_changes_requested(self) -> None:
        tid, sid = self._focused()
        if sid is None:
            return
        if tid == "failed":
            self.app.changes_requested_for_failed(sid)
        elif tid == "review":
            s = self.app.find_series(sid)
            if s:
                self.app.do_changes_requested(s)

    def action_retest(self) -> None:
        tid, sid = self._focused()
        if tid in ("failed", "ready") and sid is not None:
            self.app.qm.retest(sid)

    def action_drop(self) -> None:
        tid, sid = self._focused()
        if tid in QUEUE_TABLES and sid is not None:
            self.app.do_drop(sid)
