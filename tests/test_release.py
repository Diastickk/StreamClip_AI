import json
import secrets
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from test_engine import example

from engine import editor, media
from engine.auth import GRANT, ChatGPT, SignInRequired, protect
from engine.studio import Studio
from scripts.package_source import PUBLIC, ROOT, inspect_file, write_archive


def moment(start):
    clip = example()
    clip["title"] = f"Момент {start}"
    clip["cuts"] = [{**clip["cuts"][0], "start": start, "end": start + 0.8, "layout": "center"}]
    return clip


class EditingTests(unittest.TestCase):
    def test_manual_count_free_brief_and_global_auto_decision(self):
        brief = "Спокойная подача с паузой перед шуткой."
        requests = []

        class Client:
            def ask(self, model, instructions, content, *, output_format):
                requests.append(output_format["name"])
                if isinstance(content, str):
                    self_data = json.loads(content)
                    assert self_data["стиль"] == brief
                    return '{"count":2}'
                prompt = json.loads(content[0]["text"])
                assert prompt["стиль"] == brief
                start, end = prompt["границы_сек"]
                return json.dumps({"clips": [moment(t) for t in (0, 2, 4, 6, 8, 510) if start <= t < end]})

        with tempfile.TemporaryDirectory() as tmp, patch.object(media, "visual_samples", return_value=[]):
            args = (
                Client(),
                "fixture",
                Path("input.mp4"),
                600,
                [],
                Path(tmp),
                "economy",
                "free",
                lambda *args: None,
            )
            self.assertEqual(len(editor.plan(*args, custom_style=brief, count=5)), 5)
            self.assertEqual(len(editor.plan(*args, custom_style=brief, count=None)), 2)
            self.assertEqual(requests.count("streamclip_quantity"), 1)
            total = len(requests)
            self.assertEqual(len(editor.plan(*args, custom_style=brief, count=None)), 2)
            self.assertEqual(len(requests), total)
            for bad in (0, -1, 2.8, True, "3"):
                with self.assertRaises(ValueError):
                    editor.check_count(bad)
            self.assertIn("Сам выбери", editor.style_brief("free", " "))

    def test_restart_after_abrupt_stop_repairs_only_missing_or_changed_mp4(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = Studio(root)
            key = app.add(ROOT / "samples/jump.mp4")
            expected = [moment(i) for i in (0, 2, 4)]
            render = media.render

            def stop_on_third(source, info, words, clip, path, gpu):
                if path.name == "03.mp4":
                    raise SystemExit()
                render(source, info, words, clip, path, False)

            def transcript(source, info, cache, *rest):
                cache.mkdir(exist_ok=True, parents=True)
                return [[0.1, 0.7, "Привет!"]]

            with (
                patch.object(media, "transcribe", side_effect=transcript),
                patch.object(app.auth, "verify", return_value=["fixture"]),
                patch.object(app.auth, "ask", return_value='{"frames":[]}'),
                patch.object(editor, "plan", return_value=expected),
                patch.object(media, "render", side_effect=stop_on_third),
            ):
                with self.assertRaises(SystemExit):
                    app.process(key, "economy", "free", "cpu", "", "Без зума", 3)
            restored = Studio(root)
            row = restored.state()["projects"][0]
            pending = row["pending"]
            self.assertEqual(row["state"], "error")
            self.assertEqual((pending["ready"], pending["planned"]), (2, 3))
            self.assertEqual(pending["settings"]["custom_style"], "Без зума")
            directory = root / "projects" / key / pending["revision"]
            (directory / "02.mp4").write_bytes(b"broken")
            with (
                patch.object(media, "transcribe", side_effect=transcript),
                patch.object(editor, "plan") as planner,
                patch.object(restored.auth, "verify") as auth,
                patch.object(media, "render", wraps=render) as renders,
            ):
                restored.resume(key)
                self.assertEqual([r.args[4].name for r in renders.call_args_list], ["02.mp4", "03.mp4"])
                planner.assert_not_called()
                auth.assert_not_called()
            done = restored.state()["projects"][0]
            self.assertEqual(done["revision"], pending["revision"])
            self.assertIsNone(done["pending"])
            self.assertEqual(len(done["clips"]), 3)
            self.assertEqual(media.inspect(directory / "02.mp4")["width"], 1080)


class SavedLoginTests(unittest.TestCase):
    def test_offline_refresh_retains_account_and_revoked_refresh_requires_new_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth = ChatGPT(root)
            secret = secrets.token_bytes(32)
            with closing(auth.db()) as db, db:
                db.execute(
                    "INSERT INTO accounts VALUES('fixture','test','test@example.invalid',?)", (secret,)
                )
                db.execute("INSERT INTO settings VALUES('active','fixture')")
                db.execute(
                    "INSERT INTO verified_models VALUES('fixture',?)", (json.dumps(["fixture-model"]),)
                )
            studio = Studio(root)
            old = json.dumps({"expires": 0, "refresh_token": secrets.token_urlsafe()}).encode()
            with (
                patch("engine.auth.protect", return_value=old),
                patch("engine.auth.exchange", side_effect=ConnectionError),
            ):
                with self.assertRaises(ConnectionError):
                    auth.access()
            self.assertTrue(studio.state()["auth"]["accounts"][0]["signedIn"])
            self.assertEqual(studio.models, ["fixture-model"])
            with (
                patch("engine.auth.protect", return_value=old),
                patch("engine.auth.exchange", side_effect=SignInRequired),
            ):
                with self.assertRaises(SignInRequired):
                    auth.access()
            self.assertFalse(studio.state()["auth"]["accounts"][0]["signedIn"])
            self.assertEqual(studio.models, [])
            self.assertEqual(ChatGPT(root).remembered_models(), [])

    def test_new_worker_restores_verified_account_without_requesting_credentials_or_inference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = Fernet(Fernet.generate_key())
            token = secrets.token_urlsafe(32)
            refresh = secrets.token_urlsafe(32)
            payload = json.dumps(
                {"scope": GRANT, "access_token": token, "refresh_token": refresh, "expires": 1}
            ).encode()
            auth = ChatGPT(root)
            with closing(auth.db()) as db, db:
                db.execute(
                    "INSERT INTO accounts VALUES('test-client','test-subject','test@example.invalid',?)",
                    (key.encrypt(payload),),
                )
                db.execute("INSERT INTO settings VALUES('active','test-client')")

            def crypt(data, decrypt=False):
                return key.decrypt(data) if decrypt else key.encrypt(data)

            new_token = secrets.token_urlsafe(32)
            with (
                patch("engine.auth.protect", side_effect=crypt),
                patch(
                    "engine.auth.exchange",
                    return_value={
                        "access_token": new_token,
                        "refresh_token": secrets.token_urlsafe(32),
                        "expires_in": 3600,
                    },
                ) as exchange,
                patch.object(auth, "models", return_value=["fixture"]),
                patch.object(auth, "ask", side_effect=lambda m, i, c: c),
            ):
                auth.verify()
                reopened = Studio(root)
                state = reopened.state()
                self.assertEqual(state["models"], ["fixture"])
                self.assertTrue(state["auth"]["accounts"][0]["signedIn"])
                self.assertEqual(reopened.auth.access(), new_token)
                self.assertEqual(ChatGPT(root).access(), new_token)
                exchange.assert_called_once()
            for raw in (token, refresh, new_token):
                self.assertNotIn(raw.encode(), auth.path.read_bytes())
                self.assertNotIn(raw, json.dumps(state))
            with patch("engine.auth.protect", side_effect=crypt), patch("engine.auth.requests.post") as post:
                post.return_value.status_code = 200
                reopened.auth.logout()
            self.assertEqual(Studio(root).models, [])
            self.assertFalse(ChatGPT(root).accounts()["accounts"][0]["signedIn"])

    def test_windows_protection_in_current_profile(self):
        sample = secrets.token_bytes(32)
        try:
            secured = protect(sample)
        except (AttributeError, RuntimeError):
            self.skipTest("В текущем процессе недоступен пользовательский профиль Windows DPAPI.")
        self.assertNotIn(sample, secured)
        self.assertEqual(protect(secured, True), sample)


class SourceTests(unittest.TestCase):
    def test_archive_contains_exact_public_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "source.zip"
            write_archive(ROOT, archive)
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(z.namelist(), sorted(PUBLIC))
                for item in z.namelist():
                    self.assertEqual(z.read(item), (ROOT / item).read_bytes())

    def test_bearer_or_changed_media_blocks_export(self):
        for value in ("sk-" + "x" * 32, "Bearer " + "x" * 32, json.dumps({"refresh_token": "x" * 32})):
            with self.subTest(value=value[:6]), self.assertRaises(ValueError):
                inspect_file("README.md", value.encode())
        with self.assertRaises(ValueError):
            inspect_file("samples/jump.mp4", b"personal video")
