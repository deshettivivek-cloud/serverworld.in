// ServerWorld Word template. Only read document XML and embedded raster media.
(() => {
  'use strict';
  const fail = message => { throw new Error('Word import — ' + message); };
  const kids = node => Array.from(node.children);
  const all = (node, tag) => Array.from(node.getElementsByTagNameNS('*', tag));
  const attr = (node, name) => Array.from(node.attributes).find(a => a.localName === name)?.value;
  const symbols = {α:'alpha', β:'beta', γ:'gamma', δ:'delta', ε:'varepsilon', ζ:'zeta',
    η:'eta', θ:'theta', κ:'kappa', λ:'lambda', μ:'mu', ν:'nu', ξ:'xi', π:'pi',
    ρ:'rho', σ:'sigma', τ:'tau', φ:'phi', χ:'chi', ψ:'psi', ω:'omega',
    Γ:'Gamma', Δ:'Delta', Θ:'Theta', Λ:'Lambda', Π:'Pi', Σ:'Sigma', Φ:'Phi',
    Ψ:'Psi', Ω:'Omega', '∞':'infty', '⇌':'rightleftharpoons', '×':'times',
    '·':'cdot', '±':'pm', '∓':'mp', '≤':'le', '≥':'ge', '≠':'neq', '≈':'approx',
    '≡':'equiv', '→':'rightarrow', '←':'leftarrow', '↔':'leftrightarrow',
    '⇒':'Rightarrow', '⇔':'Leftrightarrow', '∈':'in', '∉':'notin',
    '⊂':'subset', '⊆':'subseteq', '∪':'cup', '∩':'cap', '∀':'forall',
    '∃':'exists', '∂':'partial', '∇':'nabla', '÷':'div', '↑':'uparrow', '↓':'downarrow'};
  const symbolRegex = new RegExp('[' + Object.keys(symbols).join('') + ']', 'g');
  const naryOps = {'∫':'\\int', '∬':'\\iint', '∭':'\\iiint', '∮':'\\oint',
    '∑':'\\sum', '∏':'\\prod', '∐':'\\coprod', '⋃':'\\bigcup', '⋂':'\\bigcap'};
  const delimEsc = c => (c === '{' || c === '}') ? '\\' + c : (c || '.');
  function math(node) {
    const tag = node.localName;
    const childEl = name => kids(node).find(el => el.localName === name);
    const part = name => {
      const child = childEl(name);
      if (!child) fail('Incomplete equation in ' + tag);
      return math(child);
    };
    const optPart = name => {
      const child = childEl(name);
      return child ? math(child) : '';
    };
    switch (tag) {
      case 't': {
        const t = node.textContent;
        if (/[\\{}$#%&_^\uE000-\uF8FF]/.test(t)) fail('Unsupported equation text ' + t);
        if (/^[A-Za-z]{3,}(?: +[a-zA-Z]+){2,}$/.test(t) && !/\b(sin|cos|tan|cot|sec|csc|log|ln|lim)\b/.test(t))
          return '\\text{' + t + '}';
        return t.replace(/−/g, '-').replace(/°/g, '^\\circ')
          .replace(symbolRegex, c => '\\' + symbols[c] + ' ')
          .replace(/(?<![a-zA-Z\\])(sin|cos|tan|cot|sec|csc|log|ln|lim)(?![a-zA-Z])/g, '\\$1 ');
      }
      case 'acc': {
        const mark = all(node,'chr')[0];
        const op = mark && {'⃗':'vec','̂':'hat','ˆ':'hat','→':'vec','ˉ':'bar','¯':'bar'}[attr(mark,'val')];
        if (!op) fail('Unsupported equation accent');
        return '\\' + op + '{' + part('e') + '}';
      }
      case 'bar': {
        const pos = all(node, 'pos')[0];
        const op = pos && attr(pos, 'val') === 'bot' ? 'underline' : 'overline';
        return '\\' + op + '{' + part('e') + '}';
      }
      case 'rad': {
        const degree = optPart('deg');
        return '\\sqrt' + (degree ? '[' + degree + ']' : '') + '{' + part('e') + '}';
      }
      case 'f': return '\\frac{' + part('num') + '}{' + part('den') + '}';
      case 'sSub': case 'sSup': case 'sSubSup':
        return '{' + part('e') + '}' + (tag !== 'sSup' ? '_{' + part('sub') + '}' : '')
          + (tag !== 'sSub' ? '^{' + part('sup') + '}' : '');
      case 'nary': {
        const chrEl = all(node, 'chr')[0];
        const ch = (chrEl && attr(chrEl, 'val')) || '∫';
        const op = naryOps[ch];
        if (!op) fail('Unsupported n-ary operator ' + ch);
        const sub = optPart('sub'), sup = optPart('sup');
        return op + (sub ? '_{' + sub + '}' : '') + (sup ? '^{' + sup + '}' : '') + ' ' + part('e');
      }
      case 'd': {
        const begEl = all(node, 'begChr')[0], endEl = all(node, 'endChr')[0], sepEl = all(node, 'sepChr')[0];
        const beg = delimEsc(begEl ? attr(begEl, 'val') : '(');
        const end = delimEsc(endEl ? attr(endEl, 'val') : ')');
        const sep = sepEl ? attr(sepEl, 'val') : '|';
        const inner = kids(node).filter(el => el.localName === 'e').map(math).join(' ' + sep + ' ');
        return '\\left' + beg + inner + '\\right' + end;
      }
      case 'm': {
        const rows = kids(node).filter(el => el.localName === 'mr')
          .map(mr => kids(mr).filter(el => el.localName === 'e').map(math).join(' & '));
        if (!rows.length) fail('Empty matrix in equation');
        return '\\begin{matrix}' + rows.join(' \\\\ ') + '\\end{matrix}';
      }
      case 'func': return part('fName') + '{' + part('e') + '}';
      case 'limLow': {
        const base = part('e'), lim = part('lim');
        return /\\lim\s*$/.test(base) ? base + '_{' + lim + '}' : '\\underset{' + lim + '}{' + base + '}';
      }
      case 'limUpp': return '\\overset{' + part('lim') + '}{' + part('e') + '}';
      case 'eqArr': {
        const rows = kids(node).filter(el => el.localName === 'e').map(math);
        return '\\begin{aligned}' + rows.join(' \\\\ ') + '\\end{aligned}';
      }
      case 'box': case 'borderBox': case 'groupChr': return part('e');
      case 'phant': return '\\phantom{' + part('e') + '}';
      case 'oMathPara': return kids(node).filter(el => el.localName === 'oMath').map(math).join(' ');
      case 'oMath': case 'r': case 'e': case 'num': case 'den': case 'deg': case 'sup': case 'sub': case 'fName': case 'lim':
        return kids(node).map(math).join('');
      case 'rPr': case 'ctrlPr': case 'naryPr': case 'dPr': case 'mPr': case 'fPr': case 'radPr': case 'sSubPr': case 'sSupPr': case 'sSubSupPr': case 'accPr': case 'barPr': case 'funcPr': case 'limLowPr': case 'limUppPr': case 'eqArrPr': case 'boxPr': case 'borderBoxPr': case 'groupChrPr': case 'phantPr': case 'oMathParaPr':
        return '';
      default: fail('Unsupported Word equation element ' + tag);
    }
  }

  // Uncompressed ZIP with CRC-32. The bundle goes through the same reader as
  // teacher-supplied ZIP files. Generated entry names are ASCII only.
  function zip(entries) {
    const files = [], directory = [];
    let offset = 0;
    for (const [path, data] of entries) {
      const name = new TextEncoder().encode(path);
      let crc = -1;
      for (const byte of data) {
        crc ^= byte;
        for (let i=0;i<8;i++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
      }
      const header = new DataView(new ArrayBuffer(30));
      header.setUint32(0,0x04034b50,true);
      header.setUint16(4,20,true);
      header.setUint16(12,33,true);
      header.setUint32(14,~crc,true);
      header.setUint32(18,data.length,true);
      header.setUint32(22,data.length,true);
      header.setUint16(26,name.length,true);
      const central = new DataView(new ArrayBuffer(46));
      central.setUint32(0,0x02014b50,true);
      central.setUint16(4,20,true);
      new Uint8Array(central.buffer,6,26).set(new Uint8Array(header.buffer,4));
      central.setUint32(42,offset,true);
      files.push(header,name,data);
      directory.push(central,name);
      offset += 30 + name.length + data.length;
    }
    const end = new DataView(new ArrayBuffer(22));
    end.setUint32(0,0x06054b50,true);
    end.setUint16(8,entries.size,true);
    end.setUint16(10,entries.size,true);
    end.setUint32(12,directory.reduce((n,v)=>n+v.byteLength,0),true);
    end.setUint32(16,offset,true);
    return new File([...files,...directory,end],'questions.zip',{type:'application/zip'});
  }

  window.convertWordBundle = async function(file, opts) {
    const progress = opts && typeof opts.onProgress === 'function' ? opts.onProgress : () => {};
    if (file.size > 32*1024*1024) fail('File exceeds 32 MB');
    progress('⏳ Reading Word archive...');
    const entries = await readZipEntries(await file.arrayBuffer(), 96*1024*1024);
    function xml(path) {
      const data = entries.get(path);
      if (!data || data.length > 12000000) fail('Missing or oversized ' + path);
      const text = new TextDecoder('utf-8',{fatal:true}).decode(data);
      if (/<!DOCTYPE/i.test(text)) fail('Invalid XML declaration');
      const doc = new DOMParser().parseFromString(text,'application/xml');
      if (all(doc,'parsererror').length) fail('Invalid XML in ' + path);
      return doc;
    }
    const doc = xml('word/document.xml');
    const body = all(doc,'body')[0];
    if (!body || ['del','ins','object','pict','txbxContent','numPr','vertAlign','fldSimple','instrText','anchor'].some(k=>all(body,k).length))
      fail('Use typed question numbers, Word equations and inline pictures. Accept tracked changes first.');
    const relations = entries.has('word/_rels/document.xml.rels')
      ? all(xml('word/_rels/document.xml.rels'),'Relationship') : [];
    const output = new Map(), questions = [], answers = new Map();
    let current, section = 'General', key = false, equations = 0, diagramsExtracted = 0, optionImagesExtracted = 0;
    progress('⏳ Parsing paragraphs, equations & diagrams...');
    function image(blip) {
      const rel = relations.find(r=>attr(r,'Id')===attr(blip,'embed'));
      const target = rel && attr(rel,'Target');
      if (!target || target.includes('..') || target.startsWith('/') || !/^media\/[^/\\]+\.(png|jpe?g)$/i.test(target) || attr(rel,'TargetMode')==='External')
        fail('Use embedded PNG or JPEG pictures');
      const data = entries.get('word/'+target);
      if (!data?.length) fail('Missing picture ' + target);
      const path = 'images/figure' + (output.size+1) + '.' + target.split('.').pop().toLowerCase();
      output.set(path,data);
      return path;
    }
    function readKey(table) {
      const rows = kids(table).filter(el=>el.localName==='tr').map(tr=>kids(tr)
        .filter(el=>el.localName==='tc').map(cell=>all(cell,'t').map(t=>t.textContent).join('').trim()));
      const flatCells = rows.flat().filter(Boolean);
      const compactMatches = flatCells.map(c => c.match(/^(\d+)[.)]\s*([A-D1-4])$/i)).filter(Boolean);
      if (compactMatches.length && !rows[0]?.some(v => /^(key|answer|correct option)$/i.test(v))) {
        for (const m of compactMatches) {
          const n = Number(m[1]), val = m[2].toUpperCase();
          if (!Number.isInteger(n) || n < 1 || answers.has(n))
            fail('Invalid or repeated key for question ' + m[1]);
          answers.set(n, 'ABCD1234'.indexOf(val) % 4);
        }
        return;
      }
      const header = rows.shift() || [];
      const pairs = [];
      header.forEach((v,i)=>{
        if (/^(key|answer|correct option)$/i.test(v)) pairs.push([i===2 && /source/i.test(header[1]) ? 0 : i-1,i]);
      });
      if (!pairs.length) fail('Expected a Question and Answer table');
      for (const row of rows) for (const [a,b] of pairs) {
        if (!row[a] && !row[b]) continue;
        const n = Number(row[a]), val = (row[b]||'').toUpperCase();
        if (!Number.isInteger(n) || n<1 || answers.has(n) || !/^[A-D1-4]$/.test(val))
          fail('Invalid or repeated key for question ' + row[a]);
        answers.set(n,'ABCD1234'.indexOf(val)%4);
      }
    }
    function readQuestionTable(table) {
      const rows = kids(table).filter(el=>el.localName==='tr').map(tr=>kids(tr)
        .filter(el=>el.localName==='tc').map(cell=>all(cell,'t').map(t=>t.textContent).join('').trim()));
      if (!rows.length || !current) return;
      const isMatchHeader = /list|column|group|statement/i.test((rows[0] || []).join(' '));
      const markerRe = /^(?:\(?[1-4]\)|[1-4][.)]|\(?[A-D]\)|[A-D][.)])(?:\s+\S|$)/;
      const optMarkerCells = rows.flat().filter(c => markerRe.test(c));
      const hasOptMarkers = !isMatchHeader && optMarkerCells.length >= 2 && (/^(?:\(?1\)|1[.)])/.test(optMarkerCells[0]) || rows.some(r => r.filter(c => markerRe.test(c)).length >= 2));
      if (hasOptMarkers && current.opts.length < 4) {
        for (const r of rows) {
          let curOpt = null;
          for (const cell of r) {
            const mMarker = cell.match(/^(?:(?:\(([1-4])\)|([1-4])[.)])|(?:\(([A-D])\)|([A-D])[.)]))(?:\s+(.*))?$/);
            if (mMarker) {
              if (curOpt !== null && current.opts.length < 4) current.opts.push(curOpt.trim());
              const d = mMarker[1] || mMarker[2], a = mMarker[3] || mMarker[4];
              const expectedIdx = d ? Number(d) - 1 : 'ABCD'.indexOf(a);
              if (expectedIdx !== current.opts.length) fail('Expected consecutive A–D options near ' + cell);
              curOpt = mMarker[5] || '';
            } else if (curOpt !== null && cell) {
              curOpt += (curOpt ? ' ' : '') + cell;
            }
          }
          if (curOpt !== null && current.opts.length < 4) current.opts.push(curOpt.trim());
        }
        return;
      }
      if (!Array.isArray(current.content_blocks)) {
        current.content_blocks = [];
        if (current.q) current.content_blocks.push({ type: 'TEXT', value: current.q });
      }
      current.content_blocks.push({ type: 'TABLE', value: rows });
    }
    for (const el of kids(body)) {
      if (el.localName==='sectPr') continue;
      if (el.localName==='tbl') {
        if (key) readKey(el);
        else readQuestionTable(el);
        continue;
      }
      if (el.localName!=='p') fail('Unexpected block ' + el.localName);
      if (key) continue;
      let text = '';
      let tabbed = false;
      function visit(node) {
        if (node.localName==='pPr' || node.localName==='rPr' || node.localName==='oMathParaPr') return;
        if (node.localName==='oMath') {
          const latex = math(node);
          if (!latex.trim()) fail('Empty equation');
          window.katex.renderToString(latex,{throwOnError:true,strict:'ignore',trust:false});
          text += '$'+latex+'$';
          equations++;
        } else if (node.localName==='t') text+=node.textContent;
        else if (node.localName==='tab') {
          if (/^(?:[A-D]|[1-4])[.)]$/i.test(text.trim())) text+=' ';
          else {tabbed=true; text+=' — ';}
        }
        else if (node.localName==='br') text+=' ';
        else kids(node).forEach(visit);
      }
      visit(el);
      text=text.trim();
      const plainText = text.replace(/\$[^$]*\$/g,'');
      const badMatch = plainText.match(/[\uE000-\uF8FF\uFFFD]|<(?:script|iframe|object|embed|img|table)\b/i);
      if (badMatch) fail('Check unsupported text near ' + plainText.slice(Math.max(0, badMatch.index - 15), badMatch.index + 25));
      if (/^answer\s*key\b/i.test(text)) {key=true;continue;}
      const secMatch = text.match(/^(?:SR\s+)?(mathematics|maths(?:\s+II\s*[AB])?|physics|chemistry|biology|english)$/i);
      if (secMatch) {
        const norm = secMatch[1].toLowerCase();
        section = norm.startsWith('math') ? 'Mathematics' : (secMatch[1][0].toUpperCase() + secMatch[1].slice(1).toLowerCase());
        current=null;
        continue;
      }
      const hasInlineNextOpt = Boolean(current && current.opts.length < 3 && (
        new RegExp(`(?:\\s+| — )(?:\\(${current.opts.length + 2}\\)|${current.opts.length + 2}\\))\\s+`).test(text) ||
        new RegExp(`(?:\\s+| — )(?:\\(${'ABCD'[current.opts.length + 1]}\\)|${'ABCD'[current.opts.length + 1]}[.)])\\s+`).test(text)
      ));
      const allowTabOpt = !tabbed || hasInlineNextOpt;
      const numOptMatch = allowTabOpt && current && current.opts.length < 4 ? text.match(/^(?:\(([1-4])\)|([1-4])\))\s*(.*)$/s) : null;
      const numOptDigit = numOptMatch ? Number(numOptMatch[1] || numOptMatch[2]) : 0;
      const isNumericOption = Boolean(numOptMatch && numOptDigit === current.opts.length + 1 && !(current.opts.length === 0 && numOptDigit === questions.length + 1));
      const number = !isNumericOption ? text.match(/^(?:Q\.?\s*)?(\d+)[.)]\s*(.*)$/s) : null;
      const alphaOpt = allowTabOpt ? text.match(/^(?:\(([A-D])\)|([A-D])[.)])\s*(.*)$/s) : null;
      const option = alphaOpt ? [alphaOpt[0], alphaOpt[1] || alphaOpt[2], alphaOpt[3]] : (isNumericOption ? [numOptMatch[0], 'ABCD'[numOptDigit - 1], numOptMatch[3]] : null);
      const pics = all(el,'blip');
      if (pics.length>1 || all(el,'srcRect').some(rect=>Array.from(rect.attributes).some(a=>Number(a.value))))
        fail('Use one uncropped picture per paragraph');
      if (number) {
        if (+number[1]!==questions.length+1) fail('Expected question ' + (questions.length+1));
        current={num:+number[1],q:number[2],topic:section,section,opts:[],marks:1,review_status:'needs_review'};
        questions.push(current);
      } else if (option) {
        if (!current || option[1]!=='ABCD'[current.opts.length]) fail('Expected consecutive A–D options near ' + text.slice(0,35));
        let optBody = option[2];
        if (!pics.length && current.opts.length < 3) {
          const isNumMode = isNumericOption;
          while (current.opts.length < 3) {
            const nextIdx = current.opts.length + 1;
            const nextTok = isNumMode ? String(nextIdx + 1) : 'ABCD'[nextIdx];
            const splitRe = isNumMode
              ? new RegExp(`(?:\\s+| — )(?:\\(${nextTok}\\)|${nextTok}\\))\\s+`)
              : new RegExp(`(?:\\s+| — )(?:\\(${nextTok}\\)|${nextTok}[.)])\\s+`);
            const mSplit = optBody.match(splitRe);
            if (!mSplit) break;
            current.opts.push(optBody.slice(0, mSplit.index).trim());
            optBody = optBody.slice(mSplit.index + mSplit[0].length);
          }
        }
        current.opts.push(optBody.trim());
      } else if (current && text) {
        if (current.opts.length) fail('Unexpected paragraph after option in Q'+current.num);
        current.q+=' | '+text;
      }
      if (pics.length) {
        if (!current || (current.opts.length && !option)) fail('Place a figure before the options or beside its option letter');
        if (option) {
          current.optionImages ||= ['','','',''];
          current.optionImages[current.opts.length-1]=image(pics[0]);
          optionImagesExtracted++;
        } else {
          const imgPath = image(pics[0]);
          if (!current.image) {
            current.image = imgPath;
          } else {
            if (!Array.isArray(current.content_blocks)) {
              current.content_blocks = [];
              if (current.q) current.content_blocks.push({ type: 'TEXT', value: current.q });
              current.content_blocks.push({ type: 'IMAGE', value: current.image });
            }
            current.content_blocks.push({ type: 'IMAGE', value: imgPath });
          }
          diagramsExtracted++;
        }
      }
    }
    if (!questions.length || answers.size!==questions.length) fail('Provide one answer per question in the Answer key table');
    for (const q of questions) {
      if (!q.q || q.opts.length!==4 || q.opts.some((v,i)=>!v && !q.optionImages?.[i]) || !answers.has(q.num))
        fail('Check stem, four options and answer for Q'+q.num);
      q.ans=answers.get(q.num);
    }
    progress('⏳ Generating ZIP bundle...');
    output.set('questions.json',new TextEncoder().encode(JSON.stringify(questions)));
    const summary = {
      totalQuestions: questions.length,
      totalOptions: questions.reduce((n, q) => n + (q.opts ? q.opts.length : 0), 0),
      equationsConverted: equations,
      diagramsExtracted,
      optionImagesExtracted,
      totalImages: diagramsExtracted + optionImagesExtracted,
      answersMapped: answers.size,
      missingAnswers: Math.max(0, questions.length - answers.size),
      criticalErrors: 0,
      questionsRequiringReview: questions.filter(q => q.review_status !== 'verified').length
    };
    return {file:zip(output),equations,summary};
  };
})();
