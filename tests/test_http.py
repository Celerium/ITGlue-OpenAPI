import pytest

from itglue_openapi.http import FetchError, fetch_text


def test_fetch_text_reads_local_files(tmp_path):
    page = tmp_path / "developer.html"
    page.write_text("<html/>", encoding="utf-8")

    assert fetch_text(str(page)) == "<html/>"
    assert fetch_text(page.as_uri()) == "<html/>"
    with pytest.raises(FetchError):
        fetch_text(str(tmp_path / "missing.html"))
