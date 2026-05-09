# II-Commons Native Apps

This folder is reserved for the cross-platform native client workstream.

The goal is to port the core web experience into native apps for:

- iOS and iPadOS
- macOS
- Android

The first native app should stay intentionally small:

- local chat sessions
- A2A streaming chat against the existing backend
- GitHub-flavored Markdown rendering with math support
- document metadata and markdown reading
- no login
- no BYOK/API-key UI

See [PORTING_PLAN.md](PORTING_PLAN.md) for the recommended architecture and
implementation phases.
