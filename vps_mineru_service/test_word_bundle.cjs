// node test_word_bundle.cjs <paper.docx> <reference.zip> [output.zip]
// Offline Chromium test. Only local scripts and fixture bytes enter the harness.
const fs = require('node:fs'), path = require('node:path'), os = require('node:os');
const {spawnSync} = require('node:child_process');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname,'..');
const read = f => fs.readFileSync(path.join(root,f),'utf8').replace(/\r\n/g,'\n');
const admin = read('admin.html');
function extract(name,src=admin) {
  const m=src.match(new RegExp('^(?:async )?function '+name+'\\([^]*?^}', 'm'));
  assert.ok(m,name);
  return m[0];
}
const functions = ('readZipEntries uint8ToDataUri parseCsvRows parseBundleFile importWordPaper '+
  'mapAiQuestionToServerWorld validateKatexString evaluateQuestionUncertainty evaluateExtractionUncertainty '+
  'validateExamForPublication generateExtractionDiagnosticReport buildStructuredQuestion formatQuestionsAsPipeText '+
  'renderExtractedImagesPreview handleCeFilePick handleQuestionFilePick handleModalFilePick handleCreateExam getExtractionEngineOptions')
  .split(' ').map(n=>extract(n)).join('\n');
const portal=read('candidate_portal.html');
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'word-test-'));
const bytes = f=>fs.readFileSync(f).toString('base64');
const fixture = process.argv[2], reference=process.argv[3];
async function exercise() {
  const check=(ok,msg)=>{if(!ok)throw Error(msg)};
  const file=(b,name)=>new File([Uint8Array.from(atob(b),c=>c.charCodeAt(0))],name);
  const input={files:[file(word,'teacher.docx')]};
  const original = readZipEntries;
  // Mutate only in-memory XML, preserving the Word fixture on disk.
  try {
    const entries = await original(await input.files[0].arrayBuffer());
    const xml = new TextDecoder().decode(entries.get('word/document.xml'));
    for(const [from,to,reason] of [
      [xml.match(/<w:tbl>[\s\S]*?<\/w:tbl>/)[0],'','answer per question'],
      ['<m:f>','<m:unsupported/> <m:f>','Unsupported Word equation'],
      ['A.    ','B.    ','consecutive A'],
      ['r:embed="','r:embed="missing','embedded PNG'],
      ['<w:body>','<w:body><w:p><w:r><w:t>extra</w:t><wp:anchor xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"/></w:r></w:p>','inline pictures'],
      ['<w:body>','<w:body><w:p><a:srcRect xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" l="1000"/></w:p>','uncropped picture']
    ]){
      check(xml.includes(from),'negative fixture '+from);
      readZipEntries=async()=>new Map(entries).set('word/document.xml',new TextEncoder().encode(xml.replace(from,to)));
      let msg='';
      try {await convertWordBundle(input.files[0])} catch(e){msg=e.message}
      check(msg.includes(reason),'expected '+reason+' got '+msg);
    }
    // Verify synthetic OMML (integrals, sums, matrices, brackets, limits, bar, chemistry) & Q1)/1)/mixed-image/multi-diagram
    const synXml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
    <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
      xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"
      xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
      xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
      <w:body>
        <w:p><w:r><w:t>Q1. For 0 &lt; x &lt; 5 and a &gt; b, evaluate </w:t></w:r>
          <m:oMath>
            <m:nary><m:naryPr><m:chr m:val="∫"/></m:naryPr><m:sub><m:r><m:t>0</m:t></m:r></m:sub><m:sup><m:r><m:t>1</m:t></m:r></m:sup><m:e><m:func><m:fName><m:r><m:t>sin</m:t></m:r></m:fName><m:e><m:r><m:t>x</m:t></m:r></m:e></m:func></m:e></m:nary>
            <m:r><m:t> + </m:t></m:r>
            <m:nary><m:naryPr><m:chr m:val="∑"/></m:naryPr><m:sub><m:r><m:t>i=1</m:t></m:r></m:sub><m:sup><m:r><m:t>n</m:t></m:r></m:sup><m:e><m:d><m:dPr><m:begChr m:val="|"/><m:endChr m:val="|"/></m:dPr><m:e><m:m><m:mr><m:e><m:r><m:t>a</m:t></m:r></m:e><m:e><m:r><m:t>b</m:t></m:r></m:e></m:mr><m:mr><m:e><m:r><m:t>c</m:t></m:r></m:e><m:e><m:r><m:t>d</m:t></m:r></m:e></m:mr></m:m></m:e></m:d></m:e></m:nary>
            <m:r><m:t> + </m:t></m:r>
            <m:limLow><m:e><m:r><m:t>lim</m:t></m:r></m:e><m:lim><m:r><m:t>x→0</m:t></m:r></m:lim></m:limLow>
            <m:bar><m:e><m:r><m:t>z</m:t></m:r></m:e></m:bar>
          </m:oMath>
        </w:p>
        <w:p><w:r><w:t>Diagram 1</w:t></w:r><a:blip r:embed="rId1"/></w:p>
        <w:p><w:r><w:t>Diagram 2</w:t></w:r><a:blip r:embed="rId1"/></w:p>
        <w:p><w:r><w:t>1) </w:t></w:r><m:oMath><m:sSup><m:e><m:r><m:t>Fe</m:t></m:r></m:e><m:sup><m:r><m:t>2+</m:t></m:r></m:sup></m:sSup><m:r><m:t>⇌</m:t></m:r><m:sSub><m:e><m:r><m:t>H</m:t></m:r></m:e><m:sub><m:r><m:t>2</m:t></m:r></m:sub></m:sSub></m:oMath><a:blip r:embed="rId1"/></w:p>
        <w:p><w:r><w:t>2) Two</w:t></w:r></w:p>
        <w:p><w:r><w:t>3) Three</w:t></w:r></w:p>
        <w:p><w:r><w:t>4) Four</w:t></w:r></w:p>
        <w:p><w:r><w:t>Answer key</w:t></w:r></w:p>
        <w:tbl><w:tr><w:tc><w:t>Q</w:t></w:tc><w:tc><w:t>Answer</w:t></w:tc></w:tr><w:tr><w:tc><w:t>1</w:t></w:tc><w:tc><w:t>2</w:t></w:tc></w:tr></w:tbl>
      </w:body>
    </w:document>`;
    const synRels = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
    <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
      <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/test.png"/>
    </Relationships>`;
    const tinyPng = Uint8Array.from(atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='), c => c.charCodeAt(0));
    readZipEntries = async () => new Map([
      ['word/document.xml', new TextEncoder().encode(synXml)],
      ['word/_rels/document.xml.rels', new TextEncoder().encode(synRels)],
      ['word/media/test.png', tinyPng]
    ]);
    const synBundle = await convertWordBundle(input.files[0]);
    readZipEntries = original;
    const synParsed = await parseBundleFile(synBundle.file);
    check(synParsed.questions.length === 1 && synParsed.questions[0].ans === 1, 'synthetic answer index');
    check(synParsed.questions[0].content_blocks.filter(b => b.type === 'IMAGE').length === 2, 'multi diagram');
    check(synParsed.questions[0].optionImages[0].startsWith('data:image/png;base64,') && synParsed.questions[0].opts[0].includes('\\rightleftharpoons'), 'mixed text+image option');
    // Verify SR_MPC_MAINS_13.12.2026-v2.docx patterns: SR headings, inline tab-separated options, match tables, compact answer key grid
    const v2Xml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
    <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
      <w:body>
        <w:p><w:r><w:t>CHINMAYA JUNIOR COLLEGE</w:t></w:r></w:p>
        <w:p><w:r><w:t>SR MATHS II A</w:t></w:r></w:p>
        <w:p><w:r><w:t>1. Collinear vectors test:</w:t></w:r></w:p>
        <w:p><w:r><w:t>1) 36</w:t><w:tab/><w:t>2) 25</w:t><w:tab/><w:t>3) 49</w:t><w:tab/><w:t>4) 16</w:t></w:r></w:p>
        <w:p><w:r><w:t>SR CHEMISTRY</w:t></w:r></w:p>
        <w:p><w:r><w:t>2. Match the following:</w:t></w:r></w:p>
        <w:tbl><w:tr><w:tc><w:t>List - I</w:t></w:tc><w:tc><w:t>List - II</w:t></w:tc></w:tr><w:tr><w:tc><w:t>A) Sucrose</w:t></w:tc><w:tc><w:t>i) Glucose</w:t></w:tc></w:tr></w:tbl>
        <w:tbl><w:tr><w:tc><w:t>1)</w:t></w:tc><w:tc><w:t>ii</w:t></w:tc><w:tc><w:t>iii</w:t></w:tc><w:tc><w:t>2)</w:t></w:tc><w:tc><w:t>i</w:t></w:tc><w:tc><w:t>ii</w:t></w:tc></w:tr><w:tr><w:tc><w:t>3)</w:t></w:tc><w:tc><w:t>ii</w:t></w:tc><w:tc><w:t>iv</w:t></w:tc><w:tc><w:t>4)</w:t></w:tc><w:tc><w:t>i</w:t></w:tc><w:tc><w:t>iv</w:t></w:tc></w:tr></w:tbl>
        <w:p><w:r><w:t>ANSWER KEY — Sr MPC MAINS (13.12.2026)</w:t></w:r></w:p>
        <w:p><w:r><w:t>MATHS - II A</w:t></w:r></w:p>
        <w:tbl><w:tr><w:tc><w:t>1) 1</w:t></w:tc><w:tc><w:t>2) 3</w:t></w:tc></w:tr></w:tbl>
      </w:body>
    </w:document>`;
    readZipEntries = async () => new Map([['word/document.xml', new TextEncoder().encode(v2Xml)]]);
    const v2Bundle = await convertWordBundle(input.files[0]);
    readZipEntries = original;
    const v2Parsed = await parseBundleFile(v2Bundle.file);
    check(v2Parsed.questions.length === 2, 'v2 question count');
    check(v2Parsed.questions[0].section === 'Mathematics' && v2Parsed.questions[0].opts.join(',') === '36,25,49,16' && v2Parsed.questions[0].ans === 0, 'v2 inline tab options & section');
    check(v2Parsed.questions[1].section === 'Chemistry' && v2Parsed.questions[1].content_blocks.some(b => b.type === 'TABLE') && v2Parsed.questions[1].opts[1] === 'i ii' && v2Parsed.questions[1].ans === 2, 'v2 match table & option table & compact key');
    // Verify failed import clears stale tempCeQuestions
    window.tempCeQuestions = [{ num: 1, q: 'stale', opts: ['a','b','c','d'], ans: 0 }];
    readZipEntries = async () => new Map([['word/document.xml', new TextEncoder().encode('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>')]]);
    await handleCeFilePick(input);
    check(!window.tempCeQuestions, 'failed import must clear stale tempCeQuestions');
  } finally { readZipEntries=original; }
  const expected=(await parseBundleFile(file(ref,'reference.zip'))).questions;
  const bundle=await convertWordBundle(input.files[0]);
  check(bundle.equations===268,'equation count '+bundle.equations);
  check(bundle.summary.totalQuestions===75 && bundle.summary.totalOptions===300 && bundle.summary.diagramsExtracted===8 && bundle.summary.optionImagesExtracted===12 && bundle.summary.answersMapped===75 && bundle.summary.missingAnswers===0,'summary counts');
  for(const [handler,slot,id] of [[handleCeFilePick,'Ce','ceFileStatus'],[handleQuestionFilePick,'Import','importFileStatus'],[handleModalFilePick,'Modal','modalFileStatus']]) {
    await handler(input);
    check(window['temp'+slot+'Questions']?.length===75,document.getElementById(id).innerText);
    check(window['temp'+slot+'Images'].length===20,'images');
    check(document.getElementById(id).querySelector('a[download]'),'download');
  }
  // Verify subject boundaries (1-25 Mathematics, 26-50 Physics, 51-75 Chemistry)
  check(window.tempCeQuestions.slice(0,25).every(q => q.section === 'Mathematics'),'Q1-25 Mathematics');
  check(window.tempCeQuestions.slice(25,50).every(q => q.section === 'Physics'),'Q26-50 Physics');
  check(window.tempCeQuestions.slice(50,75).every(q => q.section === 'Chemistry'),'Q51-75 Chemistry');
  document.getElementById('ceTitle').value='Teacher fixture';
  await handleCreateExam({preventDefault(){}});
  check(saved?.status==='DRAFT' && saved.questions.length===75,'save');
  let count=0, images=0;
  for(const [i,q] of saved.questions.entries()){
    const b=expected[i];
    for(const key of ['num','q','opts','ans','image','optionImages']){
      check(JSON.stringify(q[key])===JSON.stringify(b[key]),'Q'+(i+1)+' '+key+' '+String(q[key]).slice(0,150)+' vs '+String(b[key]).slice(0,150));
    }
    for(let j=-1;j<4;j++){
      const html=j<0?formatQuestionStatement(q):SWRenderer.renderOption(q,j,q.opts[j]);
      const img=j<0?q.image:q.optionImages?.[j];
      if(img){check(html.split(img).length===2,'image Q'+q.num);images++}
      const t=j<0?q.q:q.opts[j];
      const el=document.createElement('div');
      el.innerHTML=html;
      SWRenderer.renderMath(el);
      check(el.querySelectorAll('.katex').length===(t.match(/\$[^$]+\$/g)||[]).length && !el.querySelector('.katex-error'),'math Q'+q.num+' field '+j);
      for(const m of t.matchAll(/\$([^$]+)\$/g)){
        katex.renderToString(m[1],{throwOnError:true,strict:'ignore'});
        count++;
      }
    }
  }
  check(count===268 && images===20,'render counts '+count+' '+images);
  const encode=async blob=>new Promise(resolve=>{const r=new FileReader();r.onload=()=>resolve(r.result.split(',')[1]);r.readAsDataURL(blob)});
  check(saved.questions.every(q=>q.review_status!=='verified'),'automatic approval');
  return {count,images,zip:await encode(bundle.file),saved};
}
const script=[
  'window.onerror=(msg,src,line)=>document.body.textContent=msg+" line "+line; const tick=setInterval(()=>{},1);',
  read('assets/katex/katex.min.js'),read('assets/katex/contrib/auto-render.min.js'),read('assets/sw_question_renderer.js'),read('assets/word_bundle.js'),
  functions,extract('parseEmbeddedQuestionOptions',portal),extract('formatQuestionStatement',portal),
  'const word="'+bytes(fixture)+'",ref="'+bytes(reference)+'";',
  'const exams=[], noop=()=>{},saveAllState=noop,renderAll=noop,showFlash=noop,escapeHtml=String; let saved; function dbSaveExam(e){saved=JSON.parse(JSON.stringify(e))} const openQuestionManagerModal=noop;window.alert=m=>{if(!m.includes("saved as DRAFT"))throw Error(m)};',
  'const get=document.getElementById.bind(document); document.getElementById=id=>get(id)||document.body.appendChild(Object.assign(document.createElement("div"),{id,value:""}));',
  exercise.toString(),
  'document.body.textContent="running";exercise().then(x=>document.body.textContent=JSON.stringify(x)).catch(e=>document.body.textContent=e.stack).finally(()=>clearInterval(tick));'
].join('\n;\n').replace(/<\/script/gi,'<\\/script');
const page=path.join(dir,'test.html');
new (require('node:vm').Script)(script);
fs.writeFileSync(page,'<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\';script-src \'unsafe-inline\';img-src data:;style-src \'unsafe-inline\'"><body><script>'+script+'</script>');
const chrome=process.env.CHROME_BIN||'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const result=spawnSync(chrome,['--headless','--no-first-run','--disable-background-networking','--disable-sync','--disable-component-update','--disable-extensions','--host-resolver-rules=MAP * ~NOTFOUND','--user-data-dir='+path.join(dir,'profile'),'--virtual-time-budget=30000','--dump-dom',require('node:url').pathToFileURL(page).href],{encoding:'utf8',maxBuffer:16000000,timeout:60000,windowsHide:true});
fs.unlinkSync(page);

const raw=result.stdout?.match(/<body>([\s\S]*)<\/body>/)?.[1]||'';
assert.ok(raw.startsWith('{'),raw.slice(0,550)+' '+(result.error||result.stderr.slice(-250)));
const data=JSON.parse(raw.replaceAll('&lt;','<').replaceAll('&gt;','>').replaceAll('&amp;','&'));
if(process.argv[4])fs.writeFileSync(process.argv[4],Buffer.from(data.zip,'base64'),{flag:'wx'});
// Run the real save handler with offline auth and an in-memory DB.
const edge=read('supabase/functions/admin-save-exam/index.ts');
let save,stored;
require('node:vm').runInNewContext(require('node:module').stripTypeScriptTypes(edge.slice(edge.indexOf('Deno.serve('))),{
  Deno:{serve:fn=>{save=fn}},handleCorsPreflight:()=>null,requireRole:async()=>({}),
  jsonResponse:(_,status,body)=>Response.json(body,{status}),
  getAdminSupabaseClient:()=>({from:()=>({upsert(row){
    stored=JSON.parse(JSON.stringify(row));
    return {select:()=>({single:async()=>({data:stored,error:null})})};
  }})})
});
save(new Request('http://localhost/admin-save-exam',{method:'POST',body:JSON.stringify({exam:data.saved})})).then(async response=>{
  assert.equal(response.status,200);
  assert.deepEqual(stored.questions,data.saved.questions);
  assert.deepEqual((await response.json()).exam.questions,data.saved.questions);
  console.log('Offline backend round trip passed');
}).catch(e=>{console.error(e.message.slice(0,300));process.exitCode=1});
console.log('Matched',data.saved.questions.length,'questions,',data.count,'equations,',data.images,'images');
