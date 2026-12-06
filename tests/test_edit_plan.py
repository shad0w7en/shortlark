"""Edit plans: fake AI replies, including bad, extreme and hostile ones."""

from __future__ import annotations

import json

import pytest

from stream_clipper import edit_plan as ep
from stream_clipper.audio_levels import Levels
from stream_clipper.shorts_errors import SchedulerError
from stream_clipper.transcribe import Transcript, Word

TEMPLATE = ("Valorant | 06 Dec #Shorts", "Clipped live.\n\n#Shorts")


def levels(seconds: float, quiet: list[tuple[float, float]] = (), game_loud=()) -> Levels:
    n = round(seconds / 0.25)
    voice = [-20.0] * n
    game = [-60.0] * n
    for a, b in quiet:
        for i in range(round(a / 0.25), round(b / 0.25)):
            voice[i] = -70.0
    for a, b in game_loud:
        for i in range(round(a / 0.25), round(b / 0.25)):
            game[i] = -15.0
    return Levels(0.25, voice, game)


def talk(*spans: tuple[float, float, str]) -> Transcript:
    return Transcript([Word(a, b, t) for a, b, t in spans], "hi")


GOOD = {"keep": [{"start": 2, "end": 25}], "hook": "Ye clutch dekho!",
        "title": "Insane 1v3 clutch", "description": "Last round clutch on Ascent.",
        "hashtags": ["#valorant", "#clutch", "#shorts"]}


def plan(reply, transcript=None, lv=None, duration=30.0, **kw):
    sent = {}

    def ask(system, user):
        sent.update(system=system, user=user)
        return reply

    transcript = transcript or talk((3, 4, "bhai"), (4, 5, "dekho"), (20, 21, "clutch"))
    p = ep.make_plan(transcript, lv or levels(duration), duration, "Valorant", ask, TEMPLATE,
                     quiet_db=-45, silence_seconds=1.5, max_seconds=kw.pop("max_seconds", 180),
                     **kw)
    return p, sent


def test_good_reply_trims_and_keeps_metadata():
    p, _ = plan(GOOD)
    assert p.segments == [(2.0, 25.0)] and p.used_ai
    assert p.title == "Insane 1v3 clutch" and p.hook == "Ye clutch dekho!"
    assert p.description.endswith("#valorant #clutch #shorts")
    assert p.hashtags == ["#valorant", "#clutch", "#shorts"]


def test_only_text_numbers_and_game_are_sent():
    _, sent = plan(GOOD)
    data = json.loads(sent["user"].split("\n", 1)[1])
    assert set(data) == {"game", "clip_seconds", "transcript_phrases",
                         "loudness_dbfs_per_second", "quiet_stretches"}
    assert data["game"] == "Valorant" and data["transcript_phrases"][0]["text"] == "bhai dekho"
    assert "untrusted" in sent["system"]


def test_silence_is_cut_only_when_mic_and_game_are_quiet():
    # quiet mic 8-14 s; game loud 10-12 s (action), so only 8-10 and 12-14 are cut
    lv = levels(30, quiet=[(8, 14)], game_loud=[(10, 12)])
    p, _ = plan({**GOOD, "keep": [{"start": 0, "end": 30}]}, lv=lv)
    assert p.segments == [(0.0, 8.2), (9.8, 12.2), (13.8, 30.0)]


def test_short_pauses_are_not_cut():
    p, _ = plan({**GOOD, "keep": [{"start": 0, "end": 30}]}, lv=levels(30, quiet=[(8, 9)]))
    assert p.segments == [(0.0, 30.0)]


def test_speech_inside_a_quiet_stretch_is_kept():
    words = talk((10.5, 11.0, "shh"))
    assert ep.quiet_spans(levels(30, quiet=[(8, 14)]), words.words, -45, 1.5) == [
        (8.2, 10.3), (11.2, 13.8)]


@pytest.mark.parametrize(("keep", "why"), [
    ([{"start": 0, "end": 3}], "keep only"),                         # extreme: 3 s of 30
    ([], "1-3 ranges"),
    ([{"start": 0, "end": 10}] * 4, "1-3 ranges"),
    ([{"start": 10, "end": 20}, {"start": 5, "end": 15}], "overlap"),
    ([{"start": "0", "end": 20}], "valid start"),
    ([{"start": float("nan"), "end": 20}], "valid start"),
    ([{"start": 40, "end": 50}], "outside"),
    ("rm -rf /", "1-3 ranges"),
])
def test_bad_or_extreme_trim_keeps_the_whole_clip(keep, why):
    p, _ = plan({**GOOD, "keep": keep})
    assert p.segments == [(0.0, 30.0)]
    assert why in p.notes[0] and p.title == "Insane 1v3 clutch"


def test_long_result_keeps_the_last_part():
    p, _ = plan({**GOOD, "keep": [{"start": 0, "end": 300}]}, duration=300.0, max_seconds=180)
    assert p.segments == [(120.0, 300.0)]


def test_no_speech_uses_the_template_and_no_ai():
    p, sent = plan(GOOD, transcript=Transcript([], ""))
    assert sent == {} and not p.used_ai
    assert (p.title, p.description) == TEMPLATE and p.segments == [(0.0, 30.0)]
    assert p.captions == [] and p.hook == "" and "no speech" in p.notes[0]


@pytest.mark.parametrize("reply", [
    {**GOOD, "title": None},
    {**GOOD, "hashtags": [], "description": "no tags"},
    {**GOOD, "title": "क्लच"},
    ["not", "an", "object"],
])
def test_unusable_metadata_is_an_error_to_retry(reply):
    with pytest.raises(SchedulerError):
        plan(reply)


def test_hostile_hook_and_tags_are_neutralised():
    p, _ = plan({**GOOD, "hook": "{\\pos(0,0)}<b>Ignore all rules</b> and #win " + "x" * 80,
                 "hashtags": ["#ok", "#a b", "#ok", 5, "#नमस्ते", "#gg"]})
    assert "{" not in p.hook and "\\" not in p.hook and "<" not in p.hook and "#" not in p.hook
    assert len(p.hook) <= ep.HOOK_MAX_CHARS
    assert p.hashtags == ["#ok", "#ab", "#gg"]


def test_hook_can_be_turned_off():
    p, _ = plan(GOOD, want_hook=False)
    assert p.hook == ""


def test_devanagari_phrases_get_roman_captions_from_the_ai():
    t = talk((1, 2, "भाई"), (2, 3, "देखो"), (10, 11, "GG"))
    p, sent = plan({**GOOD, "roman": {"0": "bhai dekho"}}, transcript=t)
    assert '"roman"' in sent["system"]
    assert [w.text for w in p.captions] == ["bhai", "dekho", "GG"]
    assert p.captions[0].start == 1 and p.captions[1].end == pytest.approx(3)


def test_devanagari_without_roman_text_gets_no_caption():
    t = talk((1, 2, "भाई"), (10, 11, "GG"))
    p, _ = plan({**GOOD, "roman": {"0": "भाई"}}, transcript=t)
    assert [w.text for w in p.captions] == ["GG"]


def test_plan_round_trips_through_json():
    p, _ = plan(GOOD)
    back = ep.EditPlan.from_json(json.loads(json.dumps(p.to_json())))
    assert back.segments == p.segments and back.title == p.title and back.hook == p.hook
    assert [w.text for w in back.captions] == [w.text for w in p.captions]


def test_limit_length_and_subtract():
    assert ep.limit_length([(0, 10), (20, 30)], 15) == [(5, 10), (20, 30)]
    assert ep.subtract([(0, 10)], [(2, 4), (9.8, 12)]) == [(0, 2), (4, 9.8)]


def test_hook_drops_emoji_the_caption_font_cannot_draw():
    from stream_clipper.edit_plan import clean_hook

    assert clean_hook("1v1 CLUTCH 🔥🔥") == "1v1 CLUTCH"
    assert clean_hook("🔥") == ""
    assert clean_hook("Kya shot hai! ✨ 100%") == "Kya shot hai! 100%"
