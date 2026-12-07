# pytmux 셸 통합 shim (bash) — `bash --rcfile` 로 읽힌다.
# bash 는 --rcfile 을 주면 ~/.bashrc 를 안 읽으므로 **우리가 대신 읽는다**(종전과 같은 순서:
# 시스템 bashrc → ~/.bashrc). 통합은 그 뒤에 올린다.
__pytmux_integ_sh="$PYTMUX_SHELL_INTEGRATION_SH"
unset PYTMUX_SHELL_INTEGRATION_SH

[ -r /etc/bash.bashrc ] && . /etc/bash.bashrc
[ -r "$HOME/.bashrc" ] && . "$HOME/.bashrc"

# 사용자가 이미 다른 통합을 걸었으면(DEBUG 트랩 · bash-preexec · OSC 133 류) 덮지 않는다.
__pytmux_skip=
[ -n "${__bp_imported:-}" ] && __pytmux_skip=1
case "${PROMPT_COMMAND:-}" in
*133\;*|*iterm2*|*ghostty*|*_ksi_*|*__vsc*|*wezterm*|*osc133*) __pytmux_skip=1 ;;
esac
case "$(trap -p DEBUG 2>/dev/null)" in
?*) __pytmux_skip=1 ;;
esac
if [ -z "$__pytmux_skip" ] && [ -r "$__pytmux_integ_sh" ]; then
    . "$__pytmux_integ_sh"
fi
unset __pytmux_skip __pytmux_integ_sh
