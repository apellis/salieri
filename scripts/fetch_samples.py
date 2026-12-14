"""Fetch instrument samples and verify them: Meta Open Sound (piano, steel and nylon guitar) against its
SHA256SUMS, and two Karoryfer libraries (Growlybass, the green guitar of Black And Green Guitars) against pinned
archive hashes, and the mono electric piano of jRhodes3d (CC BY 4.0, credited in README) against
scripts/jrhodes3d.sha256. The MIT MuseScore General bank and its license have pinned digests below."""
import argparse, hashlib, pathlib, sys, tempfile, urllib.request, concurrent.futures as cf

from salieri.soundfont import BANK_FILE

META_COMMIT = "514c926efecdb3c7812bf00eedf8e5c8d61dd681"  # reviewed upstream revision; never a moving branch
REPO = f"https://raw.githubusercontent.com/facebookincubator/Meta-open-sound/{META_COMMIT}/systems/instruments/"
INSTRUMENTS = ["meta-steel-guitar", "meta-nylon-guitar", "meta-piano"]
DEST = pathlib.Path(__file__).resolve().parent.parent / "assets" / "samples"
# SHA256 of each instrument's SHA256SUMS at META_COMMIT: the checksums are pinned here, not
# trusted from the same download that supplies the files.
META_SUMS_SHA256 = {
    "meta-nylon-guitar": "41e00d5f236b1d2c1ab15f76657a8a6079e6cc312bb128de709cd61cbfee7c00",
    "meta-piano": "df9635d39085be23cc9e7ee282109ec2f67904b5c4730a896696cdf4b9d51eec",
    "meta-steel-guitar": "427965efa0d4df08b2e753cfaacd629db914909a92d92ac99daf5869de80beb9",
}
MAX_SAMPLE_BYTES = 64 * 1024 * 1024
SOUNDFONT_BASE = "https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/"
SOUNDFONT_FILES = {
    # Install the notice before making the playable bank visible.
    BANK_FILE.with_name("LICENSE.md"): (
        "MuseScore_General_License.md", "5ad8d737e13c7f01f5b9674872a82a92b4ba253603e8ed14b9db12293550b4b9"),
    BANK_FILE: (BANK_FILE.name, "5b85b6c2c61d10b2b91cddd41efcce7b25cd31c8271d511c73afafbef20b6fa3"),
}


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:
        data = r.read(MAX_SAMPLE_BYTES + 1)
    if len(data) > MAX_SAMPLE_BYTES:
        raise ValueError(f"download larger than {MAX_SAMPLE_BYTES} bytes: {url}")
    return data


def sample_path(dest_dir: pathlib.Path, name: str) -> pathlib.Path | None:
    """Where a manifest entry may land, or None if it escapes the instrument folder.
    Manifest names come from the network: no absolute paths, no .., .ogg only."""
    p = pathlib.PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or p.suffix != ".ogg" or not p.name:
        return None
    return dest_dir.joinpath(*p.parts)


KARORYFER = {
    # set name: (release archive, sha256, folder inside the archive, file prefix to keep)
    "karoryfer-growlybass": (
        "https://github.com/sfzinstruments/karoryfer.growlybass/releases/download/v1.002/Karoryfer.Growlybass.v1.002.zip",
        "b92dca75494fa39d6e8d8b8addaabfe70c5aaa59b5f9a0f624be6de51a2374bc", "Growlybass/sustain/", ""),
    "karoryfer-green-guitar": (
        "https://github.com/sfzinstruments/karoryfer.black-and-green-guitars/releases/download/v1.000/"
        "Karoryfer_Black_And_Green_Guitars_1000.zip",
        "ba95221d32fb6386c5d0a0799b93904fd55520aca017c5f121da290075c140c0", "Samples/green/ord/", "twang_"),
}


def fetch_karoryfer(name: str) -> bool:
    import shutil, tempfile, zipfile
    import soundfile as sf
    url, sha, inner, prefix = KARORYFER[name]
    d = DEST / name
    done = d / ".complete"
    if done.exists():
        print(f"{name}: already installed")
        return True
    (d / "ogg").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        archive = pathlib.Path(tmp) / "set.zip"
        h = hashlib.sha256()
        with urllib.request.urlopen(url, timeout=600) as r, archive.open("wb") as f:
            while chunk := r.read(1 << 20):
                h.update(chunk)
                f.write(chunk)
        if h.hexdigest() != sha:
            print(f"{name}: archive hash mismatch, not installed")
            return False
        with zipfile.ZipFile(archive) as z:
            license_name = next(n for n in z.namelist() if n.endswith("LICENSE"))
            (d / "LICENSE").write_bytes(z.read(license_name))
            names = [n for n in z.namelist() if n.startswith(inner) and n.endswith(".wav")
                     and pathlib.PurePosixPath(n).name.startswith(prefix)]
            for n in names:
                with z.open(n) as src:
                    data, sr = sf.read(src, dtype="float32", always_2d=True)
                out = d / "ogg" / (pathlib.PurePosixPath(n).stem + ".ogg")
                sf.write(str(out), data.mean(axis=1), sr, format="OGG", subtype="VORBIS")
    done.write_text(f"{url}\n{sha}\n")
    print(f"{name}: {len(names)} samples installed")
    return True


# jRhodes3d by Jeff Learman: a 1977 Rhodes Mark I Stage 73, recorded from the harp. Samples are CC BY 4.0 (credit:
# "samples from jRhodes3d - https://github.com/sfzinstruments/jlearman.jRhodes3d"). Pinned commit; the three softer
# of its five velocity layers (5 = softest), every 4th white key F1-C7. Notes ring up to 25 s: kept to 12 s.
JRHODES = ("https://raw.githubusercontent.com/sfzinstruments/jlearman.jRhodes3d/4508215a0ec6/",
           pathlib.Path(__file__).resolve().parent / "jrhodes3d.sha256")


def fetch_jrhodes() -> bool:
    import io
    import numpy as np
    import soundfile as sf
    base, sums_file = JRHODES
    d = DEST / "jrhodes3d"
    done = d / ".complete"
    if done.exists():
        print("jrhodes3d: already installed")
        return True
    (d / "ogg").mkdir(parents=True, exist_ok=True)
    sums = dict(reversed(line.split()) for line in sums_file.read_text().splitlines() if line.strip())

    def one(name: str) -> bool:
        raw = get(base + "jRhodes3d-mono/" + name)
        if hashlib.sha256(raw).hexdigest() != sums[name]:
            return False
        data, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
        data = data.mean(axis=1)[: int(12 * sr)]
        fade = min(len(data), int(0.5 * sr))
        data[len(data) - fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
        sf.write(str(d / "ogg" / (pathlib.Path(name).stem + ".ogg")), data, sr, format="OGG", subtype="VORBIS")
        return True

    with cf.ThreadPoolExecutor(8) as ex:
        ok = list(ex.map(one, sorted(sums)))
    if not all(ok):
        print(f"jrhodes3d: {ok.count(False)} samples failed their hash, not installed")
        return False
    (d / "LICENSE").write_bytes(get(base + "LICENSE"))
    done.write_text(base + "\n")
    print(f"jrhodes3d: {len(ok)} samples installed")
    return True


def fetch_meta(inst: str) -> int:
    """One Meta instrument against its pinned checksums. Returns the number of failures."""
    d = DEST / inst
    (d / "ogg").mkdir(parents=True, exist_ok=True)
    sums_raw = get(REPO + inst + "/SHA256SUMS")
    if hashlib.sha256(sums_raw).hexdigest() != META_SUMS_SHA256[inst]:
        print(f"{inst}: SHA256SUMS does not match the pinned digest; refusing its file list")
        return 1
    sums_text = sums_raw.decode()
    (d / "SHA256SUMS").write_text(sums_text)
    for meta in ("LICENSE", "manifest.json"):
        (d / meta).write_bytes(get(REPO + inst + "/" + meta))
    sums = {}
    for line in sums_text.splitlines():
        if line.strip():
            h, name = line.split(None, 1)
            sums[name.strip().lstrip("*")] = h
    todo = [n for n in sums if n.endswith(".ogg")]

    def fetch(name):
        p = sample_path(d, name)
        if p is None:
            return False
        if p.exists() and hashlib.sha256(p.read_bytes()).hexdigest() == sums[name]:
            return True
        data = get(REPO + inst + "/" + name)
        if hashlib.sha256(data).hexdigest() != sums[name]:
            return False  # verified in memory; a bad file never lands on disk
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".ogg.part")
        tmp.write_bytes(data)
        tmp.replace(p)  # atomic: no half-written sample is ever visible
        return True

    with cf.ThreadPoolExecutor(16) as ex:
        ok = list(ex.map(fetch, todo))
    print(f"{inst}: {ok.count(True)}/{len(todo)} verified")
    return ok.count(False)


def fetch_soundfont() -> bool:
    pending = {}
    for name, (source, sha) in SOUNDFONT_FILES.items():
        path = DEST / name
        if path.is_file():
            with path.open("rb") as existing:
                if hashlib.file_digest(existing, "sha256").hexdigest() == sha:
                    continue
        data = get(SOUNDFONT_BASE + source)
        if hashlib.sha256(data).hexdigest() != sha:
            print(f"musescore-general: {source} hash mismatch, refusing download")
            return False
        pending[path] = data
    if pending:
        DEST.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=DEST) as stage:
            for path, data in pending.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                temp = pathlib.Path(stage) / path.name
                temp.write_bytes(data)
                temp.replace(path)
    print("musescore-general: bank and license verified")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--soundfont-only", action="store_true", help="install just the expanded instrument bank")
    if parser.parse_args().soundfont_only:
        return 0 if fetch_soundfont() else 1
    bad = 0
    for inst in INSTRUMENTS:
        bad += fetch_meta(inst)
    for name in KARORYFER:
        bad += 0 if fetch_karoryfer(name) else 1
    bad += 0 if fetch_jrhodes() else 1
    bad += 0 if fetch_soundfont() else 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
