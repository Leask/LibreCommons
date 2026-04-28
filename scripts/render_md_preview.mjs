#!/usr/bin/env node

import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const repoRoot = path.resolve(__dirname, '..');

function parseArgs() {
    const args = process.argv.slice(2);
    const options = {
        summary: path.join(repoRoot, 'scripts', 'md', 'summary.json'),
        output: path.join(repoRoot, 'scripts', 'md_preview'),
    };

    for (let index = 0; index < args.length; index += 1) {
        const arg = args[index];
        if (arg === '--summary' && args[index + 1]) {
            options.summary = path.resolve(args[index + 1]);
            index += 1;
            continue;
        }
        if (arg === '--output' && args[index + 1]) {
            options.output = path.resolve(args[index + 1]);
            index += 1;
            continue;
        }
    }
    return options;
}

function escapeHtml(text) {
    return text
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
}

function buildPreviewShell(markdown, title) {
    const escaped = escapeHtml(markdown);

    return [
        '<!doctype html>',
        '<html lang="en">',
        '<head>',
        '  <meta charset="utf-8" />',
        '  <meta name="viewport" content="width=device-width, initial-scale=1" />',
        '  <base href="../md/" />',
        `  <title>${title}</title>`,
        '  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.css" />',
        '  <style>',
        '    :root { color-scheme: dark; }',
        '    body {',
        '      margin: 0;',
        '      padding: 32px;',
        '      background: #0b0f17;',
        '      color: #eef2f7;',
        '      font-family: Inter, ui-sans-serif, system-ui, sans-serif;',
        '      line-height: 1.6;',
        '    }',
        '    #root { max-width: 1040px; margin: 0 auto; }',
        '    h1, h2, h3, h4, h5, h6 { line-height: 1.25; }',
        '    a { color: #60a5fa; }',
        '    p, li { font-size: 1.05rem; }',
        '    img { max-width: 100%; height: auto; display: block; }',
        '    pre, code { font-family: ui-monospace, SFMono-Regular, monospace; }',
        '    pre { overflow-x: auto; padding: 12px; background: #111827; border-radius: 6px; }',
        '    table { width: 100%; border-collapse: collapse; margin: 16px 0; }',
        '    th, td { border: 1px solid #374151; padding: 10px 12px; vertical-align: top; }',
        '    th { background: #111827; }',
        '    blockquote { border-left: 4px solid #374151; margin: 16px 0; padding-left: 16px; color: #cbd5e1; }',
        '    .katex-error {',
        '      display: inline-block;',
        '      padding: 4px 8px;',
        '      border: 1px solid #92400e;',
        '      background: #2b1b17;',
        '      color: #fed7aa;',
        '      border-radius: 4px;',
        '    }',
        '  </style>',
        '</head>',
        '<body>',
        '  <div id="root">Loading…</div>',
        '  <script id="markdown-source" type="text/plain">',
        escaped,
        '  </script>',
        '  <script>',
        '    window.__codexPreviewReady = false;',
        '    window.__codexPreviewErrors = [];',
        '    window.addEventListener("error", (event) => {',
        '      window.__codexPreviewErrors.push(String(event.message || event.error || "unknown error"));',
        '    });',
        '    window.addEventListener("unhandledrejection", (event) => {',
        '      const reason = event.reason && (event.reason.message || event.reason.stack || String(event.reason));',
        '      window.__codexPreviewErrors.push(String(reason || "unhandled rejection"));',
        '    });',
        '  </script>',
        '  <script src="https://cdn.jsdelivr.net/npm/markdown-it/dist/markdown-it.min.js"></script>',
        '  <script src="https://cdn.jsdelivr.net/npm/markdown-it-texmath/texmath.min.js"></script>',
        '  <script src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.js"></script>',
        '  <script>',
        '    try {',
        '      const markdown = document.getElementById("markdown-source").textContent;',
        '      const root = document.getElementById("root");',
        '      const md = window.markdownit({ html: true, linkify: true, breaks: false });',
        '      md.use(window.texmath, {',
        '        engine: window.katex,',
        "        delimiters: 'dollars',",
        '        katexOptions: { throwOnError: false, strict: "ignore" }',
        '      });',
        '      root.innerHTML = md.render(markdown);',
        '    } catch (error) {',
        '      window.__codexPreviewErrors.push(String(error && (error.stack || error.message) || error));',
        '    }',
        '    window.__codexPreviewReady = true;',
        '  </script>',
        '</body>',
        '</html>',
    ].join('\n');
}

function findIssues(markdown) {
    const rawMacroCount = (
        markdown.match(
            /\\(?:mbox|hbox|vbox|newaliascnt|aliascntreset|cmsNoteHeader|tensordelimiter|Author|affiliation|pubdiscuss|published|cmsorcid|cmsAuthorMark|orcidlink|faExternalLink|ignorespaces)\b/g,
        ) || []
    ).length;
    const remoteImages = [
        ...markdown.matchAll(/!\[[^\]\n]*\]\((https?:[^)\n]+)\)/g),
    ].map((match) => match[1]);
    return { rawMacroCount, remoteImages };
}

async function main() {
    const options = parseArgs();
    const summary = JSON.parse(await fs.readFile(options.summary, 'utf8'));

    await fs.rm(options.output, { recursive: true, force: true });
    await fs.mkdir(options.output, { recursive: true });

    const previews = [];
    for (const result of summary.results) {
        if (!result.ok || !result.path) {
            continue;
        }

        const markdownPath = path.resolve(repoRoot, result.path);
        const markdown = await fs.readFile(markdownPath, 'utf8');
        const baseName = path.basename(markdownPath, '.md');
        const htmlName = `${baseName}.html`;
        const htmlPath = path.join(options.output, htmlName);
        const html = buildPreviewShell(markdown, baseName);
        const issues = findIssues(markdown);

        await fs.writeFile(htmlPath, html, 'utf8');
        previews.push({
            paper_id: result.paper_id,
            markdown_path: path.relative(repoRoot, markdownPath),
            html_path: path.relative(repoRoot, htmlPath),
            ...issues,
        });
    }

    const renderSummary = {
        generated_at: new Date().toISOString(),
        count: previews.length,
        previews,
    };
    await fs.writeFile(
        path.join(options.output, 'render_summary.json'),
        JSON.stringify(renderSummary, null, 2),
        'utf8',
    );

    const failures = previews.filter((item) => (
        item.rawMacroCount > 0 || item.remoteImages.length > 0
    ));
    console.log(JSON.stringify({
        output: path.relative(repoRoot, options.output),
        count: previews.length,
        preflight_failures: failures.length,
    }));
}

main().catch((error) => {
    console.error(error);
    process.exit(1);
});
