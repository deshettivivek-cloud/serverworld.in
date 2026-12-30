const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const assert = require('node:assert/strict');

const portal = fs.readFileSync(path.join(__dirname, '..', 'candidate_portal.html'), 'utf8').replace(/\r\n/g, '\n');

const submitBtn = { disabled: false, style: {}, innerText: 'Submit exam', title: '' };
const toasts = [];
const env = {
  activeProfile: { roll: 'SW101' },
  ServerWorldCurrentExam: {
    id: 999,
    shuffleQuestions: true,
    shuffleOptions: true,
    disableManualSubmit: true,
  },
  ServerWorldTimeLeft: 120,
  ServerWorldQuestions: [],
  ServerWorldAnswers: {},
  document: { querySelector: sel => (sel === '.mtz-btn-submit' ? submitBtn : null) },
  showExamToast: m => toasts.push(m),
  executeFinalSubmit: () => { env.__submitted = true; },
  Math, JSON, Array, Object, String, Number, parseInt,
};
vm.createContext(env);
for (const fn of ['swGetExamSettings', 'swSeededRng', 'swShuffleArray', 'swApplyStudentShuffle', 'swMapAnswersToOriginal', 'swUpdateSubmitButtonState', 'ServerWorldSubmit']) {
  const m = portal.match(new RegExp('^(?:async )?function ' + fn + '\\([^]*?^}', 'm'));
  assert.ok(m, fn + ' must exist in candidate_portal.html');
  vm.runInContext(m[0], env);
}

const baseQs = Array.from({ length: 10 }, (_, i) => ({
  num: i + 1,
  q: `Question ${i + 1}`,
  opts: ['OptA', 'OptB', 'OptC', 'OptD'],
  ans: i % 4,
  topic: i < 5 ? 'Physics' : 'Chemistry',
  section: i < 5 ? 'Physics' : 'Chemistry (Part B)',
}));

// 1. Different students get different question & option orders
env.activeProfile = { roll: 'SW101' };
const qs1 = env.swApplyStudentShuffle(baseQs, env.ServerWorldCurrentExam);
env.activeProfile = { roll: 'SW102' };
const qs2 = env.swApplyStudentShuffle(baseQs, env.ServerWorldCurrentExam);

assert.equal(qs1.length, 10);
assert.notDeepEqual(qs1.map(q => q.num), qs2.map(q => q.num), 'Questions should shuffle differently per student');
assert.ok(qs1.some((q, i) => q.opts.join('|') !== baseQs[q._origIdx].opts.join('|')), 'Options should be shuffled');

// 2. Selecting the displayed correct answer maps back to the original answer index
env.ServerWorldQuestions = qs1;
const dispAnswers = {};
qs1.forEach((q, dispIdx) => { dispAnswers[dispIdx] = q.ans; });
const mapped = env.swMapAnswersToOriginal(dispAnswers);
qs1.forEach((q) => {
  assert.equal(mapped[q._origIdx], baseQs[q._origIdx].ans, `Mapped answer for Q${q.num} must match original key`);
});

// 3. Submit button disabled while timer > 120s, enabled in last 2 min (<= 120s), forced auto-submit works
env.ServerWorldTimeLeft = 180;
env.swUpdateSubmitButtonState();
assert.equal(submitBtn.disabled, true);
assert.equal(submitBtn.innerText, 'Submit unlocks in last 2 min');
env.__submitted = false;
env.ServerWorldSubmit(false);
assert.equal(env.__submitted, false, 'Manual submit must be blocked while timer > 120s');
env.ServerWorldTimeLeft = 120;
env.swUpdateSubmitButtonState();
assert.equal(submitBtn.disabled, false, 'Submit button must unlock in the last 2 minutes');
assert.equal(submitBtn.innerText, 'Submit exam');
env.ServerWorldTimeLeft = 0;
env.swUpdateSubmitButtonState();
assert.equal(submitBtn.disabled, false);
env.ServerWorldSubmit(true);
assert.equal(env.__submitted, true, 'Forced auto-submit on timeout must proceed');

console.log('Shuffle, auto-submit, and mapping tests passed');
