#!/usr/bin/env python3
"""Transfer missing AOSP r52 Git refs into an existing Repo checkout."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tarfile
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET

TAG = "android-8.1.0_r52"
REF = "refs/tags/" + TAG
REPO = "mohamadiank/romdownload"
ROOT = Path.cwd()

def run(*args, **kw):
    return sp.run([str(x) for x in args], check=True, **kw)

def out(*args):
    return sp.check_output([str(x) for x in args], text=True).strip()

def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def key(name):
    return name.replace("/", "-") + "-" + hashlib.sha256(name.encode()).hexdigest()[:10]

def safe(name):
    return isinstance(name, str) and all(
        re.fullmatch(r"[A-Za-z0-9_.+-]+", x) and x not in (".", "..")
        for x in name.split("/")
    )

def active():
    if not (ROOT / ".repo").is_dir():
        raise SystemExit("Run from existing LineageOS checkout root.")
    paths = set(out("repo", "list", "-a", "-p").splitlines())
    with tempfile.TemporaryDirectory() as td:
        mf = Path(td) / "manifest.xml"
        run("repo", "manifest", "-o", mf, stdout=sys.stderr)
        root = ET.parse(mf).getroot()
    default = root.find("default")
    remotes = {r.attrib["name"]: r for r in root.findall("remote")}
    for p in root.iter("project"):
        name = p.attrib["name"]
        path = p.get("path", name)
        remote = p.get("remote", default.get("remote"))
        if path not in paths or remote != "aosp":
            continue
        revision = p.get("revision") or remotes[remote].get("revision") or default.get("revision")
        if revision not in (REF, TAG):
            print("Skipping non-r52 dependency:", name, file=sys.stderr)
            continue
        if not safe(name) or not safe(path):
            raise SystemExit("Invalid manifest path: " + path)
        yield name, path

def gitdir(path):
    return ROOT / ".repo" / "projects" / (path + ".git")

def have(path):
    gd = gitdir(path)
    return gd.is_dir() and sp.run(
        ["git", "--git-dir", str(gd), "cat-file", "-e", REF + "^{tree}"],
        stdout=sp.DEVNULL, stderr=sp.DEVNULL
    ).returncode == 0

def plan():
    names = sorted({n for n, p in active() if not have(p)})
    print(json.dumps(names, separators=(",", ":")))
    print(f"{len(names)} missing AOSP projects", file=sys.stderr)
    if len(names) > 256:
        print("Split into batches of at most 256.", file=sys.stderr)

def validate():
    names = json.loads(os.environ["REQUESTED"])
    if not isinstance(names, list) or not 1 <= len(names) <= 256 or not all(map(safe, names)):
        raise SystemExit("Expected JSON array of 1..256 project names")
    url = "https://raw.githubusercontent.com/LineageOS/android/lineage-15.1/default.xml"
    with urllib.request.urlopen(url, timeout=60) as response:
        root = ET.fromstring(response.read())
    allowed = {p.attrib["name"] for p in root.iter("project") if p.get("remote") == "aosp"}
    unknown = set(names) - allowed
    if unknown:
        raise SystemExit("Not in upstream Oreo AOSP manifest: " + ", ".join(sorted(unknown)))
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        print("projects=" + json.dumps(sorted(set(names)), separators=(",", ":")), file=f)
        print("tag=oreo-r52-" + os.environ["GITHUB_RUN_ID"], file=f)

def fetch(name, dest):
    if not safe(name):
        raise SystemExit("Invalid project name")
    dest.mkdir(parents=True, exist_ok=True)
    urls = [
        "https://android.googlesource.com/" + name,
        "https://github.com/msft-mirror-aosp/" + name.replace("/", ".") + ".git",
        "https://github.com/aosp-mirror-neo/" + name.replace("/", "_") + ".git",
        "https://github.com/aosp-mirror/" + name.replace("/", "_") + ".git",
    ]
    with tempfile.TemporaryDirectory(dir=dest.parent) as td:
        bare = Path(td) / "bare.git"
        source = None
        for url in urls:
            for _ in range(2):
                shutil.rmtree(bare, ignore_errors=True)
                run("git", "init", "--bare", "-q", bare)
                print("Fetching", name, "from", url, flush=True)
                r = sp.run(["git", "--git-dir", str(bare),
                    "-c", "http.lowSpeedLimit=1024", "-c", "http.lowSpeedTime=90",
                    "fetch", "--depth=1", "--no-tags", "--no-recurse-submodules",
                    url, "+" + REF + ":" + REF],
                    env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
                if r.returncode == 0:
                    source = url
                    break
                time.sleep(3)
            if source:
                break
        if not source:
            raise SystemExit("All upstream fetch attempts failed for " + name)
        run("git", "--git-dir", bare, "fsck", "--connectivity-only", "--no-dangling")
        commit = out("git", "--git-dir", bare, "rev-parse", REF + "^{commit}")
        stem = key(name)
        with sp.Popen(["tar", "-C", td, "-cf", "-", "bare.git"], stdout=sp.PIPE) as tar:
            run("split", "-b", "900M", "-d", "-a", "3", "-", dest / (stem + ".tar.part-"), stdin=tar.stdout)
            tar.stdout.close()
            if tar.wait():
                raise SystemExit("tar failed")
        parts = sorted(dest.glob(stem + ".tar.part-*"))
        if not parts:
            raise SystemExit("No archive parts")
        index = {"project": name, "revision": REF, "commit": commit, "source": source,
                 "parts": [{"name": p.name, "size": p.stat().st_size, "sha256": sha(p)} for p in parts]}
        (dest / (stem + ".json")).write_text(json.dumps(index, indent=2) + "\n")
        print("Pack ready:", name, commit, flush=True)

def curl(url, dest):
    run("curl", "-fL", "--http1.1", "--retry", "3", "--connect-timeout", "30",
        "--speed-limit", "1024", "--speed-time", "120", "-o", dest, url)

def download_part(url, dest, item):
    # Keep partial downloads across attempts and script invocations.
    size = item["size"]
    for attempt in range(8):
        if dest.exists():
            if dest.stat().st_size == size:
                if sha(dest) == item["sha256"]:
                    print("Verified cached part:", dest.name, flush=True)
                    return
                dest.unlink()
            elif dest.stat().st_size > size:
                dest.unlink()
        args = ["curl", "-fL", "--http1.1", "--connect-timeout", "30",
                "--speed-limit", "1024", "--speed-time", "120"]
        if dest.exists() and dest.stat().st_size:
            args += ["-C", "-"]
        result = sp.run([*args, "-o", str(dest), url])
        if dest.exists() and dest.stat().st_size == size:
            if sha(dest) == item["sha256"]:
                return
            dest.unlink()
        # curl 33: server does not honor range requests; retry from zero.
        if result.returncode == 33:
            dest.unlink(missing_ok=True)
        if attempt < 7:
            time.sleep(min(2 ** attempt, 30))
    raise ValueError("Incomplete or corrupt download (cached for resume): " + dest.name)

def restore(tag):
    if not re.fullmatch(r"oreo-r52-[0-9]+", tag):
        raise SystemExit("Expected release tag oreo-r52-<run-id>")
    base = f"https://github.com/{REPO}/releases/download/{tag}/"
    failures, restored = [], []
    for name, path in list(active()):
        if have(path):
            continue
        if not gitdir(path).is_dir():
            print("No Repo metadata for", path, file=sys.stderr)
            failures.append(name)
            continue
        stem = key(name)
        cache = ROOT / ".repo" / "oreo-download-cache" / tag / stem
        try:
            with tempfile.TemporaryDirectory(prefix="oreo-restore-", dir=ROOT / ".repo") as td:
                work = Path(td)
                index_file = work / "index.json"
                curl(base + stem + ".json", index_file)
                index = json.loads(index_file.read_text())
                if index["project"] != name or index["revision"] != REF:
                    raise ValueError("Wrong project/revision")
                if not re.fullmatch(r"[0-9a-f]{40}", index["commit"]):
                    raise ValueError("Invalid commit")
                parts = []
                for i, item in enumerate(index["parts"]):
                    expected = f"{stem}.tar.part-{i:03d}"
                    if item["name"] != expected:
                        raise ValueError("Unexpected archive part")
                    cache.mkdir(parents=True, exist_ok=True)
                    part = cache / expected
                    download_part(base + expected, part, item)
                    parts.append(part)
                if not parts:
                    raise ValueError("Empty archive")
                with sp.Popen(["cat", *map(str, parts)], stdout=sp.PIPE) as cat:
                    with tarfile.open(fileobj=cat.stdout, mode="r|") as tf:
                        tf.extractall(work, filter="data")
                    cat.stdout.close()
                    if cat.wait():
                        raise ValueError("Archive read failed")
                bare = work / "bare.git"
                actual = out("git", "--git-dir", bare, "rev-parse", REF + "^{commit}")
                if actual != index["commit"]:
                    raise ValueError("Commit mismatch")
                run("git", "--git-dir", bare, "fsck", "--connectivity-only", "--no-dangling")
                run("git", "--git-dir", gitdir(path), "fetch", "--depth=1", "--update-shallow",
                    "--no-tags", bare, "+" + REF + ":" + REF)
                if out("git", "--git-dir", gitdir(path), "rev-parse", REF + "^{commit}") != actual:
                    raise ValueError("Imported ref mismatch")
                restored.append(path)
                shutil.rmtree(cache, ignore_errors=True)
                print("Restored:", path, flush=True)
        except (OSError, ValueError, KeyError, sp.CalledProcessError, tarfile.TarError) as exc:
            print("Not restored:", name, exc, file=sys.stderr)
            failures.append(name)
    print(f"Restored {len(restored)} project refs; {len(failures)} still missing.")
    if failures:
        print(json.dumps(sorted(set(failures)), separators=(",", ":")))
        return 1
    print("AOSP refs recovered. Run repo sync -l -j4.")
    return 0

if __name__ == "__main__":
    if sys.argv[1:] == ["plan"]:
        plan()
    elif sys.argv[1:] == ["validate"]:
        validate()
    elif len(sys.argv) == 4 and sys.argv[1] == "fetch":
        fetch(sys.argv[2], Path(sys.argv[3]))
    elif len(sys.argv) == 3 and sys.argv[1] == "restore":
        sys.exit(restore(sys.argv[2]))
    else:
        raise SystemExit("Usage: recover.py plan | restore RELEASE_TAG")
