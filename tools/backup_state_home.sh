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
# so their files arrive in DIR; *.jsonl logs merge by union, and a real conflict
# aborts with exit 3 leaving DIR as it was. It never touches any directory but DIR.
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

[ -d "$dir/.git" ] || git -C "$dir" init --quiet

# The marker says "this repository IS a candidate's state home", which is the one
# work tree `integral.state_home` accepts (docs/distribution.md §2). The union rule
# lets two machines that each appended to the same log merge without a conflict:
# every *.jsonl here is an append-only log, so both sides' lines are kept.
[ -e "$dir/.integral-store" ] || printf 'integral-job-search state home\n' >"$dir/.integral-store"
grep -qsx '\*\.jsonl merge=union' "$dir/.gitattributes" ||
  printf '*.jsonl merge=union\n' >>"$dir/.gitattributes"

# The user's global ignore file must not decide what a candidate's backup holds.
git -C "$dir" -c core.excludesFile=/dev/null add -A
# Files the state dir's OWN ignore rules hide are the owner's choice and are only
# named; but a profiles/ holding files with none of them tracked is a backup of
# nothing, and that is refused.
ignored="$(git -C "$dir" -c core.excludesFile=/dev/null ls-files --others --ignored --exclude-standard | head -n 1)"
if [ -n "$ignored" ]; then
  echo "backup_state_home: note: $ignored (and maybe more) is ignored by a rule inside $dir and is not backed up" >&2
fi
if [ -d "$dir/profiles" ] && [ -n "$(find "$dir/profiles" -type f -print -quit)" ] &&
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
  # its commits in (rebase: nothing local is dropped), then push; a push that loses
  # the race is retried. A real conflict (both sides changed the same lines of a
  # non-log file) is aborted, leaving DIR exactly as it was, and exits 3.
  branch="$(git -C "$dir" symbolic-ref --short HEAD)"
  attempt=0
  while :; do
    attempt=$((attempt + 1))
    if git -C "$dir" -c core.hooksPath=/dev/null fetch --quiet "$target" "$branch" 2>/dev/null; then
      if ! git -C "$dir" -c core.hooksPath=/dev/null -c user.name="$author_name" \
        -c user.email="$author_email" rebase --quiet FETCH_HEAD >/dev/null 2>&1; then
        git -C "$dir" rebase --abort >/dev/null 2>&1 || true
        echo "backup_state_home: the remote changed the same lines as $dir; nothing was pushed or lost — resolve by hand" >&2
        exit 3
      fi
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
