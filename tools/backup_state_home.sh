#!/usr/bin/env bash
# Back up the candidate's state home ($INTEGRAL_HOME) as a private repository.
#
# Usage: bash tools/backup_state_home.sh [DIR]
#
# DIR defaults to $INTEGRAL_HOME, else whatever `integral.state_home.candidate_root`
# resolves (one resolver, so the per-OS defaults cannot drift from this script).
# It initialises DIR as a repository if needed, commits what is there, and pushes
# when a remote named `origin` is configured. It only ever ADDS commits and never
# forces a push. With a remote, it first rebases onto what other machines pushed,
# so their files arrive in DIR; a conflict (two machines changed one file, logs
# included) aborts with exit 3 leaving DIR at its own last commit. It never touches any directory but DIR.
# Folders named `secrets` are never committed. If a commit that is not on the
# remote yet holds a file under one (made by an earlier version of this script),
# nothing is pushed and it exits 5, saying what to do.
#
# The remote must be PRIVATE — profiles hold a candidate's history. See
# docs/distribution.md §2. In an ephemeral cloud container this is necessary,
# not optional: state is lost when the container is reclaimed.
set -eu

# An inherited git environment can redirect every command below: GIT_DIR into some
# OTHER repository, GIT_CONFIG_PARAMETERS / GIT_CONFIG_COUNT into another push
# URL or a foreign hook. Git itself exports these to children, so they really
# arrive. The rule is closed, not a list: EVERY variable named GIT_* is dropped,
# and the author identity (the only one this script wants) is captured first.
author_name="${GIT_AUTHOR_NAME:-integral backup}"
author_email="${GIT_AUTHOR_EMAIL:-backup@localhost}"
for name in $(env | sed -n 's/^\(GIT_[A-Za-z0-9_]*\)=.*/\1/p'); do
  unset "$name"
done

dir="${1:-${INTEGRAL_HOME:-}}"
if [ -z "$dir" ]; then
  root="$(cd "$(dirname "$0")/.." && pwd)"
  dir="$(cd "$root" && uv run --quiet python -c \
    'from integral.state_home import candidate_root; print(candidate_root())')" || {
    echo "backup_state_home: cannot resolve the state home; pass DIR or set INTEGRAL_HOME" >&2
    exit 2
  }
fi

# `candidate_root()` expands a leading `~`; the shell does not inside a variable
# (`INTEGRAL_HOME='~/x'`), so do the same here and the two resolve one directory.
case "$dir" in
  "~") dir="${HOME:-}" ;;
  "~/"*) dir="${HOME:-}/${dir#\~/}" ;;
esac

if [ ! -d "$dir" ]; then
  echo "backup_state_home: $dir does not exist; nothing to back up" >&2
  exit 2
fi
dir="$(cd "$dir" && pwd -P)"

# Refuse a directory that sits inside somebody else's repository: initialising
# there would nest. This is a filesystem walk, not `git rev-parse`, because git's
# own discovery can be blinded (GIT_CEILING_DIRECTORIES, unsafe ownership) and a
# linked-worktree `.git` is a FILE. Any `.git` above DIR, of either kind, refuses.
p="$(dirname "$dir")"
while :; do
  if [ -e "$p/.git" ] || [ -L "$p/.git" ]; then
    echo "backup_state_home: $dir is inside the repository at $p; refusing" >&2
    exit 2
  fi
  [ "$p" = "/" ] && break
  p="$(dirname "$p")"
done
# `-d` follows a symlink, so the link test comes first: a `.git` that is a link
# (or a file) is somebody else's repository, never the state dir's own.
if [ -L "$dir/.git" ] || { [ -e "$dir/.git" ] && [ ! -d "$dir/.git" ]; }; then
  echo "backup_state_home: $dir/.git is not a real directory; refusing" >&2
  exit 2
fi

# A backup that "succeeds" holding no data is worse than none (#676 F3). A nested
# repository is committed as an empty gitlink, and a symlink pointing OUTSIDE the
# state home is committed as a link without its contents; both mean the candidate's
# files are not in the commit, so refuse. A link resolving inside DIR (step 11's
# `cv/generated/<slug>`) has its target in the commit already and is fine.
hollow="$(find "$dir" -path "$dir/.git" -prune -o -name .git -print -quit)"
if [ -n "$hollow" ]; then
  echo "backup_state_home: $hollow is a nested repository; its contents would not be in the backup; refusing" >&2
  exit 2
fi
for link in $(find "$dir" -path "$dir/.git" -prune -o -type l -print | tr ' ' '?'); do
  link="$(printf '%s' "$link" | tr '?' ' ')"
  if ! resolved="$(cd "$(dirname "$link")" && cd "$(readlink "$link")" 2>/dev/null && pwd -P)"; then
    resolved="$(readlink -f "$link" 2>/dev/null || true)"
  fi
  case "$resolved" in
    "$dir"/*) ;;
    *)
      echo "backup_state_home: symlink $link points outside $dir; its contents would not be in the backup; refusing" >&2
      exit 2
      ;;
  esac
done

# A tool checkout is never a state home, marker or not (the resolver refuses it too).
if [ -e "$dir/pyproject.toml" ]; then
  echo "backup_state_home: $dir has a pyproject.toml; it looks like a code checkout, not a state home; refusing" >&2
  exit 2
fi

# The marker says "this repository IS a candidate's state home", which is the one
# work tree `integral.state_home` accepts (docs/distribution.md §2). It is written
# only into a repository this script creates: marking a repository that already
# existed (a dotfiles repo, someone else's project) would turn it into an accepted
# store, and its own remote would then receive the candidate's data.
if [ ! -d "$dir/.git" ]; then
  git -C "$dir" init --quiet
  printf 'integral-job-search state home\n' >"$dir/.integral-store"
elif [ ! -e "$dir/.integral-store" ]; then
  echo "backup_state_home: $dir is a repository this script did not create; refusing to mark it as a state home (create .integral-store in it yourself if it is one)" >&2
  exit 2
fi

# One run at a time. A timer run and a manual run that overlap race on git's own
# locks and leave a stale .git/HEAD.lock behind. `mkdir` is atomic and portable
# (no flock on macOS). A second run waits (INTEGRAL_BACKUP_WAIT seconds, default
# 60), then exits 4 without
# touching anything. A lock older than 60 minutes was left by a killed run: taken
# over (a real run of a state home never takes that long; the lock is not refreshed).
lock="$dir/.git/integral-backup.lock"
waited=0
until mkdir "$lock" 2>/dev/null; do
  # Takeover is a rename, which is atomic: of two runs that both saw the same
  # stale lock, only one moves it, so the other cannot delete the winner's lock.
  if [ -n "$(find "$lock" -maxdepth 0 -mmin +60 2>/dev/null)" ] &&
    mv "$lock" "$lock.stale.$$" 2>/dev/null; then
    rmdir "$lock.stale.$$" 2>/dev/null || true
    continue
  fi
  if [ "$waited" -ge "${INTEGRAL_BACKUP_WAIT:-60}" ]; then
    echo "backup_state_home: another backup of $dir is still running; try again later" >&2
    exit 4
  fi
  sleep 2
  waited=$((waited + 2))
done
# Where local secrets/ files wait during a rebase, which checks out commits that
# may track them and then remove them.
aside="$dir/.git/integral-secrets-aside"
restore_secrets() {
  [ -d "$aside" ] || return 0
  (cd "$aside" && find . ! -type d -print0) | while IFS= read -r -d '' f; do
    f="${f#./}"
    to="$dir/$f"
    # What is at the destination is overwritten only when git put it there (a
    # tracked, unmodified file) or it is identical; otherwise it is kept, and the
    # set-aside copy goes next to it, still inside the secrets/ folder.
    if { [ -e "$to" ] || [ -L "$to" ]; } && ! cmp -s "$aside/$f" "$to" &&
      ! { git -C "$dir" --literal-pathspecs ls-files --error-unmatch -- "$f" >/dev/null 2>&1 &&
        git -C "$dir" --literal-pathspecs diff --quiet -- "$f" 2>/dev/null; }; then
      to="$to.older-$(date -u +%Y%m%dT%H%M%SZ).$$"
      echo "backup_state_home: note: kept $dir/$f as it is; the copy set aside earlier is at $to" >&2
    fi
    mkdir -p "$(dirname "$to")"
    mv -f "$aside/$f" "$to"
  done
  find "$aside" -depth -type d -exec rmdir {} \; 2>/dev/null || true
}
# Every file under a secrets/ folder, found on disk so no ignore rule hides one.
set_secrets_aside() {
  (cd "$dir" && find . -path ./.git -prune -o -path '*/secrets/*' ! -type d -print0) |
    while IFS= read -r -d '' f; do
      f="${f#./}"
      if [ -e "$aside/$f" ] || [ -L "$aside/$f" ]; then
        echo "backup_state_home: $aside/$f was never put back; move it by hand, then run again" >&2
        exit 1
      fi
      mkdir -p "$aside/$(dirname "$f")"
      mv "$dir/$f" "$aside/$f"
    done
}
trap 'restore_secrets || true; rmdir "$lock" 2>/dev/null || true' EXIT
# A run that was killed mid-rebase left them there.
restore_secrets

# The user's global ignore file must not decide what a candidate's backup holds.
git -C "$dir" -c core.excludesFile=/dev/null add -A
# `secrets/` folders (API keys) stay on this machine. This also drops from the
# index what an earlier version of this script committed; no file is deleted.
secrets_spec=':(glob)**/secrets/**'
if [ -n "$(git -C "$dir" ls-tree -r --name-only HEAD 2>/dev/null | grep -E '(^|/)secrets/' | head -n 1)" ]; then
  echo "backup_state_home: note: secrets/ files are no longer backed up, but earlier commits in $dir still hold them; replace any key stored there" >&2
fi
git -C "$dir" rm -r --cached --quiet --ignore-unmatch -- "$secrets_spec"
# Files the state dir's OWN ignore rules hide are the owner's choice and are only
# named; but a profiles/ holding files with none of them tracked is a backup of
# nothing, and that is refused.
ignored="$(git -C "$dir" -c core.excludesFile=/dev/null ls-files --others --ignored --exclude-standard | head -n 1)"
if [ -n "$ignored" ]; then
  echo "backup_state_home: note: $ignored (and maybe more) is ignored by a rule inside $dir and is not backed up" >&2
fi
if [ -d "$dir/profiles" ] && [ -n "$(cd "$dir" && find profiles -type f ! -path '*/secrets/*' -print -quit)" ] &&
  [ -z "$(git -C "$dir" ls-files -- profiles | head -n 1)" ]; then
  echo "backup_state_home: no file under $dir/profiles is in the backup; refusing" >&2
  exit 2
fi
if ! git -C "$dir" diff --cached --quiet; then
  git -C "$dir" \
    -c core.hooksPath=/dev/null \
    -c user.name="$author_name" \
    -c user.email="$author_email" \
    commit --quiet -m "backup $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "backup_state_home: committed in $dir"
else
  echo "backup_state_home: nothing new to commit in $dir"
fi

# Push to the URL named in the state repository's OWN config file, explicitly,
# so no other config layer's `remote.origin.*` can choose the destination.
cfg="$dir/.git/config"
target="$(git config --file "$cfg" --get remote.origin.pushurl 2>/dev/null ||
  git config --file "$cfg" --get remote.origin.url 2>/dev/null || true)"
if [ -n "$target" ]; then
  # Another machine or session may have pushed since this one last synced. Bring
  # its commits in (rebase: nothing committed is dropped), then push; a push that
  # loses the race is retried. A conflict is aborted, leaving DIR at its own last
  # commit, and exits 3. Logs are NOT union-merged: two machines appending to one
  # evidence log each mint the same next id, and a duplicate id lets a retraction
  # hit the wrong row (integral.profile.next_id), so that case must stop here.
  # Run it when no session is mid-write: a file written during the rebase can be
  # reset by the abort.
  branch="$(git -C "$dir" symbolic-ref --short HEAD)"
  attempt=0
  while :; do
    attempt=$((attempt + 1))
    # What the remote already has; stays empty when it has no such branch yet.
    base=""
    if git -C "$dir" -c core.hooksPath=/dev/null fetch --quiet "$target" "$branch" 2>/dev/null; then
      base="$(git -C "$dir" rev-parse FETCH_HEAD)"
      set_secrets_aside
      if ! git -C "$dir" -c core.hooksPath=/dev/null -c user.name="$author_name" \
        -c user.email="$author_email" rebase --quiet FETCH_HEAD >/dev/null 2>&1; then
        git -C "$dir" rebase --abort >/dev/null 2>&1 || true
        restore_secrets
        echo "backup_state_home: could not rebase $dir onto the remote (both sides changed one file); nothing was pushed, $dir is at its own last commit — resolve by hand" >&2
        exit 3
      fi
      restore_secrets
    elif ! heads="$(git -C "$dir" ls-remote "$target" "refs/heads/$branch" 2>/dev/null)" ||
      [ -n "$heads" ]; then
      # Without knowing what the remote has, nothing is pushed.
      if [ "$attempt" -ge 5 ]; then
        echo "backup_state_home: cannot read the remote; nothing was pushed, try again later" >&2
        exit 1
      fi
      sleep "$attempt"
      continue
    fi
    # A commit that adds or changes a secrets/ file would carry it to the remote,
    # even when a later commit removes it.
    unsent="$(git -C "$dir" log --format=%h -m --full-history --no-renames --diff-filter=AMT \
      "${base:+$base..}HEAD" -- "$secrets_spec")"
    if [ -n "$unsent" ]; then
      if [ -n "$base" ]; then
        fix="git -C $(printf '%q' "$dir") reset --soft $base"
      else
        fix="git -C $(printf '%q' "$dir") update-ref -d HEAD"
      fi
      echo "backup_state_home: nothing was pushed: commits in $dir that are not on the remote hold secrets/ files ($(echo "$unsent" | sort -u | tr '\n' ' ')). To replace them with one commit without those files, run: $fix  -- then run this script again. Your files are not changed by that." >&2
      exit 5
    fi
    if git -C "$dir" -c core.hooksPath=/dev/null push --quiet "$target" "HEAD:$branch"; then
      echo "backup_state_home: pushed $branch"
      break
    fi
    if [ "$attempt" -ge 5 ]; then
      echo "backup_state_home: push rejected $attempt times; try again later" >&2
      exit 1
    fi
    sleep "$attempt"
  done
else
  echo "backup_state_home: no 'origin' remote; add a PRIVATE one to keep this off-machine" >&2
fi
