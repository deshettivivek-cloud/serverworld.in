'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');

require(path.resolve(__dirname, '../assets/sw_question_renderer.js'));
const SWRenderer = globalThis.SWRenderer;
assert(SWRenderer, 'SWRenderer must be attached to globalThis');

const fixtures = JSON.parse(
  fs.readFileSync(path.resolve(__dirname, 'question_renderer_fixtures.json'), 'utf8')
);

// 1. Text + diagram + paragraph preservation
{
  const html = SWRenderer.renderQuestion(fixtures.text_plus_diagram, { isAdmin: true });
  assert(html.includes('<p class="sw-paragraph"'), 'Should preserve multiple paragraphs');
  assert(html.includes('media.php?exam=1797130987555&amp;asset='), 'Should preserve media.php asset URL');
  assert(html.indexOf('conducting ring') < html.indexOf('<img '), 'Text should appear before diagram');
}

// 2. Four image options labeled A-D (renderer outputs each option image + text)
{
  const letters = ['A', 'B', 'C', 'D'];
  letters.forEach((ltr, idx) => {
    const optHtml = SWRenderer.renderOption(
      fixtures.four_image_options,
      idx,
      fixtures.four_image_options.opts[idx],
      { isAdmin: false }
    );
    assert(optHtml.includes('<img '), `Option ${ltr} should render an image`);
    assert(optHtml.includes('media.php?exam=1797130987555&amp;asset='), `Option ${ltr} should use media.php URL`);
  });
}

// 3. Structured matching table
{
  const html = SWRenderer.renderQuestion(fixtures.matching_table, { isAdmin: false });
  assert(html.includes('<table class="sw-structured-table"'), 'Should render structured table');
  assert(html.includes('<thead>'), 'Should render table header');
  assert(html.includes('List-I (Quantity)'), 'Should render header text');
  assert(html.includes('Magnetic flux'), 'Should render row text');

  // Pipe-separated table fallback
  const pipeHtml = SWRenderer.renderTable('Col A | Col B\n1 | 2');
  assert(pipeHtml.includes('<th>') || pipeHtml.includes('<th '), 'Pipe table should render th');
  assert(pipeHtml.includes('<td>') || pipeHtml.includes('<td '), 'Pipe table should render td');
}

// 4. Equation-heavy question (KaTeX + mhchem \ce)
{
  const html = SWRenderer.renderQuestion(fixtures.equation_heavy, { isAdmin: false });
  assert(html.includes('$$I = \\int_0^{\\pi/2}'), 'Should preserve display math delimiters');
  assert(html.includes('$\\ce{2H2 + O2 -&gt; 2H2O}$'), 'Should wrap CHEMISTRY \\ce{} in $...$');
}

// 5. Missing/unresolved image: admin placeholder vs candidate non-diagnostic view
{
  const adminHtml = SWRenderer.renderQuestion(fixtures.missing_image, { isAdmin: true });
  assert(adminHtml.includes('sw-img-missing-admin'), 'Admin view must show missing image placeholder');
  assert(adminHtml.includes('admin review required'), 'Admin placeholder must explain review is needed');
  assert(!adminHtml.includes('<img '), 'Admin placeholder must not emit broken <img>');

  const candHtml = SWRenderer.renderQuestion(fixtures.missing_image, { isAdmin: false });
  assert(!candHtml.includes('sw-img-missing-admin'), 'Candidate view must not expose admin placeholder');
  assert(!candHtml.includes('admin review'), 'Candidate view must not expose admin diagnostics');
  assert(!candHtml.includes('<img '), 'Candidate view must not emit broken <img>');
}

// 6. Ordinary text escaping
{
  const html = SWRenderer.renderQuestion(fixtures.unsafe_text, { isAdmin: false });
  assert(!html.includes('<script>'), 'Must escape <script> in ordinary text');
  assert(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'), 'Should escape script tags cleanly');
  assert(html.includes('$x &lt; 5$ &amp; $y &gt; 2$'), 'Should escape <, >, & in text');
}

// 7. Verify real exams.json Exam 15 Q28 and Q60 render cleanly
{
  const examsPath = path.resolve(__dirname, '../exams.json');
  if (fs.existsSync(examsPath)) {
    const exams = JSON.parse(fs.readFileSync(examsPath, 'utf8'));
    const mains = exams.find(e => String(e.id) === '1797130987555');
    if (mains && Array.isArray(mains.questions)) {
      const q28 = mains.questions[27];
      const q60 = mains.questions[59];
      const q28Html = SWRenderer.renderQuestion(q28, { isAdmin: true });
      assert(q28Html.includes('media.php?exam=1797130987555&amp;asset='), 'Real Q28 should render diagram');
      [0, 1, 2, 3].forEach(i => {
        const oHtml = SWRenderer.renderOption(q60, i, q60.opts[i], { isAdmin: true });
        assert(oHtml.includes('<img '), `Real Q60 option ${i} should render option image`);
      });
    }
  }
}

console.log('ALL_QUESTION_RENDERER_TESTS_PASSED');
