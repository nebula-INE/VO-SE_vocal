import unittest
import tempfile
import os
from modules.data.ust_parser import UstParser, UstConverter
import pytest

SAMPLE_UST = """
[#VERSION]
UST Version 1.2
[#SETTING]
Tempo=150.000
ProjectName=Test
[#0000]
Length=480
Lyric=か
NoteNum=60
Intensity=120
Flags=g-5B50
VBR=50,180,35,20,20,0,0
PBS=0;0
PBW=50,100
PBY=0,5
"""
@pytest.mark.smoke
class TestUstParser(unittest.TestCase):
    def test_explicit_zero_timing_is_distinct_from_missing(self):
        project = UstParser()._parse([
            "[#SETTING]",
            "Tempo=120",
            "[#0000]",
            "Length=480",
            "Lyric=a",
            "NoteNum=60",
            "PreUtterance=0",
            "VoiceOverlap=0",
            "[#TRACKEND]",
        ])
        note = project.notes[0]
        self.assertEqual(note.pre_utterance, 0.0)
        self.assertEqual(note.overlap, 0.0)
        converted = UstConverter.to_note_dicts(project)[0]
        self.assertTrue(converted["_ust_preutterance_explicit"])
        self.assertTrue(converted["_ust_overlap_explicit"])
    def test_parse_ust_basic(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            ust_file = os.path.join(tmp_dir, "test.ust")
            with open(ust_file, "w", encoding="cp932") as f:
                f.write(SAMPLE_UST)

            parser = UstParser()
            project = parser.load(ust_file)

            self.assertEqual(project.tempo, 150.0)
            self.assertEqual(len(project.notes), 1)
            note = project.notes[0]
            self.assertEqual(note.lyric, "か")
            self.assertEqual(note.note_num, 60)
            self.assertEqual(note.intensity, 120.0)
            self.assertEqual(note.flags, "g-5B50")

    def test_modulation_defaults_to_zero(self):
        """UST/OpenUtau の Modulation 省略時は 0（完全にフラット）を使う。"""
        ust = (
            "[#SETTING]\nTempo=120\n"
            "[#0000]\nLength=480\nLyric=か\nNoteNum=60\nIntensity=100\n"
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            ust_file = os.path.join(tmp_dir, "mod_default.ust")
            with open(ust_file, "w", encoding="cp932") as f:
                f.write(ust)
            project = UstParser().load(ust_file)
            self.assertEqual(project.notes[0].modulation, 0.0)
            self.assertEqual(UstConverter.to_note_dicts(project)[0]["_ust_modulation"], 0.0)

    def test_parse_vibrato(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            ust_file = os.path.join(tmp_dir, "test.ust")
            with open(ust_file, "w", encoding="cp932") as f:
                f.write(SAMPLE_UST)

            parser = UstParser()
            project = parser.load(ust_file)
            note = project.notes[0]

            self.assertIsNotNone(note.vibrato)
            # Pyright に Optional の可能性を無視させるため # type: ignore を付与
            self.assertEqual(note.vibrato.length, 50.0)   # type: ignore
            self.assertEqual(note.vibrato.cycle, 180.0)   # type: ignore
            self.assertEqual(note.vibrato.depth, 35.0)    # type: ignore

    def test_tempo_prefers_first_note_over_setting(self):
        """[#SETTING]=120 かつ [#0000] Tempo=170 のとき project.tempo は 170 になる"""
        ust = (
            "[#SETTING]\n"
            "Tempo=120.00\n"
            "ProjectName=Test\n"
            "\n"
            "[#0000]\n"
            "Length=480\n"
            "Lyric=か\n"
            "NoteNum=60\n"
            "Tempo=170.00\n"
            "\n"
            "[#0001]\n"
            "Length=480\n"
            "Lyric=か\n"
            "NoteNum=60\n"
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            ust_file = os.path.join(tmp_dir, "test.ust")
            with open(ust_file, "w", encoding="cp932") as f:
                f.write(ust)

            parser = UstParser()
            project = parser.load(ust_file)

            self.assertEqual(project.tempo, 170.0)
            # 各ノートの長さも170BPM換算になっているはず
            note_dicts = UstConverter.to_note_dicts(project)
            self.assertAlmostEqual(note_dicts[0]["duration"], 60.0 / 170.0, places=4)

    def test_portamento_uses_ust_10cent_units(self):
        """PBS/PBY は 10cent 単位で、内部の semitone に正規化される。"""
        from modules.data.ust_parser import UstNote

        note = UstNote(
            index=0,
            length=480,
            lyric="か",
            note_num=60,
            tempo=60.0,
            pbs="0;5",
            pbw="100",
            pby="10",
        )
        curve = UstConverter.extract_portamento_curve(note, resolution=11)

        # 60 BPM / 480 ticks = 1000ms。resolution=11 なので100ms刻み。
        # PBS=5 => +0.5 semitone、PBY=10 => +1.0 semitone。
        self.assertAlmostEqual(curve[0], 0.5, places=6)
        self.assertAlmostEqual(curve[1], 1.0, places=6)

    def test_portamento_pbm_shapes(self):
        """PBM の S/linear/R/J が区間補間へ反映されること。"""
        from modules.data.ust_parser import UstNote

        from typing import Any

        base: dict[str, Any] = {
            "index": 0,
            "length": 480,
            "lyric": "か",
            "note_num": 60,
            "tempo": 60.0,
            "pbs": "0;0",
            "pbw": "500",
            "pby": "10",
        }

        linear = UstConverter.extract_portamento_curve(
            UstNote(**base, pbm="s"), resolution=5
        )
        smooth = UstConverter.extract_portamento_curve(
            UstNote(**base, pbm=""), resolution=5
        )
        r_shape = UstConverter.extract_portamento_curve(
            UstNote(**base, pbm="r"), resolution=5
        )
        j_shape = UstConverter.extract_portamento_curve(
            UstNote(**base, pbm="j"), resolution=5
        )

        self.assertAlmostEqual(linear[2], 1.0, places=6)
        self.assertAlmostEqual(smooth[2], 1.0, places=6)
        self.assertGreater(r_shape[1], linear[1])
        self.assertLess(j_shape[1], linear[1])
        # PBWの最終点以降はノート終端へ0 semitoneに戻る。
        self.assertGreater(linear[3], linear[4])
        self.assertAlmostEqual(r_shape[0], 0.0, places=6)
        self.assertAlmostEqual(j_shape[0], 0.0, places=6)
        # PBWの終端後は次の制御点(0 semitone)へ戻る。
        self.assertAlmostEqual(r_shape[-1], 0.0, places=6)
        self.assertAlmostEqual(j_shape[-1], 0.0, places=6)

    def test_project_flags_are_inherited_by_notes(self):
        """[#SETTING] Flags はノート側にFlagsが無い場合だけ継承される。"""
        ust = (
            "[#SETTING]\n"
            "Tempo=120.00\n"
            "Flags=g-5B50\n"
            "\n"
            "[#0000]\n"
            "Length=480\n"
            "Lyric=か\n"
            "NoteNum=60\n"
            "\n"
            "[#0001]\n"
            "Length=480\n"
            "Lyric=き\n"
            "NoteNum=62\n"
            "Flags=g10\n"
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            ust_file = os.path.join(tmp_dir, "flags.ust")
            with open(ust_file, "w", encoding="cp932") as f:
                f.write(ust)
            dicts = UstConverter.to_note_dicts(UstParser().load(ust_file))
            self.assertEqual(dicts[0]["_ust_flags"], "g-5B50")
            self.assertEqual(dicts[1]["_ust_flags"], "g10")

    def test_explicit_empty_note_flags_override_project_flags(self):
        """ノート側の明示的なFlags=は[#SETTING] Flagsを継承しない。"""
        ust = (
            "[#SETTING]\nTempo=120\nFlags=g-5B50\n"
            "[#0000]\nLength=480\nLyric=か\nNoteNum=60\nFlags=\n"
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            ust_file = os.path.join(tmp_dir, "flags_empty.ust")
            with open(ust_file, "w", encoding="cp932") as f:
                f.write(ust)
            dicts = UstConverter.to_note_dicts(UstParser().load(ust_file))
            self.assertEqual(dicts[0]["_ust_flags"], "")

    def test_voice_dir_resolves_relative_and_percent_voice(self):
        """UST VoiceDir の相対パスと %VOICE% を音源ライブラリへ正しく解決する。"""
        from modules.audio.vo_se_engine_patch import _load_ust_project

        with tempfile.TemporaryDirectory() as tmp_dir:
            voice_dir = os.path.join(tmp_dir, "voice")
            os.makedirs(voice_dir)
            with open(os.path.join(voice_dir, "oto.ini"), "w", encoding="cp932") as f:
                f.write("a.wav=あ,0,0,0,0,0\n")

            ust_path = os.path.join(tmp_dir, "song.ust")
            ust = (
                "[#SETTING]\nTempo=120\nVoiceDir=%VOICE%\n"
                "[#0000]\nLength=480\nLyric=あ\nNoteNum=60\n"
            )
            with open(ust_path, "w", encoding="cp932") as f:
                f.write(ust)

            class DummyEngine:
                def __init__(self):
                    self.voice_lib_path = voice_dir
                    self.oto_parser = None
                    self.oto_map = {}
                    self.vcv_resolver = None

            engine = DummyEngine()
            notes = _load_ust_project(engine, ust_path)
            self.assertEqual(engine.voice_lib_path, os.path.abspath(voice_dir))
            oto_parser = engine.oto_parser
            self.assertIsNotNone(oto_parser)
            assert oto_parser is not None
            self.assertTrue(oto_parser.get("あ"))
            self.assertEqual(len(notes), 1)

    def test_ust_flags_map_g_b_and_t(self):
        """g/B はパラメータ、t は10cent単位のピッチシフトとして扱う。"""
        from modules.audio.vo_se_engine_patch import parse_ust_flag_overrides

        gender, tension, breath, pitch_cents = parse_ust_flag_overrides("g-5B50t20")
        assert gender is not None
        assert breath is not None
        assert pitch_cents is not None
        self.assertAlmostEqual(float(gender), 0.475)
        self.assertIsNone(tension)
        self.assertAlmostEqual(float(breath), 0.5)
        self.assertAlmostEqual(float(pitch_cents), 200.0)

    def test_convert_to_note_events(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            ust_file = os.path.join(tmp_dir, "test.ust")
            with open(ust_file, "w", encoding="cp932") as f:
                f.write(SAMPLE_UST)

            parser = UstParser()
            project = parser.load(ust_file)
            dicts = UstConverter.to_note_dicts(project)

            self.assertEqual(len(dicts), 1)
            self.assertAlmostEqual(dicts[0]["duration"], 0.4, places=2)
            self.assertEqual(dicts[0]["_ust_flags"], "g-5B50")
            self.assertIn("_ust_vibrato", dicts[0])

    def test_ust_tempo_is_exported_in_note_dict(self):
        """[Step 2-A] 各ノートの tempo が _ust_tempo として辞書に含まれること"""
        ust = (
            "[#SETTING]\n"
            "Tempo=120.00\n"
            "ProjectName=Test\n"
            "\n"
            "[#0000]\n"
            "Length=480\n"
            "Lyric=か\n"
            "NoteNum=60\n"
            "Tempo=120.00\n"
            "\n"
            "[#0001]\n"
            "Length=480\n"
            "Lyric=き\n"
            "NoteNum=62\n"
            "Tempo=170.00\n"
            "\n"
            "[#0002]\n"
            "Length=480\n"
            "Lyric=く\n"
            "NoteNum=64\n"
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            ust_file = os.path.join(tmp_dir, "test.ust")
            with open(ust_file, "w", encoding="cp932") as f:
                f.write(ust)

            project = UstParser().load(ust_file)
            dicts = UstConverter.to_note_dicts(project)

            self.assertEqual(len(dicts), 3)
            # ノート1: 明示的に Tempo=120.00
            self.assertEqual(dicts[0]["_ust_tempo"], 120.0)
            # ノート2: 明示的に Tempo=170.00
            self.assertEqual(dicts[1]["_ust_tempo"], 170.0)
            # ノート3: Tempo省略 → 直前の170を継承
            self.assertEqual(dicts[2]["_ust_tempo"], 170.0)

    def test_ust_tempo_affects_duration_per_note(self):
        """テンポ変化を含むUSTで、各ノートの duration が個別テンポで計算されること"""
        ust = (
            "[#SETTING]\n"
            "Tempo=120.00\n"
            "\n"
            "[#0000]\n"
            "Length=480\n"
            "Lyric=か\n"
            "NoteNum=60\n"
            "Tempo=120.00\n"
            "\n"
            "[#0001]\n"
            "Length=480\n"
            "Lyric=き\n"
            "NoteNum=62\n"
            "Tempo=170.00\n"
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            ust_file = os.path.join(tmp_dir, "test.ust")
            with open(ust_file, "w", encoding="cp932") as f:
                f.write(ust)

            project = UstParser().load(ust_file)
            dicts = UstConverter.to_note_dicts(project)

            # 480 ticks / 480 ticks_per_beat = 1拍
            # 120 BPM: 1拍 = 0.5秒
            self.assertAlmostEqual(dicts[0]["duration"], 0.5, places=4)
            # 170 BPM: 1拍 = 60/170 ≒ 0.3529秒
            self.assertAlmostEqual(dicts[1]["duration"], 60.0 / 170.0, places=4)

            # start_time も正しく累積されること
            self.assertAlmostEqual(dicts[0]["start_time"], 0.0, places=4)
            self.assertAlmostEqual(dicts[1]["start_time"], 0.5, places=4)

    def test_note_event_preserves_ust_tempo(self):
        """[Step 2-B] NoteEvent.from_dict() / to_dict() が _ust_tempo を保持すること"""
        from modules.data.data_models import NoteEvent

        # 典型的な UST 辞書
        note_dict = {
            "note_number": 60,
            "start_time": 0.0,
            "duration": 0.5,
            "lyric": "か",
            "velocity": 100,
            "vibrato_depth": 0.0,
            "vibrato_rate": 5.5,
            "pre_utterance": None,
            "overlap": None,
            "_ust_flags": "g-5B50",
            "_ust_tempo": 170.0,
            "_ust_modulation": 0.0,
            "_ust_pbs": "",
            "_ust_pbw": "",
            "_ust_pby": "",
            "_ust_pbm": "",
            "_ust_intensity": 120.0,
        }

        note = NoteEvent.from_dict(note_dict)

        # _ust_* が動的属性として復元されていること
        self.assertEqual(getattr(note, "_ust_tempo", None), 170.0)
        self.assertEqual(getattr(note, "_ust_flags", None), "g-5B50")
        self.assertEqual(getattr(note, "_ust_intensity", None), 120.0)

        # to_dict() で _ust_* が再出力されること（往復）
        roundtrip = note.to_dict()
        self.assertEqual(roundtrip.get("_ust_tempo"), 170.0)
        self.assertEqual(roundtrip.get("_ust_flags"), "g-5B50")
        self.assertEqual(roundtrip.get("_ust_intensity"), 120.0)

        # 再構築しても同じ値が復元されること
        note2 = NoteEvent.from_dict(roundtrip)
        self.assertEqual(getattr(note2, "_ust_tempo", None), 170.0)


    def test_rest_sections_do_not_create_nodes_and_keep_absolute_timing(self):
        """Rest/breath sections occupy time but must not appear as piano-roll notes."""
        from modules.data.ust_parser import UstNote, UstProject

        project = UstProject(
            tempo=120.0,
            notes=[
                UstNote(index=0, length=480, lyric="あ", note_num=60, tempo=120.0),
                UstNote(index=1, length=240, lyric="R", note_num=60, tempo=120.0),
                UstNote(index=2, length=240, lyric="休符", note_num=60, tempo=120.0),
                UstNote(index=3, length=120, lyric="br1", note_num=60, tempo=120.0),
                UstNote(index=4, length=480, lyric="い", note_num=62, tempo=120.0),
            ],
        )

        notes = UstConverter.to_note_dicts(project)

        self.assertEqual([note["lyric"] for note in notes], ["あ", "い"])
        self.assertAlmostEqual(notes[0]["start_time"], 0.0, places=6)
        # 480 + 240 + 240 + 120 ticks = 2.25 beats at 120 BPM.
        self.assertAlmostEqual(notes[1]["start_time"], 1.125, places=6)

    def test_ust_rest_aliases_are_recognized(self):
        """Common UTAU rest and breath aliases are not treated as voiced nodes."""
        from modules.data.ust_parser import UstNote

        for lyric in ("R", "r_", "r_0", "[r]", "null", "pau", "sil", "br", "br12",
                      "休", "休符", "息", "吸", "吸気", "息吸い", "_br2",
                      "・", "-", "ー", "~", "っ", "ッ", "_っ", "_ッ", "っ_", "ッ_"):
            with self.subTest(lyric=lyric):
                note = UstNote(
                    index=0, length=120, lyric=lyric, note_num=60, tempo=120.0
                )
                self.assertTrue(note.is_rest)

    def test_ust_tie_extends_previous_node_and_merges_portamento(self):
        """Lyric='+' is a continuation, not an extra displayed node."""
        from modules.data.ust_parser import UstNote, UstProject, UstVibratoParams

        project = UstProject(
            tempo=120.0,
            flags="g-5",
            notes=[
                UstNote(
                    index=0, length=480, lyric="あ", note_num=60, tempo=120.0,
                    pbs="0;0", pbw="50", pby="10", pbm="s,j",
                ),
                UstNote(
                    index=1, length=480, lyric="+", note_num=60, tempo=120.0,
                    intensity=135.0, modulation=24.0,
                    flags="g+5", flags_present=True,
                    pbs="-25;50", pbw="50", pby="0", pbm="r,s",
                    vibrato=UstVibratoParams(
                        length=75.0, cycle=180.0, depth=42.0,
                        fade_in=10.0, fade_out=15.0, phase=5.0, height=2.0,
                    ),
                    pre_utterance=18.0, overlap=7.0,
                ),
                UstNote(index=2, length=240, lyric="+", note_num=60, tempo=120.0),
                UstNote(index=3, length=240, lyric="い", note_num=62, tempo=120.0),
            ],
        )

        notes = UstConverter.to_note_dicts(project)

        self.assertEqual([note["lyric"] for note in notes], ["あ", "い"])
        self.assertAlmostEqual(notes[0]["duration"], 1.25, places=6)
        self.assertAlmostEqual(notes[1]["start_time"], 1.25, places=6)
        self.assertEqual(notes[0]["_ust_pbs"], "0;0")
        self.assertEqual(notes[0]["_ust_pbw"], "50,425,50")
        self.assertEqual(notes[0]["_ust_pby"], "10,50,0")
        self.assertEqual(notes[0]["_ust_pbm"], "s,j,r,s")
        self.assertAlmostEqual(notes[0]["_ust_base_duration"], 0.5)
        self.assertEqual(
            notes[0]["_ust_base_portamento"],
            {"pbs": "0;0", "pbw": "50", "pby": "10", "pbm": "s,j"},
        )
        tie = notes[0]["_ust_tie_sections"][0]
        self.assertEqual(tie["length"], 480)
        self.assertAlmostEqual(tie["tempo"], 120.0)
        self.assertAlmostEqual(tie["intensity"], 135.0)
        self.assertAlmostEqual(tie["modulation"], 24.0)
        self.assertEqual(tie["flags"], "g+5")
        self.assertTrue(tie["flags_present"])
        self.assertEqual(tie["effective_flags"], "g+5")
        self.assertEqual(tie["pbs"], "-25;50")
        self.assertEqual(tie["pbw"], "50")
        self.assertEqual(tie["pby"], "0")
        self.assertEqual(tie["pbm"], "r,s")
        self.assertEqual(tie["vibrato"]["cycle"], 180.0)
        self.assertAlmostEqual(tie["pre_utterance"], 18.0)
        self.assertAlmostEqual(tie["overlap"], 7.0)
        second_tie = notes[0]["_ust_tie_sections"][1]
        self.assertFalse(second_tie["flags_present"])
        self.assertEqual(second_tie["effective_flags"], "g-5")

        # Both the base duration and continuation sections survive NoteEvent
        # persistence, because UST metadata is stored as serializable extras.
        from modules.data.data_models import NoteEvent
        restored = NoteEvent.from_dict(notes[0]).to_dict()
        self.assertEqual(
            restored["_ust_tie_sections"], notes[0]["_ust_tie_sections"]
        )
        self.assertAlmostEqual(restored["_ust_base_duration"], 0.5)

    def test_leading_ust_tie_keeps_timeline_position_without_creating_node(self):
        """A malformed/leading '+' section is skipped but still consumes its duration."""
        from modules.data.ust_parser import UstNote, UstProject

        project = UstProject(
            tempo=120.0,
            notes=[
                UstNote(index=0, length=240, lyric="+", note_num=60, tempo=120.0),
                UstNote(index=1, length=480, lyric="あ", note_num=60, tempo=120.0),
            ],
        )

        notes = UstConverter.to_note_dicts(project)

        self.assertEqual(len(notes), 1)
        self.assertAlmostEqual(notes[0]["start_time"], 0.25, places=6)

    def test_ust_tie_after_rest_does_not_extend_previous_note(self):
        """A '+' after silence has no adjacent voiced note to continue."""
        from modules.data.ust_parser import UstNote, UstProject

        project = UstProject(
            tempo=120.0,
            notes=[
                UstNote(index=0, length=480, lyric="あ", note_num=60, tempo=120.0),
                UstNote(index=1, length=240, lyric="R", note_num=60, tempo=120.0),
                UstNote(index=2, length=480, lyric="+", note_num=60, tempo=120.0),
                UstNote(index=3, length=480, lyric="い", note_num=62, tempo=120.0),
            ],
        )

        notes = UstConverter.to_note_dicts(project)

        self.assertEqual([note["lyric"] for note in notes], ["あ", "い"])
        self.assertAlmostEqual(notes[0]["duration"], 0.5, places=6)
        self.assertAlmostEqual(notes[1]["start_time"], 1.25, places=6)
        self.assertNotIn("_ust_tie_sections", notes[0])

    def test_trailing_ust_rest_duration_is_kept_on_last_display_node(self):
        from modules.data.data_models import NoteEvent
        from modules.data.ust_parser import UstNote, UstProject

        project = UstProject(
            tempo=120.0,
            notes=[
                UstNote(index=0, length=480, lyric="あ", note_num=60, tempo=120.0),
                UstNote(index=1, length=240, lyric="R", note_num=60, tempo=120.0),
            ],
        )

        notes = UstConverter.to_note_dicts(project)

        self.assertEqual(len(notes), 1)
        self.assertAlmostEqual(
            notes[0]["_ust_trailing_rest_duration_sec"], 0.25, places=6
        )
        restored = NoteEvent.from_dict(notes[0]).to_dict()
        self.assertAlmostEqual(
            restored["_ust_trailing_rest_duration_sec"], 0.25, places=6
        )

    def test_default_portamento_start_fills_pbs_y_when_pby_missing(self):
        """修正A: PBWあり・PBY空欄・PBSに;無しなら前ノートとの音程差×10をPBS;yへ補完する。"""
        project = UstParser()._parse([
            "[#SETTING]",
            "Tempo=120",
            "[#0000]",
            "Length=480",
            "Lyric=あ",
            "NoteNum=72",
            "[#0001]",
            "Length=480",
            "Lyric=か",
            "NoteNum=74",
            "PBS=-29",
            "PBW=56",
            "[#0002]",
            "Length=480",
            "Lyric=き",
            "NoteNum=74",
            "PBS=-29",
            "PBW=56",
            "[#0003]",
            "Length=480",
            "Lyric=く",
            "NoteNum=76",
            "PBS=-29",
            "PBW=56",
            "PBY=15",
            "[#0004]",
            "Length=240",
            "Lyric=R",
            "NoteNum=60",
            "[#0005]",
            "Length=480",
            "Lyric=け",
            "NoteNum=79",
            "PBS=-29",
            "PBW=56",
            "[#TRACKEND]",
        ])
        dicts = UstConverter.to_note_dicts(project)
        self.assertEqual(dicts[1]["_ust_pbs"], "-29;-20")
        self.assertEqual(dicts[2]["_ust_pbs"], "-29")
        self.assertEqual(dicts[3]["_ust_pbs"], "-29")
        self.assertEqual(dicts[4]["_ust_pbs"], "-29")

    def test_build_ust_control_points_short_note_stays_monotonic(self):
        """duration_ms < PBW終端時刻でも制御点時刻が逆行しない。"""
        pts, _shapes, pbs_ms = UstConverter._build_ust_control_points(
            "-29;-20", "56", "", "", 20.0
        )
        self.assertEqual(pbs_ms, -29.0)
        self.assertEqual(pts, [(-29.0, -2.0), (27.0, 0.0)])

    def test_build_portamento_curve_pre_bite_and_preutterance_padding(self):
        """修正Bの先行食い込みと PreUtterance lead_frames 負時間パディングを検証する。"""
        from modules.audio.vo_se_engine_patch import build_portamento_curve

        note0 = {
            "note_number": 72,
            "duration": 0.5,
            "_ust_tempo": 120.0,
            "_ust_pbs": "",
            "_ust_pbw": "",
            "_ust_pby": "",
            "_ust_pbm": "",
        }
        note1 = {
            "note_number": 74,
            "duration": 0.5,
            "_ust_tempo": 120.0,
            "_ust_pbs": "-29;-20",
            "_ust_pbw": "56",
            "_ust_pby": "",
            "_ust_pbm": "",
        }
        # Note 0 tail gets Note 1's pre-bite (-29ms..-1ms -> up to ~+96.4 cents at 500ms)
        curve0 = build_portamento_curve(note0, resolution=101, next_note=note1)
        assert curve0 is not None
        self.assertEqual(len(curve0), 101)
        self.assertAlmostEqual(float(curve0[0]), 0.0, places=3)
        self.assertGreater(float(curve0[-1]), 90.0)

        # Note 1 with PreUtterance=50ms -> lead_frames=10, total=111 frames
        curve1 = build_portamento_curve(
            note1, resolution=101, preutterance_ms=50.0
        )
        assert curve1 is not None
        self.assertEqual(len(curve1), 111)
        # j=0 is -50ms (clamped to PBS start = -200 cents)
        self.assertAlmostEqual(float(curve1[0]), -200.0, places=2)
        # j=10 is t=0ms (note boundary): around -96.4 cents (27/56 remaining of -200)
        self.assertLess(float(curve1[10]), -80.0)
        self.assertGreater(float(curve1[10]), -115.0)
        # j=17 is t=+35ms (> +27ms): settled at 0 cents
        self.assertAlmostEqual(float(curve1[17]), 0.0, places=2)

        # CVVC vc segment evaluating Note 1 during [-50ms, 0ms)
        vc_curve = build_portamento_curve(
            note1, resolution=11, preutterance_ms=0.0, time_offset_ms=-50.0
        )
        assert vc_curve is not None
        self.assertAlmostEqual(float(vc_curve[0]), -200.0, places=2)
        self.assertLess(float(vc_curve[-1]), -80.0)

    def test_has_explicit_ust_portamento_parity(self):
        """Fix 5: Python/Web 間で明示的 PBS/PBW/PBY 判定を統一しプレースホルダを除外する。"""
        from modules.data.ust_parser import has_explicit_ust_portamento, UstNote
        from modules.audio.vo_se_engine_patch import build_portamento_curve

        # Placeholder defaults are NOT explicit
        self.assertFalse(has_explicit_ust_portamento({"_ust_pbs": "0;0", "_ust_pbw": "50", "_ust_pby": "0"}))
        self.assertFalse(has_explicit_ust_portamento({"_ust_pbs": "", "_ust_pbw": "", "_ust_pby": ""}))
        self.assertFalse(has_explicit_ust_portamento(UstNote(index=0, length=480, lyric="あ", note_num=60, tempo=120.0, pbs="0;0", pbw="50", pby="0")))
        self.assertFalse(has_explicit_ust_portamento({
            "_ust_pbs": "0;0", "_ust_pbw": "50", "_ust_pby": "0",
            "_ust_has_pbs": True, "_ust_has_pbw": True, "_ust_has_pby": True,
        }))

        # Real curve data is preserved, including when its UST key-presence flags are set.
        self.assertTrue(has_explicit_ust_portamento({"_ust_pbs": "-29;-20", "_ust_pbw": "56", "_ust_pby": "", "_ust_has_pbs": True, "_ust_has_pbw": True, "_ust_has_pby": True}))
        self.assertTrue(has_explicit_ust_portamento({"_ust_pbs": "0;0", "_ust_pbw": "", "_ust_pby": "15"}))

        # build_portamento_curve ignores placeholder ('0;0', '50', '0')
        placeholder_note = {
            "note_number": 60,
            "duration": 0.5,
            "_ust_tempo": 120.0,
            "_ust_pbs": "0;0",
            "_ust_pbw": "50",
            "_ust_pby": "0",
            "_ust_pbm": "",
        }
        self.assertIsNone(build_portamento_curve(placeholder_note, resolution=101))


if __name__ == "__main__":
    unittest.main()
