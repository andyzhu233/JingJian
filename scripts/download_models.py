"""Prepare the fixed model resources; run with backend/.venv/Scripts/python.exe."""
import argparse
import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from importlib.util import find_spec
from pathlib import Path

import requests

REPO = Path(__file__).resolve().parents[1]
manifest = json.loads((REPO / "models/manifest.json").read_text(encoding="utf-8"))
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--check-only", action="store_true")
parser.add_argument("--offline", action="store_true", help="Use verified local resources only")
parser.add_argument("--target-root", type=Path, default=REPO, help="Repository-layout destination root")
parser.add_argument("--only", nargs="+", choices=[m["id"] for m in manifest["weights"]] + ["hivision-source", "human-parser-metadata"], help="Select resources for targeted installation checks; default: all")
args = parser.parse_args()
root = args.target_root.resolve()


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(url, destination, expected):
    if destination.is_file() and sha256(destination) == expected:
        print(f"SKIP {destination}", flush=True)
        return
    if args.check_only:
        raise ValueError(f"Missing or SHA256 mismatch: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".part")
    if partial.is_file() and sha256(partial) == expected:
        os.replace(partial, destination)
        print(f"PUBLISH verified partial {destination}", flush=True)
        return
    if args.offline:
        raise ValueError(f"Missing verified local file in offline mode: {destination}")
    urls = [url]
    if url.startswith("https://huggingface.co/"):
        urls.insert(0, url.replace("https://huggingface.co/", "https://hf-mirror.com/", 1))
    for index, candidate in enumerate(urls):
        offset = partial.stat().st_size if partial.exists() else 0
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        print(f"DOWNLOAD {candidate} offset={offset}", flush=True)
        try:
            with requests.get(candidate, headers=headers, stream=True, timeout=(15, 60)) as response:
                response.raise_for_status()
                if offset and response.status_code == 206:
                    if not response.headers["Content-Range"].startswith(f"bytes {offset}-"):
                        raise ValueError(f"Incorrect Content-Range for {destination}")
                    mode = "ab"
                else:
                    mode = "wb"
                    if offset:
                        print("Server returned full content; restarting this partial", flush=True)
                with partial.open(mode) as stream:
                    for chunk in response.iter_content(1024 * 1024):
                        stream.write(chunk)
        except requests.RequestException as error:
            print(f"Download failed: {type(error).__name__}: {error}", flush=True)
            if index + 1 == len(urls):
                raise
            print("Trying the official source with the retained partial", flush=True)
            continue
        if sha256(partial) != expected:
            raise ValueError(f"Downloaded SHA256 mismatch: {partial}")
        os.replace(partial, destination)
        print(f"VERIFIED {destination}", flush=True)
        return


for model in manifest["weights"]:
    if args.only and model["id"] not in args.only:
        continue
    for artifact in model["artifacts"]:
        destination = root / model["local_directory"] / artifact["path"]
        if model["id"] != "hivision-mtcnn":
            download(artifact["download_url"], destination, artifact["sha256"])
            continue
        if destination.is_file() and sha256(destination) == artifact["sha256"]:
            print(f"SKIP {destination}", flush=True)
            continue
        if args.check_only:
            raise ValueError(f"Missing or SHA256 mismatch: {destination}")
        source = Path(find_spec("mtcnnruntime").origin).parent / "weights" / artifact["path"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".part")
        shutil.copyfile(source, partial)
        if sha256(partial) != artifact["sha256"]:
            raise ValueError(f"MTCNN SHA256 mismatch: {source}")
        os.replace(partial, destination)
        print(f"COPIED verified MTCNN {destination}", flush=True)

def fix_lut(content):
    previous = b'default_lut = cv2.imread(os.path.join(base_dir, "lut/lut_origin.png"))'
    current = (
        b'default_lut = cv2.imdecode(np.fromfile(os.path.join(base_dir, "lut/lut_origin.png"), '
        b'dtype=np.uint8), cv2.IMREAD_COLOR)'
    )
    if content.count(previous) != 1:
        raise ValueError("Unexpected Hivision LUT loader")
    return content.replace(previous, current)


def upgrade_hivision(directory, source):
    # Only replace the two known legacy files. Preserve local edits and support interrupted upgrades.
    key = "hivision/plugin/beauty/whitening.py"
    legacy = {
        key: "60808d5ed91c0bff874a1e6c9bb8b582d66d6c2fffcc012b9c10d5ee3af88d09",
        "LOCAL_CHANGES.txt": "18aa0afe1e6ffe64b1ad5b15c180558afdfdc8a283bc322ba821527b87e1f7ee",
    }
    updates = []
    for name, expected in source["files"].items():
        path = directory / name
        if not path.is_file():
            continue
        actual = sha256(path)
        if actual == expected:
            continue
        if actual != legacy.get(name):
            raise ValueError(f"Hivision source changed, refusing to overwrite: {name}")
        content = fix_lut(path.read_bytes()) if name == key else source["local_changes"].encode()
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError(f"Unexpected Hivision upgrade result: {name}")
        updates.append((path, content, actual))
    for path, content, previous in updates:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            stage = Path(stream.name)
            stream.write(content)
        try:
            if sha256(path) != previous:
                raise ValueError("Hivision source changed during upgrade")
            os.replace(stage, path)
        finally:
            stage.unlink(missing_ok=True)
source = manifest["hivision_source"]
if not args.only or source["id"] in args.only:
    directory = root / source["local_directory"]
    if not args.check_only:
        upgrade_hivision(directory, source)
    valid = all((directory / name).is_file() and sha256(directory / name) == digest for name, digest in source["files"].items())
    if valid:
        print(f"SKIP verified patched Hivision source ({len(source['files'])} files)", flush=True)
    else:
        if args.check_only:
            raise ValueError(f"Hivision source missing or changed: {directory}")
        archive = root / "models/hivision/.downloads/source.zip"
        download(source["download_url"], archive, source["archive_sha256"])
        prefix = f"HivisionIDPhotos-{source['revision']}/"
        with zipfile.ZipFile(archive) as zipped:
            for name, expected in source["files"].items():
                if name == "LOCAL_CHANGES.txt":
                    content = source["local_changes"].encode("utf-8")
                elif name == "UPSTREAM_REVISION":
                    content = source["revision_file_text"].encode("utf-8")
                else:
                    content = zipped.read(prefix + name)
                    if name == "hivision/plugin/beauty/__init__.py":
                        content = b'"""CPU smoke snapshot: import inference handlers directly, without the Gradio demo."""\n'
                    elif name == "hivision/plugin/beauty/whitening.py":
                        text = content.decode("utf-8").replace("import gradio as gr\n", "")
                        content = fix_lut(text.split("# 启动Gradio应用\n")[0].encode("utf-8"))
                if hashlib.sha256(content).hexdigest() != expected:
                    raise ValueError(f"Patched Hivision SHA256 mismatch: {name}")
                destination = directory / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                partial = destination.with_name(destination.name + ".part")
                partial.write_bytes(content)
                os.replace(partial, destination)
        print(f"VERIFIED patched Hivision source ({len(source['files'])} files)", flush=True)

metadata = manifest["human_parser_metadata"]
if not args.only or metadata["id"] in args.only:
    for artifact in metadata["artifacts"]:
        download(artifact["download_url"], root / metadata["local_directory"] / artifact["path"], artifact["sha256"])
    reference = root / metadata["local_directory"] / metadata["ref_path"]
    if reference.is_file() and reference.read_text(encoding="utf-8") == metadata["revision"]:
        print("SKIP fixed Human Parser refs/main", flush=True)
    else:
        if args.check_only:
            raise ValueError(f"Missing or incorrect Human Parser ref: {reference}")
        reference.parent.mkdir(parents=True, exist_ok=True)
        partial = reference.with_name(reference.name + ".part")
        partial.write_text(metadata["revision"], encoding="utf-8")
        os.replace(partial, reference)
        print("WROTE fixed Human Parser refs/main", flush=True)
print("Model resources verified", flush=True)
# JJ-A04-v1 e3072b6cb43efb044598e9c4b3c8702c4abf7f43 c8f6a462e3ee96b11d53267179d9b52e4411ead7dbd5ad634174eaacff897144
