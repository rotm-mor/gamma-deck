"""Build the deck from the copy saved by the online editor.

Reads the deck from the Apps Script bridge (APPS_URL, APPS_KEY), downloads every
Drive clip or photo whose choice changed, encodes it into media/, and writes
content.js. Exits quietly when the bridge is not set up yet.
"""
import hashlib, json, os, re, subprocess, sys, tempfile, urllib.parse, urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONTENT = os.path.join(REPO, "content.js")
MEDIA = os.path.join(REPO, "media")
# the bridge address is public (the editor uses it too); the key is only needed to download clips
BRIDGE = "https://script.google.com/macros/s/AKfycbzJk_3_shw6WZ_YB0Q6ifWN1RvMhU8s_fXExFSJ24vySuQEKb6C_y_eKrxB4VFFG-7dqw/exec"
URL, KEY = os.environ.get("APPS_URL") or BRIDGE, os.environ.get("APPS_KEY", "")


def bridge(action):
    q = urllib.parse.urlencode({"action": action, "key": KEY})
    with urllib.request.urlopen(f"{URL}?{q}", timeout=120) as r:
        j = json.load(r)
    if j.get("error"):
        sys.exit(f"bridge error: {j['error']}")
    return j


def ffmpeg():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe(ff, path):
    info = subprocess.run([ff, "-nostdin", "-hide_banner", "-i", path], capture_output=True, text=True, errors="ignore").stderr
    v = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", info)
    w, h = (int(v[1]), int(v[2])) if v else (0, 0)
    rot = re.search(r"rotation of (-?[\d.]+)", info)
    if rot and abs(round(float(rot[1]))) % 180 == 90:
        w, h = h, w
    return w, h, ("smpte2084" if "smpte2084" in info else "arib-std-b67" if "arib-std-b67" in info else "")


def choice(src):
    return f"{src['driveId']}|{int(src.get('rotate') or 0) % 360}|{float(src.get('start') or 0):g}|{float(src.get('length') or 12):g}"


def download(token, file_id, dest):
    req = urllib.request.Request(f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&supportsAllDrives=true",
                                 headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=600) as r, open(dest, "wb") as f:
        while chunk := r.read(1 << 22):
            f.write(chunk)


def encode(ff, src_file, sid, src, is_video):
    rotate = int(src.get("rotate") or 0) % 360
    rf = {90: "transpose=1,", 180: "hflip,vflip,", 270: "transpose=2,"}.get(rotate, "")
    tag = hashlib.sha1(choice(src).encode()).hexdigest()[:8]
    if is_video:
        _, _, hdr = probe(ff, src_file)
        name = f"{sid}-{tag}"
        mp4, jpg = os.path.join(MEDIA, name + ".mp4"), os.path.join(MEDIA, name + ".jpg")
        base = rf + "fps=30,scale='if(gt(iw,ih),1280,720)':-2:flags=lanczos,format=yuv420p"
        # phone HDR (HLG / PQ) is tone-mapped to normal colours. The input colours are stamped on the frames,
        # because some clips are tagged HDR without primaries/matrix and zscale then finds "no path between
        # colorspaces"; if tone mapping still fails, the clip is encoded as is rather than dropped
        tries = []
        if hdr:
            tries.append(f"setparams=color_primaries=bt2020:colorspace=bt2020nc:color_trc={hdr}:range=tv,"
                         "zscale=t=linear:npl=203,format=gbrpf32le,"
                         "zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p," + base)
        tries.append(base)
        for k, vf in enumerate(tries):
            r = subprocess.run([ff, "-nostdin", "-loglevel", "error", "-y", "-ss", f"{float(src.get('start') or 0):.2f}", "-i", src_file,
                                "-an", "-t", f"{float(src.get('length') or 12):.2f}", "-vf", vf,
                                "-c:v", "libx264", "-preset", "slow", "-crf", "26", "-maxrate", "3000k", "-bufsize", "6000k",
                                "-profile:v", "high", "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709",
                                "-colorspace", "bt709", "-movflags", "+faststart", mp4], capture_output=True, text=True, errors="ignore")
            if r.returncode == 0:
                break
            print(f"{sid}: encode attempt {k + 1} failed: {r.stderr.strip()[-400:]}", flush=True)
        else:
            raise RuntimeError(f"{sid}: every encode attempt failed")
        subprocess.run([ff, "-nostdin", "-loglevel", "error", "-y", "-i", mp4, "-frames:v", "1", "-q:v", "4", jpg], check=True)
        w, h, _ = probe(ff, mp4)
        media = {"type": "video", "src": f"media/{name}.mp4", "poster": f"media/{name}.jpg"}
    else:
        from PIL import Image, ImageOps
        name = f"{sid}-{tag}"
        jpg = os.path.join(MEDIA, name + ".jpg")
        im = ImageOps.exif_transpose(Image.open(src_file)).convert("RGB")
        if rotate:
            im = im.rotate(-rotate, expand=True)  # clockwise, like the editor's ↻
        im.thumbnail((1600, 1600), Image.LANCZOS)
        im.save(jpg, "JPEG", quality=85, optimize=True, progressive=True)
        w, h = im.size
        media = {"type": "image", "src": f"media/{name}.jpg"}
    media["from"] = choice(src)
    ar = w / h if h else 1
    return media, (1.78 if ar >= 1.2 else (.75 if ar <= .85 else 1))


def main():
    deck = bridge("deck").get("deck")
    if not deck:
        print("no deck saved in Drive yet")
        return
    s = open(CONTENT, encoding="utf-8").read()
    current = {st["id"]: st for st in json.loads(s[s.index("["): s.rindex("]") + 1])}
    ff, token, out = None, None, []
    for st in deck:
        st = dict(st)
        src, old = st.get("source") or {}, current.get(st["id"], {})
        if src.get("driveId"):
            prev = old.get("media") or {}
            if prev.get("from") == choice(src) and os.path.exists(os.path.join(REPO, prev["src"].split("?")[0])):
                st["media"] = prev
                if not st.get("arLocked") and "ar" in old:
                    st["ar"] = old["ar"]
            else:
                # one clip that fails to download or encode must not hold back the rest of the deck:
                # the station keeps its current media and the clip is tried again on the next check
                try:
                    ff, token = ff or ffmpeg(), token or bridge("token")["token"]
                    is_video = (src.get("type") or "video") == "video"
                    with tempfile.TemporaryDirectory() as tmp:
                        f = os.path.join(tmp, "src")
                        print(f"{st['id']}: downloading {src.get('name', src['driveId'])}", flush=True)
                        download(token, src["driveId"], f)
                        media, ar = encode(ff, f, st["id"], src, is_video)
                except (Exception, SystemExit) as e:
                    print(f"{st['id']}: could not build {src.get('name', src['driveId'])}: {e!r}; keeping current media", flush=True)
                    if prev:
                        st["media"] = prev
                        if not st.get("arLocked") and "ar" in old:
                            st["ar"] = old["ar"]
                    st.pop("mediaRemoved", None)
                    out.append(st)
                    continue
                st["media"] = media
                if not st.get("arLocked"):
                    st["ar"] = ar
                keep = {os.path.basename(st["media"]["src"]), os.path.basename(st["media"].get("poster", ""))}
                for fn in os.listdir(MEDIA):  # drop this station's earlier encodes
                    if fn.startswith(st["id"] + "-") and fn not in keep:
                        os.remove(os.path.join(MEDIA, fn))
                print(f"{st['id']}: encoded {st['media']['src']}", flush=True)
        elif "media" not in st and old.get("media") and not st.get("mediaRemoved"):
            st["media"] = old["media"]
        st.pop("mediaRemoved", None)
        out.append(st)
    head = "// Deck content. Written by the online editor (editor/) via the site build; safe to edit by hand.\n"
    new = head + "window.DECK = " + json.dumps(out, ensure_ascii=False, indent=2) + ";\n"
    if new != s:
        open(CONTENT, "w", encoding="utf-8", newline="\n").write(new)
        print("content.js updated", flush=True)
        return True
    return False


def git(*args):
    return subprocess.run(["git", *args], cwd=REPO, check=True, capture_output=True, text=True).stdout


def publish():
    """Commit content.js and media, push, and ask Pages to rebuild."""
    git("add", "-A", "content.js", "media")
    if not git("status", "--porcelain", "content.js", "media").strip():
        return
    git("commit", "-m", "Update deck from the online editor")
    git("pull", "--rebase", "origin", "main")
    git("push", "origin", "HEAD:main")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if repo:
        subprocess.run(["gh", "api", "-X", "POST", f"repos/{repo}/pages/builds"], capture_output=True)
    print("published", flush=True)


def watch(seconds, every=30):
    """Check the deck in Drive every `every` seconds for `seconds`, publishing each change."""
    import time
    end = time.time() + seconds
    while time.time() < end:
        try:
            try:  # start from the latest commit, so changes pushed meanwhile are never built over
                git("pull", "--rebase", "origin", "main")
            except subprocess.CalledProcessError as e:
                print(f"pull failed: {e.stderr or e}", flush=True)
            if main():
                publish()
        except SystemExit as e:
            print(f"skipped: {e}", flush=True)
        except Exception as e:  # keep watching after a failed download or encode
            print(f"error: {e!r}", flush=True)
        time.sleep(every)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--watch":
        watch(int(sys.argv[2]))
    else:
        main()
