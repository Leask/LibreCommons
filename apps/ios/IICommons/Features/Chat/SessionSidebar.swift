import SwiftUI

struct SessionSidebar: View {
    @ObservedObject var store: ChatStore
    var onSelect: (() -> Void)?

    var body: some View {
        List(selection: $store.activeSessionId) {
            Section {
                Button {
                    store.startNewChat()
                    onSelect?()
                } label: {
                    Label("New Chat", systemImage: "square.and.pencil")
                }
            }

            Section("Recent conversations") {
                if store.sessions.isEmpty {
                    Text("Start a conversation to see it here.")
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(store.sessions) { session in
                        Button {
                            store.select(session)
                            onSelect?()
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(session.title)
                                    .font(.body)
                                    .lineLimit(2)
                                Text(session.touchedAt, style: .relative)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .swipeActions {
                            Button(role: .destructive) {
                                store.delete(session)
                            } label: {
                                Label("Delete", systemImage: "trash")
                            }
                        }
                    }
                }
            }
        }
        .navigationTitle("II-Commons")
    }
}
