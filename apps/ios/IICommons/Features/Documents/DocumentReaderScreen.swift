import SwiftUI

struct DocumentReaderScreen: View {
    var identifier: String

    @State private var meta: PaperMeta?
    @State private var markdown = ""
    @State private var isLoading = true
    @State private var error: String?

    private let api = APIClient()

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                header

                if isLoading {
                    ProgressView("Loading document...")
                        .frame(maxWidth: .infinity, alignment: .center)
                        .padding(.top, 40)
                } else if let error {
                    ContentUnavailableView(
                        "Unable to load markdown",
                        systemImage: "doc.text.magnifyingglass",
                        description: Text(error)
                    )
                } else {
                    MarkdownContentView(
                        markdown: markdown,
                        compact: false,
                        openDocument: { _ in }
                    )
                    .padding(.top, 8)
                }
            }
            .padding(18)
        }
        .navigationTitle(meta?.title ?? identifier)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                if let source = meta?.urlSource ?? meta?.url,
                   let url = URL(string: source) {
                    Link(destination: url) {
                        Image(systemName: "arrow.up.forward")
                    }
                    .accessibilityLabel("Open source")
                }
                if let pdf = meta?.extended?.urlPdf,
                   let url = URL(string: pdf) {
                    Link(destination: url) {
                        Image(systemName: "doc.richtext")
                    }
                    .accessibilityLabel("Open PDF")
                }
            }
        }
        .task(id: identifier) {
            await load()
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(meta?.title ?? identifier)
                .font(.title2.bold())
                .textSelection(.enabled)

            Label(identifier, systemImage: "number")
                .font(.footnote.monospaced())
                .foregroundStyle(.secondary)
                .textSelection(.enabled)

            metadataLine("Authors", meta?.authors?.joined(separator: ", "))
            metadataLine(
                "Organizations",
                meta?.organizations?.joined(separator: ", ")
            )
            metadataLine("Journal", meta?.journal ?? meta?.extended?.sourceSlug)
            metadataLine("Publish Date", meta?.publishDate)
            metadataLine("DOI", meta?.doi)
            metadataLine("Categories", meta?.categories?.joined(separator: ", "))
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .commonsGlass(cornerRadius: 22)
    }

    @ViewBuilder
    private func metadataLine(_ label: String, _ value: String?) -> some View {
        if let value = value?.trimmingCharacters(in: .whitespacesAndNewlines),
           !value.isEmpty {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(label + ":")
                    .font(.footnote.weight(.semibold))
                Text(value)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
    }

    private func load() async {
        isLoading = true
        error = nil
        do {
            async let metaValue = api.fetchMeta(identifier: identifier)
            async let markdownValue = api.fetchMarkdown(identifier: identifier)
            meta = try await metaValue
            markdown = try await markdownValue
        } catch {
            self.error = error.localizedDescription
        }
        isLoading = false
    }
}
