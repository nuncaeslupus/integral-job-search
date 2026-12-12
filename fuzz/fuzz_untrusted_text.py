"""Atheris coverage-guided fuzz harness (also detected by OpenSSF Scorecard).

Run: uv run --with atheris python fuzz/fuzz_untrusted_text.py -atheris_runs=100000
The hypothesis tests in tests/ cover the same contract on every CI run.
"""

import contextlib
import sys
import tempfile
from pathlib import Path

import atheris  # type: ignore[import-untyped, import-not-found, unused-ignore]

with atheris.instrument_imports():
    from integral.cv_store import CVStoreError, _extract_docx_text
    from integral.salary_recovery import band_in_text

_TMP = Path(tempfile.mkdtemp()) / "cv.docx"


def test_one_input(data: bytes) -> None:
    fdp = atheris.FuzzedDataProvider(data)
    band_in_text(fdp.ConsumeUnicodeNoSurrogates(2000))
    _TMP.write_bytes(fdp.ConsumeBytes(len(data)))
    with contextlib.suppress(CVStoreError):
        _extract_docx_text(_TMP)


if __name__ == "__main__":
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
