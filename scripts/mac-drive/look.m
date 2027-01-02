// What the macOS check driver needs from the system, one word per job; prints JSON.
//   clang -fobjc-arc -framework Cocoa -framework ApplicationServices -o look look.m
//   look windows [all]        every window on the visible Space, front to back; all: on any Space, shown or not
//   look front                the app in front
//   look session              the login session: on the console, locked
//   look screens              displays, usable areas, asleep or not
//   look trusted              what this process may do (Accessibility, screen, posting events)
//   look trusted-out FILE [prompt]   the same into a file, for a copy bundled as an app
//   look read PID [main]      role, title and address of that app's focused window, or of its main one
//   look key CODE [cmd] [ctrl] [alt] [shift]
//   look click X Y | look move X Y
//   look frames APP FOLDER SECONDS   the first moments of that app's big window, as fast as they can be pictured
//   look announce NAME        a system-wide notice, as System Settings sends when a permission changes
//   look float KIND SECONDS FILE   a small window that asks to be over everything; what it is clicked and typed goes to FILE
//   look stage TITLE SECONDS [full]  a plain window of its own, full screen if asked
// Objective-C for the reason given in ../mac-ui-check/webkit-eval.m.
#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#import <dlfcn.h>
#import <objc/message.h>
#import <objc/runtime.h>

static void say(id value) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:value options:NSJSONWritingSortedKeys error:nil];
    printf("%s\n", [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding].UTF8String);
}

static id attribute(AXUIElementRef element, CFStringRef name, AXError *error) {
    CFTypeRef value = NULL;
    AXError status = AXUIElementCopyAttributeValue(element, name, &value);
    if (error) *error = status;
    return status == kAXErrorSuccess ? CFBridgingRelease(value) : nil;
}

static NSArray *windows(BOOL all) {
    NSArray *list = CFBridgingRelease(CGWindowListCopyWindowInfo(
        (all ? kCGWindowListOptionAll : kCGWindowListOptionOnScreenOnly) | kCGWindowListExcludeDesktopElements, kCGNullWindowID));
    NSMutableArray *out = [NSMutableArray array];
    for (NSDictionary *window in list) {
        NSDictionary *bounds = window[(id)kCGWindowBounds];
        [out addObject:@{
            @"id": window[(id)kCGWindowNumber] ?: @0,
            @"app": window[(id)kCGWindowOwnerName] ?: @"",
            @"pid": window[(id)kCGWindowOwnerPID] ?: @0,
            @"title": window[(id)kCGWindowName] ?: @"",
            @"layer": window[(id)kCGWindowLayer] ?: @0,
            @"alpha": window[(id)kCGWindowAlpha] ?: @1,
            @"on_screen": window[(id)kCGWindowIsOnscreen] ?: @NO,
            @"x": bounds[@"X"], @"y": bounds[@"Y"], @"w": bounds[@"Width"], @"h": bounds[@"Height"],
        }];
    }
    return out;
}

// What lies under every app's windows: the wallpaper and Finder's desktop, when there is one.
static NSArray *desktop(void) {
    NSArray *list = CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, kCGNullWindowID));
    NSMutableArray *out = [NSMutableArray array];
    for (NSDictionary *window in list)
        if ([window[(id)kCGWindowLayer] intValue] < 0)
            [out addObject:@{@"app": window[(id)kCGWindowOwnerName] ?: @"", @"title": window[(id)kCGWindowName] ?: @"", @"layer": window[(id)kCGWindowLayer]}];
    return out;
}

static NSDictionary *front(void) {
    NSRunningApplication *app = NSWorkspace.sharedWorkspace.frontmostApplication;
    return @{@"app": app.localizedName ?: @"", @"pid": @(app.processIdentifier), @"bundle": app.bundleIdentifier ?: @""};
}

static NSDictionary *session(void) {
    NSDictionary *all = CFBridgingRelease(CGSessionCopyCurrentDictionary());
    if (!all) return @{@"session": @NO};
    return @{
        @"session": @YES,
        @"console": all[@"kCGSSessionOnConsoleKey"] ?: @"absent",
        @"locked": all[@"CGSSessionScreenIsLocked"] ?: @NO,
        @"login_done": all[@"kCGSessionLoginDoneKey"] ?: @"absent",
    };
}

static NSArray *screens(void) {
    NSMutableArray *out = [NSMutableArray array];
    for (NSScreen *screen in NSScreen.screens) {
        CGDirectDisplayID display = [screen.deviceDescription[@"NSScreenNumber"] unsignedIntValue];
        [out addObject:@{
            @"name": screen.localizedName ?: @"",
            @"frame": NSStringFromRect(screen.frame),
            @"visible": NSStringFromRect(screen.visibleFrame),
            @"scale": @(screen.backingScaleFactor),
            @"asleep": @(CGDisplayIsAsleep(display) != 0),
        }];
    }
    return out;
}

static NSDictionary *trusted(BOOL prompt) {
    BOOL ax = prompt
        ? AXIsProcessTrustedWithOptions((__bridge CFDictionaryRef)@{(__bridge id)kAXTrustedCheckOptionPrompt: @YES})
        : AXIsProcessTrusted();
    return @{
        @"accessibility": @(ax),
        @"screen": @(CGPreflightScreenCaptureAccess()),
        @"post_events": @(CGPreflightPostEventAccess()),
        @"bundle": NSBundle.mainBundle.bundleIdentifier ?: @"none",
    };
}

// Breadth-first to the first web area, as the app does, with the errors kept.
static NSDictionary *readWindow(pid_t pid, CFStringRef which) {
    AXUIElementRef app = AXUIElementCreateApplication(pid);
    AXUIElementSetMessagingTimeout(app, 2);
    AXUIElementSetAttributeValue(app, CFSTR("AXManualAccessibility"), kCFBooleanTrue);
    AXError error = 0;
    id window = attribute(app, which, &error);
    if (!window) return @{@"error": @(error), @"at": (__bridge NSString *)which};
    double began = NSDate.date.timeIntervalSince1970;
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    out[@"title"] = attribute((__bridge AXUIElementRef)window, kAXTitleAttribute, nil) ?: @"";
    out[@"fullscreen"] = attribute((__bridge AXUIElementRef)window, CFSTR("AXFullScreen"), nil) ?: @NO;
    NSMutableArray *queue = [NSMutableArray arrayWithObject:window];
    for (int seen = 0; queue.count && seen < 800; seen++) {
        out[@"seen"] = @(seen + 1);
        out[@"ms"] = @(round((NSDate.date.timeIntervalSince1970 - began) * 1000));
        AXUIElementRef element = (__bridge AXUIElementRef)queue.firstObject;
        id kept = queue.firstObject;
        [queue removeObjectAtIndex:0];
        if ([attribute(element, kAXRoleAttribute, nil) isEqual:@"AXWebArea"]) {
            id url = attribute(element, kAXURLAttribute, nil);
            out[@"address"] = [url isKindOfClass:NSURL.class] ? [url absoluteString] : (url ?: @"");
            break;
        }
        NSArray *children = attribute((__bridge AXUIElementRef)kept, kAXChildrenAttribute, nil);
        if ([children isKindOfClass:NSArray.class]) [queue addObjectsFromArray:children];
    }
    return out;
}

// Presses the button called NAME in any window of the app, the way VoiceOver does: found and
// pressed through Accessibility, with no mouse and without the app coming to the front.
static NSDictionary *pressNamed(pid_t pid, NSString *name) {
    AXUIElementRef app = AXUIElementCreateApplication(pid);
    AXUIElementSetMessagingTimeout(app, 2);
    AXUIElementSetAttributeValue(app, CFSTR("AXManualAccessibility"), kCFBooleanTrue);
    NSArray *windows = attribute(app, kAXWindowsAttribute, nil);
    NSMutableArray *queue = [NSMutableArray arrayWithArray:[windows isKindOfClass:NSArray.class] ? windows : @[]];
    NSMutableArray *names = [NSMutableArray array], *roles = [NSMutableArray array];
    for (int seen = 0; queue.count && seen < 3000; seen++) {
        id kept = queue.firstObject;
        AXUIElementRef element = (__bridge AXUIElementRef)kept;
        [queue removeObjectAtIndex:0];
        id role = attribute(element, kAXRoleAttribute, nil);
        if (role && roles.count < 40) [roles addObject:role];
        if ([role isEqual:@"AXButton"]) {
            for (id said in @[attribute(element, kAXTitleAttribute, nil) ?: @"", attribute(element, kAXDescriptionAttribute, nil) ?: @""]) {
                if (![said isKindOfClass:NSString.class] || ![said length]) continue;
                [names addObject:said];
                if ([said caseInsensitiveCompare:name] == NSOrderedSame)
                    return @{@"pressed": said, @"error": @(AXUIElementPerformAction(element, kAXPressAction))};
            }
        }
        NSArray *children = attribute(element, kAXChildrenAttribute, nil);
        if ([children isKindOfClass:NSArray.class]) [queue addObjectsFromArray:children];
    }
    return @{@"windows": @([windows count]), @"buttons": names, @"roles": roles};
}

// The menu open there: its items, and PRESS pressed if it is one of them.
static NSDictionary *menuAt(pid_t pid, CGPoint at, NSString *press) {
    AXUIElementRef app = AXUIElementCreateApplication(pid);
    AXUIElementSetMessagingTimeout(app, 2);
    AXUIElementRef found = NULL;
    AXUIElementCopyElementAtPosition(app, at.x, at.y, &found);
    id element = CFBridgingRelease(found);
    for (int up = 0; element && up < 3; up++) {
        if ([attribute((__bridge AXUIElementRef)element, kAXRoleAttribute, nil) isEqual:@"AXMenu"]) {
            NSMutableArray *items = [NSMutableArray array];
            for (id item in attribute((__bridge AXUIElementRef)element, kAXChildrenAttribute, nil)) {
                NSString *title = attribute((__bridge AXUIElementRef)item, kAXTitleAttribute, nil);
                if ([title isKindOfClass:NSString.class] && title.length) [items addObject:title];
                if (press && [title isEqual:press]) AXUIElementPerformAction((__bridge AXUIElementRef)item, kAXPressAction);
            }
            return @{@"items": items};
        }
        element = attribute((__bridge AXUIElementRef)element, kAXParentAttribute, nil);
    }
    return @{};
}

// Where FILE stands in a window of that app (Finder): the middle of its icon, or of its name.
static NSDictionary *item(id element, NSString *file, int depth) {
    for (id name in @[@"AXFilename", @"AXTitle", @"AXValue", @"AXDescription"]) {
        id value = attribute((__bridge AXUIElementRef)element, (__bridge CFStringRef)name, nil);
        if (![value isKindOfClass:NSString.class] || ![value isEqual:file]) continue;
        id place = attribute((__bridge AXUIElementRef)element, kAXPositionAttribute, nil), size = attribute((__bridge AXUIElementRef)element, kAXSizeAttribute, nil);
        CGPoint at; CGSize big;
        if (place && size && AXValueGetValue((__bridge AXValueRef)place, kAXValueTypeCGPoint, &at) && AXValueGetValue((__bridge AXValueRef)size, kAXValueTypeCGSize, &big))
            return @{@"x": @(at.x + big.width / 2), @"y": @(at.y + big.height / 2), @"by": name};
    }
    if (depth < 12)
        for (id child in attribute((__bridge AXUIElementRef)element, kAXChildrenAttribute, nil)) {
            NSDictionary *found = item(child, file, depth + 1);
            if (found) return found;
        }
    return nil;
}

// Input as the hardware would make it: the app tells a person who is away by hardware input.
static CGEventSourceRef hardware(void) {
    static CGEventSourceRef source;
    if (!source) source = CGEventSourceCreate(kCGEventSourceStateHIDSystemState);
    return source;
}

static void post(CGEventType type, CGPoint at, int count) {
    CGEventRef event = CGEventCreateMouseEvent(hardware(), type, at,
        type == kCGEventRightMouseDown || type == kCGEventRightMouseUp ? kCGMouseButtonRight : kCGMouseButtonLeft);
    // Without a click count of its own WebKit takes the press and the release but makes no click.
    if (type != kCGEventMouseMoved) CGEventSetIntegerValueField(event, kCGMouseEventClickState, count);
    // Else it may take over the Ctrl of a Cmd-Ctrl-F pressed before, and a click with Ctrl brings a menu.
    CGEventSetFlags(event, 0);
    CGEventPost(kCGHIDEventTap, event);
    CFRelease(event);
}

static void mouse(CGEventType type, CGPoint at) {
    post(type, at, 1);
    usleep(80000);
}

static void stage(NSString *title, double seconds, BOOL full, BOOL corner, NSString *typed) {
    [NSApplication sharedApplication];
    NSApp.activationPolicy = NSApplicationActivationPolicyRegular;
    NSWindow *window = [[NSWindow alloc] initWithContentRect:corner ? NSMakeRect(20, 90, 250, 150) : NSMakeRect(80, 120, 760, 480)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable
        backing:NSBackingStoreBuffered defer:NO];
    window.title = title;
    window.backgroundColor = [NSColor colorWithRed:0.16 green:0.42 blue:0.55 alpha:1];
    window.collectionBehavior = NSWindowCollectionBehaviorFullScreenPrimary;
    // Somewhere to type, and what is typed goes to a file for the driver to read.
    NSTextView *text = [[NSTextView alloc] initWithFrame:window.contentView.bounds];
    text.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    text.backgroundColor = window.backgroundColor;
    text.font = [NSFont systemFontOfSize:40];
    text.textColor = NSColor.whiteColor;
    text.string = title;
    window.contentView = text;
    window.releasedWhenClosed = NO;
    if (typed) {
        [NSNotificationCenter.defaultCenter addObserverForName:NSTextDidChangeNotification object:text queue:nil usingBlock:^(NSNotification *note) {
            [((NSTextView *)note.object).string writeToFile:typed atomically:YES encoding:NSUTF8StringEncoding error:nil];
        }];
    }
    // Each press that reaches this window, by its place in a double click.
    if (typed) [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskLeftMouseDown handler:^(NSEvent *event) {
        NSString *file = [typed stringByAppendingString:@".clicks"];
        NSString *before = [NSString stringWithContentsOfFile:file encoding:NSUTF8StringEncoding error:nil] ?: @"";
        [[before stringByAppendingFormat:@"%ld ", (long)event.clickCount] writeToFile:file atomically:YES encoding:NSUTF8StringEncoding error:nil];
        return event;
    }];
    // Cmd-W closes the window, Cmd-M minimizes it, and the app stays, as in most Mac apps.
    NSMenu *bar = [NSMenu new], *file = [[NSMenu alloc] initWithTitle:@"File"];
    [bar addItemWithTitle:@"Neutral" action:nil keyEquivalent:@""].submenu = [NSMenu new];
    [bar addItemWithTitle:@"File" action:nil keyEquivalent:@""].submenu = file;
    [file addItemWithTitle:@"Close" action:@selector(performClose:) keyEquivalent:@"w"];
    [file addItemWithTitle:@"Minimize" action:@selector(performMiniaturize:) keyEquivalent:@"m"];
    NSApp.mainMenu = bar;
    dispatch_async(dispatch_get_main_queue(), ^{
        [window makeKeyAndOrderFront:nil];
        [window makeFirstResponder:text];
        [NSApp activateIgnoringOtherApps:YES];
        if (full) [window toggleFullScreen:nil];
    });
    // Asked for while macOS is still leaving another app's full screen, it is dropped without a word.
    for (int again = 1; full && again <= 3; again++)
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, again * 3 * (int64_t)NSEC_PER_SEC), dispatch_get_main_queue(), ^{
            if (!(window.styleMask & NSWindowStyleMaskFullScreen)) [window toggleFullScreen:nil];
        });
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(seconds * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ exit(0); });
    [NSApp run];
}

// A small window that asks for what the reminder card asks for: every Space, over full-screen
// apps, above the rest. By KIND:
//   window     an ordinary one, ordered front
//   keyed      an ordinary one, shown the way tao shows a window (makeKeyAndOrderFront)
//   panel      a panel made to leave its app alone
//   swapped    an ordinary one turned into such a panel afterwards, all an app can do to tao's
//   late       swapped, and told so again once it is on screen
//   hold       swapped, and each press on it asks the app to stay where it is
//   tag        swapped, with AppKit's own unpublished switch: only to know, never for the app
//   accessory  an ordinary one of an app without a Dock icon
@interface Float : NSView
@property NSString *file;
@end
@implementation Float
- (BOOL)acceptsFirstMouse:(NSEvent *)event { return YES; }
- (BOOL)acceptsFirstResponder { return YES; }
- (void)add:(NSString *)word {
    NSString *before = [NSString stringWithContentsOfFile:self.file encoding:NSUTF8StringEncoding error:nil] ?: @"";
    [[before stringByAppendingFormat:@"%@ ", word] writeToFile:self.file atomically:YES encoding:NSUTF8StringEncoding error:nil];
}
- (void)mouseDown:(NSEvent *)event { [self add:@"click"]; }
- (void)keyDown:(NSEvent *)event { [self add:[@"key-" stringByAppendingString:event.characters]]; }
@end
@interface Ordinary : NSWindow
@end
@implementation Ordinary { BOOL focusable; }
- (BOOL)canBecomeKeyWindow { return YES; }
@end

@interface HoldPanel : NSPanel
@end
@implementation HoldPanel
- (void)sendEvent:(NSEvent *)event {
    if (event.type == NSEventTypeLeftMouseDown) [NSApp preventWindowOrdering];
    [super sendEvent:event];
}
@end

static void floating(NSString *kind, double seconds, NSString *file) {
    [NSApplication sharedApplication];
    NSApp.activationPolicy = [kind isEqual:@"accessory"] ? NSApplicationActivationPolicyAccessory : NSApplicationActivationPolicyRegular;
    NSArray *kinds = @[@"window", @"panel", @"swapped", @"late", @"hold", @"tag", @"keyed", @"accessory"];
    NSUInteger place = [kinds indexOfObject:kind];
    BOOL panel = place == 1, swapped = place > 1 && place < 6;
    NSWindow *window = [[(panel ? NSPanel.class : Ordinary.class) alloc]
        initWithContentRect:NSMakeRect(20 + 165 * (place % 6), 120 + 130 * (place / 6), 150, 90)
        styleMask:NSWindowStyleMaskTitled | (panel ? NSWindowStyleMaskNonactivatingPanel : 0) backing:NSBackingStoreBuffered defer:NO];
    window.releasedWhenClosed = NO;
    if (swapped) {
        if (class_getInstanceSize(NSPanel.class) > class_getInstanceSize(Ordinary.class)) {
            fprintf(stderr, "a panel is larger than a window here\n");
            exit(3);
        }
        object_setClass(window, [kind isEqual:@"hold"] ? HoldPanel.class : NSPanel.class);
        window.styleMask |= NSWindowStyleMaskNonactivatingPanel;
        SEL tag = NSSelectorFromString(@"_setPreventsActivation:");
        if ([kind isEqual:@"tag"] && [window respondsToSelector:tag]) ((void (*)(id, SEL, BOOL))objc_msgSend)(window, tag, YES);
    }
    if (panel || swapped) ((NSPanel *)window).becomesKeyOnlyIfNeeded = YES;
    window.title = [@"float " stringByAppendingString:kind];
    window.level = NSFloatingWindowLevel;
    window.hidesOnDeactivate = NO;
    window.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary;
    Float *view = [Float new];
    view.file = file;
    window.contentView = view;
    dispatch_async(dispatch_get_main_queue(), ^{
        if ([kind isEqual:@"window"] || [kind isEqual:@"accessory"]) [window orderFrontRegardless];
        else [window makeKeyAndOrderFront:nil];
        if ([kind isEqual:@"late"]) {
            window.styleMask &= ~NSWindowStyleMaskNonactivatingPanel;
            window.styleMask |= NSWindowStyleMaskNonactivatingPanel;
            [window orderOut:nil];
            [window orderFrontRegardless];
        }
    });
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(seconds * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ exit(0); });
    [NSApp run];
}

// How much of a window's inside is one single colour: 1 when nothing is drawn in it.
static double oneColour(CGImageRef image) {
    size_t w = CGImageGetWidth(image), h = CGImageGetHeight(image), side = 160;
    CGImageRef inside = CGImageCreateWithImageInRect(image, CGRectMake(w * 0.05, h * 0.08, w * 0.9, h * 0.86));
    NSMutableData *pixels = [NSMutableData dataWithLength:side * side * 4];
    CGColorSpaceRef space = CGColorSpaceCreateDeviceRGB();
    CGContextRef canvas = CGBitmapContextCreate(pixels.mutableBytes, side, side, 8, side * 4, space, (CGBitmapInfo)kCGImageAlphaNoneSkipLast);
    CGContextSetInterpolationQuality(canvas, kCGInterpolationNone);
    CGContextDrawImage(canvas, CGRectMake(0, 0, side, side), inside);
    NSCountedSet *colours = [NSCountedSet set];
    const uint8_t *at = pixels.bytes;
    for (size_t i = 0; i < side * side; i++, at += 4) [colours addObject:@((at[0] >> 4) << 8 | (at[1] >> 4) << 4 | at[2] >> 4)];
    NSUInteger most = 0;
    for (NSNumber *colour in colours) most = MAX(most, [colours countForObject:colour]);
    CGContextRelease(canvas);
    CGColorSpaceRelease(space);
    CGImageRelease(inside);
    return (double)most / (side * side);
}

static NSArray *frames(NSString *app, NSString *folder, double seconds) {
    // Out of the newer SDKs, still in the system; its replacement needs a stream and a permission of its own.
    CGImageRef (*picture)(CGDirectDisplayID, CGRect) = dlsym(RTLD_DEFAULT, "CGDisplayCreateImageForRect");
    NSMutableArray *out = [NSMutableArray array];
    [NSFileManager.defaultManager createDirectoryAtPath:folder withIntermediateDirectories:YES attributes:nil error:nil];
    double until = NSDate.date.timeIntervalSince1970 + seconds, kept = -1;
    while (picture && NSDate.date.timeIntervalSince1970 < until) {
        @autoreleasepool {
            NSDictionary *window = nil;
            for (NSDictionary *each in windows(NO))
                if ([each[@"app"] isEqual:app] && [each[@"w"] doubleValue] >= 700) { window = each; break; }
            if (!window) { usleep(4000); continue; }
            double at = NSDate.date.timeIntervalSince1970;
            CGImageRef image = picture(CGMainDisplayID(), CGRectMake([window[@"x"] doubleValue], [window[@"y"] doubleValue], [window[@"w"] doubleValue], [window[@"h"] doubleValue]));
            if (!image) continue;
            double share = oneColour(image);
            // The first few, and each one that looks different from the last one kept.
            if (out.count < 4 || fabs(share - kept) > 0.03) {
                kept = share;
                NSData *png = [[[NSBitmapImageRep alloc] initWithCGImage:image] representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
                [png writeToFile:[folder stringByAppendingFormat:@"/%03lu.png", (unsigned long)out.count] atomically:YES];
            }
            [out addObject:@{@"at": @(at), @"one_colour": @(share)}];
            CGImageRelease(image);
        }
    }
    return out;
}

/** The window with this number, if it is on screen, as often as the system answers: every change of its size, with
 *  0 by 0 for when it wasn't there. */
static NSDictionary *watched(int number, double seconds) {
    NSMutableArray *changes = [NSMutableArray array];
    NSArray *last = nil;
    int looks = 0, without = 0;
    double began = NSDate.date.timeIntervalSince1970;
    while (NSDate.date.timeIntervalSince1970 < began + seconds) {
        @autoreleasepool {
            NSArray *size = @[@0, @0];
            for (NSDictionary *each in windows(NO))
                if ([each[@"id"] intValue] == number) { size = @[each[@"w"], each[@"h"]]; break; }
            looks++;
            if ([size[0] doubleValue] == 0) without++;
            if (![size isEqual:last]) [changes addObject:@{@"at": @(NSDate.date.timeIntervalSince1970 - began), @"size": size}];
            last = size;
        }
        usleep(2000);
    }
    return @{@"looks": @(looks), @"without": @(without), @"changes": changes};
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        NSArray<NSString *> *args = NSProcessInfo.processInfo.arguments;
        NSString *job = argc > 1 ? args[1] : @"";
        if ([job isEqual:@"windows"]) say(windows([args containsObject:@"all"]));
        else if ([job isEqual:@"desktop"]) say(desktop());
        else if ([job isEqual:@"front"]) say(front());
        else if ([job isEqual:@"active"] && argc > 2) say(@{@"active": @([NSRunningApplication runningApplicationWithProcessIdentifier:args[2].intValue].active)});
        else if ([job isEqual:@"session"]) say(session());
        else if ([job isEqual:@"double-click-time"]) say(@{@"seconds": @(NSEvent.doubleClickInterval)});
        else if ([job isEqual:@"screens"]) say(screens());
        else if ([job isEqual:@"idle"]) say(@{@"seconds": @(CGEventSourceSecondsSinceLastEventType(
            kCGEventSourceStateHIDSystemState, kCGAnyInputEventType))});
        else if ([job isEqual:@"trusted"]) say(trusted(NO));
        else if ([job isEqual:@"held"]) {
            // The keys macOS takes for held down, by hardware and by everything together.
            NSMutableDictionary *out = [NSMutableDictionary dictionary];
            for (int which = 0; which < 2; which++) {
                CGEventFlags flags = CGEventSourceFlagsState(which ? kCGEventSourceStateCombinedSessionState : kCGEventSourceStateHIDSystemState);
                NSMutableArray *keys = [NSMutableArray array];
                if (flags & kCGEventFlagMaskCommand) [keys addObject:@"cmd"];
                if (flags & kCGEventFlagMaskControl) [keys addObject:@"ctrl"];
                if (flags & kCGEventFlagMaskAlternate) [keys addObject:@"alt"];
                if (flags & kCGEventFlagMaskShift) [keys addObject:@"shift"];
                out[which ? @"all" : @"hardware"] = keys;
            }
            say(out);
        }
        else if ([job isEqual:@"watched"] && argc > 3) say(watched(args[2].intValue, args[3].doubleValue));
        else if ([job isEqual:@"announce"] && argc > 2) [NSDistributedNotificationCenter.defaultCenter
            postNotificationName:args[2] object:nil userInfo:nil deliverImmediately:YES];
        else if ([job isEqual:@"float"] && argc > 4) floating(args[2], args[3].doubleValue, args[4]);
        else if ([job isEqual:@"frames"] && argc > 4) say(frames(args[2], args[3], args[4].doubleValue));
        else if ([job isEqual:@"trusted-out"] && argc > 2) {
            NSDictionary *answer = trusted([args containsObject:@"prompt"]);
            NSData *data = [NSJSONSerialization dataWithJSONObject:answer options:NSJSONWritingSortedKeys error:nil];
            [data writeToFile:args[2] atomically:YES];
            // Long enough for the system to put its prompt up on our behalf.
            sleep([args containsObject:@"prompt"] ? 6 : 1);
        } else if ([job isEqual:@"trusted-watch"] && argc > 4) {
            // Asks every second until the answer is the wanted one (1 or 0) or time is up, with a
            // run loop as a real app has.
            int second = 0;
            while ((AXIsProcessTrusted() ? 1 : 0) != args[4].intValue && second < args[3].intValue) {
                CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.1, false);
                usleep(900000);
                second++;
            }
            NSDictionary *answer = @{@"accessibility": @(AXIsProcessTrusted() ? YES : NO), @"seconds": @(second)};
            [[NSJSONSerialization dataWithJSONObject:answer options:NSJSONWritingSortedKeys error:nil] writeToFile:args[2] atomically:YES];
        } else if ([job isEqual:@"read"] && argc > 2) say(readWindow(args[2].intValue, [args containsObject:@"main"] ? kAXMainWindowAttribute : kAXFocusedWindowAttribute));
        else if ([job isEqual:@"press"] && argc > 3) say(pressNamed(args[2].intValue, args[3]));
        else if ([job isEqual:@"key"] && argc > 2) {
            CGEventFlags flags = 0;
            if ([args containsObject:@"cmd"]) flags |= kCGEventFlagMaskCommand;
            if ([args containsObject:@"ctrl"]) flags |= kCGEventFlagMaskControl;
            if ([args containsObject:@"alt"]) flags |= kCGEventFlagMaskAlternate;
            if ([args containsObject:@"shift"]) flags |= kCGEventFlagMaskShift;
            for (int down = 1; down >= 0; down--) {
                CGEventRef event = CGEventCreateKeyboardEvent(hardware(), (CGKeyCode)args[2].intValue, down);
                CGEventSetFlags(event, flags);
                CGEventPost(kCGHIDEventTap, event);
                CFRelease(event);
                usleep(60000);
            }
        } else if ([job isEqual:@"right-click"] && argc > 3) {
            CGPoint at = CGPointMake(args[2].doubleValue, args[3].doubleValue);
            mouse(kCGEventMouseMoved, at);
            mouse(kCGEventRightMouseDown, at);
            mouse(kCGEventRightMouseUp, at);
        } else if (([job isEqual:@"ctrl-click"] || [job isEqual:@"cmd-click"]) && argc > 3) {
            CGPoint at = CGPointMake(args[2].doubleValue, args[3].doubleValue);
            mouse(kCGEventMouseMoved, at);
            for (int down = 1; down >= 0; down--) {
                CGEventRef event = CGEventCreateMouseEvent(hardware(), down ? kCGEventLeftMouseDown : kCGEventLeftMouseUp, at, kCGMouseButtonLeft);
                CGEventSetFlags(event, [job isEqual:@"cmd-click"] ? kCGEventFlagMaskCommand : kCGEventFlagMaskControl);
                CGEventSetIntegerValueField(event, kCGMouseEventClickState, 1);
                CGEventPost(kCGHIDEventTap, event);
                CFRelease(event);
                usleep(80000);
            }
        } else if ([job isEqual:@"menu"] && argc > 4) {
            say(menuAt(args[2].intValue, CGPointMake(args[3].doubleValue, args[4].doubleValue), argc > 5 ? args[5] : nil));
        } else if ([job isEqual:@"item"] && argc > 3) {
            id app = CFBridgingRelease(AXUIElementCreateApplication(args[2].intValue)), found = nil;
            AXUIElementSetMessagingTimeout((__bridge AXUIElementRef)app, 2);
            for (id window in attribute((__bridge AXUIElementRef)app, kAXWindowsAttribute, nil))
                if ((found = item(window, args[3], 0))) break;
            say(found ?: @{});
        } else if ([job isEqual:@"drop"] && argc > 5) {
            // As a person drags a file: picked up, carried, held still over the place, let go.
            CGPoint from = CGPointMake(args[2].doubleValue, args[3].doubleValue), to = CGPointMake(args[4].doubleValue, args[5].doubleValue);
            mouse(kCGEventMouseMoved, from);
            mouse(kCGEventLeftMouseDown, from);
            usleep(300000);
            for (int part = 1; part <= 25; part++)
                mouse(kCGEventLeftMouseDragged, CGPointMake(from.x + (to.x - from.x) * part / 25, from.y + (to.y - from.y) * part / 25));
            for (int still = 0; still < 8; still++)
                mouse(kCGEventLeftMouseDragged, CGPointMake(to.x + still % 2, to.y));
            mouse(kCGEventLeftMouseUp, to);
        } else if ([job isEqual:@"double"] && argc > 4) {
            CGPoint at = CGPointMake(args[2].doubleValue, args[3].doubleValue);
            mouse(kCGEventMouseMoved, at);
            // The time is from the first press to the second.
            for (int count = 1; count <= 2; count++) {
                post(kCGEventLeftMouseDown, at, count);
                usleep(30000);
                post(kCGEventLeftMouseUp, at, count);
                if (count == 1) usleep((useconds_t)(args[4].doubleValue * 1e6) - 30000);
            }
        } else if ([job isEqual:@"drag"] && argc > 5) {
            CGPoint from = CGPointMake(args[2].doubleValue, args[3].doubleValue), to = CGPointMake(args[4].doubleValue, args[5].doubleValue);
            mouse(kCGEventMouseMoved, from);
            NSPoint began = NSEvent.mouseLocation;
            mouse(kCGEventLeftMouseDown, from);
            for (int part = 1; part <= 10; part++)
                mouse(kCGEventLeftMouseDragged, CGPointMake(from.x + (to.x - from.x) * part / 10, from.y + (to.y - from.y) * part / 10));
            mouse(kCGEventLeftMouseUp, to);
            // Where the pointer really was, from the top as windows are counted.
            NSPoint ended = NSEvent.mouseLocation;
            say(@{@"from": @[@(began.x), @(-began.y)], @"to": @[@(ended.x), @(-ended.y)]});
        } else if (([job isEqual:@"click"] || [job isEqual:@"move"]) && argc > 3) {
            CGPoint at = CGPointMake(args[2].doubleValue, args[3].doubleValue);
            mouse(kCGEventMouseMoved, at);
            if ([job isEqual:@"click"]) {
                mouse(kCGEventLeftMouseDown, at);
                if (argc > 4) usleep((useconds_t)(args[4].doubleValue * 1e6));
                mouse(kCGEventLeftMouseUp, at);
            }
        } else if ([job isEqual:@"stage"] && argc > 3) stage(args[2], args[3].doubleValue, [args containsObject:@"full"], [args containsObject:@"corner"], [args.lastObject hasPrefix:@"/"] ? args.lastObject : nil);
        else {
            fprintf(stderr, "look: unknown job\n");
            return 2;
        }
    }
    return 0;
}
