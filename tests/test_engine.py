import base64
import copy
import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from engine import editor, media
from engine.auth import ChatGPT, read_answer
from engine.studio import Studio
from scripts.check_subscription import check


def example():
    return {
        "title": "Куда делся мост?",
        "description": "Стример рассчитал прыжок.",
        "hashtags": ["#игры"],
        "thumbnail": "Где мост?",
        "hook": "Сейчас покажу прыжок",
        "score": 78,
        "reason": "У шутки есть развязка.",
        "subtitles": "highlight",
        "cuts": [
            {"start": 0, "end": 2.5, "layout": "face", "zoom": 1.1, "anchor": 0.5, "effect": "none"},
            {"start": 3, "end": 6, "layout": "wide", "zoom": 1, "anchor": 0.5, "effect": "contrast"},
        ],
    }


class PlanTests(unittest.TestCase):
    def test_validate_and_rank(self):
        first = example()
        second = copy.deepcopy(first)
        second["score"] = 85
        later = copy.deepcopy(first)
        later["cuts"] = [{**first["cuts"][0], "start": 14, "end": 24}]
        self.assertEqual(editor.validate({"clips": [first, second, later]}, 0, 25), [first, second, later])
        self.assertEqual(editor.ranked([first, second, later], 3), [second, later])

    def test_invalid_time_effects_and_types(self):
        for field, value in (
            ("start", True),
            ("start", -1),
            ("end", float("nan")),
            ("end", 40),
            ("layout", "run"),
            ("zoom", 5),
            ("effect", "arbitrary filter"),
        ):
            with self.subTest(field=field, value=value):
                clip = example()
                clip["cuts"][0][field] = value
                with self.assertRaises(ValueError):
                    editor.validate({"clips": [clip]}, 0, 30)

    def test_context_windows_and_cached_resumption(self):
        class Client:
            def __init__(self):
                self.windows = []

            def ask(self, model, instructions, content, *, output_format):
                assert output_format["strict"] and output_format["name"] == "streamclip_edit_plan"
                bounds = json.loads(content[0]["text"])["границы_сек"]
                self.windows.append(bounds)
                return '{"clips":[]}'

        client = Client()
        with tempfile.TemporaryDirectory() as tmp, patch.object(media, "visual_samples", return_value=[]):
            args = (
                client,
                "gpt-test",
                Path("fixture.mp4"),
                680,
                [],
                Path(tmp),
                "balanced",
                "story",
                lambda *args: None,
            )
            self.assertEqual(editor.plan(*args), [])
            self.assertEqual(editor.plan(*args), [])
            self.assertEqual(client.windows, [[0, 300], [255, 555], [510, 680]])

    def test_subtitles_keep_words_and_neutralize_ass(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "речь.ass"
            media.subtitles(
                path, [[0.5, 1.3, "Блядь!"], [1.3, 1.6, "{\\pos(0,0)}"]], example()["cuts"][0], ""
            )
            text = path.read_text(encoding="utf-8-sig")
            self.assertIn("Блядь!", text)
            self.assertNotIn("\\pos(", text)
            self.assertIn("0:00:00.50", text)


class AuthTests(unittest.TestCase):
    def test_editing_request_uses_subscription_and_response_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            account = ChatGPT(Path(tmp))
            with (
                patch.object(account, "access", return_value="fixture"),
                patch("engine.auth.requests.post") as post,
            ):
                reply = post.return_value.__enter__.return_value
                reply.status_code = 200
                reply.iter_lines.return_value = [
                    b'data: {"type":"response.output_text.delta","delta":"{}"}',
                    b'data: {"type":"response.completed","response":{}}',
                ]
                self.assertEqual(
                    account.ask("gpt-test", "Режиссёр", [], output_format=editor.PLAN_FORMAT), "{}"
                )
                body = post.call_args.kwargs["json"]
                self.assertTrue(body["stream"])
                self.assertFalse(body["store"])
                self.assertEqual(body["text"]["format"], editor.PLAN_FORMAT)

    def test_declined_sign_in_stops_diagnostic_before_editing(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "run"
            account = ChatGPT(Path(tmp))
            with (
                patch.object(account, "login", side_effect=RuntimeError("Вход отменён.")),
                patch.object(account, "verify") as verify,
                patch("scripts.check_subscription.Studio") as studio,
            ):
                code = check(Path(__file__).resolve().parents[1] / "samples/jump.mp4", work, account)
            self.assertEqual(code, 1)
            self.assertEqual(
                media.load(work / "result.json"),
                {
                    "subscriptionVerified": False,
                    "rendered": False,
                    "stage": "Вход отменён.",
                },
            )
            verify.assert_not_called()
            studio.assert_not_called()

    def test_browser_callback_binds_pkce_nonce_identity_and_plan_permission(self):
        signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        fields = {}

        def open_test_browser(url):
            fields.update({k: v[0] for k, v in parse_qs(urlsplit(url).query).items()})

            def callback():
                with urlopen(
                    fields["redirect_uri"]
                    + "?"
                    + urlencode({"code": "test-code", "state": fields["state"], "client_id": "oaiapp_test"}),
                    timeout=4,
                ) as response:
                    response.read()

            threading.Thread(target=callback, daemon=True).start()
            return True

        def test_exchange(params):
            proof = (
                base64.urlsafe_b64encode(hashlib.sha256(params["code_verifier"].encode()).digest())
                .rstrip(b"=")
                .decode()
            )
            self.assertEqual(proof, fields["code_challenge"])
            self.assertEqual(params["client_id"], "oaiapp_test")
            claims = {
                "sub": "test-sub",
                "iss": "https://auth.openai.com",
                "aud": "oaiapp_test",
                "exp": int(time.time() + 600),
                "email": "test@example.invalid",
                "nonce": fields["nonce"],
            }
            return {
                "id_token": jwt.encode(claims, signing_key, algorithm="RS256"),
                "access_token": "test-grant",
                "refresh_token": "test-refresh",
                "expires_in": 600,
                "scope": "resource.invoke chatgpt.tokens.use.direct",
            }

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("engine.auth.webbrowser.open", side_effect=open_test_browser),
            patch("engine.auth.exchange", side_effect=test_exchange),
            patch("engine.auth.jwt.PyJWKClient") as keys,
            patch("engine.auth.protect", side_effect=lambda data, decrypt=False: data),
        ):
            keys.return_value.get_signing_key_from_jwt.return_value = SimpleNamespace(
                key=signing_key.public_key()
            )
            auth = ChatGPT(Path(temp))
            auth.login()
            self.assertEqual(fields["client_id"], "dynamic_agent_client")
            self.assertEqual(auth.accounts()["active"], "oaiapp_test")
            self.assertEqual(auth.access(), "test-grant")
            auth.login("oaiapp_test")
            self.assertEqual(fields["client_id"], "oaiapp_test")

    def test_completed_and_interrupted_streams(self):
        delta = b'data: {"type":"response.output_text.delta","delta":"OK"}'
        final = b'data: {"type":"response.completed","response":{"output":[]}}'
        self.assertEqual(read_answer([delta, final]), "OK")
        for terminal in (
            b"data: [DONE]",
            b'data: {"type":"response.failed","response":{"error":{"code":"subscription_sharing_usage_limit_exceeded"}}}',
            b'data: {"type":"response.incomplete","response":{}}',
        ):
            with self.assertRaises(RuntimeError):
                read_answer([delta, terminal])

    def test_no_subscription_fails_before_http(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"OPENAI_API_KEY": "test-only"}),
        ):
            auth = ChatGPT(Path(tmp))
            with patch("engine.auth.requests.get") as request, self.assertRaises(RuntimeError):
                auth.verify()
            request.assert_not_called()

    def test_control_request_must_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth = ChatGPT(Path(tmp))
            with (
                patch.object(auth, "models", return_value=["gpt-test"]),
                patch.object(auth, "ask", return_value="wrong"),
            ):
                with self.assertRaisesRegex(RuntimeError, "проверку"):
                    auth.verify()


class ProjectTests(unittest.TestCase):
    def test_uses_russian_audio_and_matching_codec_in_multitrack_vod(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "запись.mkv"
            media.ffmpeg(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    "color=s=160x90",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=200",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=500",
                    "-t",
                    "0.4",
                    "-map",
                    "0:v",
                    "-map",
                    "1:a",
                    "-map",
                    "2:a",
                    "-metadata:s:a:0",
                    "language=eng",
                    "-metadata:s:a:1",
                    "language=rus",
                    "-disposition:a:0",
                    "default",
                    "-disposition:a:1",
                    "0",
                    "-c:v",
                    "libx264",
                    "-c:a:0",
                    "aac",
                    "-c:a:1",
                    "pcm_s16le",
                    video,
                ]
            )
            source = media.inspect(video)
            self.assertEqual((source["audio"], source["audioCodec"]), (2, "pcm_s16le"))

    def test_edit_plan_to_verified_export_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = Studio(root)
            src = root / "передача.mp4"
            media.ffmpeg(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=green:s=320x180:r=15",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=220",
                    "-t",
                    6.5,
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    src,
                ]
            )
            key = app.add(src)

            def transcript(source, info, cache, name, device, notify):
                cache.mkdir(parents=True, exist_ok=True)
                return [[0, 0.9, "Привет!"], [3.2, 3.6, "Мост!"]]

            with (
                patch.object(app.auth, "verify", return_value=["fixture"]),
                patch.object(app.auth, "access", return_value="test"),
                patch.object(app.auth, "ask", return_value=json.dumps({"clips": [example()]})),
                patch.object(media, "transcribe", side_effect=transcript),
            ):
                app.process(key, "economy", "game", "cpu", "")
                project = app.state()["projects"][0]
                self.assertEqual(project["state"], "done")
                self.assertEqual(project["clips"][0]["title"], example()["title"])
                exported = Path(app.export(key, root))
                self.assertAlmostEqual(media.inspect(exported / "01.mp4")["duration"], 5.5, delta=0.09)
                saved = media.load(exported / "монтаж.json")["clips"]
                self.assertEqual(saved, project["clips"])
                self.assertEqual(saved[0]["pace"], "rhythmic")
                self.assertEqual(saved[0]["cuts"][0]["layout"], "wide")
                library_path = root / "library"
                library = Studio(library_path)
                running = library.add(src)
                library.status(running, "running", "Распознавание", 5)
                parallel = Studio(library_path, recover_interrupted=False)
                published = app.publish_verified_project(key, parallel)
                self.assertEqual(library.project(running)["state"], "running")
                self.assertEqual(library.project(published)["state"], "done")
                video = Path(library.asset(published, 0, project["revision"]))
                self.assertEqual(video.read_bytes(), (exported / "01.mp4").read_bytes())
                with (
                    patch.object(media, "render", side_effect=RuntimeError("Тест ошибки записи")),
                    self.assertRaises(RuntimeError),
                ):
                    app.process(key, "economy", "game", "cpu", "")
                self.assertTrue(Path(app.asset(key, 0, project["revision"])).is_file())
                self.assertEqual(app.project(key)["revision"], project["revision"])

    def test_real_import_failed_auth_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = Studio(root)
            src = root / "игра.mp4"
            media.ffmpeg(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=blue:s=160x90:r=10",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=200",
                    "-t",
                    1,
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    src,
                ]
            )
            key = app.add(src)
            self.assertEqual(app.add(src), key)
            with patch.object(media, "transcribe") as transcribe, self.assertRaises(RuntimeError):
                app.process(key, "economy", "game", "cpu", "")
            transcribe.assert_not_called()
            self.assertEqual(app.project(key)["state"], "error")
            self.assertEqual(app.state()["projects"][0]["clips"], [])
            app.status(key, "running", "Тест", 10)
            self.assertEqual(Studio(root).project(key)["state"], "error")
            with self.assertRaises(ValueError):
                app.asset(key, 0, "0" * 32)
