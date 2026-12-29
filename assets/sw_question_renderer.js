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

  function isSafeMediaUrl(url) {
    if (!url) return false;
    const s = String(url).trim().toLowerCase();
    if (s.startsWith('javascript:') || s.startsWith('vbscript:')) return false;
    if (s.startsWith('data:')) {
      return /^data:image\/(png|jpeg|jpg|gif|webp);base64,/i.test(s);
    }
    return true;
  }

  function sanitizeHtmlFragment(html) {
    if (!html) return '';
    if (typeof document === 'undefined') {
      return escHtml(html);
    }
    const tpl = document.createElement('template');
    tpl.innerHTML = String(html);
    const blockedTags = [
      'script', 'iframe', 'object', 'embed', 'link', 'meta', 'base', 'form',
      'style', 'foreignobject', 'use', 'animate', 'set'
    ];
    blockedTags.forEach(tag => {
      tpl.content.querySelectorAll(tag).forEach(el => el.remove());
    });
    tpl.content.querySelectorAll('*').forEach(el => {
      for (const attr of [...el.attributes]) {
        const name = attr.name.toLowerCase();
        const val = (attr.value || '').trim();
        const lower = val.toLowerCase();
        if (name.startsWith('on') || name === 'srcdoc' || name === 'style') {
          el.removeAttribute(attr.name);
        } else if (
          (name === 'src' || name === 'href' || name === 'xlink:href') &&
          !isSafeMediaUrl(val)
        ) {
          el.removeAttribute(attr.name);
        } else if (lower.startsWith('javascript:') || lower.startsWith('vbscript:')) {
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
    if (typeof src === 'object') {
      src = src.url || src.src || src.path || src.filename || '';
    }
    const s = String(src || '').trim();
    if (!s) return '';
    if (!isSafeMediaUrl(s)) return '';
    if (
      s.startsWith('http://') ||
      s.startsWith('https://') ||
      s.startsWith('data:') ||
      s.startsWith('/') ||
      s.startsWith('media.php') ||
      s.startsWith('uploads/')
    ) {
      return s;
    }
    return 'uploads/' + s;
  }

  function renderMissingImageHtml(isAdmin, diagLabel, isOption) {
    if (isAdmin) {
      const detail = diagLabel ? ' (' + escHtml(diagLabel) + ')' : '';
      return (
        '<div class="sw-img-missing-admin" role="status" style="margin:' + (isOption ? '4px 0' : '8px 0') +
        ';padding:8px 12px;border:1.5px dashed #f59e0b;border-radius:6px;background:#fffbeb;color:#92400e;font-size:12px;font-weight:600;display:inline-flex;align-items:center;gap:6px;max-width:100%">' +
        '<span>&#9888;&#65039;</span>' +
        '<span>Missing or unresolved image &mdash; admin review required' + detail + '</span>' +
        '</div>'
      );
    }
    if (isOption) {
      return '<span class="sw-opt-img-unavailable" style="color:#64748b;font-size:12px;font-style:italic">[Image unavailable]</span>';
    }
    return '';
  }

  function handleImageError(imgEl, isAdmin, diagLabel) {
    if (!imgEl) return;
    const isOpt = imgEl.dataset && imgEl.dataset.isOption === '1';
    const wrap = imgEl.closest ? imgEl.closest('.mtz-q-image-wrap') : null;
    if (isAdmin) {
      const placeholder = renderMissingImageHtml(true, diagLabel, isOpt);
      if (wrap) {
        wrap.innerHTML = placeholder;
      } else {
        imgEl.outerHTML = placeholder;
      }
      return;
    }
    if (isOpt && wrap) {
      wrap.innerHTML = renderMissingImageHtml(false, '', true);
    } else if (wrap) {
      wrap.style.display = 'none';
    } else {
      imgEl.style.display = 'none';
    }
  }

  function formatParagraphsHtml(raw) {
    const normalized = String(raw || '').replace(/\r\n?/g, '\n').trim();
    if (!normalized) return '';
    const paragraphs = normalized.split(/\n{2,}/);
    if (paragraphs.length === 1) {
      return escHtml(paragraphs[0]).replace(/\n/g, '<br>');
    }
    return paragraphs.map((p, idx) => {
      const mb = idx === paragraphs.length - 1 ? '0' : '8px';
      return '<p class="sw-paragraph" style="margin:0 0 ' + mb + ' 0">' + escHtml(p).replace(/\n/g, '<br>') + '</p>';
    }).join('');
  }

  function renderTextOrMathHtml(val, blockType) {
    const raw = String(val || '').trim();
    if (!raw) return '';
    // Support inline <img> or <table> tags if present in legacy question text (sanitized)
    if (/<img\s+[^>]*>/i.test(raw) || /<table[\s>]/i.test(raw)) {
      return '<div class="sw-rich-block">' + sanitizeHtmlFragment(raw) + '</div>';
    }
    let formatted = formatParagraphsHtml(raw);
    // If CHEMISTRY block uses \ce{...} without $ delimiters, wrap for KaTeX mhchem auto-render
    if (blockType === 'CHEMISTRY' && /\\ce\{/.test(raw) && !/\$/.test(raw)) {
      formatted = '$' + formatted + '$';
    } else if (blockType === 'MATH' && !/\$|\\\(|\\\[/.test(raw) && /\\[a-zA-Z]+/.test(raw)) {
      formatted = '$' + formatted + '$';
    }
    return '<div class="sw-text-math-block" style="line-height:1.6;word-break:break-word">' + formatted + '</div>';
  }

  function renderTableCells(cols, tag, bg) {
    return '<tr>' + cols.map(c => {
      const cellStr = (c === null || c === undefined) ? '' : String(c);
      const cellHtml = escHtml(cellStr).replace(/\r\n?/g, '\n').replace(/\n/g, '<br>');
      return `<${tag} style="${bg}border:1px solid #cbd5e1;padding:6px 10px;text-align:left;vertical-align:top">${cellHtml}</${tag}>`;
    }).join('') + '</tr>';
  }

  function renderTableBlockHtml(val) {
    if (!val) return '';
    let data = val;
    if (typeof data === 'string') {
      const trimmed = data.trim();
      if (!trimmed) return '';
      if (/<table[\s>]/i.test(trimmed)) {
        return '<div class="sw-table-wrap" style="overflow-x:auto;margin:8px 0">' + sanitizeHtmlFragment(trimmed) + '</div>';
      }
      if ((trimmed.startsWith('{') && trimmed.endsWith('}')) || (trimmed.startsWith('[') && trimmed.endsWith(']'))) {
        try {
          data = JSON.parse(trimmed);
        } catch (_e) {
          // Fall through to pipe-separated parsing
        }
      }
    }

    let headers = null;
    let rows = [];
    let caption = '';

    if (data && typeof data === 'object' && !Array.isArray(data)) {
      caption = data.caption || data.title || '';
      const rawHeaders = data.headers || data.columns;
      if (Array.isArray(rawHeaders) && rawHeaders.length > 0) {
        headers = rawHeaders;
      }
      if (Array.isArray(data.rows)) {
        rows = data.rows.map(r => Array.isArray(r) ? r : (r && typeof r === 'object' ? Object.values(r) : [r]));
      }
    } else if (Array.isArray(data)) {
      rows = data.map(r => Array.isArray(r) ? r : [r]);
      if (rows.length > 1) {
        headers = rows[0];
        rows = rows.slice(1);
      }
    } else if (typeof data === 'string') {
      const lines = data.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
      const parsed = [];
      lines.forEach(line => {
        if (/^\|?(\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?$/.test(line)) return;
        let parts = line.split('|').map(c => c.trim());
        if (line.startsWith('|') && parts.length > 1) parts = parts.slice(1);
        if (line.endsWith('|') && parts.length > 1) parts = parts.slice(0, -1);
        if (parts.length > 0) parsed.push(parts);
      });
      if (parsed.length > 1) {
        headers = parsed[0];
        rows = parsed.slice(1);
      } else {
        rows = parsed;
      }
    }

    if ((!headers || !headers.length) && !rows.length) return '';

    let html = '<div class="sw-table-wrap" style="overflow-x:auto;margin:8px 0">';
    html += '<table class="sw-structured-table" style="width:100%;border-collapse:collapse;font-size:13px;background:#fff">';
    if (caption) {
      html += '<caption style="caption-side:top;text-align:left;font-weight:700;font-size:12.5px;color:#334155;margin-bottom:4px">' + escHtml(caption) + '</caption>';
    }
    if (headers && headers.length > 0) {
      html += '<thead>' + renderTableCells(headers, 'th', 'background:#f1f5f9;font-weight:700;color:#0f172a;') + '</thead>';
    }
    if (rows.length > 0) {
      html += '<tbody>' + rows.map(r => renderTableCells(r, 'td', '')).join('') + '</tbody>';
    }
    html += '</table></div>';
    return html;
  }

  function renderContentBlocksHtml(blocks, opts) {
    const o = opts || {};
    const isAdmin = !!o.isAdmin;
    if (!Array.isArray(blocks) || blocks.length === 0) return '';
    let html = '';
    const hasOptionImage = o.isOption && blocks.some(b => b && String(b.type || '').toUpperCase() === 'IMAGE');

    blocks.forEach(b => {
      if (!b) return;
      const type = String(b.type || 'TEXT').toUpperCase();
      let val = b.value !== undefined ? b.value : (b.content || '');
      let diagRef = '';

      if (type === 'IMAGE') {
        if (!val && b.ref === 'image' && o.question) {
          val = o.question.image || o.question.img || o.question.image_url || '';
          diagRef = 'question.image';
        } else if (!val && b.ref === 'optionImage' && o.question && Array.isArray(o.question.optionImages)) {
          val = o.question.optionImages[b.index] || '';
          diagRef = 'optionImages[' + b.index + ']';
        } else {
          diagRef = (typeof val === 'string' && !val.startsWith('data:')) ? val : (b.ref || 'image');
        }

        const src = resolveAssetSrc(val);
        if (!src) {
          html += renderMissingImageHtml(isAdmin, diagRef || 'empty image reference', !!o.isOption);
          return;
        }
        const maxH = o.isOption ? '120px' : '460px';
        const clickAttr = o.disableZoom ? '' : 'onclick="if(typeof openInExamImageZoom===\'function\'){event.preventDefault();event.stopPropagation();openInExamImageZoom(this.src);}"';
        const diagAttr = escHtml(diagRef || src).replace(/'/g, '&#39;');
        html += `
          <div class="mtz-q-image-wrap" style="margin:${o.isOption ? '4px 0' : '10px 0'};text-align:${o.isOption ? 'left' : 'center'}">
            <img src="${escHtml(src)}" alt="${o.isOption ? 'Option diagram' : 'Question diagram'}" data-is-option="${o.isOption ? '1' : '0'}" class="mtz-q-img" style="max-width:100%;max-height:${maxH};width:auto;height:auto;object-fit:contain;border-radius:6px;border:1px solid #e2e8f0;background:#fff" ${clickAttr} onerror="if(window.SWRenderer&&window.SWRenderer.handleImageError){window.SWRenderer.handleImageError(this,${isAdmin ? 'true' : 'false'},'${diagAttr}');}" title="${o.disableZoom ? '' : 'Click to enlarge diagram'}">
            ${o.isOption || o.disableZoom ? '' : '<div style="font-size:12px;color:#64748b;margin-top:4px">&#128269; Click diagram to zoom (optional)</div>'}
          </div>
        `;
      } else if (type === 'SVG') {
        html += sanitizeSvgFragment(val);
      } else if (type === 'TABLE') {
        html += renderTableBlockHtml(val);
      } else if (type === 'MIXED' && Array.isArray(val)) {
        html += renderContentBlocksHtml(val, o);
      } else {
        const sVal = String(val || '').trim();
        if (hasOptionImage && /^Option\s+[1-4A-D]$/i.test(sVal)) {
          return;
        }
        if (/[\uE000-\uF8FF\uFFFD]/.test(sVal)) {
          if (o.isOption && isAdmin && !hasOptionImage) {
            html += '<span class="sw-opt-needs-review" style="color:#92400e;font-size:11.5px;font-style:italic">&#9888;&#65039; Option text needs review</span>';
          }
          return;
        }
        html += renderTextOrMathHtml(val, type);
      }
    });
    return html;
  }

  function isUsableStemText(txt) {
    const s = String(txt || '').trim();
    if (!s) return false;
    if (/^Q?\d*\s*\[PDF stem crop\]$/i.test(s)) return false;
    if (/[\uE000-\uF8FF\uFFFD]/.test(s)) return false;
    return true;
  }

  function getStemCropSrc(q) {
    if (!q) return '';
    return resolveAssetSrc(q.visualFallbackStem || q.stem_image || q.originalStemCrop || q.sourcePageImage || '');
  }

  function renderSourceCropDisclosure(stemCropSrc, pageNum) {
    if (!stemCropSrc) return '';
    const pageLabel = pageNum ? (' (Page ' + escHtml(pageNum) + ')') : '';
    return (
      '<details class="sw-source-crop-disclosure" style="margin-top:6px">' +
        '<summary style="cursor:pointer;font-size:11.5px;font-weight:600;color:#475569;user-select:none">View source' + pageLabel + '</summary>' +
        '<div style="margin-top:6px;padding:6px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;display:inline-block">' +
          '<img src="' + escHtml(stemCropSrc) + '" alt="Source page crop" style="max-width:100%;max-height:240px;width:auto;height:auto;object-fit:contain;border-radius:4px;display:block" onerror="this.closest(\'details\').style.display=\'none\'">' +
        '</div>' +
      '</details>'
    );
  }

  function renderQuestionStatement(q, opts) {
    if (!q) return '';
    const o = opts || {};
    const isAdmin = !!o.isAdmin;
    let html = '';
    const passage = q.passage || q.paragraph || q.context || '';
    if (passage && String(passage).trim()) {
      html += `
        <div class="sw-passage-box" style="background:#f8fafc;border-left:4px solid #0284c7;border-radius:6px;padding:12px 16px;margin-bottom:14px">
          <div style="font-weight:700;color:#0369a1;font-size:13px;margin-bottom:6px">&#128214; Reference Passage / Comprehension</div>
          <div style="font-size:13px;line-height:1.6;color:#1e293b">${formatParagraphsHtml(passage)}</div>
        </div>
      `;
    }

    const rawText = q.q || q.question || q.text || '';
    const hasUsableText = isUsableStemText(rawText);
    const stemCropSrc = getStemCropSrc(q);
    const hideStemCropInMain = !!(hasUsableText && stemCropSrc);

    if (Array.isArray(q.content_blocks) && q.content_blocks.length > 0) {
      const filteredBlocks = hideStemCropInMain
        ? q.content_blocks.filter(b => {
            if (!b || String(b.type || '').toUpperCase() !== 'IMAGE') return true;
            let val = b.value !== undefined ? b.value : (b.content || '');
            if (!val && b.ref === 'image') val = q.image || q.img || q.image_url || '';
            return resolveAssetSrc(val) !== stemCropSrc;
          })
        : q.content_blocks;

      const hasTextBlock = filteredBlocks.some(b => {
        if (!b) return false;
        const t = String(b.type || 'TEXT').toUpperCase();
        return (t === 'TEXT' || t === 'MATH' || t === 'CHEMISTRY') && isUsableStemText(b.value !== undefined ? b.value : b.content);
      });

      if (!hasTextBlock && hasUsableText) {
        const inferredType = /\$\$[\s\S]+?\$\$|\$[^$]+?\$|\\ce\{/.test(rawText)
          ? (/\\ce\{/.test(rawText) ? 'CHEMISTRY' : 'MATH')
          : 'TEXT';
        html += renderTextOrMathHtml(rawText, inferredType);
      } else if (!hasTextBlock && !hasUsableText && isAdmin) {
        html += '<div class="sw-stem-needs-review" style="padding:6px 10px;border:1px solid #fcd34d;background:#fffbeb;color:#92400e;border-radius:6px;font-size:12px;font-weight:700;margin-bottom:6px">&#9888;&#65039; Text extraction needs review</div>';
      }

      if (filteredBlocks.length > 0) {
        html += renderContentBlocksHtml(filteredBlocks, { isOption: false, question: q, isAdmin: isAdmin });
      }
      if (q.table && !filteredBlocks.some(b => b && String(b.type || '').toUpperCase() === 'TABLE')) {
        html += renderTableBlockHtml(q.table);
      }
      const pageNum = (Array.isArray(q.sourcePages) && q.sourcePages.length > 0) ? q.sourcePages[0] : '';
      if (isAdmin && hideStemCropInMain) {
        html += renderSourceCropDisclosure(stemCropSrc, pageNum);
      }
      return html;
    }

    // Legacy fallback: q.q + q.table + q.image + q.svg
    if (hasUsableText) {
      html += renderTextOrMathHtml(rawText, 'TEXT');
    } else if (isAdmin) {
      html += '<div class="sw-stem-needs-review" style="padding:6px 10px;border:1px solid #fcd34d;background:#fffbeb;color:#92400e;border-radius:6px;font-size:12px;font-weight:700;margin-bottom:6px">&#9888;&#65039; Text extraction needs review</div>';
    }
    if (q.table) {
      html += renderTableBlockHtml(q.table);
    }
    if (Array.isArray(q.tables)) {
      q.tables.forEach(t => { html += renderTableBlockHtml(t); });
    }
    const img = q.image || q.img || q.image_url;
    if (img && (!hideStemCropInMain || resolveAssetSrc(img) !== stemCropSrc)) {
      html += renderContentBlocksHtml([{ type: 'IMAGE', value: img }], { isOption: false, isAdmin: isAdmin });
    }
    if (q.svg) {
      html += sanitizeSvgFragment(q.svg);
    }
    const pageNumLegacy = (Array.isArray(q.sourcePages) && q.sourcePages.length > 0) ? q.sourcePages[0] : '';
    if (isAdmin && hideStemCropInMain) {
      html += renderSourceCropDisclosure(stemCropSrc, pageNumLegacy);
    }
    return html;
  }

  function renderOptionContent(q, optIndex, legacyText, opts) {
    const o = opts || {};
    const isAdmin = !!o.isAdmin;
    if (q && Array.isArray(q.options_structured) && Array.isArray(q.options_structured[optIndex]) && q.options_structured[optIndex].length > 0) {
      return renderContentBlocksHtml(q.options_structured[optIndex], { isOption: true, disableZoom: true, question: q, isAdmin: isAdmin });
    }
    let html = '';
    if (q && Array.isArray(q.optionImages) && q.optionImages[optIndex]) {
      html += renderContentBlocksHtml([{ type: 'IMAGE', value: q.optionImages[optIndex] }], { isOption: true, disableZoom: true, isAdmin: isAdmin });
    }
    if (legacyText !== undefined && legacyText !== null) {
      const txt = String(legacyText).trim();
      const hasImg = q && Array.isArray(q.optionImages) && q.optionImages[optIndex];
      if (txt && (!hasImg || !/^Option\s+[1-4A-D]$/i.test(txt))) {
        if (/[\uE000-\uF8FF\uFFFD]/.test(txt)) {
          if (!hasImg && isAdmin) {
            html += '<span class="sw-opt-needs-review" style="color:#92400e;font-size:11.5px;font-style:italic">&#9888;&#65039; Option text needs review</span>';
          }
        } else {
          html += renderTextOrMathHtml(txt, 'TEXT');
        }
      }
    }
    return html || (isAdmin ? '<span class="sw-missing-option" style="color:#b45309;font-size:12px;font-style:italic">Missing option (needs review)</span>' : '');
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
    escHtml: escHtml,
    sanitizeHtml: sanitizeHtmlFragment,
    sanitizeSvg: sanitizeSvgFragment,
    resolveAssetSrc: resolveAssetSrc,
    renderMissingImage: renderMissingImageHtml,
    handleImageError: handleImageError,
    renderTable: renderTableBlockHtml,
    renderBlocks: renderContentBlocksHtml,
    renderQuestion: renderQuestionStatement,
    renderOption: renderOptionContent,
    renderMath: renderMathInContainer
  };
})(typeof window !== 'undefined' ? window : globalThis);
