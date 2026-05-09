import Foundation
import SwiftUI

@MainActor
final class ChatStore: ObservableObject {
    @Published var sessions: [ChatSession]
    @Published var activeSessionId: String?
    @Published var messages: [ChatMessage] = []
    @Published var input: String = ""
    @Published var isSending = false
    @Published var statusText: String?

    private let api: APIClient
    private let sessionStore = SessionStore()

    init(api: APIClient = APIClient()) {
        self.api = api
        self.sessions = sessionStore.load()
        self.activeSessionId = sessions.first?.id
    }

    func startNewChat() {
        activeSessionId = nil
        messages = []
        input = ""
        statusText = nil
    }

    func select(_ session: ChatSession) {
        activeSessionId = session.id
        messages = []
        statusText = "Loading conversation..."
        Task {
            do {
                messages = try await api.fetchSession(id: session.id)
                statusText = nil
            } catch {
                statusText = error.localizedDescription
            }
        }
    }

    func delete(_ session: ChatSession) {
        sessions.removeAll { $0.id == session.id }
        sessionStore.save(sessions)
        if activeSessionId == session.id {
            startNewChat()
        }
    }

    func sendCurrentInput() {
        let text = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !isSending else {
            return
        }
        input = ""
        send(text)
    }

    func send(_ text: String) {
        let sessionId = ensureSession()
        let userMessage = ChatMessage(
            id: UUID().uuidString,
            role: .user,
            content: text,
            createdAt: Date()
        )
        let assistantId = UUID().uuidString
        let assistant = ChatMessage(
            id: assistantId,
            role: .assistant,
            content: "Processing...",
            createdAt: Date()
        )
        messages.append(userMessage)
        messages.append(assistant)
        isSending = true
        statusText = nil
        touchSession(id: sessionId, title: titleCandidate(from: text))

        Task {
            do {
                for try await chunk in api.streamA2A(
                    message: text,
                    contextId: sessionId
                ) {
                    apply(chunk, to: assistantId)
                }
            } catch {
                replaceAssistant(
                    id: assistantId,
                    content: error.localizedDescription
                )
            }
            isSending = false
        }
    }

    private func ensureSession() -> String {
        if let activeSessionId {
            return activeSessionId
        }
        let id = UUID().uuidString
        activeSessionId = id
        let session = ChatSession(
            id: id,
            title: "New conversation",
            touchedAt: Date()
        )
        sessions.insert(session, at: 0)
        sessionStore.save(sessions)
        return id
    }

    private func touchSession(id: String, title: String?) {
        if let index = sessions.firstIndex(where: { $0.id == id }) {
            sessions[index].touchedAt = Date()
            if let title, sessions[index].title == "New conversation" {
                sessions[index].title = title
            }
        }
        sessions.sort { $0.touchedAt > $1.touchedAt }
        sessionStore.save(sessions)
    }

    private func titleCandidate(from text: String) -> String {
        let singleLine = text
            .replacingOccurrences(of: "\n", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if singleLine.count <= 56 {
            return singleLine
        }
        return String(singleLine.prefix(56)) + "..."
    }

    private func apply(_ chunk: A2AStreamChunk, to messageId: String) {
        let cleaned = sanitize(chunk.text)
        guard !cleaned.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return
        }
        guard let index = messages.firstIndex(where: { $0.id == messageId }) else {
            return
        }
        let current = messages[index].content
        let next: String
        if chunk.append, current != "Processing..." {
            next = current + cleaned
        } else if current == "Processing..." || chunk.isFinal {
            next = cleaned.trimmingCharacters(in: .whitespacesAndNewlines)
        } else if cleaned.hasPrefix(current) {
            next = cleaned
        } else {
            next = current + cleaned
        }
        messages[index].content = next
    }

    private func replaceAssistant(id: String, content: String) {
        guard let index = messages.firstIndex(where: { $0.id == id }) else {
            return
        }
        messages[index].content = content
    }

    private func sanitize(_ text: String) -> String {
        text
            .replacingOccurrences(
                of: #"Change topic to:[^\r\n]*"#,
                with: "",
                options: .regularExpression
            )
            .replacingOccurrences(
                of: #"(?m)^\s*-\s*Article ID:[^\r\n]*$"#,
                with: "",
                options: .regularExpression
            )
    }
}
