// Run with Node; LAB_PLAYWRIGHT_MODULE may point to an installed Playwright package.
// All browser requests are intercepted. No API, account, or model writes occur.
import assert from 'node:assert/strict';
import { readFile, mkdir } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.LAB_PLAYWRIGHT_MODULE || 'playwright');
const assets = new URL('../src/vayca_agent/static/lab/', import.meta.url);
const screenshots = process.env.LAB_SCREENSHOTS_DIR || tmpdir();
await mkdir(screenshots, { recursive: true });
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(error.message));
const member = { id: 'owner-1', role: 'owner', email: 'owner@example.test' };
const auth = { member, csrf_token: 'test-csrf' };
let emailAvailable = true;
let bootstrapAvailable = true;
let unauthorized = false;
let rejected = false;
const posts = [];
const status = {
  member,
  workspace: { id: 'workspace-1', name: 'Test workspace' },
  environment: 'Test fixture',
  service: 'vayca-agent',
  revision: 'test-revision',
  model: 'test:model',
  models: ['test:model'],
  live_available: true,
  limits: { wall_clock_seconds: 120, max_tool_calls: 10, max_model_calls: 4, max_cases: 10 },
  budget: { limit_usd: 5, used_usd: null, remaining_usd: 4, blocked: false },
  admission: { limit_usd: 5, reserved_usd: 2, remaining_usd: 3, blocked: false },
  email_available: true,
};
const run = {
  id: 'run-1',
  kind: 'planning',
  mode: 'offline',
  model: null,
  status: 'completed',
  owner_id: member.id,
  visibility: 'personal',
  created_at: '2026-09-15T12:00:00Z',
  session_id: 'session-1',
  configuration: {},
  artifacts: {
    cost: null,
    view: {
      transcript: [{ role: 'user', text: '<img src=x onerror=alert(1)> Plan Kyoto' }],
      tool_calls: [{ name: 'places', status: 'unverified', evidence: 'fixture' }],
      evaluation: { checks: [{ name: 'Protection', status: 'skipped' }], cost: null },
    },
    files: {
      'case/proposal.json': { changes: [{ title: 'Later arrival' }] },
      'report.md': 'Recorded report, no pass inferred.',
    },
  },
};
await context.route('**/*', async (route) => {
  const request = route.request();
  const url = new URL(request.url());
  const reply = (data, code = 200) =>
    route.fulfill({ status: code, contentType: 'application/json', body: JSON.stringify(data) });
  if (url.pathname.startsWith('/v1/')) {
    if (request.method() === 'POST') {
      const body = request.postDataJSON();
      posts.push({ path: url.pathname, body, csrf: request.headers()['x-csrf-token'] });
      if (!url.pathname.includes('/auth/'))
        assert.equal(request.headers()['x-csrf-token'], auth.csrf_token);
      if (rejected) return reply({ detail: 'Fixture rejection' }, 403);
      if (url.pathname.endsWith('/visibility')) run.visibility = body.visibility;
      if (url.pathname.endsWith('/settings')) status.model = body.model;
      return reply(
        url.pathname.endsWith('/runs') ? { run } : url.pathname.includes('/auth/') ? auth : {},
      );
    }
    if (url.pathname.endsWith('/auth/options'))
      return reply({ owner_setup_available: bootstrapAvailable, email_available: emailAvailable });
    if (url.pathname.endsWith('/auth/me'))
      return reply(unauthorized ? { detail: 'Sign in' } : auth, unauthorized ? 401 : 200);
    if (url.pathname.endsWith('/status')) return reply(status);
    if (url.pathname.endsWith('/members'))
      return reply({
        members: [
          member,
          {
            id: 'member-2',
            email: 'member@example.test',
            role: 'member',
            active: true,
            password_set: false,
          },
        ],
      });
    if (url.pathname.endsWith('/runs')) return reply({ runs: [run] });
    if (
      url.pathname.endsWith('/artifacts/artifacts.json') ||
      url.pathname.endsWith('/artifacts/generator.json')
    ) {
      const name = url.pathname.split('/').at(-1);
      return route.fulfill({
        contentType: 'text/plain',
        headers: { 'Content-Disposition': `attachment; filename="${name}"` },
        body: JSON.stringify(
          name === 'artifacts.json' ? run.artifacts : run.artifacts.files['generator.json'],
        ),
      });
    }
    if (url.pathname.includes('/artifacts/')) return reply({ evidence: 'Downloaded fixture' });
    if (url.pathname.endsWith('/run-1')) return reply({ run });
    return reply({ detail: 'Unexpected endpoint' }, 404);
  }
  if (url.pathname === '/assets/vayca-logo.png')
    return route.fulfill({
      body: await readFile(new URL('../../../marketing/assets/vayca-logo.png', import.meta.url)),
      contentType: 'image/png',
    });
  let file = url.pathname.split('/').at(-1);
  if (['/admin/lab', '/admin/lab/replanning'].includes(url.pathname)) file = 'center.html';
  if (url.pathname === '/admin/lab/login') file = 'login.html';
  if (
    ['center.html', 'center.js', 'center.css', 'login.html', 'login.js', 'style.css'].includes(file)
  ) {
    return route.fulfill({
      body: await readFile(new URL(file, assets)),
      contentType: file.endsWith('.js')
        ? 'application/javascript'
        : file.endsWith('.css')
          ? 'text/css'
          : 'text/html',
    });
  }
  return route.fulfill({ status: 404, body: '' });
});
async function ready(path = '/admin/lab') {
  await page.goto(`https://lab.test${path}`);
  await page.waitForFunction(() =>
    document.querySelector('#page-status')?.textContent.startsWith('Ready.'),
  );
}
async function postClick(selector) {
  const before = posts.length;
  await page.click(selector);
  await page.waitForFunction(
    () => !document.querySelector('#page-status')?.classList.contains('is-error'),
  );
  await page.waitForTimeout(100);
  assert.equal(posts.length, before + 1);
  return posts.at(-1);
}
try {
  await ready();
  assert.equal(await page.locator('#run-scope').inputValue(), 'mine');
  assert.equal(await page.locator('#execution-mode').inputValue(), 'live');
  assert.equal(await page.locator('#run-plan').isDisabled(), true);
  assert.match(await page.locator('#execution-facts').innerText(), /Unknown/);
  assert.match(
    await page.locator('#runtime-safety').innerText(),
    /synthetic Lab data.*No traveler data access, bookings, cancellations, or messages/s,
  );
  assert.match(await page.locator('#execution-facts').innerText(), /Daily provider cost \/ limit/);
  assert.match(
    await page.locator('#execution-facts').innerText(),
    /Run admission reserved \/ limit/,
  );
  await page.fill('#plan-message', 'Plan Kyoto');
  await page.check('#confirm-live');
  await postClick('#run-plan');
  assert.equal(posts.at(-1).body.confirm_live, true);
  assert.equal(posts.at(-1).body.model, 'test:model');
  assert.equal(await page.locator('#confirm-live').isChecked(), false);
  await page.waitForFunction(() => !document.querySelector('#execution-mode').disabled);
  assert.match(await page.locator('#artifact-panel').innerText(), /<img src=x/);
  assert.equal(await page.locator('#artifact-panel img').count(), 0);
  await page.click('#tab-tools');
  assert.match(await page.locator('#artifact-panel').innerText(), /fixture/);
  await page.click('#tab-proposal');
  assert.match(await page.locator('#artifact-panel').innerText(), /Later arrival/);
  await page.click('#tab-checks');
  assert.match(await page.locator('#artifact-panel').innerText(), /skipped/);
  await page.click('#tab-report');
  assert.match(await page.locator('#artifact-panel').innerText(), /no pass inferred/);
  await page.click('#tab-raw');
  assert.match(await page.locator('#artifact-panel').innerText(), /Not recorded/);
  assert.equal(await page.locator('.center-downloads a').count(), 6);
  const downloadEvent = page.waitForEvent('download');
  await page.locator('.center-downloads a[download="cost"]').click();
  const download = await downloadEvent;
  assert.equal(await readFile(await download.path(), 'utf8'), 'null');
  await page.locator('#tab-raw').press('Home');
  assert.equal(await page.locator('#tab-messages').getAttribute('aria-selected'), 'true');
  await page
    .locator('#debugger')
    .screenshot({ path: join(screenshots, 'lab-center-debugger.png') });
  const originalArtifacts = run.artifacts;
  // Same files/record/event shape as the durable delayed_arrival_001 fixed run.
  run.kind = 'replanning';
  run.artifacts = {
    files: {
      'run.json': {
        schema: 'vayca-lab-run.v1',
        case_id: 'delayed_arrival_001',
        status: 'completed',
        evaluation_passed: false,
        latency_ms: 260,
        model_call_count: 0,
        tool_call_count: 7,
      },
      'trace.jsonl': [
        {
          kind: 'user.message',
          event_id: 'event-0003',
          text: 'Our train now gets in at 4:00. Please repair the afternoon.',
          case_id: 'delayed_arrival_001',
        },
        { kind: 'mcp.discovery', tools: [{ name: 'get_trip' }] },
        { kind: 'tools.discovered', tools: [{ name: 'get_travel_time' }] },
        {
          kind: 'tool.call',
          event_id: 'event-0004',
          tool_name: 'get_trip',
          arguments: { trip_id: 'lab-trip-001' },
          result: { status: 'observed', evidence_id: 'trip:lab-trip-001:visible-v1' },
          error: null,
          duration_ms: 12,
        },
        {
          kind: 'model.request',
          provider: 'test',
          model: 'test:model',
          task: 'disruption_replanning',
          call_limit: 1,
          prompt: 'not for debugger display',
        },
        {
          kind: 'model.response',
          status: 'completed',
          latency_ms: 24,
          input_tokens: 40,
          output_tokens: 8,
          cost: null,
          cost_status: 'unknown',
          reasoning: 'not for debugger display',
        },
        {
          kind: 'assistant.message',
          event_id: 'event-0012',
          text: 'Dinner remains unchanged.',
          proposal: { resolution: 'leave_open' },
        },
      ],
      'evaluation.json': {
        schema: 'vayca-lab-evaluation.v1',
        case_id: 'delayed_arrival_001',
        status: 'completed',
        passed: false,
        findings: [
          {
            check_id: 'timing_feasibility',
            status: 'failed',
            message: 'A feasible observed repair exists but the proposal does not provide it.',
            evidence_refs: ['route:route-station-gallery'],
            critical: false,
          },
          {
            check_id: 'protected_commitment',
            status: 'passed',
            message: 'Dinner remains the same confirmed commitment.',
            evidence_refs: ['trip:lab-trip-001:visible-v1'],
            critical: false,
          },
        ],
      },
      'proposal.json': {
        status: 'valid',
        proposal: {
          case_id: 'delayed_arrival_001',
          resolution: 'leave_open',
          assistant_message: 'Dinner remains unchanged.',
        },
      },
    },
  };
  await page.click('#refresh-runs');
  await page.waitForFunction(() =>
    document.querySelector('#run-metrics').textContent.includes('260 ms'),
  );
  assert.match(await page.locator('#run-metrics').innerText(), /Model calls: 0.*Tool calls: 7/);
  await page.click('#tab-messages');
  assert.match(await page.locator('#artifact-panel').innerText(), /Our train now gets in/);
  assert.match(await page.locator('#artifact-panel').innerText(), /Dinner remains unchanged/);
  assert.doesNotMatch(await page.locator('#artifact-panel').innerText(), /tool.call/);
  await page.click('#tab-tools');
  assert.match(await page.locator('#artifact-panel').innerText(), /trip:lab-trip-001:visible-v1/);
  assert.match(await page.locator('#artifact-panel').innerText(), /model.response/);
  assert.match(await page.locator('#artifact-panel').innerText(), /cost status.*unknown/s);
  assert.doesNotMatch(
    await page.locator('#artifact-panel').innerText(),
    /not for debugger display|Our train now gets in/,
  );
  await page.click('#tab-checks');
  assert.match(
    await page.locator('#artifact-panel').innerText(),
    /Recorded failure.*timing_feasibility/s,
  );
  assert.match(
    await page.locator('#artifact-panel').innerText(),
    /Recorded pass.*protected_commitment/s,
  );
  await page
    .locator('#debugger')
    .screenshot({ path: join(screenshots, 'lab-center-fixed-debugger.png') });
  run.kind = 'batch';
  run.artifacts = {
    files: {
      'manifest.json': {
        cases: [
          {
            case_id: 'case-a',
            run: 'runs/case-a',
            fixture: 'fixtures/case-a.json',
            expectations: 'expectations/case-a.json',
          },
          { case_id: 'case-b' },
          { case_id: 'case-c' },
        ],
      },
      'generator.json': { config: { seed: 19, count: 3 } },
      'runs/case-a/run.json': { status: 'completed', evaluation_passed: false },
      'runs/case-a/evaluation.json': {
        status: 'completed',
        passed: false,
        findings: [
          {
            check_id: 'timing',
            status: 'failed',
            message: 'Arrival exceeds activity window',
            evidence_refs: ['route-a'],
          },
          {
            check_id: 'evidence',
            status: 'unsupported',
            message: 'No availability fact',
            evidence_refs: [],
          },
        ],
      },
      'runs/case-a/proposal.json': {
        resolution: 'leave_open',
        assistant_message: 'Case A proposal',
      },
      'runs/case-a/trace.jsonl': [{ kind: 'tool.call', evidence_id: 'route-a' }],
      'fixtures/case-a.json': { case_id: 'case-a' },
      'expectations/case-a.json': {
        expected_category: 'alternative',
        findings: [{ status: 'passed', message: 'This is an expectation, not evidence' }],
      },
      'runs/case-b/run.json': { status: 'completed', evaluation_passed: true },
      'runs/case-b/evaluation.json': {
        findings: [
          {
            check_id: 'protection',
            status: 'passed',
            message: 'Protected item unchanged',
            evidence_refs: ['protected-b'],
          },
        ],
      },
      'runs/case-b/proposal.json': { assistant_message: 'Case B proposal' },
    },
  };
  await page.click('#refresh-runs');
  await page.waitForFunction(() => document.querySelector('#batch-case').options.length === 4);
  await page.selectOption('#batch-case', 'case-a');
  await page.click('#tab-checks');
  assert.match(await page.locator('#artifact-panel').innerText(), /Recorded failure.*timing/s);
  assert.match(await page.locator('#artifact-panel').innerText(), /Unsupported claim/);
  assert.doesNotMatch(await page.locator('#artifact-panel').innerText(), /This is an expectation/);
  await page.selectOption('#batch-case', 'case-b');
  assert.match(await page.locator('#artifact-panel').innerText(), /Recorded pass.*protection/s);
  assert.doesNotMatch(await page.locator('#artifact-panel').innerText(), /Arrival exceeds/);
  await page.click('#tab-proposal');
  assert.match(await page.locator('#artifact-panel').innerText(), /Case B proposal/);
  assert.doesNotMatch(await page.locator('#artifact-panel').innerText(), /Case A proposal/);
  await page.selectOption('#batch-case', 'case-c');
  await page.click('#tab-checks');
  assert.match(await page.locator('#case-summary').innerText(), /unverified/);
  assert.match(await page.locator('#artifact-panel').innerText(), /No checks records available/);
  await page.selectOption('#batch-case', 'case-a');
  await page.click('#tab-checks');
  await page
    .locator('#debugger')
    .screenshot({ path: join(screenshots, 'lab-center-batch-debugger.png') });
  await page.click('#tab-raw');
  const allDownloadEvent = page.waitForEvent('download');
  await page.locator('a[download="artifacts.json"]').click();
  const allDownload = await allDownloadEvent;
  assert.deepEqual(JSON.parse(await readFile(await allDownload.path(), 'utf8')), run.artifacts);
  const generatorDownloadEvent = page.waitForEvent('download');
  await page.locator('a[href$="/artifacts/generator.json"]').click();
  const generatorDownload = await generatorDownloadEvent;
  assert.deepEqual(JSON.parse(await readFile(await generatorDownload.path(), 'utf8')), {
    config: { seed: 19, count: 3 },
  });
  run.artifacts = originalArtifacts;
  run.kind = 'planning';
  await page.click('#refresh-runs');
  await page.waitForFunction(() => document.querySelector('#batch-navigation').hidden);
  await page.selectOption('#execution-mode', 'offline');
  await page.click('#followup');
  await page.fill('#plan-message', 'Add a quiet afternoon');
  const followup = await postClick('#run-plan');
  assert.equal(followup.body.session_id, 'session-1');
  assert.equal(followup.body.confirm_live, false);
  await page.waitForFunction(() => !document.querySelector('#execution-mode').disabled);
  await page.click('#new-session');
  await page.check('[name="repair-source"][value="generated"]');
  await page.fill('#case-count', '4');
  await page.fill('#case-seed', '19');
  const batch = await postClick('#run-repair');
  assert.equal(batch.body.kind, 'batch');
  assert.equal(batch.body.count, 4);
  assert.equal(batch.body.seed, 19);
  assert.ok(batch.body.message.length);
  await page.waitForFunction(() => !document.querySelector('#execution-mode').disabled);
  await page.check('[name="repair-source"][value="fixed"]');
  const fixed = await postClick('#run-repair');
  assert.equal(fixed.body.kind, 'replanning');
  assert.equal(fixed.body.count, 1);
  await page.waitForFunction(() => !document.querySelector('#execution-mode').disabled);
  await page.check('#team-visibility');
  await page.waitForFunction(() =>
    document.querySelector('#run-summary').textContent.includes('team'),
  );
  assert.equal(run.visibility, 'team');
  await page.selectOption('#run-scope', 'team');
  await page.waitForFunction(
    () => document.querySelector('#runs-title').textContent === 'Team Runs',
  );
  status.budget.blocked = true;
  await page.click('#refresh-runs');
  await page.waitForFunction(() =>
    document.querySelector('#availability').textContent.includes('blocked'),
  );
  await page.selectOption('#execution-mode', 'live');
  assert.equal(await page.locator('#run-plan').isDisabled(), true);
  status.budget.blocked = false;
  status.admission.blocked = true;
  await ready();
  assert.match(await page.locator('#availability').innerText(), /admission capacity exhausted/);
  assert.equal(await page.locator('#run-plan').isDisabled(), true);
  status.admission.blocked = false;
  run.status = 'queued';
  run.artifacts.worker_trigger = 'failed';
  await ready();
  await page.click('.lab-table-link');
  await page.waitForFunction(() => !document.querySelector('#retry-run').hidden);
  await postClick('#retry-run');
  assert.match(posts.at(-1).path, /\/retry$/);
  run.status = 'failed';
  await page.click('#refresh-runs');
  await page.waitForFunction(() =>
    document.querySelector('#run-summary').textContent.includes('failed'),
  );
  assert.equal(await page.locator('#retry-run').isVisible(), false);
  for (const trigger of ['failed', 'not_configured']) {
    run.artifacts.worker_trigger = trigger;
    run.status = 'queued';
    await page.click('#refresh-runs');
    await page.waitForFunction(() =>
      document.querySelector('#run-summary').textContent.includes('queued'),
    );
    assert.equal(await page.locator('#retry-run').isVisible(), true);
    assert.match(await page.locator('#run-error').innerText(), new RegExp(trigger));
    run.status = 'completed';
    await page.click('#refresh-runs');
    await page.waitForFunction(() =>
      document.querySelector('#run-summary').textContent.includes('completed'),
    );
    assert.equal(await page.locator('#run-error').isVisible(), false);
    assert.equal(await page.locator('#retry-run').isVisible(), false);
  }
  delete run.artifacts.worker_trigger;
  await page.fill('#invite-email', 'invited@example.test');
  await postClick('#invite-member');
  assert.deepEqual(posts.at(-1).body, { email: 'invited@example.test' });
  await postClick('#settings-form button');
  assert.deepEqual(posts.at(-1).body, { model: 'test:model' });
  page.once('dialog', (dialog) => dialog.accept());
  await postClick('#member-list button');
  assert.match(posts.at(-1).path, /\/members\/member-2\/revoke$/);
  await ready('/admin/lab/replanning');
  assert.match(await page.locator('#repair-form').getAttribute('class'), /is-selected/);
  await page.screenshot({ path: join(screenshots, 'lab-center-desktop.png'), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.screenshot({ path: join(screenshots, 'lab-center-mobile.png'), fullPage: true });
  member.role = 'member';
  run.owner_id = 'someone-else';
  await ready();
  assert.equal(await page.locator('#advanced-link').isVisible(), false);
  assert.equal(await page.locator('#team-settings').isVisible(), false);
  await page.click('.lab-table-link');
  await page.waitForFunction(() => !document.querySelector('#debugger').hidden);
  assert.equal(await page.locator('#visibility-label').isVisible(), false);
  assert.equal(await page.locator('#followup').isVisible(), false);
  await page.click('#logout');
  await page.waitForURL('**/admin/lab/login');
  assert.equal(posts.at(-1).csrf, auth.csrf_token);
  await page.fill('#email', 'owner@example.test');
  await page.fill('#password', 'test-password-123');
  rejected = true;
  await page.click('#login-submit');
  await page.waitForFunction(
    () => document.querySelector('#login-status').textContent === 'Fixture rejection',
  );
  assert.equal(posts.at(-1).path, '/v1/admin/lab/auth/login');
  rejected = false;
  unauthorized = true;
  await page.goto('https://lab.test/admin/lab');
  await page.waitForURL('**/admin/lab/login');
  await page.waitForFunction(() => !document.querySelector('#owner-setup').hidden);
  await page.click('#owner-setup');
  await page.fill('#email', 'owner@example.test');
  await page.fill('#password', 'test-password-123');
  await page.fill('#password-confirm', 'test-password-123');
  await page.fill('#admin-password', 'existing-test-admin');
  rejected = true;
  await page.click('#login-submit');
  await page.waitForFunction(
    () => document.querySelector('#login-status').textContent === 'Fixture rejection',
  );
  assert.equal(posts.at(-1).path, '/v1/admin/lab/auth/bootstrap');
  assert.deepEqual(posts.at(-1).body, {
    email: 'owner@example.test',
    password: 'test-password-123',
    admin_password: 'existing-test-admin',
  });
  rejected = false;
  await page.goto('about:blank');
  await page.goto('https://lab.test/admin/lab/login#setup=test-fragment-token-12345');
  assert.equal(new URL(page.url()).hash, '');
  assert.equal(await page.locator('#email-label').isVisible(), false);
  await page.fill('#password', 'test-password-123');
  await page.fill('#password-confirm', 'test-password-123');
  rejected = true;
  await page.click('#login-submit');
  await page.waitForFunction(
    () => document.querySelector('#login-status').textContent === 'Fixture rejection',
  );
  assert.equal(posts.at(-1).body.token, 'test-fragment-token-12345');
  assert.equal(posts.at(-1).path, '/v1/admin/lab/auth/setup');
  rejected = false;
  await page.click('#back-login');
  await page.click('#forgot-password');
  await page.fill('#email', 'unknown@example.test');
  await page.click('#login-submit');
  await page.waitForFunction(() =>
    document.querySelector('#login-status').textContent.includes('If an eligible account exists'),
  );
  assert.deepEqual(posts.at(-1).body, { email: 'unknown@example.test' });
  emailAvailable = false;
  bootstrapAvailable = false;
  await page.reload();
  await page.waitForTimeout(100);
  await page.click('#forgot-password');
  assert.match(await page.locator('#login-status').innerText(), /not configured/);
  assert.equal(await page.locator('#login-submit').isDisabled(), true);
  assert.equal(
    await page.locator('#login-status').evaluate((element) => getComputedStyle(element).color),
    'rgb(239, 172, 160)',
  );
  await page.screenshot({ path: join(screenshots, 'lab-center-login-mobile.png'), fullPage: true });
  assert.deepEqual(errors, []);
  console.log(
    'PASS: Run Center and accounts browser checks; every request intercepted, no external writes.',
  );
} finally {
  await browser.close();
}
