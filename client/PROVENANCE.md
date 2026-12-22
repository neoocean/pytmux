# PROVENANCE — 이 트리의 코드가 어디서 왔는가

> 이 파일은 **라이선스 경계의 기록**이다. 코드를 추가·수정할 때 여기 적힌 규칙을 어기면
> 산출물의 라이선스가 깨진다. 설계 배경은 pytmux 저장소의
> `docs/internal/PYTMUX_CLIENT_WARP_DESIGN_2026-07-26.md` 참조.

## 0. 한 줄 요약

이 워크스페이스는 **MIT** 다. warp(warpdotdev/warp) 저장소에서 **MIT 로 배포되는 두
크레이트만** 가져왔고, 그 크레이트들이 의존하던 **AGPL 크레이트 6개는 전부 자체 구현으로
갈아끼웠다**. AGPL 코드는 이 트리에 한 줄도 없다.

⚠ **이 파일이 재는 것은 «이 트리의 코드가 어디서 왔나»뿐이다.** 배포 이진에 링크되는
**바깥 크레이트**(수백 건)의 저작권 고지는 `THIRD-PARTY-NOTICES.md` 가 쥔다 —
생성물이고 짓는 자리는 `scripts/third_party_notices.py`, 낡았는지는
`scripts/check_licenses.sh` 가 잰다. ⛔ 여기에 그 수를 적지 않는다(움직인다 — 세려면
`python3 scripts/third_party_notices.py --check` 의 마지막 줄을 본다).
종전에는 그 자리가 아예 없어서, MIT·BSD·ISC·Zlib·Apache-2.0 이 요구하는 **이진 재배포
시 고지 재현**을 지키는 파일이 트리에도 `build/` 에도 없었다
(검수 2026-08-09 B-7 · pytmux/pytmux-193).

## 1. 가져온 것 (MIT, warp 저작권 유지)

| 경로 | 출처 | 라이선스 |
|---|---|---|
| `crates/warpui_core/` (87,821줄) | warpdotdev/warp `crates/warpui_core` | MIT (`LICENSE-MIT`) |
| `crates/warpui/` (33,493줄) | warpdotdev/warp `crates/warpui` | MIT (`LICENSE-MIT`) |
| `crates/warpui_core/assets/fonts/Roboto-{Regular,Bold,Italic}.ttf` | 같은 저장소 `app/assets/bundled/fonts/roboto/` | SIL Open Font License 1.1 (`assets/fonts/LICENSE.txt`) |
| `crates/cosmic-text/` (`src/` 25파일 · 8,928줄) | warpdotdev/cosmic-text `15198beba692162201c0ea8b15222cf5643ea068`(pop-os/cosmic-text 0.12.0 의 warp 포크) — 로컬 cargo git 체크아웃에서 복사(2026-12-08 · pytmux-792 S2) | MIT OR Apache-2.0 (`LICENSE-MIT`·`LICENSE-APACHE` · 고지는 MIT 를 골라 `THIRD-PARTY-NOTICES.md` 에) |

**스냅샷 기준점**: Perforce `p4 67415` = upstream commit `c16fd426` (2026-07-25).
저작권 표시는 `LICENSE-MIT` 에 원문 그대로 보존한다.

**cosmic-text 사본**(pytmux-792 S2 · 사용자 결정 2026-12-08): `warpui/Cargo.toml` 의 git 핀은 그대로
두고 워크스페이스 루트 `Cargo.toml` 의 `[patch."https://github.com/warpdotdev/cosmic-text.git"]` 가
이 경로로 갈아 끼운다(멤버가 아니다 — `exclude`). 사본을 걷을 때는 그 블록과 이 디렉터리만 지우면
상류 의존으로 돌아간다. **가져오지 않은 것**: `benches/`·`examples/`·`tests/`·`fonts/`(시험용
글꼴 · OFL)·`screenshots/`·`sample/`·CI 스크립트·`README.md`·`CHANGELOG.md`. 경로 의존은
보통 «우리 크레이트»라 고지에서 빠지므로 `scripts/third_party_notices.py` 의 `VENDORED` 에 이름을
적어 **서드파티로** 싣는다(안 적으면 git 의존일 때 실리던 고지가 조용히 사라진다 · `--check` 가 잰다).

### 가져온 코드에 가한 수정

라이선스 경계와 무관한 **기능 추가**도 여기 적는다. 재임포트(§5-4)할 때 되살려야 하는
것이 Cargo.toml·경로만이라고 읽히면, 다시 가져오는 순간 조용히 사라진다.

| 위치 | 수정 | 이유 |
|---|---|---|
| `crates/warpui_core/src/elements/tui/event_handler.rs` | `on_any_key` 추가(p4 67653) | 터미널 클라는 **모든 키**를 자식에게 줘야 하는데, 정확 일치 바인딩만 있으면 `a` 같은 키가 미처리로 남는다. 그 집합은 바인딩으로 열거할 수 없다 |
| `crates/warpui_core/src/elements/tui/event_handler.rs` | `on_paste` 추가 | 붙여넣기는 키가 아니라 payload 하나다(bracketed paste). 키 콜백으로는 표현도 복원도 못 하고, 무시하면 사용자의 붙여넣기가 통째로 사라진다 |
| `crates/warpui_core/src/elements/tui/event_handler.rs` | `on_scroll`·`on_mouse` 추가 | 휠과 경계선 드래그는 **좌표로 해석하는** 제스처라 위젯 단위인 `TuiHoverable` 로는 안 된다 — 커서 아래 엘리먼트는 우연히 거기 있는 텍스트 줄이다 |
| `crates/warpui_core/src/elements/tui/event_handler.rs` | 키 바인딩을 **등록 시 `Keystroke::parse` 로 파싱**해 두고 수정키까지 비교(종전: 원시 문자열 == `keystroke.key`) | 같은 바인딩 표를 GUI 는 `Keystroke::parse` 로, TUI 는 원시 문자열로 읽고 있었다 — **수정키가 붙은 키에서 둘이 갈린다**(`shift-G` 가 TUI 엔 `G` 로 온다). 실제로 표의 `"G"` 때문에 GUI 가 첫 프레임에 패닉했고, GUI 가 P1 에 멈춰 있어 몇 달간 안 드러났다(2026-07-28). 덤으로 `ctrl-q` 가 `q` 바인딩을 발화시키던 것도 막힌다 — 터미널 클라에서 그건 자식에게 갈 제어문자를 UI 가 삼키는 것이다 |
| `crates/warpui{,_core}/src/` 키 이벤트 경로 | 물리 키와 반복 여부, winit 수식키 누름·뗌·포커스 해제를 GUI에 전달(pytmux-927) | kitty 이벤트 종류를 전송하고 포커스 해제 시 눌린 키를 해제한다 |
| `crates/warpui_core/src/elements/gui/event_handler.rs` | `on_scroll_wheel` 콜백이 **커서 위치**를 받도록(종전: 델타 + 수정키만) | 휠은 "무엇 위에서 굴렸나"가 뜻의 일부인 제스처다 — 이 클라는 커서 아래 패널을 굴린다(분할 화면에서 활성 패널만 굴리면 옆 패널을 보며 휠을 돌리는 사람은 자기 눈앞이 아닌 곳이 흘러가는 것을 본다). `Event::ScrollWheel` 은 처음부터 위치를 싣고 있었고 **콜백만 그것을 버리고 있었다** |
| `crates/warpui_core/src/elements/gui/event_handler.rs` | `on_left_mouse_down`·`on_left_mouse_up`·`on_mouse_dragged` 의 **수정키 판 추가**(`*_with_modifiers`) | Shift+드래그는 이 클라에서 "패널 안 앱에게 넘김"이다(평드래그는 복사라 앱에게 줄 자리가 그것뿐). 이벤트는 처음부터 수정키를 싣고 있었고 콜백만 버렸다. **기존 3인자 빌더는 그대로 뒀다** — 시그니처를 바꿨더니 상류 자체 테스트 25곳이 깨졌고, 재임포트할 때마다 그 자리를 다시 고쳐야 한다 |
| `crates/warpui_core/src/elements/gui/event_handler.rs` | `on_typed_characters` 추가 | 한글·CJK 는 자판 한 번이 글자 하나가 아니다 — 조합 결과는 키가 아니라 문자열(`Event::TypedCharacters`)로 온다. 상류는 IME 이벤트를 이미 그 형태로 정규화하고 있었고 **엘리먼트가 받을 창구만 없었다**. 키 콜백만 있으면 조합 결과가 통째로 사라진다 |
| `crates/warpui_core/src/scene.rs` + `elements/gui/{text,shimmering_text}.rs` | Scene 에 그려진 글자의 **원문 기록** 추가(`Layer.texts` · `Scene::record_text`/`painted_texts`) — 글자를 그리는 엘리먼트가 페인트할 때 원문·bounds·**색**을 같이 남긴다 | Scene 의 글리프는 glyph_id 라 글자로 못 되돌린다 — 그래서 "화면에 무엇이 보이나"를 헤드리스로 잴 길이 없었고, GUI 그리기 배선 누락(G8p 류)은 라이브 스크린샷만 잡았다. 이 기록이 그리기 오라클(클라 g9aa)을 가능하게 한다. 래스터라이저는 이 필드를 안 읽는다(부작용 0). ★ **색을 함께 남기는 것은 2026-08-24 에 더했다**(pytmux-376) — pytmux 의 크롬에는 «색만으로 말하는» 자리가 여럿이라(작업이 끝난 탭·모드 표식·흐린 꼬리줄) 글자만 재는 오라클은 «그려졌지만 엉뚱한 색»과 «제대로 그려졌다»를 못 가른다. `record_text` 는 **우리가 더한 함수**라 상류 호출부가 없고, 부르는 자리는 이 저장소의 둘뿐이다(그래서 §45 의 «시그니처를 바꾸면 상류 테스트가 깨진다» 가 여기엔 없다) |
| `crates/warpui_core/src/core/mod.rs` + `core/app.rs` | `AddWindowOptions::title_bar`(새 열거 `TitleBar{Hidden,Native}`) 추가 — `insert_window_internal` 이 박아 두던 `hide_title_bar: true` 를 그 값에서 읽는다 | 그 하드코딩 때문에 우리 창에 **최소화·최대화·닫기 버튼이 아예 없었다**(사용자 제보 2026-08-02 §10-20ⓐ). 자기 크롬을 다 그리는 앱(warp)의 기본값인데, `WindowOptions::hide_title_bar` 는 **모든 백엔드에 이미 있었고 밖에서 닿을 칸만 없었다**. 우리가 버튼을 그리는 길도 있었지만 **관습이 OS 마다 다르다**(맥은 왼쪽 신호등, Windows 는 오른쪽 셋) — 자리를 한 벌로 박으면 한쪽이 늘 어색하다. 기본값은 `Hidden` 이라 **기존 호출부는 무변경**이다(derive `Default` 가 그것을 고른다) |
| `crates/warpui_core/src/elements/gui/event_handler.rs` | `on_marked_text` 콜백 추가 — `Event::SetMarkedText`/`ClearMarkedText` 를 받는 자리 | 상류는 이 둘을 **이미 보내고 있었는데**(winit `Ime::Preedit`/`Commit` → `handle_ime_event`) `EventHandler` 에 받는 칸이 없어 소비자가 닿을 수 없었다 — `ModifierKeyChanged` 와 **같은 모양의 구멍**이다. 그래서 한글을 치는 동안 `ㅎ`→`하`→`한` 이 **화면 어디에도 없었다**(pytmux-15 ⑵). 확정만 오는 `on_typed_characters` 의 짝이고, 조합이 끝나면 **빈 문자열로 한 번 더** 부른다 — 두 콜백으로 나누면 한쪽만 배선해 조합 잔상이 남는 날이 온다. 기본값 `None` 이라 **기존 호출부는 무변경** |
| `crates/warpui_core/src/elements/gui/hoverable.rs` | `LeftMouseDragged` 에서도 `is_mouse_over_element` 를 갱신 | 종전에는 그 칸을 `MouseMoved` 에서만 고쳐, **버튼을 누른 순간부터 모든 `Hoverable` 의 hover 가 얼어붙었다.** 드롭 대상을 hover 로 알아내는 쪽(탭 드래그)은 그래서 대상을 영영 못 찾는다 — 강조도 재정렬도 안 났고, 뗌은 안 삼켜져 "드롭은 되는데 늘 빈 자리"로 보였다(2026-07-31 실측). hover **핸들러·타이머는 일부러 안 돌린다** — 저것은 "머무름"의 뜻이고 드래그 중 통과는 머무름이 아니다 |
| `crates/warpui_core/src/elements/gui/hoverable.rs` + `scene.rs` + `presenter.rs` | 왼쪽 누름이 **요소 사각형 안**인데 거절되면 그 까닭을 `drop` debug 로그 한 줄로(`Hoverable::log_refused_press`) · 그 까닭을 대는 `Scene::covering_hit`·`EventContext::covering_hit` 추가(2026-12-10 · pytmux-921) | office1 실기에서 탭 칩의 `on_mouse_down` 이 간헐로 안 불렸다(창은 누름을 받았고 `TabPress` 0건). 거절하는 길(층 자르기 밖 · 더 높은 층이 덮음 · 자리 미상)을 상류 판정만이 아는데 그 판정은 참/거짓 하나만 돌려줘, 재발 로그로 못 갈랐다. **동작은 안 바꾼다** — 판정 술어·차례는 `is_covered` 와 같고 시험이 그 같음을 잰다 |
| `crates/cosmic-text/src/{attrs,shape,shape_plan_cache}.rs` | **OpenType feature 배관**(2026-12-08 · pytmux-792 S2): `FontFeature { tag: [u8; 4], value: u32 }` 추가 · `Attrs.font_features: &[FontFeature]`(+ 빌더 `font_features`, `compatible` 이 그것도 비교 — 다른 설정의 글자가 한 셰이프 런으로 안 섞인다) · `AttrsOwned` 에 `Vec` 로 · `ShapePlanKey` 에 feature 목록을 넣고 `rustybuzz::ShapePlan::new(.., &features)` 로 plan 을 짓는다(종전 `&[]`) · `shape_fallback` 이 그 런의 span 의 feature 를 넘긴다 | 상류는 셰이퍼 기본 feature(HarfBuzz = `calt`·`liga`·`clig`·`kern` 켜짐)만 썼다 — 사용자가 리가처를 끄거나 스타일 세트(`ss01`·`zero`·`cv05`)를 고를 길이 없었다(설정 `font-features`). plan 캐시 키에 넣지 않으면 **처음 지은 plan 이 다른 설정에 재사용된다**(번갈아 셰이핑하는 시험이 그것을 잰다 · `warpui/src/windowing/winit/text_layout_tests.rs`). `shape-run-cache` 기능의 키는 `AttrsOwned` 라 따로 고칠 것이 없다 |
| `crates/cosmic-text/Cargo.toml` | `[[bench]]`·`[dev-dependencies]`·`[profile.test]`·`[workspace]` 제거 · `[lints.rust] mismatched_lifetime_syntaxes = "allow"` 추가 | 앞의 넷은 안 가져온 디렉터리(benches·examples·tests)를 가리킨다. 린트 하나는 git 의존일 때 cargo 가 `--cap-lints` 로 숨기던 상류 경고 5건이 경로 의존이 되며 드러난 것 — 상류 소스를 안 고치려고 그 종류만 끈다 |
| `crates/warpui_core/src/{text_layout.rs,elements/gui/text.rs}` + `crates/warpui/src/windowing/winit/fonts.rs` | **feature 묶음**(2026-12-08 · pytmux-792 S2): `StyleAndFont.font_features: FeatureSetId`(기본 `NONE` · `StyleAndFont::new` 가 채워 호출부 85곳 무변경) + 빌더 `with_font_features` · `FontFeatureSetting` · 전역 등록부 `intern_font_features`/`font_features_of`(같은 목록 = 같은 id · 다른 설정마다 한 줄씩만 는다) · `Text::with_font_features`(모든 스타일 런에 싣는다) · winit `build_attrs_list` 가 그 목록을 `Attrs.font_features` 로 넘긴다 | `StyleAndFont` 는 `Copy` 이고 **텍스트 레이아웃 캐시의 키**라 목록 대신 작은 id 를 싣는다 — 같은 글자라도 설정이 다르면 캐시를 따로 쓴다. macOS(CoreText `text_layout.rs`)는 다음 줄(S3)이 읽는다 |
| `crates/warpui/src/platform/mac/text_layout.rs` | **CoreText 의 feature 묶음**(2026-12-08 · pytmux-792 S3): `with_font_features` 추가 — 런의 `StyleAndFont.font_features` 가 `NONE` 이 아니면 그 런 글꼴의 **사본**을 `CTFontCreateCopyWithAttributes(font, 0.0, NULL, 서술자)` 로 짓는다. 서술자는 `kCTFontFeatureSettingsAttribute` = `[{kCTFontOpenTypeFeatureTag: "calt", kCTFontOpenTypeFeatureValue: 0}, …]`. `create_attributed_string` 이 `native_font` 를 고른 바로 뒤 한 줄로 갈아 끼운다(속성 `kCTFontAttributeName` 은 그 사본). 상류에 없는 FFI 셋(`CTFontCreateCopyWithAttributes` — `core-text` 크레이트가 비공개로 둔다 · 두 OpenType 키 — 크레이트가 선언 안 함, macOS 10.10+)을 그 파일의 `extern` 절에 선언 | winit 판(위 줄)과 **같은 어휘**(OpenType 태그)로 맥도 `font-features`·`disable-ligatures` 를 듣게. AAT 식별자(`kCTFontFeatureTypeIdentifierKey`)가 아니라 OpenType 키를 쓴 것은 HarfBuzz 판과 한 표를 쓰기 위해서다(AAT 글꼴은 CoreText 가 옮긴다). `NONE` 은 캐시된 글꼴을 그대로 돌려줘 상류 동작 그대로(회귀 0). 이 상자(Windows)에서 컴파일되지 않는다 — 첫 컴파일은 CI `rust.yml`(macos-latest), 원문 배선은 어느 OS 에서나 `gui/src/session_view_tests.rs` 의 `the_mac_core_text_path_puts_font_features_on_the_run_font` 가 잰다 |
| `crates/warpui/Cargo.toml` | `asset_cache` dev-의존 제거 | AGPL. 쓰던 곳은 아래 삭제한 예제 하나뿐 |
| `crates/warpui/Cargo.toml` | `virtual-fs` dev-의존 제거 | AGPL. Linux 전용 테스트 파일 하나에서만 사용 |
| `crates/warpui/src/windowing/winit/linux/cursor_theme_tests.rs` | `virtual-fs` harness 를 **표준 라이브러리 샌드박스로 재작성**(2026-08-01) | 위 줄이 의존만 지우고 **이 파일을 남겨 뒀다.** Linux 전용이라 macOS·Windows 에서는 컴파일조차 안 돼 몇 달간 안 드러났고, CI 가 Linux 를 처음 돌린 날 `E0432`+`E0282` 15건으로 터졌다. `Cargo.toml` 주석이 "Linux 를 대상 OS 로 고르면 tempfile 로 다시 쓴다"고 적어 둔 바로 그 시점이다(이제 `pytmux-gui-linux-x64` 를 CI 가 굽는다). **의존은 안 늘렸다** — 필요한 것이 디렉토리 몇 개와 파일 둘뿐이라 `std::fs` 로 충분하다. 대체한 harness 자체를 재는 오라클을 하나 더 붙였다(`sandbox_isolates_and_cleans_up`) — 샌드박스가 아무것도 안 만들면 `determine_cursor_theme()` 이 `None` 을 돌려 **일곱이 전부 초록**일 수 있다 |
| `crates/warpui/Cargo.toml`, `crates/warpui_core/Cargo.toml` | `settings_value` feature + 선택적 의존 제거 | AGPL. 쓰는 코드가 전부 `#[cfg(feature)]` 뒤라 기능이 없으면 컴파일되지 않음 |
| `crates/warpui_core/src/fonts.rs` | `Cache::generation()`으로 글꼴 추가·시스템 목록 처리 세대를 공개한다(pytmux-986). | 다른 창에서 추가한 폴백까지 GUI의 행 배치 캐시에 반영한다. |
| `crates/warpui_core/src/image_cache.rs` | 폰트 `include_bytes!` 경로를 `../assets/fonts/` 로 | 원래 `app/assets/` 를 가리켰는데 `app/` 은 AGPL 이라 삭제 |
| `crates/warpui/src/fonts/text_layout_tests.rs` | 폰트 읽기 경로를 `../warpui_core/assets/fonts/` 로 | 같은 이유. 이쪽은 **런타임 파일 읽기**라 `cargo check` 에 안 걸리고 테스트를 돌려야 드러났다(P1 에서 발견) |
| `crates/warpui/examples/image/` | 삭제 | `asset_cache::url_source`(원격 이미지 HTTP 캐시) 필요 |
| `crates/warpui/examples/formatted-text/` | 삭제 | `markdown_parser::parse_markdown`(실제 파서) 필요 |
| `crates/warpui/examples/animated_images/` + `examples/assets/rustyrain.gif`(17.3MB)·`numbers-750ms.gif` | 삭제 | 트리 통합(2026-08-01) 때 **저장소 크기**로 뺐다. 라이선스 문제가 아니라 무게다: 상류 데모 자산인데 출처·라이선스가 §1 표에 안 적혀 있고(폰트 OFL 만 있다) 공개 미러에 올릴 근거가 없었다. 게다가 **예제 전부가 `#[folder = "examples/assets"]` 로 assets 를 통째로 embed** 하므로 이 gif 하나가 모든 예제 이진을 17MB 씩 불렸다. 유일한 소비자가 `animated_images` 예제라 예제도 같이 지웠다 — 자산만 지우면 예제가 런타임에 조용히 깨진다 |
| `crates/warpui/src/windowing/winit/fonts/linux.rs` | `FontconfigLoader::get_family` 가 실패하면 **fontconfig 의 내장 제네릭 별칭 다섯**(`monospace`·`sans-serif`·`serif`·`fantasy`·`cursive`)일 때만 `Pattern::font_match`(`FcDefaultSubstitute`+`FcConfigSubstitute`+`FcFontMatch`)로 다시 풀어 재시도(새 사설 메서드 `resolve_generic_alias` + 시험 하나, p4 77198) | pytmux-484 ⓐ 재발(2026-09-14 Docker Ubuntu 24.04 aarch64 실측): `query_fonts`/`list_fonts` 는 `FcFontList` 를 **문자 그대로**의 `FC_FAMILY` 로 건다 — 어느 폰트도 자기 `FC_FAMILY` 에 `"monospace"` 그 문자열을 갖고 있지 않다(그건 config 의 `<alias>` 규칙이 `FcConfigSubstitute` 를 거쳐야만 실 글꼴로 풀리는 값이다). 그래서 `mono_font::CANDIDATES` 끝의 `"monospace"` 항목(CL 75335 · pytmux-484 최초 고침)은 **그 별칭이 가리키는 폰트가 실제로 있는 상자에서도 늘 빈 결과**였고, 이름 일곱이 전부 없는 상자는 여전히 시작 즉시 패닉했다 — CL 75335 는 이 별칭 해소 자체를 macOS 에서 재지 못해(로더 인형만 썼다) 놓친 자리다. 아무 이름에나 치환을 걸면 없는 글꼴도 fontconfig 의 기본값으로 "성공"해 `CANDIDATES` 의 우선순위(그 OS 가 실제로 쓰는 글꼴이 앞)가 무너지므로, 제네릭 다섯일 때만 켠다 |
| `crates/warpui/src/windowing/winit/{window.rs,event_loop/mod.rs,windows/window_ext.rs,drag_latch.rs(새 파일),mod.rs}` | ① 가장자리 리사이즈 띠를 **전체 화면·크기 조절 테두리(`WS_THICKFRAME`) 없는 창**에서도 끈다(상류는 최대화만 막았다) ② `try_drag_resize` 가 낡은 `active_drag_resize_direction` 대신 **누른 자리에서 방향을 다시 잰다**(인자로 커서 자리를 받는다) · 터치 판정을 그 호출 앞으로 ③ Windows 창을 서브클래싱(`SetWindowSubclass`)해 winit 이 붙여 보낸 `WM_NCLBUTTONDOWN` 을 감싸고, OS 가 이동·크기 조절 모달 루프를 **안 열었으면**(`WM_ENTERSIZEMOVE` 없음) winit 에 `WM_EXITSIZEMOVE` 를 건네 끌기 걸쇠를 내린다(판정은 순수 모듈 `drag_latch.rs` · 진단 스위치 `PYTMUX_GUI_DRAG_LATCH_OBSERVE_ONLY=1`) ④ 띠 위에서는 비동기로 오는 `SetCursorShape` 가 리사이즈 커서를 덮지 않는다 | pytmux-155/365 · 검수 pytmux-34 #1·#5. 우리가 쓰는 winit 포크(`warpdotdev/winit@a4e0ecb`)는 `drag_window`/`drag_resize_window` 를 `dragging` 걸쇠 하나로 거르는데, 그것을 푸는 곳이 `WM_EXITSIZEMOVE` 뿐이라 OS 가 루프를 한 번 거절하면 **그 프로세스의 끌기·리사이즈가 영영 말없이 no-op** 이 된다(실측 2026-10-15: 합성 누름으로 루프를 거절시키자 이후 끌기 요청 셋이 전부 `Ok` 를 내고도 OS 에 안 닿았다). 포크는 cargo git 의존이라 사본이 없어 **우리 쪽에서 감싸 풀었다** — 재임포트 때 상류가 걸쇠를 고쳤으면 ③을 걷어도 된다 |
| `crates/warpui/src/windowing/winit/{window.rs,windows/mod.rs}` | Windows 전용 `Window::raw_hwnd`(`pub(super)`) + `windows::native_hwnd(&dyn platform::Window) -> Option<isize>` 추가 — 앱이 쥔 플랫폼 창에서 네이티브 HWND 를 꺼낸다(내림 변환은 `as_any`) | pytmux-690. GUI 가 끌 때 창 배치(`GetWindowPlacement` — 보통 상태 사각형 + 최대화)를 적고 켤 때 되돌린다(`gui/src/window_place.rs`). 상류의 `window_bounds` 는 리사이즈 때 논리 **클라이언트** 원점, 이동·초기 배치 때 **외곽** 원점을 써서 그대로 왕복하면 자리가 밀리고, 최대화한 채 끄면 되돌릴 크기를 잃는다 |
| `crates/warpui_core/src/elements/gui/event_handler.rs` | `on_keydown_with_chars` 추가 — 키 콜백이 **그 키가 낸 글자**(`Event::KeyDown::chars`)를 함께 받는다. 내부 저장은 4인자로 바꾸고 기존 `on_keydown` 은 글자를 버리는 판으로 감싼다(호출부 무변경) | 검수 pytmux-34 #4. Windows 는 AltGr 를 `Ctrl+Alt` 로 보고해서, 독일어 배열의 `AltGr+Q`(`@`)가 키 이름만으로는 진짜 조합키와 안 갈렸다 — 이벤트는 그 글자를 처음부터 싣고 있었고 콜백만 버리고 있었다(`on_scroll_wheel` 위치와 같은 모양) |
| `crates/warpui_core/src/event.rs` + `integration/{action_log,step}.rs` + `elements/gui/{event_handler,dismiss}.rs` + `crates/warpui/src/platform/mac/{event.rs,objc/host_view.m,objc/window.m}` + `crates/warpui/src/windowing/winit/event_loop/{mod.rs,mouse_events.rs(새 파일),mouse_events_tests.rs(새 파일)}` + `crates/warpui/src/platform/mac/event_tests.rs`(새 파일) | **가운데·오른쪽 버튼의 뗌·끌기**(2026-11-13 · pytmux-631): `Event::MiddleMouseUp`·`MiddleMouseDragged`·`RightMouseUp`·`RightMouseDragged{position,modifiers}` 추가(+ `on_right_mouse_up`·`on_right_mouse_dragged`) · 버튼 변환을 **순수 함수**로 뗐다(winit `mouse_events::{pressed,released,moved}` · 맥 `event::button_up_or_drag`) — 창 없이 단위 시험이 잰다 · `MiddleMouseDown` 에 `ctrl` 칸 · `EventHandler` 에 `on_middle_mouse_down_with_modifiers`·`on_middle_mouse_up`·`on_middle_mouse_dragged`(기존 `on_middle_mouse_down` 은 수정키를 버리는 판으로 감싼다 · 호출부 무변경). 맥은 `otherMouseUp:`/`otherMouseDragged:`·`rightMouseUp:`/`rightMouseDragged:`(버튼 번호 1·2 만) + `sendEvent:` 가 왼쪽(CLD-2581 우회)과 같이 콘텐츠 뷰로 직접 보낸다. winit 은 `Released Middle/Right` → Up · 그 버튼을 쥔 `CursorMoved` → Dragged | 상류는 가운데 버튼의 **누름만** 옮겼다. 그래서 터미널 클라는 가운데 클릭을 누름 자리의 press+release 로 근사했고, 정본(파이썬)이 하는 것 — 마우스를 켠 앱에 뗌 자리의 release · 1002 앱엔 버튼 2 drag · 경계 리사이즈·머리줄 옮기기 · Ctrl+가운데는 삼킴 · 평소 모드 밖 오른쪽 끌기 = 경계 리사이즈 — 을 못 했다(마우스 적합성 자의 KNOWN `A_b2_`·`D_b2_`). 다른 «기타» 버튼(뒤·앞)의 뗌·끌기는 소비자가 없어 그대로 버린다 |
| `crates/warpui_core/src/image_cache.rs` | `StaticImage::from_rgba(image::RgbaImage)` 추가(2026-12-08 · pytmux-793 S2) | 패널 안 앱이 kitty 그래픽으로 보낸 그림을 서버가 소켓으로 나르고 GUI 가 `Scene::draw_image` 로 그린다. 그 함수는 `Arc<StaticImage>` 만 받는데 `img` 칸이 사설이라 **자산 캐시를 안 거치는 그림은 지을 문이 없었다**(상류는 그림을 전부 경로·URL 자산으로만 받는다). 생성자 하나라 기존 호출부는 무변경이다 |
| `crates/warpui_core/src/{core/app.rs,platform/mod.rs,platform/test/delegate.rs}` + `crates/warpui/src/{windowing/winit/delegate.rs,windowing/winit/delegate/global_hotkey.rs,platform/mac/delegate.rs,platform/headless/delegate.rs}` | **전역 핫키 등록 실패를 돌려준다**(2026-12-08 · pytmux-790 S1): `PlatformDelegate::register_global_shortcut` 과 `AppContext::register_global_shortcut` 이 `anyhow::Result<()>` 를 돌려주고, 실패면 `AppContext` 의 단축키 표에서도 뺀다. winit 판 `GlobalHotKeyHandler::register` 는 OS 등록의 `Result` 를 **버리고 표에 넣던 것**을 그만두고 오류를 올린다(몸은 시험 가능한 `register_on` 으로 뗐다 · Windows 시험 하나 — 같은 조합을 두 관리자가 쥐면 둘째가 거절되고 표에 안 든다). Wayland 는 조용한 `return` 대신 오류, headless 는 «미지원» 오류. 맥(Carbon `objc/app.m` `registerGlobalHotkey`)은 **아직 삼킨다** — Rust 쪽은 늘 `Ok` 를 돌려주고 그렇게 적어 뒀다(이 상자에 맥이 없어 못 잰다) | 다른 앱이 이미 쥔 조합(Windows `AlreadyRegistered`)이면 **아무 일도 안 일어나고 아무도 몰랐다** — 퀵 터미널(`gui/src/quick_window.rs`)은 그 조합을 사용자가 고르므로 «핫키가 안 먹는다» 가 원인 없이 남는다. 상류에 그 `Result` 를 받는 호출부가 없어(우리 것이 처음) 시그니처를 바꿔도 깨지는 상류 호출부가 없다 |
| `crates/warpui/src/windowing/winit/window.rs` | **`Pin` 창을 Windows 작업 표시줄에서 뺀다**(2026-12-08 · pytmux-790 S3): 창을 만드는 `#[cfg(windows)]` 절에서 `window_options.style == WindowStyle::Pin` 이면 `window_attributes.with_skip_taskbar(true)`(winit `WindowAttributesExtWindows` — 포크 winit 에 이미 있다). 다른 스타일·다른 OS 는 그대로다(X11 은 아직 작업 표시줄에 나온다) | `Pin` 은 우리에게 퀵 터미널(`gui/src/quick_window.rs`) 창 하나뿐이다. 맥의 `Pin` 은 `NSPanel` 이라 이미 Dock 창 목록에 안 나오는데 Windows 는 작업 표시줄에 단추가 남아, 핫키로 숨긴 드롭다운이 «창 하나 더» 로 보였다. 창 선택지에 칸을 더하는 것보다 스타일에 묶는 편이 상류 표면을 안 넓힌다. 자는 `quick_window::tests::the_upstream_keeps_pinned_windows_off_the_taskbar`(원문 오라클 — 작업 표시줄을 재는 하네스가 없다) |
| `crates/warpui/src/platform/mac/objc/window.m` | **«앞 앱이 우리인가» 를 번들 id 가 아니라 프로세스 id 로 묻는다**(2026-12-08 · pytmux-790 · 맥 실기 확인): `pytmux_is_current_app()`(정적 함수 하나)를 더하고 `PreviousStateHelper storePreviousState` 와 `hide_window` 의 `[… bundleIdentifier isEqualToString:[[NSBundle mainBundle] bundleIdentifier]]` 두 자리를 그것으로 바꿨다 · `frontmostApplication` 이 `nil` 이면 앞 앱을 기억하지 않는다 | 번들 없는 이진(릴리스 zip 의 낱 `pytmux-gui` 를 `--quick` 으로 띄운 것)은 번들 id 가 `nil` 이고 `[nil isEqualToString:nil]` 은 NO 라, 퀵 창을 핫키로 숨겨도 **원래 앱에 포커스를 돌려주지 않았다** — 창 없는 액세서리 앱이 맨 앞에 남아 키가 아무 데도 안 갔다(실측: Finder → 보이기 → 숨기기 뒤 frontmost 가 `pytmux-gui` 그대로 · `.app` 번들 안에서는 Finder 로 돌아갔다 · 고친 뒤 낱 이진도 Finder). 자는 `quick_window::tests::the_upstream_hands_focus_back_by_process_id`(원문 오라클 — 앞 앱을 재는 하네스가 시험에는 없다) |
| `crates/warpui/src/platform/mac/objc/window.m` | **퀵 창을 보일 때마다 앱을 활성화한다**(2026-12-09 · pytmux-790 · 맥 실기 확인): `show_window_and_focus_app` 이 창을 들이기 **전에** «앞 앱이 우리인가» 를 `pytmux_is_current_app()`(프로세스 id)으로 물어 두고, 상류의 `if (![NSApp isActive])` 갈래(관찰자 + `activateIgnoringOtherApps`) 뒤에 `else if (!wasFrontmost)` → `activateIgnoringOtherApps:YES` 를 더했다(관찰자 없음) | 퀵 창은 `WarpPanel`(`NSWindowStyleMaskNonactivatingPanel`)이라 `makeKeyAndOrderFront` 가 `[NSApp isActive]` 를 YES 로 세우면서 앞 앱은 그대로 둔다(실측 계측: 0 → 1 · NSWorkspace frontmost pid 그대로). 상류는 `!isActive` 일 때만 활성화해 **첫 핫키**(`positionPinnedPanel` 이 무조건 활성화)만 퀵 앱이 앞 앱이 되고, 둘째부터는 키만 패널로 가고 활성 앱·메뉴바는 앞 앱에 남았다(자동 숨김은 키 창이 바뀌는 신호라 그 상태에서도 섰다 — 되돌린 빌드로 3회 실측). 고친 뒤 핫키 8회 · 자동 숨김 3회 전부 퀵 ↔ 앞 앱 왕복. 그 갈래에 관찰자를 안 다는 까닭: AppKit 은 이미 활성이라 믿어 `DidBecomeActive` 가 안 오고, 남은 관찰자는 나중 활성화 때 숨긴 창을 끌어낸다. 자는 `quick_window::tests::the_upstream_activates_the_app_on_every_show`(원문 오라클) |
| `crates/warpui/src/platform/mac/objc/host_view.m` | **텍스트 영역 위임 훅**(2026-12-08 · pytmux-795 S3·S4): 접근성 절 한 곳에 등록 함수 `pytmux_set_a11y_text_area`(함수 포인터 여섯 — 글 · 삽입점 · 위치→줄 · 줄→범위 · 범위→글 · 범위→사각형. **전부 첫 인자로 그 뷰의 창(`self.window`)을 불투명한 열쇠로 받아** 창마다 제 모형으로 답한다 — S4)와 거기 위임하는 NSAccessibility 텍스트 영역 메서드(`accessibilityValue`·`Label`·`NumberOfCharacters`·`VisibleCharacterRange`·`InsertionPointLineNumber`·`SelectedTextRange`·`SelectedText`·`LineForIndex:`·`RangeForLine:`·`StringForRange:`·`AttributedStringForRange:`·`FrameForRange:`)를 더했다. `accessibilityFrameForRange:`(S4)는 앱이 준 뷰 좌표(왼쪽 위 원점 · y 아래로)를 y 뒤집기 → `convertRect:toView:nil` → `window convertRectToScreen:` 으로 화면 좌표로 옮긴다. 통지 함수 `pytmux_a11y_text_area_changed`(S4 · 비트 1 = 글 · 2 = 삽입점)는 그 창의 내용 뷰가 호스트 뷰일 때 `NSAccessibilityValueChangedNotification`·`…SelectedTextChangedNotification` 을 **메인 스레드에서**(아니면 메인 큐로 다시 보내) 보낸다 — 언제 부르나(바뀐 때만 · 키 창만 · 250ms 박자)는 `gui/src/a11y_text_area.rs` 가 정한다. 아무것도 등록되지 않았거나 앱이 줄 글이 없으면(`text` 가 `NULL`) **상류와 똑같이** 군다(값 = 포커스 체인의 한 문자열 · 글자 수 0). 모형은 `base::a11y_text`(순수 · UTF-16), 배선은 `gui/src/a11y_text_area.rs` | 상류 호스트 뷰는 창 전체를 `NSAccessibilityTextAreaRole` 하나로 내놓으면서 `accessibilityNumberOfCharacters` 를 `0` 으로 박아 두어 VoiceOver 가 패널 글을 줄 단위로 훑을 수 없었다. 사용자 결정(2026-12-08): 이 파일 한 곳 수정을 허용하되 여기 기록 + 오라클. **재임포트 오라클** `gui::a11y_text_area::tests::host_view_keeps_the_pytmux_text_area_hook` 가 등록·통지 원형(Rust `extern` 선언과 같은 글)과 메서드마다의 위임(제 창 열쇠를 넘기는지) · 사각형 변환 세 단계 · 통지 둘과 메인 스레드 가드를 글로 잰다 — 훅이 통째로 빠지면 맥 링크가 깨지지만 **메서드 위임만 빠지면 아무것도 안 깨지기** 때문이다. ⚠ S3·S4 모두 Windows 상자에서 써서 **컴파일되지 않은 채** 들어왔다(S3 은 맥 CI 초록 · S4 의 첫 컴파일은 push 뒤 CI) — 맥 빌드는 GitHub CI `rust.yml`(macos-latest)가, VoiceOver 청취는 사람이 한다 |
| `crates/warpui/src/platform/mac/objc/window.m` | **Ctrl+Tab·Ctrl+Shift+Tab 을 앱에 먼저 준다**(2026-12-10 · pytmux-912 · 맥 실기 pytmux-907): `performKeyEquivalent:` 에서 키 코드 48 + Control 이면 바인딩 판정 전에 `keyDownImpl:` | AppKit 은 그 조합을 키 대응으로만 보내 `keyDown:` 에 안 준다 — 바인딩이 없다고 super 로 넘기면 키가 사라져 탭 스위처가 안 열렸다. 재임포트 오라클 = `gui` `mac_window_routes_ctrl_tab_to_the_app_before_appkit_eats_it` |
| `crates/warpui/src/platform/mac/window.rs` | **`Window::open` 이 `options.title` 을 건다**(2026-12-10 · pytmux-915 · 맥 실기 pytmux-907) | 상류는 그 값을 안 읽어 제목 줄을 숨긴 창이 창 메뉴·Mission Control·손쉬운 사용에 이름 없이 떴다. 재임포트 오라클 = `gui` `the_mac_backend_applies_the_window_title` |
| `crates/warpui_core/src/{platform/mod.rs,windowing/state.rs}` + `crates/warpui/src/{windowing/winit/window.rs,windowing/winit/window/windows_wm.rs,platform/mac/window.rs}` | **활성 화면의 작업 영역을 돌려준다**(2026-12-08 · pytmux-790 S4): 트레이트 `WindowManager` 에 `active_display_work_area() -> Option<RectF>` 를 더했다 — **기본 구현이 `None`** 이라 headless·시험 델리게이트는 손대지 않았다. `WindowState` 가 그대로 넘긴다. winit 판(Windows)은 `active_display_bounds` 와 **같은 모니터**(`get_active_monitor`)의 `GetMonitorInfoW` → `rcWork` 를 그 모니터 배율로 나눠(`get_monitor_logical_bounds` 와 같은 식) 논리 좌표로 준다(`windows_wm.rs` 의 `get_active_monitor_logical_work_area`). 다른 OS(X11·Wayland)는 `None`. 맥 판은 `active_display_bounds` 가 읽는 화면(`[NSScreen mainScreen]`)의 `visibleFrame` 을 **같은 뒤집기**(`transform_origin_from_frame_coord_to_rect_coord`)로 준다. 통합 시험 창 관리자 둘(winit·맥)은 안쪽으로 넘긴다 | 퀵 터미널(`gui/src/quick_window.rs`)이 모니터 전체 사각형에 서서 Windows 작업 표시줄 · 맥 메뉴바·Dock 과 겹쳤다. 화면 고르기를 상류가 하므로 작업 영역도 **같은 자리에서** 물어야 다른 모니터의 답이 섞이지 않는다(gui 에서 따로 모니터를 훑으면 상류의 «활성 화면» 판정을 베껴야 한다). 받은 답을 믿을지(없다 · 비었다 · 모니터 밖 → 모니터 전체)는 `base::quick_terminal::usable_area`(순수 · 단위 시험)가 정한다. **재임포트 오라클** `gui::quick_window::tests::the_upstream_asks_the_os_for_the_work_area`(원문 — 기본값 `None` 만 남으면 아무것도 안 깨지고 조용히 겹침이 돌아온다). ⚠ 맥 줄은 Windows 상자에서 써서 **컴파일되지 않은 채** 들어왔다 — 첫 컴파일은 push 뒤 CI `rust.yml`(macos-latest) |
| `crates/warpui/src/rendering/wgpu/mod.rs` + `rendering/wgpu/mod_tests.rs`(새 파일) | **Windows 기본 wgpu 백엔드에서 GL 을 뺐다**(2026-12-12 · pytmux-665): `wgpu_backend_options()` 가 `select_backends(Backends::from_env(), cfg!(windows))` 를 부르고, 기본값 `default_backends(windows)` 는 Windows 에서 `Backends::all() - Backends::GL` · 그 밖은 상류 그대로 `all()`. `WGPU_BACKEND` 가 서면 **그 값이 그대로 이긴다**(GL 을 고르면 GL). `is_low_power_gpu_available` 이 따로 박던 `enumerate_adapters(Backends::all())` 도 같은 함수로 모았다 | GL 을 포함해 인스턴스를 지으면 wgpu-hal 의 WGL 백엔드가 «wgpu-hal WGL Instance Thread» 를 띄우고, 그 스레드는 숨은 최상위 창을 만든 채 메시지를 퍼내지 않고 `drop_rx.recv()` 로 잠든다(wgpu-hal-30.0.0 `src/gles/wgl.rs:437`). UI 스레드의 `DefWindowProcW(WM_INPUTLANGCHANGEREQUEST)` 가 같은 프로세스 GUI 스레드에 새 자판을 동기로 알리다 **그 창에서 영원히 막혀** 창이 «응답 없음» 으로 굳었다(입력 언어 전환 한 번에). 비용은 DX12·Vulkan 이 다 없는 상자의 GL 폴백 상실인데, Windows 10+ 의 DX12 는 하드웨어가 없어도 WARP(«Microsoft Basic Render Driver» · 소프트웨어 플래그 — wgpu-hal `auxil/dxgi/factory.rs` 가 남긴다)를 어댑터로 내놓는다. 재임포트 오라클 = `warpui` `rendering::wgpu::tests::*`(Windows 기본에 GL 없음 · 비-Windows 불변 · `WGPU_BACKEND` 존중 · 호출부 · `Backends::all()` 은 `default_backends` 의 두 갈래에만 — 상류 원형의 따로 박은 `all()` 이 되살아나면 운다) |
| `crates/warpui_core/src/{frame_timing.rs,lib.rs,platform/mod.rs,core/app.rs}`, `crates/warpui/src/{windowing/winit/{window.rs,event_loop/mod.rs},rendering/wgpu/{renderer.rs,resources.rs,resources_tests.rs}}` | 창별 뷰·Scene·표면 획득·GPU 제출·present와 키→present를 재고 대기열 깊이를 실험용 환경변수로 받는다 | pytmux-1002 · 고정 크기 표본, 진단 조회 시에만 분위수 계산 |
| `crates/warpui/src/rendering/wgpu/{mod.rs,resources.rs,mod_tests.rs,resources_tests.rs}` | Windows 첫 초기화에서 `WGPU_BACKEND` 가 없을 때 DX12부터 시도한다. 안정성·전력·기능 최상위만 확정하고 그 밖에는 표면부터 기존 전체 집합으로 다시 시도한다. 진단·저전력 조회·인스턴스 재생성은 전체 집합을 쓴다 | pytmux-991 · Vulkan 초기화 비용을 피하되 WARP가 하드웨어보다 앞서거나 전력 선호가 뒤집히지 않게 한다. pytmux-665의 GL 제외와 명시적 환경 설정을 유지한다 |
| `crates/warpui_core/src/{core/app.rs,image_cache.rs,image_cache_tests.rs}` | 앱을 만들 때 SVG 글꼴 예열을 예약하지 않는다. usvg가 첫 글꼴을 요청할 때 기존 시스템 글꼴·Roboto 공유 DB를 연결하고 기본 선택기로 넘긴다 | pytmux-991 · SVG가 없거나 도형뿐인 경우 시스템 글꼴 전수 조사를 피한다. 글자가 든 SVG는 기존 렌더링과 픽셀을 비교한다 |
| `crates/warpui/src/windowing/winit/{mod.rs,window.rs,event_loop/mod.rs}` | 창별 최소화 조회와 변화 훅(`watch_minimized`)을 제공한다 | pytmux-992 · 이벤트 루프에서 해당 창의 복원을 알려 GUI 펌프의 유휴 대기를 끊는다. winit의 최소화 조회를 사용한다 |
| `crates/warpui/src/rendering/{glyph_cache.rs,mod.rs}` | 글리프 아틀라스 장 수 상한(8장)과 세대 무효화(`invalidate_glyph_atlases`)를 더했다 — 상한을 넘긴 다음 프레임 경계, 또는 무효화 요청 뒤 첫 프레임에 캐시를 통째로 비운다 | pytmux-1003 · 상류는 글리프를 내보내지 않아 아틀라스가 끝없이 컸다(실측 24장 · 96 MiB). 재임포트 시 `update_config` 의 두 조건과 시험 모듈을 되살린다 |
| `crates/warpui/src/platform/mac/objc/host_view.m` | `keyDownImpl` 이 입력기가 조합 중일 때 친 수정키 없는 키를 입력기 몫으로 돌린다 — 입력기가 명령(`doCommandBySelector:`)을 안 냈으면 확정분만 넘기고 앱에 키를 안 주며, 냈으면 확정분을 먼저 넘긴 뒤 그 키를 평범한 키로 앱에 준다. `doCommandBySelector:` 가 그 명령을 적는다 | pytmux-907 #29 · 앱이 조합 중인 키에 «처리했다»고 답해 데드 키 가드가 막 시작된 조합을 버렸다 — 한글이 자모 하나씩 확정됐다(2026-12-22 맥 실기) |
| `crates/warpui/src/platform/mac/objc/host_view.m` | 입력 소스 변경 알림(`NSTextInputContextKeyboardSelectionDidChangeNotification`)을 받아 플래그를 세우고(`dealloc` 에서 풀고), 그 뒤 첫 키가 조합 없이 호환 자모 하나만 확정하면 확정분을 버리고 그 키를 한 번 더 해석한다 | pytmux-1013 · 2벌식 입력기는 소스를 바꾼 직후 첫 자모를 `insertText:` 로 확정하고 다음 키에서 `replacementRange:` 로 고쳐 쓰는데, 호스트 뷰는 문서를 안 쥐어 그 범위를 못 따른다 — `gksrmf` 가 `ㅎㅏㄴ글` 로 들어왔다(TextEdit 은 정상 · 2026-12-22 맥 실기) |

⚠ `examples/assets/numbers-1000ms.gif`(120KB)는 **남긴다** —
`crates/warpui_core/src/image_cache_tests.rs` 가 `include_bytes!` 로 물고 있어 지우면
컴파일이 깨진다(애니메이션 프레임 디코딩 테스트의 입력).

삭제한 예제들은 **P5(Claude 블록 뷰)에서 되살릴 후보**다(`animated_images` 는 제외 —
자산이 없다). 그때 `parse_markdown` 을 `pulldown-cmark` 로 구현하면 `formatted-text`
예제가 그대로 돌아온다. 원본은
`p4 print //woojinkim/scripts/pytmux-client/crates/warpui/examples/formatted-text/...@67415`
로 언제든 다시 읽을 수 있다 — ⚠ **2026-08-01 트리 통합(p4 move) 이전 리비전은 옛 depot
경로 `//woojinkim/scripts/pytmux-client/...` 에 있다.** 그 뒤는 `//woojinkim/scripts/pytmux/client/...`
다(`p4 filelog` 가 move 를 따라간다).

## 2. 자체 구현으로 갈아끼운 것 (AGPL 대체, 전부 MIT)

warp 의 동명 크레이트들은 **AGPL** 이라 쓸 수 없다. 아래는 `warpui`/`warpui_core` 가
**실제로 호출하는 API 만** 만족하도록 새로 쓴 것이다. 크레이트 이름과 공개 API 시그니처는
호출부를 고치지 않으려고 원본과 맞췄지만(이름·시그니처는 인터페이스이지 구현이 아니다),
**구현 본문은 호출부 요구사항에서 새로 작성했다.**

| 크레이트 | 원본 줄수 | 우리 줄수 | 실제 필요했던 API |
|---|---:|---:|---|
| `warp_errors` | 606 | 115 | `report_error!` 매크로 (평문형 29곳 + `extra: {..}` 형 17곳). 원본의 Sentry 연동·오류 등록·보고빈도 제어는 **의도적으로 안 만들었다** — pytmux 는 텔레메트리를 쓰지 않는다 |
| `string-offset` | 266 | 199 | `ByteOffset`·`CharOffset`·`CharCounter` |
| `warp_util` | 4,138 | 129 | `path::ShellFamily` 하나 |
| `command` | 1,763 | 12 | `blocking::Command` — 필요한 게 표준 라이브러리 그대로라 재노출 |
| `markdown_parser` | 6,807 | 426 | 서식 텍스트 **표현 타입만**. 호출부가 파서를 한 번도 부르지 않는다 |
| `sum_tree` | 1,997 | 838 | `SumTree` + `Cursor` 전체 (§3 참조) |
| **합계** | **15,577** | **1,719** | |

## 2-a. 우리가 새로 쓴 것 (P1, 가져온 코드 아님)

| 크레이트 | 역할 |
|---|---|
| `base` | 상태·액션·키맵. **UI 의존이 하나도 없다** — 이게 이 크레이트의 계약이다 |
| `claude` | Claude Code 트랜스크립트(JSONL) → 블록 뷰 모델(§10-11 P5). 우리가 새로 쓴 코드이며 의존은 `serde_json` 뿐이다 |
| `clip` | OS 클립보드. 파이썬 클라(`clientclip.py`)와 **같은 외부 도구를 같은 순서로** 부른다. **의존이 0개인 것이 요점**이다 — `arboard` 계열은 Linux 에서 X11/Wayland 를 끌어와 "아무 터미널에서나"(= 디스플레이 없는 ssh)와 충돌한다 |
| `proto` | pytmux 서버 프로토콜(프레이밍·메시지·행 합성). 역시 UI 무의존 |
| `gui` | GUI 이진 `pytmux-gui`. `warpui` + `elements::gui` |
| `vt` | 서버의 화면 쪽 — VT 파서·화면 모델·스크롤백·그래픽. 정본 `pytmuxlib` 의 `vtparse`·`nativescreen`·`model` 을 보고 새로 썼다(pytmux-1026). UI 무의존 |
| `pty` | 서버의 PTY 쪽 — ConPTY·Unix PTY 와 프로세스 조회. 정본 `pty_backend`·`conpty`·`proc` 을 보고 새로 썼다. UI 무의존 |
| `server` | 서버 이진 `pytmux-server`. 파이썬 서버와 같은 소켓 프로토콜을 말한다. 기본값은 파이썬이고 `PYTMUX_SERVER_BIN` 을 세운 때에만 뜬다 |
| ~~`tui`~~ | **2026-08-01 삭제.** TUI 이진 `pytmux-client-tui` 는 퇴역했다(사용자 결정 — 클라는 정본 Textual TUI 와 이 GUI 둘). 상류 `warpui_core` 의 `tui` 엘리먼트·feature 는 스냅샷이라 그대로 두되, 우리 크레이트 중 그것을 쓰는 것은 이제 없다 |

두 뷰는 엘리먼트 타입만 다르고 **상태·키·전이는 core 하나를 공유**한다. 이 규칙은 문서가
아니라 `scripts/check_layering.sh` 가 강제한다(core·proto 에 UI 의존이 생기거나, 뷰가 키
이름을 직접 적으면 실패). 게이트가 실제로 잡는지는 위반을 심어 확인했다.

`proto` 의 화면 합성은 **파이썬 클라이언트와 글자 하나까지 같아야** 한다.
그 확인에 새 오라클을 만들지 않고 pytmux 가 이미 쓰는 골든을 재사용한다 —
`tests/conformance.rs` 와 `scripts/gen_wire_fixture.py` 의 설명 참조. 이 오라클이 고정하는
것은 **텍스트 배치**이고, 색·속성은 다루지 않는다(코퍼스에 SGR 이 없다). 스타일 적합성은
실제로 칠하기 시작하는 P3 에서 별도 코퍼스가 필요하다.

## 2-b. 데이터 — 한/영 자동 전환 판정(pytmux-866 · M0 · 출처 pytmux-864)

`base::ime_autoswitch` 는 `pytmuxlib/ime/data/*.txt` 를 `include_str!` 로 **이진에 싣는다**
(정본 파이썬과 같은 파일 한 벌 · 내장 서버 런타임 덩어리도 같은 파일을 싣는다). 그 데이터의 출처:

| 파일 | 출처 · 라이선스 |
|---|---|
| `en_words.txt` | **Google Books Ngram Viewer 데이터(영어 1-gram · 코퍼스 v3 = 20200217)의 파생물** — CC BY 3.0 Unported(https://creativecommons.org/licenses/by/3.0/). 입력은 그것을 정리한 orgtre/google-books-ngram-frequency(같은 CC BY 3.0) 의 `ngrams/1grams_english.csv` 를 커밋 `e20471c15a758be3362b16d07870b34df4f7ccc3` · sha256 `f7f63aa08f0bb2f7f654cddff3a7ced4968b27887b2c0e7cd4b4d108221e197d` 로 고정 |
| `en_bigrams.txt` | `en_words.txt` + `commands.txt` 에서 정본(`autoswitch.build_bigram_text`)이 **계산한 파생물**(유형 가중) — 위 CC BY 3.0 데이터의 파생이라 같은 표시를 단다 |
| `NOTICE.txt` | 위 둘의 **저작자 표시 글**(생성물). 이진 고지 `THIRD-PARTY-NOTICES.md` 의 자산 표가 이 글을 싣는다(`scripts/third_party_notices.py` BUNDLED) |
| `commands.txt` · `chat_jamo.txt` | **저장소 안에서 손으로 쓴 목록**(authored in-repo · 저장소 라이선스). 바깥 목록을 복사하지 않았다 |
| `ksx1001_hangul.txt` | 파이썬 표준 코덱(`euc_kr` 2바이트 여부)으로 **계산한 파생물** — KS X 1001 표를 들여오지 않았다 |
| 두벌식 키↔자모 표(`DUBEOLSIK`) | KS X 5002 표준의 사실(저작물 아님). Inko·es-hangul·libhangul 등 어느 코드도 복사하지 않았다 |

**저작자 표시(CC BY 3.0 이 요구하는 것)**: 원저작물 = Google Books Ngram Viewer data(Google ·
http://books.google.com/ngrams) · 중간 정리본 = orgtre, *google-books-ngram-frequency*
(https://github.com/orgtre/google-books-ngram-frequency @ `e20471c1…`) · 라이선스 = CC BY 3.0
Unported · **수정 내용** = 소문자 `^[a-z]+$` 이고 길이 2 이상인 항목만 남김 · SCOWL `offensive-1/-2`
낱말 제거 · 빈도 값을 버리고 순위 차례만 남김 · 상위 1만에서 자름(필터 뒤 9,819 낱말) · 그 목록에서
글자 바이그램 표를 계산함. 같은 글이 `en_words.txt` 머리 주석과 `NOTICE.txt` 에 있다(이진에도
`include_str!` 로 머리 주석째 실린다).

**SCOWL**(https://github.com/en-wl/wordlist @ `92f7c7b7943e0f51d29a267cb5f402d5ed78f28b` ·
`data/scowl-pre.txt` · Copyright 2000-2026 by Kevin Atkinson)은 **추출 시점의 걸러 내기에만** 썼다 —
낱말을 가져오지 않았고, ⛔ 차단 목록을 저장소에 적지 않는다(그 파일이 곧 비하어 목록이다).
이 판의 입력에서는 소문자 필터 뒤에 걸린 낱말이 0개였다.

**규칙**: `en_words.txt`·`en_bigrams.txt`·`NOTICE.txt` 는 **손으로 고치지 않는다** — 입력 두 파일을
내려받아 `python -I scripts/gen_ime_data.py --ngram … --scowl …` 로만 다시 뽑는다(입력의 커밋·sha256
고정은 그 스크립트의 `PINNED`). 목록을 바꾸면 판정 문턱(θ · seen_min)을 **같은 CL 에서** 다시 맞추고
`tests/test_ime_autoswitch.py` 의 `DATA_SHA256` 을 옮긴다.

## 3. `sum_tree` — 유일하게 성능 특성이 다른 대체품

원본은 **증강 B-트리**(arrayvec 노드, TREE_BASE 6)라 `seek`/`slice` 가 O(log n) 이다.
우리 것은 **같은 API·같은 의미론을 평평한 `Vec` 위에** 올린 것으로 O(n) 이다.

- **왜**: 이걸 쓰는 곳은 GUI 의 `viewported_list`·`table` 둘뿐이고, TUI 경로는 아예 쓰지
  않는다. P0/P1 에 필요한 것은 컴파일과 의미론적 정확성이지 대규모 리스트 성능이 아니다.
- **언제 갈아치우나**: 블록 리스트가 실제로 가상화를 요구하는 **P3**. 항목 수가 수천을
  넘고 매 프레임 무작위 위치로 `seek` 하는 패턴이 생기면 그때다. 한 방향 순회 패턴에서는
  전체가 O(n) 이라 지금 구조로도 문제없다.
- **정확성 근거**: `crates/sum_tree/src/lib_tests.rs` 15개(특히 `SeekBias` 경계 판정 —
  어긋나면 컴파일은 통과하고 리스트만 한 칸씩 밀린다) + `warpui_core` 자체 테스트 중
  `elements::gui::{table,viewported_list}` 계열 33개가 실제 소비자 쪽에서 통과한다.

## 4. 규칙 (이걸 어기면 라이선스가 깨진다)

1. **AGPL 코드를 이 트리로 복사하지 말 것.** 스냅샷(`@67415`)의 `app/`, `crates/warp_tui/`,
   `crates/warp_terminal/` 등은 **읽고 설계를 배우는 대상**이지 가져오는 대상이 아니다.
2. 새로 만드는 심은 **파일 상단에 출처와 대체 사실을 적는다**(기존 6개가 본보기).
3. 의존을 추가할 때 **path 의존이 늘면 이 문서를 갱신**한다. 검사는
   `scripts/check_licenses.sh` — 허용 목록 밖의 로컬 크레이트가 의존 그래프에 나타나면
   실패한다.
4. upstream 을 다시 가져올 일이 생기면 **두 크레이트만** 가져오고, §1 의 수정 목록을
   다시 적용한다.

## 5. 참고 자료 되찾기

AGPL 스냅샷은 지우지 않았다 — Perforce 이력에 그대로 있다.

```sh
# 파일 하나 읽기
p4 print //woojinkim/scripts/pytmux-client/crates/warp_tui/src/terminal_block.rs@67415

# 그 시점의 파일 목록 훑기
p4 files //woojinkim/scripts/pytmux-client/crates/warp_tui/...@67415
```

무엇을 어디서 볼지는 설계문서 §10 색인에 정리돼 있다.

## 6. 빌드 전제

- Rust **1.92.0** (`rust-toolchain.toml` 이 고정 — rustup 이 자동으로 맞춘다).
- macOS 에서 `warpui` 를 빌드하려면 **전체 Xcode 가 필요하다**. `build.rs` 가
  `xcrun -sdk macosx metal` 로 Metal 셰이더를 컴파일하는데, Command Line Tools 에는
  `metal` 유틸리티가 없다. `warpui_core`(엘리먼트·런타임·TUI 백엔드 전부)는 CLT 만으로
  빌드·테스트된다.
