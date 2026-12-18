// ServerWorld - Hybrid Question & Option Rendering Engine (Online & Offline)
(function (global) {
  'use strict';

  function escHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function sanitizeHtmlFragment(html) {
    if (!html) return '';
    const tpl = document.createElement('template');
    tpl.innerHTML = String(html);
    const blockedTags = ['script', 'iframe', 'object', 'embed', 'link', 'meta', 'base', 'form'];
    blockedTags.forEach(tag => {
      tpl.content.querySelectorAll(tag).forEach(el => el.remove());
    });
    tpl.content.querySelectorAll('*').forEach(el => {
      for (const attr of [...el.attributes]) {
        const name = attr.name.toLowerCase();
        const val = (attr.value || '').trim().toLowerCase();
        if (name.startsWith('on') || val.startsWith('javascript:') || val.startsWith('vbscript:')) {
          el.removeAttribute(attr.name);
        }
      }
    });
    return tpl.innerHTML;
  }

  function sanitizeSvgFragment(svgStr) {
    if (!svgStr) return '';
    const cleaned = sanitizeHtmlFragment(svgStr);
    return '<div class="sw-svg-wrap" style="max-width:100%;overflow-x:auto;margin:8px 0">' + cleaned + '</div>';
  }

  function resolveAssetSrc(src) {
    if (!src) return '';
    const s = String(src).trim();
    if (s.startsWith('http') || s.startsWith('data:') || s.startsWith('/') || s.startsWith('media.php')) return s;
    return (s.startsWith('uploads/') ? '' : 'uploads/') + s;
  }

  function renderTextOrMathHtml(val, blockType) {
    const raw = String(val || '').trim();
    if (!raw) return '';
    // Support inline <img> tags if present in legacy question text (sanitized)
    if (/<img\s+[^>]*>/i.test(raw) || /<table[\s>]/i.test(raw)) {
      return '<div class="sw-rich-block">' + sanitizeHtmlFragment(raw) + '</div>';
    }
    let formatted = escHtml(raw).replace(/\n/g, '<br>');
    // If CHEMISTRY block uses \ce{...} without $ delimiters, wrap for KaTeX mhchem auto-render
    if (blockType === 'CHEMISTRY' && /\\ce\{/.test(raw) && !/\$/.test(raw)) {
      formatted = '$' + formatted + '$';
    } else if (blockType === 'MATH' && !/\$|\\\(|\\\[/.test(raw) && /\\[a-zA-Z]+/.test(raw)) {
      formatted = '$' + formatted + '$';
    }
    return '<div class="sw-text-math-block" style="line-height:1.6;word-break:break-word">' + formatted + '</div>';
  }

  function renderTableBlockHtml(val) {
    if (!val) return '';
    if (typeof val === 'string' && /<table[\s>]/i.test(val)) {
      return '<div class="sw-table-wrap" style="overflow-x:auto;margin:8px 0">' + sanitizeHtmlFragment(val) + '</div>';
    }
    // Support 2D array or pipe-separated rows
    let rows = [];
    if (Array.isArray(val)) {
      rows = val;
    } else {
      rows = String(val).split(/\r?\n/).filter(Boolean).map(r => r.split('|').map(c => c.trim()));
    }
    if (!rows.length) return '';
    let html = '<div class="sw-table-wrap" style="overflow-x:auto;margin:8px 0"><table style="width:100%;border-collapse:collapse;font-size:13px;background:#fff">';
    rows.forEach((cols, rIdx) => {
      const tag = rIdx === 0 ? 'th' : 'td';
      const bg = rIdx === 0 ? 'background:#f1f5f9;font-weight:700;' : '';
      html += '<tr>' + cols.map(c => `<${tag} style="${bg}border:1px solid #cbd5e1;padding:6px 10px;text-align:left">${escHtml(c)}</${tag}>`).join('') + '</tr>';
    });
    html += '</table></div>';
    return html;
  }

  function renderContentBlocksHtml(blocks, opts) {
    const o = opts || {};
    if (!Array.isArray(blocks) || blocks.length === 0) return '';
    let html = '';
    blocks.forEach(b => {
      if (!b) return;
      const type = String(b.type || 'TEXT').toUpperCase();
      let val = b.value !== undefined ? b.value : (b.content || '');
      if (type === 'IMAGE' && !val && b.ref === 'image' && o.question) {
        val = o.question.image || o.question.img || o.question.image_url || '';
      } else if (type === 'IMAGE' && !val && b.ref === 'optionImage' && o.question && Array.isArray(o.question.optionImages)) {
        val = o.question.optionImages[b.index] || '';
      }
      if (type === 'IMAGE') {
        const src = resolveAssetSrc(val);
        if (!src) return;
        const maxH = o.isOption ? '120px' : '460px';
        const clickAttr = o.disableZoom ? '' : 'onclick="if(typeof openInExamImageZoom===\'function\'){event.preventDefault();event.stopPropagation();openInExamImageZoom(this.src);}"';
        html += `
          <div class="mtz-q-image-wrap" style="margin:${o.isOption ? '4px 0' : '10px 0'};text-align:${o.isOption ? 'left' : 'center'}">
            <img src="${escHtml(src)}" alt="Diagram" class="mtz-q-img" style="max-width:100%;max-height:${maxH};width:auto;height:auto;object-fit:contain;border-radius:6px;border:1px solid #e2e8f0;background:#fff" ${clickAttr} onerror="this.closest('.mtz-q-image-wrap').style.display='none'" title="${o.disableZoom ? '' : 'Click to enlarge diagram'}">
            ${o.isOption || o.disableZoom ? '' : '<div style="font-size:12px;color:#64748b;margin-top:4px">🔍 Click diagram to zoom (optional)</div>'}
          </div>
        `;
      } else if (type === 'SVG') {
        html += sanitizeSvgFragment(val);
      } else if (type === 'TABLE') {
        html += renderTableBlockHtml(val);
      } else if (type === 'MIXED' && Array.isArray(val)) {
        html += renderContentBlocksHtml(val, o);
      } else {
        html += renderTextOrMathHtml(val, type);
      }
    });
    return html;
  }

  function renderQuestionStatement(q) {
    if (!q) return '';
    let html = '';
    const passage = q.passage || q.paragraph || q.context || '';
    if (passage && String(passage).trim()) {
      html += `
        <div class="sw-passage-box" style="background:#f8fafc;border-left:4px solid #0284c7;border-radius:6px;padding:12px 16px;margin-bottom:14px">
          <div style="font-weight:700;color:#0369a1;font-size:13px;margin-bottom:6px">📖 Reference Passage / Comprehension</div>
          <div style="font-size:13px;line-height:1.6;color:#1e293b;white-space:pre-wrap">${escHtml(passage)}</div>
        </div>
      `;
    }

    if (Array.isArray(q.content_blocks) && q.content_blocks.length > 0) {
      html += renderContentBlocksHtml(q.content_blocks, { isOption: false, question: q });
      return html;
    }

    // Legacy fallback: q.q + q.image + q.svg
    const text = q.q || q.question || q.text || '';
    if (text) {
      html += renderTextOrMathHtml(text, 'TEXT');
    }
    const img = q.image || q.img || q.image_url;
    if (img) {
      html += renderContentBlocksHtml([{ type: 'IMAGE', value: img }], { isOption: false });
    }
    if (q.svg) {
      html += sanitizeSvgFragment(q.svg);
    }
    return html;
  }

  function renderOptionContent(q, optIndex, legacyText) {
    if (q && Array.isArray(q.options_structured) && Array.isArray(q.options_structured[optIndex]) && q.options_structured[optIndex].length > 0) {
      return renderContentBlocksHtml(q.options_structured[optIndex], { isOption: true, disableZoom: true, question: q });
    }
    let html = '';
    if (q && Array.isArray(q.optionImages) && q.optionImages[optIndex]) {
      html += renderContentBlocksHtml([{ type: 'IMAGE', value: q.optionImages[optIndex] }], { isOption: true, disableZoom: true });
    }
    if (legacyText !== undefined && legacyText !== null) {
      const txt = String(legacyText).trim();
      const hasImg = q && Array.isArray(q.optionImages) && q.optionImages[optIndex];
      if (txt && (!hasImg || !/^Option\s+[1-4A-D]$/i.test(txt))) {
        html += renderTextOrMathHtml(txt, 'TEXT');
      }
    }
    return html || escHtml('Option ' + (optIndex + 1));
  }

  function renderMathInContainer(el) {
    if (!el || typeof global.renderMathInElement !== 'function') return;
    try {
      global.renderMathInElement(el, {
        delimiters: [
          { left: '$$', right: '$$', display: true },
          { left: '\\[', right: '\\]', display: true },
          { left: '$', right: '$', display: false },
          { left: '\\(', right: '\\)', display: false }
        ],
        throwOnError: false,
        strict: false
      });
    } catch (e) {
      console.warn('KaTeX render warning:', e);
    }
  }

  global.SWRenderer = {
    sanitizeHtml: sanitizeHtmlFragment,
    sanitizeSvg: sanitizeSvgFragment,
    renderBlocks: renderContentBlocksHtml,
    renderQuestion: renderQuestionStatement,
    renderOption: renderOptionContent,
    renderMath: renderMathInContainer
  };
})(window);
