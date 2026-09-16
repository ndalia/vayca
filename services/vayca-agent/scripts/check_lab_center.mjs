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
const fixtures = new URL('../src/vayca_agent/lab/fixtures/', import.meta.url);
const referenceScenario = JSON.parse(
  await readFile(new URL('delayed_arrival_001.json', fixtures), 'utf8'),
);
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
  family_id: 'delayed_arrival_family_v1',
  evaluation_scope: { planner: 'evaluated', model_selection: 'not evaluated' },
  artifacts: {
    cost: null,
    view: {
      transcript: [{ role: 'user', text: '<img src=x onerror=alert(1)> Plan Kyoto' }],
      tool_calls: [{ name: 'places', status: 'unverified', evidence: 'fixture' }],
      evaluation: { checks: [{ name: 'Protection', status: 'skipped' }], cost: null },
      final_state: {
        pending_question: null,
        itinerary: {
          timezone: 'America/Los_Angeles',
          options: [{ title: 'Kyoto Station', location: 'Kyoto Station' }],
          days: [
            {
              date: '2026-10-01',
              timezone: 'America/Los_Angeles',
              schedule: [
                {
                  option_index: 0,
                  starts_local: '2026-10-01T09:00',
                  ends_local: '2026-10-01T10:00',
                },
              ],
            },
          ],
        },
      },
    },
    files: {
      'case/proposal.json': { changes: [{ title: 'Later arrival' }] },
      'report.md': 'Recorded report, no pass inferred.',
    },
  },
};
const baselineRun = {
  id: 'baseline-1',
  kind: 'replanning',
  mode: 'offline',
  model: null,
  status: 'completed',
  owner_id: member.id,
  visibility: 'personal',
  created_at: '2026-09-14T12:00:00Z',
  family_id: 'delayed_arrival_family_v1',
};
const versions = [];
let versionSequence = 0;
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
      if (url.pathname.endsWith('/scenario-versions')) {
        const version = {
          id: `version-${++versionSequence}`,
          title: body.title,
          scenario: body.scenario,
          fingerprint: `sha256:test-${versionSequence}`,
        };
        versions.unshift(version);
        return reply({ version });
      }
      if (url.pathname.endsWith('/regression')) {
        const version = {
          id: `regression-${++versionSequence}`,
          title: body.title,
          scenario: referenceScenario,
          fingerprint: `sha256:regression-${versionSequence}`,
        };
        versions.unshift(version);
        return reply({ version });
      }
      if (url.pathname.endsWith('/runs')) {
        run.kind = body.kind;
        run.mode = body.mode;
        if (body.scenario_version_id) run.scenario_version_id = body.scenario_version_id;
        if (body.family_id) run.family_id = body.family_id;
      }
      return reply(
        url.pathname.endsWith('/runs') ? { run } : url.pathname.includes('/auth/') ? auth : {},
      );
    }
    if (url.pathname.endsWith('/auth/options'))
      return reply({ owner_setup_available: bootstrapAvailable, email_available: emailAvailable });
    if (url.pathname.endsWith('/auth/me'))
      return reply(unauthorized ? { detail: 'Sign in' } : auth, unauthorized ? 401 : 200);
    if (url.pathname.endsWith('/status')) return reply(status);
    if (url.pathname.endsWith('/scenario-versions')) return reply({ versions });
    if (/\/scenario-versions\/[^/]+$/.test(url.pathname)) {
      const version = versions.find((item) => item.id === url.pathname.split('/').at(-1));
      return version ? reply({ version }) : reply({ detail: 'Version not found' }, 404);
    }
    if (url.pathname.endsWith('/simulations'))
      return reply({
        families: [
          {
            id: 'delayed_arrival_family_v1',
            title: 'Delayed arrival',
            description: 'A delayed-arrival family with protected commitments.',
          },
          {
            id: 'cascading_disruption_family_v1',
            title: 'Cascading disruption',
            description: 'A disruption that affects more than one downstream activity.',
          },
        ],
        reference: { scenario: referenceScenario },
      });
    if (url.pathname.endsWith('/simulations/preview')) {
      assert.equal(url.searchParams.get('family_id'), 'cascading_disruption_family_v1');
      assert.equal(url.searchParams.get('seed'), '91');
      assert.equal(url.searchParams.get('count'), '3');
      return reply({
        configuration: {
          seed: 91,
          count: 3,
          arrival_delay_minutes: [1, 5, 10],
          transfer_minutes: [40],
          required_buffer_minutes: [10],
          family_id: 'cascading_disruption_family_v1',
        },
        cases: [0, 1, 2].map((index) => ({
          scenario: {
            ...referenceScenario,
            case_id: `preview-case-${index + 1}`,
            family_id: 'cascading_disruption_family_v1',
          },
          condition: { affected_activities: index + 2 },
          checks: ['Timing and transfer buffers', 'Protected dinner unchanged'],
        })),
      });
    }
    if (/\/runs\/[^/]+\/compare$/.test(url.pathname))
      return reply({
        comparison: {
          comparable: false,
          reason: 'The selected baseline uses a different scenario version.',
          baseline_run_id: url.searchParams.get('baseline_id'),
          candidate_run_id: 'run-1',
          findings: [],
        },
      });
    if (/\/runs\/[^/]+\/recommendations$/.test(url.pathname))
      return reply({
        schema: 'vayca-lab-advice.v1',
        source: 'deterministic_rules',
        run_id: 'run-1',
        recommendations: [
          {
            id: 'coverage-cascading',
            title: 'Exercise the cascading disruption family',
            rationale: 'The stored finding needs broader family coverage.',
            suggested_action: 'Preview and review the next family before changing code.',
            evidence_refs: ['files/evaluation.json/findings/0'],
            target_family_id: 'cascading_disruption_family_v1',
            review_required: true,
          },
        ],
        limitations: ['Rule-based advice; no advisory model was called.'],
      });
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
    if (url.pathname.endsWith('/runs')) return reply({ runs: [run, baselineRun] });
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
  if (['/admin/lab', '/admin/lab/launch', '/admin/lab/replanning'].includes(url.pathname))
    file = 'center.html';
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
async function ready(path = '/admin/lab/launch') {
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
  await page.evaluate(() =>
    sessionStorage.setItem('vayca.lab.planningDraft', 'Draft from Playground'),
  );
  await ready();
  assert.equal(await page.locator('#plan-message').inputValue(), 'Draft from Playground');
  assert.equal(await page.evaluate(() => sessionStorage.getItem('vayca.lab.planningDraft')), null);
  assert.equal(await page.locator('.lab-brand a').getAttribute('href'), '/admin/lab/launch');
  assert.equal(
    await page
      .locator('#owner-workspace-nav a')
      .filter({ hasText: 'Overview' })
      .getAttribute('href'),
    '/admin/lab#panel-overview',
  );
  assert.equal(
    await page.locator('#owner-workspace-nav a').filter({ hasText: 'Runs' }).getAttribute('href'),
    '/admin/lab#panel-evaluations',
  );
  assert.equal(
    await page
      .locator('#owner-workspace-nav a')
      .filter({ hasText: 'Version comparison' })
      .getAttribute('href'),
    '/admin/lab#panel-evaluations?view=compare',
  );
  assert.equal(await page.locator('#tab-outcome').getAttribute('aria-selected'), 'true');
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
  await page.selectOption('#execution-mode', 'offline');
  assert.equal(await page.locator('#run-plan').isDisabled(), false);
  await postClick('#run-plan');
  assert.equal(posts.at(-1).body.mode, 'offline');
  assert.equal(posts.at(-1).body.confirm_live, false);
  assert.equal(posts.at(-1).body.model, undefined);
  assert.equal(await page.locator('#confirm-live').isChecked(), false);
  await page.waitForFunction(() => !document.querySelector('#execution-mode').disabled);
  assert.match(await page.locator('#artifact-panel').innerText(), /Generated itinerary/);
  assert.match(await page.locator('#artifact-panel').innerText(), /Kyoto Station/);
  assert.match(
    await page.locator('#artifact-panel').innerText(),
    /America\/Los_Angeles local time/,
  );
  await page.click('#tab-messages');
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
  assert.equal(await page.locator('#tab-outcome').getAttribute('aria-selected'), 'true');
  await page
    .locator('#debugger')
    .screenshot({ path: join(screenshots, 'lab-center-debugger.png') });
  const originalArtifacts = run.artifacts;
  // Same files/record/event shape as the durable delayed_arrival_001 fixed run.
  run.kind = 'replanning';
  run.artifacts = {
    scenario: referenceScenario,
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
          schema: 'vayca-lab-proposal.v1',
          case_id: 'delayed_arrival_001',
          conflict_status: 'conflict',
          resolution: 'needs_information',
          infeasible_item_ids: ['activity-timed-001'],
          unavailable_item_ids: [],
          proposed_items: [],
          removed_from_schedule_ids: ['activity-timed-001'],
          protected_commitments: [
            {
              item_id: 'dinner-001',
              venue: 'Harbor Lantern',
              start_at: '2030-06-18T19:30:00-07:00',
              booking_status: 'confirmed',
              action_status: 'unchanged',
              evidence_refs: ['trip:lab-trip-001:visible-v1'],
            },
          ],
          unverified_information: [
            'A replacement itinerary was not produced by the existing replanner.',
          ],
          assistant_message: 'Dinner remains unchanged.',
        },
      },
      'planner_output.json': {
        source: 'deterministic planner',
        proposal_id: 'planner-proposal-1',
        selected_option_id: null,
      },
    },
  };
  await page.click('#refresh-runs');
  await page.waitForFunction(() =>
    document.querySelector('#run-metrics').textContent.includes('260 ms'),
  );
  assert.match(await page.locator('#run-summary').innerText(), /Agent checks: failed/);
  assert.match(await page.locator('#run-metrics').innerText(), /Model calls: 0.*Tool calls: 7/);
  assert.match(
    await page.locator('#run-scope-summary').innerText(),
    /planner: evaluated.*model selection: not evaluated/,
  );
  const recordedScope = run.evaluation_scope;
  delete run.evaluation_scope;
  await page.click('#refresh-runs');
  await page.waitForFunction(() =>
    document.querySelector('#run-scope-summary').textContent.includes('planner: unknown'),
  );
  run.execution_scope = 'planner_evaluation';
  await page.click('#refresh-runs');
  await page.waitForFunction(() =>
    document.querySelector('#run-scope-summary').textContent.includes('harness-controlled tools'),
  );
  assert.match(
    await page.locator('#run-scope-summary').innerText(),
    /model selection: not configured/,
  );
  delete run.execution_scope;
  run.evaluation_scope = recordedScope;
  await page.click('#tab-outcome');
  assert.match(await page.locator('#artifact-panel').innerText(), /Before \/ starting fixture/);
  assert.match(await page.locator('#artifact-panel').innerText(), /not an agent observation/);
  assert.match(await page.locator('#artifact-panel').innerText(), /Booking status: confirmed/);
  assert.match(await page.locator('#artifact-panel').innerText(), /Action status: unchanged/);
  assert.doesNotMatch(
    await page.locator('#artifact-panel').innerText(),
    /Action status: confirmed/,
  );
  assert.match(await page.locator('#artifact-panel').innerText(), /conflict status.*conflict/s);
  assert.match(await page.locator('#artifact-panel').innerText(), /resolution.*needs_information/s);
  assert.match(
    await page.locator('#artifact-panel').innerText(),
    /removed from schedule ids.*activity-timed-001/s,
  );
  assert.match(
    await page.locator('#artifact-panel').innerText(),
    /No proposed itinerary items were recorded/,
  );
  assert.doesNotMatch(await page.locator('#artifact-panel').innerText(), /left this time open/);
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
  await page.click('#tab-raw');
  assert.ok((await page.locator('a[download="planner_output.json"]').count()) >= 1);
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
      'generator.json': {
        config: { family_id: 'cascading_disruption_family_v1', seed: 91, count: 3 },
      },
      'summary.json': {
        schema: 'vayca-lab-batch-summary.v1',
        seed: 91,
        mode: 'offline',
        counts: { cases: 3, harness_completed: 3, passed: 1, failed: 2, skipped: 0 },
        status_counts: { completed: 3 },
        family_ids: ['delayed_arrival_family_v1'],
      },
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
      'runs/case-b/proposal.json': {
        status: 'valid',
        proposal: {
          schema: 'vayca-lab-proposal.v1',
          case_id: 'case-b',
          conflict_status: 'no_conflict',
          resolution: 'preserve_original',
          proposed_items: [],
          removed_from_schedule_ids: [],
          assistant_message: 'Case B proposal',
        },
      },
      'fixtures/case-b.json': { ...referenceScenario, case_id: 'case-b' },
      'fixtures/case-c.json': { ...referenceScenario, case_id: 'case-c' },
    },
  };
  await page.click('#refresh-runs');
  await page.waitForFunction(() => document.querySelector('#batch-case').options.length === 4);
  await page.click('#tab-outcome');
  assert.match(await page.locator('#artifact-panel').innerText(), /Recorded batch summary/);
  assert.match(await page.locator('#artifact-panel').innerText(), /harness completed/);
  assert.match(await page.locator('#artifact-panel').innerText(), /Recorded case results/);
  await page.selectOption('#batch-case', 'case-a');
  await page.click('#tab-checks');
  assert.match(await page.locator('#artifact-panel').innerText(), /Recorded failure.*timing/s);
  assert.match(await page.locator('#artifact-panel').innerText(), /Unsupported claim/);
  assert.doesNotMatch(await page.locator('#artifact-panel').innerText(), /This is an expectation/);
  await page.selectOption('#batch-case', 'case-b');
  assert.match(await page.locator('#artifact-panel').innerText(), /Recorded pass.*protection/s);
  assert.doesNotMatch(await page.locator('#artifact-panel').innerText(), /Arrival exceeds/);
  await page.click('#tab-outcome');
  assert.match(await page.locator('#artifact-panel').innerText(), /Before \/ starting fixture/);
  assert.match(await page.locator('#artifact-panel').innerText(), /Case B proposal/);
  await page.click('#tab-proposal');
  assert.match(await page.locator('#artifact-panel').innerText(), /Case B proposal/);
  assert.doesNotMatch(await page.locator('#artifact-panel').innerText(), /Case A proposal/);
  await page.selectOption('#batch-case', 'case-c');
  await page.click('#tab-checks');
  assert.match(await page.locator('#case-summary').innerText(), /unverified/);
  assert.match(await page.locator('#artifact-panel').innerText(), /No checks records available/);
  await page.selectOption('#batch-case', { index: 2 });
  await page.click('#tab-outcome');
  assert.equal(await page.locator('#tab-outcome').getAttribute('aria-selected'), 'true');
  assert.match(await page.locator('#artifact-panel').innerText(), /Before \/ starting fixture/);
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
    config: { family_id: 'cascading_disruption_family_v1', seed: 91, count: 3 },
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
  await page.selectOption('#simulation-family', 'cascading_disruption_family_v1');
  await page.fill('#case-count', '3');
  await page.fill('#case-seed', '91');
  await page.click('#preview-cases');
  await page.waitForFunction(() =>
    document
      .querySelector('#simulation-preview')
      .textContent.includes('Checks to run (not executed)'),
  );
  await page.locator('#simulation-preview details').first().click();
  await page.locator('#simulation-preview details').last().click();
  assert.match(await page.locator('#simulation-preview').innerText(), /affected activities: 2/);
  assert.match(
    await page.locator('#simulation-preview').innerText(),
    /Operator-provided availability \(not agent-observed\)/i,
  );
  assert.doesNotMatch(await page.locator('#simulation-preview').innerText(), /Recorded checks/);
  assert.match(await page.locator('#simulation-preview').innerText(), /seed.*91/s);
  await page.fill('#version-title', 'Saved cascading case');
  const saved = await postClick('#save-version');
  assert.equal(saved.path, '/v1/admin/lab/scenario-versions');
  assert.equal(saved.body.title, 'Saved cascading case');
  assert.equal(saved.body.scenario.family_id, 'cascading_disruption_family_v1');
  assert.equal(saved.body.scenario.case_id, 'preview-case-1');
  await page.waitForFunction(
    () => document.querySelector('[name="repair-source"][value="version"]').checked,
  );
  await page.click('#inspect-version');
  await page.waitForFunction(() =>
    document.querySelector('#scenario-version-detail').textContent.includes('Saved cascading case'),
  );
  const savedRun = await postClick('#run-repair');
  assert.equal(savedRun.body.kind, 'replanning');
  assert.equal(savedRun.body.scenario_version_id, 'version-1');
  assert.equal(savedRun.body.family_id, undefined);
  await page.waitForFunction(() => !document.querySelector('#execution-mode').disabled);
  await page.selectOption('#baseline-run', 'baseline-1');
  await page.click('#compare-run');
  await page.waitForFunction(() =>
    document.querySelector('#run-comparison').textContent.includes('Not comparable'),
  );
  assert.match(await page.locator('#run-comparison').innerText(), /no outcome is inferred/i);
  await page.click('#refresh-runs');
  await page.waitForFunction(() =>
    document.querySelector('#page-status').textContent.includes('Runs refreshed.'),
  );
  assert.equal(await page.locator('#run-comparison').isVisible(), true);
  assert.match(await page.locator('#run-comparison').innerText(), /Not comparable/);
  await page.fill('#regression-title', 'Review saved cascading case');
  const regression = await postClick('#save-regression');
  assert.equal(regression.path, '/v1/admin/lab/runs/run-1/regression');
  assert.equal(regression.body.title, 'Review saved cascading case');
  assert.match(await page.locator('#advice-panel').innerText(), /rule-based advice/i);
  assert.match(
    await page.locator('#advice-panel').innerText(),
    /files\/evaluation\.json\/findings\/0/,
  );
  await page.check('[name="repair-source"][value="generated"]');
  const batch = await postClick('#run-repair');
  assert.equal(batch.body.kind, 'batch');
  assert.equal(batch.body.count, 3);
  assert.equal(batch.body.seed, 91);
  assert.equal(batch.body.family_id, 'cascading_disruption_family_v1');
  assert.equal(batch.body.preset_id, undefined);
  assert.ok(batch.body.message.length);
  await page.waitForFunction(() => !document.querySelector('#execution-mode').disabled);
  await page.check('[name="repair-source"][value="fixed"]');
  const fixed = await postClick('#run-repair');
  assert.equal(fixed.body.kind, 'replanning');
  assert.equal(fixed.body.count, 1);
  assert.equal(fixed.body.preset_id, undefined);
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
  await page.setViewportSize({ width: 768, height: 900 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.screenshot({ path: join(screenshots, 'lab-center-tablet.png'), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.screenshot({ path: join(screenshots, 'lab-center-mobile.png'), fullPage: true });
  member.role = 'member';
  run.owner_id = 'someone-else';
  await ready();
  assert.equal(await page.locator('#owner-workspace-nav').isVisible(), false);
  assert.equal(await page.locator('#owner-link').isVisible(), false);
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
