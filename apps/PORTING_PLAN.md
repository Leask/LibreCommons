# Native App Porting Plan

## Recommendation

Use native UI per platform with a shared Kotlin Multiplatform core:

- Apple app: SwiftUI universal app for iOS, iPadOS, and macOS.
- Android app: Jetpack Compose with Material 3 and dynamic color.
- Shared core: Kotlin Multiplatform for API contracts, session models,
  identifier helpers, A2A/SSE parsing, and persistence abstractions.

This is not the lowest-effort option, but it is the best fit for the product
requirement: modern native UI on each platform while still sharing the logic
that tends to drift.

## Why Not A Single Cross-Platform UI

Flutter, React Native, .NET MAUI, and Compose Multiplatform can reduce UI
duplication, but they are weaker fits for this project right now:

- Apple Liquid Glass is a SwiftUI-first system feature. A single cross-platform
  UI layer would either miss it or require custom approximations.
- Android Material 3 and dynamic color are best supported directly through
  Jetpack Compose.
- The app shell should feel native: sidebars, split views, toolbars, keyboard
  behavior, text selection, sheets, and scroll physics matter for a reading and
  research workflow.

The recommended compromise is to share state, networking, parsing, and storage
logic, but keep UI native. Web rendering should be limited to markdown and
math content panes, not the application shell.

## Web Features To Port

Current web entry points reviewed:

- `web/app/page.tsx`
- `web/app/search/AgentClient.tsx`
- `web/app/search/hooks/useAgentSessions.ts`
- `web/app/search/hooks/useA2AStream.ts`
- `web/app/search/components/MessageList.tsx`
- `web/app/search/components/SearchInputArea.tsx`
- `web/app/search/components/SessionsList.tsx`
- `web/app/documents/[identifier]/page.tsx`
- `web/app/documents/components/DocumentView.tsx`
- `web/lib/api.ts`

Required behavior:

- Store recent sessions locally.
- Create a session lazily on first send.
- Switch sessions and load server history from `/api/session/{session_id}`.
- Send user messages through `/api/a2a/`.
- Parse A2A streaming events:
  - `statusUpdate`
  - `artifactUpdate` with `artifactId == "answer"`
  - final `message` or `task.status.message`
- Ignore internal tool/reasoning status in the main answer by default, but keep
  a compact optional status area available for later.
- Render assistant and user messages as Markdown.
- Convert unified document IDs into document-reader links.
- Open a document reader for unified IDs.
- Fetch metadata from `/api/meta/{identifier}`.
- Fetch markdown from `/api/markdown/json/{identifier}`.
- Optionally open the source URL and PDF URL when present.

## App Structure

Proposed repository layout:

```text
apps/
  README.md
  PORTING_PLAN.md
  commons-native/
    shared/
      build.gradle.kts
      src/commonMain/kotlin/...
      src/commonTest/kotlin/...
    android/
      build.gradle.kts
      src/main/kotlin/...
    apple/
      Commons.xcodeproj
      Commons/
        App/
        Features/Chat/
        Features/Documents/
        Design/
```

The `shared` module should expose a small API surface:

- `ApiClient`
- `A2AStreamClient`
- `A2AEventParser`
- `SessionRepository`
- `DocumentReferenceParser`
- `DocumentApi`
- shared DTOs for messages, sessions, document meta, and markdown payloads

Platform UI owns presentation state and native controls.

## Apple UI Plan

Use SwiftUI.

Targets:

- iOS
- iPadOS
- macOS

Main structure:

- iPhone: chat-first navigation stack with a session drawer/sheet.
- iPad/macOS: `NavigationSplitView` with session sidebar and chat detail.
- Document reader opens as a pushed detail on iPhone and split/detail pane on
  iPad/macOS.

Design:

- Use standard SwiftUI controls first.
- Use system sidebars, toolbars, sheets, and text inputs.
- On iOS/macOS versions with Liquid Glass, use native glass APIs for the input
  surface, toolbar controls, and floating reader actions.
- Provide material fallback for older OS versions.

## Android UI Plan

Use Kotlin and Jetpack Compose.

Main structure:

- Phone: chat screen with modal navigation drawer for sessions.
- Tablet/foldable: adaptive two-pane layout with session list and chat.
- Document reader as a separate destination, with top app bar and source/PDF
  actions.

Design:

- Use Material 3 components.
- Enable dynamic color when available.
- Prefer standard top app bars, navigation drawer, list items, text fields, and
  buttons over custom chrome.

## Markdown And Math Rendering

The UI shell should be native. Markdown content needs a pragmatic renderer:

1. First implementation:
   - Use a shared sanitized HTML markdown renderer for document bodies and
     complex assistant messages.
   - Render it in `WKWebView` on Apple and `WebView` on Android.
   - Use GitHub-flavored Markdown plus KaTeX-compatible math.
2. Native optimization pass:
   - Render simple messages with native text/layout.
   - Fall back to web rendering only for tables, raw HTML, and formulas.

This keeps correctness high for GFM tables, links, code blocks, and formulas
without delaying the native shell.

## Phase Plan

### Phase 1: Thin Native Client

- Create app skeletons.
- Configure shared API base URL.
- Implement local session list.
- Implement A2A streaming chat.
- Implement markdown message rendering.
- Implement document ID link detection.
- Implement document reader with meta and markdown.

Acceptance:

- Send a message and receive streamed answer chunks.
- Kill and reopen app; local sessions remain.
- Switch a previous session and reload backend history.
- Tap `arXiv:...`, `PMCID:...`, `PMID:...`, `DOI:...`, or `Policy:...` and open
  reader.
- Document reader displays metadata and markdown.

### Phase 2: Native Polish

- Add Apple Liquid Glass surfaces where supported.
- Add Android Material 3 dynamic color.
- Improve iPad/macOS split-view behavior.
- Improve keyboard shortcuts and focus.
- Add copy/share/open-source actions.
- Add reader typography controls.

Acceptance:

- iPad and Mac use split layouts naturally.
- Android uses Material 3 dynamic colors.
- Long markdown documents scroll smoothly.
- Tables and formulas render correctly.

### Phase 3: Robustness

- Add offline local session cache.
- Add retry/resume for interrupted A2A streams.
- Add markdown renderer caching.
- Add smoke tests for shared A2A parser and API DTOs.
- Add UI snapshot or golden tests where platform tooling supports it.

## Current iOS Prototype Milestone

The first concrete implementation milestone starts with `apps/ios`:

1. Add a SwiftUI iOS/iPadOS app shell.
2. Port session persistence, A2A streaming, and document reading.
3. Keep markdown and formula rendering inside a focused `WKWebView` content
   component.
4. Keep API DTOs, A2A parsing, identifier parsing, and persistence isolated in
   `Core/` so they can later move into Kotlin Multiplatform or another shared
   module without rewriting the UI.
5. Validate the app with `xcodegen generate` and `xcodebuild`.

After the iOS prototype is stable, the shared protocol code can be extracted
for Android and macOS without changing the external app behavior.
