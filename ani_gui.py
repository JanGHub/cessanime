"""CessAnime: desktop window for watching anime. Search/trending via AniList, streams from ani-cli's source, player mpv.
Click a poster to open its page with every episode as a tile. Remembers last episode + watched episodes
in ani_gui_history.json.
Users get it as CessAnime.exe (packaging/build.ps1). From source: python ani_gui.py   (needs Pillow, mpv, ffmpeg)"""
import base64, ctypes, io, json, math, os, queue, re, shutil, subprocess, sys, tempfile, textwrap, threading, time, tkinter as tk, urllib.parse, urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from tkinter import messagebox, ttk
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageTk

# --- palette ---
BG, SURF, SURF2, LINE = "#0d0d12", "#16161f", "#202030", "#2c2c40"
FG, DIM, ACC, ACC2, BAD = "#f1f1f7", "#9494ab", "#8b5cf6", "#ec4899", "#ff6b81"
OFF = "#5c5c70"  # text of something you can't pick
W, H, GAP = 170, 245, 16                      # poster size, spacing between cards

HERE = Path(__file__).parent  # program files; replaced by every update
# The installed program keeps what you did apart from its own files, so an update or uninstall can't touch it.
DATA = Path(os.environ["LOCALAPPDATA"]) / "CessAnime" if getattr(sys, "frozen", False) else HERE
VERSION = (HERE / "version.txt").read_text().strip() if (HERE / "version.txt").exists() else None  # None = run from source
UA = "Mozilla/5.0"  # AniList/Cloudflare rejects urllib's default agent (HTTP 403, code 1010)
Q = queue.Queue()  # worker threads -> UI thread
HIST_FILE = DATA / "ani_gui_history.json"
MARK_FILE = DATA / "ani_gui_bookmarks.json"
RATE_FILE = DATA / "ani_gui_ratings.json"  # {show id: true = liked, false = disliked}
CACHE = DATA / "cache"  # covers + last trending list, so the next start is instant
DOWNLOADS = Path.home() / "Downloads" / "CessAnime"
WATCHED_PCT = 80  # an episode counts as watched when mpv is closed at >= this percent

FIELDS = "id idMal status title{romaji english} episodes averageScore coverImage{large} description(asHtml:false)"
QUERY = """query($q:String,$s:[MediaSort],$g:String,$st:MediaStatus){Page(perPage:30){
media(search:$q,type:ANIME,sort:$s,genre:$g,status:$st){%s}}}""" % FIELDS
LISTS = {"Trending now": {"s": "TRENDING_DESC"}, "For you": None, "Top rated": {"s": "SCORE_DESC"},  # tabs of the start page
         "Most popular": {"s": "POPULARITY_DESC"}, "Airing now": {"s": "POPULARITY_DESC", "st": "RELEASING"}}
GENRES = ["Action", "Adventure", "Comedy", "Drama", "Ecchi", "Fantasy", "Horror", "Mahou Shoujo", "Mecha", "Music", "Mystery",
          "Psychological", "Romance", "Sci-Fi", "Slice of Life", "Sports", "Supernatural", "Thriller"]
REC_QUERY = """query($ids:[Int]){Page(perPage:50){media(id_in:$ids){id title{romaji english} genres relations{nodes{id relations{nodes{id}}}}
recommendations(perPage:25,sort:RATING_DESC){nodes{rating mediaRecommendation{%s genres isAdult relations{edges{relationType}}}}}}}}""" % FIELDS


def load_json(path):
    for _ in range(10):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            return {}  # first run
        except PermissionError:  # another program has it open for a moment
            time.sleep(0.2)
            continue
        except ValueError:
            pass
        os.replace(path, f"{path}.{int(time.time())}.bad")  # damaged: start empty, but the next save must not wipe it
        return {}
    raise RuntimeError(f"{path} is in use by another program.")  # starting empty here would overwrite it


def save_json(path, data):
    tmp = Path(f"{path}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    for i in range(10):
        try:
            return os.replace(tmp, path)  # all or nothing: a crash or full disk while writing can't damage the old file
        except PermissionError:
            if i == 9:
                raise
            time.sleep(0.05)


def trending_cache():  # (read, write) pair for App.load
    f = CACHE / "trending.json"

    def put(items):
        CACHE.mkdir(exist_ok=True)
        save_json(f, {"items": items})
    return (lambda: load_json(f).get("items")), put


def ranges(nums):  # [1,2,3,5] -> "1-3, 5"
    out = []
    for n in sorted(nums):
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


def resume_ep(m, h, real=None):
    """The episode to open a show's page on: next unwatched one, or 1 if never started."""
    eps = real or m["episodes"] or 9999
    if not h:
        return 1
    return min(h["last"] + 1 if h["last"] in h["watched"] else h["last"], eps)


def episode_count(m, h, real=None):
    """How many episode tiles to show. AniList sometimes doesn't know the total for an airing show (episodes=None);
    use the real released count once ani-cli has told us (see latest_real_episode), else a rough guess until then."""
    if real is not None:
        return min(real, m["episodes"] or real)
    if m["episodes"]:
        return m["episodes"]
    last = h["last"] if h else 0
    return max(12, last + 1)


def graphql(query, **variables):
    body = json.dumps({"query": query, "variables": variables})
    req = urllib.request.Request("https://graphql.anilist.co", body.encode(), {"Content-Type": "application/json", "User-Agent": UA})
    return json.load(urllib.request.urlopen(req, timeout=15))["data"]


def anilist(**how):  # q = search text, s = order, g = genre, st = status
    return graphql(QUERY, **how)["Page"]["media"]


# --- recommendations: what AniList's users recommend for the shows you know, weighted by what you thought of them ---
def taste(hist, rates):
    """-> {show id: weight}. A like counts most, a watched show by how far you got, a dislike counts against."""
    out = {}
    for k, h in hist.items():
        seen = len(h["watched"])
        if seen or not h.get("hidden"):  # started, nothing finished and taken off the list: says nothing
            out[int(k)] = 0.3 + 0.7 * min(1, seen / min(h["media"]["episodes"] or 12, 12))
    out.update((int(k), 2 if like else -1) for k, like in rates.items())
    return out


def rank(shows, weights, skip, genre=None):
    """shows = AniList's answer to REC_QUERY -> (media, best first; {show id: why it is suggested})."""
    total = sum(abs(weights[s["id"]]) for s in shows)
    genres, votes, best, media = Counter(), Counter(), {}, {}
    for s in shows:
        w = weights[s["id"]]
        for g in s["genres"]:
            genres[g] += w / total  # -1 = only in shows you dislike ... 1 = in every show you like
        recs = [n for n in s["recommendations"]["nodes"] if n["mediaRecommendation"] and n["rating"] > 0]
        top = max((n["rating"] for n in recs), default=0)
        for n in recs:
            m = n["mediaRecommendation"]
            part = w * math.log1p(n["rating"]) / math.log1p(top)  # popular shows get far more votes: compare within one show
            media[m["id"]] = m
            votes[m["id"]] += part
            if part > best.get(m["id"], (0,))[0]:
                best[m["id"]] = (part, f"You {'liked' if w > 1 else 'watched'}", s["title"]["english"] or s["title"]["romaji"])
    near = [r for s in shows for r in s["relations"]["nodes"]]  # other seasons of what you know already, up to two steps away
    skip = skip | {r["id"] for r in near} | {r["id"] for n in near for r in n["relations"]["nodes"]}
    picks = [m for i, m in media.items() if votes[i] > 0 and i not in skip and not m["isAdult"] and m["status"] != "NOT_YET_RELEASED"
             and all(e["relationType"] != "PREQUEL" for e in m["relations"]["edges"])  # nobody starts with season 2
             and (not genre or genre in m["genres"])]

    def score(m):
        return votes[m["id"]] + sum(genres[g] for g in m["genres"]) / max(1, len(m["genres"])) + (m["averageScore"] or 60) / 100
    return sorted(picks, key=score, reverse=True)[:30], {i: b[1:] for i, b in best.items()}


def recommend(weights, skip, genre=None):
    if not weights:
        return [], {}
    # shortcut: only the 50 strongest shows count (AniList's limit per request), ask in several requests if that gets too few
    ids = sorted(reversed(weights), key=lambda i: -abs(weights[i]))[:50]
    return rank(graphql(REC_QUERY, ids=ids)["Page"]["media"], weights, skip, genre)


def cover(m):
    f = CACHE / f"{m['id']}.jpg"
    try:
        img = Image.open(f).convert("RGB")
    except Exception:  # not cached yet, or a half-written file: download again
        data = urllib.request.urlopen(urllib.request.Request(m["coverImage"]["large"], headers={"User-Agent": UA}), timeout=15).read()
        img = Image.open(io.BytesIO(data)).convert("RGB")
        try:
            CACHE.mkdir(exist_ok=True)
            f.write_bytes(data)
        except OSError:
            pass
    return img.resize((W, H), Image.LANCZOS)


THUMB_W, THUMB_H = 136, 76  # episode row thumbnail size, 16:9 — big enough to read as a real preview
EP_QUERY = "query($id:Int){Media(id:$id){streamingEpisodes{title thumbnail}}}"


def streaming_thumbs(media_id):
    """-> {episode_number: thumbnail_url} from AniList's streamingEpisodes (real episode-art where a show has it).
    Episode numbers aren't a real field there, so this is read out of the title text; falls back to listing order."""
    eps = graphql(EP_QUERY, id=media_id)["Media"]["streamingEpisodes"] or []
    out = {}
    for i, e in enumerate(eps, 1):
        if not e.get("thumbnail"):
            continue
        found = re.search(r"\b(\d+)\b", e.get("title") or "")
        out[int(found.group(1)) if found else i] = e["thumbnail"]
    return out


def episode_thumb(media_id, n, url):
    f = CACHE / f"ep_{media_id}_{n}.jpg"
    try:
        return Image.open(f).convert("RGB")
    except Exception:
        data = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15).read()
        img = Image.open(io.BytesIO(data)).convert("RGB")
        try:
            CACHE.mkdir(exist_ok=True)
            f.write_bytes(data)
        except OSError:
            pass
        return img


def fallback_thumb(poster, n):
    """No real episode art for this one: fake a "frame" by panning across the poster, varied per episode so the
    list still reads as distinct rows rather than one image repeated."""
    pw, ph = poster.size
    ch = max(1, int(pw * THUMB_H / THUMB_W))
    y0 = (n * 37) % max(1, ph - ch) if ph > ch else 0
    return poster.crop((0, y0, pw, y0 + ch))


# Playing takes two steps: look the stream up, then open it in mpv. The window does the lookup ahead of time (App._prefetch),
# so Play only has to start mpv. stream() asks the player site ani-cli uses directly, by the show's MyAnimeList id: always
# the right season, in well under a second. If that doesn't work and ani-cli is installed, that looks it up by title (resolve):
# it runs this script in place of mpv, which prints the final player arguments (referrer, subtitles, link) instead of playing.
CAPTURE = Path(tempfile.gettempdir()) / "ani_gui_mpv_capture.sh"  # the name must contain "mpv" so ani-cli treats it as mpv
CAPTURE_SRC = b'#!/usr/bin/env bash\nprintf "@@ANIARGS@@"\nprintf "%s\\0" "$@"\n'


def tool(name):  # the one that comes with the program, else an installed one
    own = HERE / "bin" / f"{name}.exe"
    return str(own) if own.exists() else shutil.which(name) or name


MPV = tool("mpv")
READY_TTL = 600  # seconds a looked-up stream link is trusted before it is looked up again


@lru_cache(None)
def ani_cli():
    """-> (Git's bash, ani-cli's script, environment), or None if it isn't installed."""
    ani = shutil.which("ani-cli.cmd") or shutil.which("ani-cli")
    if not ani or not shutil.which("git"):
        return None
    # Plain "bash" on PATH is often WSL's bash.exe in System32 (fails without Hyper-V), so use Git for Windows' bash.
    # `git --exec-path` is <git root>/mingw64/libexec/git-core for both the installer and scoop's portable Git (whose
    # git.exe is only a shim, so the location of git.exe itself says nothing).
    git = Path(subprocess.check_output(["git", "--exec-path"], text=True, creationflags=subprocess.CREATE_NO_WINDOW).strip()).parents[2]
    # Without a UTF-8 locale, sed needs over 30 s for the episode list of a 500-episode show (and minutes for One Piece).
    env = {**os.environ, "LC_ALL": "C.UTF-8", "PATH": f"{git}/mingw64/bin;{git}/usr/bin;" + os.environ["PATH"]}
    # The scoop shim's first line is "@rem <path to the real ani-cli script>". Calling bash on it directly skips cmd.exe,
    # which mangled titles containing : ' ( ) and similar.
    with open(ani, encoding="utf-8", errors="replace") as f:
        return str(git / "usr" / "bin" / "bash.exe"), f.readline().split(None, 1)[1].strip(), env


def resolve(title, ep, dub):
    """-> the mpv arguments for an episode without playing it. Raises RuntimeError with ani-cli's message on failure."""
    if not ani_cli():
        raise RuntimeError("the streaming site doesn't have this show or is not answering, try again later")
    bash, script, env = ani_cli()
    if not CAPTURE.exists() or CAPTURE.read_bytes() != CAPTURE_SRC:
        CAPTURE.write_bytes(CAPTURE_SRC)
    env = {**env, "ANI_CLI_PLAYER": "/tmp/" + CAPTURE.name, "ANI_CLI_NO_DETACH": "1", "ANI_CLI_EXIT_AFTER_PLAY": "1",
           "ANI_CLI_LOG": "0", "ANI_CLI_HIST_DIR": "/tmp/ani_gui_hist"}  # own history dir: a lookup is not a watch
    # shortcut: -S 1 is the first search hit, may be a sibling season, and ani-cli 5.1 leaves out separate sound; only matters
    # when stream() can't do it. Upgrade = compare titles with ani-cli's result list.
    p = subprocess.run([bash, script, "-S", "1", "-e", str(ep), *(["--dub"] if dub else []),
                        urllib.parse.quote_plus(title)], capture_output=True,  # ani-cli puts it into the search link as is
                       stdin=subprocess.DEVNULL, env=env, creationflags=subprocess.CREATE_NO_WINDOW, timeout=120)
    out, found, tail = p.stdout.decode("utf-8", "replace").partition("@@ANIARGS@@")
    if not found:
        msg = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", out + p.stderr.decode("utf-8", "replace"))
        raise RuntimeError(" | ".join([l.strip() for l in msg.splitlines() if l.strip()][-3:]) or "ani-cli found no stream")
    args = tail.split("\0")[:-1]  # split at NUL, not at line ends: a title from the site must never turn into an mpv option
    if not all(web_link(a.removeprefix("--sub-file=")) for a in args if a == args[-1] or a.startswith("--sub-file=")):
        raise RuntimeError("the site sent a broken link")
    return args


def web_link(url):  # links come from the site: never let one point mpv or ffmpeg at a local or network-share file
    return url.startswith(("https://", "http://"))


SITE = "https://zokoanime.video"


def fetch(url, ref=""):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": ref})
    return urllib.request.urlopen(req, timeout=15).read()


REPO = "https://raw.githubusercontent.com/JanGHub/cessanime/main/"
RELEASE = "https://github.com/JanGHub/cessanime/releases/latest/download/"


def update_available():
    if VERSION:
        return fetch(RELEASE + "version.txt").decode().strip() != VERSION
    me = Path(__file__)
    if me.with_name(".git").exists():
        return False  # the project folder: it differs because it is ahead of GitHub
    return fetch(REPO + me.name).replace(b"\r\n", b"\n") != me.read_bytes().replace(b"\r\n", b"\n")


def install_update():
    """For an installed script: runs install.ps1 unseen. It installs the real program, which replaces this one."""
    env = {**os.environ, "ANI_GUI_DIR": str(HERE), "ANI_GUI_NO_SHORTCUT": "1"}  # shortcuts are there already
    p = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                        f"try {{ irm {REPO}install.ps1 | iex }} catch {{ Write-Host \"@@$_\"; exit 1 }}"], env=env, timeout=900,
                       stdin=subprocess.DEVNULL, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode:
        raise RuntimeError(p.stdout.decode("utf-8", "replace").rpartition("@@")[2].strip()[:500] or "the installer stopped")


def fetch_update():
    f = Path(tempfile.gettempdir()) / "CessAnime-Setup.exe"
    f.write_bytes(fetch(RELEASE + f.name))
    return f


@lru_cache(None)
def ask_mal_id(media_id):  # for shows saved by older versions, which didn't store it
    return graphql("query($id:Int){Media(id:$id){idMal}}", id=media_id)["Media"]["idMal"]


def mal_id(m):
    mal = m["idMal"] if "idMal" in m else ask_mal_id(m["id"])
    if not mal:
        raise LookupError("no MyAnimeList id")
    return mal


def player_config(mal, ep, dub):
    """-> the player settings of an episode (links, subtitles), or None if the site doesn't have it in that language."""
    page = fetch(f"{SITE}/stream/mal/{mal}/{ep}/{'dub' if dub else 'sub'}", "https://hianime.at/").decode("utf-8", "replace")
    blob = re.search(r'window\.__P="([^"]*)"', page)
    if blob:
        key = b"otaku-embed-v1"
        return json.loads(bytes(c ^ key[i % len(key)] for i, c in enumerate(base64.b64decode(blob[1]))))
    if ">404<" in page:
        return None
    raise ValueError("the player page has changed")


def stream(m, ep, dub):
    """-> the mpv arguments for an episode. Raises RuntimeError with a message for the user on failure."""
    try:
        cfg = player_config(mal_id(m), ep, dub)
    except Exception:
        return resolve(m["title"]["romaji"], ep, dub)
    if not cfg:
        if dub:
            raise RuntimeError(f"there is no English dub of episode {ep} (yet)")
        raise RuntimeError(f"episode {ep} is only available in English, switch to DUB" if player_config(mal_id(m), ep, True)
                           else f"episode {ep} is not available (yet)")
    path = urllib.parse.urlsplit(cfg["src"])
    hosts = [f"{path.scheme}://{path.netloc}", *(h["base"] for h in (cfg.get("edges") or {}).get("hosts", []))]
    for host in dict.fromkeys(hosts):  # the same files are on several servers: take the first one that answers
        master = f"{host}{path.path}?{path.query}"
        try:
            body = fetch(master, SITE + "/").decode("utf-8", "replace")
            break
        except (OSError, ValueError) as e:
            error = e
    else:
        raise RuntimeError(f"the video server is not answering ({error}), try again in a moment")

    sizes = re.findall(r"#EXT-X-STREAM-INF:.*?RESOLUTION=\d+x(\d+).*\n\s*(\S+)", body)
    video = max(sizes, key=lambda v: int(v[0]))[1] if sizes else master
    # Newer shows keep the sound of each language in a separate playlist; in older ones it is inside the video.
    tracks = dict(re.findall(r'#EXT-X-MEDIA:TYPE=AUDIO.*?LANGUAGE="(\w\w).*?URI="([^"]+)"', body))
    if dub and tracks and "en" not in tracks:
        raise RuntimeError(f"there is no English dub of episode {ep} (yet)")
    audio = tracks.get("en") if dub else tracks.get("ja") or next(iter(tracks.values()), None)  # may be Chinese or Korean
    subs = next((t["src"] for t in cfg.get("subtitles") or [] if t.get("default")), None)
    links = [("sub-file", subs), ("audio-file", audio), ("", video)]
    links = [(opt, urllib.parse.urljoin(master, url)) for opt, url in links if url]
    if not all(web_link(url) for _, url in links):
        raise RuntimeError("the site sent a broken link")
    return [f"--referrer={SITE}/", f"--force-media-title={m['title']['english'] or m['title']['romaji']} Episode {ep}",
            *(f"--{opt}={url}" if opt else url for opt, url in links)]


def latest_real_episode(m):
    """-> the highest episode number that is really out for an ongoing show, 0 if none is."""
    try:
        mal = mal_id(m)
        lo, hi = 0, 1
        while player_config(mal, hi, False):
            lo, hi = hi, hi * 2
        while hi - lo > 1:
            mid = (lo + hi) // 2
            lo, hi = (mid, hi) if player_config(mal, mid, False) else (lo, mid)
        return lo
    except Exception:  # ani-cli's "-e -1" is the last entry of its episode list, which it puts into the player's title
        found = re.search(r"--force-media-title=.*Episode (\d+)$", "\n".join(resolve(m["title"]["romaji"], -1, False)), re.M)
        return int(found[1]) if found else None


# --- drawing helpers (everything is rendered with Pillow at 3x and scaled down, so edges are smooth) ---
def font(px, bold=False):
    try:
        return ImageFont.truetype(r"C:\Windows\Fonts\seguisb.ttf" if bold else r"C:\Windows\Fonts\segoeui.ttf", px)
    except OSError:
        return ImageFont.load_default()


def symbol(px):
    return ImageFont.truetype(r"C:\Windows\Fonts\seguisym.ttf", px)


def blob(w, h, r, fill=None, grad=None, outline=None, ow=2, bg=BG):
    """Anti-aliased rounded rectangle on a solid background; fill is a color or grad=(left, right)."""
    s = 3
    mask = Image.new("L", (w * s, h * s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * s - 1, h * s - 1), r * s, fill=255)
    if grad:
        a, b = Image.new("RGB", (1, 1), grad[0]).getpixel((0, 0)), Image.new("RGB", (1, 1), grad[1]).getpixel((0, 0))
        strip = Image.new("RGB", (w, 1))
        for x in range(w):
            t = x / max(1, w - 1)
            strip.putpixel((x, 0), tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3)))
        layer = strip.resize((w * s, h * s))
    else:
        layer = Image.new("RGB", (w * s, h * s), fill or SURF)
    out = Image.new("RGB", (w * s, h * s), bg)
    out.paste(layer, (0, 0), mask)
    if outline:
        ring = Image.new("L", (w * s, h * s), 0)
        ImageDraw.Draw(ring).rounded_rectangle((0, 0, w * s - 1, h * s - 1), r * s, outline=255, width=ow * s)
        out.paste(Image.new("RGB", out.size, outline), (0, 0), ring)
    return out.resize((w, h), Image.LANCZOS)


def text_on(img, xy, text, f, fill, anchor="la"):
    ImageDraw.Draw(img).text(xy, text, font=f, fill=fill, anchor=anchor)


def icon(img, points, width, fill, solid=False):
    """Line through the points with round corners and ends, smooth (ImageDraw's own lines are jagged). solid = filled inside."""
    s = 6
    mask = Image.new("L", (img.width * s, img.height * s), 0)
    d, pts = ImageDraw.Draw(mask), [(x * s, y * s) for x, y in points]
    if solid:
        d.polygon(pts, fill=255)
        pts.append(pts[0])
    d.line(pts, fill=255, width=round(width * s))
    r = width * s / 2
    for x, y in pts:
        d.ellipse((x - r, y - r, x + r, y + r), fill=255)
    img.paste(fill, (0, 0, *img.size), mask.resize(img.size, Image.LANCZOS))


@lru_cache(256)
def pill_image(text, w, h, style, hover, bg):
    if style == "accent":
        img = blob(w, h, h // 2, grad=("#a07bff", "#f472b6") if hover else (ACC, ACC2), bg=bg)
    elif style == "ghost":
        img = blob(w, h, h // 2, fill=SURF2 if hover else SURF, outline=LINE, bg=bg)
    else:  # solid
        img = blob(w, h, h // 2, fill=LINE if hover else SURF2, bg=bg)
    if text in ("★", "☆"):  # bookmark toggle: the UI font has no star glyph, so use the symbol font
        ImageDraw.Draw(img).text((w / 2, h / 2), text, font=symbol(24), fill="#fbbf24" if text == "★" else DIM, anchor="mm")
    elif text in ("👍", "👎"):
        ImageDraw.Draw(img).text((w / 2, h / 2), text, font=symbol(20), fill=FG if style == "accent" else DIM, anchor="mm")
    elif text.startswith("▶") or text.startswith("←"):  # the UI font has no play/arrow glyph, so draw it
        label, f = text[1:].strip(), font(15, True)
        tw = f.getlength(label)
        iw = 12 if text[0] == "▶" else 6
        x0 = (w - (iw + 10 + tw)) / 2
        if text[0] == "▶":
            icon(img, [(x0 + 1, h / 2 - 6), (x0 + 1, h / 2 + 6), (x0 + 11, h / 2)], 2, FG, solid=True)
        else:
            icon(img, [(x0 + 5, h / 2 - 5), (x0, h / 2), (x0 + 5, h / 2 + 5)], 2, FG)
        text_on(img, (x0 + iw + 10, h // 2 - 1), label, f, FG, "lm")
    else:
        text_on(img, (w // 2, h // 2 - 1), text, font(15, True), FG, "mm")
    return img


class Pill(tk.Label):
    """Rounded button rendered as an image, with hover state."""
    def __init__(self, parent, text, cmd, w=None, h=40, style="ghost", bg=BG):
        w = w or int(font(15, True).getlength(text)) + 40
        self.n = ImageTk.PhotoImage(pill_image(text, w, h, style, False, bg))
        self.o = ImageTk.PhotoImage(pill_image(text, w, h, style, True, bg))
        super().__init__(parent, image=self.n, bg=bg, bd=0, cursor="hand2")
        self.bind("<Button-1>", lambda e: cmd())
        self.bind("<Enter>", lambda e: self.configure(image=self.o))
        self.bind("<Leave>", lambda e: self.configure(image=self.n))


class SearchBar(tk.Frame):
    """Rounded search field: a Pillow background with a real Entry on top."""
    def __init__(self, parent, on_enter):
        super().__init__(parent, bg=BG, height=48)
        self.pack_propagate(False)
        self.bgl = tk.Label(self, bg=BG, bd=0)
        self.bgl.place(x=0, y=0)
        self.entry = tk.Entry(self, bg=SURF, fg=FG, insertbackground=FG, relief="flat", bd=0, highlightthickness=0,
                              font=("Segoe UI", 13))
        self.entry.bind("<Return>", lambda e: on_enter())
        self.entry.bind("<FocusIn>", lambda e: self._draw(True))
        self.entry.bind("<FocusOut>", lambda e: self._draw(False))
        self.bind("<Configure>", lambda e: self._draw(self.focus_get() is self.entry))
        self.focused, self.size = None, (0, 0)

    def _draw(self, focused):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 60 or (focused, (w, h)) == (self.focused, self.size):
            return
        self.focused, self.size = focused, (w, h)
        img = blob(w, h, h // 2, fill=SURF, outline=ACC if focused else LINE, ow=2)
        ring = [(26 + 6 * math.cos(math.radians(a)), h / 2 - 2 + 6 * math.sin(math.radians(a))) for a in range(45, 406, 10)]
        icon(img, [*ring, (35, h / 2 + 7)], 2, DIM)  # magnifier
        self.ph = ImageTk.PhotoImage(img)
        self.bgl.configure(image=self.ph)
        self.entry.place(x=48, y=h // 2, width=w - 76, anchor="w")

    def get(self):
        return self.entry.get().strip()


class SubDub(tk.Label):
    """Segmented SUB | DUB switch."""
    def __init__(self, parent, dub, on_change):
        self.dub, self.on_change = dub, on_change
        self.imgs = [ImageTk.PhotoImage(self._img(d)) for d in (False, True)]
        super().__init__(parent, image=self.imgs[self.dub], bg=BG, bd=0, cursor="hand2")
        self.bind("<Button-1>", self.flip)

    @staticmethod
    def _img(dub):
        w, h = 130, 48  # as tall as the buttons next to it
        img = blob(w, h, h // 2, fill=SURF, outline=LINE)
        knob = (61, h - 6, (h - 6) // 2)
        img.paste(blob(*knob, grad=(ACC, ACC2)), (66 if dub else 3, 3), blob(*knob, fill="#fff", bg="#000").convert("L"))
        f = font(14, True)
        text_on(img, (33, h // 2 - 1), "SUB", f, DIM if dub else FG, "mm")
        text_on(img, (97, h // 2 - 1), "DUB", f, FG if dub else DIM, "mm")
        return img

    def flip(self, _e=None):
        self.dub = not self.dub
        self.configure(image=self.imgs[self.dub])
        self.on_change(self.dub)


def logo_image(size):
    """App mark: a bold C with an anime sparkle in its opening. After a change, make ani.ico again:
    sizes = [256, 64, 48, 32, 24, 16]; a, *b = map(logo_image, sizes); a.save("ani.ico", sizes=[(n, n) for n in sizes], append_images=b)"""
    s = 1024  # drawn big and scaled down, so it is smooth at every size
    down = Image.linear_gradient("L").resize((s, s))
    img = Image.composite(Image.new("RGB", (s, s), ACC2), Image.new("RGB", (s, s), "#6d3df5"), Image.blend(down, down.rotate(90), 0.5))
    d = ImageDraw.Draw(img)
    cx, cy, r, w = 490, 512, 335, 138  # the C: middle, outer radius, thickness
    d.arc((cx - r, cy - r, cx + r, cy + r), 56, 304, fill="white", width=w)
    for a in (56, 304):  # round ends
        x, y = cx + (r - w / 2) * math.cos(math.radians(a)), cy + (r - w / 2) * math.sin(math.radians(a))
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill="white")
    star = [(math.cos(math.radians(a)), math.sin(math.radians(a))) for a in range(0, 360, 3)]
    d.polygon([(705 + 170 * math.copysign(abs(x) ** 3, x), 512 + 170 * math.copysign(abs(y) ** 3, y)) for x, y in star], fill="#ffe27a")
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), 250, fill=255)
    img.putalpha(mask)
    return img.resize((size, size), Image.LANCZOS)


def continue_card_image(poster, title, ep, hover):
    """Small card for the top bar: poster thumb + title + the episode it'll resume on."""
    w, h = 250, 56
    img = blob(w, h, 16, fill=SURF2 if hover else SURF, outline=LINE)
    pw, ph = 40, 40
    pm = Image.new("L", (pw * 3, ph * 3), 0)
    ImageDraw.Draw(pm).rounded_rectangle((0, 0, pw * 3 - 1, ph * 3 - 1), 10 * 3, fill=255)
    img.paste(poster.resize((pw, ph), Image.LANCZOS), (8, (h - ph) // 2), pm.resize((pw, ph), Image.LANCZOS))
    tx = 8 + pw + 12
    text_on(img, (tx, 17), "CONTINUE WATCHING", font(9, True), ACC2, "lm")
    text_on(img, (tx, 36), (title if len(title) <= 20 else title[:19].rstrip() + "…") + f" · Ep {ep}", font(12, True), FG, "lm")
    return img


class ContinueCard(tk.Label):
    """Replaces separate Continue/History buttons: shows the most recently watched show; click to list all started ones."""
    def __init__(self, parent, cmd):
        super().__init__(parent, bg=BG, bd=0, cursor="hand2")
        self.n_img = self.h_img = None
        self.bind("<Button-1>", lambda e: cmd())
        self.bind("<Enter>", lambda e: self.h_img and self.configure(image=self.h_img))
        self.bind("<Leave>", lambda e: self.n_img and self.configure(image=self.n_img))

    def update_card(self, poster, title, ep):
        self.n_img = ImageTk.PhotoImage(continue_card_image(poster, title, ep, False))
        self.h_img = ImageTk.PhotoImage(continue_card_image(poster, title, ep, True))
        self.configure(image=self.n_img)


def poster_image(img, m, h, hover, marked=False):
    """Rounded poster with score badge, watched-progress bar and a hover ring."""
    w_, h_ = img.size
    s = 3
    base = ImageEnhance.Brightness(img).enhance(1.07 if hover else 1.0).resize((w_ * s, h_ * s), Image.LANCZOS).convert("RGBA")
    if m.get("averageScore"):  # translucent badge, top-left
        badge = Image.new("RGBA", base.size, (0, 0, 0, 0))
        ImageDraw.Draw(badge).rounded_rectangle((10 * s, 10 * s, 62 * s, 32 * s), 11 * s, fill=(10, 10, 15, 200))
        base = Image.alpha_composite(base, badge)
        d = ImageDraw.Draw(base)
        d.text((22 * s, 21 * s), "★", font=symbol(13 * s), fill="#fbbf24", anchor="lm")
        d.text((34 * s, 21 * s), str(m["averageScore"]), font=font(13 * s, True), fill=FG, anchor="lm")
    if marked:  # gold star in a dark circle, top-right
        badge = Image.new("RGBA", base.size, (0, 0, 0, 0))
        ImageDraw.Draw(badge).ellipse(((w_ - 42) * s, 10 * s, (w_ - 10) * s, 42 * s), fill=(10, 10, 15, 200))
        base = Image.alpha_composite(base, badge)
        ImageDraw.Draw(base).text(((w_ - 26) * s, 26 * s), "★", font=symbol(15 * s), fill="#fbbf24", anchor="mm")
    if h and m.get("episodes"):  # progress bar along the bottom
        d = ImageDraw.Draw(base)
        frac = min(1.0, len(h["watched"]) / m["episodes"])
        x1, x2, y = 12 * s, (w_ - 12) * s, (h_ - 12) * s
        d.rounded_rectangle((x1, y, x2, y + 5 * s), 3 * s, fill=LINE)
        if frac > 0:
            d.rounded_rectangle((x1, y, x1 + (x2 - x1) * frac, y + 5 * s), 3 * s, fill=ACC2)
    mask = Image.new("L", base.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, base.width - 1, base.height - 1), 18 * s, fill=255)
    out = Image.new("RGB", base.size, BG)
    out.paste(base.convert("RGB"), (0, 0), mask)
    if hover:
        ring = Image.new("L", base.size, 0)
        ImageDraw.Draw(ring).rounded_rectangle((0, 0, base.width - 1, base.height - 1), 18 * s, outline=255, width=3 * s)
        out.paste(Image.new("RGB", base.size, ACC), (0, 0), ring)
    return out.resize((w_, h_), Image.LANCZOS)


def hero_image(img, m, title, w):
    """Wide hero for a show's page: blurred backdrop, big sharp poster, title and info chips."""
    pw, ph = 196, 284
    h = ph + 64
    bg = img.resize((w, max(h, round(img.height * w / img.width))), Image.LANCZOS)
    top = (bg.height - h) // 2
    bg = ImageEnhance.Brightness(bg.crop((0, top, w, top + h)).filter(ImageFilter.GaussianBlur(18))).enhance(0.4)
    fade = Image.linear_gradient("L").resize((w, h)).point(lambda v: 0 if v < 100 else (v - 100) * 255 // 155)
    bg = Image.composite(Image.new("RGB", (w, h), SURF), bg, fade)
    mask = Image.new("L", (w * 3, h * 3), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 3 - 1, h * 3 - 1), 26 * 3, fill=255)
    bg = Image.composite(bg, Image.new("RGB", (w, h), BG), mask.resize((w, h), Image.LANCZOS))

    px, py = 32, (h - ph) // 2
    pm = Image.new("L", (pw * 3, ph * 3), 0)
    ImageDraw.Draw(pm).rounded_rectangle((0, 0, pw * 3 - 1, ph * 3 - 1), 54, fill=255)
    bg.paste(img.resize((pw, ph), Image.LANCZOS), (px, py), pm.resize((pw, ph), Image.LANCZOS))

    tx = px + pw + 36
    f = font(27, True)
    lines, cur = [], ""
    for word in title.split():  # greedy wrap into the space right of the poster
        if cur and f.getlength(cur + " " + word) > w - tx - 32:
            lines.append(cur)
            cur = word
        else:
            cur = (cur + " " + word).strip()
    lines.append(cur)
    ty = py + 4
    for l in lines[:3]:
        text_on(bg, (tx, ty), l, f, FG)
        ty += 35

    chips = ([("★", str(m["averageScore"]))] if m.get("averageScore") else []) + \
            [("", f"{m['episodes']} episodes" if m.get("episodes") else "Ongoing")]
    cx, cy, cf, sf = tx, ty + 8, font(14, True), symbol(14)
    for star, label in chips:
        cw = int(cf.getlength(label)) + (40 if star else 26)
        bg.paste(blob(cw, 30, 15, fill=SURF2), (cx, cy), blob(cw, 30, 15, fill="#fff", bg="#000").convert("L"))
        if star:
            text_on(bg, (cx + 14, cy + 15), star, sf, "#fbbf24", "lm")
        text_on(bg, (cx + (28 if star else 14), cy + 15), label, cf, FG, "lm")
        cx += cw + 10
    return bg


def progress_image(w, h, frac):
    img = blob(w, h, h // 2, fill=SURF2, bg=SURF)
    if frac > 0:
        img.paste(blob(max(h, int(w * frac)), h, h // 2, grad=(ACC, ACC2), bg=SURF2), (0, 0))
    return img


EP_PAGE = 100  # episodes per block: Windows can't show a list taller than 32767 px, and drawing 1000 rows takes ages
ROWH = 96  # episode row height (tall enough to hold the bigger thumbnail)


@lru_cache(32)
def row_base(w, kind, hover):  # the slow part of a row, the same for every episode of that kind
    if kind == "watched":
        return blob(w, ROWH, 20, grad=("#a07bff", "#f472b6") if hover else (ACC, ACC2))
    if kind == "nodub":
        return blob(w, ROWH, 20, fill=SURF)
    return blob(w, ROWH, 20, fill=LINE if hover else SURF2, outline=ACC if kind == "next" else None)


@lru_cache(1)
def thumb_mask():
    mask = Image.new("L", (THUMB_W * 3, THUMB_H * 3), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, THUMB_W * 3 - 1, THUMB_H * 3 - 1), 12 * 3, fill=255)
    return mask.resize((THUMB_W, THUMB_H), Image.LANCZOS)


@lru_cache(2)
def thumb_badge(watched):  # check or play sign in a dark circle
    s = 4  # drawn big and scaled down, so it is smooth
    img = Image.new("RGBA", (THUMB_W * s, THUMB_H * s), (0, 0, 0, 0))
    d, cx, cy, r = ImageDraw.Draw(img), THUMB_W * s / 2, THUMB_H * s / 2, THUMB_H * s * 0.27
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(12, 12, 18, 170))
    if watched:
        d.text((cx, cy), "✓", font=symbol(int(r * 1.3)), fill=(255, 255, 255, 235), anchor="mm")
    else:
        tr = r * 0.48
        d.polygon([(cx - tr * 0.6, cy - tr), (cx - tr * 0.6, cy + tr), (cx + tr * 1.15, cy)], fill=(255, 255, 255, 235))
    return img.resize((THUMB_W, THUMB_H), Image.LANCZOS)


def episode_row_image(w, n, kind, hover, thumb=None):
    """A full-width episode row: 'watched' (gradient fill + check), 'next' (accent ring, up next), 'plain', 'nodub' (greyed out).
    thumb, if given, is a PIL image (real episode art or a fallback poster crop), shown with a play/check
    badge baked into it so it reads as a clickable preview rather than a flat icon."""
    img = row_base(w, kind, hover).copy()
    fg = {"plain": DIM, "nodub": OFF}.get(kind, FG)

    tx = 28
    if thumb is not None:
        tw, th = THUMB_W, THUMB_H
        tx0, ty = 14, (ROWH - th) // 2
        t = thumb.resize((tw, th), Image.LANCZOS)
        if kind == "watched":
            t = ImageEnhance.Brightness(t).enhance(0.55)  # dim the ones already seen
        elif kind == "nodub":
            t = ImageEnhance.Brightness(t.convert("L")).enhance(0.4)
        if kind != "nodub":
            t = Image.alpha_composite(t.convert("RGBA"), thumb_badge(kind == "watched")).convert("RGB")
        img.paste(t, (tx0, ty), thumb_mask())
        tx = tx0 + tw + 20

    text_on(img, (tx, ROWH // 2 - 1), f"Episode {n}", font(15, True), fg, "lm")
    if kind == "watched":
        ImageDraw.Draw(img).text((w - 30, ROWH // 2), "✓", font=symbol(18), fill=fg, anchor="mm")
    elif kind == "next":
        text_on(img, (w - 24, ROWH // 2 - 1), "Up next", font(11, True), ACC2, "rm")
    elif kind == "nodub":
        text_on(img, (w - 24, ROWH // 2 - 1), "No dub yet", font(11, True), fg, "rm")
    return img


class FlowCanvas(tk.Frame):
    """Scrollable area with an optional free-form header (packed) followed by either same-size tiles reflowed into
    a grid as the window resizes (browse grid), or full-width rows stacked top to bottom (episode list)."""
    def __init__(self, parent, tile_w, gap=GAP, vertical=False):
        super().__init__(parent, bg=BG)
        self.tile_w, self.gap, self.cols, self.n, self.vertical = tile_w, gap, 0, 0, vertical
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0)
        sb = ttk.Scrollbar(self, style="Slim.Vertical.TScrollbar", command=self.canvas.yview)
        self.on_view = lambda: None  # called whenever another part is visible
        self.canvas.configure(yscrollcommand=lambda *a: (sb.set(*a), self.on_view()))
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(self.canvas, bg=BG)
        self.header = tk.Frame(inner, bg=BG)
        self.header.pack(fill="x")
        self.tiles = tk.Frame(inner, bg=BG)
        self.tiles.pack(fill="x")
        self.win = self.canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._resized)
        sb.bind("<MouseWheel>", lambda e: self.wheel(e.delta) or "break")  # not tk's own step on top
        self.turned = 0

    def wheel(self, delta):
        self.turned -= delta  # touchpads and fine wheels send many small steps instead of one of 120
        steps = int(self.turned / 60)
        self.turned -= steps * 60
        if self.canvas.yview() != (0.0, 1.0):  # everything fits: tk would push it around
            self.canvas.yview_scroll(steps, "units")

    def _resized(self, e):
        self.canvas.itemconfigure(self.win, width=e.width)
        if self.vertical:
            return  # rows are images of one fixed width: App rebuilds the page for a new one
        cols = max(1, e.width // (self.tile_w + self.gap))
        if cols != self.cols:
            self.cols = cols
            self._layout()

    def set_tiles(self, frames):
        keep = set(frames)
        for w in self.tiles.winfo_children():  # drop stale widgets from a previous call, but not the new ones
            if w not in keep:
                w.destroy()
        self.n = len(frames)
        self.canvas.yview_moveto(0)
        if self.vertical:
            for f in frames:
                f.pack(fill="x", pady=self.gap // 2)
            self._frames = frames
            return
        for i, f in enumerate(frames):
            f.grid(row=0, column=0)  # placed for real in _layout once self.cols is known
        self._frames = frames
        if self.cols:
            self._layout()

    def destroy(self):
        self._frames = []  # they point back here: the circle would keep every closed page with its images in memory
        super().destroy()

    def drop(self, frame):
        self._frames.remove(frame)
        frame.destroy()
        self._layout()

    def _layout(self):
        for i, f in enumerate(getattr(self, "_frames", [])):
            f.grid(row=i // self.cols, column=i % self.cols, padx=self.gap // 2, pady=self.gap // 2, sticky="n")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.withdraw()  # build the whole window first so it never flashes empty
        self.title("CessAnime")
        self.geometry("1320x800")
        self.minsize(980, 620)
        try:
            self.iconbitmap(str(HERE / "ani.ico"))
        except tk.TclError:
            pass  # icon file missing: keep the default feather
        self.configure(bg=BG)
        self.imgs, self.pils, self.cards, self.items, self.gen, self.status = [], [], [], [], 0, None
        self.hist = load_json(HIST_FILE)
        self.marks = load_json(MARK_FILE)
        self.genre = None  # filter of the start page
        self.rates, self.why = load_json(RATE_FILE), {}  # likes/dislikes; show id -> reason it is suggested
        self.pool = ThreadPoolExecutor(8)  # cover download + poster drawing, off the UI thread
        self.rpool = ThreadPoolExecutor(2)  # stream lookups (heavy: many small processes), kept apart from the covers
        self.ready, self.pending, self.cur, self._pf = {}, {}, None, None  # looked-up streams, running lookups, open show+ep, timer
        self.real_eps = {}  # id -> (timestamp, real released-episode count) for airing shows
        self._cc_posters = {}  # id -> PIL poster, so the continue card doesn't refetch on every history update
        self.dgen, self.ep_rows = 0, {}  # detail-page generation counter + its episode-row widgets, for thumbnails
        self._thumbs_cache = {}  # id -> {episode: thumbnail url}, fetched from AniList once per show per session
        self.starting = None  # (show id, episode, dub) from the click until that player is closed
        self.playing, self.closing = 0, False
        self.downloads = {}  # running ffmpeg -> the unfinished file it writes
        self.ep_page, self.ep_imgs, self._rl = None, {}, None  # open show: chosen block of episodes, its thumbnails, resize timer
        self.hero_for = None  # (show id, width) the big header picture was made for
        self.dub = False  # kept here because the switch is rebuilt with every show page
        self.dubs = {}  # (show id, episode) -> (timestamp, has a dub; None while that is being looked up)
        self.protocol("WM_DELETE_WINDOW", self._close)
        # always the page that is open, wherever the mouse is: pages are rebuilt under it, so enter/leave can't be relied on
        self.bind_all("<MouseWheel>", lambda e: (self.fc if self.open_show else self.grid_fc).wheel(e.delta))
        self._style()
        self._top()
        self._body()
        self._chrome()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()  # open at a normal centered size, not fullscreen
        w, h = 1320, 800
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
        self.deiconify()
        self.after(30, self._pump)
        self.search()
        self.pool.submit(self._check_update)

    def _check_update(self):
        try:
            if update_available():
                Q.put(("update", None, None))
        except Exception:
            pass  # offline: the next start checks again

    def _on_update(self, error):
        self._update_pill("Update", self._update)
        if error:
            messagebox.showerror("CessAnime", "The update did not work, you still have the old version.\n\n" + error, parent=self)

    def _update_pill(self, text, cmd):
        if self.update_pill:
            self.update_pill.destroy()
        self.update_pill = Pill(self.bookmarks_pill.master, text, cmd, style="accent")
        self.update_pill.pack(side="right", padx=(10, 0), before=self.bookmarks_pill)  # = right of it

    def _busy(self):  # an update restarts the program: the episode would not count as watched, the download would be lost
        if self.playing or self.downloads:
            messagebox.showinfo("CessAnime", "Please close the player and let downloads finish first, then update.", parent=self)
            return True

    def _update(self):
        if self._busy():
            return
        self._update_pill("Updating…", lambda: None)

        def work():
            try:
                if VERSION:
                    Q.put(("setup", None, fetch_update()))
                else:
                    install_update()
            except Exception as e:
                Q.put(("update", None, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _on_setup(self, setup):
        if self._busy():  # started while the update was loading
            return self._on_update(None)
        try:  # replaces the program files and starts the new version; a deleted desktop icon stays deleted
            subprocess.Popen([setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/MERGETASKS=!desktopicon"])
        except OSError as e:
            return self._on_update(str(e))
        self._close()

    def _close(self):
        if self.downloads and not self.closing and not messagebox.askokcancel(
                "CessAnime", "A download is still running. Close anyway and cancel it?", parent=self):
            return
        if self.playing and not self.closing:  # stay in the background until the player closes, to still note the episode as watched
            self.closing = True
            self.withdraw()
            return
        for p, part in list(self.downloads.items()):
            # with its children: scoop's ffmpeg.exe is only a starter for the real one
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                p.wait(5)
                part.unlink(missing_ok=True)
            except (OSError, subprocess.TimeoutExpired):
                pass  # a leftover .part file must not keep the window from closing
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.rpool.shutdown(wait=False, cancel_futures=True)
        self.destroy()

    def _chrome(self):  # dark title bar on Windows 10/11; harmless if unsupported
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(ctypes.c_int(1)), 4)
        except Exception:
            pass

    def _style(self):
        st = ttk.Style(self)
        st.theme_use("clam")
        st.layout("Slim.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        st.configure("Slim.Vertical.TScrollbar", troughcolor=BG, background=SURF2, bordercolor=BG, lightcolor=SURF2,
                     darkcolor=SURF2, gripcount=0, width=8)
        st.map("Slim.Vertical.TScrollbar", background=[("active", LINE)])

    def _top(self):
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=24, pady=(18, 6))
        self.logo = ImageTk.PhotoImage(logo_image(44))
        logo = tk.Label(bar, image=self.logo, bg=BG, bd=0, cursor="hand2")
        logo.pack(side="left")
        name = tk.Label(bar, text="CessAnime", bg=BG, fg=FG, font=("Segoe UI Semibold", 20), cursor="hand2")
        name.pack(side="left", padx=(10, 24))
        for w in (logo, name):
            w.bind("<Button-1>", lambda e: self.go_home())
        self.update_pill = None  # only there when GitHub has another version
        self.bookmarks_pill = Pill(bar, "Bookmarks", self.show_bookmarks)
        self.bookmarks_pill.pack(side="right")
        self.continue_card = ContinueCard(bar, self.show_watching)
        self.search_bar = SearchBar(bar, self.search)
        self.search_bar.pack(side="left", fill="x", expand=True, padx=(0, 16))
        self.search_bar.entry.focus()
        self._refresh_continue_card()

    def _body(self):
        main = tk.Frame(self, bg=BG)
        main.pack(fill="both", expand=True, padx=24, pady=(8, 20))
        self.browse = tk.Frame(main, bg=BG)
        self.heading = tk.Label(self.browse, text="", bg=BG, fg=FG, font=("Segoe UI Semibold", 17), anchor="w")
        self.tabs = tk.Frame(self.browse, bg=BG)  # in place of the heading on the start page
        self.grid_fc = FlowCanvas(self.browse, tile_w=W)
        self.grid_fc.pack(fill="both", expand=True)
        self.browse.pack(fill="both", expand=True)
        self.detail_host = tk.Frame(main, bg=BG)  # the show page is rebuilt fresh into here each time

    # --- browse grid ---
    def go_home(self):
        self.search_bar.entry.delete(0, "end")
        self.genre = None
        self.show_list("Trending now")

    def search(self):
        q = self.search_bar.get()
        if not q:
            return self.go_home()
        self.load(lambda: anilist(q=q, s="POPULARITY_DESC"), f"Results for “{q}”")

    def show_list(self, name):  # a tab of the start page
        if name == "For you":
            return self.show_for_you()
        how = {**LISTS[name], **({"g": self.genre} if self.genre else {})}
        self.load(lambda: anilist(**how), name, trending_cache() if name == "Trending now" and not self.genre else None)

    def _build_tabs(self, current):
        for w in self.tabs.winfo_children():
            w.destroy()
        for name in LISTS:
            Pill(self.tabs, name, lambda name=name: self.show_list(name), h=36, style="accent" if name == current else "ghost").pack(side="left", padx=(0, 8))
        menu = tk.Menu(self.tabs, tearoff=0, bg=SURF2, fg=FG, activebackground=ACC, activeforeground=FG, bd=0, font=("Segoe UI", 10))
        for g in (None, *GENRES):
            menu.add_command(label=g or "All genres", command=lambda g=g: self._pick_genre(g, current))
        pill = Pill(self.tabs, self.genre or "All genres", lambda: menu.tk_popup(pill.winfo_rootx(), pill.winfo_rooty() + 40), h=36,
                    style="accent" if self.genre else "ghost")
        pill.pack(side="right")

    def _pick_genre(self, genre, current):
        self.genre = genre
        self.show_list(current)

    def show_for_you(self):
        weights, skip, genre = taste(self.hist, self.rates), self._known(), self.genre

        def fetch():
            items, self.why = recommend(weights, skip, genre)
            return items
        self.load(fetch, "For you")

    def _known(self):
        return {int(k) for k in (*self.hist, *self.rates, *self.marks)}

    def rate(self, m, like):
        k = str(m["id"])
        if self.rates.get(k) is like:
            del self.rates[k]  # second click takes it back
        else:
            self.rates[k] = like
        save_json(RATE_FILE, self.rates)
        self._draw_toggles()

    def _rate_card(self, i, like):
        self.rate(self.items[i], like)
        self._drop_card(i)
        if not any(m["id"] for m in self.items):
            self.show_for_you()  # all rated: next round

    def show_bookmarks(self):
        marked = sorted(self.marks.values(), key=lambda b: -b["ts"])
        self.load(lambda: [b["media"] for b in marked], "Your bookmarks")

    def _started(self):  # what Continue watching lists, latest first
        return sorted((h for h in self.hist.values() if not h.get("hidden")), key=lambda h: -h["ts"])

    def show_watching(self):
        started = self._started()
        self.load(lambda: [h["media"] for h in started], "Continue watching")

    def _remove_started(self, i):  # off the list only: the watched episodes are kept
        self.hist[str(self.items[i]["id"])]["hidden"] = True
        save_json(HIST_FILE, self.hist)
        self._drop_card(i)
        self._refresh_continue_card()
        if not self._started():
            self.show_watching()  # says that the list is empty

    def _drop_card(self, i):
        self.items[i] = {"id": None}  # the other cards keep their numbers
        self.grid_fc.drop(self.cards[i])

    def load(self, fetch, heading, cache=None):
        """fetch() -> list of media. cache = (read, write): show the cached list at once, then refresh it in the background."""
        self._show_browse()
        self.gen += 1
        gen = self.gen
        self.heading.configure(text=heading)
        self._build_tabs(heading)
        on, off = (self.tabs, self.heading) if heading in LISTS else (self.heading, self.tabs)
        off.pack_forget()
        on.pack(fill="x", pady=(0, 6), before=self.grid_fc)
        self.imgs, self.pils, self.cards, self.items = [], [], [], []
        self.grid_fc.set_tiles([])
        tk.Label(self.grid_fc.tiles, text="Loading…", bg=BG, fg=DIM, font=("Segoe UI", 12)).grid(pady=40, padx=8)

        def one(i, m):
            if self.gen != gen:
                return  # user already searched something else
            try:
                img = cover(m)
                k = str(m["id"])
                Q.put(("cover", gen, (i, m["id"], img, poster_image(img, m, self.hist.get(k), False, k in self.marks))))
            except Exception:
                pass  # no cover: the card keeps its empty placeholder

        def show(items):
            Q.put(("items", gen, items))
            for i, m in enumerate(items):
                self.pool.submit(one, i, m)

        def work():
            shown = cache[0]() if cache else None
            if shown:
                show(shown)
            try:
                items = fetch()
            except Exception as e:
                if not shown:
                    Q.put(("err", gen, str(e)))
                return
            if cache:
                cache[1](items)
            if shown is None or [m["id"] for m in items] != [m["id"] for m in shown]:
                show(items)  # fresh list differs from the cached one
        self.pool.submit(work)

    def _pump(self):
        end = time.time() + 0.03  # then let the window react: a list full of thumbnails arrives in one burst
        try:
            while time.time() < end:
                kind, gen, data = Q.get_nowait()
                if gen is not None and gen != self.gen:
                    continue  # stale result from an older search
                getattr(self, "_on_" + kind)(data)
        except queue.Empty:
            pass
        finally:
            self.after(60, self._pump)  # also after an error: one bad message must not stop all later updates

    def _on_prefetch(self, data):
        m, ep = data
        if not m["episodes"] or ep <= m["episodes"]:
            self._prefetch(m, ep)

    def _set_dub(self, dub):
        self.dub = dub
        self._schedule_prefetch()
        for n in self.ep_rows:
            self._on_dub((self.open_show["id"], n))
        self._ask_dubs()

    def _no_dub(self, m, n):  # only when the site said so: unknown episodes stay clickable
        return self.dub and self.dubs.get((m["id"], n), (0, None))[1] is False

    def _ask_dubs(self):  # for the episodes on screen
        if not self.dub:
            return
        m, now, ask = self.open_show, time.time(), []
        for n in self.ep_rows:
            ts, has = self.dubs.get((m["id"], n), (0, False))
            if has is False and now - ts > READY_TTL:  # a missing dub may have come out meanwhile
                self.dubs[m["id"], n] = (now, None)
                ask.append(n)
        if ask:
            threading.Thread(target=self._load_dubs, args=(m, ask), daemon=True).start()

    def _load_dubs(self, m, eps):
        def one(n):
            key = (m["id"], n)
            try:
                if not self.dub or not self.open_show or self.open_show["id"] != m["id"]:
                    raise LookupError("not needed any more")
                self.dubs[key] = (time.time(), bool(player_config(mal, n, True)))
                Q.put(("dub", None, key))
            except Exception:
                del self.dubs[key]  # still unknown: ask again next time
        try:
            mal = mal_id(m)
        except Exception:
            mal = None
        if not mal:
            for n in eps:
                del self.dubs[m["id"], n]
            return
        with ThreadPoolExecutor(8) as pool:
            pool.map(one, eps)

    def _on_dub(self, key):
        lbl = self.ep_rows.get(key[1])
        if lbl and lbl.img and self.open_show and self.open_show["id"] == key[0] and lbl.grey != self._no_dub(self.open_show, key[1]):
            self._draw_row(lbl)

    def _schedule_prefetch(self, ep=None):  # debounce: only look up once the user stops hovering around
        self._pf_ep = ep or self.cur
        if self._pf:
            self.after_cancel(self._pf)
        self._pf = self.after(400, self._do_prefetch)

    def _do_prefetch(self):
        if self._pf_ep:
            self._prefetch(*self._pf_ep)

    def _prefetch(self, m, ep):
        key = (m["id"], ep, self.dub)
        hit, fut = self.ready.get(key), self.pending.get(key)
        if (hit and time.time() - hit[0] < READY_TTL) or (fut and not fut.done()):
            return

        def job():
            try:
                self.ready[key] = (time.time(), stream(m, ep, key[2]))
            except Exception:
                pass  # Play will look it up again and show the error then
        for old in list(self.pending.values()):
            old.cancel()  # still waiting in line, and the user has moved on
        self.pending[key] = self.rpool.submit(job)

    def play_ep(self, m, n):
        key = (m["id"], n, self.dub)

        def get_args(fresh):
            if not fresh:
                hit = self.ready.get(key)
                if hit and time.time() - hit[0] < READY_TTL:
                    return hit[1]  # looked up ahead of time: instant
                fut = self.pending.get(key)
                if fut and not fut.cancel() and not fut.done():  # cancelled = it was only waiting in line: faster to do it here
                    Q.put(("status", None, (m["id"], "Finding the stream…")))
                    fut.result()  # a lookup is already running, wait for it instead of starting a second one
                    hit = self.ready.get(key)
                    if hit:
                        return hit[1]
            Q.put(("status", None, (m["id"], "Finding the stream…")))
            args = stream(m, n, key[2])
            self.ready[key] = (time.time(), args)
            return args

        def play():
            for fresh in (False, True):  # second round: the saved link had gone stale, look it up again
                args = get_args(fresh)
                if self.starting != key:
                    return  # another episode was picked meanwhile
                p = subprocess.Popen([MPV, "--force-window=immediate", "--fullscreen", "--ytdl=no", *args], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                     errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
                Q.put(("status", None, (m["id"], "Playing…")))
                nxt = threading.Timer(45, lambda: Q.put(("prefetch", None, (m, n + 1))))  # next episode looks itself up meanwhile
                nxt.daemon = True  # must not keep Python alive after the window is closed
                nxt.start()
                out = p.communicate()[0]
                nxt.cancel()
                pct = [int(x) for x in re.findall(r"\((\d+)%\)", out)]
                if pct or p.returncode == 0:
                    break
                self.ready.pop(key, None)
            else:
                lines = [l.strip() for l in out.replace("\r", "\n").split("\n") if l.strip() and not l.startswith("AV:")]
                raise RuntimeError(" | ".join(lines[-3:]) or "mpv stopped before playing")
            if p.returncode == 0 and pct and pct[-1] >= WATCHED_PCT:
                Q.put(("watched", None, (m, n)))
            Q.put(("status", None, (m["id"], "Finished")))

        def work():
            try:
                play()
            except Exception as e:
                Q.put(("status", None, (m["id"], "Failed: " + str(e))))
            finally:
                Q.put(("played", None, key))
        self.playing += 1
        threading.Thread(target=work, daemon=True).start()

    def _on_played(self, key):
        self.playing -= 1
        if self.starting == key:
            self.starting = None
        if self.closing and not self.playing:
            self._close()

    def _start_play(self, m, n):
        if self.starting == (m["id"], n, self.dub):
            return  # double click, or it is already on its way
        if self._no_dub(m, n):
            return self._on_status((m["id"], f"Failed: there is no English dub of episode {n} (yet)"))
        self.starting = (m["id"], n, self.dub)
        self.cur = (m, n)
        if self.status:
            self.status.configure(text="Starting…", fg=DIM)
        hh = self.hist.setdefault(str(m["id"]), {"media": m, "watched": [], "last": n, "ts": 0})
        hh["last"], hh["ts"] = n, time.time()  # remember where you are even if you stop early
        hh.pop("hidden", None)  # back on the Continue watching list
        save_json(HIST_FILE, self.hist)
        self._redraw_card(m)
        self.play_ep(m, n)
        if self.open_show and self.open_show["id"] == m["id"]:
            self._refresh_tiles()
        self._refresh_continue_card()

    def _resume_ep(self, m, h):
        return resume_ep(m, h, self.real_eps.get(m["id"], (0, None))[1])

    def _refresh_continue_card(self):
        started = self._started()
        if not started:
            self.continue_card.pack_forget()
            return
        h = started[0]
        m = h["media"]
        cached = self._cc_posters.get(m["id"])
        if cached:
            self._show_continue_card(m, h, cached)
            return

        def job():
            try:
                poster = cover(m)
            except Exception:
                poster = Image.new("RGB", (W, H), SURF2)
            self._cc_posters[m["id"]] = poster
            Q.put(("cccover", None, None))
        self.pool.submit(job)

    def _on_cccover(self, _):
        self._refresh_continue_card()  # not simply this show: a newer one may have been started meanwhile

    def _show_continue_card(self, m, h, poster):
        title = m["title"]["english"] or m["title"]["romaji"]
        self.continue_card.update_card(poster, title, self._resume_ep(m, h))
        self.continue_card.pack(side="right", padx=(0, 10))

    def _on_status(self, data):
        show, msg = data
        if self.status and self.open_show["id"] == show:
            self.status.configure(text=msg[:300], fg=BAD if msg.startswith("Failed") else DIM)

    def _on_watched(self, data):
        m, ep = data
        h = self.hist.setdefault(str(m["id"]), {"media": m, "watched": [], "last": ep, "ts": 0})
        h["watched"] = sorted(set(h["watched"]) | {ep})
        h["ts"] = time.time()
        save_json(HIST_FILE, self.hist)
        self._redraw_card(m)
        if self.open_show and self.open_show["id"] == m["id"]:
            self._refresh_tiles()
        self._refresh_continue_card()

    def _on_err(self, msg):
        for w in self.grid_fc.tiles.winfo_children():
            w.destroy()
        tk.Label(self.grid_fc.tiles, text="Couldn't load: " + msg, bg=BG, fg=BAD, font=("Segoe UI", 11)).grid(pady=40, padx=8)

    def _on_items(self, items):
        self.items, self.pils, self.imgs = items, [None] * len(items), [None] * len(items)
        self.cards = []
        if not items:
            text = "No suggestions yet. Like a few shows or watch some episodes first." if self.heading["text"] == "For you" and not self.genre else "Nothing here yet"
            self.grid_fc.set_tiles([tk.Label(self.grid_fc.tiles, text=text, bg=BG, fg=DIM, font=("Segoe UI", 12))])
            return
        frames = []
        for i, m in enumerate(items):
            f = tk.Frame(self.grid_fc.tiles, bg=BG, cursor="hand2")
            pic = tk.Label(f, bg=BG, bd=0, width=W // 7, height=H // 15)
            pic.pack()
            title = m["title"]["english"] or m["title"]["romaji"]
            tk.Label(f, text=title, bg=BG, fg=FG, wraplength=W, justify="left", anchor="nw", height=2,
                     font=("Segoe UI Semibold", 10)).pack(fill="x", pady=(8, 0))
            f.sub = tk.Label(f, bg=BG, anchor="w", font=("Segoe UI", 9), **self._card_text(m))
            f.sub.pack(fill="x")
            if self.heading["text"] == "Continue watching":
                self._card_button(f.sub, "✕", BAD, 0, lambda i=i: self._remove_started(i))
            elif self.heading["text"] == "For you":
                because, show = self.why[m["id"]]
                f.sub.configure(text=f"{because}\n{show if len(show) <= 17 else show[:16].rstrip() + '…'}", justify="left")
                self._card_button(f.sub, "👍", ACC2, -26, lambda i=i: self._rate_card(i, True))
                self._card_button(f.sub, "👎", BAD, 0, lambda i=i: self._rate_card(i, False))
            f.pic = pic
            frames.append(f)
            self.cards.append(f)
            for w in (f, *f.winfo_children()):
                w.bind("<Button-1>", lambda e, m=m: self.open_detail(m))
                w.bind("<Enter>", lambda e, i=i: self._hover(i, True))
                w.bind("<Leave>", lambda e, i=i: self._hover(i, False))
        self.grid_fc.set_tiles(frames)

    def _card_button(self, parent, text, color, x, cmd):
        b = tk.Label(parent, text=text, bg=BG, fg=DIM, font=("Segoe UI Symbol", 10), padx=6, cursor="hand2")
        b.place(relx=1, x=x, rely=0.5, anchor="e")
        b.bind("<Button-1>", lambda e: cmd())
        b.bind("<Enter>", lambda e: b.configure(fg=color))
        b.bind("<Leave>", lambda e: b.configure(fg=DIM))

    def _poster(self, i, hover):
        m = self.items[i]
        k = str(m["id"])
        return ImageTk.PhotoImage(poster_image(self.pils[i], m, self.hist.get(k), hover, k in self.marks))

    def _show_poster(self, i, n):
        self.imgs[i] = [n, None]  # keep references or tk drops the images; hover variant is built on first hover
        self.cards[i].pic.configure(image=n, width=W, height=H)

    def _redraw_card(self, m):  # its progress, star and text, after history/bookmark changes
        for i, it in enumerate(self.items):
            if it["id"] == m["id"]:
                self.cards[i].sub.configure(**self._card_text(m))
                if self.pils[i]:
                    self._show_poster(i, self._poster(i, False))

    def _card_text(self, m):
        h = self.hist.get(str(m["id"]))
        if h:
            return {"text": f"Ep {h['last']}  ·  {len(h['watched'])} watched", "fg": ACC2}
        return {"text": f"{m['episodes']} episodes" if m["episodes"] else "Ongoing", "fg": DIM}

    def _hover(self, i, on):
        if i >= len(self.imgs) or not self.imgs[i]:
            return
        if on and self.imgs[i][1] is None:
            self.imgs[i][1] = self._poster(i, True)
        self.cards[i].pic.configure(image=self.imgs[i][1 if on else 0])

    def _on_cover(self, data):
        i, mid, img, rendered = data
        if i < len(self.items) and self.items[i]["id"] == mid:  # list may have been replaced by a fresher one meanwhile
            self.pils[i] = img
            self._show_poster(i, ImageTk.PhotoImage(rendered))

    # --- show page ---
    open_show = None  # the media dict currently open, or None while browsing

    def toggle_mark(self, m):
        k = str(m["id"])
        if k in self.marks:
            del self.marks[k]
        else:
            self.marks[k] = {"media": m, "ts": time.time()}
        save_json(MARK_FILE, self.marks)
        self._redraw_card(m)
        self._draw_toggles()

    def open_detail(self, m):
        self.dgen += 1  # invalidates any in-flight hero/thumbnail fetch from the page being replaced
        dgen = self.dgen
        if not self.open_show or self.open_show["id"] != m["id"]:
            self.ep_page, self.ep_imgs = None, {}
        self.open_show = m
        h = self.hist.get(str(m["id"]))
        self.cur = (m, self._resume_ep(m, h))
        self._schedule_prefetch()  # start looking the resume episode up while the page renders

        self.browse.pack_forget()
        for w in self.detail_host.winfo_children():
            w.destroy()
        fc = FlowCanvas(self.detail_host, tile_w=0, gap=14, vertical=True)
        fc.pack(fill="both", expand=True)
        self.detail_host.pack(fill="both", expand=True)
        self.update_idletasks()
        self.fc, self.page_w = fc, fc.canvas.winfo_width()
        fc.on_view = self._draw_visible
        fc.canvas.itemconfigure(fc.win, width=self.page_w)
        fc.canvas.bind("<Configure>", self._page_resized, add="+")
        self._build_header(fc.header, m, h, dgen, self.page_w)
        self._build_tiles(fc, m, h, self._real_count(m), dgen, self.page_w)

    def _page_resized(self, e):
        if self._rl:
            self.after_cancel(self._rl)
            self._rl = None
        if e.width != self.page_w:
            self._rl = self.after(200, self._refresh_tiles)  # once the user stops dragging

    def _real_count(self, m):
        """Cached real released-episode count for an airing show (None if AniList already gave a firm total, or we
        haven't asked ani-cli yet / the answer is stale) — kicks off a background refresh when it's missing."""
        if m["episodes"] and m.get("status") == "FINISHED":
            return None
        cached = self.real_eps.get(m["id"])
        if cached and time.time() - cached[0] < READY_TTL:
            return cached[1]
        self.rpool.submit(self._fetch_real_count, m)
        return cached[1] if cached else None

    def _fetch_real_count(self, m):
        try:
            n = latest_real_episode(m)
        except Exception:
            n = None
        if n is not None:
            self.real_eps[m["id"]] = (time.time(), n)
            Q.put(("realcount", None, m))

    def _on_realcount(self, m):
        if self.open_show and self.open_show["id"] == m["id"]:
            self._refresh_tiles()

    def _on_hero(self, data):
        dgen, pil, m, title, w = data
        if dgen != self.dgen:
            return  # user moved to a different show's page before the poster arrived
        self.hero, self.hero_for = ImageTk.PhotoImage(hero_image(pil, m, title, w)), (m["id"], w)
        self.hero_label.configure(image=self.hero)

    def _build_header(self, parent, m, h, dgen, w):
        title = m["title"]["english"] or m["title"]["romaji"]
        Pill(parent, "←  Back", self._back, style="ghost").pack(anchor="w", pady=(0, 14))

        if self.hero_for != (m["id"], w):  # else it is still there from before this page was rebuilt
            pil = next((p for it, p in zip(self.items, self.pils) if it["id"] == m["id"]), None)
            if pil:
                self.hero_for = (m["id"], w)
            else:
                # not already cached from the browse grid (e.g. opened straight from Continue Watching): don't block
                # the UI thread on a network fetch here, show a placeholder and swap the real poster in once it lands.
                pil, self.hero_for = Image.new("RGB", (W, H), SURF2), None

                def job():
                    try:
                        real_pil = cover(m)
                    except Exception:
                        return
                    Q.put(("hero", None, (dgen, real_pil, m, title, w)))
                self.pool.submit(job)
            self.hero = ImageTk.PhotoImage(hero_image(pil, m, title, w))
        self.hero_label = tk.Label(parent, image=self.hero, bg=BG, bd=0)
        self.hero_label.pack(fill="x")

        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=(16, 4))
        Pill(row, f"▶  Play episode {self.cur[1]}", lambda: self._start_play(m, self.cur[1]), h=48, style="accent").pack(side="left")
        SubDub(row, self.dub, self._set_dub).pack(side="left", padx=(10, 0))
        self.toggles = tk.Frame(row, bg=BG)
        self.toggles.pack(side="left", padx=(10, 0))
        self._draw_toggles()
        Pill(row, "Download", lambda: download(self, m, self.cur[1]), h=48, style="ghost").pack(side="left")

        if h and h["watched"]:
            frac = min(1.0, len(h["watched"]) / m["episodes"]) if m["episodes"] else 0
            self.prog = ImageTk.PhotoImage(progress_image(min(w, 520), 8, frac))
            tk.Label(parent, text=f"Watched {ranges(h['watched'])}   ·   last: ep {h['last']}", bg=BG, fg=FG,
                     font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(14, 6))
            tk.Label(parent, image=self.prog, bg=BG, bd=0).pack(anchor="w")

        desc = re.sub(r"<[^>]+>|\s+", " ", m["description"] or "").strip()
        tk.Label(parent, text=textwrap.shorten(desc, 480, placeholder="…") or "No synopsis available.", bg=BG, fg=DIM,
                 wraplength=min(w, 900), justify="left", font=("Segoe UI", 10)).pack(anchor="w", pady=(14, 18))
        self.status = tk.Label(parent, text="", bg=BG, fg=DIM, wraplength=min(w, 900), justify="left", font=("Segoe UI", 9))
        self.status.pack(anchor="w", pady=(0, 10))
        tk.Label(parent, text="EPISODES", bg=BG, fg=DIM, font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(4, 10))

    def _draw_toggles(self):  # star and thumbs of the open show page, alone: building the whole page again takes 0.2 s
        if not self.open_show:
            return
        m = self.open_show
        old = self.toggles.winfo_children()
        Pill(self.toggles, "★" if str(m["id"]) in self.marks else "☆", lambda: self.toggle_mark(m), w=48, h=48, style="solid").grid(row=0, column=0, padx=(0, 10))
        for i, (text, like) in enumerate((("👍", True), ("👎", False)), 1):
            Pill(self.toggles, text, lambda like=like: self.rate(m, like), w=48, h=48,
                 style="accent" if self.rates.get(str(m["id"])) is like else "solid").grid(row=0, column=i, padx=(0, 10))
        for w in old:
            w.destroy()  # last, so the buttons don't flicker

    def _build_tiles(self, fc, m, h, real, dgen, w):
        watched = set(h["watched"]) if h else set()
        next_ep = self.cur[1]
        count = episode_count(m, h, real)
        if not count:
            fc.set_tiles([tk.Label(fc.tiles, text="No episode is out yet", bg=BG, fg=DIM, font=("Segoe UI", 12), anchor="w")])
            self.ep_rows = {}
            return
        pages = (count - 1) // EP_PAGE + 1
        page = min((next_ep - 1) // EP_PAGE if self.ep_page is None else self.ep_page, pages - 1)
        if pages > 1:
            bar = tk.Frame(fc.header, bg=BG)
            bar.pack(anchor="w", pady=(0, 8))
            for i in range(pages):
                Pill(bar, f"{i * EP_PAGE + 1}-{min(count, (i + 1) * EP_PAGE)}", lambda i=i: self._pick_page(i), w=110, h=34,
                     style="accent" if i == page else "ghost").grid(row=i // (w // 118), column=i % (w // 118), padx=(0, 8), pady=4)

        self.ep_rows = {}
        self.blank = ImageTk.PhotoImage(row_base(w, "plain", False))  # rows get their own image once they are visible
        frames = []
        for n in range(page * EP_PAGE + 1, min(count, (page + 1) * EP_PAGE) + 1):
            kind = "watched" if n in watched else ("next" if n == next_ep else "plain")
            lbl = tk.Label(fc.tiles, image=self.blank, bg=BG, bd=0)
            lbl.kind, lbl.w, lbl.n, lbl.thumb, lbl.img, lbl.grey = kind, w, n, self.ep_imgs.get(n), None, False
            lbl.bind("<Button-1>", lambda e, n=n: self._start_play(m, n))
            lbl.bind("<Button-3>", lambda e, n=n: download(self, m, n))
            lbl.bind("<Enter>", lambda e, lbl=lbl: self._row_hover(lbl, m, True))
            lbl.bind("<Leave>", lambda e, lbl=lbl: self._row_hover(lbl, m, False))
            frames.append(lbl)
            self.ep_rows[n] = lbl
        fc.set_tiles(frames)
        self.pool.submit(self._load_ep_thumbs, m, [n for n in self.ep_rows if n not in self.ep_imgs], dgen)
        self._ask_dubs()

    def _pick_page(self, i):
        self.ep_page = i
        self._refresh_tiles()

    def _load_ep_thumbs(self, m, eps, dgen):
        thumbs = self._thumbs_cache.get(m["id"])
        if thumbs is None:
            try:
                thumbs = streaming_thumbs(m["id"])
            except Exception:
                thumbs = {}
            self._thumbs_cache[m["id"]] = thumbs
        poster = None
        for n in eps:
            if dgen != self.dgen:
                return  # that page is gone
            url = thumbs.get(n)
            try:
                if url:
                    img = episode_thumb(m["id"], n, url)
                else:
                    poster = poster if poster is not None else cover(m)
                    img = fallback_thumb(poster, n)
            except Exception:
                continue  # that one row just stays without a thumbnail
            Q.put(("epthumb", None, (dgen, n, img.resize((THUMB_W, THUMB_H), Image.LANCZOS))))  # the originals are 20 times as big

    def _on_epthumb(self, data):
        dgen, n, img = data
        if dgen != self.dgen:
            return  # user moved to a different show's page meanwhile
        lbl = self.ep_rows.get(n)
        if not lbl:
            return
        lbl.thumb = self.ep_imgs[n] = img
        if lbl.img:
            self._draw_row(lbl)

    def _draw_visible(self):
        c, pitch = self.fc.canvas, ROWH + self.fc.gap // 2 * 2
        first = int(c.canvasy(0) - self.fc.tiles.winfo_y()) // pitch
        for lbl in list(self.ep_rows.values())[max(0, first - 1):max(0, first + c.winfo_height() // pitch + 3)]:
            if not lbl.img:
                self._draw_row(lbl)

    def _draw_row(self, lbl):
        lbl.grey = self._no_dub(self.open_show, lbl.n)
        lbl.img = ImageTk.PhotoImage(episode_row_image(lbl.w, lbl.n, "nodub" if lbl.grey else lbl.kind, False, lbl.thumb))
        lbl.hover_img = None  # rebuilt lazily next hover
        lbl.configure(image=lbl.img, cursor="arrow" if lbl.grey else "hand2")

    def _row_hover(self, lbl, m, on):
        if lbl.grey:
            return
        if on:
            if lbl.hover_img is None:
                lbl.hover_img = ImageTk.PhotoImage(episode_row_image(lbl.w, lbl.n, lbl.kind, True, lbl.thumb))
            lbl.configure(image=lbl.hover_img)
            self._schedule_prefetch((m, lbl.n))
        else:
            lbl.configure(image=lbl.img)

    def _refresh_tiles(self):  # something on the open show page changed: rebuild it, at the same scroll position
        if not self.open_show:
            return
        y, status = self.fc.canvas.canvasy(0), (self.status["text"], self.status["fg"])
        self.open_detail(self.open_show)
        self.status.configure(text=status[0], fg=status[1])
        c = self.fc.canvas
        c.update_idletasks()
        box = c.bbox("all")
        c.configure(scrollregion=box)
        c.yview_moveto(y / box[3])

    def _back(self):
        if self.heading["text"] == "Your bookmarks" and {str(m["id"]) for m in self.items} != set(self.marks):
            self.show_bookmarks()  # this show's star was changed
        elif self.heading["text"] == "Continue watching" and self.items[0]["id"] != self._started()[0]["media"]["id"]:
            self.show_watching()  # this show was just watched: it belongs at the front now
        elif self.heading["text"] == "For you" and self._known() & {m["id"] for m in self.items}:
            self.show_for_you()  # this show was just rated, saved or watched: suggest with that in mind
        else:
            self._show_browse()

    def _show_browse(self):
        self.open_show = self.status = None
        self.dgen += 1  # images still loading for the closed page have no widget to go to
        for w in self.detail_host.winfo_children():
            w.destroy()
        self.detail_host.pack_forget()
        self.browse.pack(fill="both", expand=True)


def download_args(args):
    """mpv arguments from resolve() -> (ffmpeg command, subtitle link or None, referrer, file name without extension)."""
    opt = dict(a[2:].split("=", 1) for a in args[:-1] if "=" in a)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", opt["force-media-title"])
    inputs = [args[-1], *([opt["audio-file"]] if "audio-file" in opt else [])]
    cmd = [tool("ffmpeg"), "-y", "-hide_banner"]
    for url in inputs:
        cmd += [*(["-extension_picky", "0"] if ".m3u8" in url else []), "-referer", opt["referrer"],
                *(["-headers", opt["http-header-fields"] + "\r\n"] if "http-header-fields" in opt else []), "-i", url]
    return ([*cmd, "-map", "0:v:0", "-map", f"{len(inputs) - 1}:a:0", "-c", "copy", str(DOWNLOADS / (name + ".part.mp4"))], opt.get("sub-file"), opt["referrer"], name)


def progress(lines):
    """ffmpeg's messages -> percent done, each time it changes."""
    total, last = 0, None
    for line in lines:
        for what, h, mi, s in re.findall(r"(Duration: |time=)(\d+):(\d+):([\d.]+)", line):
            secs = int(h) * 3600 + int(mi) * 60 + float(s)
            if what != "time=":
                total = max(total, secs)  # video and sound are separate inputs
            elif total and (pct := min(100, int(100 * secs / total))) != last:
                last = pct
                yield pct


def download(app, m, ep):
    """Saves in the background, the progress is shown on the show's page."""
    dub = app.dub

    def work():
        Q.put(("status", None, (m["id"], "Finding the stream…")))
        try:
            cmd, subs, ref, name = download_args(stream(m, ep, dub))
            DOWNLOADS.mkdir(parents=True, exist_ok=True)
            if subs:
                (DOWNLOADS / (name + ".vtt")).write_bytes(fetch(subs, ref))
            part = Path(cmd[-1])
            if part in app.downloads.values():
                raise RuntimeError(f"episode {ep} is already being downloaded")
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                 encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
            app.downloads[p] = part
            try:
                for pct in progress(p.stderr):
                    Q.put(("status", None, (m["id"], f"Downloading episode {ep}… {pct}%")))
                if p.wait():
                    part.unlink(missing_ok=True)  # half a video is of no use
                    raise RuntimeError(f"the download of episode {ep} stopped early")
                os.replace(part, DOWNLOADS / (name + ".mp4"))
            finally:
                del app.downloads[p]
            Q.put(("status", None, (m["id"], f"Episode {ep} saved in {DOWNLOADS}")))
        except Exception as e:
            Q.put(("status", None, (m["id"], "Failed: " + str(e))))
    threading.Thread(target=work, daemon=True).start()


def fail(msg):  # started by the shortcut there is no console to print to
    ctypes.windll.user32.MessageBoxW(0, msg, "CessAnime", 0x10)
    raise SystemExit(1)


def use_running():
    """-> True if a window is open already (then brought to the front): two would overwrite each other's watch history."""
    user32 = ctypes.windll.user32
    for _ in range(50):
        hwnd = user32.FindWindowW("TkTopLevel", "CessAnime")
        if not hwnd:
            return False
        if user32.IsWindowVisible(hwnd):
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # restore
            user32.SetForegroundWindow(hwnd)
            return True
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # closed, only waiting for the player: end it for good
        time.sleep(0.1)
    return False


if __name__ == "__main__":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("JanGHub.CessAnime")  # own taskbar icon, not python's
    except Exception:
        pass
    if use_running():
        raise SystemExit
    try:
        DATA.mkdir(exist_ok=True)
        App().mainloop()
        os._exit(0)  # everything is saved; don't wait for lookups that are still running
    except RuntimeError as e:  # history file locked
        fail(str(e))
