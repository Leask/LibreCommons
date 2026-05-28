import base64
import asyncio
import json
from datetime import datetime

import pytest

from lib.arxiv import (
    ARXIV_OAI_MIN_INTERVAL_SECONDS,
    ARXIV_OAI_RATE_LIMIT_KEY,
    ARXIV_CATEGORY_TAXONOMY_URL,
    ARXIV_RSS_ENDPOINT,
    ArxivRecord,
    ArxivOAIHarvester,
    ArxivRSSWorker,
    arxiv_pdf_id_candidates,
    build_arxiv_rss_url,
    build_gcs_url,
    download_arxiv_pdf,
    fix_date_range,
    normalize_date_range,
    pack_arxiv_html_markdown,
    pack_arxiv_meta,
    parse_arxiv_category_taxonomy_archives,
    parse_arxiv_rss_response,
)
from lib.arxiv_html2md import (
    _clean_markdown_text,
    _format_arxiv_display_math,
    _format_arxiv_inline_math,
    _normalize_arxiv_math_tex,
    build_arxiv_html_url,
    is_arxiv_latexml_error_markdown,
    parse_arxiv_html_to_markdown,
)
from lib.oai import HarvestTask, get_request_rate_limiter
from lib.tools import _normalize_tool_categories
from lib.upstream import UpstreamBusyError


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_build_gcs_url():
    new_style = build_gcs_url('2507.00002', 'v1')
    assert (
        new_style
        == 'https://storage.googleapis.com/arxiv-dataset/arxiv/pdf/2507/2507.00002v1.pdf'
    )

    old_style = build_gcs_url('astro-ph/9901001', 'v1')
    assert (
        old_style
        == 'https://storage.googleapis.com/arxiv-dataset/arxiv/astro-ph/pdf/9901/9901001v1.pdf'
    )


def test_build_arxiv_html_url():
    assert (
        build_arxiv_html_url('2411.01830', version=2)
        == 'https://arxiv.org/html/2411.01830v2'
    )
    assert (
        build_arxiv_html_url('math/0601001v3')
        == 'https://arxiv.org/html/math/0601001v3'
    )
    assert (
        build_arxiv_html_url('2411.01830', labs=True)
        == 'https://ar5iv.labs.arxiv.org/html/2411.01830'
    )


def test_fix_date_range_preserves_yyyymmdd_precision():
    assert fix_date_range(20250101) == 20250101
    assert fix_date_range('2026-04-22') == 20260422


def test_fix_date_range_expands_yyyymm_precision():
    assert fix_date_range(202501) == 20250100
    assert fix_date_range('2026-04') == 20260400


def test_normalize_date_range_expands_year_end_precision():
    assert normalize_date_range(2025, is_start=True) == 20250000
    assert normalize_date_range(2025, is_start=False) == 20251231


def test_normalize_date_range_expands_month_end_precision():
    assert normalize_date_range(202501, is_start=True) == 20250100
    assert normalize_date_range(202501, is_start=False) == 20250131


def test_normalize_tool_categories_keeps_broad_roots_for_fuzzy_filtering():
    assert _normalize_tool_categories(['cs', 'stat', 'cs.AI', 'cs.LG']) == [
        'cs',
        'stat',
        'cs.AI',
        'cs.LG',
    ]
    assert _normalize_tool_categories(['cs', 'stat']) == ['cs', 'stat']


def test_pack_arxiv_meta_exposes_citation_count_not_reference_count():
    packed = pack_arxiv_meta(
        {
            'id': '2501.01234',
            'title': 'Example',
            'citation_count': 42,
        }
    )

    assert packed['id'] == 'arXiv:2501.01234'
    assert packed['url'].endswith('/documents/arXiv:2501.01234')
    assert packed['citation_count'] == 42
    assert 'citation_count' not in packed['extended']
    assert 'publish_date' in packed
    assert 'pub_date' not in packed
    assert 'url' in packed
    assert 'url_ii' not in packed
    assert 'reference_count' not in packed


def test_pack_arxiv_meta_defaults_missing_citation_count_to_zero():
    packed = pack_arxiv_meta(
        {
            'id': '2501.01234',
            'title': 'Example',
        }
    )

    assert packed['citation_count'] == 0
    assert 'citation_count' not in packed['extended']
    assert 'reference_count' not in packed


def test_format_arxiv_inline_math_simplifies_symbolic_algorithm_terms():
    assert (
        _format_arxiv_inline_math(
            r'\boldsymbol{\delta}_{\text{sem}}^{\mathcal{C}}'
        )
        == 'δₛₑₘ^C'
    )
    assert (
        _format_arxiv_inline_math(r'\nabla\mathcal{L}_{\text{dsc}}')
        == '∇L_dsc'
    )


@pytest.mark.anyio
async def test_parse_arxiv_html_to_markdown_without_storage():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <h1>Example Paper</h1>
          <p>
            Body text with
            <math class="ltx_Math" display="inline">
              <semantics>
                <mi>x</mi>
                <annotation encoding="application/x-tex">
                  x_1
                </annotation>
              </semantics>
            </math>.
          </p>
        </article>
      </body>
    </html>
    '''

    markdown = await parse_arxiv_html_to_markdown(
        html,
        'https://arxiv.org/html/2411.01830v1',
    )

    assert '# Example Paper' in markdown
    assert 'Body text with' in markdown
    assert 'x₁.' in markdown


@pytest.mark.anyio
async def test_parse_arxiv_html_rejects_latexml_fatal_page():
    html = '''
    <html>
      <body>
        <div class="ltx_document">
          <span class="ltx_ERROR">
            Conversion to HTML had a Fatal error and exited abruptly.
            This document may be truncated or damaged.
          </span>
        </div>
      </body>
    </html>
    '''

    with pytest.raises(ValueError, match='LaTeXML fatal page'):
        await parse_arxiv_html_to_markdown(
            html,
            'https://ar5iv.labs.arxiv.org/html/2506.07398v1',
        )


def test_latexml_error_markdown_detector_matches_cached_failure():
    markdown = (
        'Conversion to HTML had a Fatal error and exited abruptly. '
        'This document may be truncated or damaged.'
    )

    assert is_arxiv_latexml_error_markdown(markdown)


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_rejects_too_short_document():
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <h1>Too Short</h1>
          <p>This is not enough content for a real converted paper.</p>
        </article>
      </body>
    </html>
    '''

    with pytest.raises(ValueError, match='too little Markdown'):
        await pack_arxiv_html_markdown(
            html,
            'https://arxiv.org/html/2506.07398v1',
            document_id='arxiv:2506.07398',
            cache=False,
        )


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_without_cache():
    html = r'''
    <html>
      <head><base href="/html/2411.01830v1/"></head>
      <body>
        <nav>Navigation should be removed.</nav>
        <article class="ltx_document">
          <h1>Example Paper</h1>
          <script>window.evil = true;</script>
          <p>
            Body text with <a href="#ref">a reference</a> and
            <math class="ltx_Math" display="inline">
              <semantics>
                <mi>B</mi>
                <annotation encoding="application/x-tex">
                  B=\langle N,F\rangle
                </annotation>
              </semantics>
            </math>.
          </p>
          <h5>
            <span class="ltx_text ltx_ref_title">
              WMAR
              <math class="ltx_Math" display="inline">
                <semantics>
                  <mrow></mrow>
                  <annotation encoding="application/x-tex">
                    {}_{\mathrm{{(NeurIPS^{\prime}25)}}}
                  </annotation>
                </semantics>
              </math>
            </span>
          </h5>
          <table class="ltx_equation ltx_eqn_table">
            <tbody>
              <tr>
                <td>
                      <math class="ltx_Math" display="block">
                        <semantics>
                          <mrow></mrow>
                          <annotation encoding="application/x-tex">
                            \small\begin{split}x_i&=f_i(x_j)\\
                            i&=1,\dots,n\end{split}
                          </annotation>
                        </semantics>
                      </math>
                </td>
                <td>
                  <span class="ltx_tag ltx_tag_equation">(1)</span>
                </td>
              </tr>
            </tbody>
              </table>
            <p>
              Unsupported math class:
              <math class="ltx_math_unparsed" display="inline">
                <semantics>
                  <mi>C</mi>
                  <annotation encoding="application/x-tex">
                    \scriptsize \texttt{C}=x+y
                  </annotation>
                </semantics>
              </math>.
            </p>
          <figure class="ltx_float ltx_float_algorithm">
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_float">
                <span class="ltx_text ltx_font_bold">Algorithm S1</span>
              </span>
              Linear Arrangement
            </figcaption>
            <div class="ltx_listing">
              <div class="ltx_listingline">
                <span class="ltx_tag ltx_tag_listingline">
                  <span class="ltx_text">1:</span>
                </span>
                Directed graph
                <math class="ltx_Math" display="inline">
                  <semantics>
                    <mrow></mrow>
                    <annotation encoding="application/x-tex">
                      G=(V,E)
                    </annotation>
                  </semantics>
                </math>
              </div>
              <div class="ltx_listingline">
                <span class="ltx_tag ltx_tag_listingline">
                  <span class="ltx_text">2:</span>
                </span>
                <span class="ltx_text ltx_font_bold">while</span>
                <math class="ltx_Math" display="inline">
                  <semantics>
                    <mrow></mrow>
                    <annotation encoding="application/x-tex">
                      G\neq\emptyset
                    </annotation>
                  </semantics>
                </math>
                <span class="ltx_text ltx_font_bold">do</span>
              </div>
              <div class="ltx_listingline">
                <span class="ltx_tag ltx_tag_listingline">
                  <span class="ltx_text">3:</span>
                </span>
                <math class="ltx_Math" display="inline">
                  <semantics>
                    <mrow></mrow>
                    <annotation encoding="application/x-tex">
                      G\leftarrow G\setminus u
                    </annotation>
                  </semantics>
                </math>
              </div>
            </div>
            <p>
              Algorithm details should stay with
              <math class="ltx_Math" display="inline">
                <semantics>
                  <mrow></mrow>
                  <annotation encoding="application/x-tex">
                    H=(X,Y)
                  </annotation>
                </semantics>
              </math>.
            </p>
          </figure>
          <figure class="ltx_figure ltx_lstlisting">
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_figure">Listing 1: </span>
              Example config.
            </figcaption>
            <div class="ltx_listing ltx_lst_language_yaml ltx_lstlisting">
              <div class="ltx_listing_data">
                <a href="data:text/plain,foo%3A%20bar%0A%20%20baz%3A%20qux">
                  ⬇
                </a>
              </div>
              <div class="ltx_listingline">This fallback should not appear.</div>
            </div>
          </figure>
          <div class="ltx_listing ltx_lst_language_Python ltx_lstlisting">
            <div class="ltx_listing_data">
              <a href="data:text/plain,print%28%27ok%27%29">⬇</a>
            </div>
          </div>
          <figure class="ltx_figure" id="S1.F1">
            <svg class="ltx_picture" width="100" height="40" viewBox="0 0 100 40">
              <foreignObject width="100" height="40">
                <span>SVG node text should not leak</span>
              </foreignObject>
            </svg>
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_figure">Figure 1. </span>
              Inline SVG diagram.
            </figcaption>
          </figure>
          <figure class="ltx_figure" id="S1.F2">
            <span class="ltx_picture">
              \begin{overpic}[width=165.59853pt]{Figure/A_plus_map.eps}
              \put(16.0,81.0){{(a)}} \end{overpic}
            </span>
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_figure">Figure 2. </span>
              Overpic fallback should stay out of markdown.
            </figcaption>
          </figure>
          <figure class="ltx_figure" id="Alg1">
            <svg class="ltx_picture" width="1" height="1" viewBox="0 0 1 1">
              <g></g>
            </svg>
            <div>Algorithm body should stay as text.</div>
          </figure>
          <math class="ltx_Math" display="block">
            <semantics>
              <mrow></mrow>
              <annotation encoding="application/x-tex">
                \mathbf{M}=\begin{bmatrix}a&amp;b\\
                c&amp;d\end{bmatrix}
              </annotation>
            </semantics>
          </math>
          <img alt="Refer to caption">
          <img src="x1.png" alt="Figure 1">
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2411.01830v1',
        cache=False,
    )

    assert url is None
    assert '# Example Paper' in markdown
    assert 'Body text with' in markdown
    assert 'B=⟨N,F⟩' in markdown
    assert (
        "##### WMAR (NeurIPS'25)" in markdown
    )
    assert 'Unsupported math class:\nC=x+y.' in markdown
    assert '$$' in markdown
    assert 'x_i=f_i(x_j)' in markdown
    assert 'i=1,\\dots,n' in markdown
    assert '\\small' not in markdown
    assert '\\scriptsize' not in markdown
    assert '\\begin{split}' not in markdown
    assert '\\begin{aligned}' not in markdown
    assert '\\texttt' not in markdown
    assert '**Algorithm S1 Linear Arrangement**' in markdown
    assert '1. Directed graph G=(V,E)' in markdown
    assert '2. **while** G≠∅ **do**' in markdown
    assert '3. G← G∖ u' in markdown
    assert '**Listing 1: Example config.**' in markdown
    assert '```yaml\nfoo: bar\n  baz: qux\n```' in markdown
    assert "```python\nprint('ok')\n```" in markdown
    assert 'This fallback should not appear.' not in markdown
    assert 'data:text/plain' not in markdown
    assert 'Algorithm details should stay with' in markdown
    assert 'H=(X,Y).' in markdown
    assert '(1)' in markdown
    assert 'SVG node text should not leak' not in markdown
    assert '![Figure 1](data:image/svg+xml;base64,' in markdown
    assert 'Figure 1.' in markdown
    assert 'Inline SVG diagram.' in markdown
    assert '\\begin{overpic}' not in markdown
    assert 'Overpic fallback should stay out of markdown.' in markdown
    assert 'Algorithm body should stay as text.' in markdown
    assert '\\begin{bmatrix}' in markdown
    assert 'a&b\\' in markdown
    assert 'c&d\\end{bmatrix}' in markdown
    assert '![Refer to caption]()' not in markdown
    assert 'Navigation should be removed' not in markdown
    assert 'window.evil' not in markdown
    assert (
        '![Figure 1](https://arxiv.org/html/2411.01830v1/x1.png)'
        in markdown
    )


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_mirrors_images_locally(tmp_path):
    png_bytes = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMAASsJTYQAAAAASUVORK5CYII='
    )
    html = f'''
    <html>
      <body>
        <article class="ltx_document">
          <p>Example</p>
          <figure>
            <img
              src="data:image/png;base64,{base64.b64encode(png_bytes).decode()}"
              alt="Sample figure"
            />
          </figure>
        </article>
      </body>
    </html>
    '''

    asset_dir = tmp_path / 'assets' / 'doc'
    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2411.01830v1',
        cache=False,
        local_image_dir=asset_dir,
        local_image_prefix='assets/doc',
    )

    assert url is None
    assert '![Sample figure](assets/doc/' in markdown
    mirrored = list(asset_dir.iterdir())
    assert len(mirrored) == 1
    assert mirrored[0].read_bytes() == png_bytes


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_fetches_images_without_gate(
    tmp_path,
    monkeypatch,
):
    png_bytes = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMAASsJTYQAAAAASUVORK5CYII='
    )
    observed_kwargs = []

    class Response:
        content = png_bytes
        headers = {'Content-Type': 'image/png'}

    async def fake_fetch_async(_url, **kwargs):
        observed_kwargs.append(kwargs)
        return Response()

    monkeypatch.setattr('lib.arxiv.fetch_async', fake_fetch_async)
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <figure>
            <img src="https://ar5iv.labs.arxiv.org/html/1/assets/x1.png" />
            <figcaption>Figure 1: Cached asset.</figcaption>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2411.01830v1',
        cache=False,
        local_image_dir=tmp_path / 'assets',
        local_image_prefix='assets',
    )

    assert url is None
    assert '![Figure 1](assets/' in markdown
    assert observed_kwargs
    assert all('rate_limit_key' not in kwargs for kwargs in observed_kwargs)


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_fetches_images_concurrently(
    tmp_path,
    monkeypatch,
):
    png_bytes = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMAASsJTYQAAAAASUVORK5CYII='
    )
    started = 0
    both_started = asyncio.Event()

    class Response:
        content = png_bytes
        headers = {'Content-Type': 'image/png'}

    async def fake_fetch_async(_url, **_kwargs):
        nonlocal started
        started += 1
        if started == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=1)
        return Response()

    monkeypatch.setattr('lib.arxiv.fetch_async', fake_fetch_async)
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <figure>
            <img src="https://ar5iv.labs.arxiv.org/html/1/assets/x1.png" />
            <img src="https://ar5iv.labs.arxiv.org/html/1/assets/x2.png" />
            <figcaption>Figure 1: Parallel assets.</figcaption>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2411.01830v1',
        cache=False,
        local_image_dir=tmp_path / 'assets',
        local_image_prefix='assets',
    )

    assert url is None
    assert started == 2
    assert markdown.count('assets/') == 2


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_keeps_original_image_on_fetch_failure(
    tmp_path,
    monkeypatch,
):
    png_bytes = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMAASsJTYQAAAAASUVORK5CYII='
    )

    class Response:
        content = png_bytes
        headers = {'Content-Type': 'image/png'}

    async def fake_fetch_async(url, **_kwargs):
        if url.endswith('missing.png'):
            raise RuntimeError('asset unavailable')
        return Response()

    monkeypatch.setattr('lib.arxiv.fetch_async', fake_fetch_async)
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <figure>
            <img src="https://ar5iv.labs.arxiv.org/html/1/assets/ok.png" />
            <img
              src="https://ar5iv.labs.arxiv.org/html/1/assets/missing.png"
            />
            <figcaption>Figure 1: Partial assets.</figcaption>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2411.01830v1',
        cache=False,
        local_image_dir=tmp_path / 'assets',
        local_image_prefix='assets',
    )

    assert url is None
    assert 'assets/ok.png' in markdown
    assert (
        'https://ar5iv.labs.arxiv.org/html/1/assets/missing.png'
        in markdown
    )


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_mirrors_inline_svg_locally(tmp_path):
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_figure" id="S1.F1">
            <svg class="ltx_picture" width="100" height="40" viewBox="0 0 100 40">
              <rect width="100" height="40" fill="#fff" />
            </svg>
            <figcaption>Figure 1: Inline SVG diagram.</figcaption>
          </figure>
        </article>
      </body>
    </html>
    '''

    asset_dir = tmp_path / 'assets' / 'doc'
    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2411.01830v1',
        cache=False,
        local_image_dir=asset_dir,
        local_image_prefix='assets/doc',
    )

    assert url is None
    assert '![Figure 1](assets/doc/' in markdown
    mirrored = list(asset_dir.iterdir())
    assert len(mirrored) == 1
    assert mirrored[0].suffix == '.svg'


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_rewrites_standalone_latexml_tabular():
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <div class="ltx_para ltx_noindent" id="p8">
            <p class="ltx_p" id="p8.1">
              <span class="ltx_text ltx_font_bold">Table 3</span>
              <br />
              Risk premia and CSR R2s for traded-factor models.
              <span class="ltx_tabular ltx_guessed_headers">
                <span class="ltx_thead">
                  <span class="ltx_tr">
                    <span class="ltx_td ltx_th">Model</span>
                    <span class="ltx_td ltx_th">Value</span>
                  </span>
                </span>
                <span class="ltx_tbody">
                  <span class="ltx_tr">
                    <span class="ltx_td">CAPMB</span>
                    <span class="ltx_td">0.48</span>
                  </span>
                  <span class="ltx_tr">
                    <span class="ltx_td">BBW</span>
                    <span class="ltx_td">0.35</span>
                  </span>
                </span>
              </span>
            </p>
          </div>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2411.01830v1',
        cache=False,
    )

    assert url is None
    assert 'Table 3' in markdown
    assert 'Risk premia and CSR R2s for traded-factor models.' in markdown
    assert '<br>' not in markdown
    assert '&nbsp;' not in markdown
    assert '| Model | Value |' in markdown
    assert '| CAPMB | 0.48 |' in markdown
    assert '| BBW | 0.35 |' in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_extracts_front_matter_notes():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <p>
            <span class="ltx_text ltx_font_bold">
              Example title
              <span class="ltx_note ltx_role_footnote">
                <sup class="ltx_note_mark">*</sup>
                <span class="ltx_note_outer">
                  <span class="ltx_note_content">
                    <sup class="ltx_note_mark">*</sup>
                    <span class="ltx_tag ltx_tag_note">*</span>
                    Editor note with <a href="https://example.com">link</a>.
                  </span>
                </span>
              </span>
            </span>
          </p>
          <p>
            Alice
            <math class="ltx_Math" display="inline">
              <semantics>
                <annotation encoding="application/x-tex">
                  {}^{\text{a}}
                </annotation>
              </semantics>
            </math>
            <span class="ltx_note ltx_role_footnote">
              <sup class="ltx_note_mark">†</sup>
              <span class="ltx_note_outer">
                <span class="ltx_note_content">
                  <sup class="ltx_note_mark">†</sup>
                  <span class="ltx_tag ltx_tag_note">†</span>
                  Corresponding author.
                </span>
              </span>
            </span>
          </p>
          <p>
            <math class="ltx_Math" display="inline">
              <semantics>
                <annotation encoding="application/x-tex">
                  {}^{\text{a,b}}
                </annotation>
              </semantics>
            </math>
            Affiliation
          </p>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.05699v1',
        cache=False,
    )

    assert url is None
    assert 'Example title' in markdown
    assert '∗' in markdown
    assert 'Editor note with [link](https://example.com).' in markdown
    assert 'Alice' in markdown
    assert 'ᵃ' in markdown
    assert '†' in markdown
    assert 'Corresponding author.' in markdown
    assert 'ᵃ,ᵇ Affiliation' in markdown
    assert r'{}^{\text' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_flattens_author_footnotetext_block():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <p>
            <span class="ltx_text ltx_font_bold">
              Alice
              <math class="ltx_Math" display="inline">
                <semantics>
                  <annotation encoding="application/x-tex">
                    {}^{1^{a}}
                  </annotation>
                </semantics>
              </math>,
            </span>
            <span class="ltx_note ltx_role_footnotetext">
              <sup class="ltx_note_mark">†</sup>
              <span class="ltx_note_outer">
                <span class="ltx_note_content">
                  <sup class="ltx_note_mark">†</sup>
                  <span class="ltx_note_type">footnotetext: </span>
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <annotation encoding="application/x-tex">
                        {}^{a}
                      </annotation>
                    </semantics>
                  </math>
                  Now at Example Lab.
                </span>
              </span>
            </span>
            <span class="ltx_text ltx_font_bold">
              Bob
              <math class="ltx_Math" display="inline">
                <semantics>
                  <annotation encoding="application/x-tex">
                    {}^{1^{*}}
                  </annotation>
                </semantics>
              </math>
            </span>
            <span class="ltx_note ltx_role_footnotetext">
              <sup class="ltx_note_mark">†</sup>
              <span class="ltx_note_outer">
                <span class="ltx_note_content">
                  <sup class="ltx_note_mark">†</sup>
                  <span class="ltx_note_type">footnotetext: </span>
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <annotation encoding="application/x-tex">
                        {}^{*}
                      </annotation>
                    </semantics>
                  </math>
                  Corresponding author.
                </span>
              </span>
            </span>
          </p>
          <p>Abstract</p>
          <p>\justify</p>
          <p>Body.</p>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2401.11104v1',
        cache=False,
    )

    assert url is None
    assert 'Alice¹ᵃ,' in markdown
    assert 'Bob¹∗' in markdown
    assert 'footnotetext:' not in markdown
    assert '\n†\n' not in markdown
    assert 'ᵃ Now at Example Lab.' in markdown
    assert '∗ Corresponding author.' in markdown
    assert r'\justify' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_converts_empty_base_superscript_symbol():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <p>
            Temperature
            <math class="ltx_Math" display="inline">
              <semantics>
                <annotation encoding="application/x-tex">
                  {}^{\circ}
                </annotation>
              </semantics>
            </math>
            C
          </p>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2401.11104v1',
        cache=False,
    )

    assert url is None
    assert 'Temperature' in markdown
    assert '°C' in markdown.replace('\n', '')
    assert '${}^{\\circ}$' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_drops_latexml_list_markers():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <ul class="ltx_itemize">
            <li class="ltx_item" style="list-style-type:none;">
              <span class="ltx_tag ltx_tag_item">•</span>
              <div class="ltx_para">
                <p>
                  <span class="ltx_text ltx_font_bold">Static image:</span>
                  Text-to-SVG.
                </p>
              </div>
            </li>
          </ul>
          <ol class="ltx_enumerate">
            <li class="ltx_item" style="list-style-type:none;">
              <span class="ltx_tag ltx_tag_item">1.</span>
              <div class="ltx_para"><p>First contribution.</p></div>
            </li>
          </ol>
          <span class="ltx_itemize">
            <span class="ltx_item">
              <span class="ltx_tag ltx_tag_item">•</span>
              <span class="ltx_para">
                <span class="ltx_p">Span-form item.</span>
              </span>
            </span>
          </span>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.11792v1',
        cache=False,
    )

    assert url is None
    assert '- •' not in markdown
    assert '1. 1.' not in markdown
    assert '- Static image:' in markdown
    assert '  Text-to-SVG.' in markdown
    assert '1. First contribution.' in markdown
    assert '- Span-form item.' in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_resolves_relative_images():
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <figure>
            <img src="2604.09403v1/images/ex-orinetwork.png" />
            <img src="x1.png" />
            <img src="extracted/2307.04072v1/figures/sgq_inner.png" />
            <figcaption>Example figure.</figcaption>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.09403v1',
        cache=False,
    )

    assert url is None
    assert (
        'https://arxiv.org/html/2604.09403v1/images/ex-orinetwork.png'
        in markdown
    )
    assert (
        'https://arxiv.org/html/2604.09403v1/2604.09403v1/images'
        not in markdown
    )
    assert 'https://arxiv.org/html/2604.09403v1/x1.png' in markdown
    assert (
        'https://arxiv.org/html/2604.09403v1/'
        'extracted/2307.04072v1/figures/sgq_inner.png'
        in markdown
    )


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_resolves_versioned_images_from_official_html():
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <figure>
            <img src="2604.09403v1/images/ex-orinetwork.png" />
            <figcaption>Figure 1: Example figure.</figcaption>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.09403',
        cache=False,
    )

    assert url is None
    assert (
        '![Figure 1](https://arxiv.org/html/2604.09403v1/'
        'images/ex-orinetwork.png)'
        in markdown
    )


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_drops_missing_figure_images():
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_figure" id="S0.F1">
            <img
              alt="Refer to caption"
              class="ltx_graphics ltx_centering ltx_missing ltx_missing_image"
              id="S0.F1.g1"
              src=""
            />
            <figcaption>Figure 1: Missing upstream image.</figcaption>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2405.08382v1',
        cache=False,
    )

    assert url is None
    assert 'Figure 1: Missing upstream image.' in markdown
    assert 'Refer to caption' not in markdown
    assert '![' not in markdown
    assert '<img' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_normalizes_bracketed_image_alt():
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <ol class="ltx_enumerate">
            <li class="ltx_item">
              <p>A k-gon, k≥3</p>
              <figure class="ltx_figure" id="S0.I1.1">
                <img
                  alt="[Uncaptioned image]"
                  class="ltx_graphics"
                  src="/html/2402.06302/assets/x4.png"
                />
              </figure>
            </li>
          </ol>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://ar5iv.labs.arxiv.org/html/2402.06302',
        cache=False,
    )

    assert url is None
    assert '![Uncaptioned image](https://ar5iv.labs.arxiv.org/html/2402.06302/assets/x4.png)' in markdown
    assert '![[Uncaptioned image]]' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_uses_figure_caption_for_placeholder_alt():
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_figure" id="S0.F9">
            <img
              alt="Refer to caption"
              class="ltx_graphics"
              src="x9.png"
            />
            <figcaption>Figure 9: Demo caption.</figcaption>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2405.08382v1',
        cache=False,
    )

    assert url is None
    assert '![Figure 9](https://arxiv.org/html/2405.08382v1/x9.png)' in markdown
    assert 'Refer to caption' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_uses_adjacent_caption_for_image_group():
    html = '''
    <html>
      <body>
        <article class="ltx_document">
          <div class="ltx_para">
            <p><img alt="[Uncaptioned image]" src="x1.png" /></p>
            <p><img alt="[Uncaptioned image]" src="x2.png" /></p>
            <p>Figure 1: Composite result.</p>
          </div>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2405.08382v1',
        cache=False,
    )

    assert url is None
    assert '![Figure 1](https://arxiv.org/html/2405.08382v1/x1.png)' in markdown
    assert '![Figure 1](https://arxiv.org/html/2405.08382v1/x2.png)' in markdown
    assert 'Uncaptioned image' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_converts_latexml_listing_data():
    code = (
        '"r": {\n'
        '  "a": 1,\n'
        '  "k": [\n'
        '    {"t": 30, "s": [-113.4]}\n'
        '  ]\n'
        '}'
    )
    payload = base64.b64encode(code.encode()).decode()
    html = f'''
    <html>
      <body>
        <article class="ltx_document">
          <div class="ltx_listing ltx_lst_numbers_left ltx_lstlisting">
            <div class="ltx_listing_data">
              <a href="data:text/plain;base64,{payload}" download="">⬇</a>
            </div>
            <div class="ltx_listingline">
              <span class="ltx_tag ltx_tag_listingline">1</span>
              <span class="ltx_text ltx_font_typewriter">"r": {{</span>
            </div>
          </div>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.11792v1',
        cache=False,
    )

    assert url is None
    assert '```json\n"r": {' in markdown
    assert '⬇' not in markdown
    assert '1"r"' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_converts_latexml_tabular():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_table" id="T1">
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_table">Table 1: </span>
              Results
            </figcaption>
            <span class="ltx_tabular">
              <span class="ltx_thead">
                <span class="ltx_tr">
                  <span class="ltx_td ltx_th">Method</span>
                  <span class="ltx_td ltx_th ltx_colspan ltx_colspan_2">
                    Scores
                  </span>
                </span>
              </span>
              <span class="ltx_tbody">
                <span class="ltx_tr">
                  <span class="ltx_td"></span>
                  <span class="ltx_td">CLIP↑</span>
                  <span class="ltx_td">JSON↑</span>
                </span>
                <span class="ltx_tr">
                  <span class="ltx_td ltx_rowspan ltx_rowspan_2">
                    Few-shot
                  </span>
                  <span class="ltx_td">0.1</span>
                  <span class="ltx_td">0.2</span>
                </span>
                <span class="ltx_tr">
                  <span class="ltx_td">0.3</span>
                  <span class="ltx_td">0.4</span>
                </span>
              </span>
            </span>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.11792v1',
        cache=False,
    )

    assert url is None
    assert 'Table 1: Results' in markdown
    assert '| Method | Scores CLIP↑ | Scores JSON↑ |' in markdown
    assert '| --- | --- | --- |' in markdown
    assert '| Few-shot | 0.1 | 0.2 |' in markdown
    assert '|  | 0.3 | 0.4 |' in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_converts_direct_latexml_table():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_table" id="T3">
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_table">Table 3: </span>
              Overview of the visual tokenizer in each model.
            </figcaption>
            <table class="ltx_tabular">
              <tr class="ltx_tr">
                <td class="ltx_td"></td>
                <td class="ltx_td">LlamaGen</td>
                <td class="ltx_td">Anole</td>
                <td class="ltx_td">Taming</td>
                <td class="ltx_td">RAR</td>
                <td class="ltx_td" colspan="4">
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mi mathvariant="normal">∞</mi>
                      <annotation encoding="application/x-tex">\infty</annotation>
                    </semantics>
                  </math>-2B
                </td>
              </tr>
              <tr class="ltx_tr">
                <td class="ltx_td">
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">
                        |\mathcal{V}|
                      </annotation>
                    </semantics>
                  </math>
                </td>
                <td class="ltx_td">16384</td>
                <td class="ltx_td">65536</td>
                <td class="ltx_td">16384</td>
                <td class="ltx_td">1024</td>
                <td class="ltx_td">
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">2^{16}</annotation>
                    </semantics>
                  </math>
                </td>
                <td class="ltx_td">
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">2^{24}</annotation>
                    </semantics>
                  </math>
                </td>
                <td class="ltx_td">
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">2^{32}</annotation>
                    </semantics>
                  </math>
                </td>
                <td class="ltx_td">
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">2^{64}</annotation>
                    </semantics>
                  </math>
                </td>
              </tr>
              <tr class="ltx_tr">
                <td class="ltx_td">d</td>
                <td class="ltx_td">8</td>
                <td class="ltx_td">256</td>
                <td class="ltx_td">256</td>
                <td class="ltx_td">256</td>
                <td class="ltx_td">16</td>
                <td class="ltx_td">24</td>
                <td class="ltx_td">32</td>
                <td class="ltx_td">64</td>
              </tr>
            </table>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.11720v1',
        cache=False,
    )

    assert url is None
    assert 'Table 3: Overview of the visual tokenizer' in markdown
    assert '|  | LlamaGen | Anole | Taming | RAR | ∞-2B | ∞-2B | ∞-2B | ∞-2B |' in markdown
    assert '| \\|V\\| | 16384 | 65536 | 16384 | 1024 | 2¹⁶ | 2²⁴ | 2³² | 2⁶⁴ |' in markdown
    assert '| d | 8 | 256 | 256 | 256 | 16 | 24 | 32 | 64 |' in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_preserves_table_math_pipe():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_table" id="T1">
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_table">Table 1: </span>
              Summary
            </figcaption>
            <table class="ltx_tabular">
              <tr class="ltx_tr">
                <th class="ltx_td ltx_th" colspan="2">Construction</th>
                <th class="ltx_td ltx_th">Type</th>
                <th class="ltx_td ltx_th">Number</th>
              </tr>
              <tr class="ltx_tr">
                <td class="ltx_td">structural</td>
                <td class="ltx_td">
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">
                        G\in\{C_n,D_n\mid n=1,2,3,4,6\}
                      </annotation>
                    </semantics>
                  </math>
                </td>
                <td class="ltx_td">monochromatic</td>
                <td class="ltx_td">10</td>
              </tr>
            </table>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://ar5iv.labs.arxiv.org/html/2410.12518',
        cache=False,
    )

    assert url is None
    assert '| Construction | Construction | Type | Number |' in markdown
    assert (
        '| structural | G∈{Cₙ,Dₙ\\| n=1,2,3,4,6} | monochromatic | 10 |'
        in markdown
    )
    assert 'G∈ Cₙ,Dₙ\\ |' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_flattens_nested_stat_tables():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_table" id="T7">
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_table">Table 7: </span>
              Cycle-of-Learning Performance in Env. 1-4
            </figcaption>
            <table class="ltx_tabular">
              <tr class="ltx_tr">
                <td class="ltx_td"><span class="ltx_text ltx_font_bold">Env.</span></td>
                <td class="ltx_td"><span class="ltx_text ltx_font_bold">DWA</span></td>
                <td class="ltx_td"><span class="ltx_text ltx_font_bold">APPLR1</span></td>
                <td class="ltx_td"><span class="ltx_text ltx_font_bold">APPLD</span></td>
                <td class="ltx_td"><span class="ltx_text ltx_font_bold">APPLI</span></td>
                <td class="ltx_td"><span class="ltx_text ltx_font_bold">APPLE</span></td>
                <td class="ltx_td"><span class="ltx_text ltx_font_bold">APPLR2</span></td>
              </tr>
              <tr class="ltx_tr">
                <td class="ltx_td"><span class="ltx_text ltx_font_bold">1</span></td>
                <td class="ltx_td">
                  <table class="ltx_tabular">
                    <tr class="ltx_tr"><td class="ltx_td">9.8</td></tr>
                    <tr class="ltx_tr"><td class="ltx_td"><math class="ltx_Math" display="inline"><semantics><mo>±</mo><annotation encoding="application/x-tex">\pm</annotation></semantics></math>0.5s</td></tr>
                  </table>
                </td>
                <td class="ltx_td">
                  <table class="ltx_tabular">
                    <tr class="ltx_tr"><td class="ltx_td"><span class="ltx_text ltx_font_bold">4.4</span></td></tr>
                    <tr class="ltx_tr"><td class="ltx_td"><math class="ltx_Math" display="inline"><semantics><mo>±</mo><annotation encoding="application/x-tex">\pm</annotation></semantics></math><span class="ltx_text ltx_font_bold">0.3s</span></td></tr>
                  </table>
                </td>
                <td class="ltx_td"></td>
                <td class="ltx_td"></td>
                <td class="ltx_td"></td>
                <td class="ltx_td"></td>
              </tr>
            </table>
          </figure>
          <figure class="ltx_table" id="T8">
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_table">Table 8: </span>
              P-Values of the Best Two Methods for Env. 1-4
            </figcaption>
            <table class="ltx_tabular">
              <tr class="ltx_tr">
                <td class="ltx_td"></td>
                <td class="ltx_td">
                  <table class="ltx_tabular">
                    <tr class="ltx_tr"><td class="ltx_td"><span class="ltx_text ltx_font_bold">Env. 1</span></td></tr>
                    <tr class="ltx_tr"><td class="ltx_td"><span class="ltx_text ltx_font_bold">R1 vs. DWA</span></td></tr>
                  </table>
                </td>
                <td class="ltx_td">
                  <table class="ltx_tabular">
                    <tr class="ltx_tr"><td class="ltx_td"><span class="ltx_text ltx_font_bold">Env. 2</span></td></tr>
                    <tr class="ltx_tr"><td class="ltx_td"><span class="ltx_text ltx_font_bold">D vs. R1</span></td></tr>
                  </table>
                </td>
              </tr>
              <tr class="ltx_tr">
                <td class="ltx_td">p-value</td>
                <td class="ltx_td">
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">
                        4.5\times 10^{-8}
                      </annotation>
                    </semantics>
                  </math>
                </td>
                <td class="ltx_td">
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">
                        5.5\times 10^{-3}
                      </annotation>
                    </semantics>
                  </math>
                </td>
              </tr>
            </table>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2105.07620',
        cache=False,
    )

    assert url is None
    assert 'Table 7: Cycle-of-Learning Performance in Env. 1-4' in markdown
    assert (
        '| **Env.** | **DWA** | **APPLR1** | **APPLD** | **APPLI** | **APPLE** | **APPLR2** |'
        in markdown
    )
    assert (
        '| **1** | 9.8 ±0.5s | **4.4** ±**0.3s** |  |  |  |  |'
        in markdown
    )
    assert 'Table 8: P-Values of the Best Two Methods for Env. 1-4' in markdown
    assert (
        '|  | **Env. 1** **R1 vs. DWA** | **Env. 2** **D vs. R1** |'
        in markdown
    )
    assert '| p-value | 4.5× 10⁻⁸ | 5.5× 10⁻³ |' in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_converts_nested_algorithm_figure():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_figure" id="outer">
            <div class="ltx_flex_figure">
              <div class="ltx_flex_cell ltx_flex_size_1">
                <figure class="ltx_float ltx_figure_panel" id="alg1">
                  <figcaption class="ltx_caption">
                    <span class="ltx_tag ltx_tag_float">
                      <span class="ltx_text ltx_font_bold">Algorithm 1</span>
                    </span>
                    White-Box BitOpt-Removal Attack
                  </figcaption>
                  <div class="ltx_listing">
                    <div class="ltx_listingline">
                      <span class="ltx_tag ltx_tag_listingline">
                        <span class="ltx_text">1:</span>
                      </span>
                      initialize
                    </div>
                    <div class="ltx_listingline">
                      <span class="ltx_tag ltx_tag_listingline">
                        <span class="ltx_text">2:</span>
                      </span>
                      <span class="ltx_text ltx_font_bold">for</span>
                      <math class="ltx_Math" display="inline">
                        <semantics>
                          <mrow></mrow>
                          <annotation encoding="application/x-tex">
                            t=1,\dots,T
                          </annotation>
                        </semantics>
                      </math>
                      <span class="ltx_text ltx_font_bold">do</span>
                    </div>
                  </div>
                </figure>
                <figure class="ltx_float ltx_figure_panel" id="alg2">
                  <figcaption class="ltx_caption">
                    <span class="ltx_tag ltx_tag_float">
                      <span class="ltx_text ltx_font_bold">Algorithm 2</span>
                    </span>
                    Watermark Detection
                  </figcaption>
                  <div class="ltx_listing">
                    <div class="ltx_listingline">
                      <span class="ltx_tag ltx_tag_listingline">
                        <span class="ltx_text">1:</span>
                      </span>
                      detect
                    </div>
                  </div>
                </figure>
              </div>
            </div>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.11720v1',
        cache=False,
    )

    assert url is None
    assert '**Algorithm 1 White-Box BitOpt-Removal Attack**' in markdown
    assert markdown.count('**Algorithm 1 White-Box BitOpt-Removal Attack**') == 1
    assert '1. initialize' in markdown
    assert '2. **for** t=1,…,T **do**' in markdown
    assert '**Algorithm 2 Watermark Detection**' in markdown
    assert markdown.count('**Algorithm 2 Watermark Detection**') == 1
    assert '1. detect' in markdown
    assert '```' not in markdown
    assert '&nbsp;' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_converts_flex_algorithm_figure():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_float ltx_minipage ltx_align_middle" id="alg1">
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_float">
                <span class="ltx_text ltx_font_bold">Algorithm 1</span>
              </span>
              Graph parsing algorithm
              <math class="ltx_Math" display="inline">
                <semantics>
                  <mrow></mrow>
                  <annotation encoding="application/x-tex">
                    \mathcal{A}
                  </annotation>
                </semantics>
              </math>
            </figcaption>
            <div class="ltx_flex_figure">
              <div class="ltx_flex_cell">
                <p class="ltx_p">
                  <span class="ltx_text ltx_font_bold">Input:</span>
                  edge score matrix
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">
                        \mathbf{C}^{(k)}
                      </annotation>
                    </semantics>
                  </math>
                </p>
              </div>
              <div class="ltx_flex_cell">
                <p class="ltx_p">
                  <span class="ltx_text ltx_font_bold">Output:</span>
                  assignment matrix
                  <math class="ltx_Math" display="inline">
                    <semantics>
                      <mrow></mrow>
                      <annotation encoding="application/x-tex">
                        \mathbf{S}^{(k)}
                      </annotation>
                    </semantics>
                  </math>
                </p>
              </div>
              <div class="ltx_flex_cell">
                <div class="ltx_listing">
                  <div class="ltx_listingline">
                    <span class="ltx_tag ltx_tag_listingline">
                      <span class="ltx_text">1:</span>
                    </span>
                    <math class="ltx_Math" display="inline">
                      <semantics>
                        <mrow></mrow>
                        <annotation encoding="application/x-tex">
                          \mathbf{\hat{C}}^{(k)}\leftarrow
                          \operatorname{DOM}\left(\mathbf{C}^{(k)}\right)
                        </annotation>
                      </semantics>
                    </math>
                  </div>
                  <div class="ltx_listingline">
                    <span class="ltx_tag ltx_tag_listingline">
                      <span class="ltx_text">2:</span>
                    </span>
                    return
                    <math class="ltx_Math" display="inline">
                      <semantics>
                        <mrow></mrow>
                        <annotation encoding="application/x-tex">
                          \mathbf{S}^{(k)}
                        </annotation>
                      </semantics>
                    </math>
                  </div>
                </div>
              </div>
            </div>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2402.14393v1',
        cache=False,
    )

    assert url is None
    assert '**Algorithm 1 Graph parsing algorithm A**' in markdown
    assert '**Input:** edge score matrix C⁽ᵏ⁾' in markdown
    assert '**Output:** assignment matrix S⁽ᵏ⁾' in markdown
    assert '1. Ĉ⁽ᵏ⁾ ← DOM(C⁽ᵏ⁾)' in markdown
    assert '2. return S⁽ᵏ⁾' in markdown
    assert '```' not in markdown
    assert '1:$\\mathbf' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_preserves_complex_algorithm_listing():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <figure class="ltx_float ltx_figure_panel ltx_minipage
                         ltx_align_center ltx_align_middle
                         ltx_framed ltx_framed_top">
            <figcaption class="ltx_caption">
              <span class="ltx_tag ltx_tag_float">
                <span class="ltx_text ltx_font_bold">Algorithm 1</span>
              </span>
              White-Box BitOpt-Removal Attack
            </figcaption>
            <div class="ltx_listing">
              <div class="ltx_listingline">
                <span class="ltx_tag ltx_tag_listingline">
                  <span class="ltx_text">1:</span>
                </span>
                <span class="ltx_inline-block ltx_minipage ltx_align_top"
                      style="width:433.6pt;">
                  <span class="ltx_p">initialize</span>
                </span>
              </div>
              <div class="ltx_listingline">
                <span class="ltx_tag ltx_tag_listingline">
                  <span class="ltx_text">2:</span>
                </span>
                <span class="ltx_inline-block"></span>
                <span class="ltx_inline-block ltx_minipage ltx_align_top"
                      style="width:418.6pt;">
                  <span class="ltx_p">
                    <span class="ltx_text ltx_font_bold">for</span>
                    <math class="ltx_Math" display="inline">
                      <semantics>
                        <mrow></mrow>
                        <annotation encoding="application/x-tex">
                          t=1,\dots,T
                        </annotation>
                      </semantics>
                    </math>
                    <span class="ltx_text ltx_font_bold">do</span>
                  </span>
                </span>
              </div>
              <div class="ltx_listingline">
                <span class="ltx_tag ltx_tag_listingline">
                  <span class="ltx_text">3:</span>
                </span>
                <span class="ltx_inline-block"></span>
                <span class="ltx_inline-block"></span>
                <span class="ltx_inline-block ltx_minipage ltx_align_top"
                      style="width:403.6pt;">
                  <span class="ltx_p">
                    <math class="ltx_Math" display="inline">
                      <semantics>
                        <mrow></mrow>
                        <annotation encoding="application/x-tex">
                          \delta\leftarrow\delta-\alpha\cdot\nabla_{\delta}\mathcal{L}
                        </annotation>
                      </semantics>
                    </math>
                  </span>
                  <span class="ltx_p">
                    <math class="ltx_Math" display="inline">
                      <semantics>
                        <mrow></mrow>
                        <annotation encoding="application/x-tex">
                          \triangleright
                        </annotation>
                      </semantics>
                    </math>
                    <span class="ltx_text ltx_font_italic">
                      update residual
                    </span>
                  </span>
                </span>
              </div>
            </div>
          </figure>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.11720v1',
        cache=False,
    )

    assert url is None
    assert '**Algorithm 1 White-Box BitOpt-Removal Attack**' in markdown
    assert '```text' in markdown
    assert '1: initialize' in markdown
    assert '2:     for t=1,…,T do' in markdown
    assert '3:         δ←δ-α·∇_δ L ▷ update residual' in markdown
    assert '&nbsp;' not in markdown


def test_clean_markdown_removes_latexml_table_color_errors():
    markdown = (
        '| \\columncolorheadergray\\rowcolorheadergray Techniques | Value |\n'
        '| --- | --- |\n'
        '| \\columncolorheadergraySpecific NTN Use Case | UAV |\n'
        '| \\rowcolorgray!30 Parameters | $`\\mu_{l}`$ |\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert '\\columncolor' not in cleaned
    assert '\\rowcolor' not in cleaned
    assert '| Techniques | Value |' in cleaned
    assert '| Specific NTN Use Case | UAV |' in cleaned
    assert '| Parameters | μₗ |' in cleaned


def test_clean_markdown_normalizes_publisher_metadata_macros():
    markdown = (
        '\\msc\n\n'
        'Primary 11R29; Secondary 20D15\n'
        '\\VOLUME32\n'
        '\\NUMBER1\n'
        '\\YEAR2024\n'
        '\\DOIhttps://doi.org/10.46298/cm.10983\n'
        '{paper}\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert '\\msc' not in cleaned
    assert '\\VOLUME' not in cleaned
    assert '\\NUMBER' not in cleaned
    assert '\\YEAR' not in cleaned
    assert '\\DOI' not in cleaned
    assert '{paper}' not in cleaned
    assert '###### MSC:' in cleaned
    assert 'Primary 11R29; Secondary 20D15' in cleaned
    assert '[DOI](https://doi.org/10.46298/cm.10983)' in cleaned


def test_clean_markdown_does_not_space_math_function_parentheses():
    markdown = 'The bound C_d(X)=o(X²) and o(dim(S₂(N))) is used.'

    cleaned = _clean_markdown_text(markdown)

    assert 'C_d(X)=o(X²)' in cleaned
    assert 'o(dim(S₂(N)))' in cleaned
    assert 'C_d (X)' not in cleaned
    assert 'o (X²)' not in cleaned


def test_format_arxiv_inline_math_flattens_textual_superscript_note():
    tex = _normalize_arxiv_math_tex(
        r'{}^{(\text{BitMark-only})}',
        display=False,
    )

    assert _format_arxiv_inline_math(tex) == ' (BitMark-only)'


def test_format_arxiv_inline_math_flattens_author_footnote_symbols():
    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(r'{\dagger}', display=False)
    ) == '†'
    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(r'{{\ddagger}}', display=False)
    ) == '‡'


def test_format_arxiv_inline_math_demotes_symbolic_group_text():
    tex = _normalize_arxiv_math_tex(
        r'X_{d}=\mathrm{SL}_{d}(\mathbb{R})/'
        r'\mathrm{SL}_{d}(\mathbb{Z})',
        display=False,
    )
    assert _format_arxiv_inline_math(tex) == 'X_d=SL_d(ℝ)/SL_d(ℤ)'

    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(r'g{\mathbb{Z}}^{d}', display=False)
    ) == 'gℤᵈ'
    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(
            r'S_{d}\subset{\mathbb{R}}^{d}',
            display=False,
        )
    ) == 'S_d ⊂ℝᵈ'
    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(
            r'\rho:\SS^{d-1}\rightarrow{\mathbb{R}}_{\gt 0}',
            display=False,
        )
    ) == 'ρ:𝕊ᵈ⁻¹ →ℝ_>0'
    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(
            r'F:(\mathbb{R}^{d})^{k}\rightarrow{\mathbb{R}}',
            display=False,
        )
    ) == 'F:(ℝᵈ)ᵏ →ℝ'
    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(
            r'S^{(d)}_{t}=-S^{(d)}_{t}',
            display=False,
        )
    ) == 'S⁽ᵈ⁾ₜ=-S⁽ᵈ⁾ₜ'
    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(r'\widetilde{f}(g{\mathbb{Z}}^{d})', display=False)
    ) == 'f̃(gℤᵈ)'


def test_format_arxiv_inline_math_demotes_text_accents():
    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(r'\ddot{\text{o}}', display=False)
    ) == 'ö'
    assert _format_arxiv_inline_math(
        _normalize_arxiv_math_tex(r'\ddot{o}', display=False)
    ) == 'ö'


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_flattens_textual_note_superscript():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <p>
            <span class="ltx_text ltx_font_bold">BitFlipper</span>
            <math class="ltx_Math" display="inline">
              <semantics>
                <mrow></mrow>
                <annotation encoding="application/x-tex">
                  {}^{(\text{BitMark-only})}
                </annotation>
              </semantics>
            </math>
            assumes full access.
          </p>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2604.11720v1',
        cache=False,
    )

    assert url is None
    compact = ' '.join(markdown.split())
    assert 'BitFlipper (BitMark-only) assumes full access.' in compact
    assert r'\text{' not in markdown
    assert '${}^{' not in markdown


@pytest.mark.anyio
async def test_pack_arxiv_html_markdown_unwraps_mbox_wrapped_inline_math():
    html = r'''
    <html>
      <body>
        <article class="ltx_document">
          <section class="ltx_subsection" id="S4.SS2">
            <h3 class="ltx_title ltx_title_subsection">
              <span class="ltx_tag ltx_tag_subsection">4.2 </span>
              The age of θ¹ Ori E and the Orion Trapezium
            </h3>
            <div class="ltx_para" id="S4.SS2.p1">
              <p class="ltx_p">
                Our determinations of
                <math class="ltx_Math" display="inline">
                  <semantics>
                    <mrow></mrow>
                    <annotation encoding="application/x-tex">
                      log\ \mbox{$T_{\mathrm{eff}}$}
                    </annotation>
                  </semantics>
                </math>
                and
                <math class="ltx_Math" display="inline">
                  <semantics>
                    <mrow></mrow>
                    <annotation encoding="application/x-tex">
                      log\ L/L_{\odot}
                    </annotation>
                  </semantics>
                </math>
                locate the star.
              </p>
            </div>
          </section>
        </article>
      </body>
    </html>
    '''

    markdown, url = await pack_arxiv_html_markdown(
        html,
        'https://arxiv.org/html/2511.03067v1',
        cache=False,
    )

    assert url is None
    assert 'log Tₑff' in markdown
    assert 'log L/L_⊙' in markdown
    assert r'\mbox{' not in markdown


def test_clean_markdown_converts_equation_tables_to_display_math():
    markdown = (
        '|  |  |  |  |\n'
        '| --- | --- | --- | --- |\n'
        '| (2.4) |  | $`\\displaystyle x=y+z`$ |  |\n'
        '\n'
        '    |  |  |  |\n'
        '    | --- | --- | --- |\n'
        '    |  | $`\\displaystyle a=b+c`$ | (2.5) |\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert '| --- |' not in cleaned
    assert '$$\nx=y+z\n$$' in cleaned
    assert '$$\na=b+c\n$$' in cleaned
    assert '(2.4)' in cleaned
    assert '(2.5)' in cleaned


def test_clean_markdown_removes_blank_table_header_rows():
    markdown = (
        '|  |  |  |  |\n'
        '| --- | --- | --- | --- |\n'
        '|  | $\\lambda_{1,m}$ | $=x+y$ |  |\n'
        '|  |  |  |  |\n'
        '| --- | --- | --- | --- |\n'
        '|  | $\\sigma_{1,m}$ | $=z$ |  |\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert '|  |  |  |  |' not in cleaned
    assert '$$\n\\lambda_{1,m}\\quad =x+y\n$$' in cleaned
    assert '$$\n\\sigma_{1,m}\\quad =z\n$$' in cleaned


def test_clean_markdown_flattens_single_row_blank_header_table():
    markdown = (
        '|  |  |  |  |\n'
        '| --- | --- | --- | --- |\n'
        '|  | $\\lambda_{1,m}$ | $=x+y$ |  |\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert '| --- |' not in cleaned
    assert '$$\n\\lambda_{1,m}\\quad =x+y\n$$' in cleaned


def test_clean_markdown_escapes_table_math_fallback_pipes():
    markdown = (
        '|  | ValueMatch | '
        '$=\\frac{1}{|\\mathcal{K}^{c}|}\\sum_{k}\\delta_{k}$ |  | (5) |\n'
        '| --- | --- | --- | --- | --- |\n'
        '|  | NumericMAE | '
        '$=\\frac{1}{|\\mathcal{N}|}\\sum_{k}|v^{gt}_{k}|$ |  | (6) |\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert r'\vert ' not in cleaned
    assert '=(1)/(\\|Kᶜ\\|)Σₖ δₖ' in cleaned
    assert '=(1)/(\\|N\\|)Σₖ\\|v^gtₖ\\|' in cleaned
    assert '| --- | --- | --- | --- | --- |' in cleaned


def test_clean_markdown_pads_ragged_tables():
    markdown = (
        '| A | B | C |\n'
        '| --- | --- | --- |\n'
        '| 1 | 2 | 3 |\n'
        '| 4 | 5 |\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert '| 4 | 5 |  |' in cleaned


def test_clean_markdown_demotes_table_phantom_math():
    markdown = (
        '| ID | V | Rc |\n'
        '| --- | --- | --- |\n'
        '| 1 | $-\\phantom{1}58.0$ | $24.8\\pm\\phantom{1}3.3$ |\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert r'\phantom' not in cleaned
    assert '| 1 | -58.0 | 24.8±3.3 |' in cleaned


def test_clean_markdown_strips_latex_metadata_leaks():
    markdown = (
        '\\cmsNoteHeader\n'
        'BPH-22-005\n\n'
        '\\Author\n\n'
        '[1][alice@example.com]Alice Example '
        '\\Author[2][bob@example.com]Bob Example\n\n'
        '1]Department of Testing\n'
        '2]Institute of Examples\n\n'
        '\\pubdiscuss\\published\n\n'
        '\\tensordelimiter\n\n'
        '\\newaliascnt\n'
        'thmCtlma\n'
        '\\aliascntresetthethmCt\n\n'
        '\\affiliation\n\n'
        '[inst1]organization=Example University,addressline=42 Main St,'
        'city=Toronto,country=Canada\n\n'
        'Repository[^\\faExternalLink](https://example.com/repo)\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert r'\cmsNoteHeader' not in cleaned
    assert r'\Author' not in cleaned
    assert r'\pubdiscuss' not in cleaned
    assert r'\published' not in cleaned
    assert r'\tensordelimiter' not in cleaned
    assert r'\newaliascnt' not in cleaned
    assert r'\aliascntreset' not in cleaned
    assert r'\affiliation' not in cleaned
    assert 'Alice Example' in cleaned
    assert 'Bob Example' in cleaned
    assert 'Department of Testing' in cleaned
    assert 'Institute of Examples' in cleaned
    assert 'Example University, 42 Main St, Toronto, Canada' in cleaned
    assert '[link](https://example.com/repo)' in cleaned


def test_clean_markdown_normalizes_affiliation_currency_and_math_dollars():
    markdown = (
        '\\affiliation\n\n'
        '[inst2]organization=Center for Astrophysics,'
        'addressline=Harvard $\\$ Smithsonian\n\n'
        'Kathy has $300 USD and pays $5 per item.\n\n'
        'Math stays as $20\\times\\mathdollar 0.01=\\mathdollar 0.20$.\n'
    )

    cleaned = _clean_markdown_text(markdown)

    assert 'Center for Astrophysics, Harvard & Smithsonian' in cleaned
    assert r'\$300 USD' in cleaned
    assert r'\$5 per item' in cleaned
    assert '$20\\times\\mathdollar 0.01=\\mathdollar 0.20$' in cleaned


def test_clean_markdown_separates_adjacent_inline_math():
    cleaned = _clean_markdown_text(r'foo $\alpha$$\beta$ bar')

    assert cleaned == 'foo α β bar'


def test_clean_markdown_demotes_dense_simple_inline_math():
    markdown = ' '.join([r'$\mathbf{H}$'] * 701)

    cleaned = _clean_markdown_text(markdown)

    assert cleaned.count(r'$\mathbf{H}$') < 701
    assert 'H' in cleaned


def test_clean_markdown_preserves_pgfom_definition_when_dense():
    first_display = (
        '$$\n'
        r'\mathbf{x}_{t}=\mathbf{A}\mathbf{f}_{t-1}'
        r'-\sum_{s=0}^{t-1}\mathbf{b}_{s,t}\cdot\mathbf{f}_{s}'
        r'\,,\qquad\mathrm{(The product '
        r'\mathbf{b}_{s,t}\cdot\mathbf{f}_{s} is entrywise.)}'
        '\n$$'
    )
    second_display = (
        '$$\n'
        r'\mathbf{b}_{s,t}[i]=\sum_{\substack{'
        r'i_{s},\dots,i_{t-1}=1\quad \text{distinct}\quad i_{s}=i'
        r'}}^{n}\mathbf{A}[i_{s},i_{t-1}]'
        '\n$$'
    )
    simple_displays = '\n'.join(['$$\na+b\n$$'] * 221)
    markdown = f'{first_display}\n{second_display}\n{simple_displays}'

    cleaned = _clean_markdown_text(markdown)

    assert first_display in cleaned
    assert second_display in cleaned
    assert cleaned.count('$$') < markdown.count('$$')


def test_clean_markdown_preserves_dense_structured_display_math():
    structured_display = (
        '$$\n'
        r'{s}\left[{n}\right]=\frac{1}{{\sqrt{N}}}'
        r'\sum\limits_{m=0}^{N-1}{{x}\left[{m}\right]}'
        r'{e^{j2\pi\left({{c_{1}}{n^{2}}+\frac{mn}{N}+{c_{2}}{m^{2}}}'
        r'\right)}}'
        '\n$$'
    )
    simple_displays = '\n'.join(['$$\na+b\n$$'] * 221)
    markdown = f'{structured_display}\n{simple_displays}'

    cleaned = _clean_markdown_text(markdown)

    assert structured_display in cleaned
    assert cleaned.count('$$') < markdown.count('$$')


def test_clean_markdown_keeps_display_equation_labels_on_separate_line():
    markdown = '$$\n\\frac{1}{x}\n$$\n\n(1)'

    cleaned = _clean_markdown_text(markdown)

    assert '$$\n\\frac{1}{x}\n$$\n\n(1)' == cleaned


def test_normalize_arxiv_math_for_github_katex():
    assert (
        _normalize_arxiv_math_tex(
            r'H_{t}=l\mathds{1}_{\{t<\xi\}}',
            display=False,
        )
        == r'H_{t}=l\mathbb{1}_{\lbrace t\lt \xi\rbrace }'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'{\color[rgb]{0,0,0}'
            r'\definecolor[named]{pgfstrokecolor}{rgb}{0,0,0}'
            r'\pgfsys@color@gray@stroke{0}'
            r'\pgfsys@color@gray@fill{0}\blacksquare}',
            display=False,
        )
        == r'{\blacksquare}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'10\text{\,}\mathrm{\SIUnitSymbolMicro H}',
            display=False,
        )
        == r'10\text{\,}\mathrm{\mu H}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'1\text{\times}{10}^{-04}',
            display=False,
        )
        == r'1\times{10}^{-04}'
    )
    assert (
        _normalize_arxiv_math_tex(
            '\\displaystyle e\\Coloneqq\\',
            display=False,
        )
        == r'e\coloneqq'
    )
    assert (
        _normalize_arxiv_math_tex(
            r's\leftarrow\textsc{Argsort}(\|u\|_{2})',
            display=False,
        )
        == r's\leftarrow\mathrm{Argsort}(\Vert u\Vert _{2})'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'20\times\mathdollar 0.01=\mathdollar 0.20',
            display=False,
        )
        == r'20\times\$ 0.01=\$ 0.20'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\underset{x\rightarrow 0}{\mathrm{lim}}p^{3}',
            display=False,
        )
        == r'\underset{x\rightarrow 0}{\mathrm{lim}}p^{3}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\hfil\mathbf{r}^{\prime}_{\mathrm{B}}',
            display=True,
        )
        == r'\mathbf{r}^{\prime}_{\mathrm{B}}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\centering G (T/p)=Ae^{(B\frac{T}{p})}\@add@centering',
            display=True,
        )
        == r'G (T/p)=Ae^{(B\frac{T}{p})}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\frac{F_{\lambda}(x,y)\leavevmode\nobreak\ \alpha(x,y)}'
            r'{\mathrm{cos}\leavevmode\nobreak\ i}',
            display=True,
        )
        == r'\frac{F_{\lambda}(x,y) \alpha(x,y)}{\cos i}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\begin{aligned}'
            r'A & = & B\\'
            r'= & C\\'
            r'-D'
            r'\end{aligned}',
            display=True,
        )
        == '\\begin{aligned}\n'
        r'A &= B'
        '\\\\\n'
        r'&= C'
        '\\\\\n'
        r'{}-D'
        '\n\\end{aligned}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\mathrm{\#}\lbrace 1\leq k\leq m\colon '
            r'B_{U_{k}}\gt 0\rbrace /m',
            display=False,
        )
        == r'\mathrm{\#}\lbrace 1\leq k\leq m\colon '
        r'B_{U_{k}}\gt 0\rbrace /m'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'(n+1)\left(\#\mathrm{Sub}^{\prime}(\mathbf{s})+1\right)',
            display=False,
        )
        == r'(n+1)\left(\#\mathrm{Sub}^{\prime}(\mathbf{s})+1\right)'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'f_{0}=$806\text{\,}\mathrm{kHz}$',
            display=False,
        )
        == r'f_{0}=806\text{\,}\mathrm{kHz}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'log\ \mbox{$T_{\mathrm{eff}}$}',
            display=False,
        )
        == r'log T_{\mathrm{eff}}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\dot{\epsilon}\mbox{for l\leq L_{\mathrm{D}}\approx\lambda}',
            display=True,
        )
        == r'\dot{\epsilon}for l\leq L_{\mathrm{D}}\approx\lambda'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'{{\mbox{\boldmathJ}}}(q)',
            display=False,
        )
        == r'{\mathbf{J}}(q)'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\psi_{0}=-31.10\degree',
            display=False,
        )
        == r'\psi_{0}=-31.10^{\circ}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'7\aas@@fstack{\prime\prime}0\times 7\aas@@fstack{\prime\prime}6',
            display=False,
        )
        == r'7\prime\prime 0\times 7\prime\prime 6'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'n^{\mathbb{Z}}\cup\{0\}=\{n^{a}\>|\>a\in\mathbb{Z}\}',
            display=True,
        )
        == r'n^{\mathbb{Z}}\cup\lbrace 0\rbrace =\lbrace n^{a} | a'
        r'\in\mathbb{Z}\rbrace'
    )
    listing_tex = (
        r'{\text{\leavevmode\lstinline{{\lst@@@set@language'
        r'\lst@@@set@numbers\lst@@@set@frame\lst@@@set@rulecolor'
        r'\lst@@@set@language{\@listingGroup{ltx_lst_identifier}'
        r'{multiplicative}}}}} }\mathbb{Z}\rightarrow\mathbb{Z}_{\mathtt{m}0}'
    )
    normalized_listing = _normalize_arxiv_math_tex(
        listing_tex,
        display=True,
    )
    assert r'\lstinline' not in normalized_listing
    assert r'\@listingGroup' not in normalized_listing
    assert '@@@set@language' not in normalized_listing
    assert 'multiplicative' in normalized_listing
    assert r'\mathbb{Z}_{\mathtt{m}0}' in normalized_listing
    pgf_picture = (
        r'\equiv\vbox{\hbox{ \leavevmode\hbox to18.07pt{'
        r'\vbox to20.69pt{\pgfpicture\makeatletter'
        r'\hbox{\pgfsys@beginscope }\endpgfpicture}}}}'
        r'\quad+\quad\vbox{\hbox{ \leavevmode\hbox to18.07pt{'
        r'\vbox to20.69pt{\pgfpicture\makeatletter'
        r'\hbox{\pgfsys@beginscope }\endpgfpicture}}}}'
    )
    normalized_pgf = _normalize_arxiv_math_tex(
        pgf_picture,
        display=True,
    )
    assert normalized_pgf == (
        r'\equiv\mathrm{diagram}\quad+\quad\mathrm{diagram}'
    )
    assert r'\pgfpicture' not in normalized_pgf
    assert r'\hbox' not in normalized_pgf
    assert r'\vbox' not in normalized_pgf
    assert (
        _normalize_arxiv_math_tex(
            r'\mathbf{{w}}_{t}\hskip-2.15277pt\sim\hskip-2.15277pt'
            r'\mathcal{CN}\left({0,\sigma_{c}^{2}\mathbf{I}}\right)',
            display=False,
        )
        == r'\mathbf{{w}}_{t} \sim \mathcal{CN}\left('
        r'{0,\sigma_{c}^{2}\mathbf{I}}\right)'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'{l_{i}}{=}{{{\tau_{i}}}\mathord{\left/{\vphantom{{{\tau_{i}}}'
            r'{{t_{s}}}}}\right.}{{t_{\rm s}}}}',
            display=False,
        )
        == r'{l_{i}}{=}{{{\tau_{i}}}/{{t_{\mathrm{s}}}}}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\phantom{1}2.0\pm 0.9',
            display=False,
        )
        == r'2.0\pm 0.9'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\phantom{{}_{\rm lump}}D_{\rm m,c}=2.27\pm 0.10',
            display=False,
        )
        == r'D_{\mathrm{m},c}=2.27\pm 0.10'
    )
    assert (
        _normalize_arxiv_math_tex(r'P^{*}_{\mathcal{O}}', display=False)
        == r'P^{\ast }_{\mathcal{O}}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\begin{array}[]{*{20}{l}}x\end{array}',
            display=True,
        )
        == r'\begin{array}{llllllllllllllllllll}x\end{array}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\begin{array}[]{*{20}{l}}x\\[-2.0pt]y\end{array}',
            display=True,
        )
        == r'\begin{array}{llllllllllllllllllll}x\\y\end{array}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\text{There is $1\leq j\leq k$ such that}',
            display=False,
        )
        == r'\text{There is }1\leq j\leq k\text{ such that}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'[\dot{\tilde{x}}_{i}]_{i=3}^{n}\\[-2.0pt]y',
            display=True,
        )
        == r'[\dot{\tilde{x}}_{i}]_{i=3}^{n}\\y'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\left(\frac{\nu}{{\rm GHz}}\right)^{0.1}',
            display=False,
        )
        == r'\left(\frac{\nu}{\mathrm{GHz}}\right)^{0.1}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'2A\big{/}B',
            display=False,
        )
        == r'2A\big/ B'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\mathcal{T}_{11}='
            r'\Biggl{\{}\left(\begin{array}[]{ccc}a&0\\' '\n'
            r'&0\end{array}\right)|\enspace a\in A\Biggl{\}}',
            display=False,
        )
        == r'\mathcal{T}_{11}='
        r'\Biggl\lbrace \left(\begin{array}{ccc}a&0\\' '\n'
        r'&0\end{array}\right)|\enspace a\in A\Biggl\rbrace'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\left(x\right)\!^{N}',
            display=False,
        )
        == r'\left(x\right)^{N}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\mathcal{M}\!_{R\text{-QAM}}',
            display=False,
        )
        == r'\mathcal{M}_{R\text{-QAM}}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'{\bf{\Gamma}}_{{\rm cpp}{{}_{i}}}',
            display=False,
        )
        == r'\mathbf{\Gamma}_{\mathrm{cpp}{{}_{i}}}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\partial\left\langle{{{\cal R}}}\right\rangle',
            display=False,
        )
        == r'\partial\left\langle{{\mathcal{R}}}\right\rangle'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\frac{1}{n}\Tr(A)',
            display=False,
        )
        == r'\frac{1}{n}\mathrm{Tr}(A)'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\operatorname*{\mathbb{E}}_{\mathbf{A}}X',
            display=False,
        )
        == r'\mathbb{E}_{\mathbf{A}}X'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\operatorname{sign}(x)',
            display=False,
        )
        == r'\mathrm{sign}(x)'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\text{if \alpha is a cactus of 2-cycles}',
            display=False,
        )
        == r'\mathrm{if \alpha is a cactus of 2-cycles}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\text{otherwise}',
            display=False,
        )
        == r'\text{otherwise}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\textnormal{if GCC(\alpha) is a tree}',
            display=False,
        )
        == r'\mathrm{if GCC(\alpha) is a tree}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\mathrm{mode}\Big{\lbrace }x\Big{\rbrace }',
            display=True,
        )
        == r'\mathrm{mode}\Big\lbrace x\Big\rbrace'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\big{\langle}x\big{\rangle}+\Big{\Vert }y\Big{\Vert }',
            display=True,
        )
        == r'\big\langle x\big\rangle +\Big\Vert y\Big\Vert'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\Theta_{L}(\tau)\quad\text{with a_{m}=|L(2m)|}',
            display=True,
        )
        == r'\Theta_{L}(\tau)\quad\text{with }a_{m}=|L(2m)|'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\Delta\mathbf{K}_{\text{{WS{}_{2}}}}',
            display=False,
        )
        == r'\Delta\mathbf{K}_{\text{WS}_{2}}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\mathbf{\underaccent{\bar}{F}}+\underaccent{\bar}\mathcal{A}',
            display=False,
        )
        == r'\underline{\mathbf{F}}+\underline{\mathcal{A}}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\mathcal{L}^{\PGm}_{\text{low-q^{2}}}(N_{\PBp\to\PKp\MM})',
            display=False,
        )
        == (
            r'\mathcal{L}^{\mu}_{\text{low-}q^{2}}'
            r'(N_{B^{+}\to K^{+}\mu^{+}\mu^{-}})'
        )
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\mathbf{q}\,^{\prime}(t+\Delta t)',
            display=False,
        )
        == r'\mathbf{q}^{\prime}(t+\Delta t)'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\lx@cref{creftypecap~refnum}{def:open-cactus}',
            display=False,
        )
        == r'\mathrm{def:open-cactus}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\norm{{\bm{W}}_{\sigma}({\bm{H}})}',
            display=False,
        )
        == r'\left\lVert \mathbf{W}_{\sigma}(\mathbf{H}) \right\rVert'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\boldsymbol{\delta}_{\text{sem}}',
            display=False,
        )
        == r'\mathbf{\delta}_{\text{sem}}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\textbf{q}_{i}=f_{q}(\bar{\textbf{x}}_{i})',
            display=True,
        )
        == r'\mathbf{q}_{i}=f_{q}(\bar{\mathbf{x}}_{i})'
    )
    mathchoice_coloneqq = (
        r'\mathrel{\mathchoice{\vbox{\hbox{$\displaystyle:$}}}'
        r'{\vbox{\hbox{$\textstyle:$}}}'
        r'{\vbox{\hbox{$\scriptstyle:$}}}'
        r'{\vbox{\hbox{$\scriptscriptstyle:$}}}{=}}'
    )
    assert (
        _normalize_arxiv_math_tex(f'|P|{mathchoice_coloneqq}t', display=False)
        == r'|P|\coloneqq t'
    )
    mathchoice_perp = (
        r'\mathop{\mathchoice{\vbox{ \perp }}{\vbox{ \textstyle\perp }}'
        r'{\vbox{ \scriptstyle\perp }}'
        r'{\vbox{ \scriptscriptstyle\perp }}}\displaylimits_{i=1}^{m}R_{i}'
    )
    assert (
        _normalize_arxiv_math_tex(mathchoice_perp, display=True)
        == r'\mathop{\perp}\displaylimits_{i=1}^{m}R_{i}'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\left\{\begin{array}{ll}x=1\end{array}\right.',
            display=True,
        )
        == r'\left\lbrace \begin{array}{ll}x=1\end{array}\right.'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\inf\Big\{t\geq0:x(t)>0\Big\}',
            display=True,
        )
        == r'\inf\Big\lbrace t\geq0:x(t)\gt 0\Big\rbrace'
    )
    assert _format_arxiv_inline_math(r'{33.126}_{\pm 1.463}') == '33.126 ± 1.463'
    assert _format_arxiv_inline_math(r'4.8\times{10}^{-01}') == '4.8×10^-01'
    assert _format_arxiv_inline_math(r'{\blacksquare}') == '■'
    assert _format_arxiv_inline_math(r'\Delta\gt 0') == 'Δ>0'
    assert _format_arxiv_inline_math(r'\approx') == '≈'
    assert _format_arxiv_inline_math(r'\lesssim') == '≲'
    assert _format_arxiv_inline_math(r'\beta~\approx~300') == 'β ≈ 300'
    assert _format_arxiv_inline_math(r'\pm 20{\%}') == '± 20%'
    assert _format_arxiv_inline_math(r'x^{2}_{h}') == 'x²ₕ'
    assert _format_arxiv_inline_math(r'M^{\beta}_{l}') == 'Mᵝₗ'
    assert (
        _format_arxiv_inline_math(
            r'\lbrace \mathcal{P}_{i}\rbrace _{i=1}^{T}',
        )
        == '{Pᵢ}ᵢ₌₁ᵀ'
    )
    assert (
        _format_arxiv_inline_math(
            r'\mathcal{P}^{t}=\lbrace \textbf{P}_{i}^{t}\rbrace '
            r'_{i=1}^{N_{t}}',
        )
        == 'Pᵗ={Pᵢᵗ}ᵢ₌₁^Nₜ'
    )
    assert (
        _format_arxiv_inline_math(r'\textbf{P}_{i}\in\mathbb{R}^{3+d}')
        == 'Pᵢ ∈ℝ³⁺ᵈ'
    )
    assert (
        _format_arxiv_inline_math(
            r'\mathbb{k}_{2}^{(i)}\neq\mathbb{k}_{2}^{(i+1)}',
        )
        == 'k₂⁽ⁱ⁾≠k₂⁽ⁱ⁺¹⁾'
    )
    assert (
        _format_arxiv_inline_math(
            r'\mathbb{\mathbb{k}}=\mathbb{Q}(\sqrt{2p_{1}p_{2}q})',
        )
        == 'k=ℚ(√(2p₁ p₂ q))'
    )
    assert (
        _format_arxiv_inline_math(
            r'p_{1}\equiv p_{2}\equiv-q\equiv 1\pmod{4}',
        )
        == 'p₁≡p₂≡-q≡1 mod 4'
    )
    assert (
        _format_arxiv_inline_math(
            r'X^{\frac{5}{6}}\ll\mathcal{C}_{1}(X)\ll '
            r'X^{1+\varepsilon}',
        )
        == 'X⁵⁄⁶≪C₁(X)≪X¹⁺ᵋ'
    )
    assert _format_arxiv_inline_math(r'b_{1}X^{\frac{5}{6}}') == 'b₁ X⁵⁄⁶'
    assert (
        _format_arxiv_inline_math(
            r'c_{1}^{\prime}\textrm{li}(X^{\frac{5}{6}})',
        )
        == 'c₁′ li(X⁵⁄⁶)'
    )
    assert _format_arxiv_inline_math(r'o(\dim(S_{2}(N)))') == 'o(dim(S₂(N)))'
    assert _format_arxiv_inline_math(r'\beta_{d}\leq\frac{5}{6}') == 'β_d≤5/6'
    assert _format_arxiv_inline_math(r'd\gg 0') == 'd≫0'
    assert _format_arxiv_inline_math(r'\#Z_{D}(T)\gg T^{r_{D}}') == '#Z_D(T)≫Tʳ_D'
    assert _format_arxiv_inline_math(r'\gcd(a,b,c)=1') == 'gcd(a,b,c)=1'
    assert _format_arxiv_inline_math(r'(a,b,c)\not\in U_{D}') == '(a,b,c)∉U_D'
    assert (
        _format_arxiv_inline_math(
            _normalize_arxiv_math_tex(
                r'\mathcal{T}_{11}='
                r'\Biggl{\{}\left(\begin{array}[]{ccc}a&0\\' '\n'
                r'&0\end{array}\right)|\enspace a\in A\Biggl{\}}',
                display=False,
            ),
        )
        == 'T₁₁={(a, 0; ·, 0)| a∈ A}'
    )
    assert (
        _format_arxiv_inline_math(
            _normalize_arxiv_math_tex(
                r'\mathcal{T}='
                r'\left(\begin{array}[]{ccc}2\mathbb{Z}&\mathbb{Z}\\' '\n'
                r'&3\mathbb{Z}\end{array}\right)',
                display=False,
            ),
        )
        == 'T=(2ℤ, ℤ; ·, 3ℤ)'
    )
    assert (
        _format_arxiv_inline_math(
            _normalize_arxiv_math_tex(r'\alpha=\tfrac{3}{5}', display=False),
        )
        == 'α=3/5'
    )
    assert _format_arxiv_inline_math(r'\mathbb{Z}_{\mathtt{m}0}') == 'ℤₘ₀'
    assert (
        _format_arxiv_inline_math(
            r'{}_{\mathrm{{(NeurIPS^{\prime}25)}}}',
        )
        == " (NeurIPS'25)"
    )
    assert (
        _format_arxiv_inline_math(
            r'{{}^{\hat{g}}{P^{\ast }_{\mathcal{O}}}}',
        )
        == 'ĝP∗_O'
    )
    assert (
        _format_arxiv_inline_math(
            r'{{}^{\hat{g}}{\overline{P}^{\ast }_{\mathcal{O}}}}',
        )
        == 'ĝP̅∗_O'
    )
    assert (
        _format_arxiv_inline_math(
            r'{}^{\hat{g}}\hat{P}^{\ast }_{\mathcal{O},t}'
            r'=\hat{\phi}_{t}+\hat{\rho}_{t}',
        )
        == 'ĝP̂∗_O,t=ϕ̂ₜ+ρ̂ₜ'
    )


def test_clean_markdown_text_drops_empty_pipe_rows():
    markdown = 'before\n\n |  |\n\nafter'
    cleaned = _clean_markdown_text(markdown)
    assert '|  |' not in cleaned
    assert 'before' in cleaned
    assert 'after' in cleaned


def test_clean_markdown_text_rewrites_plain_inline_math():
    markdown = (
        'In case (1), since $\\mathcal{P}^{\\prime}$ contains J∖ B₁, '
        'we prove that $I_{m}=D_{m}A_{m2}A_{m3}\\cdots A_{mm}$.'
    )

    cleaned = _clean_markdown_text(markdown)

    assert '$\\mathcal{P}^{\\prime}$' not in cleaned
    assert '$I_{m}=D_{m}A_{m2}A_{m3}\\cdots A_{mm}$' not in cleaned
    assert 'P′' in cleaned
    assert 'Iₘ=Dₘ Aₘ₂ Aₘ₃ ⋯ Aₘₘ' in cleaned


def test_clean_markdown_text_rewrites_large_operator_inline_math():
    markdown = (
        'where $c^{k}_{\\beta}=\\int_{0}^{\\infty}u^{-\\beta-1}'
        '(e^{-u}-1)^{k}du.$'
    )

    cleaned = _clean_markdown_text(markdown)

    assert '$c^{k}_{\\beta}' not in cleaned
    assert 'cᵏᵦ=∫₀^∞ u⁻ᵝ⁻¹(e⁻ᵘ-1)ᵏ du.' in cleaned


def test_clean_markdown_text_preserves_code_and_display_math():
    markdown = (
        'Text $\\mathcal{A}$.\n\n'
        '```text\n$\\mathcal{A}$\n```\n\n'
        '$$\n\\mathcal{A}\n$$\n\n'
        'Inline code: `$\\mathcal{A}$`'
    )

    cleaned = _clean_markdown_text(markdown)

    assert 'Text A.' in cleaned
    assert '```text\nA\n```' in cleaned
    assert '$$\n\\mathcal{A}\n$$' in cleaned
    assert 'Inline code: `$\\mathcal{A}$`' in cleaned
    assert (
        _format_arxiv_inline_math(
            r'{{}^{\hat{g}}{P^{\ast }_{\mathcal{O}}}}=\phi_{0}+\rho_{0}',
        )
        == 'ĝP∗_O=ϕ₀+ρ₀'
    )
    assert (
        _format_arxiv_inline_math(
            r'\mathbb{H}\coloneqq(\mathcal{H}_{t})_{t\geq 0}',
        )
        == 'H := (Hₜ)ₜ≥0'
    )
    assert (
        _format_arxiv_inline_math(
            r'\mathcal{H}_{t}\coloneqq\sigma(H_{s}:s\leq t)',
        )
        == 'Hₜ := σ(Hₛ:s≤t)'
    )
    assert (
        _format_arxiv_inline_math(
            r'\mathcal{H}_{\infty}\coloneqq\vee_{t\geq 0}\mathcal{H}_{t}',
        )
        == 'H_∞ := ∨ₜ≥0 Hₜ'
    )
    assert (
        _format_arxiv_inline_math(
            r'\mathcal{F}_{t}=\mathcal{F}^{B}_{t}\vee\mathcal{H}_{t}',
        )
        == 'Fₜ = F^Bₜ ∨ Hₜ'
    )
    assert (
        _format_arxiv_inline_math(
            r'\lbrace {m},{c},{k},{k}_{\mathrm{g}}\rbrace',
        )
        == '{m,c,k,k_g}'
    )
    assert (
        _format_arxiv_inline_math(
            r'\lbrace {m}_{\mathrm{def}},{k}_{\mathrm{g,def}}\rbrace',
        )
        == '{m_def,k_[g,def]}'
    )
    assert _format_arxiv_inline_math(r'\omega_{\mathrm{def}}') == 'ω_def'
    assert _format_arxiv_inline_math(
        r'{\rm Tr}_{q^{2}/q}(r_{1}x_{1}^{q})',
    ) == 'Tr_q²/q(r₁ x₁^q)'
    assert _format_arxiv_inline_math(r'\mathbbm{1}') == '1'
    assert _format_arxiv_inline_math(r'\mathbbm{1}_{n}') == '1ₙ'
    assert _format_arxiv_inline_math(
        r'\mathbb{P}_{\omega_{1}\backslash D}',
    ) == 'ℙ_ω₁ ∖ D'
    assert _format_arxiv_inline_math(
        r'\mathcal{S}\backslash\lbrace l\rbrace',
    ) == 'S∖{l}'
    assert _format_arxiv_inline_math(r'A_{\text{segment}}') == 'A_segment'
    assert _format_arxiv_inline_math(r'A_{\text{black-box}}') == 'A_black-box'
    assert _format_arxiv_inline_math(r'\dot{y}_{1}') == 'ẏ₁'
    assert _format_arxiv_inline_math(r'\overline{\gamma}_{t}') == 'γ̅ₜ'
    assert (
        _format_arxiv_inline_math(
            r'\overline{\gamma}_{t}=\prod_{i=1}^{t}\gamma_{i}',
        )
        == 'γ̅ₜ=∏ᵢ₌₁ᵗ γᵢ'
    )
    assert _format_arxiv_inline_math(r'\bf w') == 'w'
    assert _format_arxiv_inline_math(r'S_{\bf w}') == 'S_w'
    assert _format_arxiv_inline_math(r'\vec{S}') == 'S⃗'
    assert _format_arxiv_inline_math(r'\eta_{\alpha}-\vec{S}') == 'η_α-S⃗'
    assert _format_arxiv_inline_math(r'\partial_{x}\phi') == '∂ₓϕ'
    assert _format_arxiv_inline_math(r'\partial_{x}\theta') == '∂ₓθ'
    assert (
        _format_arxiv_inline_math(
            r'c^{k}_{\beta}=\int_{0}^{\infty}u^{-\beta-1}(e^{-u}-1)^{k}du',
        )
        == 'cᵏᵦ=∫₀^∞ u⁻ᵝ⁻¹(e⁻ᵘ-1)ᵏ du'
    )
    assert (
        _format_arxiv_inline_math(
            r'\left\lbrace T_{t}\right\rbrace _{t\geq 0}',
        )
        == '{Tₜ}ₜ≥0'
    )
    assert (
        _format_arxiv_inline_math(
            r'\left\lbrace h_{\nu} :\left|\nu\right|=n\right\rbrace',
        )
        == '{h_ν :|ν|=n}'
    )
    assert (
        _format_arxiv_inline_math(
            r'\rho_{p(\cdot),\mu}\left(f/\lambda\right)\lt \infty,',
        )
        == 'ρ_[p(·),μ](f/λ)<∞,'
    )
    assert (
        _format_arxiv_inline_math(
            r'f:\mathbb{R}^{d}\rightarrow\overline{\mathbb{R}}',
        )
        == 'f:ℝᵈ →ℝ̅'
    )
    assert (
        _format_arxiv_inline_math(
            r'\partial_{i}=\frac{\partial}{\partial x_{i}},',
        )
        == '∂ᵢ=(∂)/(∂ xᵢ),'
    )
    assert (
        _format_arxiv_inline_math(
            r'p(x)=p_{\infty}+\frac{A}{(e+\Vert x\Vert )^{q}}',
        )
        == 'p(x)=p_∞+(A)/((e+‖ x‖)^q)'
    )
    assert _format_arxiv_inline_math(r'\mathbf{\lambda}_{0}') == 'λ₀'
    assert (
        _format_arxiv_inline_math(r'\mathbf{\delta}_{\text{sem}}')
        == 'δₛₑₘ'
    )
    assert (
        _format_arxiv_inline_math(
            r'\mathbf{w}^{T}\mathbf{\lambda}_{0}=0',
        )
        == 'wᵀ λ₀=0'
    )
    assert (
        _format_arxiv_inline_math(
            r'\mathbf{w}^{T}\mathbf{\lambda}_{1}\neq 0',
        )
        == 'wᵀ λ₁≠0'
    )
    assert (
        _format_arxiv_inline_math(r'\tilde{\mathbf{\lambda}}_{0}')
        == 'λ̃₀'
    )
    structured_inline = (
        r'\mathbf{D}_{0}=\mathrm{diag}\!\left('
        r'\lambda_{0,1},\lambda_{0,2}\right)'
    )
    assert (
        _format_arxiv_inline_math(structured_inline)
        == 'D₀=diag(λ₀,₁,λ₀,₂)'
    )
    assert (
        _format_arxiv_inline_math(
            r'\{p_{i}+r_{i}\}_{i=1}^{N_{\mathcal{S}}}',
        )
        == r'$\{p_{i}+r_{i}\}_{i=1}^{N_{\mathcal{S}}}$'
    )
    assert (
        _format_arxiv_inline_math(
            r'\sigma=(\sigma_{ij})_{1\leq i,j\leq d}',
        )
        == r'$\sigma=(\sigma_{ij})_{1\leq i,j\leq d}$'
    )
    assert (
        _format_arxiv_inline_math(
            r'\psi\in L_{loc}^{q}(\mathbb{R}^{d})',
        )
        == r'$\psi\in L_{loc}^{q}(\mathbb{R}^{d})$'
    )
    assert (
        _format_arxiv_inline_math(
            r'\frac{1}{\psi}\in L_{loc}^{\infty}(\mathbb{R}^{d})',
        )
        == r'$\frac{1}{\psi}\in L_{loc}^{\infty}(\mathbb{R}^{d})$'
    )
    assert (
        _format_arxiv_inline_math(
            r'\sqrt{\frac{1}{\psi}}(x)\in[0,\infty)',
        )
        == r'$\sqrt{\frac{1}{\psi}}(x)\in[0,\infty)$'
    )
    assert (
        _normalize_arxiv_math_tex(
            r'\sum_{\begin{subarray}{c}i<j\end{subarray}}{\bm{A}}',
            display=False,
        )
        == r'\sum_{\substack{i\lt j}}\mathbf{A}'
    )
    assert (
        _normalize_arxiv_math_tex(r'x\bmod y', display=False)
        == r'x\bmod y'
    )


def test_format_display_math_splits_long_coloneqq_blocks():
    tex = (
        r'\alpha_{1}(x)\coloneqq' + ('x' * 901)
        + r'\quad \alpha_{2}(x)\coloneqq y'
    )

    markdown = _format_arxiv_display_math(tex)

    assert markdown.count('$$') == 4
    assert r'\alpha_{1}(x)\coloneqq' in markdown
    assert r'\alpha_{2}(x)\coloneqq y' in markdown


def test_format_display_math_normalizes_aligned_rows_for_github_katex():
    tex = (
        r'\begin{aligned}'
        r'A & = & B\\'
        r'&= C\\'
        r'{}='
        r'\end{aligned}'
    )

    markdown = _format_arxiv_display_math(tex)

    assert markdown.count('$$') == 2
    assert r'\begin{aligned}' not in markdown
    assert '{}=' not in markdown
    assert 'A = B' in markdown
    assert '{} = C' in markdown


def test_normalize_arxiv_display_math_unwraps_resizebox_and_demotes_cases():
    tex = _normalize_arxiv_math_tex(
        (
            r'\resizebox{433.62pt}{}{{\begin{cases}'
            r'a_{(m);N_{m}}=\cdots=a_{(2);N_{2}}=1\\'
            r'a_{(1);N_{1}}=a_{N_{1}}'
            r'\end{cases}}}'
        ),
        display=True,
    )

    assert r'\resizebox' not in tex
    assert r'\begin{cases}' not in tex
    assert r'\begin{aligned}' in tex
    assert r'a_{(m);N_{m}}=\cdots=a_{(2);N_{2}}=1' in tex


def test_parse_arxiv_raw_supplements():
    xml = '''
    <OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">
      <ListRecords>
        <record>
          <header>
            <identifier>oai:arXiv.org:2411.01830</identifier>
          </header>
          <metadata>
            <arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/">
              <id>2411.01830</id>
              <submitter>Hao Wu</submitter>
              <version version="v1">
                <date>Mon, 04 Nov 2024 06:04:07 GMT</date>
              </version>
              <version version="v2">
                <date>Tue, 05 Nov 2024 06:04:07 GMT</date>
              </version>
            </arXivRaw>
          </metadata>
        </record>
        <resumptionToken>next-page</resumptionToken>
      </ListRecords>
    </OAI-PMH>
    '''
    supplements, token = ArxivOAIHarvester().parse_raw_oai_response(xml)

    assert token == 'next-page'
    assert supplements['2411.01830'].submitter == 'Hao Wu'
    assert supplements['2411.01830'].version == 2


def test_arxiv_oai_harvester_uses_shared_rate_limiter():
    harvester = ArxivOAIHarvester()

    assert harvester.request_rate_limiter is get_request_rate_limiter(
        ARXIV_OAI_RATE_LIMIT_KEY,
        0.0,
        priority='background',
    )
    assert harvester.request_rate_limiter.key == ARXIV_OAI_RATE_LIMIT_KEY
    assert harvester.request_rate_limiter.priority == 'background'
    assert (
        harvester.request_rate_limiter.min_interval_seconds
        >= ARXIV_OAI_MIN_INTERVAL_SECONDS
    )


def test_arxiv_rss_worker_uses_oai_rate_limiter():
    worker = ArxivRSSWorker()

    assert worker.request_rate_limiter is get_request_rate_limiter(
        ARXIV_OAI_RATE_LIMIT_KEY,
        0.0,
        priority='background',
    )
    assert worker.request_rate_limiter.key == ARXIV_OAI_RATE_LIMIT_KEY
    assert (
        worker.request_rate_limiter.min_interval_seconds
        >= ARXIV_OAI_MIN_INTERVAL_SECONDS
    )


def test_parse_arxiv_category_taxonomy_archives_uses_archive_scope():
    html = '''
        <h4>cs.AI <span>(Artificial Intelligence)</span></h4>
        <h4>math.AG <span>(Algebraic Geometry)</span></h4>
        <h4>astro-ph.CO <span>(Cosmology)</span></h4>
    '''

    assert parse_arxiv_category_taxonomy_archives(html) == [
        'astro-ph',
        'cs',
        'math',
    ]


def test_build_arxiv_rss_url_combines_archives_only():
    assert (
        build_arxiv_rss_url(['cs', 'math', 'cs'])
        == f'{ARXIV_RSS_ENDPOINT}/cs+math'
    )


def test_parse_arxiv_rss_response_extracts_insert_metadata():
    xml = '''
    <rss xmlns:arxiv="http://arxiv.org/schemas/atom"
         xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel>
        <item>
          <title>Example RSS Paper</title>
          <link>https://arxiv.org/abs/2605.23908</link>
          <description>
            arXiv:2605.23908v2 Announce Type: new
            Abstract: Example abstract text.
          </description>
          <guid isPermaLink="false">oai:arXiv.org:2605.23908v2</guid>
          <category>cs.AI</category>
          <category>cs.LG</category>
          <pubDate>Tue, 26 May 2026 00:00:00 -0400</pubDate>
          <dc:rights>http://creativecommons.org/licenses/by/4.0/</dc:rights>
          <dc:creator>Alice Example, Bob Example</dc:creator>
        </item>
      </channel>
    </rss>
    '''

    records = parse_arxiv_rss_response(xml)

    assert len(records) == 1
    record = records[0]
    assert record.paper_id == '2605.23908'
    assert record.version == 2
    assert record.title == 'Example RSS Paper'
    assert record.abstract == 'Example abstract text.'
    assert record.categories == ['cs.AI', 'cs.LG']
    assert record.authors == ['Alice Example', 'Bob Example']
    assert record.license == 'http://creativecommons.org/licenses/by/4.0/'
    assert record.created.year == 2026


@pytest.mark.anyio
async def test_arxiv_rss_worker_inserts_only_new_rows():
    taxonomy_html = '''
        <h4>cs.AI <span>(Artificial Intelligence)</span></h4>
        <h4>math.AG <span>(Algebraic Geometry)</span></h4>
    '''
    rss_xml = '''
    <rss xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel>
        <item>
          <title>Existing Paper</title>
          <link>https://arxiv.org/abs/2605.00001</link>
          <description>arXiv:2605.00001v1 Abstract: Old.</description>
          <guid>oai:arXiv.org:2605.00001v1</guid>
          <category>cs.AI</category>
          <pubDate>Tue, 26 May 2026 00:00:00 -0400</pubDate>
          <dc:creator>Alice</dc:creator>
        </item>
        <item>
          <title>New Paper</title>
          <link>https://arxiv.org/abs/2605.00002</link>
          <description>arXiv:2605.00002v1 Abstract: New.</description>
          <guid>oai:arXiv.org:2605.00002v1</guid>
          <category>math.AG</category>
          <pubDate>Tue, 26 May 2026 00:00:00 -0400</pubDate>
          <dc:creator>Bob</dc:creator>
        </item>
      </channel>
    </rss>
    '''
    feed_url = f'{ARXIV_RSS_ENDPOINT}/cs+math'
    calls = []
    execute_calls = []
    claim_calls = []
    release_calls = []

    class FakeResponse:
        def __init__(self, text):
            self.status_code = 200
            self.text = text

        def raise_for_status(self):
            return None

    class FakeRateLimiter:
        key = ARXIV_OAI_RATE_LIMIT_KEY

        async def get(self, url, *, params, headers, timeout):
            del params, timeout
            assert headers['Cache-Control'] == 'no-cache'
            assert headers['Pragma'] == 'no-cache'
            calls.append(url)
            if url == ARXIV_CATEGORY_TAXONOMY_URL:
                return FakeResponse(taxonomy_html)
            if url == feed_url:
                return FakeResponse(rss_xml)
            raise AssertionError(f'unexpected url: {url}')

    async def fake_existing_ids(paper_ids):
        assert paper_ids == ['2605.00001', '2605.00002']
        return {'2605.00001'}

    async def fake_execute_query(sql, values):
        execute_calls.append((sql, values))
        return []

    async def fake_claim(**kwargs):
        claim_calls.append(kwargs)
        return True

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    now = [100.0]
    worker = ArxivRSSWorker(
        interval_seconds=3600,
        request_rate_limiter=FakeRateLimiter(),
        time_fn=lambda: now[0],
        execute_query_fn=fake_execute_query,
        fetch_existing_ids_fn=fake_existing_ids,
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
        worker_id='11111111-1111-1111-1111-111111111111',
    )

    result = await worker.run_cycle()
    second = await worker.run_cycle()

    assert calls == [ARXIV_CATEGORY_TAXONOMY_URL, feed_url]
    assert result['stats']['fetched'] == 2
    assert result['stats']['deduped'] == 2
    assert result['stats']['inserted'] == 1
    assert result['stats']['updated'] == 0
    assert result['stats']['skipped_existing'] == 1
    assert result['stats']['skipped'] == 1
    assert second is None
    assert claim_calls == [{
        'task_key': 'rss:arxiv',
        'task_type': 'rss:arxiv',
        'worker_id': '11111111-1111-1111-1111-111111111111',
        'lease_seconds': 3600,
    }]
    assert release_calls == []
    assert len(execute_calls) == 1
    assert 'ON CONFLICT (id) DO NOTHING' in execute_calls[0][0]
    rows = json.loads(execute_calls[0][1][0])
    assert [row['id'] for row in rows] == ['2605.00002']
    assert rows[0]['title'] == 'New Paper'


@pytest.mark.anyio
async def test_arxiv_rss_worker_skips_cycle_when_claim_is_busy():
    claim_calls = []
    calls = []

    class FakeRateLimiter:
        key = ARXIV_OAI_RATE_LIMIT_KEY

        async def get(self, url, *, params, headers, timeout):
            del url, params, headers, timeout
            calls.append('unexpected')
            raise AssertionError('RSS worker should not fetch without claim')

    async def fake_claim(**kwargs):
        claim_calls.append(kwargs)
        return False

    async def fake_release(**kwargs):
        raise AssertionError(f'unexpected release: {kwargs}')

    now = [100.0]
    worker = ArxivRSSWorker(
        interval_seconds=3600,
        request_rate_limiter=FakeRateLimiter(),
        time_fn=lambda: now[0],
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
        worker_id='22222222-2222-2222-2222-222222222222',
    )

    result = await worker.run_cycle()

    assert result is None
    assert calls == []
    assert claim_calls == [{
        'task_key': 'rss:arxiv',
        'task_type': 'rss:arxiv',
        'worker_id': '22222222-2222-2222-2222-222222222222',
        'lease_seconds': 3600,
    }]
    assert worker.next_run_at == 100.0 + ARXIV_OAI_MIN_INTERVAL_SECONDS


@pytest.mark.anyio
async def test_arxiv_rss_worker_releases_claim_when_upstream_busy():
    claim_calls = []
    release_calls = []

    class FakeRateLimiter:
        key = ARXIV_OAI_RATE_LIMIT_KEY

        async def get(self, url, *, params, headers, timeout):
            del url, params, headers, timeout
            raise UpstreamBusyError('busy')

    async def fake_claim(**kwargs):
        claim_calls.append(kwargs)
        return True

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    now = [100.0]
    worker = ArxivRSSWorker(
        interval_seconds=3600,
        request_rate_limiter=FakeRateLimiter(),
        time_fn=lambda: now[0],
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
        worker_id='33333333-3333-3333-3333-333333333333',
    )

    result = await worker.run_cycle()

    assert result['stats']['deferred'] == 1
    assert claim_calls == [{
        'task_key': 'rss:arxiv',
        'task_type': 'rss:arxiv',
        'worker_id': '33333333-3333-3333-3333-333333333333',
        'lease_seconds': 3600,
    }]
    assert release_calls == [{
        'task_key': 'rss:arxiv',
        'worker_id': '33333333-3333-3333-3333-333333333333',
    }]


def test_arxiv_pdf_id_candidates_restore_legacy_archive_prefix():
    assert arxiv_pdf_id_candidates('9108001', ['hep-th']) == [
        '9108001',
        'hep-th/9108001',
    ]
    assert arxiv_pdf_id_candidates('9201275', ['math.DS', 'math-ph']) == [
        '9201275',
        'math/9201275',
        'math-ph/9201275',
    ]
    assert arxiv_pdf_id_candidates('2411.01830', ['cs.AI']) == [
        '2411.01830',
    ]


@pytest.mark.anyio
async def test_arxiv_oai_enrich_keeps_records_when_raw_supplement_busy(
    monkeypatch,
):
    async def fake_fetch_raw_supplements(harvest_date):
        raise UpstreamBusyError('arxiv raw busy')

    record = ArxivRecord(
        paper_id='2411.01830',
        submitter='',
        title='Example',
        abstract='Abstract text',
        authors=['Hao Wu'],
        comments='',
        journal_ref='',
        doi='',
        report_no='',
        categories=['cs.CL'],
        license='',
        created=datetime(2024, 11, 5),
        updated=None,
        version=1,
    )
    harvester = ArxivOAIHarvester()
    monkeypatch.setattr(
        harvester,
        'fetch_raw_supplements',
        fake_fetch_raw_supplements,
    )

    records = await harvester.enrich_records(
        [record],
        HarvestTask(record.created.date(), None, False),
    )

    assert records == [record]
    assert records[0].version == 1


@pytest.mark.anyio
async def test_arxiv_oai_persist_upserts_metadata(monkeypatch):
    calls = {}

    async def fake_existing_ids(paper_ids):
        assert paper_ids == ['2411.01830']
        return {'2411.01830'}

    async def fake_execute_query(sql, values):
        calls['sql'] = sql
        calls['values'] = values
        return []

    monkeypatch.setattr('lib.arxiv.fetch_existing_ids', fake_existing_ids)
    monkeypatch.setattr('lib.arxiv.execute_query', fake_execute_query)

    record = ArxivRecord(
        paper_id='2411.01830',
        submitter='Hao Wu',
        title='Example',
        abstract='Abstract text',
        authors=['Hao Wu'],
        comments='',
        journal_ref='',
        doi='10.48550/arXiv.2411.01830',
        report_no='',
        categories=['cs.CL'],
        license='',
        created=datetime(2024, 11, 5),
        updated=None,
        version=2,
    )

    inserted, updated, skipped = await ArxivOAIHarvester().persist_records([
        record,
    ])

    assert inserted == 0
    assert updated == 1
    assert skipped == 0
    rows = json.loads(calls['values'][0])
    assert rows == [{
        'id': '2411.01830',
        'submitter': 'Hao Wu',
        'authors': ['Hao Wu'],
        'title': 'Example',
        'comments': '',
        'journal_ref': '',
        'doi': '10.48550/arXiv.2411.01830',
        'report_no': '',
        'categories': ['cs.CL'],
        'version': 2,
        'license': '',
        'abstract': 'Abstract text',
        'publish_date': 20241105,
    }]
    assert "NULLIF(EXCLUDED.title, '')" in calls['sql']
    assert 'WHEN EXCLUDED.version > existing.version' in calls['sql']
    assert 'existing.stage' not in calls['sql']
    assert 'updated_at = CURRENT_TIMESTAMP' in calls['sql']


@pytest.mark.anyio
async def test_download_arxiv_pdf_prefers_gcs_before_official(monkeypatch):
    calls = []
    expected = b'%PDF-test'

    async def fake_download_resource(url: str, timeout: float = 30.0):
        del timeout
        calls.append(url)
        if url == build_gcs_url('1706.03762', 'v2'):
            return expected
        raise AssertionError(f'unexpected fallback url: {url}')

    monkeypatch.setattr('lib.arxiv.download_resource', fake_download_resource)

    content = await download_arxiv_pdf('1706.03762', ['v1', 'v2'])

    assert content == expected
    assert calls == [build_gcs_url('1706.03762', 'v2')]


@pytest.mark.anyio
async def test_download_arxiv_pdf_falls_back_to_official(monkeypatch):
    calls = []
    expected = b'%PDF-fallback'

    async def fake_download_resource(
        url: str,
        timeout: float = 30.0,
        **kwargs,
    ):
        del timeout
        del kwargs
        calls.append(url)
        if url == 'https://arxiv.org/pdf/1706.03762.pdf':
            return expected
        raise RuntimeError('mirror miss')

    monkeypatch.setattr('lib.arxiv.download_resource', fake_download_resource)

    content = await download_arxiv_pdf('1706.03762', ['v1', 'v2'])

    assert content == expected
    assert calls == [
        build_gcs_url('1706.03762', 'v2'),
        build_gcs_url('1706.03762', 'v1'),
        'https://arxiv.org/pdf/1706.03762.pdf',
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    'paper_id,versions',
    [
        ('astro-ph/9901001', ['v1']),
        ('1706.03762', ['v1']),
    ],
)
async def test_download_arxiv_pdf_real(paper_id: str, versions: list[str]):
    content = await download_arxiv_pdf(paper_id, versions)
    assert content is not None
    assert isinstance(content, bytes)
    assert len(content) > 1024
    assert content.startswith(b'%PDF')
