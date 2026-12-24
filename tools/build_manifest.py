#!/usr/bin/env python3
# Builds manifest.json from recordings.txt + the files in audio/.
# Runs in GitHub Actions on every change; nothing here needs editing by hand.
import json, os, re, subprocess, sys, datetime, unicodedata, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDIO = os.path.join(ROOT, "audio")
LIST = os.path.join(ROOT, "recordings.txt")
OUT = os.path.join(ROOT, "manifest.json")
DEFAULT_RECITER = "مؤمن فوزي"
SLUGS = {"مؤمن فوزي": "momen-fawzy"}

errors = []

def norm(s):
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip()

def slug_for(reciter, seen):
    if reciter in seen:
        return seen[reciter]
    s = re.sub(r"[^a-z0-9]+", "-", reciter.lower()).strip("-")
    return s or "r" + str(len(seen) + 1)

MP3_BITRATES = {
    (1, 1): [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
    (1, 2): [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
    (1, 3): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    (2, 1): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
    (2, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    (2, 3): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
MP3_RATES = {1: [44100, 48000, 32000], 2: [22050, 24000, 16000], 25: [11025, 12000, 8000]}

def mp3_duration(path):
    data = open(path, "rb").read()
    i = 0
    if data[:3] == b"ID3" and len(data) > 10:
        i = 10 + ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F))
    while i + 4 < len(data):
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            h = data[i:i + 4]
            ver_bits = (h[1] >> 3) & 0x03
            layer_bits = (h[1] >> 1) & 0x03
            br_idx = (h[2] >> 4) & 0x0F
            sr_idx = (h[2] >> 2) & 0x03
            ver = {3: 1, 2: 2, 0: 25}.get(ver_bits)
            layer = {3: 1, 2: 2, 1: 3}.get(layer_bits)
            if ver and layer and 0 < br_idx < 15 and sr_idx < 3:
                kbps = MP3_BITRATES[(1 if ver == 1 else 2, layer)][br_idx]
                if kbps:
                    return round((len(data) - i) * 8 / (kbps * 1000), 2)
        i += 1
    return 0

def mp4_duration(path):
    data = open(path, "rb").read()

    def walk(start, end):
        i = start
        while i + 8 <= end:
            size = int.from_bytes(data[i:i + 4], "big")
            typ = data[i + 4:i + 8]
            if size == 1:
                size = int.from_bytes(data[i + 8:i + 16], "big")
                body = i + 16
            else:
                body = i + 8
            if size < 8:
                return None
            if typ in (b"moov", b"trak", b"mdia"):
                got = walk(body, i + size)
                if got:
                    return got
            if typ == b"mvhd":
                ver = data[body]
                if ver == 1:
                    ts = int.from_bytes(data[body + 20:body + 24], "big")
                    du = int.from_bytes(data[body + 24:body + 32], "big")
                else:
                    ts = int.from_bytes(data[body + 12:body + 16], "big")
                    du = int.from_bytes(data[body + 16:body + 20], "big")
                if ts:
                    return du / ts
            i += size
        return None

    got = walk(0, len(data))
    return round(got, 2) if got else 0

ADTS_RATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350]

def adts_duration(path):
    """Raw ADTS AAC (an .aac/.m4a stream of frames, 1024 samples each)."""
    data = open(path, "rb").read()
    i, frames, rate, n = 0, 0, 0, len(data)
    while i + 7 <= n:
        if data[i] != 0xFF or (data[i + 1] & 0xF6) != 0xF0:
            i += 1
            continue
        sr_idx = (data[i + 2] >> 2) & 0x0F
        if sr_idx >= len(ADTS_RATES):
            i += 1
            continue
        frame_len = ((data[i + 3] & 0x03) << 11) | (data[i + 4] << 3) | ((data[i + 5] & 0xE0) >> 5)
        if frame_len < 7:
            i += 1
            continue
        if not rate:
            rate = ADTS_RATES[sr_idx]
        frames += 1
        i += frame_len
    return round(frames * 1024 / rate, 2) if rate and frames else 0

def to_mp3(src, dst):
    """A phone upload is often an .m4a that is really raw ADTS AAC, and Safari
    refuses that when the server sends it as audio/mp4. Anything that is not an
    mp3 is converted to the same mono 96k mp3 the rest of the collection uses."""
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-ac", "1", "-ar", "44100",
                            "-codec:a", "libmp3lame", "-b:a", "96k", dst],
                           capture_output=True, text=True, timeout=300)
        return r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0
    except Exception:
        return False

def duration(path):
    """Length in seconds, without needing ffmpeg on the machine."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", path], capture_output=True, text=True, timeout=60)
        if out.returncode == 0 and out.stdout.strip():
            return round(float(out.stdout.strip()), 2)
    except Exception:
        pass
    try:
        head = open(path, "rb").read(2)
        if len(head) == 2 and head[0] == 0xFF and (head[1] & 0xF6) == 0xF0:
            return adts_duration(path)
    except Exception:
        pass
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".mp3":
            return mp3_duration(path)
        if ext in (".m4a", ".mp4", ".aac", ".mov"):
            return mp4_duration(path)
    except Exception:
        pass
    return 0

def first_ayah(n, ayah):
    if not ayah:
        return ""
    url = "https://api.alquran.cloud/v1/ayah/%d:%d/quran-simple" % (n, ayah)
    for _ in range(3):
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                t = json.load(r)["data"]["text"].replace("\ufeff", "").strip()
            toks = t.split()
            # the API prefixes the basmala to the first ayah of a surah; it is
            # only stripped when it is a prefix, not when it is the ayah itself
            if toks and norm(toks[0]) == "بسم" and not (n == 1 and ayah == 1):
                t = " ".join(toks[4:])
            return t
        except Exception:
            continue
    return ""

def files_in_audio():
    return {f.lower(): f for f in os.listdir(AUDIO) if os.path.isfile(os.path.join(AUDIO, f))}

def main():
    if not os.path.exists(LIST):
        sys.exit("recordings.txt is missing")
    audio = files_in_audio()
    entries, seen_slugs = [], {}
    previous = {}
    if os.path.exists(OUT):
        try:
            for e in json.load(open(OUT, encoding="utf-8")).get("surahs", []):
                previous[(int(e.get("n", 0)), int(e.get("from", 0) or 0), int(e.get("to", 0) or 0))] = e.get("first") or ""
        except Exception:
            previous = {}
    for lineno, raw in enumerate(open(LIST, encoding="utf-8"), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"\s*[,|]\s*|\t+", line) if p.strip()]
        if len(parts) < 3:
            parts = line.split()
        if len(parts) < 3:
            errors.append("سطر %d: مش مفهوم — لازم 3 أجزاء على الأقل (سورة, آيات, اسم الملف)\n    %s" % (lineno, line))
            continue
        try:
            n = int(parts[0])
        except ValueError:
            errors.append("سطر %d: رقم السورة مش رقم: %s" % (lineno, parts[0]))
            continue
        if not 1 <= n <= 114:
            errors.append("سطر %d: رقم السورة لازم 1-114: %s" % (lineno, parts[0]))
            continue
        rng = parts[1].replace("–", "-").replace("—", "-")
        m = re.match(r"^(\d+)\s*[-:]\s*(\d+)$", rng)
        if m:
            frm, to = int(m.group(1)), int(m.group(2))
        elif re.match(r"^\d+$", rng):
            frm = to = int(rng)
        else:
            errors.append("سطر %d: صيغة الآيات لازم تكون مثل 23-37: %s" % (lineno, parts[1]))
            continue
        name = parts[2]
        reciter = parts[3] if len(parts) > 3 and parts[3] else DEFAULT_RECITER
        actual = audio.get(name.lower())
        if not actual:
            cand = [a for k, a in audio.items() if os.path.splitext(k)[0] == os.path.splitext(name.lower())[0]]
            actual = cand[0] if cand else None
        if not actual:
            errors.append("سطر %d: الملف '%s' مش موجود في فولدر audio" % (lineno, name))
            continue
        path = os.path.join(AUDIO, actual)
        if os.path.splitext(actual)[1].lower() != ".mp3":
            conv = os.path.splitext(actual)[0] + ".mp3"
            convp = os.path.join(AUDIO, conv)
            if os.path.exists(convp) or to_mp3(path, convp):
                actual, path = conv, convp
            else:
                print("note: %s is not an mp3 and could not be converted; using it as it is" % actual)
        if reciter not in seen_slugs:
            seen_slugs[reciter] = SLUGS.get(reciter) or slug_for(reciter, seen_slugs)
        first = first_ayah(n, frm) or previous.get((n, frm, to), "")
        entries.append({
            "n": n, "from": frm, "to": to,
            "url": "audio/" + actual,
            "reciter": reciter,
            "dur": duration(path),
            "name": "",
            "first": first,
            "size": os.path.getsize(path),
        })
    if errors:
        print("\n".join(errors))
        sys.exit(1)
    entries.sort(key=lambda e: (e["n"], e["from"]))
    manifest = {
        "updated": datetime.date.today().isoformat(),
        "reciters": seen_slugs,
        "surahs": entries,
    }
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    missing = [e["url"] for e in entries if not e["first"]]
    print("recordings: %d" % len(entries))
    if missing:
        print("no opening ayah for: %s" % ", ".join(missing))

if __name__ == "__main__":
    main()
