from modules.audio.vcv_resolver import VcvResolver
from modules.data.oto_parser import OtoEntry, OtoParser


def _entry(alias: str) -> OtoEntry:
    return OtoEntry(
        alias=alias,
        filename=f"{alias.replace(' ', '_')}.wav",
        voice_dir="/dummy",
        left_blank=0,
        fixed_range=0,
        right_blank=0,
        preutterance=0,
        overlap=0,
    )


def test_single_note_markers_and_vowel_endings_are_not_vcv():
    parser = OtoParser()
    for alias in ("あ", "- あ", "* あ", "a R", "a息 R", "i息 r"):
        parser._db[alias] = _entry(alias)

    assert not parser.has_vcv()


def test_real_vcv_aliases_are_detected_with_scoped_pitch_prefixes():
    parser = OtoParser()
    parser._db["C4/a い"] = _entry("C4/a い")
    assert parser.has_vcv()


def test_single_note_resolver_uses_phrase_start_and_connected_aliases():
    parser = OtoParser()
    for alias in ("あ", "- あ", "* あ"):
        parser._db[alias] = _entry(alias)

    initial = parser.resolve_alias("あ")
    connected = parser.resolve_alias("あ", is_connected=True)
    explicit_initial = parser.resolve_alias("あ", is_connected=False)
    assert initial is not None and initial.alias == "- あ"
    assert connected is not None and connected.alias == "* あ"
    assert explicit_initial is not None and explicit_initial.alias == "- あ"


def test_connected_single_note_falls_back_to_plain_cv_before_start_alias():
    parser = OtoParser()
    parser._db["か"] = _entry("か")
    parser._db["- か"] = _entry("- か")

    entry = parser.resolve_alias("か", prev_vowel="a")
    assert entry is not None
    assert entry.alias == "か"


def test_vcv_context_still_has_priority_over_single_note_markers():
    parser = OtoParser()
    for alias in ("- い", "* い", "い", "a い"):
        parser._db[alias] = _entry(alias)

    entry = parser.resolve_alias("い", prev_vowel="a")
    assert entry is not None
    assert entry.alias == "a い"


def test_vcv_resolver_passes_connection_context_to_cv_banks():
    parser = OtoParser()
    for alias in ("- あ", "* あ"):
        parser._db[alias] = _entry(alias)

    resolver = VcvResolver(parser, use_g2p=False)
    connected_alias, connected_entry = resolver.resolve_note(
        "あ", "か", is_continuous=True
    )
    initial_alias, initial_entry = resolver.resolve_note(
        "あ", "か", is_continuous=False
    )

    assert connected_alias == "* あ"
    assert connected_entry is not None
    assert initial_alias == "- あ"
    assert initial_entry is not None
