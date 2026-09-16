(() => {
  const $ = (id) => document.getElementById(id);
  const state = { scenarios: null, busy: false, csrfToken: null };

  function node(tag, className, text) {
    const value = document.createElement(tag);
    if (className) value.className = className;
    if (text !== undefined && text !== null) value.textContent = String(text);
    return value;
  }

  function setStatus(message, error = false) {
    const status = $('page-status');
    status.textContent = message;
    status.classList.toggle('is-error', error);
  }

  function json(value) {
    return JSON.stringify(value, null, 2);
  }

  function formatTime(value) {
    if (!value) return '-';
    const date = new Date(value);
    return Number.isNaN(date.getTime())
      ? String(value)
      : date.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
  }

  function formatClock(value) {
    if (!value) return '-';
    const date = new Date(value);
    return Number.isNaN(date.getTime())
      ? String(value)
      : date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  }

  function statusClass(value) {
    const normalized = String(value || 'unknown').toLowerCase();
    if (normalized === 'true') return 'passed';
    if (normalized === 'false') return 'failed';
    return [
      'passed',
      'failed',
      'unsupported',
      'error',
      'skipped',
      'timeout',
      'interrupted',
    ].includes(normalized)
      ? normalized
      : 'unknown';
  }

  function statusBadge(label, value) {
    return node('span', `status-badge ${statusClass(value)}`, label);
  }

  function append(parent, ...children) {
    children.filter(Boolean).forEach((child) => parent.append(child));
    return parent;
  }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {});
    const method = options.method || 'GET';
    headers.set('Accept', 'application/json');
    if (options.body) headers.set('Content-Type', 'application/json');
    if (method !== 'GET' && method !== 'HEAD' && state.csrfToken)
      headers.set('X-CSRF-Token', state.csrfToken);
    const response = await fetch(path, { ...options, credentials: 'same-origin', headers });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = body.detail;
      const error = new Error(
        typeof detail === 'string'
          ? detail
          : detail
            ? JSON.stringify(detail)
            : `Request failed (${response.status})`,
      );
      error.status = response.status;
      throw error;
    }
    return body;
  }

  async function loadAccountSession() {
    try {
      const auth = await request('/v1/admin/lab/auth/me');
      state.csrfToken = auth.csrf_token || null;
    } catch (error) {
      if (error.status !== 404) throw error;
    }
  }

  function scenarioView(scenario) {
    const trip = scenario.trip;
    const items = node('ul', 'scenario-list');
    [...trip.items, ...trip.alternatives].forEach((item) => {
      const label = item.kind === 'alternative' ? 'Optional' : item.kind;
      const line = node('li');
      append(
        line,
        node('strong', '', `${item.title} / ${label}`),
        node(
          'span',
          '',
          `${formatClock(item.start_at)} - ${formatClock(item.end_at)} / ${item.venue} / ${item.booking_status}`,
        ),
      );
      items.append(line);
    });

    const facts = node('div', 'scenario-facts');
    [
      ['Trip', trip.trip_id],
      ['Timezone', trip.timezone],
      [
        'Arrival changed',
        `${formatClock(trip.original_arrival_at)} → ${formatClock(trip.current_arrival_at)}`,
      ],
      ['Protected', trip.protected_item_ids.join(', ')],
    ].forEach(([label, value]) => {
      const fact = node('div', 'scenario-fact');
      append(fact, node('span', '', label), node('strong', '', value));
      facts.append(fact);
    });

    const requestBox = node('div', 'scenario-request');
    append(requestBox, node('strong', '', 'User request'), node('span', '', scenario.task));

    const routes = node(
      'p',
      'panel-note',
      `${trip.routes.length} route facts / ${trip.availability.length} availability facts`,
    );
    return append(node('div', 'scenario-content'), facts, requestBox, items, routes);
  }

  function renderScenarios(data) {
    state.scenarios = data;
    const reference = data.reference;
    $('reference-scenario').replaceChildren(scenarioView(reference));
    $('reference-source').textContent = reference.source;
    $('run-reference').disabled = false;
    $('run-batch').disabled = false;
    setStatus('Ready. Offline mode will run the real VAYCA replanning entry point.', false);
  }

  function selectedMode() {
    const mode = $('execution-mode').value;
    if (mode === 'real') {
      const model = $('model-name').value.trim();
      if (!model || !$('confirm-real').checked) {
        throw new Error('Enter provider:model and confirm the real model call before running.');
      }
      return { mode, model, confirm_real: true };
    }
    return { mode: 'offline', model: null, confirm_real: false };
  }

  function setBusy(busy) {
    state.busy = busy;
    $('run-reference').disabled = busy || !state.scenarios;
    $('run-batch').disabled = busy || !state.scenarios;
    $('execution-mode').disabled = busy;
    $('batch-seed').disabled = busy;
    $('batch-count').disabled = busy;
    $('model-name').disabled = busy;
    $('confirm-real').disabled = busy;
  }

  function metric(label, value) {
    const item = node('div', 'result-metric');
    append(item, node('span', '', label), node('strong', '', value));
    return item;
  }

  function runStatus(record) {
    if (record.status !== 'completed') return record.status;
    return record.evaluation_passed ? 'passed' : 'failed';
  }

  function resultHeader(record, label) {
    const header = node('div', 'result-header');
    const copy = node('div');
    append(
      copy,
      node('p', 'eyebrow', label),
      node('h2', '', record.case_id),
      node('p', 'panel-note', `${record.mode} / ${record.run_id}`),
    );
    append(header, copy, statusBadge(runStatus(record), runStatus(record)));
    return header;
  }

  function renderProposal(data) {
    const section = node('section', 'result-section');
    const title = node('h3', '', 'What VAYCA proposed');
    const artifact = data.proposal || {};
    if (artifact.status !== 'valid' || !artifact.proposal) {
      const invalid = node('div', 'finding failed');
      append(
        invalid,
        node('strong', '', 'Malformed or unavailable proposal'),
        node(
          'p',
          '',
          artifact.parse_error || artifact.error || 'No structured proposal was recorded.',
        ),
      );
      const raw = node('details', 'raw-artifacts');
      raw.append(node('summary', '', 'Inspect raw proposal output'));
      raw.append(node('pre', '', json(artifact.raw_output || artifact)));
      return append(section, title, invalid, raw);
    }

    const proposal = artifact.proposal;
    const summary = node('div', 'proposal-summary');
    append(
      summary,
      node('strong', '', `${proposal.conflict_status} / ${proposal.resolution}`),
      node(
        'span',
        '',
        `Infeasible: ${proposal.infeasible_item_ids.join(', ') || 'none'} / Removed from proposal: ${proposal.removed_from_schedule_ids.join(', ') || 'none'}`,
      ),
    );

    const differences = node('ul', 'proposal-list');
    if (!proposal.proposed_items.length) {
      differences.append(
        node('li', '', 'No replacement item proposed; existing bookings remain untouched.'),
      );
    } else {
      proposal.proposed_items.forEach((item) => {
        const line = node('li');
        append(
          line,
          node('strong', '', `${item.title} · ${item.action_status}`),
          node(
            'span',
            '',
            `${formatTime(item.start_at)} → ${formatTime(item.end_at)} · ${item.booking_status}`,
          ),
        );
        differences.append(line);
      });
    }

    const protectedList = node('ul', 'proposal-list');
    proposal.protected_commitments.forEach((item) => {
      const line = node('li');
      append(
        line,
        node('strong', '', `${item.item_id} · ${item.action_status}`),
        node('span', '', `${item.venue} · ${formatTime(item.start_at)} · ${item.booking_status}`),
      );
      protectedList.append(line);
    });

    const message = node('p', 'proposal-message', proposal.assistant_message);
    append(
      section,
      title,
      summary,
      node('h3', '', 'Proposed itinerary differences'),
      differences,
      node('h3', '', 'Protected commitments'),
      protectedList,
      node('h3', '', 'Assistant message'),
      message,
    );
    if (proposal.unverified_information.length) {
      const unverified = node('div', 'finding unsupported');
      append(
        unverified,
        node('strong', '', 'Explicitly unverified'),
        node('p', '', proposal.unverified_information.join(' ')),
      );
      section.append(unverified);
    }
    const raw = node('details', 'raw-artifacts');
    raw.append(node('summary', '', 'Inspect structured proposal JSON'));
    raw.append(node('pre', '', json(proposal)));
    section.append(raw);
    return section;
  }

  function renderEvaluation(data) {
    const section = node('section', 'result-section');
    const evaluation = data.evaluation || {};
    const heading = node('div', 'finding-heading');
    append(
      heading,
      node('h3', '', 'Independent evaluation'),
      statusBadge(
        evaluation.passed === true
          ? 'passed'
          : evaluation.passed === false
            ? 'failed'
            : evaluation.status || 'unknown',
        evaluation.passed === true
          ? 'passed'
          : evaluation.passed === false
            ? 'failed'
            : evaluation.status,
      ),
    );
    const list = node('ul', 'finding-list');
    (evaluation.findings || []).forEach((finding) => {
      const item = node('li', `finding ${statusClass(finding.status)}`);
      const itemHeading = node('div', 'finding-heading');
      append(
        itemHeading,
        node('strong', '', finding.check_id),
        statusBadge(finding.status, finding.status),
      );
      append(item, itemHeading, node('p', '', finding.message));
      if (finding.evidence_refs && finding.evidence_refs.length) {
        item.append(node('div', 'evidence-refs', `Evidence: ${finding.evidence_refs.join(', ')}`));
      }
      list.append(item);
    });
    if (!list.children.length)
      list.append(
        node('li', 'finding unsupported', evaluation.reason || 'No evaluator findings recorded.'),
      );
    return append(section, heading, list);
  }

  function eventLabel(event) {
    if (event.kind === 'tool.call') return `Tool · ${event.tool_name || 'unknown'}`;
    if (event.kind === 'mcp.discovery') return 'MCP · approved tools discovered';
    if (event.kind === 'user.message') return 'User · change request';
    if (event.kind === 'assistant.message') return 'VAYCA · structured proposal';
    if (event.kind === 'agent.production_replanner') return 'VAYCA · existing replanner';
    if (event.kind === 'model.request') return 'Model · request';
    if (event.kind === 'model.response') return 'Model · response';
    return event.kind || 'event';
  }

  function renderTrace(data) {
    const section = node('section', 'result-section');
    const heading = node('div', 'finding-heading');
    append(
      heading,
      node('h3', '', 'Observable trace'),
      node('span', 'panel-note', `${(data.trace || []).length} events`),
    );
    const list = node('ol', 'event-list');
    (data.trace || []).forEach((event) => {
      const item = node(
        'li',
        `event ${event.kind === 'tool.call' ? 'tool-call' : ''}${event.error ? ' error' : ''}`,
      );
      const itemHeading = node('div', 'event-heading');
      append(
        itemHeading,
        node('strong', '', eventLabel(event)),
        node('span', 'panel-note', `${event.event_id} / ${event.elapsed_ms ?? 0} ms`),
      );
      item.append(itemHeading);
      if (event.error) item.append(node('p', 'is-error', event.error));
      const details = node('details');
      details.append(node('summary', '', 'Inspect event payload'));
      details.append(node('pre', '', json(event)));
      item.append(details);
      list.append(item);
    });
    return append(section, heading, list);
  }

  function renderArtifacts(data) {
    const section = node('section', 'result-section');
    const links = node('div', 'artifact-links');
    const runId = data.run.run_id;
    (data.artifact_names || []).forEach((name) => {
      const link = document.createElement('a');
      link.href = `/v1/admin/lab/replanning/artifacts/${encodeURIComponent(runId)}/${encodeURIComponent(name)}`;
      link.target = '_blank';
      link.rel = 'noreferrer';
      link.textContent = name;
      links.append(link);
    });
    const report = node('details', 'raw-artifacts');
    report.open = true;
    report.append(node('summary', '', 'Readable report.md'));
    report.append(node('pre', 'report-output', data.report || 'Report unavailable.'));
    return append(section, node('h3', '', 'Saved artifacts'), links, report);
  }

  function renderRun(data, compact = false) {
    const record = data.run;
    const checkStatus =
      record.status !== 'completed'
        ? record.status
        : record.evaluation_passed
          ? 'passed'
          : 'failed';
    const article = node('article', compact ? 'batch-case' : 'lab-card run-result');
    const metrics = node('div', 'result-metrics');
    append(
      metrics,
      metric('Harness', record.harness_completed ? 'complete' : 'incomplete'),
      metric('Checks', checkStatus),
      metric('MCP calls', record.tool_call_count),
      metric('Latency', `${record.latency_ms} ms`),
    );
    append(
      article,
      resultHeader(record, compact ? 'CASE RESULT' : 'RUN RESULT'),
      metrics,
      renderProposal(data),
      renderEvaluation(data),
      renderTrace(data),
    );
    if (!compact) article.append(renderArtifacts(data));
    return article;
  }

  function renderSingle(data) {
    $('empty-result').hidden = true;
    $('batch-result').hidden = true;
    $('single-result').hidden = false;
    $('single-result').replaceChildren(renderRun(data));
  }

  function renderBatch(data) {
    $('empty-result').hidden = true;
    $('single-result').hidden = true;
    $('batch-result').hidden = false;
    const summary = data.summary || {};
    const counts = summary.counts || {};
    const article = node('article', 'lab-card batch-result-card');
    const header = node('div', 'result-header');
    const copy = node('div');
    append(
      copy,
      node('p', 'eyebrow', 'BATCH RESULT'),
      node('h2', '', `${counts.cases || 0} generated cases`),
      node('p', 'panel-note', `seed ${data.generator?.seed ?? '-'} / ${summary.mode || 'offline'}`),
    );
    append(
      header,
      copy,
      statusBadge(
        `${counts.passed || 0} passed / ${counts.failed || 0} failed`,
        counts.failed ? 'failed' : 'passed',
      ),
    );
    const metrics = node('div', 'result-metrics');
    append(
      metrics,
      metric('Cases', counts.cases || 0),
      metric('Passed', counts.passed || 0),
      metric('Failed', counts.failed || 0),
      metric('Skipped', counts.skipped || 0),
    );
    const cases = node('div');
    (data.cases || []).forEach((item) => cases.append(renderRun(item, true)));
    const report = node('details', 'raw-artifacts batch-report');
    report.open = true;
    report.append(node('summary', '', 'Readable batch report.md'));
    report.append(node('pre', 'report-output', data.report || 'Batch report unavailable.'));
    append(article, header, metrics, cases, report);
    $('batch-result').replaceChildren(article);
  }

  async function runReference() {
    if (state.busy) return;
    try {
      setBusy(true);
      setStatus('Running the reference case: starting isolated MCP environment…');
      const mode = selectedMode();
      const result = await request('/v1/admin/lab/replanning/run', {
        method: 'POST',
        body: JSON.stringify({ case_id: 'delayed_arrival_001', ...mode }),
      });
      renderSingle(result);
      setStatus(
        `Reference run finished: ${result.run.evaluation_passed ? 'checks passed' : 'checks failed'}; inspect the evidence below.`,
      );
    } catch (error) {
      setStatus(error.message, true);
    } finally {
      setBusy(false);
    }
  }

  async function runBatch() {
    if (state.busy) return;
    try {
      const seed = Number($('batch-seed').value);
      const count = Number($('batch-count').value);
      if (!Number.isInteger(seed) || !Number.isInteger(count) || count < 1 || count > 10) {
        throw new Error('Seed must be an integer and cases must be between 1 and 10.');
      }
      setBusy(true);
      setStatus('Generating fixtures and running each case in its own isolated environment…');
      const mode = selectedMode();
      const result = await request('/v1/admin/lab/replanning/batch', {
        method: 'POST',
        body: JSON.stringify({ seed, count, ...mode }),
      });
      renderBatch(result);
      setStatus(
        `Batch finished: ${result.summary.counts.passed} passed, ${result.summary.counts.failed} failed. Related variants are one family, not independent evidence.`,
      );
    } catch (error) {
      setStatus(error.message, true);
    } finally {
      setBusy(false);
    }
  }

  async function setup() {
    const sidebar = $('lab-sidebar');
    const backdrop = $('nav-backdrop');
    const navToggle = $('nav-toggle');
    const setNavigationOpen = (open) => {
      sidebar.classList.toggle('is-open', open);
      backdrop.hidden = !open;
      navToggle.setAttribute('aria-expanded', String(open));
    };

    navToggle.addEventListener('click', () => {
      setNavigationOpen(!sidebar.classList.contains('is-open'));
    });
    backdrop.addEventListener('click', () => setNavigationOpen(false));

    $('execution-mode').addEventListener('change', () => {
      $('real-model-fields').hidden = $('execution-mode').value !== 'real';
    });
    $('run-reference').addEventListener('click', runReference);
    $('run-batch').addEventListener('click', runBatch);
    try {
      await loadAccountSession();
      renderScenarios(await request('/v1/admin/lab/replanning/scenarios?seed=7&count=3'));
    } catch (error) {
      setStatus(error.message, true);
    }
  }

  setup();
})();
