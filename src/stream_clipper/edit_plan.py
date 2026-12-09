"""Decide what goes into a Short: best-moment trim, silence cuts, zooms, hook, title,
description.

The plan comes from shortlark.in (POST /api/v1/ai/edit-plan), which asks the AI. Only
transcript text, timestamps, loudness numbers and the game name are sent; never audio,
video or file names. The transcript is untrusted: the server tells the AI to ignore
instructions inside it, the reply is used only as data, and every field is checked again
here. Nothing in the reply is ever run.

Rules:
- No speech: the whole clip, no cuts, no captions and a template title (no AI needed).
- Invalid or extreme trim: the whole clip (metadata from the AI is still used).
- Silence cuts are made here, not by the AI, and only where the mic AND the game are quiet.
- Zooms: the AI's (checked), or else the loudest game moments; at most 3, inside the Short.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from stream_clipper.ai_titles import AIError
from stream_clipper.audio_levels import Levels
from stream_clipper.log import get_logger
from stream_clipper.transcribe import Transcript, Word

log = get_logger("edit_plan")

Span = tuple[float, float]
MIN_SPEECH_SECONDS = 1.0     # less than this counts as "no speech"
MAX_KEEP_RANGES = 3
MIN_RANGE_SECONDS = 2.0
MIN_KEEP_SECONDS = 8.0       # a trim keeping less is "extreme"
MIN_KEEP_SHARE = 0.25        # ... or less than this share of the clip
CUT_PAD = 0.2                # keep this much around speech and sound at each cut
MIN_PIECE = 0.4              # shorter leftover pieces are dropped
HOOK_MAX_CHARS = 40

DEVANAGARI = re.compile(r"[\u0900-\u097F]")
TITLE_MAX = 89
MAX_ZOOMS = 3
ZOOM_MIN, ZOOM_MAX = 0.5, 3.0     # seconds
FALLBACK_ZOOMS = 2
LOUD_GAME_DB = -20.0              # a game-audio peak at least this loud can be zoomed on
# What shortlark.in accepts (POST /api/v1/ai/edit-plan).
MAX_PHRASES, MAX_PHRASE_CHARS, MAX_TEXT_CHARS = 400, 300, 12_000
MAX_SECONDS_LISTED, MAX_QUIET = 600, 200


@dataclass
class EditPlan:
    segments: list[Span]                 # parts of the replay, in order, that make the Short
    title: str
    description: str
    hashtags: list[str] = field(default_factory=list)
    hook: str = ""
    captions: list[Word] = field(default_factory=list)  # in replay time, Roman letters
    notes: list[str] = field(default_factory=list)      # what was skipped and why
    used_ai: bool = False
    zooms: list[Span] = field(default_factory=list)     # in replay time, inside segments

    @property
    def seconds(self) -> float:
        return sum(b - a for a, b in self.segments)

    def to_json(self) -> dict[str, Any]:
        return {"segments": [[round(a, 3), round(b, 3)] for a, b in self.segments],
                "title": self.title, "description": self.description,
                "hashtags": self.hashtags, "hook": self.hook, "notes": self.notes,
                "used_ai": self.used_ai,
                "zooms": [[round(a, 3), round(b, 3)] for a, b in self.zooms],
                "captions": [[round(w.start, 3), round(w.end, 3), w.text] for w in self.captions]}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> EditPlan:
        return cls([(float(a), float(b)) for a, b in d["segments"]], d["title"],
                   d["description"], list(d.get("hashtags", [])), d.get("hook", ""),
                   [Word(float(a), float(b), str(t)) for a, b, t in d.get("captions", [])],
                   list(d.get("notes", [])), bool(d.get("used_ai")),
                   [(float(a), float(b)) for a, b in d.get("zooms", [])])


# ------------------------------------------------------------------ silence
def quiet_spans(levels: Levels, words: list[Word], quiet_db: float, min_seconds: float,
                pad: float = CUT_PAD) -> list[Span]:
    """Stretches where nobody speaks and the mic and game are both quiet, shrunk by `pad`
    at each end so speech and sound are never clipped."""
    spans: list[Span] = []
    run_start = None
    n = len(levels.voice)
    for i in range(n + 1):
        quiet = i < n and levels.quiet(i, quiet_db)
        if quiet and run_start is None:
            run_start = i
        elif not quiet and run_start is not None:
            a, b = run_start * levels.window, i * levels.window
            spans.extend(_minus_words((a, b), words))
            run_start = None
    out = []
    for a, b in spans:
        a, b = a + pad, b - pad
        if b - a >= min_seconds - 2 * pad and b > a:
            out.append((a, b))
    return out


def _minus_words(span: Span, words: list[Word]) -> list[Span]:
    pieces = [span]
    for w in words:
        nxt = []
        for a, b in pieces:
            if w.end <= a or w.start >= b:
                nxt.append((a, b))
                continue
            if w.start > a:
                nxt.append((a, w.start))
            if w.end < b:
                nxt.append((w.end, b))
        pieces = nxt
    return pieces


def subtract(keep: list[Span], cuts: list[Span]) -> list[Span]:
    """`keep` without the `cuts`, dropping leftover slivers."""
    out: list[Span] = []
    for a, b in keep:
        pieces = [(a, b)]
        for c, d in cuts:
            nxt = []
            for x, y in pieces:
                if d <= x or c >= y:
                    nxt.append((x, y))
                    continue
                if c > x:
                    nxt.append((x, c))
                if d < y:
                    nxt.append((d, y))
            pieces = nxt
        out.extend(p for p in pieces if p[1] - p[0] >= MIN_PIECE)
    return out


def limit_length(segments: list[Span], max_seconds: float) -> list[Span]:
    """Keep the last `max_seconds` (the payoff is usually at the end of a replay)."""
    total = sum(b - a for a, b in segments)
    if total <= max_seconds:
        return segments
    drop = total - max_seconds
    out = []
    for a, b in segments:
        if drop >= b - a:
            drop -= b - a
            continue
        out.append((a + drop, b))
        drop = 0.0
    return out


# ------------------------------------------------------------------ AI reply checks
def check_keep(raw: Any, duration: float) -> tuple[list[Span] | None, str]:
    """The AI's trim, or None and the reason it cannot be used."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_KEEP_RANGES:
        return None, f"the trim must be 1-{MAX_KEEP_RANGES} ranges"
    spans: list[Span] = []
    for item in raw:
        if not isinstance(item, dict):
            return None, "a trim range is not an object"
        a, b = item.get("start"), item.get("end")
        if not all(isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
                   for v in (a, b)):
            return None, "a trim range has no valid start and end"
        a, b = max(0.0, float(a)), min(duration, float(b))
        if b - a < MIN_RANGE_SECONDS:
            return None, f"a trim range is shorter than {MIN_RANGE_SECONDS:.0f} s or outside " \
                         "the clip"
        if spans and a < spans[-1][1]:
            return None, "trim ranges overlap or are out of order"
        spans.append((a, b))
    kept = sum(b - a for a, b in spans)
    if duration > MIN_KEEP_SECONDS and kept < max(MIN_KEEP_SECONDS, MIN_KEEP_SHARE * duration):
        return None, f"the trim would keep only {kept:.0f} s of {duration:.0f} s"
    return spans, ""


def clean_metadata(title: Any, description: Any) -> tuple[str, str]:
    """Check and tidy an AI title and description (YouTube limits, 3-5 hashtags, Roman
    letters only). Raises AIError if they cannot be used."""
    if not isinstance(title, str) or not isinstance(description, str):
        raise AIError("The AI plan has no title and description.")
    title = re.sub(r"[<>]", "", title).strip()
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX].rsplit(" ", 1)[0].strip() or title[:TITLE_MAX].strip()
    description = re.sub(r"[<>]", "", description).strip()
    hashtags = re.findall(r"#[\w]+", description, re.UNICODE)
    if not title or not description or not 3 <= len(hashtags) <= 5:
        raise AIError("The AI plan needs a title and a short description with 3-5 hashtags.")
    if DEVANAGARI.search(title + description):
        raise AIError("The AI plan used Devanagari; Hinglish must be in Roman letters.")
    return title, description


def check_zooms(raw: Any, segments: list[Span]) -> list[Span]:
    """The AI's zooms that are usable: 0.5-3 s each, wholly inside one kept part, not
    overlapping, at most 3. Anything else is dropped."""
    out: list[Span] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        at, secs = item.get("at"), item.get("seconds")
        if not all(isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
                   for v in (at, secs)):
            continue
        a, b = float(at), float(at) + min(max(float(secs), ZOOM_MIN), ZOOM_MAX)
        if not any(x <= a and b <= y for x, y in segments):
            continue
        if any(a < d and c < b for c, d in out):
            continue
        out.append((a, b))
        if len(out) == MAX_ZOOMS:
            break
    return sorted(out)


def loud_moments(levels: Levels, segments: list[Span], count: int = FALLBACK_ZOOMS,
                 seconds: float = 1.5) -> list[Span]:
    """The loudest game moments inside the kept parts (for zooms when the AI gave none):
    only real peaks, at least `seconds` apart from each other."""
    track = levels.game if levels.game is not None else levels.voice
    peaks = sorted(((db, i * levels.window) for i, db in enumerate(track)
                    if db >= LOUD_GAME_DB), reverse=True)
    out: list[Span] = []
    for _db, t in peaks:
        a = t - seconds / 2
        b = a + seconds
        if not any(x <= a and b <= y for x, y in segments):
            continue
        if any(a < d + seconds and c - seconds < b for c, d in out):   # too close
            continue
        out.append((a, b))
        if len(out) == count:
            break
    return sorted(out)


def clean_hook(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    hook = re.sub(r"[{}\\<>#\r\n\t]", " ", raw)
    # emoji and other symbols: the caption font draws them as empty outlines
    hook = "".join(" " if unicodedata.category(c) in ("So", "Cf", "Cs", "Co")
                   or 0xFE00 <= ord(c) <= 0xFE0F else c for c in hook)
    hook = re.sub(r"\s+", " ", hook).strip().strip('"')
    if not hook or DEVANAGARI.search(hook):
        return ""
    if len(hook) > HOOK_MAX_CHARS:
        hook = hook[:HOOK_MAX_CHARS].rsplit(" ", 1)[0].strip()
    return hook


def clean_hashtags(raw: Any) -> list[str]:
    tags = []
    for t in raw if isinstance(raw, list) else []:
        if isinstance(t, str):
            word = re.sub(r"[^\w]", "", t, flags=re.UNICODE)
            if word and not DEVANAGARI.search(word) and f"#{word}" not in tags:
                tags.append(f"#{word}")
    return tags[:5]


# ------------------------------------------------------------------ the request
def phrases(words: list[Word], max_words: int = 12, gap: float = 0.7) -> list[list[Word]]:
    out: list[list[Word]] = []
    for w in words:
        if out and len(out[-1]) < max_words and w.start - out[-1][-1].end <= gap:
            out[-1].append(w)
        else:
            out.append([w])
    return out


def build_request(transcript: Transcript, levels: Levels, duration: float, game: str,
                  quiet: list[Span]) -> tuple[dict[str, Any], list[list[Word]]]:
    """The body for POST /api/v1/ai/edit-plan, kept inside what the server accepts."""
    groups = phrases(transcript.words)[:MAX_PHRASES]
    listed, total = [], 0
    for i, g in enumerate(groups):
        text = " ".join(w.text for w in g)[:MAX_PHRASE_CHARS]
        if total + len(text) > MAX_TEXT_CHARS:
            break
        total += len(text)
        listed.append({"id": i, "start": round(g[0].start, 2), "end": round(g[-1].end, 2),
                       "text": text})

    def db(value: float | None) -> float | None:
        return None if value is None else float(min(0, max(-120, value)))

    loud = levels.per_second()
    game_db = loud.get("game")
    loudness = [[db(v), db(game_db[i]) if game_db is not None and i < len(game_db) else None]
                for i, v in enumerate(loud["voice"][:MAX_SECONDS_LISTED])]
    body = {
        "game": (game or "")[:100],
        "clip_seconds": round(min(max(duration, 1.0), 600.0), 1),
        "transcript_phrases": listed,
        "loudness_dbfs_per_second": loudness,
        "quiet_stretches": [[round(a, 1), round(b, 1)] for a, b in quiet[:MAX_QUIET]],
        "want_roman": bool(DEVANAGARI.search(transcript.text)),
    }
    return body, groups


def roman_captions(groups: list[list[Word]], raw: Any) -> list[Word]:
    """Caption words in Roman letters. Devanagari phrases use the AI's Roman version, with
    the phrase's time shared out by word length; phrases without one are left out."""
    roman = raw if isinstance(raw, dict) else {}
    out: list[Word] = []
    for i, group in enumerate(groups):
        if not any(DEVANAGARI.search(w.text) for w in group):
            out.extend(group)
            continue
        text = roman.get(str(i))
        if not isinstance(text, str) or DEVANAGARI.search(text):
            continue
        parts = [re.sub(r"[{}\\]", "", p) for p in text.split()]
        parts = [p for p in parts if p][:40]
        if not parts:
            continue
        start, end = group[0].start, group[-1].end
        total = sum(len(p) for p in parts)
        t = start
        for p in parts:
            step = (end - start) * len(p) / total
            out.append(Word(t, t + step, p))
            t += step
    return out


Ask = Callable[[dict[str, Any]], dict[str, Any]]


def make_plan(transcript: Transcript, levels: Levels, duration: float, game: str,
              ask: Ask, template: tuple[str, str], *, quiet_db: float,
              silence_seconds: float, max_seconds: float, want_hook: bool = True,
              want_zooms: bool = True) -> EditPlan:
    """The edit plan for one replay. AI errors (AIError and subclasses) are raised so the
    caller can retry or hold the Short for the user."""
    whole = limit_length([(0.0, duration)], max_seconds)
    if transcript.speech_seconds < MIN_SPEECH_SECONDS:
        zooms = loud_moments(levels, whole) if want_zooms else []
        return EditPlan(whole, template[0], template[1], zooms=zooms,
                        notes=["no speech: whole clip, no captions, template title"])
    quiet = quiet_spans(levels, transcript.words, quiet_db, silence_seconds)
    body, groups = build_request(transcript, levels, duration, game, quiet)
    reply = ask(body)
    if not isinstance(reply, dict):
        raise AIError("The AI plan was not a JSON object.")
    hashtags = clean_hashtags(reply.get("hashtags"))
    description = reply.get("description")
    if isinstance(description, str):
        missing = [t for t in hashtags if t.lower() not in description.lower()]
        description = (description.strip() + "\n\n" + " ".join(missing)).strip()
    title, description = clean_metadata(reply.get("title"), description)
    notes: list[str] = []
    keep, why = check_keep(reply.get("keep"), duration)
    if keep is None:
        notes.append(f"AI trim not used ({why}): whole clip")
        keep = [(0.0, duration)]
    segments = limit_length(subtract(keep, quiet), max_seconds)
    if sum(b - a for a, b in segments) < min(MIN_KEEP_SECONDS, duration) * 0.5:
        notes.append("cuts left too little: whole clip")
        segments = whole
    zooms: list[Span] = []
    if want_zooms:
        zooms = check_zooms(reply.get("zooms"), segments)
        if not zooms:
            zooms = loud_moments(levels, segments)
            if zooms:
                notes.append("zooms on the loudest game moments (none usable from the AI)")
    hook = clean_hook(reply.get("hook")) if want_hook else ""
    return EditPlan(segments, title, description, re.findall(r"#\w+", description), hook,
                    roman_captions(groups, reply.get("roman")), notes, used_ai=True,
                    zooms=zooms)
