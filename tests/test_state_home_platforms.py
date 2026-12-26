"""T193 — `candidate_root()` has per-OS defaults, and `$INTEGRAL_HOME` has a backup.

Platforms are simulated by patching `sys.platform` and the environment the OS
data dir is read from; nothing here depends on the host OS. The backup script is
only ever pointed at directories under `tmp_path`, with `HOME` also redirected
there, so a bug in it cannot reach a real home directory.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import platformdirs.windows
import pytest

from integral import state_home
from integral.state_home import APP_DIR, HOME_ENV, XDG_ENV, StateHomeRefused, candidate_root

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "backup_state_home.sh"
PLATFORMS = ("linux", "darwin", "win32")


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """No state-home variables set; HOME and LOCALAPPDATA point into tmp_path."""
    for var in (HOME_ENV, XDG_ENV, "INTEGRAL_DEV"):
        monkeypatch.delenv(var, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    # platformdirs picks its Windows folder resolver at import time (ctypes), which a
    # patched `sys.platform` on a non-Windows host cannot run. Its own env-var
    # fallback reads the same %LOCALAPPDATA% a real Windows host reports. Patch the
    # public `get_win_folder` the Windows class calls: the private resolver it
    # dispatches to was renamed in platformdirs 4.14.
    monkeypatch.setattr(
        platformdirs.windows,
        "get_win_folder",
        platformdirs.windows.get_win_folder_from_env_vars,
    )
    return home


def test_candidate_root_windows_default_uses_platformdirs(
    monkeypatch: pytest.MonkeyPatch, clean_env: Path, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    root = candidate_root()
    assert root == tmp_path / "localappdata" / APP_DIR
    assert root != clean_env / f".{APP_DIR}"


def test_candidate_root_macos_default_uses_platformdirs(
    monkeypatch: pytest.MonkeyPatch, clean_env: Path
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    root = candidate_root()
    assert root == clean_env / "Library" / "Application Support" / APP_DIR
    assert root != clean_env / f".{APP_DIR}"


def test_candidate_root_linux_default_unchanged(
    monkeypatch: pytest.MonkeyPatch, clean_env: Path, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert candidate_root() == clean_env / f".{APP_DIR}"
    xdg = tmp_path / "xdg"
    monkeypatch.setenv(XDG_ENV, str(xdg))
    assert candidate_root() == xdg / APP_DIR


@pytest.mark.parametrize("platform", PLATFORMS)
def test_candidate_root_integral_home_still_wins(
    monkeypatch: pytest.MonkeyPatch, clean_env: Path, tmp_path: Path, platform: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv(XDG_ENV, str(tmp_path / "xdg"))
    chosen = tmp_path / "chosen"
    monkeypatch.setenv(HOME_ENV, str(chosen))
    assert candidate_root() == chosen.resolve()


@pytest.mark.parametrize("platform", ("darwin", "win32"))
def test_xdg_data_home_still_outranks_the_os_default(
    monkeypatch: pytest.MonkeyPatch, clean_env: Path, tmp_path: Path, platform: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    xdg = tmp_path / "xdg"
    monkeypatch.setenv(XDG_ENV, str(xdg))
    assert candidate_root() == xdg / APP_DIR


@pytest.mark.parametrize("platform", ("darwin", "win32"))
def test_os_default_inside_a_work_tree_is_still_refused(
    monkeypatch: pytest.MonkeyPatch, clean_env: Path, platform: str
) -> None:
    """The containment rule applies to the new defaults too, not only the old one."""
    subprocess.run(["git", "init", "--quiet", str(clean_env)], check=True)
    monkeypatch.setenv("LOCALAPPDATA", str(clean_env / "AppData"))
    monkeypatch.setattr(sys, "platform", platform)
    with pytest.raises(StateHomeRefused):
        candidate_root()


def _backup(
    target: Path, home: Path, *args: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        HOME_ENV: str(target),
        **(extra_env or {}),
    }
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _git(target: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(target), *args], capture_output=True, check=True)
    return done.stdout.decode()


def test_backup_script_exists_and_is_executable() -> None:
    assert SCRIPT.is_file()
    assert os.access(SCRIPT, os.X_OK)


def test_backup_commits_profiles_without_altering_them(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    profile = state / "profiles" / "alice" / "cv.json"
    profile.parent.mkdir(parents=True)
    payload = b'{"name": "Alice"}\r\n  trailing   \n'
    profile.write_bytes(payload)

    done = _backup(state, home)
    assert done.returncode == 0, done.stderr

    assert (state / ".git").is_dir()
    assert profile.read_bytes() == payload
    assert "profiles/alice/cv.json" in _git(state, "ls-files")
    committed = subprocess.run(
        ["git", "-C", str(state), "show", "HEAD:profiles/alice/cv.json"],
        capture_output=True,
        check=True,
    ).stdout
    assert committed == payload
    assert not (home / ".git").exists()


def test_backup_is_idempotent_and_picks_up_changes(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    (state / "a.txt").write_text("one")
    assert _backup(state, home).returncode == 0
    assert _backup(state, home).returncode == 0
    assert _git(state, "rev-list", "--count", "HEAD").strip() == "1"
    (state / "a.txt").write_text("two")
    assert _backup(state, home).returncode == 0
    assert _git(state, "rev-list", "--count", "HEAD").strip() == "2"


def test_backup_refuses_a_directory_inside_another_repository(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    outer = tmp_path / "outer"
    inner = outer / "state"
    inner.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", str(outer)], check=True)
    (inner / "x.txt").write_text("x")

    done = _backup(inner, home)
    assert done.returncode != 0
    assert not (inner / ".git").exists()
    assert _git(outer, "status", "--porcelain").strip().startswith("?? state/")


def test_backup_refuses_a_missing_directory(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    missing = tmp_path / "nope"
    done = _backup(missing, home)
    assert done.returncode == 2
    assert "does not exist" in done.stderr
    assert not missing.exists()


def _commit_count(repo: Path) -> int:
    return int(_git(repo, "rev-list", "--all", "--count").strip())


def _repo_with_origin(base: Path, name: str) -> tuple[Path, Path]:
    """A work repository with one commit pushed to a bare origin; returns both."""
    origin = base / f"{name}-origin.git"
    subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", str(origin)], check=True)
    work = base / name
    work.mkdir()
    subprocess.run(["git", "-C", str(work), "init", "--quiet", "-b", "main"], check=True)
    (work / "seed.txt").write_text("seed")
    (work / state_home.STORE_MARKER).write_text("")
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(work), *ident, "commit", "-q", "-m", "seed"], check=True)
    subprocess.run(["git", "-C", str(work), "remote", "add", "origin", str(origin)], check=True)
    subprocess.run(["git", "-C", str(work), "push", "-q", "origin", "main"], check=True)
    return work, origin


def test_backup_ignores_an_inherited_git_dir(tmp_path: Path) -> None:
    """GIT_DIR (set inside hooks) must not redirect the commit into another repo."""
    home = tmp_path / "home"
    home.mkdir()
    other, other_origin = _repo_with_origin(tmp_path, "other")
    before = (_commit_count(other), _commit_count(other_origin))
    state = tmp_path / "state A"
    (state / "data").mkdir(parents=True)
    (state / "data" / "cv.json").write_text("{}")

    done = _backup(state, home, extra_env={"GIT_DIR": str(other / ".git")})
    assert done.returncode == 0, done.stderr

    assert (state / ".git").is_dir()
    assert (_commit_count(other), _commit_count(other_origin)) == before
    assert "data/cv.json" in _git(state, "ls-files")


def test_backup_refuses_a_git_file_above_the_directory(tmp_path: Path) -> None:
    """A linked-worktree `.git` is a file; it still marks an enclosing repository."""
    home = tmp_path / "home"
    home.mkdir()
    outer = tmp_path / "outer"
    inner = outer / "deep" / "state"
    inner.mkdir(parents=True)
    (outer / ".git").write_text("gitdir: /nonexistent\n")
    (inner / "x.txt").write_text("x")

    done = _backup(inner, home)
    assert done.returncode == 2
    assert "inside the repository" in done.stderr
    assert not (inner / ".git").exists()


def test_backup_refuses_when_git_discovery_is_blinded(tmp_path: Path) -> None:
    """GIT_CEILING_DIRECTORIES hides the outer repository from git, not from us."""
    home = tmp_path / "home"
    home.mkdir()
    outer = tmp_path / "outer"
    inner = outer / "state"
    inner.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", str(outer)], check=True)
    (inner / "x.txt").write_text("x")

    done = _backup(inner, home, extra_env={"GIT_CEILING_DIRECTORIES": str(tmp_path)})
    assert done.returncode == 2
    assert not (inner / ".git").exists()


def test_backup_brings_in_a_rival_push_and_never_forces(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    # Someone else advances origin so the state repository has diverged.
    rival = tmp_path / "rival"
    subprocess.run(["git", "clone", "-q", str(origin), str(rival)], check=True)
    (rival / "other.txt").write_text("theirs")
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(rival), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(rival), *ident, "commit", "-q", "-m", "rival"], check=True)
    subprocess.run(["git", "-C", str(rival), "push", "-q", "origin", "main"], check=True)
    theirs = _git(origin, "rev-parse", "main").strip()

    (state / "mine.txt").write_text("mine")
    done = _backup(state, home)

    # Diverged is the normal case with two machines: their commit is brought in and
    # kept, mine goes on top. Never forced: theirs stays in origin's history.
    assert done.returncode == 0, done.stderr
    _git(origin, "merge-base", "--is-ancestor", theirs, "main")
    assert {"mine.txt", "other.txt"} <= set(_git(origin, "ls-tree", "--name-only", "main").split())
    assert (state / "other.txt").read_text() == "theirs"


def test_backup_never_deletes_or_alters_candidate_files(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    (state / ".gitignore").write_text("*.secret\n")
    ignored = state / "profiles" / "alice" / "notes.secret"
    untracked = state / "profiles" / "alice" / "new.txt"
    ignored.parent.mkdir(parents=True)
    ignored.write_bytes(b"ignored\r\n")
    untracked.write_bytes(b"untracked")

    done = _backup(state, home)
    assert done.returncode == 0, done.stderr

    assert ignored.read_bytes() == b"ignored\r\n"
    assert untracked.read_bytes() == b"untracked"
    assert "new.txt" in _git(origin, "ls-tree", "-r", "--name-only", "main")


@pytest.mark.parametrize(("platform", "var"), (("darwin", "HOME"), ("win32", "LOCALAPPDATA")))
def test_injected_env_decides_the_os_default(
    monkeypatch: pytest.MonkeyPatch, clean_env: Path, platform: str, var: str
) -> None:
    """`env=` must mean the same on every OS, not fall through to os.environ."""
    monkeypatch.setattr(sys, "platform", platform)
    root = candidate_root(env={var: "/injected"})
    assert root.parts[:2] == ("/", "injected")
    assert str(clean_env) not in str(root)


def _decoy_cases(origin: Path, decoy: Path, hooks: Path) -> dict[str, dict[str, str]]:
    return {
        "parameters-pushurl": {"GIT_CONFIG_PARAMETERS": f"'remote.origin.pushurl'='{decoy}'"},
        "count-pushurl": {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "remote.origin.pushurl",
            "GIT_CONFIG_VALUE_0": str(decoy),
        },
        "parameters-pushinsteadof": {
            "GIT_CONFIG_PARAMETERS": f"'url.{decoy}.pushinsteadof'='{origin}'"
        },
        "count-pushinsteadof": {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{decoy}.pushInsteadOf",
            "GIT_CONFIG_VALUE_0": str(origin),
        },
        "parameters-hookspath": {"GIT_CONFIG_PARAMETERS": f"'core.hookspath'='{hooks}'"},
        "count-hookspath": {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": str(hooks),
        },
    }


@pytest.mark.parametrize(
    "case",
    (
        "parameters-pushurl",
        "count-pushurl",
        "parameters-pushinsteadof",
        "count-pushinsteadof",
        "parameters-hookspath",
        "count-hookspath",
    ),
)
def test_inherited_git_config_cannot_redirect_the_push_or_run_hooks(
    tmp_path: Path, case: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    decoy = tmp_path / "decoy.git"
    subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", str(decoy)], check=True)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    marker = tmp_path / "hook-ran"
    for name in ("pre-commit", "pre-push", "commit-msg", "post-commit"):
        hook = hooks / name
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)
    (state / "data").mkdir()
    (state / "data" / "cv.json").write_text("{}")

    done = _backup(state, home, extra_env=_decoy_cases(origin, decoy, hooks)[case])
    assert done.returncode == 0, done.stderr

    assert _git(origin, "rev-parse", "main").strip() == _git(state, "rev-parse", "HEAD").strip()
    assert "data/cv.json" in _git(origin, "ls-tree", "-r", "--name-only", "main")
    assert _git(decoy, "for-each-ref").strip() == ""
    assert not marker.exists()


def test_backup_refuses_a_dot_git_symlink_in_the_state_dir(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    other, other_origin = _repo_with_origin(tmp_path, "other")
    before = (_commit_count(other), _commit_count(other_origin))
    state = tmp_path / "state"
    state.mkdir()
    (state / "cv.json").write_text("{}")
    (state / ".git").symlink_to(other / ".git")

    done = _backup(state, home)

    assert done.returncode == 2
    assert (_commit_count(other), _commit_count(other_origin)) == before


def test_backup_refuses_a_dot_git_symlink_above_the_state_dir(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    outer = tmp_path / "outer"
    inner = outer / "state"
    inner.mkdir(parents=True)
    (outer / ".git").symlink_to(tmp_path / "nowhere")  # dangling on purpose
    (inner / "x.txt").write_text("x")

    done = _backup(inner, home)
    assert done.returncode == 2
    assert not (inner / ".git").exists()


def test_backup_never_force_pushes_even_with_a_fresh_tracking_ref(tmp_path: Path) -> None:
    """A stale `origin/main` makes a lease fail by itself; a fetched one must not help."""
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    rival = tmp_path / "rival"
    subprocess.run(["git", "clone", "-q", str(origin), str(rival)], check=True)
    (rival / "other.txt").write_text("theirs")
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(rival), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(rival), *ident, "commit", "-q", "-m", "rival"], check=True)
    subprocess.run(["git", "-C", str(rival), "push", "-q", "origin", "main"], check=True)
    theirs = _git(origin, "rev-parse", "main").strip()
    subprocess.run(["git", "-C", str(state), "fetch", "-q", "origin"], check=True)

    (state / "mine.txt").write_text("mine")
    done = _backup(state, home)

    assert done.returncode == 0, done.stderr
    _git(origin, "merge-base", "--is-ancestor", theirs, "main")


@pytest.mark.parametrize("via_local_config", (False, True))
def test_hooks_in_the_state_repository_never_run(tmp_path: Path, via_local_config: bool) -> None:
    """A hook is code; a restored or tampered state dir must not get to run it."""
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    marker = tmp_path / "hook-ran"
    hooks = state / ".git" / "hooks"
    if via_local_config:
        hooks = tmp_path / "elsewhere"
        hooks.mkdir()
        subprocess.run(
            ["git", "-C", str(state), "config", "core.hooksPath", str(hooks)], check=True
        )
    for name in ("pre-commit", "commit-msg", "post-commit", "pre-push"):
        hook = hooks / name
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)
    (state / "mine.txt").write_text("mine")

    done = _backup(state, home)
    assert done.returncode == 0, done.stderr

    assert _git(origin, "rev-parse", "main").strip() == _git(state, "rev-parse", "HEAD").strip()
    assert not marker.exists()


def test_backup_expands_a_leading_tilde_like_the_python_resolver(tmp_path: Path) -> None:
    """#676 F5: `INTEGRAL_HOME='~/x'` is one directory for both resolvers."""
    home = tmp_path / "home"
    state = home / "x"
    (state / "profiles" / "p").mkdir(parents=True)
    (state / "profiles" / "p" / "a.json").write_text("{}")
    done = _backup(Path("~/x"), home)
    assert done.returncode == 0, done.stderr
    assert "profiles/p/a.json" in _git(state, "ls-files")


def test_backup_refuses_a_symlink_that_escapes_the_state_home(tmp_path: Path) -> None:
    """#676 F3: a link is committed as a link, so the data would not be in the commit."""
    home = tmp_path / "home"
    state = home / "state"
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.json").write_text("{}")
    state.mkdir(parents=True)
    (state / "profiles").symlink_to(real)
    done = _backup(state, home)
    assert done.returncode == 2
    assert "outside" in done.stderr
    assert not (state / ".git").exists()


def test_backup_refuses_a_nested_repository(tmp_path: Path) -> None:
    home = tmp_path / "home"
    state = home / "state"
    (state / "profiles" / "p").mkdir(parents=True)
    (state / "profiles" / "p" / "a.json").write_text("{}")
    subprocess.run(["git", "init", "--quiet", str(state / "profiles" / "p")], check=True)
    done = _backup(state, home)
    assert done.returncode == 2
    assert "nested repository" in done.stderr


def test_backup_is_not_emptied_by_the_global_gitignore(tmp_path: Path) -> None:
    home = tmp_path / "home"
    state = home / "state"
    (state / "profiles" / "p").mkdir(parents=True)
    (state / "profiles" / "p" / "a.json").write_text("{}")
    (home / ".gitignore_global").write_text("*.json\n")
    (home / ".gitconfig").write_text("[core]\n\texcludesFile = ~/.gitignore_global\n")
    done = _backup(state, home)
    assert done.returncode == 0, done.stderr
    assert "profiles/p/a.json" in _git(state, "ls-files")


def test_backup_refuses_when_nothing_under_profiles_would_be_in_the_commit(tmp_path: Path) -> None:
    home = tmp_path / "home"
    state = home / "state"
    (state / "profiles").mkdir(parents=True)
    (state / "profiles" / "a.json").write_text("{}")
    (state / ".gitignore").write_text("profiles/\n")
    done = _backup(state, home)
    assert done.returncode == 2
    assert "no file under" in done.stderr


@pytest.mark.parametrize("platform", ("darwin", "win32"))
def test_a_profile_left_at_the_old_default_is_announced(
    monkeypatch: pytest.MonkeyPatch, clean_env: Path, platform: str
) -> None:
    """#676 F6: nothing migrates it, so the resolver says where it is."""
    monkeypatch.setattr(sys, "platform", platform)
    (clean_env / f".{APP_DIR}" / "profiles" / "p").mkdir(parents=True)
    with pytest.warns(UserWarning, match="old location"):
        candidate_root()


def test_no_warning_when_the_new_default_already_holds_profiles(
    monkeypatch: pytest.MonkeyPatch, clean_env: Path, recwarn: pytest.WarningsRecorder
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    (clean_env / f".{APP_DIR}" / "profiles").mkdir(parents=True)
    (clean_env / "Library" / "Application Support" / APP_DIR / "profiles").mkdir(parents=True)
    candidate_root()
    assert not [w for w in recwarn if "old location" in str(w.message)]


def test_backup_accepts_a_symlink_that_stays_inside_the_state_home(tmp_path: Path) -> None:
    """Step 11's employer link, `cv/generated/<slug>`, points inside the state home."""
    home = tmp_path / "home"
    state = home / "state"
    (state / "profiles" / "p" / "cv").mkdir(parents=True)
    (state / "profiles" / "p" / "a.json").write_text("{}")
    (state / "profiles" / "p" / "cv" / "generated").mkdir()
    (state / "profiles" / "p" / "cv" / "generated" / "acme").symlink_to("../../a.json")
    (state / "profiles" / "p" / "cv" / "generated" / "dirlink").symlink_to("..")
    done = _backup(state, home)
    assert done.returncode == 0, done.stderr
    assert "profiles/p/a.json" in _git(state, "ls-files")


def _rival_push(tmp_path: Path, origin: Path, name: str, text: str) -> str:
    rival = tmp_path / "rival"
    if not rival.exists():
        subprocess.run(["git", "clone", "-q", str(origin), str(rival)], check=True)
    else:
        subprocess.run(["git", "-C", str(rival), "pull", "-q", "origin", "main"], check=True)
    path = rival / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(rival), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(rival), *ident, "commit", "-q", "-m", "rival"], check=True)
    subprocess.run(["git", "-C", str(rival), "push", "-q", "origin", "main"], check=True)
    return _git(origin, "rev-parse", "main").strip()


def test_two_machines_appending_to_one_log_stop_rather_than_merge(tmp_path: Path) -> None:
    """Both sides would mint the same next evidence id; a union merge would keep two
    rows with one id (integral.profile.next_id), so the sync stops instead."""
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    log = state / "profiles" / "ana" / "profile" / "evidence.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text('{"id": "ev-000001"}\n')
    assert _backup(state, home).returncode == 0
    theirs = _rival_push(
        tmp_path,
        origin,
        "profiles/ana/profile/evidence.jsonl",
        '{"id": "ev-000001"}\n{"id": "ev-000002", "by": "theirs"}\n',
    )

    log.write_text('{"id": "ev-000001"}\n{"id": "ev-000002", "by": "mine"}\n')
    done = _backup(state, home)

    assert done.returncode == 3
    assert _git(origin, "rev-parse", "main").strip() == theirs
    assert '"by": "mine"' in log.read_text()
    assert '"by": "theirs"' not in log.read_text()


def test_a_real_conflict_stops_without_pushing_or_losing_anything(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    (state / "status.json").write_text('{"status": "draft"}\n')
    assert _backup(state, home).returncode == 0
    theirs = _rival_push(tmp_path, origin, "status.json", '{"status": "applied"}\n')

    (state / "status.json").write_text('{"status": "rejected"}\n')
    done = _backup(state, home)

    assert done.returncode == 3
    assert _git(origin, "rev-parse", "main").strip() == theirs
    assert (state / "status.json").read_text() == '{"status": "rejected"}\n'
    assert not (state / ".git" / "rebase-merge").exists()


def test_a_backed_up_state_home_is_accepted_by_the_resolver(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    (state / "profiles").mkdir(parents=True)
    (state / "profiles" / "x.json").write_text("{}")
    assert _backup(state, home).returncode == 0

    assert state_home.candidate_root(env={"INTEGRAL_HOME": str(state)}) == state.resolve()
    assert (
        state_home.ensure_outside_a_work_tree(state / "profiles", env={})
        == (state / "profiles").resolve()
    )


def test_a_marker_in_a_code_clone_does_not_open_it(tmp_path: Path) -> None:
    clone = tmp_path / "clone"
    clone.mkdir()
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    (clone / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    (clone / state_home.STORE_MARKER).write_text("")

    with pytest.raises(state_home.StateHomeRefused):
        state_home.candidate_root(env={"INTEGRAL_HOME": str(clone / "profiles")})


def test_an_unmarked_repository_is_still_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)

    with pytest.raises(state_home.StateHomeRefused):
        state_home.candidate_root(env={"INTEGRAL_HOME": str(repo)})


def test_backup_refuses_to_mark_a_repository_it_did_not_create(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    subprocess.run(["git", "init", "-q", str(dotfiles)], check=True)
    (dotfiles / "profiles").mkdir()
    (dotfiles / "profiles" / "x.json").write_text("{}")

    done = _backup(dotfiles, home)

    assert done.returncode == 2
    assert not (dotfiles / state_home.STORE_MARKER).exists()
    with pytest.raises(state_home.StateHomeRefused):
        state_home.candidate_root(env={"INTEGRAL_HOME": str(dotfiles)})


def test_a_marked_store_nested_in_a_code_clone_is_still_refused(tmp_path: Path) -> None:
    code = tmp_path / "code"
    code.mkdir()
    subprocess.run(["git", "init", "-q", str(code)], check=True)
    (code / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    store = code / "state"
    store.mkdir()
    subprocess.run(["git", "init", "-q", str(store)], check=True)
    (store / state_home.STORE_MARKER).write_text("")

    with pytest.raises(state_home.StateHomeRefused):
        state_home.ensure_outside_a_work_tree(store / "profiles", env={})


def test_a_linked_worktree_with_a_marker_is_refused(tmp_path: Path) -> None:
    code = tmp_path / "code"
    code.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(code)], check=True)
    (code / "f.txt").write_text("x")
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(code), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(code), *ident, "commit", "-q", "-m", "c"], check=True)
    linked = tmp_path / "linked"
    subprocess.run(["git", "-C", str(code), "worktree", "add", "-q", str(linked)], check=True)
    (linked / state_home.STORE_MARKER).write_text("")

    with pytest.raises(state_home.StateHomeRefused):
        state_home.candidate_root(env={"INTEGRAL_HOME": str(linked)})


def test_backup_refuses_a_code_checkout_even_with_a_marker(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, _origin = _repo_with_origin(tmp_path, "state")
    (state / "pyproject.toml").write_text("[project]\nname = 'x'\n")

    done = _backup(state, home)

    assert done.returncode == 2
    assert "pyproject.toml" in done.stderr


def test_a_second_backup_waits_for_the_first_and_gives_up_without_touching_anything(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    before = _git(origin, "rev-parse", "main").strip()
    (state / ".git" / "integral-backup.lock").mkdir()  # a run in progress
    (state / "new.txt").write_text("x")

    done = _backup(state, home, extra_env={"INTEGRAL_BACKUP_WAIT": "2"})

    assert done.returncode == 4
    assert _git(origin, "rev-parse", "main").strip() == before
    assert "new.txt" not in _git(state, "ls-files")
    assert (state / ".git" / "integral-backup.lock").is_dir()  # not ours to remove


def test_a_lock_left_by_a_killed_run_is_taken_over(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, _origin = _repo_with_origin(tmp_path, "state")
    stale = state / ".git" / "integral-backup.lock"
    stale.mkdir()
    old = 90 * 60
    os.utime(stale, (stale.stat().st_atime - old, stale.stat().st_mtime - old))
    (state / "new.txt").write_text("x")

    done = _backup(state, home)

    assert done.returncode == 0, done.stderr
    assert "new.txt" in _git(state, "ls-files")
    assert not stale.exists()


def _with_key(state: Path) -> Path:
    key = state / "profiles" / "alice" / "secrets" / "serpapi.env"
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text("SERPAPI_KEY=local\n")
    return key


def test_backup_leaves_secrets_folders_out(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    key = _with_key(state)
    (state / "secrets").mkdir()
    (state / "secrets" / "other.env").write_text("X=1\n")
    (state / "profiles" / "alice" / "cv.json").write_text("{}")

    done = _backup(state, home)
    assert done.returncode == 0, done.stderr

    tracked = _git(state, "ls-files")
    assert "profiles/alice/cv.json" in tracked
    assert "secrets" not in tracked
    assert key.read_text() == "SERPAPI_KEY=local\n"


@pytest.mark.parametrize("rival_pushed", [False, True])
def test_backup_drops_an_already_tracked_secret_and_keeps_the_file(
    tmp_path: Path, rival_pushed: bool
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    key = _with_key(state)
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    _git(state, "add", "-A")
    _git(state, *ident, "commit", "-q", "-m", "old backup")
    _git(state, "push", "-q", "origin", "main")
    if rival_pushed:
        rival = tmp_path / "rival"
        subprocess.run(["git", "clone", "-q", str(origin), str(rival)], check=True)
        (rival / "rival.txt").write_text("r")
        _git(rival, "add", "-A")
        _git(rival, *ident, "commit", "-q", "-m", "rival")
        _git(rival, "push", "-q", "origin", "main")

    done = _backup(state, home)
    assert done.returncode == 0, done.stderr

    assert "secrets" not in _git(origin, "ls-tree", "-r", "--name-only", "main")
    assert key.read_text() == "SERPAPI_KEY=local\n"
    assert "replace any key" in done.stderr
    if rival_pushed:
        assert (state / "rival.txt").is_file()


_IDENT = ["-c", "user.name=t", "-c", "user.email=t@t"]


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, *_IDENT, "commit", "-q", "-m", message)


def _run_printed_fix(stderr: str) -> None:
    command = stderr.split("run: ", 1)[1].split("  -- ", 1)[0]
    subprocess.run(["bash", "-c", command], check=True)


@pytest.mark.parametrize("ignored_by", ["nothing", "global", "remote"])
def test_an_unsent_commit_with_a_secret_is_not_pushed_and_the_file_stays(
    tmp_path: Path, ignored_by: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, origin = _repo_with_origin(tmp_path, "state")
    (state / "base.txt").write_text("b")
    _commit_all(state, "base")
    _git(state, "push", "-q", "origin", "main")
    key = _with_key(state)
    _commit_all(state, "old backup")
    rival = tmp_path / "rival"
    subprocess.run(["git", "clone", "-q", str(origin), str(rival)], check=True)
    (rival / "rival.txt").write_text("r")
    if ignored_by == "remote":
        (rival / ".gitignore").write_text("secrets/\n*.env\n")
    _commit_all(rival, "rival")
    _git(rival, "push", "-q", "origin", "main")
    if ignored_by == "global":
        (home / "ignore").write_text("secrets/\n*.env\n")
        (home / ".gitconfig").write_text(f"[core]\n\texcludesFile = {home / 'ignore'}\n")

    done = _backup(state, home)
    assert done.returncode == 5, done.stderr
    assert key.read_text() == "SERPAPI_KEY=local\n"
    assert "secrets" not in _git(origin, "log", "--name-only", "--format=", "main")

    _run_printed_fix(done.stderr)
    done = _backup(state, home)
    assert done.returncode == 0, done.stderr
    assert key.read_text() == "SERPAPI_KEY=local\n"
    assert "secrets" not in _git(origin, "log", "--name-only", "--format=", "main")


def test_an_origin_added_after_a_commit_with_a_secret_receives_nothing(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state, _ = _repo_with_origin(tmp_path, "state")
    _git(state, "remote", "remove", "origin")
    origin = tmp_path / "empty.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    key = _with_key(state)
    (state / "profiles" / "alice" / "cv.json").write_text("{}")
    _commit_all(state, "old backup")
    done = _backup(state, home)
    assert done.returncode == 0, done.stderr
    _git(state, "remote", "add", "origin", str(origin))

    done = _backup(state, home)
    assert done.returncode == 5, done.stderr
    assert _git(origin, "for-each-ref") == ""
    assert key.read_text() == "SERPAPI_KEY=local\n"

    _run_printed_fix(done.stderr)
    done = _backup(state, home)
    assert done.returncode == 0, done.stderr
    pushed = _git(origin, "log", "--name-only", "--format=", "main")
    assert "profiles/alice/cv.json" in pushed
    assert "secrets" not in pushed


def test_a_set_aside_key_does_not_replace_a_newer_one(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    key = _with_key(state)
    assert _backup(state, home).returncode == 0
    # A killed run left a copy set aside; the key was rewritten since.
    left = state / ".git" / "integral-secrets-aside" / key.relative_to(state)
    left.parent.mkdir(parents=True)
    left.write_text("SERPAPI_KEY=older\n")

    done = _backup(state, home)
    assert done.returncode == 0, done.stderr
    assert key.read_text() == "SERPAPI_KEY=local\n"
    (older,) = key.parent.glob("serpapi.env.older-*")
    assert older.read_text() == "SERPAPI_KEY=older\n"


def test_an_empty_backup_is_refused_under_a_folder_named_secrets(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "secrets" / "state"
    (state / "profiles" / "alice").mkdir(parents=True)
    (state / "profiles" / "alice" / "cv.json").write_text("{}")
    subprocess.run(["git", "init", "-q", str(state)], check=True)
    (state / ".integral-store").write_text("x\n")
    (state / ".gitignore").write_text("profiles/\n")

    done = _backup(state, home)
    assert done.returncode == 2, done.stderr
