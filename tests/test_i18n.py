from __future__ import annotations

import json
from pathlib import Path

import pytest

from plsql_deps import i18n
from plsql_deps.cli import main

FX = Path(__file__).parent / "fixtures"
DEMO = Path(__file__).parents[1] / "examples" / "sqli-demo"
SHOP = ["--snapshot", str(FX / "shop.json")]


def test_default_lang_from_locale() -> None:
    assert i18n.default_lang({"LANG": "hu_HU.UTF-8"}) == "hu"
    assert i18n.default_lang({"LANG": "en_GB.UTF-8"}) == "en"
    assert i18n.default_lang({"LC_ALL": "hu_HU.UTF-8", "LANG": "en_US.UTF-8"}) == "hu"
    assert i18n.default_lang({"LC_ALL": "C", "LANG": "hu_HU.UTF-8"}) == "en"
    assert i18n.default_lang({}) == "en"


def test_lang_from_argv() -> None:
    env = {"LANG": "hu_HU.UTF-8"}
    assert i18n.lang_from_argv(["unused", "--lang", "en"], env) == "en"
    assert i18n.lang_from_argv(["--lang=hu", "unused"], {}) == "hu"
    assert i18n.lang_from_argv(["unused"], env) == "hu"
    assert i18n.lang_from_argv(["unused", "--lang", "xx"], {}) == "en"  # left to argparse to reject


def test_catalogues_have_the_same_keys() -> None:
    assert i18n.MESSAGES["en"].keys() == i18n.MESSAGES["hu"].keys()


def test_help_in_hungarian(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANG", "hu_HU.UTF-8")
    with pytest.raises(SystemExit) as e:
        main(["impact", "-h"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("használat: plsql-deps impact") and "pozicionális argumentumok:" in out
    assert "mit érint az OBJEKTUM módosítása" in out


def test_invalid_lang_is_rejected() -> None:
    with pytest.raises(SystemExit) as e:
        main(["unused", "--lang", "de", *SHOP])
    assert e.value.code == 2


def test_impact_and_unused_in_hungarian(capsys: pytest.CaptureFixture[str]) -> None:
    main(["impact", "orders", *SHOP, "--apex", str(FX / "apex_apx"), "--lang", "hu"])
    out = capsys.readouterr().out
    assert "A(z) ORDERS módosítása" in out and "Adatbázis-objektumok:" in out
    assert "APEX-komponensek:" in out and "Ütemezett jobok:" in out
    main(["--lang", "hu", "unused", *SHOP])
    out = capsys.readouterr().out
    assert out.startswith("Jelöltek") and "nincs rá hivatkozás" in out


def test_unknown_object_in_hungarian() -> None:
    with pytest.raises(SystemExit, match="nincs ilyen objektum vagy alprogram a\\(z\\) SHOP sémában"):
        main(["impact", "nope", *SHOP, "--lang", "hu"])


def test_html_report_in_hungarian(capsys: pytest.CaptureFixture[str]) -> None:
    main(["graph", *SHOP, "--format", "html", "--lang", "hu"])
    page = capsys.readouterr().out
    assert '<html lang="hu">' in page and "<title>A(z) SHOP séma függőségei</title>" in page
    assert "<h2>Minden él</h2>" in page and '<th scope="col">Honnan</th>' in page


def test_sqli_text_in_hungarian_machine_output_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = ["sqli", "--source", str(DEMO / "db"), "--apex", str(DEMO / "apex")]
    main([*src, "--lang", "hu"])
    assert capsys.readouterr().out.startswith("10 dinamikus SQL-találat: 6 high, 2 medium, 2 low")

    for fmt in ("json", "sarif"):
        main([*src, "--format", fmt, "--lang", "en", "-o", str(tmp_path / f"en.{fmt}")])
        main([*src, "--format", fmt, "--lang", "hu", "-o", str(tmp_path / f"hu.{fmt}")])
        english = (tmp_path / f"en.{fmt}").read_text(encoding="utf-8")
        assert (tmp_path / f"hu.{fmt}").read_text(encoding="utf-8") == english
        json.loads(english)
    assert "kiírva: " in capsys.readouterr().err
