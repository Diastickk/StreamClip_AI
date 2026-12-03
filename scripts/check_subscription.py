"""Проверка реального входа и монтажа в профиле Windows пользователя."""

import argparse
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from engine import media
from engine.auth import ChatGPT, SignInRequired
from engine.studio import Studio


def check(source, work, account):
    work.mkdir(parents=True, exist_ok=False)
    report = {"subscriptionVerified": False, "rendered": False}

    def stage(message):
        report["stage"] = message
        media.save(work / "result.json", report)
        print(message, flush=True)

    try:
        stage("Проверка записи")
        media.inspect(source)
        state = account.accounts()
        active = state["active"]
        if not any(a["id"] == active and a["signedIn"] for a in state["accounts"]):
            stage("Ожидание входа через ChatGPT")
            account.login(active, stage)
        stage("Запрос контрольного ответа у GPT")
        try:
            models = account.verify()
        except SignInRequired:
            stage("Срок предыдущего входа истёк. Подтвердите вход в браузере.")
            account.login(account.accounts()["active"], stage)
            models = account.verify()
        report.update(subscriptionVerified=True, model=models[0])
        stage("Подписка подтверждена. Начинаю монтаж тестовой записи.")
        # A fresh project ensures that success requires a new editing decision from GPT.
        studio = Studio(work / "studio", account=account)
        studio.models = models
        key = studio.add(source)

        def progress():
            project = studio.project(key)
            if project["state"] == "running":
                print(f"{project['progress']}%  {project['stage']}", flush=True)

        studio.changed = progress
        studio.process(key, "economy", "story", "auto", models[0])
        project = studio.project(key)
        if project["state"] == "empty":
            stage("Подписка работает. GPT не выбрал момент в этой записи.")
            return 2
        if project["state"] != "done":
            raise RuntimeError("Монтаж завершился без готового результата.")
        export = Path(studio.export(key, work))
        clips = sorted(export.glob("*.mp4"))
        if not clips:
            raise RuntimeError("В экспорте отсутствует видео.")
        report.update(rendered=True, files=[str(p.relative_to(work)) for p in clips])
        library = Studio(account.path.parent, account=account, recover_interrupted=False)
        report["projectId"] = studio.publish_verified_project(key, library)
        stage("Готово. GPT выбрал момент, проверенные клипы добавлены в проекты StreamClip AI.")
        print(export, flush=True)
        return 0
    except Exception as exc:
        # The report is shareable. Never record OAuth data, server bodies or tracebacks in it.
        message = (
            str(exc)
            if isinstance(exc, (RuntimeError, ValueError))
            else f"Ошибка проверки ({type(exc).__name__})."
        )
        stage(message)
        return 1


def run_check(source, report_parent):
    account_path = Path(os.environ["APPDATA"]) / "streamclip-ai"
    account_path.mkdir(parents=True, exist_ok=True)
    work = report_parent / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
    print("StreamClip AI использует лимит ChatGPT для контрольного запроса и выбора момента.")
    print("В GPT отправятся текст и уменьшенные кадры тестовой записи. Отчёт:", work)
    return check(source.resolve(), work, ChatGPT(account_path))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=ROOT / "samples" / "jump.mp4")
    sys.exit(run_check(parser.parse_args().input, ROOT / ".local-data" / "verification"))
