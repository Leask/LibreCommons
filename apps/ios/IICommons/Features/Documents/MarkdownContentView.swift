import SwiftUI
import WebKit

struct MarkdownContentView: View {
    var markdown: String
    var compact: Bool
    var openDocument: (String) -> Void

    @State private var contentHeight: CGFloat = 48

    var body: some View {
        MarkdownWebView(
            markdown: DocumentReferenceParser.enrichMarkdownLinks(markdown),
            compact: compact,
            height: $contentHeight,
            openDocument: openDocument
        )
        .frame(height: max(contentHeight, compact ? 48 : 360))
    }
}

struct MarkdownWebView: UIViewRepresentable {
    var markdown: String
    var compact: Bool
    @Binding var height: CGFloat
    var openDocument: (String) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(height: $height, openDocument: openDocument)
    }

    func makeUIView(context: Context) -> WKWebView {
        let userContent = WKUserContentController()
        userContent.add(context.coordinator, name: "height")
        let config = WKWebViewConfiguration()
        config.userContentController = userContent

        let webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = context.coordinator
        webView.scrollView.isScrollEnabled = false
        webView.isOpaque = false
        webView.backgroundColor = .clear
        webView.scrollView.backgroundColor = .clear
        context.coordinator.webView = webView
        return webView
    }

    func updateUIView(_ webView: WKWebView, context: Context) {
        context.coordinator.openDocument = openDocument
        context.coordinator.load(markdown: markdown, compact: compact)
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
        weak var webView: WKWebView?
        var height: Binding<CGFloat>
        var openDocument: (String) -> Void
        private var lastHTML = ""

        init(
            height: Binding<CGFloat>,
            openDocument: @escaping (String) -> Void
        ) {
            self.height = height
            self.openDocument = openDocument
        }

        func load(markdown: String, compact: Bool) {
            let html = Self.html(markdown: markdown, compact: compact)
            guard html != lastHTML else {
                return
            }
            lastHTML = html
            webView?.loadHTMLString(html, baseURL: URL(string: "https://commons.kalos.art"))
        }

        func userContentController(
            _ userContentController: WKUserContentController,
            didReceive message: WKScriptMessage
        ) {
            guard message.name == "height" else {
                return
            }
            let rawHeight: CGFloat?
            if let value = message.body as? CGFloat {
                rawHeight = value
            } else if let value = message.body as? NSNumber {
                rawHeight = CGFloat(truncating: value)
            } else {
                rawHeight = nil
            }
            guard let rawHeight else {
                return
            }
            height.wrappedValue = max(rawHeight, 48)
        }

        func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping @MainActor @Sendable (
                WKNavigationActionPolicy
            ) -> Void
        ) {
            guard let url = navigationAction.request.url else {
                decisionHandler(.allow)
                return
            }
            if url.path.hasPrefix("/documents/") {
                let raw = String(url.path.dropFirst("/documents/".count))
                let id = raw.removingPercentEncoding ?? raw
                Task { @MainActor in
                    openDocument(id)
                }
                decisionHandler(.cancel)
                return
            }
            if navigationAction.navigationType == .linkActivated {
                UIApplication.shared.open(url)
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }

        private static func html(markdown: String, compact: Bool) -> String {
            let encoded = Data(markdown.utf8).base64EncodedString()
            let fontSize = compact ? "15px" : "17px"
            let padding = compact ? "0" : "4px"
            return """
            <!doctype html>
            <html>
            <head>
              <meta name="viewport" content="width=device-width, initial-scale=1">
              <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.css">
              <script src="https://cdn.jsdelivr.net/npm/markdown-it@14.1.0/dist/markdown-it.min.js"></script>
              <script src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.js"></script>
              <script src="https://cdn.jsdelivr.net/npm/markdown-it-texmath@1.0.0/texmath.min.js"></script>
              <style>
                :root { color-scheme: light dark; }
                html, body {
                  margin: 0;
                  padding: \(padding);
                  background: transparent;
                  font: -apple-system-body;
                  font-size: \(fontSize);
                  line-height: 1.48;
                  color: CanvasText;
                }
                a { color: #0a84ff; text-decoration: none; }
                pre {
                  overflow-x: auto;
                  padding: 12px;
                  border-radius: 12px;
                  background: color-mix(in srgb, CanvasText 8%, transparent);
                }
                code {
                  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                }
                table {
                  border-collapse: collapse;
                  width: 100%;
                  overflow-x: auto;
                  display: block;
                }
                th, td {
                  border: 1px solid color-mix(in srgb, CanvasText 20%, transparent);
                  padding: 6px 8px;
                }
                img { max-width: 100%; height: auto; }
                blockquote {
                  margin-left: 0;
                  padding-left: 12px;
                  border-left: 3px solid color-mix(in srgb, CanvasText 25%, transparent);
                  color: color-mix(in srgb, CanvasText 72%, transparent);
                }
              </style>
            </head>
            <body>
              <main id="content"></main>
              <script>
                const raw = atob("\(encoded)");
                const md = window.markdownit({
                  html: true,
                  linkify: true,
                  typographer: true
                });
                if (window.texmath && window.katex) {
                  md.use(window.texmath, {
                    engine: window.katex,
                    delimiters: "dollars",
                    katexOptions: { throwOnError: false }
                  });
                }
                document.getElementById("content").innerHTML = md.render(raw);
                function reportHeight() {
                  const height = document.documentElement.scrollHeight;
                  window.webkit?.messageHandlers?.height?.postMessage(height);
                }
                window.addEventListener("load", reportHeight);
                setTimeout(reportHeight, 80);
                setTimeout(reportHeight, 400);
              </script>
            </body>
            </html>
            """
        }
    }
}
