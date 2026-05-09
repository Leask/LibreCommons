import Foundation

struct ChatSession: Identifiable, Codable, Hashable {
    var id: String
    var title: String
    var touchedAt: Date
}

enum ChatRole: String, Codable {
    case user
    case assistant
    case system
}

struct ChatMessage: Identifiable, Codable, Hashable {
    var id: String
    var role: ChatRole
    var content: String
    var createdAt: Date
}

struct A2AStreamChunk {
    var text: String
    var isFinal: Bool
    var append: Bool
}

struct PaperMetaResponse: Decodable {
    var paper: PaperMeta?
}

struct PaperMeta: Decodable, Hashable {
    var id: String?
    var title: String?
    var abstract: String?
    var authors: [String]?
    var organizations: [String]?
    var journal: String?
    var doi: String?
    var categories: [String]?
    var publishDate: String?
    var url: String?
    var urlSource: String?
    var urlMarkdown: String?
    var extended: PaperExtendedMeta?

    enum CodingKeys: String, CodingKey {
        case id
        case title
        case abstract
        case authors
        case organizations
        case journal
        case doi
        case categories
        case publishDate = "publish_date"
        case url
        case urlSource = "url_source"
        case urlMarkdown = "url_markdown"
        case extended
    }
}

struct PaperExtendedMeta: Decodable, Hashable {
    var urlPdf: String?
    var issuingBody: String?
    var instrument: String?
    var jurisdictionName: String?
    var docStatus: String?
    var canonicalKey: String?
    var sourceSlug: String?

    enum CodingKeys: String, CodingKey {
        case urlPdf = "url_pdf"
        case issuingBody = "issuing_body"
        case instrument
        case jurisdictionName = "jurisdiction_name"
        case docStatus = "doc_status"
        case canonicalKey = "canonical_key"
        case sourceSlug = "source_slug"
    }
}

struct MarkdownResponse: Decodable {
    var markdown: String?
}

struct BackendSessionResponse: Decodable {
    var session: BackendSession?
    var history: [BackendHistoryItem]?
}

struct BackendSession: Decodable {
    var sessionId: String?
    var topic: String?

    enum CodingKeys: String, CodingKey {
        case sessionId = "session_id"
        case topic
    }
}

struct BackendHistoryItem: Decodable {
    var userMessage: String?
    var agentMessage: String?
    var createdAt: String?

    enum CodingKeys: String, CodingKey {
        case userMessage = "user_message"
        case agentMessage = "agent_message"
        case createdAt = "created_at"
    }
}
