#!/usr/bin/env python3
"""Open Images 範例圖庫下載腳本（只用標準函式庫）。

  --plan  只下載中繼資料，印出各類可用張數與預估下載量。
  --yes   實際下載照片，寫出處清單 credits.csv。

挑選規則見 docs/design/2026-12-09-photo-search-v1.md「Open Images 範例圖庫」。
"""
import argparse
import csv
import hashlib
import os
import sys
import time
import urllib.request

LABELS_URL = "https://storage.googleapis.com/openimages/v7/oidv7-val-annotations-human-imagelabels.csv"
CLASSES_URL = "https://storage.googleapis.com/openimages/v7/oidv7-class-descriptions.csv"
IMAGES_URL = "https://storage.googleapis.com/openimages/2018_04/validation/validation-images-with-rotation.csv"
PHOTO_URL = "https://open-images-dataset.s3.amazonaws.com/validation/{}.jpg"

LICENSE_URL = "https://creativecommons.org/licenses/by/2.0/"
LICENSE_NAME = "CC BY 2.0"

DEFAULT_SEED = "mini-ai-nas-v1"
MAIN_TOTAL = 300
MAIN_PER_CORE = 20
DEMO_PER_CATEGORY = 2
MIN_PER_CORE = 12  # 10 主圖庫 + 2 示範
EST_PHOTO_BYTES = 200 * 1024  # 設計抽查 87～228 KB，取上緣估計
META_BYTES_NOTE = 44  # MB，設計文件用 HEAD 查得
TIMEOUT = 30
RETRIES = 3

CREDITS_FIELDS = ["sha256", "image_id", "set", "filename", "title", "author",
                  "author_profile_url", "license", "license_url", "source_url"]


def _any(*names):
    return lambda L: any(n in L for n in names)


# (key, 說明, 是否核心類, 判斷函式(標籤顯示名稱集合) -> bool)；順序即優先順序，一張照片只屬一類
CATEGORIES = [
    ("beach_coast", "海灘或海岸", True, _any("Beach", "Coast")),
    ("cat", "貓", True, _any("Cat")),
    ("pizza", "披薩", True, _any("Pizza")),
    ("snow_mountain", "雪山", True,
     lambda L: ("Mountain" in L or "Mountain range" in L) and "Snow" in L),
    ("city_night", "城市夜景", True,
     lambda L: "Night" in L and any(n in L for n in ("City", "Skyline", "Cityscape", "Building"))),
    ("dog", "狗", False, _any("Dog")),
    ("flower", "花", False, _any("Flower")),
    ("car", "汽車", False, _any("Car")),
    ("food", "食物", False, lambda L: "Food" in L and "Pizza" not in L),
    ("building", "建築", False, lambda L: "Building" in L and "Night" not in L),
]
NEEDED_NAMES = {"Beach", "Coast", "Cat", "Pizza", "Mountain", "Mountain range", "Snow", "Night",
                "City", "Skyline", "Cityscape", "Building", "Dog", "Flower", "Car", "Food"}


def http_get(url, timeout=TIMEOUT):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def _rank_key(seed, image_id):
    return hashlib.sha1((seed + image_id).encode("utf-8")).hexdigest()


def _rotation_ok(value):
    value = (value or "").strip()
    if not value:
        return True
    try:
        return float(value) == 0
    except ValueError:
        return False


def load_meta(meta_dir, downloader, log=print):
    """下載（已存在就沿用）三個中繼資料檔，回傳 (labels, classes, images) 的路徑。"""
    os.makedirs(meta_dir, exist_ok=True)
    paths = []
    for url in (LABELS_URL, CLASSES_URL, IMAGES_URL):
        path = os.path.join(meta_dir, url.rsplit("/", 1)[1])
        if not os.path.exists(path):
            log(f"下載中繼資料：{url}")
            data = downloader(url)
            tmp = path + ".part"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        paths.append(path)
    return paths


def find_candidates(labels_path, classes_path, images_path, seed=DEFAULT_SEED, warn=None):
    """回傳 {key: [image_row, ...]}：每類依 sha1(seed+ImageID) 排序，一張照片只出現在一類。"""
    with open(classes_path, encoding="utf-8-sig", newline="") as f:
        mid_name = {}
        for row in csv.reader(f):
            if len(row) >= 2 and row[0] != "LabelName":
                mid_name[row[0]] = row[1]
    wanted = {mid for mid, n in mid_name.items() if n in NEEDED_NAMES}
    for name in sorted(NEEDED_NAMES - set(mid_name.values())):
        msg = f"警告：class-descriptions 找不到類別名稱 {name!r}，用到它的分類會缺少候選"
        if warn:
            warn(msg)
        else:
            print(msg, file=sys.stderr)

    with open(images_path, encoding="utf-8-sig", newline="") as f:
        images = {}
        for row in csv.DictReader(f):
            if row.get("License") == LICENSE_URL and _rotation_ok(row.get("Rotation")):
                images[row["ImageID"]] = row

    image_labels = {}
    with open(labels_path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            try:
                if float(row["Confidence"]) != 1:
                    continue
            except (KeyError, ValueError):
                continue
            iid = row["ImageID"]
            if iid in images and row["LabelName"] in wanted:
                image_labels.setdefault(iid, set()).add(mid_name[row["LabelName"]])

    used = set()
    result = {}
    for key, _desc, _core, pred in CATEGORIES:
        ids = sorted((i for i, L in image_labels.items() if i not in used and pred(L)),
                     key=lambda i: _rank_key(seed, i))
        used.update(ids)
        result[key] = [images[i] for i in ids]
    return result


def quotas(candidates):
    """回傳 {key: (demo 張數, 主圖庫張數)}。核心類先取；其他類平分剩下的名額。"""
    out = {}
    main_used = 0
    for key, _d, core, _p in CATEGORIES:
        if core:
            n = len(candidates[key])
            demo = min(DEMO_PER_CATEGORY, n)
            main = min(MAIN_PER_CORE, n - demo)
            out[key] = (demo, main)
            main_used += main
    others = [c for c in CATEGORIES if not c[2]]
    remaining = max(MAIN_TOTAL - main_used, 0)
    base, extra = divmod(remaining, len(others))
    for i, (key, _d, _c, _p) in enumerate(others):
        share = base + (1 if i < extra else 0)
        n = len(candidates[key])
        demo = min(DEMO_PER_CATEGORY, n)
        out[key] = (demo, min(share, n - demo))
    return out


def print_plan(candidates, q, out=print):
    total = 0
    out("類別            可用張數  示範  主圖庫")
    for key, desc, core, _p in CATEGORIES:
        demo, main = q[key]
        total += demo + main
        out(f"{desc}（{key}）{'*' if core else ''}  可用 {len(candidates[key])}  示範 {demo}  主圖庫 {main}")
    out(f"預計下載 {total} 張，約 {total * EST_PHOTO_BYTES / 1024 / 1024:.0f} MB"
        f"（另有中繼資料約 {META_BYTES_NOTE} MB）。標 * 的是核心類，各需至少 {MIN_PER_CORE} 張。")


def short_cores(candidates):
    return [(k, len(candidates[k])) for k, _d, core, _p in CATEGORIES
            if core and len(candidates[k]) < MIN_PER_CORE]


def inside(child, parent):
    c, p = os.path.realpath(child), os.path.realpath(parent)
    return c == p or c.startswith(p.rstrip(os.sep) + os.sep)


def fetch_photo(image_id, downloader, sleep, log):
    url = PHOTO_URL.format(image_id)
    for attempt in range(1, RETRIES + 1):
        try:
            data = downloader(url)
        except Exception as e:  # 網路錯誤一律重試
            log(f"  {image_id} 第 {attempt} 次失敗：{e}")
            if attempt < RETRIES:
                sleep(1)
            continue
        if data[:3] != b"\xff\xd8\xff":
            log(f"  {image_id} 不是 JPEG，略過")
            return None
        return data
    return None


def download_all(candidates, q, photo_dir, demo_dir, credits_path, downloader, sleep, log):
    os.makedirs(photo_dir, exist_ok=True)
    os.makedirs(demo_dir, exist_ok=True)
    rows = []
    seen_hash = set()
    shortfalls = []
    for key, _d, _c, _p in CATEGORIES:
        want_demo, want_main = q[key]
        got = {"demo": 0, "main": 0}
        for row in candidates[key]:
            if got["demo"] >= want_demo and got["main"] >= want_main:
                break
            target = "demo" if got["demo"] < want_demo else "main"
            data = fetch_photo(row["ImageID"], downloader, sleep, log)
            if data is None:
                continue  # 換下一張候選
            digest = hashlib.sha256(data).hexdigest()
            if digest in seen_hash:
                log(f"  {row['ImageID']} 內容與已下載的重複，略過")
                continue
            seen_hash.add(digest)
            filename = row["ImageID"] + ".jpg"
            with open(os.path.join(demo_dir if target == "demo" else photo_dir, filename), "wb") as f:
                f.write(data)
            got[target] += 1
            rows.append({
                "sha256": digest, "image_id": row["ImageID"], "set": target,
                "filename": filename, "title": row.get("Title", ""),
                "author": row.get("Author", ""),
                "author_profile_url": row.get("AuthorProfileURL", ""),
                "license": LICENSE_NAME, "license_url": LICENSE_URL,
                "source_url": row.get("OriginalLandingURL", ""),
            })
            write_credits(credits_path, rows)  # 每張寫一次，中斷後已下載的仍在清單上
        log(f"{key}：示範 {got['demo']}/{want_demo}，主圖庫 {got['main']}/{want_main}")
        if got["demo"] < want_demo or got["main"] < want_main:
            shortfalls.append((key, got["demo"], want_demo, got["main"], want_main))
    return rows, shortfalls


def unlisted_files(rows, photo_dir, demo_dir):
    """兩個資料夾裡不在出處清單上的檔案（可能是舊檔或使用者自己放的，只列出不刪）。"""
    listed = {(r["set"], r["filename"]) for r in rows}
    extra = []
    for name, folder in (("main", photo_dir), ("demo", demo_dir)):
        for fn in sorted(os.listdir(folder)):
            if os.path.isfile(os.path.join(folder, fn)) and (name, fn) not in listed:
                extra.append(os.path.join(folder, fn))
    return extra


def write_credits(path, rows):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CREDITS_FIELDS)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def main(argv=None, downloader=None, sleep=time.sleep, out=print):
    home = os.path.expanduser("~")
    ap = argparse.ArgumentParser(description="下載 Open Images CC BY 2.0 範例圖庫")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true", help="只下載中繼資料並印出計畫")
    mode.add_argument("--yes", action="store_true", help="實際下載照片")
    ap.add_argument("--photo-dir", default=os.path.join(home, "nas", "photos"))
    ap.add_argument("--demo-dir", default=os.path.join(home, "nas", "demo-photos"))
    ap.add_argument("--credits", default=os.path.join(home, "nas", "credits.csv"))
    ap.add_argument("--meta-dir", default=os.path.join(home, ".local", "share", "mini-ai-nas", "openimages-meta"))
    ap.add_argument("--seed", default=DEFAULT_SEED)
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    downloader = downloader or (lambda url: http_get(url))

    if args.yes and inside(args.demo_dir, args.photo_dir):
        out(f"錯誤：示範資料夾 {args.demo_dir} 在照片資料夾 {args.photo_dir} 裡面（或相同），"
            "會被索引。請改用照片資料夾之外的路徑。")
        return 2

    labels, classes, images = load_meta(args.meta_dir, downloader, out)
    candidates = find_candidates(labels, classes, images, args.seed)
    q = quotas(candidates)
    print_plan(candidates, q, out)
    short = short_cores(candidates)
    if short:
        out("錯誤：以下核心類可用張數不足 %d：%s" % (
            MIN_PER_CORE, "、".join(f"{k}={n}" for k, n in short)))
        return 1
    if args.plan:
        return 0

    rows, shortfalls = download_all(candidates, q, args.photo_dir, args.demo_dir,
                                    args.credits, downloader, sleep, out)
    write_credits(args.credits, rows)
    code = 0
    if shortfalls:
        out("錯誤：下列類別沒有湊滿目標張數：")
        for key, d, wd, m, wm in shortfalls:
            out(f"  {key}：示範 {d}/{wd}，主圖庫 {m}/{wm}")
        code = 1
    extra = unlisted_files(rows, args.photo_dir, args.demo_dir)
    if extra:
        out("錯誤：以下檔案不在出處清單上（舊檔或自己放的？腳本不會刪除，請自行處理）：")
        for path in extra:
            out(f"  {path}")
        code = 1
    if code == 0:
        out(f"完成：{len(rows)} 張，出處清單 {args.credits}")
    return code


if __name__ == "__main__":
    sys.exit(main())
