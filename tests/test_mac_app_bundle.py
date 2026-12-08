"""macOS GUI 를 실행 가능한 .app 번들로 배포하나(pytmux/pytmux-836).

# 무엇이 잘못돼 있었나

`client/scripts/make_app_bundle.sh`(pytmux-787)가 번들을 조립·ad-hoc 서명할 줄 알았지만 **맥에서
사람이 손으로** 돌려야 했고, 웹 내려받기의 macOS zip 은 **맨 Mach-O** 였다 — Finder 에서 두 번 누르면
터미널이 열리고 Dock 아이콘·번들 id 가 없다.

# 지금 모양

Pages 워크플로의 `app` 잡(macOS 러너)이 번들 스크립트로 굽고, 배포 잡이 그 zip 을
`landing_downloads.py --app-zip` 으로 받아 `/download/` 에 싣는다. 웹의 1순위 macOS 링크가 그 zip 이다.

# 여기서 재는 것 (맥도 CI 도 없이 — 파일만 읽는다)

⑴ 이름 넷이 한 글자도 같다 — 스크립트가 내는 zip · 워크플로가 올리고 건네는 zip ·
   `landing_downloads.APP_ZIP` · 웹 링크. 하나만 갈려도 배포는 초록인데 링크가 404 다.
⑵ 워크플로 배선 — `app` 잡이 macOS 에서 스크립트를 부르고, 배포 잡이 그것을 **기다리고**(needs)
   받아서 **건넨다**(`--app-zip`). 빠진 고리 하나가 「번들은 구웠는데 사이트엔 없다」다.
⑶ 공급망 — 이 워크플로는 id-token:write 를 쥔다(보안검수 2026-07-03 L8): 모든 `uses:` 가 커밋 SHA
   고정이고, 번들 잡은 배포 권한을 물려받지 않는다.
⑷ 웹이 가리키는 `/download/*` 가 전부 실제로 만들어지는 이름이다(대조군: 지어낸 이름은 걸린다).
⑸ `landing_downloads` 가 번들 zip 을 옮겨 싣고 SHA256SUMS 에 담는다 — 호출부(`main`)까지.
   번들을 안 품은 zip · 이름이 다른 zip 은 거절한다.
⑹ 번들 스크립트 — Info.plist 의 실행 파일 이름 = 복사한 이름, 고지·라이선스 동봉, 엄격 서명 검증.

되돌리면 실패해야 하는 것:
  · pages.yml 에서 `--app-zip …` 을 지우면 → ⑵
  · `needs: app` 을 지우면 → ⑵
  · `main` 의 `sums.extend(stage_app_zip(…))` 를 지우면 → ⑸
  · 웹 링크를 `…macos-arm64.app.zip` 에서 다른 이름으로 바꾸면 → ⑴·⑷
"""
import hashlib
import os
import re
import sys
import tempfile
import zipfile

import harness  # noqa: F401  (경로 설정)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import landing_downloads as ld  # noqa: E402

PAGES = os.path.join(REPO, ".github", "workflows", "pages.yml")
SCRIPT = os.path.join(REPO, "client", "scripts", "make_app_bundle.sh")
LANDING = os.path.join(REPO, "docs", "landing")
APP_EXE = "pytmux-gui.app/Contents/MacOS/pytmux-gui"


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def _jobs(text):
    """pages.yml 의 jobs: 아래를 잡 이름 → 본문 글로 자른다(yaml 의존 없이)."""
    body = text.split("\njobs:\n", 1)[1]
    jobs, name = {}, None
    for line in body.split("\n"):
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if m:
            name = m.group(1)
            jobs[name] = []
        elif name:
            jobs[name].append(line)
    return {k: "\n".join(v) for k, v in jobs.items()}


def _landing_html():
    for root, dirs, files in os.walk(LANDING):
        dirs[:] = [d for d in dirs if d != "_dist"]
        for fn in files:
            if fn.endswith(".html"):
                yield os.path.join(root, fn)


def _download_links(paths):
    links = set()
    for p in paths:
        links.update(re.findall(r'href="/download/([^"#?]+)"', _read(p)))
    return links


def test_zip_name_agrees_everywhere():
    name = ld.APP_ZIP
    assert name == "pytmux-gui-macos-arm64.app.zip", name
    script = _read(SCRIPT)
    assert f'ditto -c -k --sequesterRsrc --keepParent "$APP" "$OUT/{name}"' in script, (
        "make_app_bundle.sh 가 내는 zip 이름이 landing_downloads.APP_ZIP 와 다르다")
    jobs = _jobs(_read(PAGES))
    assert f"path: _app/{name}" in jobs["app"], "pages.yml app 잡이 올리는 이름이 다르다"
    assert f"--app-zip _app/{name}" in jobs["deploy"], "pages.yml 배포 잡이 건네는 이름이 다르다"
    links = _download_links(_landing_html())
    assert name in links, f"웹에 {name} 링크가 없다: {sorted(links)}"


def test_pages_workflow_builds_waits_for_and_ships_the_bundle():
    jobs = _jobs(_read(PAGES))
    assert set(jobs) >= {"app", "deploy"}, sorted(jobs)
    app, deploy = jobs["app"], jobs["deploy"]
    assert re.search(r"^    runs-on: macos-", app, re.M), "번들 잡이 macOS 러너가 아니다(codesign 은 맥에서만)"
    assert re.search(r"^\s+run: sh client/scripts/make_app_bundle\.sh _app\s*$", app, re.M), (
        "번들 잡이 make_app_bundle.sh 를 부르지 않는다")
    assert re.search(r"^    needs: \[?\s*app\b", deploy, re.M), "배포 잡이 번들 잡을 기다리지 않는다(needs: app)"
    up = re.search(r"actions/upload-artifact@.*?\n\s+with:\n\s+name: (\S+)", app, re.S)
    down = re.search(r"actions/download-artifact@.*?\n\s+with:\n\s+name: (\S+)", deploy, re.S)
    assert up and down and up.group(1) == down.group(1), "올린 아티팩트와 받는 아티팩트 이름이 다르다"
    assert re.search(r"python3 scripts/landing_downloads\.py _site/download --app-zip ", deploy), (
        "배포 잡이 번들 zip 을 landing_downloads 에 건네지 않는다")
    # 받은 뒤에 건넨다 — 차례가 뒤집히면 파일이 없다.
    assert deploy.index("download-artifact") < deploy.index("--app-zip")


def test_actions_are_pinned_and_bundle_job_cannot_deploy():
    text = _read(PAGES)
    uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)", text, re.M)
    assert uses, "uses: 를 하나도 못 찾았다 — 파서가 낡았다"
    loose = [u for u in uses if not re.search(r"@[0-9a-f]{40}$", u)]
    assert not loose, f"커밋 SHA 로 고정 안 된 액션: {loose}"
    app = _jobs(text)["app"]
    perm = re.search(r"^    permissions:\n((?:      .*\n)+)", app + "\n", re.M)
    assert perm, "번들 잡에 permissions 가 없다 — 워크플로의 id-token/pages 쓰기를 물려받는다"
    granted = perm.group(1)
    assert "id-token" not in granted and "pages" not in granted, granted


def test_every_download_link_is_something_we_produce():
    produced = {f"{stem}.zip" for stem, _ in ld.TARGETS} | {ld.APP_ZIP, "SHA256SUMS.txt"}
    links = _download_links(_landing_html())
    assert links, "웹에서 /download/ 링크를 하나도 못 찾았다"
    stray = links - produced
    assert not stray, f"배포가 만들지 않는 파일을 가리키는 링크: {sorted(stray)}"
    # 대조군: 지어낸 링크는 걸려야 한다.
    with tempfile.TemporaryDirectory() as td:
        fake = os.path.join(td, "x.html")
        with open(fake, "w", encoding="utf-8") as f:
            f.write('<a href="/download/pytmux-gui-macos-arm64.dmg">x</a>')
        assert _download_links([fake]) - produced == {"pytmux-gui-macos-arm64.dmg"}


def _fake_bundle_zip(td, name=ld.APP_ZIP, with_exe=True):
    path = os.path.join(td, name)
    with zipfile.ZipFile(path, "w") as z:
        if with_exe:
            z.writestr(APP_EXE, b"\xcf\xfa\xed\xfe fake mach-o")
        z.writestr("pytmux-gui.app/Contents/Info.plist", b"<plist/>")
    return path


def _dies(fn, *a):
    try:
        fn(*a)
    except SystemExit:
        return True
    return False


def test_stage_app_zip_copies_and_hashes_and_refuses_bad_input():
    with tempfile.TemporaryDirectory() as td:
        src_dir, out = os.path.join(td, "in"), os.path.join(td, "out")
        os.makedirs(src_dir)
        os.makedirs(out)
        src = _fake_bundle_zip(src_dir)
        rows = ld.stage_app_zip(src, out)
        dest = os.path.join(out, ld.APP_ZIP)
        assert os.path.isfile(dest)
        with open(src, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        assert rows == [(digest, ld.APP_ZIP)], rows
        # 번들을 안 품은 zip · 이름이 다른 zip · 없는 파일은 거절.
        bad_dir = os.path.join(td, "bad")
        os.makedirs(bad_dir)
        assert _dies(ld.stage_app_zip, _fake_bundle_zip(bad_dir, with_exe=False), out)
        assert _dies(ld.stage_app_zip, _fake_bundle_zip(bad_dir, name="other.zip"), out)
        assert _dies(ld.stage_app_zip, os.path.join(td, "nope", ld.APP_ZIP), out)


def test_main_puts_the_bundle_in_sha256sums():
    """호출부까지 — 헬퍼만 재면 main 에서 부르는 줄을 지워도 통과한다."""
    with tempfile.TemporaryDirectory() as td:
        src_dir, out = os.path.join(td, "in"), os.path.join(td, "out")
        os.makedirs(src_dir)
        src = _fake_bundle_zip(src_dir)
        # 낱 이진 zip(수십 MB)은 이 시험의 관심 밖이라 표를 비운다.
        with harness.patched(ld, TARGETS=()):
            assert ld.main([out, "--app-zip", src]) == 0
        sums = _read(os.path.join(out, "SHA256SUMS.txt"))
        assert re.search(r"^[0-9a-f]{64}  " + re.escape(ld.APP_ZIP) + "$", sums, re.M), sums
        assert os.path.isfile(os.path.join(out, ld.APP_ZIP))
        # 대조군: --app-zip 없이 부르면 그 줄이 없다.
        out2 = os.path.join(td, "out2")
        with harness.patched(ld, TARGETS=()):
            assert ld.main([out2]) == 0
        assert ld.APP_ZIP not in _read(os.path.join(out2, "SHA256SUMS.txt"))


def test_bundle_script_is_self_consistent():
    s = _read(SCRIPT)
    exe = re.search(r"<key>CFBundleExecutable</key><string>([^<]+)</string>", s).group(1)
    assert f'cp "$BIN" "$APP/Contents/MacOS/{exe}"' in s, (
        f"Info.plist 의 CFBundleExecutable({exe}) 과 복사하는 이름이 다르다 — Finder 가 못 연다")
    icon = re.search(r"<key>CFBundleIconFile</key><string>([^<]+)</string>", s).group(1)
    assert f'"$APP/Contents/Resources/{icon}.icns"' in s, "아이콘 파일 이름이 Info.plist 와 다르다"
    for res in ("THIRD-PARTY-NOTICES.md", "LICENSE"):
        assert f'"$APP/Contents/Resources/{res}"' in s, f"번들에 재배포 고지 {res} 가 없다"
    assert 'codesign --verify --deep --strict "$APP"' in s
    assert s.index("codesign --force") < s.index("codesign --verify") < s.index("ditto -c")
