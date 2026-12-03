import base64
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from engine import manual


def tool(name):
    bundled = Path(os.environ.get("STREAMCLIP_MEDIA", ".")) / (name + ".exe")
    path = str(bundled.resolve()) if bundled.is_file() else shutil.which(name)
    if not path:
        raise RuntimeError(f"Для обработки требуется {name}.")
    return path


def run(name, args, *, cwd=None):
    result = subprocess.run(
        [tool(name), *map(str, args)],
        cwd=cwd,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(f"Ошибка {name}. " + " ".join(detail[-4:])[-600:])
    return result.stdout


def ffmpeg(args, cwd=None):
    return run("ffmpeg", ["-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args], cwd=cwd)


def inspect(path):
    if not Path(path).is_file():
        raise ValueError("Файл записи недоступен.")
    info = json.loads(run("ffprobe", ["-v", "error", "-show_format", "-show_streams", "-of", "json", path]))
    videos = [
        s
        for s in info["streams"]
        if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    duration = float(info["format"].get("duration") or 0)
    if not videos or not audio or not math.isfinite(duration) or duration <= 0:
        raise ValueError(
            "Для монтажа нужна запись с видеорядом, звуковой дорожкой и известной длительностью."
        )
    v = videos[0]
    aspect = v["width"] / v["height"]
    sar = (v.get("sample_aspect_ratio") or "").split(":")
    if len(sar) == 2 and all(n.isdecimal() and int(n) > 0 for n in sar):
        aspect *= int(sar[0]) / int(sar[1])
    rotation = next((s["rotation"] for s in v.get("side_data_list", []) if "rotation" in s), 0)
    if abs(rotation) % 180 == 90:
        aspect = 1 / aspect
    # VODs may contain an English default mix and a separate Russian commentary track.
    russian_audio = [s for s in audio if s.get("tags", {}).get("language", "").lower() in ("rus", "ru")]
    choices = russian_audio or audio
    selected_audio = next((s for s in choices if s.get("disposition", {}).get("default")), choices[0])
    return dict(
        duration=duration,
        width=v["width"],
        height=v["height"],
        displayAspect=aspect,
        video=v["index"],
        audio=selected_audio["index"],
        codec=v["codec_name"],
        audioCodec=selected_audio["codec_name"],
    )


def fingerprint(path):
    stat = path.stat()
    digest = hashlib.sha256(f"{stat.st_size}:{stat.st_mtime_ns}".encode())
    with path.open("rb") as source:
        for offset in (0, stat.st_size // 2, max(0, stat.st_size - 65536)):
            source.seek(offset)
            digest.update(source.read(65536))
    return digest.hexdigest()


def save(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".part") as handle:
        temp = Path(handle.name)
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def cached(path, validate):
    try:
        value = load(path)
        return value if validate(value) else None
    except (FileNotFoundError, ValueError, TypeError, KeyError, IndexError):
        return None


def transcribe(path, info, cache, model_name, device, notify, intervals=None):
    import ctranslate2
    import numpy as np
    from faster_whisper import WhisperModel
    from faster_whisper.utils import download_model

    cache.mkdir(exist_ok=True, parents=True)
    model = None
    words = []
    duration = info["duration"]
    for start in range(0, math.ceil(duration), 180):
        if intervals is not None and not any(
            c["start"] < start + 182 and c["end"] > start - 2 for c in intervals
        ):
            continue
        part = cache / f"ru-v3-{model_name}-a{info['audio']}-{start}.json"
        notify("Распознавание русской речи", 5 + round(45 * start / duration))
        previous = cached(
            part,
            lambda items: (
                isinstance(items, list)
                and all(
                    isinstance(w, list)
                    and len(w) == 3
                    and type(w[0]) in (int, float)
                    and type(w[1]) in (int, float)
                    and 0 <= w[0] < w[1] <= duration
                    and isinstance(w[2], str)
                    for w in items
                )
            ),
        )
        if previous is not None:
            words.extend(previous)
            continue
        if model is None:
            try:
                directory = download_model(model_name, local_files_only=True)
            except (OSError, ValueError):
                model_cache = str(cache.parent.parent / "models")
                try:
                    directory = download_model(model_name, local_files_only=True, cache_dir=model_cache)
                except (OSError, ValueError):
                    notify("Загрузка модели распознавания", 5)
                    directory = download_model(model_name, cache_dir=model_cache)
            use_gpu = device != "cpu" and ctranslate2.get_cuda_device_count() > 0
            try:
                model = WhisperModel(
                    directory,
                    device="cuda" if use_gpu else "cpu",
                    compute_type="float16" if use_gpu else "int8",
                )
            except RuntimeError:
                if not use_gpu:
                    raise
                model = WhisperModel(directory, device="cpu", compute_type="int8")
                use_gpu = False
        left, end = max(0, start - 2), min(duration, start + 182)
        raw = ffmpeg(
            [
                "-ss",
                left,
                "-i",
                path,
                "-t",
                end - left,
                "-map",
                f"0:{info['audio']}",
                "-ac",
                1,
                "-ar",
                16000,
                "-f",
                "s16le",
                "pipe:1",
            ]
        )
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768

        def decode():
            segments, _ = model.transcribe(
                samples,
                language="ru",
                task="transcribe",
                vad_filter=True,
                word_timestamps=True,
                beam_size=3,
                condition_on_previous_text=False,
            )
            output = []
            for segment in segments:
                for w in segment.words or []:
                    a, b = max(0, left + w.start), min(duration, left + w.end)
                    if start <= (a + b) / 2 < start + 180 and a < b and w.word.strip():
                        output.append([round(a, 3), round(b, 3), w.word.strip()])
            return output

        try:
            result = decode()
        except RuntimeError:
            if not use_gpu:
                raise
            use_gpu = False
            model = WhisperModel(directory, device="cpu", compute_type="int8")
            result = decode()
        save(part, result)
        words.extend(result)
    return words


def visual_samples(path, start, end, count):
    import cv2
    import numpy as np

    cap = cv2.VideoCapture(str(path))
    frames, previous = [], None
    try:
        for i in range(count):
            t = start + (end - start) * (i + 0.35) / count
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, frame = cap.read()
            if not ok:
                continue
            h, w = frame.shape[:2]
            frame = cv2.resize(frame, (320, max(2, round(320 * h / w))), interpolation=cv2.INTER_AREA)
            small = cv2.resize(frame, (32, 18))
            change = float(np.mean(cv2.absdiff(previous, small))) if previous is not None else 0
            previous = small
            frames.append((t, change, frame))
    finally:
        cap.release()
    # Keep opening context and the most visually distinct samples throughout the window.
    selected = frames[:1]
    rest = frames[1:]
    for group in np.array_split(np.arange(len(rest)), min(8, len(rest)) or 1):
        if len(group):
            selected.append(max((rest[int(i)] for i in group), key=lambda f: f[1]))
    content = []
    for t, change, frame in selected:
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 68])
        if ok:
            content.extend(
                [
                    {
                        "type": "input_text",
                        "text": f"Кадр {t:.1f} с. Изменение изображения {change:.0f}/255.",
                    },
                    {
                        "type": "input_image",
                        "image_url": "data:image/jpeg;base64," + base64.b64encode(jpg).decode(),
                    },
                ]
            )
    return content


def track(path, cut):
    path = Path(path)
    return _face_track(path, path.stat().st_mtime_ns, cut["start"], cut["end"])


@lru_cache(maxsize=64)
def _face_track(path, modified, start, end):
    import cv2

    cap = cv2.VideoCapture(str(path))
    detector = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
    last, points, boxes = None, [], []
    try:
        seconds = math.ceil(end - start)
        for offset in range(0, seconds, max(2, math.ceil(seconds / 40))):
            cap.set(cv2.CAP_PROP_POS_MSEC, 1000 * (start + offset))
            ok, frame = cap.read()
            if not ok:
                continue
            h, w = frame.shape[:2]
            gray = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (640, max(1, round(h * 640 / w))))
            faces = detector.detectMultiScale(gray, 1.12, 5, minSize=(18, 18))
            if len(faces):
                x, y, fw, fh = max(faces, key=lambda face: int(face[2]) * int(face[3]))
                center = float((x + fw / 2) / 640)
                last = center if last is None else 0.65 * last + 0.35 * center
                boxes.append(
                    (
                        center,
                        float((y + fh * 0.55) / gray.shape[0]),
                        float(fw / 640),
                        float(fh / gray.shape[0]),
                    )
                )
            if last is not None:
                points.append((offset, last))
    finally:
        cap.release()
    return points, boxes


def position(points):
    if not points:
        return "0.5"
    # Piecewise linear interpolation keeps the crop moving between detections.
    expr = f"{points[-1][1]:.4f}"
    for (a, x), (b, y) in reversed(list(zip(points, points[1:]))):
        expr = f"if(lt(t,{b}),{x:.4f}+({y - x:.4f})*clip((t-{a})/{b - a},0,1),{expr})"
    return expr


def crop_track(track):
    first = track[0]
    w, h = first[3] - first[1], first[4] - first[2]
    x = position([(p[0], (p[1] + p[3]) / 2) for p in track])
    y = position([(p[0], (p[2] + p[4]) / 2) for p in track])
    return (
        f"crop=w='min(iw,max(2,ceil(iw*{w:.8f}/2)*2))':h='min(ih,max(2,ceil(ih*{h:.8f}/2)*2))':"
        f"x='clip(iw*({x})-ow/2,0,iw-ow)':y='clip(ih*({y})-oh/2,0,ih-oh)'"
    )


def filled_panel(height, name, base=None, adjustment=None, width=1080):
    factor = 1
    x = y = 0.5
    if adjustment and base:
        dx, dy, zoom = adjustment
        _, left, top, right, bottom = base[0]
        width_ratio, height_ratio = (right - left) / zoom, (bottom - top) / zoom
        factor = 1 / max(1, width_ratio, height_ratio)
        if width_ratio >= 1:
            x = min(1, max(0, 0.5 - dx))
        if height_ratio >= 1:
            y = min(1, max(0, 0.5 - dy))
    foreground_w = max(2, round(width / 2 * factor) * 2)
    foreground_h = max(2, round(height * factor / 2) * 2)
    blur_w, blur_h = max(2, round(width / 16) * 2), max(2, height // 16 * 2)
    return (
        f"split[{name}bg][{name}fg];[{name}bg]scale={blur_w}:{blur_h}:"
        f"force_original_aspect_ratio=increase,crop={blur_w}:{blur_h},gblur=sigma=8,"
        f"scale={width}:{height},setsar=1[{name}back];[{name}fg]scale={foreground_w}:{foreground_h}:"
        f"force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1[{name}front];"
        f"[{name}back][{name}front]overlay=(W-w)*{x:.6f}:(H-h)*{y:.6f}"
    )


def cover_track(track, aspect, target):
    result = []
    for t, l, top, r, b in track:
        w, h = min(r - l, (b - top) * target / aspect), min(b - top, (r - l) * aspect / target)
        x, y = (r + l) / 2, (top + b) / 2
        result.append([t, x - w / 2, y - h / 2, x + w / 2, y + h / 2])
    return result


def video_layer_filter(layers, aspect):
    branches = "".join(f"[in{i}]" for i in range(len(layers)))
    graph = [
        f"split={len(layers) + 1}[bg]{branches}",
        "[bg]scale=2:2,setsar=1,drawbox=color=black:t=fill,scale=1080:1920[base0]",
    ]
    for i, layer in enumerate(layers):
        x, y, w, h = layer["box"]
        width, height = 2 * round(w * 540), 2 * round(h * 960)
        base = layer["source"]
        if layer["fit"] == "cover":
            base = cover_track(base, aspect, width / height)
        track = manual.transformed(base, layer["view"])
        if layer["fit"] == "contain" or layer["view"][2] < 1:
            fit = filled_panel(height, f"layer{i}", base, layer["view"], width)
        else:
            fit = f"scale={width}:{height},setsar=1"
        graph.append(f"[in{i}]" + crop_track(track) + "," + fit + f"[tile{i}]")
        out = f"[base{i + 1}]" if i + 1 < len(layers) else ""
        graph.append(f"[base{i}][tile{i}]overlay={2 * round(x * 540)}:{2 * round(y * 960)}:shortest=1{out}")
    return ";".join(graph)


def layout_filter(cut, points, boxes, aspect=16 / 9):
    import statistics

    zoom = cut["zoom"]
    view = cut.get("view", {})
    square_pixels = "scale=w='max(2,round(iw*sar/2)*2)':h=ih,setsar=1,"
    if cut["layout"] == "layers":
        return square_pixels + video_layer_filter(cut["video_layers"], aspect)
    if "panels" in cut:
        panels = cut["panels"]
        top = round(960 * view.get("divider", 0.5)) * 2
        game_first = cut["layout"] == "vtuber"
        gh = top if game_first else 1920 - top
        ah = 1920 - gh
        base = cover_track(panels["game"], aspect, 1080 / gh) if "game" in view else panels["game"]
        game = manual.transformed(base, view.get("game"))
        avatar = manual.transformed(panels["avatar"], view.get("avatar"))
        game_fit = (
            filled_panel(gh, "g", base, view["game"])
            if view.get("game", [0, 0, 1])[2] < 1
            else f"scale=1080:{gh}:force_original_aspect_ratio=increase,crop=1080:{gh},setsar=1"
        )
        stack = "[game][host]" if game_first else "[host][game]"
        return (
            square_pixels
            + "split[g][a];[g]"
            + crop_track(game)
            + ","
            + game_fit
            + "[game];[a]"
            + crop_track(avatar)
            + ","
            + filled_panel(ah, "a", panels["avatar"], view.get("avatar"))
            + "[host];"
            + stack
            + "vstack"
        )
    focus = cut.get("focus", [])
    if "region" in cut:
        base = [[0, *cut["region"]]]
        track = manual.transformed(base, view.get("frame"))
        return square_pixels + crop_track(track) + "," + filled_panel(1920, "single", base, view.get("frame"))
    if "frame" in view:
        wide = cut["layout"] == "wide" or (cut["layout"] == "face" and not focus and not points)
        w = 1 if wide else min(1, (9 / 16) / aspect) / zoom
        h = 1 if wide else min(1, aspect / (9 / 16)) / zoom
        centers = [(p[0], (p[1] + p[3]) / 2, (p[2] + p[4]) / 2) for p in focus]
        if not centers and cut["layout"] == "face":
            centers = [(t, x, 0.5) for t, x in points]
        base = [
            [t, x - w / 2, y - h / 2, x + w / 2, y + h / 2]
            for t, x, y in (centers or [(0, 0.5 if wide else cut["anchor"], 0.5)])
        ]
        region = manual.transformed(base, view["frame"])
        return square_pixels + crop_track(region) + "," + filled_panel(1920, "single", base, view["frame"])
    if cut["layout"] == "wide" or (cut["layout"] in ("face", "split") and not focus and not boxes):
        return "split[bg][fg];[bg]scale=108:192:force_original_aspect_ratio=increase,crop=108:192,gblur=sigma=8,scale=1080:1920[back];[fg]scale=1080:1920:force_original_aspect_ratio=decrease[front];[back][front]overlay=(W-w)/2:(H-h)/2"
    if focus:
        x = position([(p[0], (p[1] + p[3]) / 2) for p in focus])
        y = position([(p[0], (p[2] + p[4]) / 2) for p in focus])
        if cut["layout"] == "split":
            fw = max(p[3] - p[1] for p in focus)
            fh = max(p[4] - p[2] for p in focus)
            return (
                f"split[cam][game];[cam]crop=w='min(iw,iw*{fw * 2.2:.6f})':h='min(ih,ih*{fh * 1.6:.6f})':"
                f"x='clip(iw*({x})-ow/2,0,iw-ow)':y='clip(ih*({y})-oh/2,0,ih-oh)',"
                "scale=1080:600:force_original_aspect_ratio=decrease,pad=1080:600:(ow-iw)/2:(oh-ih)/2[c];"
                "[game]scale=1080:1320:force_original_aspect_ratio=decrease,pad=1080:1320:(ow-iw)/2:(oh-ih)/2[g];[c][g]vstack"
            )
    elif cut["layout"] == "split" and boxes:
        x, y, fw, fh = map(statistics.median, zip(*boxes))
        return (
            f"split[cam][game];[cam]crop=w='min(iw,iw*{fw * 3.5:.4f})':h='min(ih,ih*{fh * 2.2:.4f})':"
            f"x='clip(iw*{x:.4f}-ow/2,0,iw-ow)':y='clip(ih*{y:.4f}-oh/2,0,ih-oh)',"
            "scale=1080:600:force_original_aspect_ratio=increase,crop=1080:600[c];"
            "[game]scale=1080:1320:force_original_aspect_ratio=decrease,pad=1080:1320:(ow-iw)/2:(oh-ih)/2[g];[c][g]vstack"
        )
    else:
        x = position(points) if cut["layout"] == "face" and points else str(cut.get("anchor", 0.5))
        y = "0.5"
    return (
        f"crop=w='trunc(min(iw,ih*9/16)/{zoom}/2)*2':h='trunc(min(ih,iw*16/9)/{zoom}/2)*2':"
        f"x='clip(iw*({x})-ow/2,0,iw-ow)':y='clip(ih*({y})-oh/2,0,ih-oh)',scale=1080:1920"
    )


def ass_time(t):
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def safe_text(text):
    return re.sub(r"\s+", " ", text.translate(str.maketrans({"\\": "＼", "{": "（", "}": "）"}))).strip()


def subtitles(path, words, cut, hook, style="highlight", pace=None, texts=(), offset=0, caption_style=None):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Speech,Arial,72,&H00FFFFFF,&H00FFFFFF,&H00161010,&H80222222,-1,0,0,0,100,100,0,0,1,5,2,2,82,82,320,1
Style: Hook,Arial,68,&H00FFFFFF,&H00FFFFFF,&H00352C28,&H80352C28,-1,0,0,0,100,100,0,0,1,5,2,8,78,78,180,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    margin = cut.get("caption_margin", 1000 if cut["layout"] == "vtuber" and cut.get("panels") else 320)
    lines[0] = header.replace("82,82,320,1", f"82,82,{margin},1")
    start, end = cut["start"], cut["end"]

    def placement(item):
        rgb = item["color"][1:]
        return (
            rf"\an5\pos({round(item['x'] * 1080)},{round(item['y'] * 1920)})"
            rf"\fs{item['size']}\1c&H{rgb[4:]}{rgb[2:4]}{rgb[:2]}&"
        )

    def line(a, b, style, text, layer=0):
        if ass_time(b) != ass_time(a) and b > a:
            if style == "Speech" and caption_style:
                if not caption_style["visible"]:
                    return
                prefix = "{" + placement(caption_style) + "}"
                text = prefix + text.replace(r"{\rSpeech}", r"{\rSpeech}" + prefix)
            lines.append(f"Dialogue: {layer},{ass_time(a)},{ass_time(b)},{style},,0,0,0,,{text}\n")

    for layer, item in enumerate(texts, 2):
        contents = r"\N".join(safe_text(s) for s in item["text"].splitlines())
        line(
            max(0, item["start"] - offset),
            min(end - start, item["end"] - offset),
            "Hook",
            "{" + placement(item) + "}" + contents,
            layer,
        )

    group_size, pause, accent, hook_time = {
        "calm": (5, 0.7, 102, 2.8),
        "rhythmic": (3, 0.45, 107, 2.1),
        "energetic": (2, 0.32, 111, 1.7),
    }.get(pace, (4, 0.55, 105, 2.4))
    if hook:
        line(
            0,
            min(max(hook_time, min(3.5, len(hook) / 18)), end - start),
            "Hook",
            r"{\fad(90,120)}" + safe_text(hook),
        )
    selected = [
        (max(start, a) - start, min(end, b) - start, safe_text(w))
        for a, b, w in words
        if b > start and a < end
    ]
    groups = []
    for w in selected:
        if (
            not groups
            or len(groups[-1]) >= group_size
            or w[0] - groups[-1][-1][1] > pause
            or sum(len(v[2]) for v in groups[-1]) + len(w[2]) > 32
        ):
            groups.append([])
        groups[-1].append(w)
    for group in groups:
        if style == "plain":
            line(group[0][0], group[-1][1], "Speech", " ".join(w for _, _, w in group))
            continue
        for i, (a, b, _) in enumerate(group):
            phrase = " ".join(
                rf"{{\c&H87F7AB&\fscx{accent}\fscy{accent}}}" + w + r"{\rSpeech}" if j == i else w
                for j, (_, _, w) in enumerate(group)
            )
            until = min(group[i + 1][0], b + 0.16) if i + 1 < len(group) else b
            line(a, until, "Speech", phrase)
    path.write_text("".join(lines), encoding="utf-8-sig")


def cut_filter(source, info, words, clip, idx, tmp, offset, *, seek=0):
    cut = clip["cuts"][idx]
    points, boxes = (
        track(source, cut)
        if cut["layout"] in ("face", "split") and not any(cut.get(k) for k in ("focus", "panels", "region"))
        else ([], [])
    )
    subtitles(
        tmp / "captions.ass",
        clip.get("captions", words),
        cut,
        clip["hook"] if idx == 0 else "",
        clip["subtitles"],
        clip.get("pace"),
        clip.get("texts", ()),
        offset,
        clip.get("caption_style"),
    )
    layout = layout_filter(cut, points, boxes, info.get("displayAspect", info["width"] / info["height"]))
    effect = ",eq=contrast=1.08:saturation=1.12" if cut["effect"] == "contrast" else ""
    clock = f"setpts=PTS-STARTPTS+{seek:.6f}/TB"
    return f"[0:{info['video']}]{clock},{layout},setsar=1{effect},ass=captions.ass"


def preview_frame(source, info, clip, time):
    offset = 0
    for idx, cut in enumerate(clip["cuts"]):
        length = cut["end"] - cut["start"]
        if time < offset + length or idx == len(clip["cuts"]) - 1:
            seek = min(max(0, time - offset), max(0, length - 0.05))
            with tempfile.TemporaryDirectory() as scratch:
                graph = cut_filter(source, info, [], clip, idx, Path(scratch), offset, seek=seek)
                data = ffmpeg(
                    [
                        "-ss",
                        cut["start"] + seek,
                        "-i",
                        source,
                        "-filter_complex",
                        graph + ",scale=360:640[v]",
                        "-map",
                        "[v]",
                        "-frames:v",
                        1,
                        "-vcodec",
                        "mjpeg",
                        "-q:v",
                        3,
                        "-f",
                        "image2pipe",
                        "pipe:1",
                    ],
                    scratch,
                )
                if not data:
                    raise ValueError("Не удалось прочитать кадр записи в этой позиции.")
                return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        offset += length


def render(source, info, words, clip, dest, gpu=False, preview=False):
    source, dest = Path(source).resolve(), Path(dest).resolve()
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        tmp = Path(scratch)
        parts = []
        offset = 0
        for idx, cut in enumerate(clip["cuts"]):
            graph = cut_filter(source, info, words, clip, idx, tmp, offset)
            graph += (",scale=360:640" if preview else "") + ",fps=30,format=yuv420p[v]"
            offset += cut["end"] - cut["start"]
            part = f"p{idx}.mkv"
            args = [
                "-ss",
                cut["start"],
                "-i",
                source,
                "-t",
                cut["end"] - cut["start"],
                "-filter_complex",
                graph,
                "-map",
                "[v]",
                "-map",
                f"0:{info['audio']}",
                "-af",
                "asetpts=PTS-STARTPTS,apad",
                "-ar",
                48000,
                "-ac",
                2,
                "-c:a",
                "pcm_s16le",
            ]
            if gpu:
                try:
                    ffmpeg([*args, "-c:v", "h264_nvenc", "-preset", "p4", "-cq", 20, part], tmp)
                except RuntimeError:
                    gpu = False
            if not gpu:
                ffmpeg([*args, "-c:v", "libx264", "-preset", "veryfast", "-crf", 19, part], tmp)
            parts.append(f"file '{part}'")
        (tmp / "parts.txt").write_text("\n".join(parts), encoding="ascii")
        output = tmp / "result.mp4"
        ffmpeg(
            [
                "-f",
                "concat",
                "-safe",
                1,
                "-i",
                "parts.txt",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                output,
            ],
            tmp,
        )
        stats = inspect(output)
        expected = sum(c["end"] - c["start"] for c in clip["cuts"])
        if (stats["width"], stats["height"], stats["codec"], stats["audioCodec"]) != (
            360 if preview else 1080,
            640 if preview else 1920,
            "h264",
            "aac",
        ) or abs(stats["duration"] - expected) > 0.15 + len(parts) * 0.04:
            raise RuntimeError("Экспорт не прошёл проверку размера, дорожек или длительности.")
        ffmpeg(["-xerror", "-i", output, "-f", "null", "-"], tmp)
        output.replace(dest)
