#import <Foundation/Foundation.h>
#import <AppKit/AppKit.h>
#include <string.h>
#include <stdlib.h>

extern "C" {

    // Launches an application by name (e.g. "Safari"). Returns 1 on success, 0 on failure.
    int native_open_app(const char* appName) {
        @autoreleasepool {
            if (!appName) return 0;
            NSString *name = [NSString stringWithUTF8String:appName];
            NSWorkspace *workspace = [NSWorkspace sharedWorkspace];
            BOOL success = [workspace launchApplication:name];
            return success ? 1 : 0;
        }
    }

    // Checks if an application is currently running. Returns 1 if running, 0 if not.
    int native_is_app_running(const char* appName) {
        @autoreleasepool {
            if (!appName) return 0;
            NSString *name = [NSString stringWithUTF8String:appName];
            NSWorkspace *workspace = [NSWorkspace sharedWorkspace];
            NSArray<NSRunningApplication *> *apps = [workspace runningApplications];
            
            for (NSRunningApplication *app in apps) {
                if ([app.localizedName.lowercaseString isEqualToString:name.lowercaseString]) {
                    return 1;
                }
            }
            return 0;
        }
    }

    // Opens a URL using the default browser. Returns 1 on success, 0 on failure.
    int native_open_url(const char* urlString) {
        @autoreleasepool {
            if (!urlString) return 0;
            NSString *str = [NSString stringWithUTF8String:urlString];
            NSURL *url = [NSURL URLWithString:str];
            if (!url) return 0;
            NSWorkspace *workspace = [NSWorkspace sharedWorkspace];
            BOOL success = [workspace openURL:url];
            return success ? 1 : 0;
        }
    }

}
