import base64
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from engine import editor, manual, media
from engine.studio import Studio
from test_release import moment
from test_templates import make_scene


def image_data(url):
    encoded = base64.b64decode(url.split(",", 1)[1])
    return cv2.imdecode(np.frombuffer(encoded, np.uint8), cv2.IMREAD_COLOR)


class ManualEditingTests(unittest.TestCase):
    def test_video_layers_share_time_and_audio_but_move_and_zoom_independently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "Два действия.mp4"
            pattern = (
                "color=green:s=320x180:r=30,drawbox=x=160:w=160:h=180:c=red:t=fill,"
                "drawbox=x=0:w=160:h=180:c=blue:t=fill:enable='gte(t,0.7)',"
                "drawbox=x=160:w=160:h=180:c=yellow:t=fill:enable='gte(t,0.7)',"
                "drawbox=x=215:y=65:w=12:h=12:c=white:t=fill"
            )
            media.ffmpeg(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    pattern,
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440",
                    "-t",
                    1.5,
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    path,
                ]
            )
            studio = Studio(root)
            key = studio.add(path)
            clip = studio.manual_open(key, "")
            game = dict(
                name="Игра", source=[[0, 0, 0, 0.49, 1]], box=[0, 0, 1, 0.5], fit="cover", view=[0, 0, 1]
            )
            host = dict(
                name="Модель", source=[[0, 0.51, 0, 1, 1]], box=[0, 0.5, 1, 0.5], fit="cover", view=[0, 0, 1]
            )
            cut = clip["cuts"][0]
            cut.update(start=0.3, end=1.3, layout="layers", video_layers=[game, host])
            rev = ""

            def still(t):
                return image_data(studio.manual_frame(key, rev, clip, t))

            def colors(frame, top, bottom):
                np.testing.assert_allclose(frame[120, 160].astype(float), top, atol=12)
                np.testing.assert_allclose(frame[505, 160].astype(float), bottom, atol=12)

            before = still(0.15)
            colors(before, [0, 128, 0], [0, 0, 255])
            colors(still(0.65), [255, 0, 0], [0, 255, 255])
            host["box"] = [0.15, 0.62, 0.7, 0.33]
            moved = still(0.15)
            self.assertLess(moved[345, 12].max(), 12)
            self.assertLess(np.mean(cv2.absdiff(before[:310], moved[:310])), 1)
            host["view"] = [0, 0, 2]
            zoomed = still(0.15)
            self.assertGreater(np.mean(cv2.absdiff(moved[401:601], zoomed[401:601])), 1)
            self.assertLess(np.mean(cv2.absdiff(moved[:310], zoomed[:310])), 1)
            host["box"] = [-0.1, 0.25, 0.8, 0.6]
            overlap = still(0.15)
            np.testing.assert_allclose(overlap[200, 110], [0, 0, 255], atol=12)
            cut["video_layers"] = [host, game]
            behind = still(0.15)
            np.testing.assert_allclose(behind[200, 110], [0, 128, 0], atol=12)
            cut["video_layers"] = [game, host]
            studio.record_manual(key, "", None, clip)
            studio.resume(key)
            rev = studio.project(key)["revision"]
            self.assertEqual(studio.manual_open(key, rev, 0)["cuts"], [cut])
            output = Path(studio.export(key, root)) / "01.mp4"
            streams = json.loads(
                media.run("ffprobe", ["-v", "error", "-show_streams", "-of", "json", output])
            )["streams"]
            self.assertCountEqual([s["codec_type"] for s in streams], ["video", "audio"])
            self.assertAlmostEqual(media.inspect(output)["duration"], 1, delta=0.08)
            cap = cv2.VideoCapture(str(output))
            try:
                for t in (0.15, 0.65):
                    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
                    ok, frame = cap.read()
                    self.assertTrue(ok)
                    actual = cv2.resize(frame, (360, 640), interpolation=cv2.INTER_AREA)
                    self.assertLess(np.mean(cv2.absdiff(actual, still(t))), 4)
            finally:
                cap.release()
            for bad in (
                [],
                [host] * 9,
                [{**host, "box": [0, 0.5, 0, 1]}],
                [{**host, "source": [[0, 0, 0.5, 0.1, 0.2]]}],
                [{**host, "view": [0, 0, 0]}],
                [{**host, "box": [2, 2, 1, 1]}],
            ):
                with self.assertRaises(ValueError):
                    editor.validate({"clips": [{**clip, "cuts": [{**cut, "video_layers": bad}]}]}, 0, 1.5)

    def test_open_existing_ai_clip_with_cached_russian_speech(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Архив.mp4"
            make_scene(source)
            studio = Studio(root)
            key = studio.add(source)
            project = studio.project(key)
            clip = moment(0)
            settings = studio.manual_settings(project)
            settings.update(mode="economy", device="cpu")
            info = json.loads(project["info"])
            cache = root / "cache" / project["signature"]
            cache.mkdir(parents=True)
            model = editor.MODES["economy"][0]
            media.save(
                cache / f"ru-v3-{model}-a{info['audio']}-0.json", [[0.1, 0.5, "Ого!"], [2, 2.5, "Дальше"]]
            )
            studio.record_generation(project, settings, [clip])
            studio.resume(key)
            base = studio.project(key)["revision"]
            opened = studio.manual_open(key, base, 0)
            self.assertEqual(opened["captions"], [[0.1, 0.5, "Ого!"]])
            self.assertEqual(opened["cuts"], clip["cuts"])
            self.assertEqual(opened["title"], clip["title"])
            opened["captions"][0][2] = "Ага!"
            with patch.object(media, "transcribe", side_effect=AssertionError("Повторный ASR")):
                studio.record_manual(key, base, 0, opened)
                studio.resume(key)
            new = studio.project(key)["revision"]
            self.assertNotEqual(base, new)
            self.assertEqual(studio.manual_open(key, new, 0)["captions"], [[0.1, 0.5, "Ага!"]])

    def test_local_revision_preview_resume_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Запись.mp4"
            make_scene(source)
            studio = Studio(root)
            key = studio.add(source)
            with (
                patch.object(media, "transcribe", side_effect=AssertionError("Не нужен ASR")),
                patch.object(studio.auth, "ask", side_effect=AssertionError("Не нужен GPT")),
                patch.object(studio.auth, "verify", side_effect=AssertionError("Не нужен вход")),
            ):
                clip = studio.manual_open(key, "")
                source_frame = image_data(studio.manual_source(key, "", 0.1))
                self.assertEqual(source_frame.shape[1], 960)
                selected = copy.deepcopy(clip)
                selected["cuts"][0]["region"] = [0.81, 0.07, 0.99, 0.93]
                portrait = image_data(studio.manual_frame(key, "", selected, 0.2))
                selected["cuts"][0].update(region=[0, 0, 1, 1], view={"frame": [0, 0, 0.5]})
                wide = image_data(studio.manual_frame(key, "", selected, 0.2))
                self.assertGreater(np.mean(cv2.absdiff(portrait, wide)), 15)
                cut = clip["cuts"][0]
                cut.update(
                    start=1,
                    end=1.7,
                    layout="vtuber",
                    panels={"game": [[0, 0, 0, 0.8, 1]], "avatar": [[0, 0.8, 0.05, 1, 0.95]]},
                )
                cut["view"] = {"game": [0.08, 0.01, 1.65], "avatar": [0, 0, 0.8], "divider": 0.63}
                clip["cuts"].append({**cut, "start": 0, "end": 0.6})
                clip["captions"] = [[0.1, 0.5, "Исправлено"], [1.1, 1.5, "Босс справа"]]
                clip["caption_style"] = dict(x=0.5, y=0.85, visible=True, size=62, color="#ffffff")
                clip["texts"] = [
                    dict(start=0.3, end=1.05, text="ПОБЕДА", size=150, color="#00ff00", x=0.5, y=0.2)
                ]
                before = image_data(studio.manual_frame(key, "", clip, 0.10))
                during = image_data(studio.manual_frame(key, "", clip, 0.53))
                after_cut = image_data(studio.manual_frame(key, "", clip, 0.87))

                def green_text(frame):
                    b, g, r = cv2.split(frame[88:165])
                    return ((g > 190) & (b < 80) & (r < 80)).sum()

                self.assertLess(green_text(before), 50)
                self.assertGreater(green_text(during), 250)
                self.assertGreater(green_text(after_cut), 250)
                shifted = copy.deepcopy(clip)
                shifted["cuts"][0]["view"]["game"] = [-0.25, 0, 1.65]
                moved = image_data(studio.manual_frame(key, "", shifted, 0.10))
                self.assertGreater(np.mean(cv2.absdiff(moved[:390], before[:390])), 2)
                self.assertLess(np.mean(cv2.absdiff(moved[420:], before[420:])), 1)
                url = studio.manual_movie(key, "", clip)
                movie = Path(studio.asset(key, preview=url.rsplit("/", 1)[1]))
                self.assertEqual(media.inspect(movie)["height"], 640)
                studio.record_manual(key, "", None, clip)
                restored = Studio(root)
                self.assertEqual(restored.state()["projects"][0]["pending"]["planned"], 1)
                restored.resume(key)
                rev = restored.project(key)["revision"]
                self.assertEqual(restored.manual_open(key, rev, 0), clip)
                original = Path(restored.asset(key, 0, rev)).read_bytes()
                extra = restored.manual_open(key, rev)
                extra["cuts"][0]["end"] = 0.5
                restored.record_manual(key, rev, None, extra)
                restored.resume(key)
                row = restored.project(key)
                self.assertEqual(Path(restored.asset(key, 0, row["revision"])).read_bytes(), original)
                self.assertEqual(len(json.loads(row["clips"])), 2)
                with self.assertRaises(ValueError):
                    restored.record_manual(key, rev, 0, clip)
                clip["captions"][0][2] = "Другая реплика"
                restored.record_manual(key, row["revision"], 0, clip)
                restored.resume(key)
                exported = Path(restored.export(key, root))
                result = exported / "01.mp4"
                self.assertNotEqual(result.read_bytes(), original)
                self.assertEqual(media.inspect(result)["height"], 1920)
                self.assertEqual(media.load(exported / "монтаж.json")["clips"][0], clip)
                capture = cv2.VideoCapture(str(result))
                try:
                    capture.set(cv2.CAP_PROP_POS_MSEC, 530)
                    ok, frame = capture.read()
                    self.assertTrue(ok)
                    frame = cv2.resize(frame, (360, 640), interpolation=cv2.INTER_AREA)
                    self.assertGreater(green_text(frame), 250)
                    self.assertLess(np.mean(cv2.absdiff(during, frame)), 6)
                finally:
                    capture.release()

    def test_layer_validation_and_ass_escaping(self):
        cut = dict(start=0, end=1, layout="wide", zoom=1, anchor=0.5, effect="none")
        layer = dict(start=0.2, end=0.6, text="Первая\n{\\pos(0,0)}", size=65, x=0.2, y=0.6, color="#1050ff")
        clip = dict(
            manual=True,
            cuts=[cut],
            title="Тест",
            hook="",
            description="",
            reason="",
            thumbnail="",
            hashtags=[],
            score=0,
            subtitles="plain",
            captions=[[0, 0.5, "Речь"]],
            texts=[layer],
        )
        editor.validate({"clips": [clip]}, 0, 3)
        with self.assertRaises(ValueError):
            editor.validate({"clips": [clip]}, 0, 3, generated=True)
        for bad in (dict(end=2), dict(x=float("nan")), dict(color="red"), dict(text="\x00")):
            with self.assertRaises(ValueError):
                editor.validate({"clips": [{**clip, "texts": [{**layer, **bad}]}]}, 0, 3)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "titles.ass"
            media.subtitles(path, clip["captions"], cut, "", texts=[layer], caption_style=dict(visible=False))
            script = path.read_text("utf-8-sig")
            self.assertIn("Dialogue: 2,0:00:00.20,0:00:00.60", script)
            self.assertIn(r"\pos(216,1152)", script)
            self.assertIn(r"Первая\N（＼pos(0,0)）", script)
            self.assertNotIn("Речь", script)
        self.assertEqual(manual.carry_layers(clip, {"cuts": [{**cut, "end": 0.3}]})["texts"][0]["end"], 0.3)
