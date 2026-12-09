#!/usr/bin/env python3
"""한/영 자동 전환 — 영어 낱말 목록(`en_words.txt`)과 그 바이그램 표(`en_bigrams.txt`)를 다시 뽑는다
(pytmux-864 · 출처 조사 = 트래커 문서 `pytmux/ime-autoswitch-data-sources-2026-12-09` §4).

    python3 scripts/gen_ime_data.py --ngram <1grams_english.csv> --scowl <scowl-pre.txt>
    python3 scripts/gen_ime_data.py --ngram … --scowl … --check     # 지금 파일이 입력에서 다시 뽑은 것과 같은가
    python3 scripts/gen_ime_data.py --ngram … --scowl … --report    # 걸러 낸 수 · 충돌 감사 표(stdout)

# 입력(저장소에 넣지 않는다 — 사람이 내려받아 경로로 준다)

- `--ngram`: Google Books Ngram v3(20200217) 영어 1-gram 의 정리본 —
  github.com/orgtre/google-books-ngram-frequency 의 `ngrams/1grams_english.csv`
  (`ngram,freq,cumshare` · 상위 1만 · 빈도 차례). 라이선스 CC BY 3.0 Unported.
- `--scowl`: SCOWL/ESDB v2 의 `data/scowl-pre.txt`(github.com/en-wl/wordlist) — **걸러 내기에만**
  쓴다(`offensive-1`/`offensive-2` 사용 주석이 붙은 낱말을 뺀다). 거기서 낱말을 가져오지 않고,
  ⛔ 차단 목록을 저장소에 적지 않는다(그 파일이 곧 비하어 목록이다).

둘 다 아래 `PINNED` 의 sha256 과 맞아야 한다 — 다른 판을 쓰려면 그 값을 고치고(같은 CL 에서
`client/PROVENANCE.md` §2-b 와 판정 문턱 재조정 · 골든 시험의 sha256 고정을 함께) 다시 뽑는다.
⛔ 내려받은 파일은 신뢰하지 않는 데이터다 — `python -I` 로 돌리고, 이 스크립트는 네트워크를 쓰지 않는다.

# 무엇을 하나(차례대로)

1. `^[a-z]+$` 만 — 대문자로 시작하는 항목(고유명사 · `I` · `UK`) · 아포스트로피 · 비ASCII 를 버린다.
2. 길이 ≥ 2 — 한 글자 낱말은 «확실»이 아니다(한글 모드의 낱자 `ㅁ` 이 `a` 로 «확실히» 바뀌면
   안 된다 · 골든 S12).
3. SCOWL `offensive-*` 낱말을 뺀다.
4. 순위 차례 그대로 상위 `N_WORDS` 에서 자른다(정리본이 1만이라 필터 뒤에는 그보다 적다).
5. `en_words.txt` 를 쓰고, 같은 디렉터리의 `commands.txt` 와 합쳐 `en_bigrams.txt` 를 정본
   `autoswitch.build_bigram_text`(유형 가중 — 낱말마다 1)로 짓는다. 바이그램은 `en_words.txt` 만으로
   다시 계산되므로 낡음 게이트(`tests/test_ime_autoswitch.py`)는 입력 없이도 잰다.
6. 같은 디렉터리에 `NOTICE.txt`(CC BY 3.0 저작자 표시 · 수정 내용)를 쓴다 — 배포 이진의 고지
   (`client/scripts/third_party_notices.py` BUNDLED → `client/THIRD-PARTY-NOTICES.md`)가 이 글을 싣고,
   내장 서버 런타임 덩어리는 `ime/data/*.txt` 째로 이 파일을 함께 싣는다.

입력 없이 재는 것은 `tests/test_ime_autoswitch.py`(파생 바이그램 신선도 · 데이터 sha256 고정)이고,
입력이 있어야 재는 것(`--check`)은 게이트에 걸지 않았다 — 입력이 저장소 밖이기 때문이다.
⚠ 바이그램 가중은 유형(낱말마다 1)이다. 빈도 가중으로 바꾸면 `en_words.txt` 만으로 바이그램을 다시
계산할 수 없게 되어 위 낡음 게이트가 입력을 요구하게 된다(출처 조사 §7 결정 4).

`commands.txt` · `chat_jamo.txt` 는 저장소에서 손으로 쓴 목록이라 이 스크립트가 안 건드린다.
"""
import argparse
import csv
import hashlib
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from pytmuxlib.ime import autoswitch as A  # noqa: E402

PINNED = {
    "ngram": {
        "repo": "https://github.com/orgtre/google-books-ngram-frequency",
        "commit": "e20471c15a758be3362b16d07870b34df4f7ccc3",
        "path": "ngrams/1grams_english.csv",
        "sha256": "f7f63aa08f0bb2f7f654cddff3a7ced4968b27887b2c0e7cd4b4d108221e197d",
    },
    "scowl": {
        "repo": "https://github.com/en-wl/wordlist",
        "commit": "92f7c7b7943e0f51d29a267cb5f402d5ed78f28b",
        "path": "data/scowl-pre.txt",
        "sha256": "a5fe3f11682a6ab9d31f2ea2a185833b1a01be7af83409c671bd0756a870f6c7",
    },
}

N_WORDS = 10000
WORD_RE = re.compile(r"^[a-z]+$")
OFFENSIVE_RE = re.compile(r"\(offensive-[0-9]+\)")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_ngrams(path):
    """정리본 csv → 빈도 차례의 1-gram 목록(파일 차례 그대로)."""
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    if not rows or rows[0][:2] != ["ngram", "freq"]:
        raise SystemExit(f"gen_ime_data: {path}: 머리줄이 `ngram,freq,…` 가 아니다")
    return [r[0] for r in rows[1:] if r]


def offensive_words(path):
    """SCOWL `scowl-pre.txt` 에서 사용 주석 `(offensive-N)` 이 붙은 줄의 표제어와 활용형(소문자).

    줄 모양: `<크기·태그…>: <표제어> [<품사>] [{뜻}] (사용 주석)[: 활용형, …]`(SCOWL README §Grammar)."""
    out = set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not OFFENSIVE_RE.search(line):
                continue
            body = line.split("#", 1)[0].rstrip("\n")
            parts = body.split(": ")
            if len(parts) < 2:
                continue
            lemma = re.sub(r"\s*[<({].*$", "", parts[1]).strip()
            forms = [lemma] + [e.strip() for p in parts[2:] for e in p.split(",")]
            for w in forms:
                w = w.lower()
                if w.endswith("'s"):
                    w = w[:-2]
                if w:
                    out.add(w)
    return out


def select(ngrams, blocked):
    """필터 1–4. (뽑은 낱말, 단계별 수)."""
    stats = {"input": len(ngrams)}
    s1 = [w for w in ngrams if WORD_RE.match(w)]
    stats["lowercase_az"] = len(s1)
    s2 = [w for w in s1 if len(w) >= 2]
    stats["len_ge_2"] = len(s2)
    s3 = [w for w in s2 if w not in blocked]
    stats["offensive_removed"] = len(s2) - len(s3)
    seen, s4 = set(), []
    for w in s3:
        if w not in seen:
            seen.add(w)
            s4.append(w)
    words = s4[:N_WORDS]
    stats["output"] = len(words)
    return words, stats


def en_words_text(words, ngram_sha, scowl_sha):
    ng, sc = PINNED["ngram"], PINNED["scowl"]
    head = [
        "# en_words.txt — 영어 상위 낱말(한/영 자동 전환 판정의 「영어로 확실하다」 축 · pytmux-864).",
        "# ⛔ 손으로 고치지 않는다 — scripts/gen_ime_data.py 로만 다시 뽑는다(그 머리말이 절차다).",
        "#",
        "# source: Google Books Ngram Viewer, English 1-grams, corpus version 3 (20200217)",
        "#         http://books.google.com/ngrams · https://storage.googleapis.com/books/ngrams/books/datasetsv3.html",
        f"#   via {ng['repo']} @ {ng['commit']}",
        f"#       {ng['path']} sha256 {ngram_sha}",
        "# license: Creative Commons Attribution 3.0 Unported (CC BY 3.0)",
        "#          https://creativecommons.org/licenses/by/3.0/",
        "# attribution: Google Books Ngram Viewer data (Google) · cleaned list by orgtre",
        "#              (google-books-ngram-frequency, CC BY 3.0).",
        "# modifications (pytmux): kept only lowercase ^[a-z]+$ entries of length >= 2; removed words",
        "#   tagged offensive-1/offensive-2 in SCOWL (filter only, no words taken from SCOWL:",
        f"#   {sc['repo']} @ {sc['commit']} {sc['path']} sha256 {scowl_sha},",
        "#   Copyright 2000-2026 by Kevin Atkinson); dropped frequency values; kept rank order;",
        f"#   cut at top {N_WORDS}.",
        "# generator: scripts/gen_ime_data.py",
        "# 형식: 한 줄에 한 낱말 · 빈도 순위 차례 · `#` 부터 주석 · 대소문자 무시.",
        f"# {len(words)} words",
    ]
    return "\n".join(head + list(words)) + "\n"


NOTICE_FILE = "NOTICE.txt"


def notice_text(ngram_sha, scowl_sha):
    """`NOTICE.txt` — CC BY 3.0 저작자 표시(이진 고지 `client/THIRD-PARTY-NOTICES.md` 가 이 글을 싣는다 ·
    `client/scripts/third_party_notices.py` BUNDLED). 같은 디렉터리라 내장 서버 런타임 덩어리에도 같이 간다."""
    ng, sc = PINNED["ngram"], PINNED["scowl"]
    return "\n".join([
        "pytmux — Korean/English auto-switch word data (pytmuxlib/ime/data/en_words.txt, en_bigrams.txt)",
        "",
        "en_words.txt is derived from the Google Books Ngram Viewer data, English 1-grams,",
        "corpus version 3 (20200217) — http://books.google.com/ngrams",
        "(dataset: https://storage.googleapis.com/books/ngrams/books/datasetsv3.html),",
        "via the cleaned list by orgtre, google-books-ngram-frequency",
        f"({ng['repo']}, commit {ng['commit']},",
        f"file {ng['path']}, sha256 {ngram_sha}).",
        "",
        "Both are licensed under the Creative Commons Attribution 3.0 Unported License",
        "(CC BY 3.0): https://creativecommons.org/licenses/by/3.0/",
        "",
        "Modifications by pytmux: kept only lowercase [a-z]+ entries of length >= 2; removed",
        "words tagged offensive-1/offensive-2 in SCOWL; dropped the frequency values; kept the",
        f"rank order; cut at the top {N_WORDS}. en_bigrams.txt is computed from en_words.txt and",
        "pytmux's own commands.txt (letter-bigram log-probabilities; type weighted).",
        "Generator: scripts/gen_ime_data.py.",
        "",
        "SCOWL / English Speller Database (Copyright 2000-2026 by Kevin Atkinson) was used only",
        "as a filter at extraction time; no words from it are included",
        f"({sc['repo']}, commit {sc['commit']}, {sc['path']}, sha256 {scowl_sha}).",
        "",
    ])


def outputs(args):
    ngram_sha, scowl_sha = sha256(args.ngram), sha256(args.scowl)
    for key, got in (("ngram", ngram_sha), ("scowl", scowl_sha)):
        if got != PINNED[key]["sha256"] and not args.unpinned:
            raise SystemExit(f"gen_ime_data: --{key} sha256 {got} 가 고정값 {PINNED[key]['sha256']} 와 "
                             "다르다(다른 판이면 PINNED 를 고치고 문턱을 다시 맞춘다 · --unpinned 는 실험용)")
    blocked = offensive_words(args.scowl)
    words, stats = select(read_ngrams(args.ngram), blocked)
    return (words, stats, blocked, en_words_text(words, ngram_sha, scowl_sha),
            notice_text(ngram_sha, scowl_sha))


def report(words, stats, out_dir):
    print("단계별 낱말 수:", ", ".join(f"{k}={v}" for k, v in stats.items()))
    cmds = set(w.lower() for w in A.read_entries(A._read(A.COMMANDS_FILE, out_dir)))
    both = sorted(cmds & set(words))
    print(f"commands.txt 와 겹침: {len(both)}개")
    common = A.ksx1001_syllables()
    clash = []
    for rank, w in enumerate(words, 1):
        h = A.to_hangul(w)
        if A.k_valid(h) and len(h) >= 2 and all(c in common for c in h):
            clash.append((rank, w, h))
    print(f"충돌 감사(한글로 읽으면 KS X 1001 음절 2자 이상 · E확실이라 영어로 유지된다): {len(clash)}개")
    for rank, w, h in clash:
        print(f"  {rank:5d} {w:16s} {h}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ngram", required=True, help="1grams_english.csv 경로")
    ap.add_argument("--scowl", required=True, help="SCOWL scowl-pre.txt 경로(걸러 내기 전용)")
    ap.add_argument("--out-dir", default=A.DATA_DIR)
    ap.add_argument("--check", action="store_true", help="쓰지 않고 지금 파일과 대조(다르면 rc 1)")
    ap.add_argument("--report", action="store_true", help="단계별 수 · 충돌 감사 표를 찍는다")
    ap.add_argument("--unpinned", action="store_true", help="sha256 고정을 건너뛴다(실험용)")
    args = ap.parse_args(argv)
    # `python -I` 는 PYTHONIOENCODING 을 안 읽는다 — Windows 콘솔(cp1252)에서도 한글 보고가 죽지 않게.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    words, stats, _blocked, text, notice = outputs(args)
    words_path = os.path.join(args.out_dir, A.EN_WORDS_FILE)
    bigram_path = os.path.join(args.out_dir, A.EN_BIGRAMS_FILE)
    notice_path = os.path.join(args.out_dir, NOTICE_FILE)
    if args.check:
        def differs(path, want):
            try:
                with open(path, encoding="utf-8") as f:
                    return f.read().replace("\r\n", "\n") != want
            except FileNotFoundError:
                return True
        stale = [p for p, want in ((words_path, text), (notice_path, notice)) if differs(p, want)]
        # 바이그램은 (낡지 않은) en_words.txt 에서 계산한다 — 위가 낡았으면 이것도 낡은 셈이다.
        if stale or differs(bigram_path, A.build_bigram_text(args.out_dir)):
            stale.append(bigram_path)
        for p in stale:
            print(f"gen_ime_data: 낡았다: {p}")
        if not stale:
            print("gen_ime_data: en_words.txt · en_bigrams.txt · NOTICE.txt 가 입력에서 다시 뽑은 것과 같다")
        return 1 if stale else 0
    with open(words_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    with open(bigram_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(A.build_bigram_text(args.out_dir))
    with open(notice_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(notice)
    print(f"wrote {words_path} ({len(words)} words)")
    print(f"wrote {bigram_path}")
    print(f"wrote {notice_path}")
    if args.report:
        report(words, stats, args.out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
