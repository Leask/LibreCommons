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
            if let id = Self.documentIdentifier(from: url) {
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

        private static func documentIdentifier(from url: URL) -> String? {
            let components = URLComponents(
                url: url,
                resolvingAgainstBaseURL: false
            )
            let path = components?.percentEncodedPath ?? url.path
            let prefix = "/documents/"
            guard path.hasPrefix(prefix) else {
                return nil
            }
            let raw = String(path.dropFirst(prefix.count))
            return raw.removingPercentEncoding ?? raw
        }

        private static func html(markdown: String, compact: Bool) -> String {
            let encoded = Data(markdown.utf8).base64EncodedString()
            let fontSize = compact ? "15px" : "16px"
            let padding = compact ? "0" : "8px 4px"
            let headingScale = compact ? "0.86" : "1"
            return """
            <!doctype html>
            <html>
            <head>
              <meta name="viewport" content="width=device-width, initial-scale=1">
              <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/github-markdown-css@5.8.1/github-markdown.min.css">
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
                }
                .markdown-body {
                  box-sizing: border-box;
                  min-width: 0;
                  max-width: 100%;
                  margin: 0;
                  padding: 0;
                  background: transparent;
                  color: CanvasText;
                  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
                  font-size: \(fontSize);
                  line-height: 1.5;
                  overflow-wrap: anywhere;
                }
                .markdown-body > :first-child {
                  margin-top: 0 !important;
                }
                .markdown-body > :last-child {
                  margin-bottom: 0 !important;
                }
                .markdown-body h1 {
                  font-size: calc(2em * \(headingScale));
                }
                .markdown-body h2 {
                  font-size: calc(1.5em * \(headingScale));
                }
                .markdown-body h3 {
                  font-size: calc(1.25em * \(headingScale));
                }
                .markdown-body h1,
                .markdown-body h2 {
                  border-bottom-color: color-mix(in srgb, CanvasText 12%, transparent);
                }
                .markdown-body a {
                  color: #0969da;
                  text-decoration: none;
                }
                @media (prefers-color-scheme: dark) {
                  .markdown-body a {
                    color: #58a6ff;
                  }
                }
                .markdown-body pre,
                .markdown-body code {
                  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
                }
                .markdown-body pre {
                  overflow-x: auto;
                  border-radius: 8px;
                }
                .markdown-body table {
                  display: block;
                  width: 100%;
                  overflow-x: auto;
                }
                .markdown-body img {
                  max-width: 100%;
                  height: auto;
                }
                .markdown-body .katex-display {
                  overflow-x: auto;
                  overflow-y: hidden;
                }
              </style>
            </head>
            <body>
              <article id="content" class="markdown-body"></article>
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
