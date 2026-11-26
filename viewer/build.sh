#!/bin/sh
# Build Horchestra's copy of the file viewer from this folder's source.
#
# Unlike upstream's scripts/fetch-or-build.sh, this never downloads the
# original author's prebuilt binary: that would replace Horchestra's changes.
# Without cargo, an existing build is kept; otherwise it asks for Rust.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
bin="$here/target/release/herdr-file-viewer"
cargo_bin="$(command -v cargo || true)"
[ -z "$cargo_bin" ] && [ -x /opt/homebrew/opt/rustup/bin/cargo ] && cargo_bin=/opt/homebrew/opt/rustup/bin/cargo
[ -z "$cargo_bin" ] && [ -x "$HOME/.cargo/bin/cargo" ] && cargo_bin="$HOME/.cargo/bin/cargo"
if [ -n "$cargo_bin" ]; then
  cd "$here"
  PATH="$(dirname "$cargo_bin"):$PATH" "$cargo_bin" build --release --quiet
  echo "file viewer: built from viewer/"
elif [ -x "$bin" ]; then
  echo "file viewer: cargo not found; keeping the existing build at viewer/target/release" >&2
else
  echo "file viewer: needs Rust 1.96+ to build (brew install rustup && rustup default stable)" >&2
  exit 1
fi
