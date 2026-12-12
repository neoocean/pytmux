# pytmux 셸 통합(fish) — 명령 경계를 서버에 알린다(pytmux-896).
#
# `shell-integration.sh` 의 fish 판이다. **같은 OSC 규약**(133 A/C/D · 633;E · 7)을 쓰므로
# 서버(`segment.py`)에는 셸별 분기가 없다.
#
# 자동 주입: pytmux 서버가 대화형 fish 패널을 `fish --init-command 'source <이 파일>'` 로 띄운다
# (`blocks/launch.py`). fish 는 `--init-command` 를 **설정(config.fish · conf.d) 을 다 읽은 뒤**
# 돈다 — 사용자 설정은 그대로 읽히고 통합은 그 위에 올라온다.
# 수동 설치(자동 주입을 끈 서버 · pytmux 밖):
#
#     echo 'set -q PYTMUX; and source <저장소>/pytmuxlib/blocks/shell-integration.fish' >> ~/.config/fish/config.fish
#
# 둘 다 걸려도 무해하다 — 아래 가드가 두 번째를 건너뛴다.
#
# # fish 4 의 자체 표식
#
# fish 4.0 부터 fish 가 **스스로** OSC 133 표식(A·C·D)을 낸다(기능 플래그 `mark-prompt` · 기본 켬 ·
# 4.0.6 부터 `no-mark-prompt` 로 끌 수 있다). 그 위에 우리가 A/C/D 를 또 내면 서버는 A 를 두 번 받아
# 빈 블록을 하나씩 더 세운다. 그래서 fish 가 스스로 표식을 내면 우리는 **fish 가 안 주는 것만** 낸다:
#
#   * 633;E — 명령줄(fish 4 의 133;C 는 `cmdline_url=` 로 싣는데 서버는 633;E 만 읽는다)
#   * 7     — cwd(fish 4.3 이전에는 fish 가 안 낸다. 같은 cwd 를 두 번 받는 것은 서버가 무시한다)
#
# 표식을 안 내는 fish(3.x · `no-mark-prompt`)에서는 A/C/D 를 우리가 낸다.

if not set -q __pytmux_shell_integration; and status is-interactive
    # 세션 안에서만 막는다(export 안 한 전역) — 패널 안에서 연 중첩 fish 는 제 통합을 싣는다.
    set -g __pytmux_shell_integration 1

    # 사용자가 이미 다른 OSC 133 통합(iTerm2·Ghostty·kitty·VSCode·WezTerm 류)을 걸었으면 겹치지
    # 않게 133 은 안 낸다(그쪽이 블록 경계를 낸다). 명령줄·cwd 는 그래도 낸다.
    set -g __pytmux_mark 1
    if string match -qr -- '(?i)iterm2|ghostty|__ksi_|__vsc|wezterm|osc133' (functions -a -n)
        set -g __pytmux_mark 0
    end
    # fish 4.x 의 자체 표식 — 4.0.0~4.0.5 는 플래그 없이 늘 켜져 있고(그때 test-feature 는 2 =
    # 모름), 4.0.6 부터는 플래그가 1(꺼짐)일 때만 안 낸다.
    set -l __pytmux_major (string split -m1 . -- $version)[1]
    if string match -qr -- '^[0-9]+$' $__pytmux_major; and test $__pytmux_major -ge 4
        status test-feature mark-prompt 2>/dev/null
        test $status -ne 1; and set -g __pytmux_mark 0
    end

    set -g __pytmux_nl \n
    set -g __pytmux_cr \r
    set -g __pytmux_esc \e
    set -g __pytmux_bel \a

    # ESC ] <payload> ESC \ — `.sh` 의 __pytmux_osc 와 같은 형식(BEL 이 아니라 ST).
    function __pytmux_osc
        printf '\e]%s\e\\\\' $argv[1]
    end

    # 명령줄을 OSC 필드로 안전하게(`.sh` 의 __pytmux_report_cmd 와 **같은 표**). 백슬래시를 먼저 —
    # 뒤 치환이 만든 백슬래시와 섞이지 않게.
    # `| string collect` 는 명령 치환이 줄바꿈에서 값을 쪼개지 않게 한 덩어리로 묶는다(여러 줄 명령).
    # 인자는 늘 `"$s"` 로 준다 — 빈 목록이 되면 `string replace` 가 표준입력(터미널)을 읽는다.
    function __pytmux_report_cmd
        set -l s "$argv[1]"
        set -l bs '\\'
        set s (string replace -a -- $bs '\\\\' "$s" | string collect)
        set s (string replace -a -- ';' '\\x3b' "$s" | string collect)
        set s (string replace -a -- $__pytmux_nl '\\x0a' "$s" | string collect)
        set s (string replace -a -- $__pytmux_cr '\\x0d' "$s" | string collect)
        set s (string replace -a -- $__pytmux_esc '\\x1b' "$s" | string collect)
        # BEL 도 OSC 종결자다 — 안 바꾸면 명령줄의 BEL 하나가 프레임을 끊는다(`.sh` 와 같은 수정).
        set s (string replace -a -- $__pytmux_bel '\\x07' "$s" | string collect)
        # 서버도 자르지만(MAX_CMD_LEN) 긴 붙여넣기를 파이프에 흘리지 않는다.
        # 따옴표 안 "$t" 로 붙인다 — `"…"(치환)` 은 치환이 빈 목록이면 인자 자체가 사라진다.
        set -l t (string sub -l 1024 -- "$s" | string collect)
        __pytmux_osc "633;E;$t"
    end

    # cwd 를 file:// URL 로. OSC 종결자·줄바꿈은 **퍼센트**로 인코딩한다(pytmux-144 · 검수
    # 2026-08-05 — 서버가 이 필드를 `unquote` 하므로 `\xHH` 가 아니라 `%HH`).
    function __pytmux_report_cwd
        set -l s "$hostname$PWD"
        set s (string replace -a -- $__pytmux_esc '%1B' "$s" | string collect)
        set s (string replace -a -- $__pytmux_bel '%07' "$s" | string collect)
        set s (string replace -a -- $__pytmux_cr '%0D' "$s" | string collect)
        set s (string replace -a -- $__pytmux_nl '%0A' "$s" | string collect)
        __pytmux_osc "7;file://$s"
    end

    # ── 훅 ───────────────────────────────────────────────────────────────────
    # fish_postexec = 명령 끝(`$status` 가 그 명령의 종료 코드) · fish_prompt = 프롬프트 직전 ·
    # fish_preexec = 실행 직전(`$argv[1]` 이 **사용자가 친 줄 그대로**다 — zsh 의 `$1` 과 같은 품질).
    # fish 는 빈 줄(빈 Enter)에는 preexec/postexec 을 안 낸다 — 그때 A 를 또 내면 서버가 지금 열린
    # 프롬프트 블록을 빈 블록으로 닫고 새로 연다. 그래서 「명령이 돌았나」를 보고 A 를 낸다.
    function __pytmux_postexec --on-event fish_postexec
        set -l code $status
        if test "$__pytmux_mark" = 1; and set -q __pytmux_running
            __pytmux_osc "133;D;$code"
        end
        set -e __pytmux_running
        set -e __pytmux_at_prompt
    end

    function __pytmux_prompt --on-event fish_prompt
        __pytmux_report_cwd
        if test "$__pytmux_mark" = 1; and not set -q __pytmux_at_prompt
            __pytmux_osc "133;A"
        end
        set -g __pytmux_at_prompt 1
    end

    function __pytmux_preexec --on-event fish_preexec
        # 실행 시작(C)보다 먼저 보내 블록이 이름부터 갖게 한다.
        __pytmux_report_cmd "$argv[1]"
        if test "$__pytmux_mark" = 1
            __pytmux_osc "133;C"
        end
        set -g __pytmux_running 1
    end
end
