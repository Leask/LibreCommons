import Foundation

struct SessionStore {
    private let key = "ii.commons.native.sessions"

    func load() -> [ChatSession] {
        guard let data = UserDefaults.standard.data(forKey: key),
              let sessions = try? JSONDecoder().decode(
                [ChatSession].self,
                from: data
              ) else {
            return []
        }
        return sessions.sorted { $0.touchedAt > $1.touchedAt }
    }

    func save(_ sessions: [ChatSession]) {
        let kept = Array(sessions.sorted { $0.touchedAt > $1.touchedAt }.prefix(50))
        guard let data = try? JSONEncoder().encode(kept) else {
            return
        }
        UserDefaults.standard.set(data, forKey: key)
    }
}
