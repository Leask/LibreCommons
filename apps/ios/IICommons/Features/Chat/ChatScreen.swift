import SwiftUI

struct ChatScreen: View {
    @ObservedObject var store: ChatStore
    var openDocument: (String) -> Void

    var body: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 16) {
                        if store.messages.isEmpty {
                            WelcomePanel { prompt in
                                store.send(prompt)
                            }
                            .padding(.top, 40)
                        }

                        ForEach(store.messages) { message in
                            MessageBubble(
                                message: message,
                                openDocument: openDocument
                            )
                            .id(message.id)
                        }

                        if let status = store.statusText {
                            Text(status)
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        }
                    }
                    .padding(.horizontal, 18)
                    .padding(.vertical, 20)
                }
                .onChange(of: store.messages.count) {
                    guard let last = store.messages.last else {
                        return
                    }
                    withAnimation(.snappy) {
                        proxy.scrollTo(last.id, anchor: .bottom)
                    }
                }
            }

            ChatInputBar(store: store)
                .padding(.horizontal, 14)
                .padding(.bottom, 12)
        }
        .navigationTitle("Research Chat")
        .toolbarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    store.startNewChat()
                } label: {
                    Image(systemName: "square.and.pencil")
                }
                .accessibilityLabel("New chat")
            }
        }
    }
}

private struct WelcomePanel: View {
    var send: (String) -> Void

    private let prompts = [
        "Find recent PubMed papers about microglial inflammation.",
        "Show arXiv papers on CUDA graph neural network optimization.",
        "Summarize California workplace heat illness policy.",
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 6) {
                Text("II-Commons")
                    .font(.largeTitle.bold())
                Text("Ask across arXiv, PubMed, and public policy corpora.")
                    .font(.body)
                    .foregroundStyle(.secondary)
            }

            ForEach(prompts, id: \.self) { prompt in
                Button {
                    send(prompt)
                } label: {
                    Label(prompt, systemImage: "sparkle.magnifyingglass")
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(14)
                }
                .buttonStyle(.plain)
                .commonsGlass(cornerRadius: 18, interactive: true)
            }
        }
        .frame(maxWidth: 720, alignment: .leading)
    }
}

private struct ChatInputBar: View {
    @ObservedObject var store: ChatStore
    @FocusState private var focused: Bool

    var body: some View {
        HStack(alignment: .bottom, spacing: 10) {
            TextField("Ask II-Commons", text: $store.input, axis: .vertical)
                .lineLimit(1...5)
                .textFieldStyle(.plain)
                .focused($focused)
                .padding(.horizontal, 16)
                .padding(.vertical, 13)

            Button {
                store.sendCurrentInput()
            } label: {
                Image(systemName: "arrow.up")
                    .font(.headline)
                    .frame(width: 38, height: 38)
                    .background(.tint, in: Circle())
                    .foregroundStyle(.white)
            }
            .disabled(store.input.trimmingCharacters(
                in: .whitespacesAndNewlines
            ).isEmpty || store.isSending)
            .accessibilityLabel("Send")
        }
        .padding(8)
        .commonsGlass(cornerRadius: 28, interactive: true)
    }
}
