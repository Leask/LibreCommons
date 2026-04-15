import base64

import pytest

from lib.arxiv import (
    ArxivOAIHarvester,
    _clean_markdown_text,
    _format_arxiv_display_math,
    _format_arxiv_inline_math,
    _normalize_arxiv_math_tex,
    build_arxiv_html_url,
    build_gcs_url,
    download_arxiv_pdf,
    pack_arxiv_html_markdown,
)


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
        or "##### WMAR(NeurIPS'25)" in markdown
    )
    assert 'Unsupported math class:\nC=x+y.' in markdown
    assert '$$\nx_i=f_i(x_j)\\quad i=1,\\dots,n\n$$' in markdown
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
    assert '![Refer to caption](data:image/svg+xml;base64,' in markdown
    assert 'Figure 1.' in markdown
    assert 'Inline SVG diagram.' in markdown
    assert '\\begin{overpic}' not in markdown
    assert 'Overpic fallback should stay out of markdown.' in markdown
    assert 'Algorithm body should stay as text.' in markdown
    assert '\\begin{bmatrix}' in markdown
    assert 'a&b\\\\' in markdown
    assert 'c&d\\end{bmatrix}' in markdown
    assert '![Refer to caption]()' not in markdown
    assert 'Navigation should be removed' not in markdown
    assert 'window.evil' not in markdown
    assert (
        '![Figure 1](https://arxiv.org/html/2411.01830v1/x1.png)'
        in markdown
    )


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

    assert r'\vert ' in cleaned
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


def test_clean_markdown_separates_adjacent_inline_math():
    cleaned = _clean_markdown_text(r'foo $\alpha$$\beta$ bar')

    assert cleaned == r'foo $\alpha$ $\beta$ bar'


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
            r'f_{0}=$806\text{\,}\mathrm{kHz}$',
            display=False,
        )
        == r'f_{0}=806\text{\,}\mathrm{kHz}'
    )
    assert (
        _normalize_arxiv_math_tex(r'P^{*}_{\mathcal{O}}', display=False)
        == r'P^{\ast }_{\mathcal{O}}'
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
    assert _format_arxiv_inline_math(r'\beta~\approx~300') == 'β ≈ 300'
    assert _format_arxiv_inline_math(r'\pm 20{\%}') == '± 20%'
    assert _format_arxiv_inline_math(r'x^{2}_{h}') == 'x²ₕ'
    assert _format_arxiv_inline_math(r'M^{\beta}_{l}') == 'Mᵝₗ'
    assert (
        _format_arxiv_inline_math(
            r'{}_{\mathrm{{(NeurIPS^{\prime}25)}}}',
        )
        == "(NeurIPS'25)"
    )
    assert (
        _format_arxiv_inline_math(
            r'{{}^{\hat{g}}{P^{\ast }_{\mathcal{O}}}}',
        )
        == 'ĝP∗_O'
    )
    assert (
        _format_arxiv_inline_math(
            r'{{}^{\hat{g}}{\overline{P}^{\ast }_{\mathcal{O}}}}',
        )
        == 'ĝP̅∗_O'
    )
    assert (
        _format_arxiv_inline_math(
            r'{}^{\hat{g}}\hat{P}^{\ast }_{\mathcal{O},t}'
            r'=\hat{\phi}_{t}+\hat{\rho}_{t}',
        )
        == 'ĝP̂∗_O,t=ϕ̂ₜ+ρ̂ₜ'
    )
    assert (
        _format_arxiv_inline_math(
            r'{{}^{\hat{g}}{P^{\ast }_{\mathcal{O}}}}=\phi_{0}+\rho_{0}',
        )
        == 'ĝP∗_O=ϕ₀+ρ₀'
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
    assert _format_arxiv_inline_math(r'\dot{y}_{1}') == 'ẏ₁'
    assert _format_arxiv_inline_math(r'\overline{\gamma}_{t}') == 'γ̅ₜ'
    assert (
        _format_arxiv_inline_math(
            r'\overline{\gamma}_{t}=\prod_{i=1}^{t}\gamma_{i}',
        )
        == 'γ̅ₜ=∏ᵢ₌₁ᵗ γᵢ'
    )
    assert _format_arxiv_inline_math(r'\bf w') == 'w'
    assert _format_arxiv_inline_math(r'S_{\bf w}') == 'S_w'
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
        == r'$\tilde{\mathbf{\lambda}}_{0}$'
    )
    structured_inline = (
        r'\mathbf{D}_{0}=\mathrm{diag}\!\left('
        r'\lambda_{0,1},\lambda_{0,2}\right)'
    )
    assert (
        _format_arxiv_inline_math(structured_inline)
        == f'${structured_inline}$'
    )
    assert (
        _format_arxiv_inline_math(
            r'\{p_{i}+r_{i}\}_{i=1}^{N_{\mathcal{S}}}',
        )
        == r'$\{p_{i}+r_{i}\}_{i=1}^{N_{\mathcal{S}}}$'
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
