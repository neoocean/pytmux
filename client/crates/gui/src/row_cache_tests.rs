use super::*;

fn view() -> SessionView {
    let (link, _tx, _sent) = ServerLink::detached("/tmp/row-cache-test");
    let mut view = SessionView::with_font(link, FamilyId(0));
    view.config.disable_ligatures = "cursor".into();
    view.cell_px.set(Some((8., 16.)));
    view
}

#[test]
fn every_row_setting_invalidates_the_tree() {
    let mut v = view();
    let mut cache = RowCache::default();
    let empty = BTreeSet::new();
    let mut check = |v: &SessionView, cols, generation, name| {
        for expected in [0, 1] {
            cache.begin(v, (cols, 1), generation, &empty, &empty);
            cache.row(v, 0, vec![("a한".into(), CellStyle::default())], Blanks::default(),
                      None, None, &mut false);
            assert_eq!(cache.hits, expected, "{name}");
        }
    };
    check(&v, 80, 0, "cold");
    check(&v, 81, 0, "cols");
    check(&v, 81, 1, "font_generation");
    // 다른 시험과 공유하는 전역 폭 설정을 건드리지 않고, 직전 세대만 반대로 둔다.
    cache_width_test(&v);
    v.cell_px.set(None);
    check(&v, 81, 1, "cell_px");
    v.cell_px.set(Some((9., 16.)));
    check(&v, 81, 1, "cell_px");
    v.cell_px.set(Some((9., 17.)));
    check(&v, 81, 1, "cell_height");
    v.cell_px.set(Some((8., 17.)));
    check(&v, 81, 1, "cell_width");
    v.font = FamilyId(1);
    check(&v, 81, 1, "font");
    v.cjk_font = Some(FamilyId(2));
    check(&v, 81, 1, "cjk");
    v.config.font_scale += 0.25;
    check(&v, 81, 1, "font_size");
    v.font_features = intern_features(&base::font_features::parse("+zero").features);
    check(&v, 81, 1, "features");
    v.font_features_flat = FeatureSetId::NONE;
    check(&v, 81, 1, "flat");
    v.config.disable_ligatures = "never".into();
    check(&v, 81, 1, "policy");
    v.monospace_padding = !v.monospace_padding;
    check(&v, 81, 1, "padding");
    v.config.cursor_color = "#129abc".into();
    check(&v, 81, 1, "cursor_color");
    let mut overrides = base::color_theme::Overrides::NONE;
    overrides.ansi[3] = Some([1, 2, 3]);
    theme_state::set_overrides(overrides);
    check(&v, 81, 1, "palette");
    theme_state::set_overrides(base::color_theme::Overrides::NONE);
}

#[test]
fn every_row_input_invalidates_the_tree() {
    let v = view();
    let style = CellStyle::default();
    let original = || vec![("│█ab".to_owned(), style)];
    let empty = BTreeSet::new();
    let check = |name: &str, runs, frame, blocks, cursor, lig, mut probed| {
        let mut cache = RowCache::default();
        cache.begin(&v, (4, 1), 0, &empty, &empty);
        cache.row(&v, 0, original(), Blanks::default(), None, None, &mut false);
        let blank = cache.begin(&v, (4, 1), 0, &frame, &blocks).pop().unwrap();
        cache.row(&v, 0, runs, blank, cursor, lig, &mut probed);
        assert_eq!(cache.hits, 0, "{name}");
    };
    let plain = |name, runs| check(name, runs, empty.clone(), empty.clone(), None, None, false);
    plain("text", vec![("│█ac".into(), style)]);
    plain("marks", vec![("│█ab\u{301}".into(), style)]);
    plain("boundary", vec![("│█a".into(), style), ("b".into(), style)]);
    let red = Some(CellColor::Named(NamedColor::Red));
    for (name, changed) in [
        ("fg", CellStyle { fg: red, ..style }),
        ("bg", CellStyle { bg: red, ..style }),
        ("bold", CellStyle { bold: true, ..style }),
        ("italic", CellStyle { italic: true, ..style }),
        ("underline", CellStyle { underline: true, ..style }),
        ("strike", CellStyle { strike: true, ..style }),
        ("reverse", CellStyle { reverse: true, ..style }),
        ("dim", CellStyle { dim: true, ..style }),
        ("ul_kind", CellStyle { ul_kind: proto::style::UnderlineKind::Curly, ..style }),
        ("ul_color", CellStyle { ul_color: red, ..style }),
    ] {
        plain(name, vec![("│█ab".into(), changed)]);
    }
    check("frame", original(), BTreeSet::from([(0, 0)]), empty.clone(), None, None, false);
    check("blocks", original(), empty.clone(), BTreeSet::from([(1, 0)]), None, None, false);
    check("cursor", original(), empty.clone(), empty.clone(), Some(2), None, false);
    check("lig_cursor", original(), empty.clone(), empty.clone(), None, Some(3), false);
    check("probed", original(), empty.clone(), empty.clone(), None, None, true);
}

#[test]
fn probe_and_retention_follow_only_the_current_rows_of_one_view() {
    let v = view();
    let other = view();
    let empty = BTreeSet::new();
    let paint = |v: &SessionView, lines: &[&str]| {
        let mut cache = v.row_cache.borrow_mut();
        let blanks = cache.begin(v, (4, lines.len()), 0, &empty, &empty);
        let mut probed = false;
        for (y, blank) in blanks.into_iter().enumerate() {
            cache.row(v, y, vec![(lines[y].to_string(), CellStyle::default())], blank,
                      None, None, &mut probed);
            assert_eq!(probed, lines[..=y].iter().any(|s| s.is_ascii()), "row {y}");
        }
        assert_eq!(cache.entries.len(), lines.len());
        cache.hits
    };
    let lines = ["한글", "abcd", "1234"];
    assert_eq!(paint(&v, &lines), 0);
    assert_eq!(paint(&other, &lines), 0);
    assert_eq!(paint(&v, &lines), 3);
    let old = Rc::downgrade(&v.row_cache.borrow().entries[2].as_ref().unwrap().row.0);
    assert_eq!(paint(&v, &["한글"]), 1);
    assert!(old.upgrade().is_none());
    assert_eq!(paint(&v, &lines), 1);
    // 자리표를 가진 abcd는 첫 줄로 옮겨 가고, 두 번째 abcd는 새로 만든다.
    assert_eq!(paint(&v, &["abcd", "abcd", "1234"]), 2);
    assert_eq!(paint(&other, &lines), 3);
}

#[test]
fn repeated_blank_rows_never_share_a_child_in_one_tree() {
    let v = view();
    let mut cache = RowCache::default();
    let empty = BTreeSet::new();
    for lines in [["   ", "abc", "   "], ["   ", "   ", "   "]] {
        let blanks = cache.begin(&v, (3, 3), 0, &empty, &empty);
        for (y, blank) in blanks.into_iter().enumerate() {
            cache.row(&v, y, vec![(lines[y].into(), CellStyle::default())], blank, None, None, &mut true);
        }
    }
    assert_eq!(cache.hits, 2);
    let rows: BTreeSet<_> = cache.entries.iter().flatten().map(|e| Rc::as_ptr(&e.row.0)).collect();
    assert_eq!(rows.len(), 3);
}

#[test]
fn font_database_generation_tracks_successful_loads() {
    let mut fonts = warpui::fonts::Cache::new(Box::new(warpui_core::platform::test::FontDB));
    let before = fonts.generation();
    fonts.load_family_from_bytes("test", vec![]).unwrap();
    assert_ne!(before, fonts.generation());
    #[cfg(not(target_family = "wasm"))]
    {
        let before = fonts.generation();
        fonts.load_system_font("test").unwrap();
        assert_ne!(before, fonts.generation());
    }
}

#[test]
fn both_layout_limits_must_match() {
    let c = SizeConstraint::new(vec2f(0., 0.), vec2f(100., 80.));
    assert!(same_constraints(c, c));
    assert!(!same_constraints(c, SizeConstraint { min: vec2f(1., 0.), ..c }));
    assert!(!same_constraints(c, SizeConstraint { max: vec2f(100., 70.), ..c }));
}

fn cache_width_test(v: &SessionView) {
    let mut cache = RowCache::default();
    let empty = BTreeSet::new();
    let draw = |cache: &mut RowCache| {
        cache.begin(v, (4, 1), 0, &empty, &empty);
        cache.row(v, 0, vec![("éabc".into(), CellStyle::default())], Blanks::default(),
                  None, None, &mut true);
    };
    draw(&mut cache);
    cache.settings.as_mut().unwrap().ambiguous_wide ^= true;
    draw(&mut cache);
    assert_eq!(cache.hits, 0, "ambiguous_wide");
}

#[test]
fn blanking_keeps_run_offsets_and_borrows_unmasked_text() {
    let mut x = 0;
    for text in ["", "abc ~", "한글", "x\u{301}", "a\tb", "👨‍👩‍👧"] {
        let mut cx = x;
        let out = Blanks::default().mask(text, &mut cx);
        assert!(matches!(out, std::borrow::Cow::Borrowed(_)));
        assert_eq!(out, text);
        x += text.chars().map(proto::compose::char_advance).sum::<usize>();
        assert_eq!(cx, x);
        assert_eq!(SessionView::row_pieces(text, 0, None, true), SessionView::grid_segments(text));
    }
    let blanks = Blanks { frame: vec![2, 3], blocks: vec![4] };
    let mut cx = 0;
    assert_eq!(blanks.mask("한│x█", &mut cx), "한 x ");
    assert_eq!(cx, 5);
}

#[test]
fn decoration_scan_keeps_rules_on_continuations_and_all_block_shapes() {
    let mut canvas = proto::canvas::Canvas::new(3, 1);
    let scan = SessionView::block_cells_and_rules;
    assert!(!scan(&canvas).1);
    for &(ch, fills) in proto::canvas::BLOCK_FILLS {
        canvas.put_cell(0, 0, ch, CellStyle::default());
        assert_eq!(scan(&canvas).0.len(), fills.len(), "{ch}");
    }
    canvas.put_text(1, 0, "한", CellStyle::default());
    let tail = canvas.cell_mut(2, 0).unwrap();
    assert!(tail.continuation);
    tail.style.underline = true;
    assert!(scan(&canvas).1);
    let tail = canvas.cell_mut(2, 0).unwrap();
    tail.style.underline = false;
    tail.style.strike = true;
    assert!(scan(&canvas).1);
}
