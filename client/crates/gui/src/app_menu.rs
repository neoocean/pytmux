//! 맥 메인 메뉴 막대 — Cmd+Q 가 앱을 끝내게 한다(pytmux-906).
//!
//! 맥에서 Cmd+Q 는 **앱 메뉴 «종료» 항목의 키 대응**(key equivalent)이다 — 메뉴 항목이
//! 없으면 OS 가 그 키를 아무 데도 안 보낸다. 상류 맥 백엔드는 메인 메뉴를
//! `AppExt::set_menu_bar_builder` 로만 받는데 종전 `main.rs` 는 그것을 한 번도 부르지
//! 않아 메뉴가 비어 있었고, 그래서 Cmd+Q 를 눌러도 아무 일이 없었다(제보 2026-12-10 —
//! 신호등 빨강을 마우스로 눌러야 끝났다).
//!
//! ★ «종료» 는 상류 표준 항목(`StandardAction::Quit` → `terminate:`)이 아니라 **우리 끝내는
//! 곳 `quit_now`** 를 부른다. 표준 항목은 제목이 «Quit Warp» 로 굳어 있고, `terminate:` 길은
//! 창 자리 기억 저장을 안 지난다 — 끝내는 곳은 하나여야 한다(pytmux-163 · `main::quit_now`).
//!
//! 표는 OS 중립 코드라 Windows 에서도 컴파일·시험된다. 맥 백엔드에 거는 한 줄만
//! `cfg(target_os = "macos")` 다(`main.rs`).

use warpui::AppContext;
use warpui_core::keymap::Keystroke;
use warpui_core::platform::menu::{
    CustomMenuItem, Menu, MenuBar, MenuItem, MenuItemPropertyChanges,
};

/// 앱 메뉴의 제목 — 맥은 첫 메뉴의 제목 대신 앱 이름을 그리지만 비워 두지는 않는다.
pub(crate) const APP_MENU_TITLE: &str = "pytmux";

/// «종료» 의 키 대응 — Cmd+Q.
pub(crate) fn quit_keystroke() -> Keystroke {
    Keystroke {
        cmd: true,
        key: "q".to_owned(),
        ..Default::default()
    }
}

/// «종료» 항목의 글 — 로케일을 따른다(`base::i18n`).
pub(crate) fn quit_label() -> &'static str {
    if base::i18n::locale() == "en" { "Quit pytmux" } else { "pytmux 종료" }
}

/// 메인 메뉴 막대 — 앱 메뉴 하나에 «종료» 한 항목. `on_quit` 이 그 항목의 몸이다
/// (본 빌드는 `|_| quit_now()` · 시험은 표식을 세운다).
pub(crate) fn menu_bar(on_quit: impl Fn(&mut AppContext) + 'static) -> MenuBar {
    let quit = CustomMenuItem::new(
        quit_label(),
        on_quit,
        |_, _| MenuItemPropertyChanges::default(),
        Some(quit_keystroke()),
    );
    MenuBar::new(vec![Menu::new(APP_MENU_TITLE, vec![MenuItem::Custom(quit)])])
}

/// 맥 Dock 아이콘 메뉴 — «새 창» 한 항목(pytmux-917). `on_new` 가 그 항목의 몸이다(본 빌드는
/// `multi_window::open_new` — Cmd+N 과 같은 일).
///
/// 상류의 «Dock 새 윈도우» 길(`applicationShouldHandleReopen`)은 **보이는 창이 없을 때** Dock
/// 아이콘을 누른 경우뿐이라, 창이 떠 있으면 Dock 으로 새 창을 열 길이 없었다(맥 실기 pytmux-907
/// — Dock 메뉴가 OS 기본 항목뿐이었다). 글은 팔레트·메뉴 줄과 같은 낱말(`base::i18n` «새 창»)이다.
pub(crate) fn dock_menu(on_new: impl Fn(&mut AppContext) + 'static) -> Menu {
    let item = CustomMenuItem::new(
        base::i18n::t("새 창"),
        on_new,
        |_, _| MenuItemPropertyChanges::default(),
        None,
    );
    Menu::new("", vec![MenuItem::Custom(item)])
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;
    use std::rc::Rc;

    fn only_item(bar: &MenuBar) -> &CustomMenuItem {
        assert_eq!(bar.menus.len(), 1, "메뉴는 앱 메뉴 하나다");
        let menu = &bar.menus[0];
        assert_eq!(menu.title, APP_MENU_TITLE);
        assert!(!menu.is_window_menu(), "앱 메뉴가 «Window» 로 읽히면 창 메뉴로 걸린다");
        assert_eq!(menu.menu_items.len(), 1);
        match &menu.menu_items[0] {
            MenuItem::Custom(item) => item,
            _ => panic!("«종료» 는 상류 표준 항목(terminate: · «Quit Warp»)이 아니라 우리 항목이다"),
        }
    }

    /// ★ 제보 그대로 — 메뉴 항목이 Cmd+Q 를 안 쥐면 그 키는 아무 데도 안 간다.
    #[test]
    fn the_quit_item_owns_cmd_q() {
        let bar = menu_bar(|_| {});
        let item = only_item(&bar);
        let key = item.properties.keystroke.as_ref().expect("«종료» 에 키 대응이 없다");
        assert!(key.cmd && !key.ctrl && !key.alt && !key.shift && !key.meta, "{key:?}");
        assert_eq!(key.key, "q");
        assert!(!item.properties.disabled, "꺼진 항목은 키 대응도 죽는다");
    }

    #[test]
    fn the_quit_label_follows_the_locale() {
        let ko = base::i18n::with_locale("ko", || menu_bar(|_| {}));
        assert_eq!(only_item(&ko).properties.name, "pytmux 종료");
        let en = base::i18n::with_locale("en", || menu_bar(|_| {}));
        assert_eq!(only_item(&en).properties.name, "Quit pytmux");
    }

    /// ★ pytmux-917 — Dock 메뉴에 «새 창» 이 있고, 누르면 건넨 몸(본 빌드 `open_new`)이 불린다.
    #[test]
    fn the_dock_menu_offers_a_new_window() {
        let ko = base::i18n::with_locale("ko", || dock_menu(|_| {}));
        assert_eq!(ko.menu_items.len(), 1);
        let MenuItem::Custom(item) = &ko.menu_items[0] else {
            panic!("Dock «새 창» 은 우리 항목이다");
        };
        assert_eq!(item.properties.name, "새 창");
        assert!(!item.properties.disabled);
        let en = base::i18n::with_locale("en", || dock_menu(|_| {}));
        let MenuItem::Custom(item) = &en.menu_items[0] else { panic!() };
        assert_eq!(item.properties.name, "New Window");
        let hit = Rc::new(Cell::new(0));
        let seen = hit.clone();
        warpui::App::test((), |mut app| async move {
            let menu = dock_menu(move |_| seen.set(seen.get() + 1));
            let MenuItem::Custom(item) = &menu.menu_items[0] else { panic!() };
            app.update(|ctx| (item.callback)(ctx));
        });
        assert_eq!(hit.get(), 1);
    }

    /// 항목을 누르면 건넨 몸이 불린다 — 본 빌드에서 그 몸이 `quit_now` 다(`main.rs` 배선 시험).
    #[test]
    fn triggering_the_item_runs_the_quit_body() {
        let hit = Rc::new(Cell::new(0));
        let seen = hit.clone();
        warpui::App::test((), |mut app| async move {
            let bar = menu_bar(move |_| seen.set(seen.get() + 1));
            let item = only_item(&bar);
            app.update(|ctx| (item.callback)(ctx));
        });
        assert_eq!(hit.get(), 1);
    }
}
