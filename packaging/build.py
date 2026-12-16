"""Builds build/CessAnime-Setup.exe on this PC: the program with Python, mpv and ffmpeg inside. Publishes nothing.
Run: pip install pillow pyinstaller, then: python packaging/build.py 1.0.1"""
import hashlib, shutil, subprocess, sys, urllib.request, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD, TOOLS = ROOT / "build", ROOT / "build" / "tools"
GITHUB = "https://github.com/"
MPV = ("mpv-player/mpv/releases/download/v0.42.0/mpv-v0.42.0-x86_64-pc-windows-msvc.zip",
       "8dd69cbab079086765fa5d873c09513b2834b85d146c1301718a757e8c0595ef")
FFMPEG = ("GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
          "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd")
INNO = ("jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe",
        "8a5a6711c3766a6e5fb74f280ba0e3551e719ce94538d901fdbd1f8f9920b3f0")


def get(path, sha256):
    f = TOOLS / path.rsplit("/", 1)[1]
    if not f.exists():
        print("Downloading", f.name, flush=True)
        f.write_bytes(urllib.request.urlopen(GITHUB + path, timeout=60).read())
    if hashlib.sha256(f.read_bytes()).hexdigest() != sha256:
        f.unlink()
        raise SystemExit(f"{f.name} is not the file it was when this was written")
    return f


def main(version, name="CessAnime"):  # another name = a test build that leaves the real one alone
    TOOLS.mkdir(parents=True, exist_ok=True)
    inno = TOOLS / "inno"
    if not (inno / "ISCC.exe").exists():
        subprocess.run([get(*INNO), "/VERYSILENT", "/CURRENTUSER", "/PORTABLE=1", f"/DIR={inno}"], check=True)
    (BUILD / "version.txt").write_text(version)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level", "WARN", "--windowed", "--name", "CessAnime",
                    "--icon", ROOT / "ani.ico", "--add-data", f"{ROOT / 'ani.ico'};.", "--add-data", f"{BUILD / 'version.txt'};.",
                    "--distpath", BUILD / "dist", "--workpath", BUILD / "work", "--specpath", BUILD, ROOT / "ani_gui.py"], check=True)
    bin_ = BUILD / "dist" / "CessAnime" / "_internal" / "bin"
    bin_.mkdir()
    for archive, wanted in ((get(*MPV), ("mpv.exe", "vulkan-1.dll")), (get(*FFMPEG), ("ffmpeg.exe",))):
        with zipfile.ZipFile(archive) as z:
            for member in z.namelist():
                if member.rsplit("/", 1)[-1] in wanted:
                    with z.open(member) as src, open(bin_ / member.rsplit("/", 1)[-1], "wb") as dst:
                        shutil.copyfileobj(src, dst)
    assert {f.name for f in bin_.iterdir()} == {"mpv.exe", "vulkan-1.dll", "ffmpeg.exe"}
    shutil.copy(ROOT / "packaging" / "licenses.txt", bin_)
    subprocess.run([inno / "ISCC.exe", "/Qp", f"/DName={name}", f"/DVersion={version}", f"/O{BUILD}", ROOT / "packaging" / "setup.iss"], check=True)
    print("Done:", BUILD / f"{name}-Setup.exe")


main(*sys.argv[1:])
