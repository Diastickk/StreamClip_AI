import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
from test_release import moment

from engine import editor, framing, media
from engine.studio import Studio


def observation(kind="subject", box=(0.73, 0.21, 0.85, 0.80)):
    return dict(zip(("left", "top", "right", "bottom"), box), kind=kind, evidence="")


class RevisionTests(unittest.TestCase):
    def test_framing_guard_and_pace(self):
        cut = moment(0)["cuts"][0]
        for frames in (
            [(0, None)],
            [(0, observation("uncertain"))],
            [(0, observation(box=(0.03, 0.1, 0.09, 0.16)))],
            [(0, observation(box=(0.05, 0.2, 0.91, 0.88)))],
            [(0, observation()), (0.6, observation(box=(0.15, 0.2, 0.25, 0.8)))],
        ):
            self.assertEqual(framing.fit_cut(cut, frames, 640, 360)["layout"], "wide")
        self.assertFalse(framing.mentioned_interface({"evidence": "счётчик урона"}, [[1, 2, "босс"]], 1, ""))
        self.assertTrue(
            framing.mentioned_interface({"evidence": "счётчик урона"}, [], 1, "Покажи счётчик урона слева")
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "captions.ass"
            words = [[i * 0.1, (i + 1) * 0.1, w] for i, w in enumerate("раз два три четыре пять".split())]
            for pace, count in [("calm", 1), ("rhythmic", 2), ("energetic", 3)]:
                media.subtitles(path, words, cut, "", "plain", pace)
                self.assertEqual(path.read_text("utf-8-sig").count("Dialogue:"), count)

    def test_selected_single_and_all_edits_recover_without_replacing_other_videos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "игра.mp4"
            media.ffmpeg(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    "color=black:s=640x360:r=15,drawbox=x=18:y=40:w=80:h=260:c=red:t=fill,drawbox=x=455:y=60:w=100:h=240:c=lime:t=fill",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440",
                    "-t",
                    6,
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    src,
                ]
            )
            studio = Studio(root)
            key = studio.add(src)

            def transcribe(source, info, cache, *args):
                cache.mkdir(parents=True, exist_ok=True)
                return [[0.1, 0.6, "Герой справа"], [4.1, 4.5, "Вот он"]]

            initial = [moment(t) for t in (0, 2, 4)]
            for clip in initial:
                clip["cuts"][0]["layout"] = "wide"

            def files(revision):
                return [
                    (root / "projects" / key / revision / f"{i:02}.mp4").read_bytes() for i in range(1, 4)
                ]

            with (
                patch.object(media, "transcribe", side_effect=transcribe),
                patch.object(studio.auth, "verify", return_value=["fixture"]),
                patch.object(studio.auth, "access", return_value="fixture"),
                patch.object(editor, "plan", return_value=initial),
            ):
                studio.process(key, "economy", "game", "cpu", "", "", 3)
                base = studio.project(key)["revision"]
                before = files(base)
                calls = []
                fail_once = True

                def ask(model, instructions, content, *, output_format):
                    nonlocal fail_once
                    context = json.loads(content[0]["text"])
                    if output_format["name"] == "streamclip_subjects":
                        ids = [
                            int(re.match(r"id (\d+)", c["text"])[1])
                            for c in content[1:]
                            if c["type"] == "input_text"
                        ]
                        self.assertEqual(len(ids), sum(c["type"] == "input_image" for c in content))
                        self.assertGreaterEqual(len(ids), 2)
                        return json.dumps({"frames": [dict(observation(), id=i) for i in ids]})
                    self.assertEqual(output_format["name"], "streamclip_revision")
                    original = context["исходный_план"]
                    start = original["cuts"][0]["start"]
                    calls.append(start)
                    reframe = context["замечание"] == "Держи героя справа"
                    if reframe:
                        if start == 4 and fail_once:
                            fail_once = False
                            raise RuntimeError("Обрыв связи")
                        original["cuts"][0].update(layout="center", anchor=0.08, zoom=1.2)
                    else:
                        original["title"] = "Новая версия " + str(start)
                    return json.dumps({"clip": original, "reframe": reframe})

                with (
                    patch.object(studio.auth, "ask", side_effect=ask),
                    patch.object(media, "render", wraps=media.render) as render,
                ):
                    for targets in ([], [True], [1, 1], [5]):
                        with self.assertRaises(ValueError):
                            studio.revise(key, base, targets, "Правка")
                    with self.assertRaisesRegex(RuntimeError, "Обрыв"):
                        studio.revise(key, base, [0, 2], "Держи героя справа", "energetic")
                    self.assertEqual(studio.project(key)["revision"], base)
                    self.assertEqual(files(base), before)
                    with self.assertRaises(ValueError):
                        studio.revise(key, base, [1], "Другая правка")
                    studio.resume(key)
                    self.assertEqual(calls, [0, 4, 4])
                    self.assertEqual([c.args[4].name for c in render.call_args_list], ["01.mp4", "03.mp4"])
                    p = studio.project(key)
                    current = p["revision"]
                    after = files(current)
                    self.assertEqual(before[1], after[1])
                    self.assertNotEqual(before[0], after[0])
                    clips = json.loads(p["clips"])
                    self.assertEqual([c["pace"] for c in clips], ["energetic", "rhythmic", "energetic"])
                    self.assertGreater(clips[0]["cuts"][0]["anchor"], 0.7)
                    cap = cv2.VideoCapture(studio.asset(key, 0, current))
                    try:
                        cap.set(cv2.CAP_PROP_POS_MSEC, 300)
                        ok, frame = cap.read()
                        self.assertTrue(ok)
                        blue, green, red = frame[880:1040, 470:610].mean(axis=(0, 1))
                        self.assertGreater(green, max(red, blue) + 100)
                    finally:
                        cap.release()
                    with self.assertRaises(ValueError):
                        studio.revise(key, base, [0], "Устаревшая версия")
                    render.reset_mock()
                    calls.clear()
                    studio.revise(key, current, [0, 1, 2], "Измени только название")
                    self.assertEqual(calls, [0, 2, 4])
                    render.assert_not_called()
                    current = studio.project(key)["revision"]
                    self.assertEqual(files(current), after)
                    studio.revise(key, current, [1], "Сделай спокойнее", "calm")
                    self.assertEqual([c.args[4].name for c in render.call_args_list], ["02.mp4"])
                    exported = Path(studio.export(key, root))
                    plan = media.load(exported / "монтаж.json")
                    self.assertNotIn("command", plan)
                    self.assertEqual([c["pace"] for c in plan["clips"]], ["energetic", "calm", "energetic"])
                    editor.validate({"clips": plan["clips"]}, 0, 6)
