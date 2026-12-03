"""Собрать и проверить архив исходников для GitHub по явному списку файлов."""

import getpass
import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = tuple(
    """
.gitignore Check-StreamClip.cmd README.md index.html package.json package-lock.json
requirements.txt requirements.lock.txt tsconfig.json worker.py
desktop/main.cjs desktop/media.cjs desktop/preload.cjs desktop/studio.ico
engine/auth.py engine/editor.py engine/framing.py engine/manual.py engine/media.py engine/panels.py engine/studio.py samples/jump.mp4
scripts/build.py scripts/check_subscription.py scripts/package_source.py
tests/preview.test.cjs tests/test_engine.py tests/test_manual.py tests/test_release.py tests/test_revisions.py tests/test_templates.py
ui/main.tsx ui/ManualEditor.tsx ui/LayerCanvas.tsx ui/montage.ts ui/manual.css ui/studio.css
""".split()
)

# Only the project icon and the synthetic Russian speech sample may be distributed as binary data.
BINARY = {
    "desktop/studio.ico": "5740b8abb73f17a14acbb03fe1705242555ebed8b11d56523168505dad15e707",
    "samples/jump.mp4": "deca143e6118e802ccb5d09e9226f467680acef7b7d6380cffde479adcab435c",
}
PATTERNS = [
    r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----",
    r"\bsk-[A-Za-z0-9_-]{20,}",
    r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}",
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{8,}",
    r"https?://[^/\s@]+:[^/\s@]+@",
    r"(?i)(?:[a-z]:[/\\]+users[/\\]+|/(?:home|Users)/)[\w.-]+",
    r"(?i)\bbearer\s+[A-Za-z0-9_./+=-]{16,}",
    r"(?i)(?:_authToken|client_secret|api_key|password|access_token|refresh_token|id_token)['\"]?"
    r"\s*[:=]\s*['\"][A-Za-z0-9_./+=-]{16,}['\"]",
]


def ignore_text():
    dirs = sorted({name.split("/")[0] for name in PUBLIC if "/" in name})
    lines = ["# В Git попадают только файлы комплекта исходников.", "*"]
    return "\n".join(lines + ["!/" + d + "/" for d in dirs] + ["!/" + name for name in sorted(PUBLIC)]) + "\n"


def inspect_file(name, data):
    if name in BINARY:
        if hashlib.sha256(data).hexdigest() != BINARY[name]:
            raise ValueError(f"Изменён двоичный файл {name}. Проверьте содержимое и метаданные.")
        return
    source = data.decode("utf-8-sig")
    user = getpass.getuser().casefold()
    if (
        len(user) >= 4
        and user not in ("root", "user", "admin", "runner", "administrator", "test", "build", "windows")
        and re.search(r"(?<!\w)" + re.escape(user) + r"(?!\w)", source.casefold())
    ) or any(re.search(pattern, source) for pattern in PATTERNS):
        raise ValueError(f"Возможны секрет или персональные данные в {name}.")
    addresses = re.findall(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", source)
    if any(not address.endswith("@example.invalid") for address in addresses):
        raise ValueError(f"Проверьте адрес электронной почты в {name}.")
    if name == "package-lock.json":
        for entry in json.loads(source)["packages"].values():
            if "resolved" in entry:
                u = urlsplit(entry["resolved"])
                if (u.scheme, u.netloc) != ("https", "registry.npmjs.org") or u.query or u.fragment:
                    raise ValueError("В lock-файле обнаружена нестандартная ссылка на пакет.")
    if name == ".gitignore" and source.splitlines() != ignore_text().splitlines():
        raise ValueError("Списки файлов для Git и архива расходятся.")


def write_archive(root, destination):
    root = root.resolve()
    destination.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False, suffix=".part") as f:
        temp = Path(f.name)
    try:
        with zipfile.ZipFile(temp, "w") as archive:
            for name in sorted(PUBLIC):
                path = root / name
                for component in (path, *path.parents):
                    if component == root:
                        break
                    if (
                        component.is_symlink()
                        or getattr(component.lstat(), "st_file_attributes", 0)
                        & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    ):
                        raise ValueError(f"Ссылка в пути {name}.")
                data = path.read_bytes()
                inspect_file(name, data)
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(temp) as archive:
            if archive.namelist() != sorted(PUBLIC) or archive.testzip() is not None:
                raise ValueError("Содержимое архива не прошло проверку.")
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


if __name__ == "__main__":
    version = json.loads((ROOT / "package.json").read_text("utf-8"))["version"]
    output = ROOT / "release" / f"StreamClip-AI-{version}-source.zip"
    write_archive(ROOT, output)
    print(f"{output.name} · проверено файлов: {len(PUBLIC)}")
