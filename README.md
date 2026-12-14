# applyemall

A terminal UI (Textual) for netdev patch handling:

- lists the series waiting in [Suie](https://netdev.bots.linux.dev/suie.html), lowest score first;
- shows every Suie field of a series: patches, NIPA checks (with logs), acks and reviews, score
  breakdown, timing, the cover letter;
- **Changes Requested** (whole series or a single patch, the reply quotes it), **Awaiting Upstream**,
  **Not Applicable**: patchwork state changes for every patch of the series;
- **Add to apply queue**: b4 downloads the series (trailers, Link:, your Signed-off-by), it is
  stacked on the pending queue, pushed to a build host and checked there in the background
  (build, new warnings, checkpatch, verify_signedoff, verify_fixes);
- **Ready** series are applied (merge commit for cover letters, like pw-apply) and pushed;
  **Failed** ones can be answered with Changes Requested, with the failure quoted.

See [PLAN.md](PLAN.md) for the design.

## Setup

    python3 -m venv .venv
    .venv/bin/pip install -e '.[dev]'
    .venv/bin/applyemall --init-config ~/.applyemall.toml
    $EDITOR ~/.applyemall.toml
    .venv/bin/applyemall            # or: --dry-run, --config PATH

Requirements: Python 3.11+, git, b4, ssh access to the build host, and a patchwork API
token (`patchwork.token` or `token_cmd`). The example config starts in **dry-run**: patchwork
changes, mails and upstream pushes are only logged until you set `general.dry_run = false`.

The build host `remote_build.dir` must be a non-bare git checkout of the same kernel tree;
applyemall pushes test commits to `refs/heads/applyemall/<tree>/<series>` there and keeps
job files under `.applyemall/jobs/`. Jobs run detached and survive restarts of the TUI.

## Keys

Main screen: `enter` open, `/` filter, `r` refresh Suie, `L` actions log, `q` quit.
In *Ready*: `a` apply and push, `l` log. In *Failed*: `l` log, `c` Changes Requested
(failure quoted, entry dropped once sent), `t` retest, `d` drop. In *Testing*: `l` log.

Series view: `c` Changes Requested, `u` Awaiting Upstream, `n` Not Applicable,
`a` add to apply queue, `enter` on a patch opens it, `enter` on a check fetches its log.
Patch view: `c` Changes Requested replying to that patch.

Changes Requested opens `$EDITOR` (or `mail.editor`) on the reply. Unchanged drafts are not
sent; quoted text after your last comment is trimmed. The patchwork state is changed only
after the mail was sent.

## Files

- config: `~/.applyemall.toml`
- state (queue DB, actions log, drafts, job logs): `~/.local/state/applyemall/`
- cache (Suie page, mboxes, apply worktrees): `~/.cache/applyemall/`

`APPLYEMALL_HOME=DIR` moves all three under `DIR`.

## Tests

    TMPDIR=$PWD/tmp .venv/bin/pytest --basetemp=$PWD/tmp/pytest -m "not slow"
    TMPDIR=$PWD/tmp .venv/bin/pytest --basetemp=$PWD/tmp/pytest-slow -m slow   # real kernel build

Tests run with `APPLYEMALL_NO_EXTERNAL_WRITES=1`: any non-GET HTTP request, mail, or push / build
job outside the pytest temp dir raises. Integration tests need passwordless `ssh localhost`.
