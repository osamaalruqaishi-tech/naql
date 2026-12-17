#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
يشتغل على GitHub Actions كل 15 دقيقة وبعد كل رفع:
1) يسجّل وقت وصول كل ملف جديد في مجلد files/
2) يحذف الملفات اللي مر عليها أكثر من 24 ساعة
3) لما ينحذف شي، يمسح سجل المستودع (history) عشان ما يقدر أحد يرجّع الملفات المحذوفة
4) يجهّز الصفحة وقائمة الملفات (files.json) للنشر على GitHub Pages
"""

import json
import os
import shutil
import subprocess
import sys
import time

RETENTION_HOURS = float(os.environ.get("NAQL_HOURS", "24"))
RETENTION = RETENTION_HOURS * 3600
FILES = "files"
STATE = os.path.join(".naql", "added.json")
SITE = "_site"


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


def remove_empty_dirs():
    for root, dirs, files in os.walk(FILES, topdown=False):
        if os.path.normpath(root) == os.path.normpath(FILES):
            continue
        try:
            os.rmdir(root)
        except OSError:
            pass


def build_site(present, state):
    shutil.rmtree(SITE, ignore_errors=True)
    os.makedirs(SITE)
    shutil.copy2("index.html", os.path.join(SITE, "index.html"))
    shutil.copytree(FILES, os.path.join(SITE, FILES),
                    ignore=shutil.ignore_patterns(".*"), dirs_exist_ok=True)
    listing = {
        "generated": time.time(),
        "hours": RETENTION_HOURS,
        "files": sorted(
            ({"path": p, "size": s, "added": state[p]} for p, s in present.items()),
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
    if expired:
        remove_empty_dirs()
    os.makedirs(FILES, exist_ok=True)
    keep = os.path.join(FILES, ".gitkeep")
    if not os.path.exists(keep):
        open(keep, "w").close()

    changed = bool(expired) or state != old_state
    if changed:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=0, sort_keys=True)

    pushed = True
    if expired:
        # نسخة جديدة بدون أي سجل قديم، عشان الملفات المحذوفة ما يقدر أحد يرجّعها
        git("checkout", "--orphan", "naql-clean")
        git("add", "-A")
        git("commit", "-q", "-m", f"حذف تلقائي لـ {len(expired)} ملف مر عليها {RETENTION_HOURS:g} ساعة")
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
        build_site(present, state)
    deploy = pushed and (event != "schedule" or changed)
    print(f"ملفات موجودة: {len(present)} · انحذف: {len(expired)} · نشر: {deploy}")
    set_output("deploy", "true" if deploy else "false")
    if not in_actions and event == "local":
        return


if __name__ == "__main__":
    main()
