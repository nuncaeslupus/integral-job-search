"""Property-based fuzzing of the entry points that read untrusted text.

A CV file and an advert body both come from outside. Whatever they contain, the
reader must either succeed or raise its documented error — never crash with
some other exception, and never hang on hostile XML.
"""

from __future__ import annotations

import contextlib
import io
import zipfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from integral.cv_store import CVStoreError, _extract_docx_text
from integral.salary_recovery import band_in_text

FUZZ = settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)

_XML_BITS = st.sampled_from(
    [
        "<w:p>",
        "</w:p>",
        "<w:t>",
        "</w:t>",
        "<w:tab/>",
        "<w:br/>",
        "<!DOCTYPE x [<!ENTITY a 'aaaa'>]>",
        "&a;",
        "&#0;",
        "<![CDATA[",
        "]]>",
        "<?xml version='1.0'?>",
        "text",
        "\x00",
        "é",
    ]
)


def _docx(document_xml: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
    return buffer.getvalue()


@FUZZ
@given(blob=st.binary(max_size=2048))
def test_docx_reader_survives_arbitrary_bytes(
    tmp_path_factory: pytest.TempPathFactory, blob: bytes
) -> None:
    path = Path(tmp_path_factory.mktemp("fuzz")) / "cv.docx"
    path.write_bytes(blob)
    with contextlib.suppress(CVStoreError):
        _extract_docx_text(path)


@FUZZ
@given(parts=st.lists(_XML_BITS, max_size=40), raw=st.binary(max_size=256))
def test_docx_reader_survives_garbled_document_xml(
    tmp_path_factory: pytest.TempPathFactory,
    parts: list[str],
    raw: bytes,
) -> None:
    body = "".join(parts).encode("utf-8", "surrogatepass") + raw
    path = Path(tmp_path_factory.mktemp("fuzz")) / "cv.docx"
    path.write_bytes(_docx(body))
    with contextlib.suppress(CVStoreError):
        _extract_docx_text(path)


def test_docx_with_a_dtd_is_refused(tmp_path: Path) -> None:
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><w:document>&a;</w:document>'
    path = tmp_path / "cv.docx"
    path.write_bytes(_docx(bomb))
    try:
        _extract_docx_text(path)
    except CVStoreError as exc:
        assert "DTD" in str(exc)
    else:
        raise AssertionError("a DTD-bearing document.xml must be refused")


@FUZZ
@given(text=st.text(max_size=2000))
def test_advert_salary_reader_never_crashes(text: str) -> None:
    band_in_text(text)


@FUZZ
@given(
    text=st.lists(
        st.sampled_from(
            [
                "€",
                "$",
                "£",
                "k",
                "K",
                "-",
                "\u2013",
                "to",
                "bis",
                "von",
                "1.000",
                "50,000",
                "1e9",
                "per year",
                "/h",
                "\n",
                " ",
                "٣٠٠٠",
                "0",
                "99999999999999999999",
            ]
        ),
        max_size=40,
    ).map(" ".join)
)
def test_advert_salary_reader_survives_figure_soup(text: str) -> None:
    band_in_text(text)
