import hashlib
import base64
import json
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path

from engine import editor, framing, manual, media
from engine.auth import ChatGPT


class Studio:
    def __init__(self, root, changed=lambda: None, *, account=None, recover_interrupted=True):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.auth = account if account is not None else ChatGPT(root)
        self.changed = changed
        self.guard = threading.Lock()
        self.model_account = self.auth.accounts()["active"]
        self.models = self.auth.remembered_models()
        self.notice = ""
        with closing(self.db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS projects(
                    id TEXT PRIMARY KEY, path TEXT NOT NULL, signature TEXT NOT NULL, info TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'idle', stage TEXT NOT NULL DEFAULT '', progress INTEGER DEFAULT 0,
                    clips TEXT NOT NULL DEFAULT '[]', revision TEXT NOT NULL DEFAULT '',
                    created TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS generations(
                    project_id TEXT PRIMARY KEY, revision TEXT NOT NULL, settings TEXT NOT NULL,
                    plan TEXT, rendered TEXT NOT NULL DEFAULT '{}'
                );
            """)
            if recover_interrupted:
                db.execute(
                    "UPDATE projects SET state='error',stage='Обработка прервалась. Можно продолжить из кэша.' "
                    "WHERE state='running'"
                )

    def db(self):
        db = sqlite3.connect(self.root / "studio.sqlite3", timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def project(self, key):
        with closing(self.db()) as db:
            row = db.execute("SELECT * FROM projects WHERE id=?", (key,)).fetchone()
            if not row:
                raise ValueError("Проект не найден.")
            return row

    def state(self):
        account = self.sync_account()
        with closing(self.db()) as db:
            projects = [
                {
                    "id": r["id"],
                    "name": Path(r["path"]).stem,
                    "state": r["state"],
                    "stage": r["stage"],
                    "progress": r["progress"],
                    "info": json.loads(r["info"]),
                    "clips": json.loads(r["clips"]),
                    "revision": r["revision"],
                    "pending": (
                        {
                            "revision": r["job_revision"],
                            "settings": json.loads(r["settings"]),
                            "ready": len(json.loads(r["rendered"])),
                            "planned": len(json.loads(r["plan"])) if r["plan"] is not None else None,
                        }
                        if r["settings"]
                        else None
                    ),
                }
                for r in db.execute(
                    "SELECT p.*,g.settings,g.rendered,g.plan,g.revision AS job_revision FROM projects p LEFT JOIN generations g ON g.project_id=p.id ORDER BY p.rowid DESC"
                )
            ]
        return {
            "projects": projects,
            "auth": account,
            "models": list(self.models),
            "notice": self.notice,
            "busy": self.guard.locked(),
        }

    def sync_account(self):
        account = self.auth.accounts()
        if account["active"] != self.model_account:
            self.model_account = account["active"]
            self.models = self.auth.remembered_models()
        elif self.model_account and not any(
            a["id"] == self.model_account and a["signedIn"] for a in account["accounts"]
        ):
            self.models = []
        return account

    def add(self, filename):
        path = Path(filename).resolve()
        info = media.inspect(path)
        signature = media.fingerprint(path)
        with closing(self.db()) as db, db:
            existing = db.execute(
                "SELECT id FROM projects WHERE path=? AND signature=?", (str(path), signature)
            ).fetchone()
            if existing:
                return existing["id"]
            key = uuid.uuid4().hex
            db.execute(
                "INSERT INTO projects(id,path,signature,info) VALUES (?,?,?,?)",
                (key, str(path), signature, json.dumps(info)),
            )
        return key

    def status(self, key, state, stage, progress):
        with closing(self.db()) as db, db:
            db.execute(
                "UPDATE projects SET state=?,stage=?,progress=? WHERE id=?", (state, stage, progress, key)
            )
        self.changed()

    def prepare(self, action, args):
        if not self.guard.acquire(False):
            raise ValueError("Дождитесь завершения текущей операции.")
        self.notice = ""
        if action == "manual_save":
            try:
                self.record_manual(**args)
            except Exception:
                self.guard.release()
                raise

        def work():
            try:
                if action == "run":
                    self.process(**args)
                elif action == "revise":
                    self.revise(**args)
                elif action == "resume":
                    self.resume(**args)
                elif action == "manual_save":
                    self.resume(args["key"])
                elif action == "logout":
                    self.models = []
                    self.notice = self.auth.logout()
                else:
                    self.models = []
                    if action == "login":
                        self.auth.login(args.get("client", ""), self.announce)
                    self.announce("Проверка ответа GPT по подписке…")
                    self.models = self.auth.verify()
                    self.notice = "Подписка подтверждена ответом GPT."
            except Exception as exc:
                self.notice = (
                    str(exc)
                    if isinstance(exc, (ValueError, RuntimeError))
                    else "Ошибка подключения или обработки. Проверьте сеть, доступность модели и исходный файл."
                )
            finally:
                self.guard.release()
                self.changed()

        threading.Thread(target=work, daemon=True).start()

    def announce(self, value):
        self.notice = value
        self.changed()

    def process(
        self,
        key,
        mode,
        style,
        device,
        model,
        custom_style="",
        count=None,
        pace="rhythmic",
        template="free",
        layout_brief="",
    ):
        if (
            mode not in editor.MODES
            or device not in ("auto", "cpu")
            or not isinstance(model, str)
            or pace not in editor.PACES
        ):
            raise ValueError("Неизвестные настройки обработки.")
        editor.check_count(count)
        editor.template_brief(template, layout_brief)
        editor.style_brief(style, custom_style)
        project = self.project(key)
        settings = {
            "mode": mode,
            "style": style,
            "device": device,
            "model": model,
            "custom_style": custom_style.strip() if style == "free" else "",
            "count": count,
            "pace": pace,
            "template": template,
            "layout_brief": layout_brief.strip() if template == "free" else "",
        }
        self.start_generation(project, settings)

    def revise(
        self, key, revision, indices, command, pace="keep", model="", template="keep", layout_brief=""
    ):
        project = self.project(key)
        if not revision or project["revision"] != revision:
            raise ValueError("Версия клипов изменилась. Откройте актуальные результаты.")
        clips = json.loads(project["clips"])
        if (
            not isinstance(indices, list)
            or not indices
            or not all(type(i) is int and 0 <= i < len(clips) for i in indices)
            or len(set(indices)) != len(indices)
        ):
            raise ValueError("Выберите один или несколько клипов этой версии.")
        if (
            not isinstance(command, str)
            or len(command.strip()) > 2000
            or (not command.strip() and template == "keep" and pace == "keep")
            or pace not in (*editor.PACES, "keep")
            or not isinstance(model, str)
        ):
            raise ValueError("Выберите шаблон, динамику или опишите правку в пределах 2000 символов.")
        editor.template_brief("free" if template == "keep" else template, layout_brief)
        manifest = media.load(self.root / "projects" / key / revision / "монтаж.json")
        settings = {
            k: manifest.get(k, default)
            for k, default in (
                ("mode", "balanced"),
                ("device", "auto"),
                ("style", "story"),
                ("custom_style", ""),
                ("count", None),
                ("pace", "rhythmic"),
                ("template", "free"),
                ("layout_brief", ""),
            )
        }
        settings.update(
            model=model,
            base=revision,
            indices=sorted(indices),
            command=command.strip(),
            revision_pace=pace,
            revision_template=template,
            revision_layout_brief=layout_brief.strip() if template == "free" else "",
        )
        self.start_generation(project, settings)

    def manual_project(self, key, revision):
        project = self.project(key)
        if revision != project["revision"]:
            raise ValueError("Версия проекта изменилась. Откройте редактор заново.")
        path = Path(project["path"])
        if not path.is_file() or media.fingerprint(path) != project["signature"]:
            raise ValueError("Исходная запись изменилась или перемещена.")
        return project

    def manual_settings(self, project):
        settings = dict(
            mode="balanced",
            device="auto",
            style="story",
            custom_style="",
            count=None,
            pace="rhythmic",
            template="free",
            layout_brief="",
            model="",
        )
        if project["revision"]:
            manifest = media.load(
                self.root / "projects" / project["id"] / project["revision"] / "монтаж.json"
            )
            settings.update({k: manifest[k] for k in settings if k in manifest})
        return settings

    def manual_recognize(self, key, revision, cuts):
        project = self.manual_project(key, revision)
        info = json.loads(project["info"])
        if (
            not isinstance(cuts, list)
            or not 1 <= len(cuts) <= 256
            or not all(
                isinstance(c, dict)
                and manual.number(c.get("start"), 0, info["duration"])
                and manual.number(c.get("end"), c["start"], info["duration"])
                and c["start"] < c["end"]
                for c in cuts
            )
        ):
            raise ValueError("Проверьте границы фрагментов.")
        settings = self.manual_settings(project)
        words = media.transcribe(
            Path(project["path"]),
            info,
            self.root / "cache" / project["signature"],
            editor.MODES[settings["mode"]][0],
            settings["device"],
            lambda *_: None,
            cuts,
        )
        return sorted(
            (w for w in words if any(c["start"] < w[1] and c["end"] > w[0] for c in cuts)), key=lambda w: w[0]
        )

    def manual_open(self, key, revision, index=None):
        project = self.manual_project(key, revision)
        clips = json.loads(project["clips"])
        if index is None:
            length = json.loads(project["info"])["duration"]
            return dict(
                manual=True,
                title=f"Клип {len(clips) + 1}",
                hook="",
                thumbnail="",
                description="",
                reason="",
                score=0,
                hashtags=[],
                subtitles="highlight",
                captions=[],
                texts=[],
                cuts=[dict(start=0, end=min(30, length), layout="wide", anchor=0.5, zoom=1, effect="none")],
            )
        if type(index) is not int or not 0 <= index < len(clips):
            raise ValueError("Клип недоступен.")
        clip = clips[index]
        clip["manual"] = True
        if "captions" not in clip:
            clip["captions"] = self.manual_recognize(key, revision, clip["cuts"])
        clip.setdefault("texts", [])
        return clip

    def checked_edit(self, key, revision, clip):
        project = self.manual_project(key, revision)
        info = json.loads(project["info"])
        editor.validate({"clips": [clip]}, 0, info["duration"])
        if not clip.get("manual") or "captions" not in clip:
            raise ValueError("Отсутствуют слои ручного монтажа.")
        return project, info

    def manual_frame(self, key, revision, clip, time):
        project, info = self.checked_edit(key, revision, clip)
        if not manual.number(time, 0, sum(c["end"] - c["start"] for c in clip["cuts"]) + 0.01):
            raise ValueError("Выберите позицию на монтажной шкале.")
        return media.preview_frame(Path(project["path"]), info, clip, time)

    def manual_source(self, key, revision, time):
        project = self.manual_project(key, revision)
        info = json.loads(project["info"])
        if not manual.number(time, 0, info["duration"] + 0.001):
            raise ValueError("Позиция находится за границами записи.")
        aspect = info.get("displayAspect", info["width"] / info["height"])
        width = max(2, 2 * round(min(960, 680 * aspect) / 2))
        height = max(2, 2 * round(width / aspect / 2))
        jpg = media.ffmpeg(
            [
                "-ss",
                min(time, max(0, info["duration"] - 0.1)),
                "-i",
                project["path"],
                "-map",
                f"0:{info['video']}",
                "-vf",
                f"scale={width}:{height},setsar=1",
                "-frames:v",
                1,
                "-c:v",
                "mjpeg",
                "-q:v",
                3,
                "-f",
                "image2pipe",
                "pipe:1",
            ]
        )
        if not jpg:
            raise ValueError("Не удалось прочитать кадр. Сдвиньте курсор немного раньше.")
        return "data:image/jpeg;base64," + base64.b64encode(jpg).decode("ascii")

    def manual_movie(self, key, revision, clip):
        project, info = self.checked_edit(key, revision, clip)
        directory = self.root / "previews" / key
        directory.mkdir(exist_ok=True, parents=True)
        token = hashlib.sha256(json.dumps(clip, sort_keys=True).encode()).hexdigest()[:32]
        output = directory / (token + ".mp4")
        if not output.is_file():
            media.render(Path(project["path"]), info, [], clip, output, preview=True)
        output.touch()
        for stale in sorted(directory.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)[3:]:
            try:
                stale.unlink()
            except PermissionError:
                pass
        return f"streamclip://media/{key}/preview/{token}"

    def record_manual(self, key, revision, index, clip):
        project, _ = self.checked_edit(key, revision, clip)
        clips = json.loads(project["clips"])
        if index is None:
            index = len(clips)
            clips.append(clip)
        elif type(index) is int and 0 <= index < len(clips):
            clips[index] = clip
        else:
            raise ValueError("Клип недоступен.")
        settings = self.manual_settings(project)
        settings.update(base=revision, indices=[index], command="Ручной монтаж", manual_edit=True)
        self.record_generation(project, settings, clips)

    def start_generation(self, project, settings):
        self.record_generation(project, settings)
        self.continue_generation(project)

    def record_generation(self, project, settings, plan=None):
        key = project["id"]
        revision = uuid.uuid4().hex
        with closing(self.db()) as db, db:
            if "base" in settings:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT revision FROM projects WHERE id=?", (key,)).fetchone()
                if (
                    current["revision"] != settings["base"]
                    or db.execute("SELECT 1 FROM generations WHERE project_id=?", (key,)).fetchone()
                ):
                    raise ValueError("Завершите текущую задачу и выберите клипы актуальной версии.")
            db.execute(
                "INSERT OR REPLACE INTO generations(project_id,revision,settings,plan) VALUES(?,?,?,?)",
                (
                    key,
                    revision,
                    json.dumps(settings, ensure_ascii=False),
                    json.dumps(plan, ensure_ascii=False) if plan is not None else None,
                ),
            )
            db.execute("UPDATE projects SET state='running',stage='Подготовка',progress=0 WHERE id=?", (key,))

    def revised_plan(self, path, info, words, cache, settings, originals, revision, update):
        clips = list(originals)
        completed = cache / ("revision-" + revision)
        completed.mkdir(exist_ok=True)
        indices = settings["indices"]
        brief = editor.style_brief(settings["style"], settings["custom_style"])
        for j, i in enumerate(indices):
            update(f"GPT правит клип {i + 1} · {j + 1} из {len(indices)}", 50 + round(27 * j / len(indices)))
            checkpoint = completed / f"{i}.json"
            clip = media.cached(checkpoint, lambda c: editor.validate({"clips": [c]}, 0, info["duration"]))
            if clip is None:
                override = settings["revision_pace"]
                pace = originals[i].get("pace", settings["pace"]) if override == "keep" else override
                clip = editor.revise_clip(
                    self.auth,
                    settings["model"],
                    path,
                    info,
                    words,
                    originals[i],
                    settings["command"],
                    pace,
                    override != "keep",
                    brief,
                    cache,
                    template=settings.get("revision_template", "keep"),
                    layout_brief=settings.get("revision_layout_brief", ""),
                )
                media.save(checkpoint, clip)
            clips[i] = clip
        return clips

    def resume(self, key):
        self.continue_generation(self.project(key))

    def continue_generation(self, project):
        key = project["id"]
        with closing(self.db()) as db:
            job = db.execute("SELECT * FROM generations WHERE project_id=?", (key,)).fetchone()
        if not job:
            raise ValueError("В этом проекте нет незавершённой генерации.")
        revision = job["revision"]
        settings = json.loads(job["settings"])
        settings.setdefault("pace", "rhythmic")
        settings.setdefault("template", "free")
        settings.setdefault("layout_brief", "")
        editing = "base" in settings
        originals = json.loads(project["clips"]) if editing else []
        path = Path(project["path"])
        info = json.loads(project["info"])
        output = self.root / "projects" / key / revision

        def update(stage, percent):
            self.status(key, "running", stage, percent)

        try:
            if editing and settings["base"] != project["revision"]:
                raise ValueError("Исходная версия правки изменилась.")
            if not path.is_file() or media.fingerprint(path) != project["signature"]:
                raise ValueError(
                    "Исходная запись изменилась или перемещена. Верните исходный файл либо импортируйте запись заново."
                )
            cache = self.root / "cache" / project["signature"]
            clips = json.loads(job["plan"]) if job["plan"] is not None else None
            local_layout = (
                editing
                and settings.get("revision_template") == "wide"
                and not settings["command"]
                and settings.get("revision_pace") == "keep"
            )
            if clips is None and not local_layout:
                update("Проверка доступа к GPT", 1)
                self.sync_account()
                if not self.models:
                    self.models = self.auth.verify()
                else:
                    self.auth.access()
                model = settings["model"] or self.models[0]
                if model not in self.models:
                    raise ValueError("Выберите модель, доступную по текущей подписке.")
                settings["model"] = model
                with closing(self.db()) as db, db:
                    db.execute(
                        "UPDATE generations SET settings=? WHERE project_id=?",
                        (json.dumps(settings, ensure_ascii=False), key),
                    )
            words = (
                []
                if settings.get("manual_edit")
                else media.transcribe(
                    path, info, cache, editor.MODES[settings["mode"]][0], settings["device"], update
                )
            )
            if clips is None and editing:
                clips = self.revised_plan(path, info, words, cache, settings, originals, revision, update)
            elif clips is None:
                clips = editor.plan(
                    self.auth,
                    settings["model"],
                    path,
                    info["duration"],
                    words,
                    cache,
                    settings["mode"],
                    settings["style"],
                    update,
                    custom_style=settings["custom_style"],
                    count=settings["count"],
                    pace=settings["pace"],
                    template=settings["template"],
                    layout_brief=settings["layout_brief"],
                )
                brief = editor.style_brief(settings["style"], settings["custom_style"])
                for i, clip in enumerate(clips):
                    update(f"Проверка предмета в кадре · {i + 1} из {len(clips)}", 77)
                    clips[i] = {
                        **framing.ground(
                            self.auth,
                            settings["model"],
                            path,
                            info,
                            words,
                            clip,
                            cache,
                            brief,
                            settings["template"],
                            settings["layout_brief"],
                        ),
                        "pace": settings["pace"],
                        "template": settings["template"],
                        "layout_brief": settings["layout_brief"],
                    }
            if job["plan"] is None:
                with closing(self.db()) as db, db:
                    db.execute(
                        "UPDATE generations SET plan=? WHERE project_id=?",
                        (json.dumps(clips, ensure_ascii=False), key),
                    )
            if not clips:
                with closing(self.db()) as db, db:
                    db.execute(
                        "UPDATE projects SET state='empty',stage='GPT не нашёл подходящих моментов.',progress=100 WHERE id=?",
                        (key,),
                    )
                    db.execute("DELETE FROM generations WHERE project_id=?", (key,))
                self.changed()
                return
            output.mkdir(parents=True, exist_ok=True)
            rendered = json.loads(job["rendered"])
            for i, clip in enumerate(clips):
                filename = f"{i + 1:02}.mp4"
                dest = output / filename
                update(f"Экспорт клипа {i + 1} из {len(clips)}", 78 + round(21 * i / len(clips)))
                if filename in rendered and dest.is_file() and self.file_digest(dest) == rendered[filename]:
                    continue
                previous_file = self.root / "projects" / key / project["revision"] / filename
                render_fields = ("cuts", "hook", "subtitles", "pace", "captions", "texts", "caption_style")
                if (
                    editing
                    and i < len(originals)
                    and previous_file.is_file()
                    and all(clip.get(k) == originals[i].get(k) for k in render_fields)
                ):
                    shutil.copyfile(previous_file, dest)
                else:
                    if settings.get("manual_edit") and "captions" not in clip:
                        words = self.manual_recognize(key, project["revision"], clip["cuts"])
                    media.render(path, info, words, clip, dest, settings["device"] == "auto")
                rendered[filename] = self.file_digest(dest)
                with closing(self.db()) as db, db:
                    db.execute(
                        "UPDATE generations SET rendered=? WHERE project_id=?", (json.dumps(rendered), key)
                    )
            media.save(
                output / "монтаж.json",
                {
                    "version": 6,
                    "source": path.name,
                    **{
                        k: settings[k]
                        for k in (
                            "mode",
                            "style",
                            "device",
                            "model",
                            "custom_style",
                            "count",
                            "pace",
                            "template",
                            "layout_brief",
                        )
                    },
                    "clips": clips,
                },
            )
            count = settings["count"]
            summary = (
                f"Готово. Найдено {len(clips)} из {count} запрошенных моментов."
                if count is not None and len(clips) < count
                else f"Готово. Клипов: {len(clips)}."
            )
            if editing:
                changes = sum(a != b for a, b in zip(originals, clips))
                summary = (
                    f"Правки применены. Изменено клипов: {changes} из {len(settings['indices'])}."
                    if changes
                    else "GPT вернул прежний план. Уточните, что изменить."
                )
            if settings.get("manual_edit"):
                summary = "Ручной монтаж сохранён. Клип готов к экспорту."
            with closing(self.db()) as db, db:
                db.execute(
                    "UPDATE projects SET state='done',stage=?,progress=100,clips=?,revision=? WHERE id=?",
                    (summary, json.dumps(clips, ensure_ascii=False), revision, key),
                )
                db.execute("DELETE FROM generations WHERE project_id=?", (key,))
        except Exception as exc:
            message = (
                str(exc)
                if isinstance(exc, (ValueError, RuntimeError))
                else "Не удалось завершить обработку. Проверьте сеть, запись и свободное место."
            )
            with closing(self.db()) as db, db:
                db.execute("UPDATE projects SET state='error',stage=? WHERE id=?", (message, key))
            self.changed()
            raise
        self.changed()

    @staticmethod
    def file_digest(path):
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest()

    def asset(self, key, index=None, revision=None, preview=None):
        p = self.project(key)
        if preview is not None:
            if not isinstance(preview, str) or not re.fullmatch("[a-f0-9]{32}", preview):
                raise ValueError("Предпросмотр недоступен.")
            return str(self.root / "previews" / p["id"] / (preview + ".mp4"))
        if index is None:
            return p["path"]
        clips = json.loads(p["clips"])
        if revision != p["revision"] or type(index) is not int or not 0 <= index < len(clips):
            raise ValueError("Клип недоступен.")
        return str(self.root / "projects" / key / p["revision"] / f"{index + 1:02}.mp4")

    def publish_verified_project(self, key, library):
        """Publish one finished diagnostic project without touching active desktop jobs."""
        p = self.project(key)
        if p["state"] != "done" or not p["revision"]:
            raise ValueError("У проекта пока нет проверенного экспорта.")
        target_key = uuid.uuid4().hex
        folder = library.root / "projects" / target_key
        folder.mkdir(parents=True)
        try:
            shutil.copytree(self.root / "projects" / key / p["revision"], folder / p["revision"])
            with closing(library.db()) as db, db:
                db.execute(
                    "INSERT INTO projects(id,path,signature,info,state,stage,progress,clips,revision) "
                    "VALUES(?,?,?,?,'done','Готово',100,?,?)",
                    (target_key, p["path"], p["signature"], p["info"], p["clips"], p["revision"]),
                )
        except Exception:
            shutil.rmtree(folder)
            raise
        return target_key

    def export(self, key, destination):
        p = self.project(key)
        if not p["revision"]:
            raise ValueError("В проекте пока нет готовых клипов.")
        final = Path(destination) / f"StreamClip-{key[:8]}-{uuid.uuid4().hex[:6]}"
        tmp = final.with_suffix(".part")
        try:
            shutil.copytree(self.root / "projects" / key / p["revision"], tmp)
            tmp.rename(final)
        finally:
            if tmp.exists():
                shutil.rmtree(tmp)
        return str(final)
