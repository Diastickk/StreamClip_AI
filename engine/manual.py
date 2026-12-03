"""Локальные слои ручного монтажа. Время титров относится к монтажной шкале, речи — к исходнику."""

import math
import re


def number(value, lo, hi):
    return type(value) in (int, float) and math.isfinite(value) and lo <= value <= hi


def label(text, limit):
    return isinstance(text, str) and len(text) <= limit and not any(ord(c) < 32 and c != "\n" for c in text)


def check_text_style(item):
    return (
        number(item["x"], 0, 1)
        and number(item["y"], 0, 1)
        and number(item["size"], 18, 180)
        and isinstance(item["color"], str)
        and re.fullmatch(r"#[a-fA-F0-9]{6}", item["color"])
    )


def validate_layers(clip, source_length, duration):
    error = ValueError("Проверьте время, текст и положение элементов ручного монтажа.")
    captions = clip.get("captions", [])
    if not isinstance(captions, list) or len(captions) > 100000:
        raise error
    previous = -1
    for cue in captions:
        if (
            not isinstance(cue, list)
            or len(cue) != 3
            or not number(cue[0], 0, source_length)
            or not number(cue[1], cue[0], source_length)
            or cue[1] <= cue[0]
            or cue[0] < previous
            or not label(cue[2], 500)
            or not cue[2].strip()
        ):
            raise error
        previous = cue[0]
    layers = clip.get("texts", [])
    if not isinstance(layers, list) or len(layers) > 500:
        raise error
    for layer in layers:
        if (
            not isinstance(layer, dict)
            or layer.keys() != {"start", "end", "text", "x", "y", "color", "size"}
            or not check_text_style(layer)
            or not label(layer["text"], 1000)
            or not layer["text"].strip()
            or not number(layer["start"], 0, duration)
            or not number(layer["end"], layer["start"], duration + 0.001)
            or layer["start"] >= layer["end"]
        ):
            raise error
    if "caption_style" in clip:
        style = clip["caption_style"]
        if (
            not isinstance(style, dict)
            or style.keys() != {"x", "y", "size", "color", "visible"}
            or type(style["visible"]) is not bool
            or not check_text_style(style)
        ):
            raise error


def check_view(view):
    error = ValueError("Некорректные координаты или масштаб панели.")
    if not isinstance(view, dict) or view.keys() - {"game", "avatar", "frame", "divider"}:
        raise error
    for key, v in view.items():
        if key == "divider":
            if not number(v, 0.20, 0.80):
                raise error
        elif not (
            isinstance(v, list)
            and len(v) == 3
            and number(v[0], -1, 1)
            and number(v[1], -1, 1)
            and number(v[2], 0.25, 8)
        ):
            raise error


def video_tracks(layers):
    """Validate destination geometry; source tracks share the cut-time validation with AI panels."""
    error = ValueError("Проверьте положение, размер и область источника видеослоёв.")
    if not isinstance(layers, list) or not 1 <= len(layers) <= 8:
        raise error
    tracks = []
    for layer in layers:
        if (
            not isinstance(layer, dict)
            or layer.keys() != {"name", "box", "source", "view", "fit"}
            or not label(layer["name"], 64)
            or not layer["name"].strip()
            or layer["fit"] not in ("cover", "contain")
        ):
            raise error
        box = layer["box"]
        if not isinstance(box, list) or len(box) != 4 or not all(number(v, -2, 2) for v in box):
            raise error
        x, y, w, h = box
        if (
            not 0.03999 <= w <= 2
            or not 0.03999 <= h <= 2
            or x > 0.981
            or y > 0.981
            or x + w < 0.019
            or y + h < 0.019
        ):
            raise error
        check_view({"frame": layer["view"]})
        tracks.append(layer["source"])
    return tracks


def transformed(track, adjustment):
    if not adjustment:
        return track
    dx, dy, zoom = adjustment
    result = []
    for t, l, top, r, b in track:
        w, h = min(1, (r - l) / zoom), min(1, (b - top) / zoom)
        x = min(1 - w, max(0, (l + r) / 2 + dx - w / 2))
        y = min(1 - h, max(0, (top + b) / 2 + dy - h / 2))
        result.append([t, x, y, x + w, y + h])
    return result


def carry_layers(old, new):
    """Keep source-timed corrections and constrain output-timed titles to the new duration."""
    if not old.get("manual"):
        return new
    length = sum(c["end"] - c["start"] for c in new["cuts"])
    new.update({k: old[k] for k in ("manual", "captions", "caption_style") if k in old})
    if "texts" in old:
        new["texts"] = [{**s, "end": min(s["end"], length)} for s in old["texts"] if s["start"] < length]
    return new
