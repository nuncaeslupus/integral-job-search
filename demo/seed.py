"""Demo-only: two invented candidates in a throwaway profiles root (no real data)."""

import sys
from pathlib import Path

from integral.identity import ProfileStore, create_profile
from integral.session import SessionStore

root = Path(sys.argv[1])
for handle, display, step, stamp in [
    ("alex", "Alex Demo", "history", "2026-09-13T09:00:00+00:00"),
    ("sam", "Sam Example", "ranking", "2026-09-20T18:30:00+00:00"),
]:
    create_profile(root, display, language="en", handle=handle)
    SessionStore(ProfileStore(root, handle)).record(at=stamp, current_step=step)
