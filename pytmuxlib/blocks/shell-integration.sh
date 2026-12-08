# pytmux 셸 통합 — 명령 경계를 서버에 알린다.
#
# 이걸 쓰면 pytmux 가 "어디부터 어디까지가 한 명령인가"를 알게 되고, 블록 단위 표현
# (접기·복사·종료코드 표시)이 가능해진다. **안 깔아도 아무것도 깨지지 않는다** —
# 블록이 안 생길 뿐 화면은 종전 그대로다.
#
# 설치(bash/zsh):
#
#     echo '[ -n "$PYTMUX" ] && source ~/.pytmux/shell-integration.sh' >> ~/.zshrc
#
# 쓰는 것은 OSC 133 시맨틱 프롬프트다. iTerm2 가 만들고 kitty·WezTerm·VSCode 가 따르는
# 사실상 표준이라, 다른 터미널에서 같은 rc 를 써도 문제가 없다(그쪽도 이해한다).
#
#     OSC 133 ; A        프롬프트 시작
#     OSC 133 ; B        명령 입력 시작
#     OSC 133 ; C        명령 실행 시작(출력 시작)
#     OSC 133 ; D ; <종료코드>   명령 끝
#     OSC 7  ; file://호스트/경로  현재 디렉토리
#
# 명령 텍스트("무슨 명령을 쳤나")는 133 에 자리가 없어 VSCode 셸 통합과 같은
#
#     OSC 633 ; E ; <명령줄>
#
# 를 쓴다. 명령줄 안의 `;`·백슬래시·제어문자는 `\xHH` 로 escape 한다 — 안 하면 명령에
# 들어간 `;` 하나가 필드 경계로 읽혀 뒤가 잘린다(`git log; ls` 가 `git log` 로 보인다).
#
# 이 파일은 bash 와 zsh 를 함께 다룬다. fish 는 문법이 달라 별도 파일이 필요하다.

# 이미 다른 터미널의 통합이 걸려 있으면 겹치지 않게 빠진다 — 두 벌이 걸리면 블록이
# 두 번씩 생긴다.
if [ -n "${__pytmux_shell_integration:-}" ]; then
	return 0 2>/dev/null || true
fi
__pytmux_shell_integration=1

__pytmux_osc() { printf '\033]%s\033\\' "$1"; }

# cwd 를 URL 로. 공백·한글 경로도 그대로 다룰 수 있게 file:// 형식을 쓴다.
#
# ⛔ **제어문자는 퍼센트 인코딩한다**(검수 2026-08-05). 머리말은 "제어문자는 escape
# 한다"고 적어 뒀는데 그 규율이 명령줄(`__pytmux_report_cmd`)에만 있었다 — BEL·ESC 가
# 든 디렉터리 이름은 POSIX 에서 만들 수 있고(압축 파일 하나면 된다), 그 이름으로 `cd`
# 하면 OSC 7 이 거기서 끊겨 ⑴ cwd 가 잘리고 ⑵ 남은 바이트가 화면 스트림으로 샌다
# (실측: `/tmp/loot\x07;echo PWNED` → 파서가 본 cwd 는 `/tmp/loot`, 화면에 `;echo PWNED`).
# 잘린 cwd 는 그대로 §10-21ⓧ2 의 **상대경로 해석 기준**이 되므로 조용한 오답도 된다.
#
# `\xHH`(명령줄 규약) 가 아니라 **퍼센트**인 이유: 이 필드는 URL 이고 서버가
# `_parse_file_url` 에서 `unquote` 한다 — `%07` 은 BEL 로 되돌아와 `_sanitize_path` 가
# 공백으로 접는다. `\x07` 이면 백슬래시가 경로에 그대로 남는다(cwd 는 `_unescape` 를
# 안 탄다).
#
# Windows 의 MSYS·Cygwin bash(Git Bash)는 `$PWD` 가 `/d/a/b` 다 — 그대로 보내면 서버가 그것을
# Windows cwd 로 쓰고(새 패널 시작 경로 · Claude 프로젝트 폴더) **없는 경로**가 된다(pytmux-791).
# 그래서 드라이브 꼴 `/x/…` 는 셸 안에서 `X:/…` 로 바꾼다(포크 없이 — MSYS 의 fork 는 비싸고
# 이 함수는 프롬프트마다 돈다). 그 밖의 MSYS 경로(`/usr/bin`·`/tmp`)만 `cygpath -m` 에게 묻는다.
# 서버는 `file://host/D:/a` 의 앞 `/` 를 뗀다(`_parse_file_url`).
__pytmux_win_cwd() {
	__pytmux_cwd_out=$PWD
	case "$PWD" in
	/[a-zA-Z]|/[a-zA-Z]/*)
		local d=${PWD:1:1} lo=abcdefghijklmnopqrstuvwxyz up=ABCDEFGHIJKLMNOPQRSTUVWXYZ
		local head=${lo%%"$d"*}
		[ "${#head}" -lt 26 ] && d=${up:${#head}:1}
		local rest=${PWD:2}
		__pytmux_cwd_out="/${d}:${rest:-/}"
		;;
	*)
		local w
		w=$(cygpath -m "$PWD" 2>/dev/null) && [ -n "$w" ] && __pytmux_cwd_out="/$w"
		;;
	esac
}
__pytmux_report_cwd() {
	local p="$PWD"
	case "${OSTYPE:-}" in
	msys*|cygwin*) __pytmux_win_cwd; p=$__pytmux_cwd_out ;;
	esac
	local s="${HOSTNAME:-localhost}${p}"
	s=${s//"$__pytmux_esc"/%1B}
	s=${s//"$__pytmux_bel"/%07}
	s=${s//"$__pytmux_cr"/%0D}
	s=${s//"$__pytmux_nl"/%0A}
	__pytmux_osc "7;file://$s"
}

# 명령줄을 OSC 필드로 안전하게 만든다. 패턴을 따옴표로 감싸 **글자 그대로** 치환한다
# (bash·zsh 공통 — 안 감싸면 백슬래시가 패턴 escape 로 먹힌다).
__pytmux_report_cmd() {
	local s=$1
	local bs='\'
	s=${s//"$bs"/"${bs}${bs}"}       # 백슬래시 먼저 — 아래 치환이 만든 것과 안 섞이게
	s=${s//";"/"${bs}x3b"}
	s=${s//"$__pytmux_nl"/"${bs}x0a"}
	s=${s//"$__pytmux_cr"/"${bs}x0d"}
	s=${s//"$__pytmux_esc"/"${bs}x1b"}
	# BEL 도 **OSC 종결자**다(파서는 BEL / C1 ST / ESC \ 셋을 받는다). 안 바꾸면
	# 명령줄에 든 BEL 하나가 문자열을 여기서 끊어 ① 블록의 명령이 잘리고 ② 남은
	# 글자가 화면에 그대로 쏟아진다(검수 2026-07-30 — 머리말이 "제어문자는 escape
	# 한다"고 적어 둔 계약을 코드가 안 지키고 있었다). ESC 는 이미 위에서 바꾸므로
	# escape 주입은 애초에 불가.
	s=${s//"$__pytmux_bel"/"${bs}x07"}
	# 서버도 자르지만(MAX_CMD_LEN) 긴 붙여넣기를 파이프에 흘리지 않는다.
	__pytmux_osc "633;E;${s:0:1024}"
}
__pytmux_nl='
'
__pytmux_cr=$(printf '\r')
__pytmux_esc=$(printf '\033')
__pytmux_bel=$(printf '\007')

if [ -n "${ZSH_VERSION:-}" ]; then
	# ── zsh ────────────────────────────────────────────────────────────────
	# precmd = 프롬프트 직전, preexec = 명령 실행 직전. zsh 가 정확한 훅을 주므로
	# bash 처럼 DEBUG 트랩을 흉내 낼 필요가 없다.
	__pytmux_precmd() {
		local exit_code=$?
		# 첫 프롬프트에는 끝낼 명령이 없다.
		if [ -n "${__pytmux_running:-}" ]; then
			__pytmux_osc "133;D;${exit_code}"
			unset __pytmux_running
		fi
		__pytmux_report_cwd
		__pytmux_osc "133;A"
	}
	__pytmux_preexec() {
		# zsh 는 preexec 에 **사용자가 친 줄 그대로**를 준다($1) — 화면에서 긁을
		# 필요가 없다. 실행 시작(C)보다 먼저 보내 블록이 이름부터 갖게 한다.
		__pytmux_report_cmd "$1"
		__pytmux_osc "133;C"
		__pytmux_running=1
	}
	autoload -Uz add-zsh-hook 2>/dev/null && {
		add-zsh-hook precmd __pytmux_precmd
		add-zsh-hook preexec __pytmux_preexec
	}
elif [ -n "${BASH_VERSION:-}" ]; then
	# ── bash ───────────────────────────────────────────────────────────────
	# bash 에는 preexec 이 없어 DEBUG 트랩으로 흉내 낸다(bash-preexec 식 가드 · pytmux-834).
	#
	# ⛔ DEBUG 트랩은 **PROMPT_COMMAND 의 명령에도** 걸린다. 종전에는 「프롬프트 뒤 첫 명령」
	# 플래그 하나만 봐서, 트랩이 안 걸리는 줄(서브셸 `(exit 3)` 같은 복합 명령)이나 빈 Enter
	# 뒤에 오는 PROMPT_COMMAND 의 `__pytmux_prompt` 를 사용자의 명령으로 찍었다 — 그래서
	# `(exit 3)` 블록의 명령이 `__pytmux_prompt` 가 되고, 빈 Enter 마다 직전 exit 값을 실은
	# 유령 블록이 생겼다(Git Bash 실측). 그래서 셋을 지킨다.
	#   ⑴ 트랩은 PROMPT_COMMAND 의 원소(우리 것 · 사용자 것)를 명령으로 안 본다.
	#   ⑵ 프롬프트는 「한 줄이 실제로 돌았나」를 **명령 번호**(`\#`)로 잰다 — 빈 Enter 는
	#      번호를 안 올리므로 블록이 없다.
	#   ⑶ 번호는 올랐는데 트랩이 못 본 줄(서브셸 등)은 프롬프트에서 사후로 한 블록을 세운다.
	#      명령 글은 히스토리 마지막 줄이고, 그 줄이 히스토리에 안 들었으면(ignorespace ·
	#      `set +o history`) 엉뚱한 글을 대는 대신 비워 둔다.
	__pytmux_cmdno() {
		# `\#` = 이 셸의 명령 번호. `${x@P}` 는 bash 4.4+ 라 그 밑에서는 HISTCMD 로 갈음한다.
		if [ -n "${__pytmux_has_atp:-}" ]; then
			local f='\#'
			__pytmux_cmdno_out=${f@P}
		else
			__pytmux_cmdno_out=${HISTCMD:-}
		fi
	}
	if [ "${BASH_VERSINFO[0]:-0}" -gt 4 ] || { [ "${BASH_VERSINFO[0]:-0}" -eq 4 ] && [ "${BASH_VERSINFO[1]:-0}" -ge 4 ]; }; then
		__pytmux_has_atp=1
	fi
	__pytmux_prompt() {
		local exit_code=$?
		unset __pytmux_at_prompt
		__pytmux_cmdno
		local no=$__pytmux_cmdno_out hc=${HISTCMD:-}
		if [ -n "${__pytmux_running:-}" ]; then
			__pytmux_osc "133;D;${exit_code}"
			unset __pytmux_running
		elif [ -n "${__pytmux_last_no:-}" ] && [ "$no" != "$__pytmux_last_no" ]; then
			# ⑶ 트랩이 못 본 줄 — 사후에 E→C→D 를 한 번에 낸다.
			local line=
			if [ -n "$hc" ] && [ "$hc" != "${__pytmux_last_hc:-}" ]; then
				line=$(HISTTIMEFORMAT= builtin history 1)
				line=${line#"${line%%[![:space:]]*}"}   # 앞 공백
				line=${line#"${line%%[![:digit:]]*}"}   # 히스토리 번호
				line=${line#"${line%%[![:space:]]*}"}   # 번호 뒤 공백
			fi
			__pytmux_report_cmd "$line"
			__pytmux_osc "133;C"
			__pytmux_osc "133;D;${exit_code}"
		elif [ -n "${__pytmux_last_no:-}" ]; then
			# ⑵ 빈 Enter — 아무것도 안 돌았다. 프롬프트(A)를 다시 내면 서버는 지금 열린
			# 프롬프트 블록을 빈 블록으로 닫고 새로 연다(블록이 는다). 그래서 아무것도 안 낸다.
			__pytmux_at_prompt=1
			return 0
		fi
		__pytmux_last_no=$no
		__pytmux_last_hc=$hc
		__pytmux_report_cwd
		__pytmux_osc "133;A"
		__pytmux_at_prompt=1
	}
	# ⑴ 지금 트랩에 걸린 명령이 PROMPT_COMMAND 의 원소인가(문자열 · bash 5.1+ 배열 둘 다).
	__pytmux_in_prompt_command() {
		local pc el
		for pc in "${PROMPT_COMMAND[@]}"; do
			while [ -n "$pc" ]; do
				el=${pc%%;*}
				[ "$el" = "$pc" ] && pc= || pc=${pc#*;}
				el=${el#"${el%%[![:space:]]*}"}
				el=${el%"${el##*[![:space:]]}"}
				[ -n "$el" ] && [ "$el" = "$BASH_COMMAND" ] && return 0
			done
		done
		return 1
	}
	__pytmux_debug() {
		# 프롬프트가 뜬 뒤 첫 명령만 "실행 시작"으로 본다.
		if [ -n "${__pytmux_at_prompt:-}" ]; then
			# 자동완성 함수(COMP_LINE)와 PROMPT_COMMAND 는 사용자의 명령이 아니다.
			[ -n "${COMP_LINE:-}" ] && return
			case "$BASH_COMMAND" in
			__pytmux_prompt|__pytmux_prompt\;*) return ;;
			esac
			__pytmux_in_prompt_command && return
			unset __pytmux_at_prompt
			# bash 에는 preexec 이 없어 명령줄도 DEBUG 트랩의 `$BASH_COMMAND` 로
			# 받는다 — 사용자가 친 줄이 아니라 **실행 직전의 단순명령**이라 별칭·
			# 함수 확장이 반영된 모양일 수 있다(zsh 쪽이 더 정확하다).
			__pytmux_report_cmd "$BASH_COMMAND"
			__pytmux_osc "133;C"
			__pytmux_running=1
		fi
	}
	# 기존 PROMPT_COMMAND 를 지우지 않는다 — 사용자가 쓰던 것이 있을 수 있다.
	case "${PROMPT_COMMAND:-}" in
	*__pytmux_prompt*) ;;
	"") PROMPT_COMMAND="__pytmux_prompt" ;;
	*) PROMPT_COMMAND="__pytmux_prompt;${PROMPT_COMMAND}" ;;
	esac
	trap '__pytmux_debug' DEBUG
fi
