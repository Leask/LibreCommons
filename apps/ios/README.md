# II-Commons iOS Prototype

This is a native SwiftUI prototype for the II-Commons chat and document reader.

The app shell is native. WebView is used only inside `MarkdownContentView` to
render Markdown bodies with GitHub-style tables and math.

## Generate And Build

```bash
cd apps/ios
xcodegen generate
xcodebuild -project IICommons.xcodeproj \
  -scheme IICommons \
  -sdk iphonesimulator \
  CODE_SIGNING_ALLOWED=NO \
  build
```

To run the prototype from the command line, boot a simulator, install the
`Debug-iphonesimulator/IICommons.app` bundle from DerivedData, and launch
`art.kalos.IICommons`.

## Test

```bash
cd apps/ios
xcodebuild test -project IICommons.xcodeproj \
  -scheme IICommons \
  -destination 'id=<booted-simulator-id>' \
  CODE_SIGNING_ALLOWED=NO
```

## Current Scope

- Local chat sessions using `UserDefaults`.
- Streaming chat through `/api/a2a/`.
- Document metadata and markdown fetch through `/api/meta/{id}` and
  `/api/markdown/json/{id}`.
- Native SwiftUI layout for chat/session/document shell.
- Liquid Glass-style surfaces on iOS 26+, with material fallback on older iOS.

No login, BYOK, dashboard, or account settings are included in this prototype.
