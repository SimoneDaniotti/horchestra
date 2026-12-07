"""Git worktrees: one branch and checkout per member, merged by the orchestrator.

A member hired with `--worktree` works in `<project>/.worktrees/<role>` on
branch `horchestra/<role>`, started from the team's integration branch
(`integration_branch` in team.toml, else the branch the project is on). It
commits there and merges the integration branch into its own before
reporting done; the orchestrator reviews the branch and runs `merge`, which
merges it into the integration branch with a merge commit.

`.worktrees/` and Horchestra's generated agent files go into the repo's
`info/exclude` (shared by every worktree), so members never commit them and
the project's tracked files stay untouched.
"""

import os
import re
import subprocess

DIR = ".worktrees"
BRANCH_PREFIX = "horchestra/"
EXCLUDES = ("/.worktrees/", "/.claude/agents/horchestra-*.md", "/.agents/agents/horchestra-*/",
            "/.orchestra/*.lock", "/.orchestra/cycles/.lock", "/.orchestra/retros/.lock",
            "/.orchestra/explore/.lock", "/.orchestra/**/*.tmp")


class WorktreeError(Exception):
    pass


def git(root, *args, check=True):
    result = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True)
    if check and result.returncode != 0:
        raise WorktreeError((result.stderr or result.stdout).strip() or f"git {' '.join(args)} failed")
    return result


def slug(role):
    return re.sub(r"[^a-z0-9-]+", "-", role.lower()).strip("-") or "member"


def branch_for(role):
    return BRANCH_PREFIX + slug(role)


def rel_path(role):
    return os.path.join(DIR, slug(role))


def path_for(root, role):
    return os.path.join(root, rel_path(role))


def is_repo(root):
    return git(root, "rev-parse", "--git-dir", check=False).returncode == 0


def current_branch(root):
    out = git(root, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    return out.stdout.strip() or None


def branch_exists(root, branch):
    return git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0


def exclude(root):
    """Keep worktrees, generated agent files and lock files out of every checkout's `git status`."""
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    path = os.path.join(common, "info", "exclude")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path) as fh:
            have = fh.read()
    except OSError:
        have = ""
    missing = [p for p in EXCLUDES if p not in have.splitlines()]
    if missing:
        with open(path, "a") as fh:
            fh.write(("" if not have or have.endswith("\n") else "\n")
                     + "# added by horchestra (generated files)\n" + "\n".join(missing) + "\n")


def ensure(root, role, base):
    """Create the member's worktree (or reuse it); returns its path."""
    if not is_repo(root):
        raise WorktreeError(f"{root} is not a git repository; worktrees need one")
    path = path_for(root, role)
    if os.path.exists(os.path.join(path, ".git")):
        return path
    exclude(root)
    branch = branch_for(role)
    if branch_exists(root, branch):
        git(root, "worktree", "add", path, branch)
    else:
        if not branch_exists(root, base):
            raise WorktreeError(f"integration branch {base!r} does not exist")
        git(root, "worktree", "add", "-b", branch, path, base)
    return path


OWN_RECORDS = (".orchestra/", "docs/cycles/", "team.toml")  # what Horchestra writes in the project checkout


def dirty(path):
    """Uncommitted changes in a checkout (untracked files included)."""
    return [l for l in git(path, "status", "--porcelain").stdout.splitlines() if l.strip()]


def ahead(root, role, into):
    """Commits on the member's branch that are not on `into`."""
    out = git(root, "log", "--oneline", f"{into}..{branch_for(role)}", check=False)
    return [l for l in out.stdout.splitlines() if l.strip()] if out.returncode == 0 else []


def merge(root, role, into, message):
    """Merge the member's branch into `into` (checked out in `root`); returns the merged commits."""
    if current_branch(root) != into:
        raise WorktreeError(f"the project checkout is on {current_branch(root) or 'a detached HEAD'}, "
                            f"not {into}: run `git switch {into}` there first")
    # Horchestra rewrites its own records at every done and assign; git still
    # refuses the merge itself when the member's branch changes one of them.
    tracked = [l for l in git(root, "status", "--porcelain", "--untracked-files=no").stdout.splitlines()
               if l.strip() and not l[3:].strip('"').startswith(OWN_RECORDS)]
    if tracked:
        raise WorktreeError(f"the project checkout has uncommitted changes; commit or stash them first "
                            f"({len(tracked)} file{'s' * (len(tracked) != 1)})")
    path = path_for(root, role)
    if os.path.isdir(path) and dirty(path):
        raise WorktreeError(f"{role} has uncommitted changes in {rel_path(role)}; ask it to commit first")
    commits = ahead(root, role, into)
    if not commits:
        return []
    result = git(root, "merge", "--no-ff", "-m", message, branch_for(role), check=False)
    if result.returncode != 0:
        conflicted = git(root, "diff", "--name-only", "--diff-filter=U", check=False).stdout.split()
        git(root, "merge", "--abort", check=False)
        if conflicted:
            raise WorktreeError(f"merging {branch_for(role)} into {into} conflicts ({', '.join(conflicted)}); "
                                f"ask {role} to run `git merge {into}` in its worktree, resolve, commit, "
                                "and report done again")
        raise WorktreeError(f"git merge failed: {(result.stderr or result.stdout).strip()}")
    return commits


def remove(root, role, into=None):
    """Remove a member's worktree and branch when nothing would be lost; returns a note."""
    path = path_for(root, role)
    branch = branch_for(role)
    notes = []
    if os.path.isdir(path):
        if dirty(path):
            return f"kept {rel_path(role)}: it has uncommitted changes"
        git(root, "worktree", "remove", path)
        notes.append(f"removed {rel_path(role)}")
    if branch_exists(root, branch):
        if into and ahead(root, role, into):
            notes.append(f"kept branch {branch}: it has commits not merged into {into}")
        elif git(root, "branch", "-d", branch, check=False).returncode == 0:
            notes.append(f"deleted branch {branch}")
        else:
            notes.append(f"kept branch {branch}: not fully merged")
    return "; ".join(notes)


def owner_root(path):
    """The project root when `path` is inside one of its member worktrees, else None."""
    parts = os.path.abspath(path).split(os.sep)
    if DIR in parts:
        i = len(parts) - 1 - parts[::-1].index(DIR)
        return os.sep.join(parts[:i]) or os.sep
    return None
