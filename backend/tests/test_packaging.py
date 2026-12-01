from pathlib import Path


def test_release_spec_uses_onefile_packaging() -> None:
    spec_path = Path("ClipDeck.spec")
    spec = spec_path.read_text(encoding="utf-8")

    assert "exclude_binaries=False" in spec
    assert "a.binaries," in spec
    assert "a.datas," in spec
    assert "COLLECT(" not in spec
