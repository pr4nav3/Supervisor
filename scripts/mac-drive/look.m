// What the macOS check driver needs from the system, one word per job; prints JSON.
//   clang -fobjc-arc -framework Cocoa -framework ApplicationServices -o look look.m
//   look windows              every window on the visible Space, front to back
//   look front                the app in front
//   look session              the login session: on the console, locked
//   look screens              displays, usable areas, asleep or not
//   look trusted              what this process may do (Accessibility, screen, posting events)
//   look trusted-out FILE [prompt]   the same into a file, for a copy bundled as an app
//   look read PID             role, title and address of that app's focused window
//   look key CODE [cmd] [ctrl] [alt] [shift]
//   look click X Y | look move X Y
//   look stage TITLE SECONDS [full]  a plain window of its own, full screen if asked
// Objective-C for the reason given in ../mac-ui-check/webkit-eval.m.
#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>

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

static NSArray *windows(void) {
    NSArray *list = CFBridgingRelease(CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID));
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
            @"x": bounds[@"X"], @"y": bounds[@"Y"], @"w": bounds[@"Width"], @"h": bounds[@"Height"],
        }];
    }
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
static NSDictionary *readWindow(pid_t pid) {
    AXUIElementRef app = AXUIElementCreateApplication(pid);
    AXUIElementSetMessagingTimeout(app, 2);
    AXUIElementSetAttributeValue(app, CFSTR("AXManualAccessibility"), kCFBooleanTrue);
    AXError error = 0;
    id window = attribute(app, kAXFocusedWindowAttribute, &error);
    if (!window) return @{@"error": @(error), @"at": @"AXFocusedWindow"};
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    out[@"title"] = attribute((__bridge AXUIElementRef)window, kAXTitleAttribute, nil) ?: @"";
    out[@"fullscreen"] = attribute((__bridge AXUIElementRef)window, CFSTR("AXFullScreen"), nil) ?: @NO;
    NSMutableArray *queue = [NSMutableArray arrayWithObject:window];
    for (int seen = 0; queue.count && seen < 800; seen++) {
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

// Input as the hardware would make it: the app tells a person who is away by hardware input.
static CGEventSourceRef hardware(void) {
    static CGEventSourceRef source;
    if (!source) source = CGEventSourceCreate(kCGEventSourceStateHIDSystemState);
    return source;
}

static void mouse(CGEventType type, CGPoint at) {
    CGEventRef event = CGEventCreateMouseEvent(hardware(), type, at, kCGMouseButtonLeft);
    CGEventPost(kCGHIDEventTap, event);
    CFRelease(event);
    usleep(80000);
}

static void stage(NSString *title, double seconds, BOOL full, NSString *typed) {
    [NSApplication sharedApplication];
    NSApp.activationPolicy = NSApplicationActivationPolicyRegular;
    NSWindow *window = [[NSWindow alloc] initWithContentRect:NSMakeRect(80, 120, 760, 480)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable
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
    // Cmd-W closes the window and leaves the app running, as in most Mac apps.
    NSMenu *bar = [NSMenu new], *file = [[NSMenu alloc] initWithTitle:@"File"];
    [bar addItemWithTitle:@"Neutral" action:nil keyEquivalent:@""].submenu = [NSMenu new];
    [bar addItemWithTitle:@"File" action:nil keyEquivalent:@""].submenu = file;
    [file addItemWithTitle:@"Close" action:@selector(performClose:) keyEquivalent:@"w"];
    NSApp.mainMenu = bar;
    dispatch_async(dispatch_get_main_queue(), ^{
        [window makeKeyAndOrderFront:nil];
        [window makeFirstResponder:text];
        [NSApp activateIgnoringOtherApps:YES];
        if (full) [window toggleFullScreen:nil];
    });
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(seconds * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ exit(0); });
    [NSApp run];
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        NSArray<NSString *> *args = NSProcessInfo.processInfo.arguments;
        NSString *job = argc > 1 ? args[1] : @"";
        if ([job isEqual:@"windows"]) say(windows());
        else if ([job isEqual:@"front"]) say(front());
        else if ([job isEqual:@"session"]) say(session());
        else if ([job isEqual:@"screens"]) say(screens());
        else if ([job isEqual:@"idle"]) say(@{@"seconds": @(CGEventSourceSecondsSinceLastEventType(
            kCGEventSourceStateHIDSystemState, kCGAnyInputEventType))});
        else if ([job isEqual:@"trusted"]) say(trusted(NO));
        else if ([job isEqual:@"trusted-out"] && argc > 2) {
            NSDictionary *answer = trusted([args containsObject:@"prompt"]);
            NSData *data = [NSJSONSerialization dataWithJSONObject:answer options:NSJSONWritingSortedKeys error:nil];
            [data writeToFile:args[2] atomically:YES];
            // Long enough for the system to put its prompt up on our behalf.
            sleep([args containsObject:@"prompt"] ? 6 : 1);
        } else if ([job isEqual:@"trusted-watch"] && argc > 3) {
            // Asks every second until allowed or out of time, with a run loop as a real app has.
            int second = 0;
            while (!AXIsProcessTrusted() && second < args[3].intValue) {
                CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.1, false);
                usleep(900000);
                second++;
            }
            NSDictionary *answer = @{@"accessibility": @(AXIsProcessTrusted() ? YES : NO), @"seconds": @(second)};
            [[NSJSONSerialization dataWithJSONObject:answer options:NSJSONWritingSortedKeys error:nil] writeToFile:args[2] atomically:YES];
        } else if ([job isEqual:@"read"] && argc > 2) say(readWindow(args[2].intValue));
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
        } else if (([job isEqual:@"click"] || [job isEqual:@"move"]) && argc > 3) {
            CGPoint at = CGPointMake(args[2].doubleValue, args[3].doubleValue);
            mouse(kCGEventMouseMoved, at);
            if ([job isEqual:@"click"]) {
                mouse(kCGEventLeftMouseDown, at);
                mouse(kCGEventLeftMouseUp, at);
            }
        } else if ([job isEqual:@"stage"] && argc > 3) stage(args[2], args[3].doubleValue, [args containsObject:@"full"], [args.lastObject hasPrefix:@"/"] ? args.lastObject : nil);
        else {
            fprintf(stderr, "look: unknown job\n");
            return 2;
        }
    }
    return 0;
}
