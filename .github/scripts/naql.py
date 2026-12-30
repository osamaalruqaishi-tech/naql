#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
يشتغل على GitHub Actions كل 15 دقيقة وبعد كل رفع:
1) يسجّل وقت وصول كل ملف جديد في مجلد files/
2) يحذف الملفات اللي مر عليها أكثر من 24 ساعة
3) لما ينحذف شي (تلقائي أو بيدك من الصفحة)، يمسح سجل المستودع (history) عشان ما يقدر أحد يرجّع الملفات المحذوفة
4) الملفات الكبيرة (أكثر من 50 ميجا) توصل قطع في .naql/parts، فيجمّعها ويحطها في Releases
5) يجهّز الصفحة وقائمة الملفات (files.json) للنشر على GitHub Pages
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

RETENTION_HOURS = float(os.environ.get("NAQL_HOURS", "24"))
RETENTION = RETENTION_HOURS * 3600
FILES = "files"
STATE = os.path.join(".naql", "added.json")
SITE = "_site"
PARTS = os.path.join(".naql", "parts")      # قطع الملفات الكبيرة قبل التجميع
BIG = os.path.join(".naql", "big.json")     # الملفات الكبيرة الموجودة في Releases
RELEASE = "naql-files"
REPO = os.environ.get("GITHUB_REPOSITORY", "")


def git(*args, check=True):
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit(f"git {' '.join(args)} فشل")
    return r


def set_output(name, value):
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")
    print(f"{name}={value}")


def list_files():
    found = {}
    for root, dirs, files in os.walk(FILES):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith("."):
                continue
            path = os.path.join(root, name)
            rel = os.path.relpath(path, FILES).replace(os.sep, "/")
            found[rel] = os.path.getsize(path)
    return found


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ================= الملفات الكبيرة =================

def gh(*args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit(f"gh {' '.join(args[:3])} فشل")
    return r


def load_big():
    try:
        with open(BIG, encoding="utf-8") as f:
            data = json.load(f)
        return [b for b in data if isinstance(b, dict) and b.get("path") and b.get("asset")]
    except (OSError, ValueError, TypeError):
        return []


def ensure_release():
    if gh("api", f"repos/{REPO}/releases/tags/{RELEASE}", check=False).returncode == 0:
        return
    # الوسم يأشر على نسخة فاضية، عشان ما يحتفظ بسجل ملفاتك القديمة
    tree = git("hash-object", "-t", "tree", "-w", os.devnull).stdout.strip()
    commit = git("commit-tree", tree, "-m", "naql").stdout.strip()
    git("push", "-f", "origin", f"{commit}:refs/tags/{RELEASE}")
    gh("release", "create", RELEASE, "-R", REPO, "--verify-tag", "--latest=false",
       "--title", "naql", "--notes", "ملفات كبيرة مؤقتة، تنحذف تلقائيًا بعد 24 ساعة.")


def import_parts(now):
    """يجمّع كل ملف كبير وصل قطع، ويرفعه في Releases. يرجّع (الملفات الجديدة، كم مجلد قطع انمسح)."""
    if not os.path.isdir(PARTS):
        return [], 0
    added, cleared = [], 0
    for fid in sorted(os.listdir(PARTS)):
        folder = os.path.join(PARTS, fid)
        cleared += 1
        try:
            with open(os.path.join(folder, "meta.json"), encoding="utf-8") as f:
                meta = json.load(f)
            path, size, count = str(meta["path"]), int(meta["size"]), int(meta["parts"])
            pieces = [os.path.join(folder, f"{i:04d}") for i in range(count)]
            if not re.fullmatch(r"[0-9a-f]{8,32}", fid) or not path or ".." in path.split("/"):
                raise ValueError("بيانات غير صالحة")
            if sum(os.path.getsize(p) for p in pieces) != size:
                raise ValueError("الملف ناقص")
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"⚠ تجاهلت ملف كبير ما اكتمل ({fid}): {e}")
            shutil.rmtree(folder, ignore_errors=True)
            continue

        # GitHub ما يقبل أسماء عربية هنا، فنستخدم اسم بسيط مع رقم مميز
        stem, ext = os.path.splitext(path.rsplit("/", 1)[-1])
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", stem).strip("-")[:60] or "file"
        ext = re.sub(r"[^A-Za-z0-9.]", "", ext)[:12]
        asset = f"{stem}-{fid[:8]}{ext}"
        with tempfile.TemporaryDirectory() as tmp:
            whole = os.path.join(tmp, asset)
            with open(whole, "wb") as out:
                for p in pieces:
                    with open(p, "rb") as f:
                        shutil.copyfileobj(f, out, 8 * 1024 * 1024)
                    os.remove(p)
            ensure_release()
            gh("release", "upload", RELEASE, whole, "-R", REPO, "--clobber")
        shutil.rmtree(folder, ignore_errors=True)
        added.append({"id": fid, "path": path, "size": size, "asset": asset, "added": now,
                      "url": f"https://github.com/{REPO}/releases/download/{RELEASE}/{asset}"})
        print(f"📦 ملف كبير جاهز: {path} ({size / 1048576:.0f} MB)")
    return added, cleared


def drop_old_assets(big):
    """يحذف من Releases أي ملف ما عاد في القائمة (مر عليه 24 ساعة، أو انحذف باليد)."""
    r = gh("api", f"repos/{REPO}/releases/tags/{RELEASE}", check=False)
    if r.returncode != 0:
        return
    keep = {b["asset"] for b in big}
    for a in json.loads(r.stdout).get("assets", []):
        if a["name"] not in keep:
            gh("api", "-X", "DELETE", f"repos/{REPO}/releases/assets/{a['id']}", check=False)
            print(f"🗑 انحذف من Releases: {a['name']}")


def remove_empty_dirs():
    for root, dirs, files in os.walk(FILES, topdown=False):
        if os.path.normpath(root) == os.path.normpath(FILES):
            continue
        try:
            os.rmdir(root)
        except OSError:
            pass


def build_site(present, state, big):
    shutil.rmtree(SITE, ignore_errors=True)
    os.makedirs(SITE)
    shutil.copy2("index.html", os.path.join(SITE, "index.html"))
    if os.path.isdir("app"):        # أيقونات التطبيق وملفات التثبيت على التلفون
        shutil.copytree("app", SITE, dirs_exist_ok=True)
    shutil.copytree(FILES, os.path.join(SITE, FILES),
                    ignore=shutil.ignore_patterns(".*"), dirs_exist_ok=True)
    listing = {
        "generated": time.time(),
        "hours": RETENTION_HOURS,
        "files": sorted(
            [{"path": p, "size": s, "added": state[p]} for p, s in present.items()]
            + [{k: b[k] for k in ("path", "size", "added", "url")} for b in big],
            key=lambda x: x["path"],
        ),
    }
    with open(os.path.join(SITE, "files.json"), "w", encoding="utf-8") as f:
        json.dump(listing, f, ensure_ascii=False)
    with open(os.path.join(SITE, ".nojekyll"), "w") as f:
        f.write("")


def main():
    event = os.environ.get("GITHUB_EVENT_NAME", "local")
    branch = os.environ.get("GITHUB_REF_NAME") or "main"
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"

    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git("config", "core.quotepath", "false")
    # نشتغل دايمًا على آخر نسخة في المستودع
    git("fetch", "origin", branch)
    git("reset", "--hard", f"origin/{branch}")
    start = git("rev-parse", "HEAD").stdout.strip()

    now = time.time()
    old_state = load_state()
    present = list_files()
    state = {p: old_state.get(p, now) for p in present}

    expired = sorted(p for p, t in state.items() if now - t >= RETENTION)
    for p in expired:
        os.remove(os.path.join(FILES, *p.split("/")))
        del state[p]
        del present[p]
        print(f"🗑 انحذف: {p}")
    new_big, cleared = import_parts(now)
    big = load_big()
    old_big = [b for b in big if now - b["added"] >= RETENTION]
    for b in old_big:
        print(f"🗑 انحذف: {b['path']}")
    big = [b for b in big if b not in old_big] + new_big
    big_changed = bool(new_big or old_big)
    if big_changed:
        os.makedirs(os.path.dirname(BIG), exist_ok=True)
        with open(BIG, "w", encoding="utf-8") as f:
            json.dump(big, f, ensure_ascii=False, indent=0)

    # ملفات حذفها صاحب الصفحة بيده: نمسح سجلها مثل المحذوف تلقائيًا
    by_hand = [p for p in old_state if p not in present and p not in expired]
    if git("log", "-1", "--format=%s").stdout.startswith("حذف يدوي"):
        by_hand = by_hand or ["?"]
    if by_hand:
        print(f"🗑 حذف يدوي: {len(by_hand)}")
    if expired:
        remove_empty_dirs()
    os.makedirs(FILES, exist_ok=True)
    keep = os.path.join(FILES, ".gitkeep")
    if not os.path.exists(keep):
        open(keep, "w").close()

    changed = bool(expired) or state != old_state or big_changed or cleared > 0
    if state != old_state:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=0, sort_keys=True)

    pushed = True
    if expired or by_hand or old_big or cleared:
        # نسخة جديدة بدون أي سجل قديم، عشان الملفات المحذوفة ما يقدر أحد يرجّعها
        git("checkout", "--orphan", "naql-clean")
        git("add", "-A")
        git("commit", "-q", "-m", 
            f"حذف تلقائي لـ {len(expired) + len(old_big)} ملف مر عليها {RETENTION_HOURS:g} ساعة" if expired or old_big
            else f"تجهيز {len(new_big)} ملف كبير" if cleared else "مسح سجل الملفات المحذوفة")
        r = git("push", f"--force-with-lease={branch}:{start}", "origin", f"HEAD:{branch}", check=False)
        pushed = r.returncode == 0
        if not pushed:
            print("⚠ وصل رفع جديد أثناء الحذف، بنعيد المحاولة في التشغيل الجاي.")
    elif changed:
        git("add", "-A")
        git("commit", "-q", "-m", "تسجيل وقت وصول الملفات")
        for _ in range(4):
            if git("push", "origin", f"HEAD:{branch}", check=False).returncode == 0:
                break
            git("pull", "--rebase", "origin", branch, check=False)
        else:
            pushed = False

    if pushed:
        build_site(present, state, big)
        if REPO:
            drop_old_assets(big)
    deploy = pushed and (event != "schedule" or changed)
    print(f"ملفات موجودة: {len(present) + len(big)} · انحذف: {len(expired)} · نشر: {deploy}")
    set_output("deploy", "true" if deploy else "false")
    if not in_actions and event == "local":
        return


if __name__ == "__main__":
    main()
