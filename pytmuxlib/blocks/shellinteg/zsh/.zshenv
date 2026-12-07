# pytmux 셸 통합 shim (zsh) — ZDOTDIR 를 잠깐 우리 쪽으로 돌려 놓고 곧바로 원래대로 되돌린다.
# 사용자의 ~/.zshenv · .zprofile · .zshrc · .zlogin 은 전부 **원래 자리에서 그대로** 읽힌다
# (zsh 는 ZDOTDIR 를 파일마다 새로 해석하므로, 여기서 되돌리면 나머지는 자연히 원본이다).
# 통합 스크립트는 사용자의 rc 가 **다 돈 뒤** 첫 프롬프트 직전에 올린다.
if [[ -n "${PYTMUX_ORIG_ZDOTDIR+x}" ]]; then
    ZDOTDIR="$PYTMUX_ORIG_ZDOTDIR"
else
    unset ZDOTDIR
fi
__pytmux_integ_sh="$PYTMUX_SHELL_INTEGRATION_SH"
unset PYTMUX_ORIG_ZDOTDIR PYTMUX_SHELL_INTEGRATION_SH

[[ -r "${ZDOTDIR:-$HOME}/.zshenv" ]] && source "${ZDOTDIR:-$HOME}/.zshenv"

if [[ -o interactive && -r "$__pytmux_integ_sh" ]]; then
    __pytmux_boot() {
        precmd_functions=(${precmd_functions:#__pytmux_boot})
        unfunction __pytmux_boot 2>/dev/null
        # 사용자가 이미 OSC 133 통합(iTerm2·Ghostty·kitty·VSCode·WezTerm 류)을 걸어 뒀으면 겹치지 않는다.
        local f
        for f in $precmd_functions $preexec_functions; do
            [[ "$f" == (*iterm2*|*ghostty*|*_ksi_*|*__vsc*|*wezterm*|*osc133*|*OSC133*) ]] && {
                unset __pytmux_integ_sh; return 0; }
        done
        source "$__pytmux_integ_sh"
        unset __pytmux_integ_sh
        # 이 첫 프롬프트는 이미 precmd 순회 중이라 새 훅이 안 돈다 — 직접 한 번 부른다.
        (( $+functions[__pytmux_precmd] )) && __pytmux_precmd
        return 0
    }
    precmd_functions=(__pytmux_boot $precmd_functions)
else
    unset __pytmux_integ_sh
fi
