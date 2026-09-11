import Foundation

enum DocumentReferenceParser {
    private static let patterns = [
        #"\barXiv:\d{4}\.\d{4,5}(?:v\d+)?\b"#,
        #"\bPMCID:PMC\d+\b"#,
        #"\bPMID:\d+\b"#,
        #"\bDOI:[^\s,\)\]]+\b"#,
        #"\bPolicy:[A-Z]{2,4}(?:-[A-Z0-9]+)*:[0-9a-fA-F-]{36}\b"#,
    ]

    static func firstReference(in text: String) -> String? {
        for pattern in patterns {
            if let range = text.range(
                of: pattern,
                options: [.regularExpression, .caseInsensitive]
            ) {
                return String(text[range])
            }
        }
        return nil
    }

    static func enrichMarkdownLinks(_ markdown: String) -> String {
        var protected = markdown
        var placeholders: [(String, String)] = []
        let linkPattern = #"\[[^\]]*\]\([^\)]*\)"#
        if let regex = try? NSRegularExpression(pattern: linkPattern) {
            let nsRange = NSRange(protected.startIndex..., in: protected)
            let matches = regex.matches(in: protected, range: nsRange).reversed()
            for match in matches {
                guard let range = Range(match.range, in: protected) else {
                    continue
                }
                let token = "\u{0}LINK\(placeholders.count)\u{0}"
                let original = String(protected[range])
                placeholders.append((token, original))
                protected.replaceSubrange(range, with: token)
            }
        }

        for pattern in patterns {
            if let regex = try? NSRegularExpression(
                pattern: pattern,
                options: [.caseInsensitive]
            ) {
                let nsRange = NSRange(protected.startIndex..., in: protected)
                let matches = regex.matches(in: protected, range: nsRange)
                    .reversed()
                for match in matches {
                    guard let range = Range(match.range, in: protected) else {
                        continue
                    }
                    let identifier = String(protected[range])
                    let target = documentPath(for: identifier)
                    protected.replaceSubrange(
                        range,
                        with: "[\(identifier)](\(target))"
                    )
                }
            }
        }

        for (token, original) in placeholders {
            protected = protected.replacingOccurrences(of: token, with: original)
        }
        return protected
    }

    static func documentPath(for identifier: String) -> String {
        "/documents/\(APIClient.encodeIdentifier(identifier))"
    }
}
