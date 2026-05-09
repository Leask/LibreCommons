import Foundation

struct APIClient {
    var serverRoot: URL
    var session: URLSession = .shared

    init(serverRoot: URL = URL(string: "https://commons.kalos.art")!) {
        self.serverRoot = serverRoot
    }

    func streamA2A(
        message: String,
        contextId: String
    ) -> AsyncThrowingStream<A2AStreamChunk, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let url = makeURL(path: "/api/a2a/")
                    var request = URLRequest(url: url)
                    request.httpMethod = "POST"
                    request.setValue(
                        "application/json",
                        forHTTPHeaderField: "Content-Type"
                    )
                    request.setValue(
                        "text/event-stream, application/json",
                        forHTTPHeaderField: "Accept"
                    )
                    request.setValue("1.0", forHTTPHeaderField: "A2A-Version")
                    request.httpBody = try JSONSerialization.data(
                        withJSONObject: makeA2ARequest(
                            message: message,
                            contextId: contextId
                        )
                    )

                    let (bytes, response) = try await session.bytes(for: request)
                    if let http = response as? HTTPURLResponse,
                       !(200..<300).contains(http.statusCode) {
                        throw APIError.httpStatus(http.statusCode)
                    }

                    for try await rawLine in bytes.lines {
                        let line = rawLine.trimmingCharacters(
                            in: .whitespacesAndNewlines
                        )
                        guard !line.isEmpty else {
                            continue
                        }
                        let payload: String
                        if line.hasPrefix("data: ") {
                            payload = String(line.dropFirst(6))
                        } else if line.hasPrefix("{") {
                            payload = line
                        } else {
                            continue
                        }
                        if payload == "[DONE]" {
                            break
                        }
                        if let chunk = A2AEventParser.parse(payload) {
                            continuation.yield(chunk)
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in
                task.cancel()
            }
        }
    }

    func fetchSession(id: String) async throws -> [ChatMessage] {
        let url = makeURL(path: "/api/session/\(Self.encodeIdentifier(id))")
        let (data, response) = try await session.data(from: url)
        try validate(response)
        let payload = try JSONDecoder.commons.decode(
            BackendSessionResponse.self,
            from: data
        )
        var messages: [ChatMessage] = []
        for item in payload.history ?? [] {
            let createdAt = DateParser.parse(item.createdAt) ?? Date()
            if let text = item.userMessage?.trimmingCharacters(
                in: .whitespacesAndNewlines
            ), !text.isEmpty {
                messages.append(ChatMessage(
                    id: UUID().uuidString,
                    role: .user,
                    content: text,
                    createdAt: createdAt
                ))
            }
            if let text = item.agentMessage?.trimmingCharacters(
                in: .whitespacesAndNewlines
            ), !text.isEmpty {
                messages.append(ChatMessage(
                    id: UUID().uuidString,
                    role: .assistant,
                    content: text,
                    createdAt: createdAt
                ))
            }
        }
        return messages
    }

    func fetchMeta(identifier: String) async throws -> PaperMeta? {
        let url = makeURL(
            path: "/api/meta/\(Self.encodeIdentifier(identifier))"
        )
        let (data, response) = try await session.data(from: url)
        try validate(response)
        return try JSONDecoder.commons.decode(
            PaperMetaResponse.self,
            from: data
        ).paper
    }

    func fetchMarkdown(identifier: String) async throws -> String {
        let url = makeURL(
            path: "/api/markdown/json/\(Self.encodeIdentifier(identifier))"
        )
        let (data, response) = try await session.data(from: url)
        try validate(response)
        let payload = try JSONDecoder.commons.decode(
            MarkdownResponse.self,
            from: data
        )
        return payload.markdown ?? String(data: data, encoding: .utf8) ?? ""
    }

    private func validate(_ response: URLResponse) throws {
        guard let http = response as? HTTPURLResponse else {
            return
        }
        if !(200..<300).contains(http.statusCode) {
            throw APIError.httpStatus(http.statusCode)
        }
    }

    static func encodeIdentifier(_ identifier: String) -> String {
        let allowed = CharacterSet(
            charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                + "abcdefghijklmnopqrstuvwxyz"
                + "0123456789"
                + "-._~:"
        )
        return identifier.addingPercentEncoding(
            withAllowedCharacters: allowed
        ) ?? identifier
    }

    private func makeURL(path: String) -> URL {
        guard let url = URL(string: path, relativeTo: serverRoot)?.absoluteURL else {
            preconditionFailure("Invalid API path: \(path)")
        }
        return url
    }

    private func makeA2ARequest(
        message: String,
        contextId: String
    ) -> [String: Any] {
        [
            "jsonrpc": "2.0",
            "method": "SendStreamingMessage",
            "params": [
                "message": [
                    "message_id": UUID().uuidString,
                    "context_id": contextId,
                    "role": "ROLE_USER",
                    "parts": [["text": message]],
                ],
                "configuration": [
                    "returnImmediately": false,
                    "acceptedOutputModes": [
                        "text/plain",
                        "application/json",
                        "text/markdown",
                    ],
                ],
            ],
            "id": UUID().uuidString,
        ]
    }
}

enum APIError: LocalizedError {
    case httpStatus(Int)

    var errorDescription: String? {
        switch self {
        case .httpStatus(let status):
            return "Request failed with HTTP \(status)."
        }
    }
}

extension JSONDecoder {
    static var commons: JSONDecoder {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .useDefaultKeys
        return decoder
    }
}

enum DateParser {
    static func parse(_ raw: String?) -> Date? {
        guard let raw, !raw.isEmpty else {
            return nil
        }
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [
            .withInternetDateTime,
            .withFractionalSeconds,
        ]
        if let date = iso.date(from: raw) {
            return date
        }
        iso.formatOptions = [.withInternetDateTime]
        return iso.date(from: raw)
    }
}
