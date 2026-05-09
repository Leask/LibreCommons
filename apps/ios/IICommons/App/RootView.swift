import SwiftUI

struct RootView: View {
    @Environment(\.horizontalSizeClass) private var horizontalSizeClass

    @StateObject private var store = ChatStore()
    @State private var path = NavigationPath()
    @State private var showingSessions = false

    var body: some View {
        if horizontalSizeClass == .compact {
            compactLayout
        } else {
            regularLayout
        }
    }

    private var compactLayout: some View {
        NavigationStack(path: $path) {
            ChatScreen(
                store: store,
                openDocument: openDocument
            )
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        showingSessions = true
                    } label: {
                        Image(systemName: "sidebar.left")
                    }
                    .accessibilityLabel("Show sessions")
                }
            }
            .navigationDestination(for: DocumentRoute.self) { route in
                DocumentReaderScreen(identifier: route.identifier)
            }
            .sheet(isPresented: $showingSessions) {
                NavigationStack {
                    SessionSidebar(
                        store: store,
                        onSelect: { showingSessions = false }
                    )
                    .navigationTitle("Sessions")
                    .toolbar {
                        ToolbarItem(placement: .topBarTrailing) {
                            Button("Done") {
                                showingSessions = false
                            }
                        }
                    }
                }
            }
        }
    }

    private var regularLayout: some View {
        NavigationSplitView {
            SessionSidebar(store: store)
        } detail: {
            NavigationStack(path: $path) {
                ChatScreen(
                    store: store,
                    openDocument: openDocument
                )
                .navigationDestination(for: DocumentRoute.self) { route in
                    DocumentReaderScreen(identifier: route.identifier)
                }
            }
        }
    }

    private func openDocument(_ identifier: String) {
        path.append(DocumentRoute(identifier: identifier))
    }
}

struct DocumentRoute: Hashable {
    let identifier: String
}
