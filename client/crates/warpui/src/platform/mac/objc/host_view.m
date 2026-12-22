#import "host_view.h"

#import <Metal/Metal.h>

void warp_view_did_change_backing_properties(WarpHostView *, BOOL);
void warp_view_set_frame_size(WarpHostView *, NSSize, BOOL);
void warp_update_layer(WarpHostView *);
BOOL warp_handle_view_event(WarpHostView *, NSEvent *, BOOL);
BOOL warp_handle_first_mouse_event(WarpHostView *, NSEvent *);
void warp_handle_insert_text(WarpHostView *, id);
void warp_update_ime_state(WarpHostView *, BOOL);
void warp_handle_drag_and_drop(WarpHostView *, NSArray *, NSPoint);
void warp_handle_file_drag(WarpHostView *, NSPoint);
void warp_handle_file_drag_exit(WarpHostView *);
NSRect warp_ime_position(WarpHostView *, NSRect *);
id warp_get_accessibility_contents(WarpHostView *);
void warp_marked_text_updated(WarpHostView *, NSString *, NSRange);
void warp_marked_text_cleared(WarpHostView *);

@implementation NSPasteboard (Warp)

- (NSArray *)getFilePaths {
    NSMutableArray *paths = [NSMutableArray array];
    NSArray<NSURL *> *urls = [self readObjectsForClasses:@[ [NSURL class] ] options:0];
    for (NSURL *url in urls) {
        NSString *path = url.path;
        if (path) {
            [paths addObject:path];
        }
    }
    return paths;
}

@end

@implementation WarpHostView {
    // The windowState is managed on the Rust side.
    // Note Rust expects this name even though we are not a window.
    void *windowState;

    // Whether we start a window drag on an unhandled mouseDown event inside the title bar
    BOOL titlebarDragEnabled;

    // Whether we are in test mode, which suppresses drawing.
    BOOL testMode;

    // The metal device for our layer.
    id metalDevice;

    NSMutableAttributedString *markedText;
    NSMutableString *textToInsert;

    // Whether to have resize event callback called asynchronously.
    BOOL asyncCallback;

    // Whether we're in the middle of a call to interpretKeyEvents.
    BOOL interpretingKeyEvents;

    // Whether the IME modified marked text (via setMarkedText: or unmarkText)
    // during the current interpretKeyEvents: pass. Used to avoid wiping a
    // freshly-set marked text in the split-commit scenario where an IME
    // calls insertText: (committing some text) and then setMarkedText: (with
    // new in-progress text) in the same keystroke. Without this, the trailing
    // unmarkText in keyDownImpl would clobber that new marked text.
    BOOL imeTouchedMarkedTextDuringInterpret;

    // pytmux-907 #29 — whether the IME asked for an editing command
    // (doCommandBySelector:) during the current interpretKeyEvents: pass. The
    // 2-Set Korean IME does that when a key ends composition: Backspace on the
    // last jamo is insertText:"ㅏ" + deleteBackward:, Enter is insertText:"한" +
    // insertNewline: — commit first, then run the key.
    BOOL imeIssuedCommand;

    // pytmux-907 #29 — whether the IME set marked text *after* inserting text in
    // the current interpretKeyEvents: pass (split commit: commit a syllable and
    // start the next). Otherwise an insertText: ends the composition.
    BOOL imeMarkedAfterInsert;

    // pytmux-1013 — the keyboard input source changed since the last key. Right
    // after a switch the 2-Set Korean IME commits the first jamo with
    // insertText: and then recomposes it through replacementRange:, which this
    // view does not keep a document for — «gksrmf» came out «ㅎㅏㄴ글».
    BOOL inputSourceJustChanged;
}

/// pytmux-1013 — a single Hangul compatibility jamo (U+3131..U+318E).
static BOOL isLoneCompatibilityJamo(NSString *text) {
    if ([text length] != 1) return NO;
    unichar c = [text characterAtIndex:0];
    return c >= 0x3131 && c <= 0x318E;
}

- (BOOL)acceptsFirstResponder {
    return YES;
}

- (BOOL)mouseDownCanMoveWindow {
    return !titlebarDragEnabled;
}

- (BOOL)readyForWarp {
    return windowState != NULL;
}

/// Returns the height of the titlebar.
- (CGFloat)titlebarHeight {
    NSButton *closeButton = [self.window standardWindowButton:NSWindowCloseButton];
    NSView *titlebar = [closeButton superview];
    return titlebar.frame.size.height;
}

- (BOOL)mouseInTitleBar:(NSEvent *)event {
    NSPoint windowLoc = [self convertPoint:event.locationInWindow fromView:nil];
    // windowLoc.y is the distance from the bottom of the window to the cursor
    // NSHeight(window.frame) will be the height of the whole window, so
    // NSHeight - titlebarHeight will be the bottom border of the titlebar
    return NSHeight(self.window.frame) - [self titlebarHeight] <= windowLoc.y;
}

// See if the user double clicked in the titlebar. If so, do whatever
// action is given by preferences.
// \return true if handled, false otherwise.
- (BOOL)handleTitleBarDoubleClick:(NSEvent *)event {
    NSWindow *window = self.window;
    NSWindowStyleMask styleMask = window.styleMask;
    // Was this a double click in a full-sized content view, not in full screen?
    if (event.clickCount != 2) return NO;
    if (!(styleMask & NSWindowStyleMaskFullSizeContentView)) return NO;
    if (styleMask & NSWindowStyleMaskFullScreen) return NO;

    // See if our point is in the titlebar of the window.
    if (![self mouseInTitleBar:event]) return NO;

    // Ok, do the action.
    NSString *action =
        [[NSUserDefaults standardUserDefaults] objectForKey:@"AppleActionOnDoubleClick"];

    // When user has not explicitly ticked or unticked the `Double-click the window's
    // title bar to` option in system preferences, the NSUserDefaults will not have the key
    // "AppleActionOnDoubleClick", despite in system preferences the default is to "Zoom".
    // To make the behavior consistent, when the key is nil, we set performZoom as the
    // default behavior here.
    if ([action isEqualToString:@"Minimize"]) {
        [window performMiniaturize:nil];
        return YES;
    } else if (action == nil || [action isEqualToString:@"Maximize"]) {
        [window performZoom:nil];
        return YES;
    }
    return NO;
}

- (void)viewDidChangeBackingProperties {
    if (self.readyForWarp) warp_view_did_change_backing_properties(self, asyncCallback);
    [super viewDidChangeBackingProperties];
}

- (void)setFrameSize:(NSSize)size {
    BOOL changed = !NSEqualSizes(size, self.frame.size);
    // We could receive invalid frame sizes when the window is moved offscreen.
    // Validate the size against the minimum drawable size of the window before
    // passing to the rust side.
    if (size.height >= self.window.minSize.height && size.width >= self.window.minSize.width) {
        [super setFrameSize:size];
        // It's an important optimization to only invoke this if the size changed.
        if (self.readyForWarp && changed) {
            warp_view_set_frame_size(self, size, asyncCallback);
        }
    }
}

- (void)displayLayer:(CALayer *)layer {
    if (!testMode && self.readyForWarp) {
        warp_update_layer(self);
    }
}

- (void)setAsyncCallback:(BOOL)shouldAsync {
    asyncCallback = shouldAsync;
}
- (void)setPresentsWithTransaction:(BOOL)presentsWithTransaction {
    CAMetalLayer *layer = (CAMetalLayer *)self.layer;
    layer.presentsWithTransaction = presentsWithTransaction;
}

- (void)keyDown:(NSEvent *)event {
    [self keyDownImpl:event];
}

- (BOOL)keyDownImpl:(NSEvent *)event {
    BOOL wasComposing = [self hasMarkedText];
    [textToInsert setString:@""];
    imeTouchedMarkedTextDuringInterpret = NO;
    imeIssuedCommand = NO;
    imeMarkedAfterInsert = NO;

    // Interpret the key events here so we could check whether user is composing
    // text within the IME and pass the state down to the KeyDown events.
    interpretingKeyEvents = YES;
    [self interpretKeyEvents:[NSArray arrayWithObject:event]];
    interpretingKeyEvents = NO;

    // pytmux-1013 — first key after an input-source switch: if the IME committed
    // a lone jamo without composing, interpret the key once more. The second pass
    // starts the composition (marked «ㅎ»), as it does in NSTextView.
    if (inputSourceJustChanged && !wasComposing && ![self hasMarkedText]
        && !imeIssuedCommand && isLoneCompatibilityJamo(textToInsert)) {
        [textToInsert setString:@""];
        imeTouchedMarkedTextDuringInterpret = NO;
        imeMarkedAfterInsert = NO;
        interpretingKeyEvents = YES;
        [self interpretKeyEvents:[NSArray arrayWithObject:event]];
        interpretingKeyEvents = NO;
    }
    inputSourceJustChanged = NO;

    // pytmux-907 #29 — a plain key (no Control/Option/Command) typed while the IME
    // composes belongs to the IME. Handing it to the app made the app answer
    // «handled», and the dead-key guard below then discarded the composition that
    // had just started — Korean came out one jamo at a time («ㅇㅏㄴ…»).
    //   · The IME asked for no command → it consumed the key (next jamo, a
    //     Backspace that leaves a jamo, Space committing «아 »): deliver only
    //     what it committed, keep the marked text.
    //   · It asked for a command → commit first, then run the key as a plain key
    //     (Backspace deletes the committed jamo, Enter submits «한»).
    // Option-chords keep the upstream path (meta bindings vs. dead keys).
    NSEventModifierFlags chordMods = [event modifierFlags]
        & (NSEventModifierFlagControl | NSEventModifierFlagOption | NSEventModifierFlagCommand);
    if (self.readyForWarp && chordMods == 0 && (wasComposing || [self hasMarkedText])) {
        if ([textToInsert length] > 0) {
            warp_handle_insert_text(self, (NSString *)textToInsert);
            [textToInsert setString:@""];
            // The IME committed («한» on Enter, «아 » on Space). Unless it started a
            // new composition after that, the marked text is over — clear it, or
            // every later key would still look like «composing».
            if (!imeMarkedAfterInsert) {
                [self unmarkText];
            }
        }
        if (!imeIssuedCommand) {
            return YES;
        }
        return warp_handle_view_event(self, event, NO);
    }

    BOOL handled = NO;
    if (self.readyForWarp) {
        handled = warp_handle_view_event(self, event, wasComposing || [self hasMarkedText]);
    }

    // It's possible to have keybinding conflicts between terminal apps which use the meta key and
    // MacOS "dead keys". Dead keys are used to add diacritical marks to other characters, and they
    // start composing marked text. To detect if a keybinding was triggered in the app, `handled`
    // will be true. If that is the case, we don't want MacOS to also start composing because we
    // already handled that keydown elsewhere. So, if `justStartedComposing` is also true, clear
    // out the marked text.
    // https://support.apple.com/guide/mac-help/enter-characters-with-accent-marks-on-mac-mh27474/mac#mchl45cdda7f
    BOOL justStartedComposing = !wasComposing && [self hasMarkedText];
    if (handled && justStartedComposing) {
        NSTextInputContext *inputContext = [self inputContext];
        [inputContext discardMarkedText];
        [self unmarkText];
    }

    // Dispatch TypedCharacter event after KeyDown has been dispatched.
    if ([textToInsert length] > 0 && !handled) {
        warp_handle_insert_text(self, (NSString *)textToInsert);
        // Only clear marked text if the IME did not touch it during this
        // interpretKeyEvents pass. Otherwise we'd either fire a redundant
        // ClearMarkedText (if IME already cleared) or, worse, wipe the new
        // marked text the IME just set in a split-commit (e.g. Japanese IME
        // committing a phrase and queuing the next character as marked text).
        if (!imeTouchedMarkedTextDuringInterpret) {
            [self unmarkText];
        }
    }

    return handled;
}

- (BOOL)acceptsFirstMouse:(NSEvent *)event {
    // We want to receive mouseDown events even if the window is not key
    // and we explicity fire the event here so that Warp can handle it.
    if (self.readyForWarp) warp_handle_first_mouse_event(self, event);

    // We return NO though so that the event is not fired twice (returning YES
    // would result in the event being passed to the mouseDown handler).
    return NO;
}

- (void)mouseDown:(NSEvent *)event {
    if (self.readyForWarp) {
        BOOL eventHandled = warp_handle_view_event(self, event, NO);
        if (self->titlebarDragEnabled && !eventHandled && [self mouseInTitleBar:event]) {
            // If Warp doesn't do anything with the event, indicated by returning `false`, and
            // if the drag starts in the titlebar, begin dragging the window
            [self.window performWindowDragWithEvent:event];
        }
    }
}

- (void)mouseUp:(NSEvent *)event {
    // Our content view is full-size so we don't get the default behavior
    // on titlebar clicks. Implement it manually.
    BOOL warp_handled = NO;
    if (self.readyForWarp) {
        warp_handled = warp_handle_view_event(self, event, NO);
    }
    if (!warp_handled) {
        [self handleTitleBarDoubleClick:event];
    }
}

- (void)otherMouseDown:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

// pytmux 추가(PROVENANCE §1) — 가운데 버튼의 뗌·끌기를 Rust 쪽으로 넘긴다.
- (void)otherMouseUp:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

- (void)otherMouseDragged:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

- (void)rightMouseDown:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

// pytmux 추가(PROVENANCE §1) — 오른쪽 버튼의 뗌·끌기를 Rust 쪽으로 넘긴다.
- (void)rightMouseUp:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

- (void)rightMouseDragged:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

- (void)mouseDragged:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

- (void)scrollWheel:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

- (void)mouseMoved:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

- (void)flagsChanged:(NSEvent *)event {
    if (self.readyForWarp) warp_handle_view_event(self, event, NO);
}

- (void)keyboardSelectionDidChange:(NSNotification *)note {
    inputSourceJustChanged = YES;
}

- (void)dealloc {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    [markedText release];
    [textToInsert release];
    [metalDevice release];
    [super dealloc];
}

- (CALayer *)makeBackingLayer {
    CAMetalLayer *layer = [CAMetalLayer layer];
    layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    layer.device = metalDevice;
    layer.allowsNextDrawableTimeout = NO;
    layer.autoresizingMask = kCALayerWidthSizable | kCALayerHeightSizable;
    layer.needsDisplayOnBoundsChange = YES;
    layer.presentsWithTransaction = NO;
    layer.delegate = self;
    layer.opaque = NO;
    return layer;
}

- (WarpHostView *)initWithFrame:(NSRect)frame
                    metalDevice:(id)device
             enableTitlebarDrag:(BOOL)enableTitlebarDrag
                       testMode:(BOOL)testModeFlag {
    NSAssert(testModeFlag || device, @"Nil metal device not in test mode");
    [super initWithFrame:frame];

    // Register here so we could receive drag and drop events.
    [self registerForDraggedTypes:@[
        NSPasteboardTypeFileURL,
    ]];
    self->testMode = testModeFlag;
    self->titlebarDragEnabled = enableTitlebarDrag;
    self->metalDevice = [device retain];
    self->markedText = [[NSMutableAttributedString alloc] init];
    self->textToInsert = [[NSMutableString alloc] init];
    self->asyncCallback = YES;
    [[NSNotificationCenter defaultCenter]
        addObserver:self
           selector:@selector(keyboardSelectionDidChange:)
               name:NSTextInputContextKeyboardSelectionDidChangeNotification
             object:nil];
    self.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    self.wantsLayer = YES;
    self.layerContentsRedrawPolicy = NSViewLayerContentsRedrawDuringViewResize;
    return self;
}

// Entry point for drag & drop. Check whether the source is an acceptable type and if so
// pass it down to performDragOperaion.
- (NSDragOperation)draggingEntered:(id<NSDraggingInfo>)sender {
    NSDragOperation sourceMask = [sender draggingSourceOperationMask];

    BOOL pasteOK =
        !![[sender draggingPasteboard] availableTypeFromArray:@[ NSPasteboardTypeFileURL ]];
    if (pasteOK && (sourceMask & NSDragOperationCopy)) {
        return NSDragOperationCopy;
    }
    return NSDragOperationNone;
}

// Called continuously while the drag operation is occurring within the view
- (NSDragOperation)draggingUpdated:(id<NSDraggingInfo>)sender {
    NSPoint dragPoint = [sender draggingLocation];
    NSPoint localPoint = [self convertPoint:dragPoint fromView:nil];

    NSPasteboard *pasteboard = [sender draggingPasteboard];
    if (self.readyForWarp) {
        NSArray *types = [pasteboard types];
        if ([types containsObject:NSPasteboardTypeFileURL]) {
            warp_handle_file_drag(self, localPoint);
            return YES;
        }
    }
    return NSDragOperationNone;
}

- (void)draggingExited:(id<NSDraggingInfo>)sender {
    if (self.readyForWarp) {
        warp_handle_file_drag_exit(self);
    }
}

- (BOOL)performDragOperation:(id<NSDraggingInfo>)sender {
    NSPasteboard *pasteboard = [sender draggingPasteboard];
    NSDragOperation dragOperation = [sender draggingSourceOperationMask];

    NSPoint dragPoint = [sender draggingLocation];
    NSPoint localPoint = [self convertPoint:dragPoint fromView:nil];

    if (self.readyForWarp && (dragOperation & NSDragOperationCopy)) {
        NSArray *types = [pasteboard types];
        if ([types containsObject:NSPasteboardTypeFileURL]) {
            warp_handle_drag_and_drop(self, [pasteboard getFilePaths], localPoint);
            return YES;
        }
    }
    return NO;
}

- (void)closeIMEAsync {
    dispatch_async(dispatch_get_main_queue(), ^{
      NSTextInputContext *inputContext = [self inputContext];
      [inputContext discardMarkedText];

      [self unmarkText];
    });
}

#pragma mark - Accessibility
- (BOOL)isAccessibilityElement {
    return YES;
}

- (NSAccessibilityRole)accessibilityRole {
    return NSAccessibilityTextAreaRole;
}

- (NSString *)accessibilityRoleDescription {
    return NSAccessibilityRoleDescriptionForUIElement(self);
}

- (BOOL)isAccessibilityFocused {
    return YES;
}

// pytmux-795 S3/S4 -- text-area delegation hook (client/PROVENANCE.md section 1; keep it
// on re-import -- oracle `host_view_keeps_the_pytmux_text_area_hook` in
// crates/gui/src/a11y_text_area.rs). The app registers its text-area model once
// through `pytmux_set_a11y_text_area`, and this view answers the NSAccessibility
// text-area protocol from it (positions are UTF-16 units). Every callback takes this
// view's window as an opaque key, so each window answers from its own model (S4).
// While nothing is registered, or the app has no text for this window (`text` returns
// NULL), the view behaves exactly as upstream: the value is the focused view's
// accessibility contents and the text area is empty. The app tells the view that its
// text or insertion point changed through `pytmux_a11y_text_area_changed` (S4).
static const unichar *(*pytmuxA11yText)(const void *, NSUInteger *) = NULL;
static NSUInteger (*pytmuxA11yInsertion)(const void *) = NULL;
static NSUInteger (*pytmuxA11yLineForIndex)(const void *, NSUInteger) = NULL;
static NSRange (*pytmuxA11yRangeForLine)(const void *, NSUInteger) = NULL;
static const unichar *(*pytmuxA11yStringForRange)(const void *, NSUInteger, NSUInteger,
                                                  NSUInteger *) = NULL;
static NSRect (*pytmuxA11yFrameForRange)(const void *, NSUInteger, NSUInteger) = NULL;

void pytmux_set_a11y_text_area(const unichar *(*text)(const void *, NSUInteger *),
                               NSUInteger (*insertion)(const void *),
                               NSUInteger (*lineForIndex)(const void *, NSUInteger),
                               NSRange (*rangeForLine)(const void *, NSUInteger),
                               const unichar *(*stringForRange)(const void *, NSUInteger,
                                                                NSUInteger, NSUInteger *),
                               NSRect (*frameForRange)(const void *, NSUInteger, NSUInteger)) {
    pytmuxA11yText = text;
    pytmuxA11yInsertion = insertion;
    pytmuxA11yLineForIndex = lineForIndex;
    pytmuxA11yRangeForLine = rangeForLine;
    pytmuxA11yStringForRange = stringForRange;
    pytmuxA11yFrameForRange = frameForRange;
}

static void pytmux_a11y_post_changes(NSWindow *window, NSUInteger changes) {
    NSView *view = [window contentView];
    if (![view isKindOfClass:[WarpHostView class]]) {
        return;
    }
    if (changes & 1) {
        NSAccessibilityPostNotification(view, NSAccessibilityValueChangedNotification);
    }
    if (changes & 2) {
        NSAccessibilityPostNotification(view, NSAccessibilitySelectedTextChangedNotification);
    }
}

// `changes`: 1 = the text changed, 2 = the insertion point moved. Notifications are
// posted on the main thread (the app calls this from its main-thread loop; any other
// caller is re-dispatched to the main queue).
void pytmux_a11y_text_area_changed(const void *window, NSUInteger changes) {
    if (window == NULL || changes == 0) {
        return;
    }
    NSWindow *target = (NSWindow *)window;
    if ([NSThread isMainThread]) {
        pytmux_a11y_post_changes(target, changes);
    } else {
        dispatch_async(dispatch_get_main_queue(), ^{
          pytmux_a11y_post_changes(target, changes);
        });
    }
}

static const void *pytmux_a11y_key(NSView *view) {
    return (const void *)[view window];
}

static BOOL pytmux_a11y_has_text(const void *key) {
    NSUInteger length = 0;
    return key != NULL && pytmuxA11yText != NULL && pytmuxA11yText(key, &length) != NULL;
}

static NSString *pytmux_a11y_string(const void *key) {
    if (key == NULL || pytmuxA11yText == NULL) {
        return nil;
    }
    NSUInteger length = 0;
    const unichar *chars = pytmuxA11yText(key, &length);
    if (chars == NULL) {
        return nil;
    }
    return [NSString stringWithCharacters:chars length:length];
}

- (id)accessibilityValue {
    NSString *text = pytmux_a11y_string(pytmux_a11y_key(self));
    if (text != nil) {
        return text;
    }
    return warp_get_accessibility_contents(self);
}

- (NSString *)accessibilityLabel {
    // With a text model the value is the pane text, so the focused view's
    // contents (where am I: tab / pane) become the label.
    if (pytmux_a11y_has_text(pytmux_a11y_key(self))) {
        return warp_get_accessibility_contents(self);
    }
    return nil;
}

- (NSInteger)accessibilityNumberOfCharacters {
    NSUInteger length = 0;
    if (!pytmux_a11y_has_text(pytmux_a11y_key(self)) ||
        pytmuxA11yText(pytmux_a11y_key(self), &length) == NULL) {
        return 0;
    }
    return (NSInteger)length;
}

- (NSRange)accessibilityVisibleCharacterRange {
    return NSMakeRange(0, (NSUInteger)[self accessibilityNumberOfCharacters]);
}

- (NSInteger)accessibilityInsertionPointLineNumber {
    const void *key = pytmux_a11y_key(self);
    if (!pytmux_a11y_has_text(key)) {
        return 0;
    }
    return (NSInteger)pytmuxA11yLineForIndex(key, pytmuxA11yInsertion(key));
}

- (NSRange)accessibilitySelectedTextRange {
    const void *key = pytmux_a11y_key(self);
    if (!pytmux_a11y_has_text(key)) {
        return NSMakeRange(0, 0);
    }
    return NSMakeRange(pytmuxA11yInsertion(key), 0);
}

- (NSString *)accessibilitySelectedText {
    return pytmux_a11y_has_text(pytmux_a11y_key(self)) ? @"" : nil;
}

- (NSInteger)accessibilityLineForIndex:(NSInteger)index {
    const void *key = pytmux_a11y_key(self);
    if (!pytmux_a11y_has_text(key) || index < 0) {
        return 0;
    }
    return (NSInteger)pytmuxA11yLineForIndex(key, (NSUInteger)index);
}

- (NSRange)accessibilityRangeForLine:(NSInteger)line {
    const void *key = pytmux_a11y_key(self);
    if (!pytmux_a11y_has_text(key) || line < 0) {
        return NSMakeRange(NSNotFound, 0);
    }
    return pytmuxA11yRangeForLine(key, (NSUInteger)line);
}

- (NSString *)accessibilityStringForRange:(NSRange)range {
    const void *key = pytmux_a11y_key(self);
    if (key == NULL || pytmuxA11yStringForRange == NULL) {
        return nil;
    }
    NSUInteger length = 0;
    const unichar *chars = pytmuxA11yStringForRange(key, range.location, range.length, &length);
    if (chars == NULL) {
        return nil;
    }
    return [NSString stringWithCharacters:chars length:length];
}

- (NSAttributedString *)accessibilityAttributedStringForRange:(NSRange)range {
    NSString *text = [self accessibilityStringForRange:range];
    if (text == nil) {
        return nil;
    }
    return [[[NSAttributedString alloc] initWithString:text] autorelease];
}

- (NSRect)accessibilityFrameForRange:(NSRange)range {
    const void *key = pytmux_a11y_key(self);
    if (pytmuxA11yFrameForRange == NULL || !pytmux_a11y_has_text(key)) {
        return NSZeroRect;
    }
    // The app answers in view points with a top-left origin (y grows down). This view
    // is not flipped, so mirror y, then convert to window and screen coordinates.
    NSRect rect = pytmuxA11yFrameForRange(key, range.location, range.length);
    if (NSIsEmptyRect(rect)) {
        return NSZeroRect;
    }
    rect.origin.y = NSHeight(self.bounds) - NSMaxY(rect);
    NSRect inWindow = [self convertRect:rect toView:nil];
    return [self.window convertRectToScreen:inWindow];
}

- (NSString *)accessibilityDocument {
    return nil;
}

////////////////////////////////////////////////////////////////////////////////
// NSTextInputClient protocol implementation
////////////////////////////////////////////////////////////////////////////////

- (nullable NSAttributedString *)attributedSubstringForProposedRange:(NSRange)range
                                                         actualRange:
                                                             (nullable NSRangePointer)actualRange {
    return nil;
}

- (NSUInteger)characterIndexForPoint:(NSPoint)thePoint {
    return (NSUInteger)0;
}

// This is a no-op as we will be handling control characters in KeyDown events.
- (void)doCommandBySelector:(SEL)selector {
    if (interpretingKeyEvents) {
        imeIssuedCommand = YES;
    }
}

- (NSRect)firstRectForCharacterRange:(NSRange)range
                         actualRange:(nullable NSRangePointer)actualRange {
    NSWindow *window = self.window;
    if (self.readyForWarp) {
        NSRect contentRect = [window contentRectForFrameRect:[window frame]];
        NSRect rect = warp_ime_position(self, &contentRect);
        return rect;
    } else {
        return NSZeroRect;
    }
}

- (BOOL)hasMarkedText {
    return [markedText length] > 0;
}

// Referenced glfw for this implementation.
// https://github.com/glfw/glfw/blob/7ef34eb06de54dd9186d3d21a401b2ef819b59e7/src/cocoa_window.m#L814
- (void)insertText:(id)string replacementRange:(NSRange)replacementRange {
    if (self.readyForWarp) {
        NSMutableString *characters = [[NSMutableString alloc] init];

        if ([string isKindOfClass:[NSAttributedString class]]) {
            // We are appending rather than replacing here because sometimes insertText
            // could be fired multiple times in a row. For example, when user types
            // Option-E followed by g, insertText will fire ´ first and then g.
            [characters appendString:[string string]];
        } else {
            [characters appendString:(NSString *)string];
        }

        // If we're in the middle of a call to interpretKeyEvents, batch up all
        // inserted text, as we may handle the event during `keyDown`.  If this
        // call to `insertText` is not in a call stack underneath `keyDown`
        // (e.g.: when inserting an emoji from the emoji composer), just insert
        // the text directly.
        if (interpretingKeyEvents) {
            [textToInsert appendString:characters];
        } else {
            warp_handle_insert_text(self, (NSString *)characters);
        }

        [characters release];
    }
    // When handling the key down Enter, we might need to rely on the IME being open
    // to accept the marked text as-is and so can't call unmarkText.
    if (!interpretingKeyEvents) {
        [self unmarkText];
    }
}

- (NSRange)markedRange {
    if ([markedText length] > 0)
        return NSMakeRange(0, [markedText length]);
    else
        return NSMakeRange(NSNotFound, 0);
}

- (NSRange)selectedRange {
    return NSMakeRange(0, 0);
}

- (void)setMarkedText:(id)string
        selectedRange:(NSRange)selectedRange
     replacementRange:(NSRange)replacementRange {
    if (interpretingKeyEvents) {
        imeTouchedMarkedTextDuringInterpret = YES;
        if ([textToInsert length] > 0) {
            imeMarkedAfterInsert = YES;
        }
    }

    [markedText release];
    if ([string isKindOfClass:[NSAttributedString class]])
        markedText = [[NSMutableAttributedString alloc] initWithAttributedString:string];
    else
        markedText = [[NSMutableAttributedString alloc] initWithString:string];

    if (self.readyForWarp) {
        warp_marked_text_updated(self, markedText.string, selectedRange);
        if ([markedText length] > 0) {
            warp_update_ime_state(self, YES);
        } else {
            warp_update_ime_state(self, NO);
        }
    }
}

- (void)unmarkText {
    if (interpretingKeyEvents) {
        imeTouchedMarkedTextDuringInterpret = YES;
    }
    [[markedText mutableString] setString:@""];
    if (self.readyForWarp) {
        warp_update_ime_state(self, NO);
        warp_marked_text_cleared(self);
    }
}

- (NSArray<NSString *> *)validAttributesForMarkedText {
    return [NSArray array];
}

@end
