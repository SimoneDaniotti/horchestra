# The file viewer in Horchestra

This folder is a copy of [herdr-file-viewer](https://github.com/smarzban/herdr-file-viewer)
by Saeed Marzban, MIT licensed (see `LICENSE`, which must stay with it).

- Copied from upstream commit `d17a068ee753daf5ba205bafd59c130b81b8c6c0`
  (v1.18.0) on 26 Nov 2026, without its `.git`, `.github` and `target`.
- Horchestra builds it with `viewer/build.sh` (Horchestra's manifest runs it
  on install). That script always builds from this source; upstream's
  `scripts/fetch-or-build.sh` downloads upstream's binary and is not used.
- Horchestra's manifest declares its panes (`file-viewer`, `root-picker`) and
  actions (`open-file-viewer`, `-tab`, `-at`, `-at-tab`); upstream's
  manifest is kept for reference only, as `upstream-plugin.toml`. Windows entries are
  left out.

## Changes made in Horchestra

Each change Horchestra makes to this copy is listed here, so a later merge
from upstream knows what to keep.

1. The plugin id it opens itself with is `horchestra`, not
   `herdr-file-viewer` (`src/root_picker.rs`, `scripts/open-file-viewer*.sh`, `tests/e2e_root_picker.rs`, `tests/launcher_content.rs`, `tests/open_direction.rs`).
2. `tests/ci_workflow.rs` and `tests/release_workflow.rs` are removed: they test upstream's GitHub CI and release files,
   which are not copied.
3. Upstream's `herdr-plugin.toml` is renamed `upstream-plugin.toml` (and in `tests/manifest.rs`, `tests/launcher_content.rs`,
   `tests/launcher_ps1.rs`): under its own name, Herdr's plugin index lists it as a second plugin of this repository.

3. `HERDR_FILE_VIEWER_HEADING` opens a Markdown file rendered, at a heading (`src/open_target.rs`, `src/app.rs`,
   `apply_open_heading` in `src/controller/mod.rs`).

4. Diffs wrap long lines by default, like rendered markdown; `w` unwraps them (`wraps_by_default`
   in `src/controller/mod.rs`, `docs/keys.md`).

## Taking a newer upstream version

    git clone https://github.com/smarzban/herdr-file-viewer /tmp/hfv
    git -C /tmp/hfv diff d17a068 HEAD > /tmp/hfv.patch
    git apply --directory=viewer --3way /tmp/hfv.patch

then resolve conflicts against the changes above, update the commit here, and
run `sh viewer/build.sh` and `cargo test` in this folder.
