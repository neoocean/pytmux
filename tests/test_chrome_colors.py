"""패널 셀의 표준 ANSI 표가 그대로다 (pytmux-205 · pytmux-542 의 대조군).

종전에는 위젯 의미색 표 `pytmuxlib.chromecolor`(토큰 판의 5h%·1w%·경고 글자 색)가 판 바탕에서
읽히는지와 GUI `theme.rs` 크롬 색과 같은지를 함께 쟀다. 정본 토큰 판은 pytmux-884(토큰 은퇴 B5)에서,
그 표와 맞댐 시험은 pytmux-885(B6)에서 걷었다 — 정본에 그 표를 쓰는 위젯이 없었다. GUI 의 크롬
의미색(`theme::{OK,WARN,ERROR,TURN}`)은 GUI 의 것이다. 남는 것은 토큰과 무관한 대조군 하나다:
패널 앱이 낸 `ESC[31m` 은 여전히 표준 `#800000` 이다.
"""
import harness  # noqa: F401  (러너 위생 · 경로 설정)


def test_panel_cells_keep_the_standard_ansi_table():
    """대조군 — 패널 앱이 낸 `ESC[31m` 은 여전히 표준 `#800000` 이다(pytmux-205 회귀 0)."""
    from pytmuxlib.clientutil import ANSI_PALETTE_THEME
    assert tuple(ANSI_PALETTE_THEME.ansi_colors[1]) == (0x80, 0, 0)
