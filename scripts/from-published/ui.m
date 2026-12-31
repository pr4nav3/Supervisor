// Uses an app the way VoiceOver does: its controls by name, through Accessibility. The published
// build has no automation hook, and a Mac's webview has no debugging port.
//   ui PID tree
//   ui PID press NAME        the last control of that name (a dialog's comes after the page's)
//   ui PID click NAME        with the mouse, as a hand would
//   ui PID type NAME TEXT    focuses it, selects what is there, types
#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>

static id get(id element, NSString *name) {
    CFTypeRef value = NULL;
    return AXUIElementCopyAttributeValue((__bridge AXUIElementRef)element, (__bridge CFStringRef)name, &value) == kAXErrorSuccess ? CFBridgingRelease(value) : nil;
}

static NSString *words(id element) {
    for (NSString *key in @[@"AXTitle", @"AXDescription"]) {
        id said = get(element, key);
        if ([said isKindOfClass:NSString.class] && [said length]) return said;
    }
    id label = get(element, @"AXTitleUIElement");
    if (label) {
        id said = get(label, @"AXValue") ?: get(label, @"AXTitle");
        if ([said isKindOfClass:NSString.class] && [said length]) return said;
        for (id child in get(label, @"AXChildren") ?: @[]) {
            said = get(child, @"AXValue");
            if ([said isKindOfClass:NSString.class] && [said length]) return said;
        }
    }
    return @"";
}

static void key(CGKeyCode code, CGEventFlags flags, NSString *text) {
    for (int down = 1; down >= 0; down--) {
        CGEventRef event = CGEventCreateKeyboardEvent(NULL, code, down);
        CGEventSetFlags(event, flags);
        if (text) {
            UniChar letter = [text characterAtIndex:0];
            CGEventKeyboardSetUnicodeString(event, 1, &letter);
        }
        CGEventPost(kCGHIDEventTap, event);
        CFRelease(event);
        usleep(15000);
    }
}

int main(int count, char **arguments) {
    @autoreleasepool {
        if (count < 3) return 2;
        pid_t pid = atoi(arguments[1]);
        NSString *verb = @(arguments[2]), *name = count > 3 ? @(arguments[3]) : @"", *text = count > 4 ? @(arguments[4]) : @"";
        if ([verb isEqual:@"top"]) {  // ui 0 top: whose ordinary window lies on top
            NSArray *windows = CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID));
            for (NSDictionary *window in windows) {
                if ([window[(id)kCGWindowLayer] intValue] == 0) { printf("%s\n", [window[(id)kCGWindowOwnerName] UTF8String]); return 0; }
            }
            return 8;
        }
        if ([verb isEqual:@"windows"]) {  // ui 0 windows: every window on screen, front to back, with its place
            NSArray *windows = CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, kCGNullWindowID));
            for (NSDictionary *window in windows) {
                CGRect at = CGRectZero;
                CGRectMakeWithDictionaryRepresentation((__bridge CFDictionaryRef)window[(id)kCGWindowBounds], &at);
                printf("%s #%d layer %d: %.0f,%.0f %.0fx%.0f\n", [window[(id)kCGWindowOwnerName] UTF8String], [window[(id)kCGWindowNumber] intValue],
                       [window[(id)kCGWindowLayer] intValue], at.origin.x, at.origin.y, at.size.width, at.size.height);
            }
            NSRunningApplication *front = NSWorkspace.sharedWorkspace.frontmostApplication;
            printf("in front: %s\n", front.localizedName.UTF8String);
            return 0;
        }
        if ([verb isEqual:@"screen"]) {  // ui 0 screen X Y: a click at a place on the screen
            CGPoint at = CGPointMake(name.doubleValue, text.doubleValue);
            CGEventType steps[] = {kCGEventMouseMoved, kCGEventLeftMouseDown, kCGEventLeftMouseUp};
            for (int step = 0; step < 3; step++) {
                CGEventRef event = CGEventCreateMouseEvent(NULL, steps[step], at, kCGMouseButtonLeft);
                if (step) CGEventSetIntegerValueField(event, kCGMouseEventClickState, 1);
                CGEventPost(kCGHIDEventTap, event);
                CFRelease(event);
                usleep(80000);
            }
            return 0;
        }
        if (!AXIsProcessTrusted()) { printf("not trusted for Accessibility\n"); return 6; }
        if ([verb isEqual:@"at"]) {  // ui PID at X Y HEIGHT: the mouse, at a place in the page, which is HEIGHT high
            // The page's own window.screenX and outerHeight are 0 in this webview; the window says where it is.
            NSArray *windows = get((__bridge id)AXUIElementCreateApplication(pid), @"AXWindows");
            double height = count > 5 ? atof(arguments[5]) : 0;
            CGPoint at = CGPointZero;
            CGSize size = CGSizeZero;
            BOOL found = NO;
            for (id window in windows) {
                id place = get(window, @"AXPosition"), room = get(window, @"AXSize");
                if (!place || !room) continue;
                AXValueGetValue((__bridge AXValueRef)place, kAXValueCGPointType, &at);
                AXValueGetValue((__bridge AXValueRef)room, kAXValueCGSizeType, &size);
                if (size.height >= height && size.height < height + 60) { found = YES; break; }  // the page and a title bar
            }
            if (!found) { printf("no window for a page %.0f high among %lu\n", height, (unsigned long)windows.count); return 7; }
            at.x += name.doubleValue;
            at.y += size.height - height + text.doubleValue;
            CGEventType steps[] = {kCGEventMouseMoved, kCGEventLeftMouseDown, kCGEventLeftMouseUp};
            for (int step = 0; step < 3; step++) {
                CGEventRef event = CGEventCreateMouseEvent(NULL, steps[step], at, kCGMouseButtonLeft);
                if (step) CGEventSetIntegerValueField(event, kCGMouseEventClickState, 1);
                CGEventPost(kCGHIDEventTap, event);
                CFRelease(event);
                usleep(80000);
            }
            printf("clicked at %.0f, %.0f\n", at.x, at.y);
            return 0;
        }
        AXUIElementRef app = AXUIElementCreateApplication(pid);
        AXUIElementSetMessagingTimeout(app, 5);
        NSMutableArray *stack = [NSMutableArray arrayWithArray:[[get((__bridge id)app, @"AXWindows") ?: @[] reverseObjectEnumerator] allObjects]];
        NSArray *controls = @[@"AXButton", @"AXCheckBox", @"AXTextField", @"AXTextArea", @"AXPopUpButton", @"AXRadioButton", @"AXLink"];
        id last = nil;
        for (int seen = 0; stack.count && seen < 6000; seen++) {  // in the page's order
            id element = stack.lastObject;
            [stack removeLastObject];
            NSString *role = get(element, @"AXRole") ?: @"", *said = words(element);
            id value = get(element, @"AXValue");
            if ([verb isEqual:@"tree"]) {
                if (said.length || value) printf("%s: %s%s%s\n", role.UTF8String, said.UTF8String, value ? " = " : "", value ? [[value description] UTF8String] : "");
            } else if ([controls containsObject:role] && [said caseInsensitiveCompare:name] == NSOrderedSame) {
                last = element;
            }
            NSArray *children = get(element, @"AXChildren");
            if ([children isKindOfClass:NSArray.class]) [stack addObjectsFromArray:children.reverseObjectEnumerator.allObjects];
        }
        if ([verb isEqual:@"tree"]) return 0;
        if (!last) { printf("no control named '%s'\n", name.UTF8String); return 3; }
        AXUIElementRef found = (__bridge AXUIElementRef)last;
        if ([verb isEqual:@"press"]) {
            AXError error = AXUIElementPerformAction(found, kAXPressAction);
            printf("pressed, %d\n", error);
            return error ? 4 : 0;
        }
        [[NSRunningApplication runningApplicationWithProcessIdentifier:pid] activateWithOptions:0];
        if ([verb isEqual:@"click"]) {  // with the mouse, as a hand would
            AXUIElementPerformAction(found, CFSTR("AXScrollToVisible"));
            usleep(500000);
            CGPoint at = CGPointZero;
            CGSize size = CGSizeZero;
            id place = get(last, @"AXPosition"), room = get(last, @"AXSize");
            if (!place || !room) return 7;
            AXValueGetValue((__bridge AXValueRef)place, kAXValueCGPointType, &at);
            AXValueGetValue((__bridge AXValueRef)room, kAXValueCGSizeType, &size);
            at.x += size.width / 2;
            at.y += size.height / 2;
            CGEventType steps[] = {kCGEventMouseMoved, kCGEventLeftMouseDown, kCGEventLeftMouseUp};
            for (int step = 0; step < 3; step++) {
                CGEventRef event = CGEventCreateMouseEvent(NULL, steps[step], at, kCGMouseButtonLeft);
                if (step) CGEventSetIntegerValueField(event, kCGMouseEventClickState, 1);
                CGEventPost(kCGHIDEventTap, event);
                CFRelease(event);
                usleep(80000);
            }
            printf("clicked at %.0f, %.0f\n", at.x, at.y);
            return 0;
        }
        usleep(300000);
        AXUIElementSetAttributeValue(found, kAXFocusedAttribute, kCFBooleanTrue);
        usleep(300000);
        key(0, kCGEventFlagMaskCommand, nil);  // Cmd-A
        for (NSUInteger at = 0; at < text.length; at++) key(49, 0, [text substringWithRange:NSMakeRange(at, 1)]);
        usleep(300000);
        id now = get(last, @"AXValue");
        printf("now '%s'\n", [[now description] UTF8String]);
        return [now isEqual:text] ? 0 : 5;
    }
}
