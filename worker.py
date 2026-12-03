import argparse
import json
import os
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from engine import editor, media
from engine.auth import ChatGPT
from engine.studio import Studio


def main():
    if os.name == "nt":
        import ctypes

        # Return codec / driver load errors to the studio instead of a Windows error dialog.
        kernel = ctypes.windll.kernel32
        kernel.SetErrorMode(kernel.GetErrorMode() | 0x0001 | 0x0002 | 0x8000)
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path(os.environ["LOCALAPPDATA"]) / "StreamClip AI")
    parser.add_argument("--render-plan", type=Path, help="Повторно собрать клипы по сохранённому JSON-плану")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--verify-subscription", action="store_true")
    parser.add_argument(
        "--check-and-edit",
        type=Path,
        metavar="VIDEO",
        help="Проверить подписку и выполнить монтаж тестовой записи",
    )
    options = parser.parse_args()
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    lock = threading.Lock()

    def send(value):
        with lock:
            print(json.dumps(value, ensure_ascii=False, allow_nan=False), flush=True)

    if options.check_and_edit:
        from scripts.check_subscription import run_check

        raise SystemExit(run_check(options.check_and_edit, options.data / "verification"))
    options.data.mkdir(parents=True, exist_ok=True)
    if options.verify_subscription:
        send({"models": ChatGPT(options.data).verify()})
        return
    if options.render_plan:
        if not options.input or not options.output:
            parser.error("Укажите --input и новую папку --output.")
        source = options.input.resolve()
        info = media.inspect(source)
        plan = media.load(options.render_plan)
        clips = plan["clips"]
        if not isinstance(clips, list) or not clips:
            parser.error("В монтажном плане должен быть хотя бы один клип.")
        for clip in clips:
            editor.validate({"clips": [clip]}, 0, info["duration"])
        mode = plan.get("mode", "economy")
        cache = options.data.resolve() / "cache" / media.fingerprint(source)
        words = (
            []
            if all("captions" in clip for clip in clips)
            else media.transcribe(
                source,
                info,
                cache,
                editor.MODES[mode][0],
                "auto",
                lambda stage, percent: send({"stage": stage, "progress": percent}),
            )
        )
        if options.output.exists():
            parser.error("Выберите новую папку для результата.")
        options.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=options.output.parent) as tmp:
            output = Path(tmp) / "export"
            output.mkdir()
            for i, clip in enumerate(clips):
                media.render(source, info, words, clip, output / f"{i + 1:02}.mp4", True)
            media.save(output / "монтаж.json", plan)
            output.rename(options.output)
        return
    app = Studio(options.data, lambda: send({"event": "changed"}))
    methods = {"state": app.state, "add": app.add, "asset": app.asset, "export": app.export}
    reads = {
        "manual_open": app.manual_open,
        "manual_recognize": app.manual_recognize,
        "manual_source": app.manual_source,
        "manual_frame": app.manual_frame,
        "manual_movie": app.manual_movie,
    }
    methods.update(reads)

    def dispatch(req):
        request_id = None
        try:
            request_id, method, params = req["id"], req["method"], req.get("params", {})
            if method in ("login", "verify", "logout", "run", "resume", "revise", "manual_save"):
                result = app.prepare(method, params)
            else:
                result = methods[method](**params)
            send({"id": request_id, "result": result})
        except Exception as exc:
            send(
                {
                    "id": request_id,
                    "error": str(exc)
                    if isinstance(exc, (ValueError, RuntimeError))
                    else "Не удалось выполнить операцию.",
                }
            )

    with ThreadPoolExecutor(max_workers=1) as preview_jobs:
        for line in sys.stdin:
            try:
                req = json.loads(line)
            except ValueError:
                send({"id": None, "error": "Некорректный запрос."})
                continue
            if req.get("method") in reads:
                preview_jobs.submit(dispatch, req)
            else:
                dispatch(req)


if __name__ == "__main__":
    main()
