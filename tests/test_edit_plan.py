"""Edit plans: the request sent to shortlark.in and fake replies, including bad, extreme
and hostile ones."""

from __future__ import annotations

import json

import pytest

from stream_clipper import edit_plan as ep
from stream_clipper.ai_titles import AIError
from stream_clipper.audio_levels import Levels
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

    def ask(body):
        sent.update(body=body)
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


def test_only_text_numbers_and_game_are_sent_as_the_contract_says():
    _, sent = plan(GOOD)
    data = sent["body"]
    assert set(data) == {"game", "clip_seconds", "transcript_phrases",
                         "loudness_dbfs_per_second", "quiet_stretches", "want_roman"}
    assert data["game"] == "Valorant" and data["clip_seconds"] == 30.0
    assert data["transcript_phrases"][0] == {"id": 0, "start": 3, "end": 5,
                                             "text": "bhai dekho"}
    assert data["want_roman"] is False
    assert all(len(pair) == 2 and -120 <= pair[0] <= 0 for pair in
               data["loudness_dbfs_per_second"])
    json.dumps(data, allow_nan=False)                     # plain JSON, no NaN


def test_the_request_stays_inside_the_server_limits():
    words = [Word(i * 0.5, i * 0.5 + 0.4, "x" * 400) for i in range(1300)]   # 650 s
    lv = Levels(0.25, [-200.0] * 2800, [5.0] * 2800)
    body, _ = ep.build_request(Transcript(words, "hi"), lv, 700.0, "G" * 300,
                               [(i, i + 0.5) for i in range(300)])
    assert len(body["game"]) == 100 and body["clip_seconds"] == 600.0
    assert len(body["transcript_phrases"]) <= 400
    assert all(len(p["text"]) <= 300 for p in body["transcript_phrases"])
    assert sum(len(p["text"]) for p in body["transcript_phrases"]) <= 12000
    assert len(body["loudness_dbfs_per_second"]) <= 600
    assert all(-120 <= v <= 0 for pair in body["loudness_dbfs_per_second"] for v in pair)
    assert len(body["quiet_stretches"]) <= 200
    assert len(json.dumps(body).encode()) < 256 * 1024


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
    with pytest.raises(AIError):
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
    assert sent["body"]["want_roman"] is True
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


# --- zooms -------------------------------------------------------------------------------

def test_the_ais_zooms_are_used_when_they_fit():
    p, _ = plan({**GOOD, "zooms": [{"at": 5, "seconds": 1.5}, {"at": 20, "seconds": 9}]})
    assert p.zooms == [(5.0, 6.5), (20.0, 23.0)]           # 9 s is shortened to 3 s


@pytest.mark.parametrize("zooms", [
    [{"at": 24.5, "seconds": 2}],                 # runs past the kept part
    [{"at": "5", "seconds": 1}],
    [{"at": float("inf"), "seconds": 1}],
    "zoom everywhere",
])
def test_unusable_zooms_fall_back_to_the_loudest_game_moments(zooms):
    lv = levels(30, game_loud=[(12, 13)])
    p, _ = plan({**GOOD, "zooms": zooms}, lv=lv)
    assert len(p.zooms) == 1 and p.zooms[0][0] <= 12.5 <= p.zooms[0][1]
    assert any("loudest" in n for n in p.notes)


def test_no_more_than_three_zooms_and_none_when_turned_off():
    many = [{"at": a, "seconds": 1} for a in (3, 6, 9, 12, 15)]
    p, _ = plan({**GOOD, "zooms": many})
    assert len(p.zooms) == 3
    p, _ = plan({**GOOD, "zooms": many}, want_zooms=False)
    assert p.zooms == []


def test_a_quiet_game_gets_no_fallback_zooms():
    p, _ = plan(GOOD)
    assert p.zooms == []


def test_no_speech_still_zooms_on_loud_moments():
    p, sent = plan(GOOD, transcript=Transcript([], ""), lv=levels(30, game_loud=[(10, 11)]))
    assert sent == {} and len(p.zooms) == 1


def test_zooms_round_trip_through_json():
    p, _ = plan({**GOOD, "zooms": [{"at": 5, "seconds": 1.5}]})
    assert ep.EditPlan.from_json(json.loads(json.dumps(p.to_json()))).zooms == p.zooms
