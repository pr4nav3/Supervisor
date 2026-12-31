// Sends one app the quit event macOS sends, with or without the reason a log out gives.
//   ask_quit PID none|logo|rlgo|rest|shut|quia
#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>

int main(int argc, char **argv) {
    @autoreleasepool {
        NSAppleEventDescriptor *to = [NSAppleEventDescriptor descriptorWithProcessIdentifier:atoi(argv[1])];
        NSAppleEventDescriptor *event = [NSAppleEventDescriptor appleEventWithEventClass:kCoreEventClass
            eventID:kAEQuitApplication targetDescriptor:to returnID:kAutoGenerateReturnID transactionID:kAnyTransactionID];
        if (strcmp(argv[2], "none")) {
            const unsigned char *c = (const unsigned char *)argv[2];
            OSType why = (OSType)c[0] << 24 | (OSType)c[1] << 16 | (OSType)c[2] << 8 | c[3];
            [event setAttributeDescriptor:[NSAppleEventDescriptor descriptorWithEnumCode:why] forKeyword:kAEQuitReason];
        }
        NSError *error = nil;
        NSDate *began = NSDate.date;
        NSAppleEventDescriptor *reply = [event sendEventWithOptions:NSAppleEventSendWaitForReply | NSAppleEventSendNeverInteract
                                                            timeout:20 error:&error];
        printf("{\"seconds\": %.2f, \"answered\": %s, \"send_error\": %ld, \"reply_error\": %d, \"reason_key\": \"%c%c%c%c\"}\n",
               -began.timeIntervalSinceNow, reply ? "true" : "false", (long)error.code,
               [reply paramDescriptorForKeyword:keyErrorNumber].int32Value,
               (char)(kAEQuitReason >> 24), (char)(kAEQuitReason >> 16), (char)(kAEQuitReason >> 8), (char)kAEQuitReason);
    }
    return 0;
}
