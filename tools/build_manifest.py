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

def duration(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", path], capture_output=True, text=True, timeout=60)
        return round(float(out.stdout.strip()), 2)
    except Exception:
        return 0

def first_ayah(n, ayah):
    if not ayah:
        return ""
    url = "https://api.alquran.cloud/v1/ayah/%d:%d/quran-simple" % (n, ayah)
    for _ in range(2):
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                t = json.load(r)["data"]["text"].strip()
            toks = t.split()
            if toks and norm(toks[0]) == "بسم":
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
        if reciter not in seen_slugs:
            seen_slugs[reciter] = SLUGS.get(reciter) or slug_for(reciter, seen_slugs)
        entries.append({
            "n": n, "from": frm, "to": to,
            "url": "audio/" + actual,
            "reciter": reciter,
            "dur": duration(path),
            "name": "",
            "first": first_ayah(n, frm),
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
