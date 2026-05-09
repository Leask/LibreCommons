import Foundation

enum A2AEventParser {
    static func parse(_ jsonLine: String) -> A2AStreamChunk? {
        guard let data = jsonLine.data(using: .utf8),
              let root = try? JSONSerialization.jsonObject(with: data),
              let object = root as? [String: Any] else {
            return nil
        }

        let event = object["result"] as? [String: Any] ?? object

        if let artifactUpdate = event["artifactUpdate"] as? [String: Any],
           let artifact = artifactUpdate["artifact"] as? [String: Any],
           isAnswerArtifact(artifact),
           let text = text(from: artifact["parts"]) {
            return A2AStreamChunk(
                text: text,
                isFinal: artifactUpdate["lastChunk"] as? Bool ?? false,
                append: artifactUpdate["append"] as? Bool ?? false
            )
        }

        if let statusUpdate = event["statusUpdate"] as? [String: Any],
           let status = statusUpdate["status"] as? [String: Any],
           let message = status["message"] as? [String: Any],
           let text = text(from: message["parts"]) {
            return A2AStreamChunk(
                text: text,
                isFinal: isTerminal(status["state"] as? String),
                append: false
            )
        }

        if let message = event["message"] as? [String: Any],
           let text = text(from: message["parts"]) {
            return A2AStreamChunk(text: text, isFinal: true, append: false)
        }

        if let task = event["task"] as? [String: Any],
           let status = task["status"] as? [String: Any],
           let message = status["message"] as? [String: Any],
           let text = text(from: message["parts"]) {
            return A2AStreamChunk(
                text: text,
                isFinal: isTerminal(status["state"] as? String),
                append: false
            )
        }

        return nil
    }

    private static func isAnswerArtifact(_ artifact: [String: Any]) -> Bool {
        artifact["artifactId"] as? String == "answer"
            || artifact["name"] as? String == "answer"
    }

    private static func text(from parts: Any?) -> String? {
        guard let parts = parts as? [[String: Any]] else {
            return nil
        }
        let joined = parts.compactMap { $0["text"] as? String }.joined()
        return joined.isEmpty ? nil : joined
    }

    private static func isTerminal(_ state: String?) -> Bool {
        guard let state else {
            return false
        }
        return [
            "TASK_STATE_COMPLETED",
            "TASK_STATE_CANCELED",
            "TASK_STATE_FAILED",
            "TASK_STATE_REJECTED",
        ].contains(state)
    }
}
