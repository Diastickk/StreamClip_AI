import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from test_release import moment

from engine import editor, framing, media, panels
from engine.studio import Studio


def rect(l, t, r, b):
    return dict(left=l, top=t, right=r, bottom=b)


def regions(i, status="both"):
    return {
        "id": i,
        "status": status,
        "avatar": rect(550 / 640, 54 / 360, 611 / 640, 306 / 360),
        "avatar_area": rect(520 / 640, 26 / 360, 632 / 640, 334 / 360),
        "game": rect(0, 0, 0.80, 1),
        "action_x": 0.54,
        "action_y": 0.5,
    }


def make_scene(path):
    filters = [
        "color=c=black:s=640x360:r=15",
        "drawbox=x=8:y=24:w=500:h=312:c=0x147535:t=fill",
        "drawbox=x=324:y=148:w=45:h=62:c=yellow:t=fill",
        "drawbox=x=520:y=26:w=112:h=308:c=0x685691:t=fill",
        "drawbox=x=550:y=54:w=61:h=34:c=red:t=fill",
        "drawbox=x=552:y=88:w=57:h=180:c=0xf29599:t=fill",
        "drawbox=x=550:y=268:w=61:h=38:c=blue:t=fill",
    ]
    media.ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            ",".join(filters),
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330",
            "-t",
            3,
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            path,
        ]
    )


class TemplatesTests(unittest.TestCase):
    def test_generation_revision_replay_and_pixels(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "игра-и-аватар.mp4"
            make_scene(source)
            studio = Studio(root)
            key = studio.add(source)
            region_calls = []
            proposals = [moment(i) for i in (0, 2)]

            def ask(model, instructions, content, *, output_format):
                context = json.loads(content[0]["text"])
                if output_format["name"] == "streamclip_panels":
                    ids = [c for c in content if c["type"] == "input_image"]
                    self.assertGreaterEqual(len(ids), 2)
                    region_calls.append(context["начало"])
                    return json.dumps({"frames": [regions(i) for i in range(len(ids))]})
                if output_format["name"] == "streamclip_revision":
                    self.assertTrue(context["только_компоновка"])
                    self.assertIn("Оставь весь кадр", context["шаблон"])
                    proposal = context["исходный_план"]
                    proposal["cuts"][0]["layout"] = "wide"
                    proposal["title"] = "Эту лишнюю правку следует отбросить"
                    return json.dumps({"clip": proposal, "reframe": True})
                self.assertIn("в верхней половине", context["шаблон"])
                return json.dumps({"clips": proposals})

            def transcribe(path, info, cache, *args):
                cache.mkdir(parents=True, exist_ok=True)
                return [[0.1, 0.55, "Вот босс"]]

            with (
                patch.object(studio.auth, "verify", return_value=["fixture"]),
                patch.object(studio.auth, "access", return_value="fixture"),
                patch.object(studio.auth, "ask", side_effect=ask),
                patch.object(media, "transcribe", side_effect=transcribe),
            ):
                studio.process(key, "economy", "game", "cpu", "", count=2, template="vtuber")
                row = studio.project(key)
                base = row["revision"]
                clips = json.loads(row["clips"])
                self.assertEqual(region_calls, [0, 2])
                self.assertEqual([c["cuts"][0]["layout"] for c in clips], ["vtuber", "vtuber"])
                second_bytes = Path(studio.asset(key, 1, base)).read_bytes()
                export = Path(studio.export(key, root))
                plan = media.load(export / "монтаж.json")
                self.assertEqual(plan["clips"], clips)
                editor.validate({"clips": clips}, 0, 3)
                track = clips[0]["cuts"][0]["panels"]["avatar"][0]
                self.assertLess((track[3] - track[1]) * 640 / ((track[4] - track[2]) * 360), 0.65)
                video = cv2.VideoCapture(str(export / "01.mp4"))
                try:
                    video.set(cv2.CAP_PROP_POS_MSEC, 400)
                    ok, frame = video.read()
                    self.assertTrue(ok)
                    self.assertEqual(frame.shape[:2], (1920, 1080))
                    top, bottom = frame[:960], frame[960:]
                    # No black padding above/below the game or at the sides of the narrow portrait.
                    for strip in (
                        top[:12],
                        top[-12:],
                        top[:, :12],
                        top[:, -12:],
                        bottom[:12],
                        bottom[-12:],
                        bottom[:, :12],
                        bottom[:, -12:],
                    ):
                        self.assertGreater(np.percentile(strip.max(axis=2), 10), 45)
                    b, g, r = cv2.split(top)
                    target = (g > 185) & (r > 185) & (b < 70)
                    yy, xx = np.where(target)
                    self.assertGreater(xx.max() - xx.min(), 115)
                    self.assertLess(abs(xx.mean() - 540), 75)
                    b, g, r = cv2.split(bottom)
                    hair = (r > 175) & (b < 65) & (g < 70)
                    feet = (b > 175) & (g < 70) & (r < 70)
                    # Use the sharp central foreground, excluding the backing layer.
                    self.assertGreater(hair[:310, 495:585].mean(), 0.12)
                    self.assertGreater(feet[660:, 495:585].mean(), 0.12)
                finally:
                    video.release()
                with patch.object(
                    studio.auth, "access", side_effect=AssertionError("Локальная смена шаблона")
                ):
                    studio.revise(key, base, [0], "", template="wide")
                row = studio.project(key)
                now = json.loads(row["clips"])
                self.assertEqual(now[0]["cuts"][0]["layout"], "wide")
                self.assertEqual(now[1], clips[1])
                self.assertEqual(Path(studio.asset(key, 1, row["revision"])).read_bytes(), second_bytes)
                studio.revise(key, row["revision"], [0], "", template="vtuber")
                self.assertEqual(region_calls, [0, 2])
                row = studio.project(key)
                studio.revise(key, row["revision"], [1], "", template="free", layout_brief="Оставь весь кадр")
                final = json.loads(studio.project(key)["clips"])
                self.assertEqual(final[1]["template"], "free")
                self.assertEqual(final[1]["title"], clips[1]["title"])
                self.assertEqual(final[1]["cuts"][0]["layout"], "wide")
                self.assertEqual(final[0]["cuts"], clips[0]["cuts"])

    def test_uncertain_observation_visible_fallback_and_invalid_tracks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "source.mp4"
            make_scene(path)
            info = media.inspect(path)
            clip = moment(0)

            class Client:
                def ask(self, model, instructions, content, *, output_format):
                    return json.dumps(
                        {
                            "frames": [
                                regions(i, "no_avatar")
                                for i, _ in enumerate(c for c in content if c["type"] == "input_image")
                            ]
                        }
                    )

            result = framing.ground(Client(), "fixture", path, info, [], clip, root, "", "vtuber")
            self.assertEqual(result["cuts"][0]["panel_fallback"], "no_avatar")
            self.assertEqual(result["cuts"][0]["layout"], "wide")
            cut = clip["cuts"][0]
            cut.update(
                layout="vtuber",
                panels={"game": [[0, 0, 0, 1, 1]], "avatar": [[0, 0, 0, 1, 1], [0.5, 0.6, 0, 1, 1]]},
            )
            with self.assertRaises(ValueError):
                editor.validate({"clips": [clip]}, 0, 3)

    def test_room_around_transparent_avatar_and_moving_action(self):
        image = np.full((360, 640, 3), 120, dtype=np.uint8)
        observations = []
        for i, x in enumerate((0.25, 0.35, 0.45)):
            f = regions(i)
            f.update(avatar_area=rect(0, 0, 1, 1), game=rect(0, 0, 1, 1), action_x=x)
            observations.append((i, f, image))
        result = panels.geometry(observations, (1080 / 960) * 360 / 640)
        self.assertLess(result["game"][0][1], result["game"][-1][1])
        for _, l, t, r, b in result["avatar"]:
            self.assertAlmostEqual((r - l) * 640 / ((b - t) * 360), 1080 / 960, places=5)
            self.assertLessEqual(l, 550 / 640)
            self.assertGreaterEqual(r, 611 / 640)
            self.assertLessEqual(t, 54 / 360)
            self.assertGreaterEqual(b, 306 / 360)
