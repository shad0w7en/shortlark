"""Titles, descriptions and tags that YouTube will accept.

Template fields: {time} {date} {datetime} {tz} {scene} {game} {hook} {n} {weekday}
"Smart" parts: the game is looked up from the scene name, an optional hook rotates per
clip, and everything is trimmed to YouTube's limits (title 100 chars without < or >,
description 5000 bytes, tags 500 chars) so uploads don't fail with invalidTitle/invalidTags.
"""

from __future__ import annotations

import re
import string
from dataclasses import dataclass
from datetime import datetime

from stream_clipper.config import YouTubeConfig

TITLE_MAX = 100
DESC_MAX_BYTES = 5000
TAGS_MAX_CHARS = 500


@dataclass
class Metadata:
    title: str
    description: str
    tags: list[str]


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _clean(text: str) -> str:
    return text.replace("<", "").replace(">", "")


def _fit_title(title: str) -> str:
    title = re.sub(r"\s+", " ", _clean(title)).strip(" |-–")
    if len(title) <= TITLE_MAX:
        return title or "Stream clip"
    cut = title[: TITLE_MAX - 1].rsplit(" ", 1)[0]
    return (cut or title[: TITLE_MAX - 1]) + "…"


def _fit_desc(desc: str) -> str:
    desc = _clean(desc)
    data = desc.encode("utf-8")
    if len(data) <= DESC_MAX_BYTES:
        return desc
    return data[:DESC_MAX_BYTES].decode("utf-8", errors="ignore")


def _fit_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    total = 0
    for t in tags:
        t = _clean(t).replace(",", " ").strip()
        if not t or t.lower() in {x.lower() for x in out}:
            continue
        cost = len(t) + (2 if " " in t else 0) + (1 if out else 0)
        if total + cost > TAGS_MAX_CHARS:
            break
        out.append(t)
        total += cost
    return out


def game_for_scene(cfg: YouTubeConfig, scene: str | None) -> str:
    if scene and scene in cfg.scene_games:
        return cfg.scene_games[scene]
    if cfg.default_game:
        return cfg.default_game
    return scene or "Stream"


def build_metadata(
    cfg: YouTubeConfig, when: datetime, scene: str | None, clip_number: int = 1,
) -> Metadata:
    game = game_for_scene(cfg, scene)
    hook = cfg.title_hooks[(clip_number - 1) % len(cfg.title_hooks)] if cfg.title_hooks else ""
    fields = _SafeDict(
        time=when.strftime("%I:%M %p").lstrip("0"),
        date=when.strftime("%d %b %Y"),
        datetime=when.strftime("%Y-%m-%d %H:%M"),
        weekday=when.strftime("%A"),
        tz=when.tzname() or "",
        scene=scene or "",
        game=game,
        hook=hook,
        n=str(clip_number),
    )
    fmt = string.Formatter()
    title = fmt.vformat(cfg.title_template, (), fields)
    desc = fmt.vformat(cfg.description_template.replace("\\n", "\n"), (), fields)
    tags = [*cfg.tags]
    if game and game != "Stream":
        tags.append(game)
    return Metadata(_fit_title(title), _fit_desc(desc), _fit_tags(tags))
