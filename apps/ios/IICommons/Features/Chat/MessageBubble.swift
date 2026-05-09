import SwiftUI

struct MessageBubble: View {
    var message: ChatMessage
    var openDocument: (String) -> Void

    var body: some View {
        HStack(alignment: .top) {
            if message.role == .user {
                Spacer(minLength: 32)
            }

            VStack(alignment: .leading, spacing: 8) {
                Text(message.role == .user ? "You" : "II-Commons")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)

                MarkdownContentView(
                    markdown: message.content,
                    compact: true,
                    openDocument: openDocument
                )
            }
            .padding(14)
            .frame(maxWidth: 760, alignment: .leading)
            .background(
                message.role == .user
                    ? Color.accentColor.opacity(0.16)
                    : Color(.secondarySystemGroupedBackground)
            )
            .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))

            if message.role != .user {
                Spacer(minLength: 32)
            }
        }
    }
}
