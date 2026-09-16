(() => {
  'use strict';

  const API = '/v1/admin/lab';
  const SESSION_KEY = 'vayca.agentLab.sessionId';
  const PLANNING_DRAFT_KEY = 'vayca.lab.planningDraft';
  const VIEW_LABELS = {
    overview: 'Overview',
    playground: 'Playground',
    scenarios: 'Scenarios',
    runs: 'Runs',
    tools: 'Tool bench',
    settings: 'Settings',
  };
  const state = {
    sessionId: localStorage.getItem(SESSION_KEY),
    session: null,
    catalog: null,
    history: { evaluations: [], candidates: [], next_offset: null, has_more: false },
    historyOffset: 0,
    details: new Map(),
    selectedEvaluationId: null,
    selectedScenarioIds: new Set(),
    debugTab: 'result',
    activeView: 'overview',
    locationEvaluation: null,
    busy: false,
    historyBusy: false,
    suitesBusy: true,
    mode: 'mock',
    csrfToken: null,
    accountMode: false,
    accountMember: null,
  };

  const $ = (id) => document.getElementById(id);
  const all = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  function escapeHTML(value) {
    return String(value ?? '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;')
      .replaceAll("'", '&#039;');
  }

  function safeJSON(value) {
    try {
      return JSON.stringify(value ?? {}, null, 2);
    } catch (_error) {
      return '{}';
    }
  }

  function first(...values) {
    return values.find((value) => value !== undefined && value !== null && value !== '');
  }

  function displayValue(value, fallback = 'Not recorded') {
    if (value === undefined || value === null || value === '') return fallback;
    return typeof value === 'string' ? value : safeJSON(value);
  }

  function isAccountMode() {
    return state.accountMode === true;
  }

  function syncAccountControls() {
    const hosted = isAccountMode();
    const send = $('send');
    const note = $('send-note');
    if (send) send.textContent = hosted ? 'Review run setup' : 'Send message';
    if (note) {
      note.textContent = hosted
        ? 'Hosted planning runs open in Run Center with confirmation and history.'
        : 'Messages are recorded in this session.';
    }
    all('[data-account-nav]').forEach((node) => {
      node.hidden =
        !hosted || (node.id === 'nav-team-account' && state.accountMember?.role !== 'owner');
    });
    const mode = $('mode');
    if (mode) {
      mode.title =
        hosted && mode.value === 'live'
          ? 'Live planning runs are configured in Run Center.'
          : mode.title;
    }
  }

  function shortId(value) {
    const text = String(value || '');
    return text ? text.slice(0, 8) : '—';
  }

  function formatTime(value) {
    if (!value) return 'Time unavailable';
    const date = new Date(value);
    return Number.isNaN(date.getTime())
      ? 'Time unavailable'
      : new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(
          date,
        );
  }

  function formatDuration(value) {
    return value === null || value === undefined || value === ''
      ? 'Unknown'
      : String(Math.round(Number(value))) + ' ms';
  }

  function formatCost(value, status) {
    if (status === 'unknown' || status === 'unavailable' || value === null || value === undefined) {
      return 'Unknown';
    }
    const number = Number(value);
    return Number.isFinite(number) ? '$' + number.toFixed(4) : 'Unknown';
  }

  function statusLabel(value) {
    return String(value || 'unknown').replaceAll('_', ' ');
  }

  function badge(value, kind = value) {
    const normalized = String(kind || 'unknown')
      .toLowerCase()
      .replaceAll(' ', '-');
    return (
      '<span class="lab-badge lab-badge-' +
      escapeHTML(normalized) +
      '">' +
      escapeHTML(statusLabel(value)) +
      '</span>'
    );
  }

  function setStatus(message, error = false) {
    const node = $('status');
    node.textContent = message || '';
    node.className = 'lab-status' + (error ? ' is-error' : '');
  }

  function request(path, options = {}) {
    const method = options.method || 'GET';
    const headers = {
      Accept: 'application/json',
      'Content-Type': 'application/json',
      ...(method !== 'GET' && method !== 'HEAD' && state.csrfToken
        ? { 'X-CSRF-Token': state.csrfToken }
        : {}),
      ...(options.headers || {}),
    };
    return fetch(path, {
      credentials: 'same-origin',
      ...options,
      headers,
    }).then(async (response) => {
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) {
        const detail =
          payload.detail || payload.message || 'Request failed (' + response.status + ')';
        const error = new Error(String(detail));
        error.status = response.status;
        throw error;
      }
      return payload;
    });
  }

  async function loadAccountSession() {
    state.accountMode = false;
    state.accountMember = null;
    syncAccountControls();
    try {
      const auth = await request(API + '/auth/me');
      state.csrfToken = auth.csrf_token || null;
      state.accountMode = true;
      state.accountMember = auth.member || null;
      syncAccountControls();
    } catch (error) {
      if (error.status !== 404) throw error;
      syncAccountControls();
    }
  }

  function saveSessionId(value) {
    state.sessionId = value || null;
    if (state.sessionId) localStorage.setItem(SESSION_KEY, state.sessionId);
    else localStorage.removeItem(SESSION_KEY);
  }

  function apiSession(path = '') {
    return API + '/sessions/' + encodeURIComponent(state.sessionId) + path;
  }

  function currentSuite() {
    const id = $('suite-id').value || $('scenario-suite').value || 'traveler-protected';
    return (
      (state.catalog?.suites || []).find((suite) => suite.suite_id === id) ||
      state.catalog?.suites?.[0]
    );
  }

  function recordHistoryResult(caseId) {
    return state.history.evaluations.find((item) => item.case_id === caseId);
  }

  function currentEvaluation() {
    return state.selectedEvaluationId
      ? state.details.get(state.selectedEvaluationId) || null
      : null;
  }

  function errorText(error) {
    return error instanceof Error ? error.message : String(error);
  }

  function setBusy(busy, message = '') {
    state.busy = busy;
    $('send').disabled = busy || (!isAccountMode() && !state.sessionId);
    $('new-session').disabled = busy;
    $('reset-session').disabled = busy || !state.sessionId;
    $('quick-run-evaluation').disabled = busy || state.suitesBusy;
    $('run-selected-scenarios').disabled = busy || state.suitesBusy;
    $('runs-run-suite').disabled = busy || state.suitesBusy;
    $('run-evaluation').disabled = busy || state.suitesBusy;
    if (message) setStatus(message);
  }

  function showView(view, subview = '') {
    state.activeView = view;
    all('[data-view-panel]').forEach((panel) => {
      panel.hidden = panel.dataset.viewPanel !== view;
    });
    $('run-debugger').hidden = view !== 'debugger';
    all('[data-view]').forEach((link) => {
      const selected =
        link.dataset.view === view && (!link.dataset.subview || link.dataset.subview === subview);
      if (selected) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
    $('breadcrumb').innerHTML =
      'Agent Lab <span>/</span> ' + escapeHTML(VIEW_LABELS[view] || 'Run debugger');
    $('lab-sidebar').classList.remove('is-open');
    $('nav-backdrop').hidden = true;
    $('nav-toggle').setAttribute('aria-expanded', 'false');
    if (view !== 'debugger') window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function parseLocation() {
    const raw = window.location.hash.replace(/^#/, '');
    const parts = raw.split('?');
    const target = parts[0];
    const params = new URLSearchParams(parts[1] || '');
    const map = {
      'panel-overview': 'overview',
      'panel-playground': 'playground',
      'panel-scenarios': 'scenarios',
      'panel-evaluations': 'runs',
      'panel-tools': 'tools',
      'panel-settings': 'settings',
    };
    return {
      view: map[target] || 'overview',
      subview: params.get('view') || '',
      evaluationId: params.get('evaluation') || '',
    };
  }

  function navigate(view, params = {}) {
    const target =
      view === 'runs' ? 'panel-evaluations' : 'panel-' + (VIEW_LABELS[view] ? view : 'overview');
    const query = new URLSearchParams(params).toString();
    window.location.hash = target + (query ? '?' + query : '');
  }

  function applyLocation() {
    const location = parseLocation();
    state.locationEvaluation = location.evaluationId || null;
    showView(location.view, location.subview);
    if (location.evaluationId) openEvaluation(location.evaluationId, false);
    if (location.subview === 'compare') {
      const details = $('run-config');
      if (details) details.open = true;
      const compare = all('.lab-nested-disclosure').find((item) =>
        item.textContent.includes('Version comparison'),
      );
      if (compare) compare.open = true;
    }
  }

  function setupNavigation() {
    window.addEventListener('hashchange', applyLocation);
    all('[data-view]').forEach((link) => {
      link.addEventListener('click', () => {
        const params = link.dataset.subview ? { view: link.dataset.subview } : {};
        navigate(link.dataset.view, params);
      });
    });
    $('open-playground').addEventListener('click', () => navigate('playground'));
    $('overview-gate-action').addEventListener('click', () => navigate('runs'));
    $('recent-open-runs').addEventListener('click', () => navigate('runs'));
    $('debug-back').addEventListener('click', () => navigate('runs'));
    $('nav-toggle').addEventListener('click', () => {
      const open = !$('lab-sidebar').classList.contains('is-open');
      $('lab-sidebar').classList.toggle('is-open', open);
      $('nav-backdrop').hidden = !open;
      $('nav-toggle').setAttribute('aria-expanded', String(open));
    });
    $('nav-backdrop').addEventListener('click', () => {
      $('lab-sidebar').classList.remove('is-open');
      $('nav-backdrop').hidden = true;
      $('nav-toggle').setAttribute('aria-expanded', 'false');
    });
  }

  function renderOption(select, value, label, selected = false) {
    const option = document.createElement('option');
    option.value = value;
    option.textContent = label;
    option.selected = selected;
    select.append(option);
  }

  function renderCatalog() {
    const suites = state.catalog?.suites || [];
    const previous = $('suite-id').value || 'traveler-protected';
    ['suite-id', 'scenario-suite', 'overview-suite'].forEach((id) => {
      const select = $(id);
      const oldValue = select.value;
      select.replaceChildren();
      suites.forEach((suite) =>
        renderOption(
          select,
          suite.suite_id,
          suite.title,
          (oldValue || previous) === suite.suite_id,
        ),
      );
      if (suites.length && !select.value) select.value = suites[0].suite_id;
    });
    const versions = state.catalog?.versions || {};
    const candidate = $('overview-version');
    candidate.replaceChildren();
    const commit = versions.commit || '';
    renderOption(
      candidate,
      commit,
      commit ? 'Workspace ' + shortId(commit) : 'Workspace version unavailable',
      true,
    );
    if (versions.policy)
      renderOption(candidate, versions.policy, 'Policy ' + shortId(versions.policy));
    $('overview-snapshot-note').textContent = state.catalog
      ? 'Catalog loaded from the repository-backed lab API.'
      : 'Catalog unavailable.';
    $('nav-scenarios-count').textContent = String(
      suites.reduce((sum, suite) => sum + (suite.case_count || 0), 0) || '—',
    );
    $('suite-health').textContent = suiteHealthText();
    renderCaseSelection();
    renderScenarios();
  }

  function suiteHealthText() {
    if (!state.catalog) return 'Suite availability is unknown until the catalog responds.';
    const judge = state.catalog.judge || {};
    const health = judge.health;
    const healthText = health?.status
      ? ' Local judge: ' + health.status + '.'
      : ' Local judge health was not reported.';
    const cloud = state.catalog.cloud_enabled
      ? ' Cloud evaluation is enabled by server configuration.'
      : ' Cloud evaluation is disabled.';
    return (
      'Protected suites: ' +
      (state.catalog.suites?.length || 0) +
      '.' +
      healthText +
      cloud +
      ' Credentials remain server-side.'
    );
  }

  async function loadSuites() {
    state.suitesBusy = true;
    try {
      state.catalog = await request(API + '/suites');
      renderCatalog();
    } catch (error) {
      state.catalog = null;
      $('suite-health').textContent = 'Suite catalog unavailable: ' + errorText(error);
      $('overview-snapshot-note').textContent = 'No catalog response; values are not fabricated.';
      setStatus('Catalog unavailable: ' + errorText(error), true);
    } finally {
      state.suitesBusy = false;
      setBusy(state.busy);
    }
  }

  function renderCaseSelection() {
    const suite = currentSuite();
    const selection = $('case-selection');
    selection.replaceChildren();
    (suite?.cases || []).forEach((item) =>
      renderOption(selection, item.case_id, item.title + ' · ' + item.case_id),
    );
    if (suite?.cases?.length) {
      Array.from(selection.options).forEach((option) => {
        option.selected = true;
      });
    }
    $('evaluation-budget').textContent = budgetText();
  }

  function budgetText() {
    const budget = state.session?.daily_model_budget || state.catalog?.cloud_budget;
    if (!budget) return 'Evaluation budget is unknown until a session is loaded.';
    const used = budget.used_usd ?? budget.used;
    const limit = budget.limit_usd ?? budget.limit;
    const remaining = budget.remaining_usd ?? budget.remaining;
    return (
      'Live-model budget: ' +
      formatCost(used) +
      ' used / ' +
      formatCost(limit) +
      ' limit / ' +
      formatCost(remaining) +
      ' remaining. Missing cost stays unknown.'
    );
  }

  function factsForSession(view) {
    const finalState = view?.final_state || {};
    return [
      ['Mode', view?.mode || 'unknown'],
      [
        'Trip',
        finalState.trip_created
          ? (finalState.destination || 'created') +
            ' · ' +
            (finalState.starts_on || 'dates unavailable')
          : 'Not created',
      ],
      [
        'Pending flow',
        finalState.pending_flow?.question || finalState.pending_question || 'None recorded',
      ],
      ['Active trip', finalState.active_trip_id || 'None'],
    ];
  }

  function renderContext(view) {
    const finalState = view?.final_state || {};
    $('playground-context-detail').innerHTML =
      '<strong>' +
      escapeHTML(finalState.destination || 'No destination yet') +
      '</strong><span>' +
      escapeHTML(
        finalState.starts_on && finalState.ends_on
          ? finalState.starts_on + ' → ' + finalState.ends_on
          : 'Dates not known',
      ) +
      '</span>';
    const facts = factsForSession(view);
    $('playground-facts').replaceChildren();
    facts.forEach(([label, value]) => {
      const item = document.createElement('li');
      item.innerHTML =
        '<span>' + escapeHTML(label) + '</span><strong>' + escapeHTML(value) + '</strong>';
      $('playground-facts').append(item);
    });
    $('context-fact-count').textContent = String(facts.length);
    $('playground-source').textContent = view?.synthetic
      ? 'Synthetic session ' + shortId(view.session_id) + ' · owner-scoped API response'
      : 'Source status unavailable.';
    $('playground-mode-note').textContent = view
      ? (view.mode || 'unknown') +
        ' mode · ' +
        (view.synthetic ? 'synthetic fixture/runtime' : 'source status unavailable') +
        ' · session ' +
        shortId(view.session_id)
      : 'No session loaded.';
    $('workspace-mode').textContent = view?.synthetic
      ? 'Synthetic workspace'
      : 'Workspace status unknown';
    $('environment-badge').textContent = view?.synthetic ? 'Synthetic only' : 'Unknown';
  }

  function renderTranscript(view) {
    const transcript = $('transcript');
    transcript.replaceChildren();
    const messages = view?.transcript || [];
    if (!messages.length) {
      transcript.innerHTML =
        '<p class="lab-empty">No conversation yet. Send a message to create an observable run.</p>';
    } else {
      messages.forEach((item) => {
        const article = document.createElement('article');
        article.className =
          'lab-message lab-message-' + (item.role === 'user' ? 'user' : 'assistant');
        article.innerHTML =
          '<div class="lab-message-meta"><span>' +
          escapeHTML(item.role === 'user' ? 'Traveler' : 'VAYCA') +
          '</span><time>' +
          escapeHTML(formatTime(item.at)) +
          '</time></div><p>' +
          escapeHTML(item.text) +
          '</p>' +
          (item.delivery_status
            ? '<small>' + escapeHTML(statusLabel(item.delivery_status)) + '</small>'
            : '');
        transcript.append(article);
      });
      transcript.scrollTop = transcript.scrollHeight;
    }
    $('transcript-count').textContent = String(messages.length);
  }

  function renderCompactList(id, items, emptyText, renderItem) {
    const node = $(id);
    node.replaceChildren();
    if (!items.length) {
      node.innerHTML = '<p class="lab-empty">' + escapeHTML(emptyText) + '</p>';
      return;
    }
    items.forEach((item) => node.append(renderItem(item)));
  }

  function textField(...values) {
    const value = first(...values);
    return typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean'
      ? String(value)
      : '';
  }

  function observedPlanItem(item, itinerary, index) {
    const raw = item && typeof item === 'object' ? item : { value: item };
    const option =
      Number.isInteger(raw.option_index) && Array.isArray(itinerary.options)
        ? itinerary.options[raw.option_index]
        : null;
    const source = option && typeof option === 'object' ? { ...option, ...raw } : raw;
    const label = textField(
      source.title,
      source.name,
      source.venue,
      source.place_name,
      source.meal,
      source.kind,
      source.option_index === undefined ? '' : 'Option ' + source.option_index,
      'Observed item ' + (index + 1),
    );
    const start = textField(source.starts_local, source.start_at, source.starts_at);
    const end = textField(source.ends_local, source.end_at, source.ends_at);
    const timing = start && end ? start + ' – ' + end : start || end;
    const meta = [
      timing,
      textField(source.location, source.address),
      source.travel_minutes === null || source.travel_minutes === undefined
        ? ''
        : source.travel_minutes + ' min travel',
      source.travel_verified === false ? 'Travel unverified' : '',
    ].filter(Boolean);
    return (
      '<li class="lab-plan-item"><strong>' +
      escapeHTML(label) +
      '</strong><span>' +
      escapeHTML(meta.join(' · ') || 'No additional timing or location recorded.') +
      '</span></li>'
    );
  }

  function observedItineraryMarkup(itinerary) {
    if (!itinerary || typeof itinerary !== 'object') {
      return '<p class="lab-empty">No observed itinerary draft was returned.</p>';
    }
    const days = Array.isArray(itinerary.days) ? itinerary.days : [];
    const summary = [
      textField(itinerary.route_mode),
      itinerary.planned_count === null || itinerary.planned_count === undefined
        ? ''
        : 'Observed items: ' + itinerary.planned_count,
      days.length ? 'Observed days: ' + days.length : '',
    ].filter(Boolean);
    const dayMarkup = days
      .map((day, index) => {
        const value = day && typeof day === 'object' ? day : {};
        const schedule = Array.isArray(value.schedule) ? value.schedule : [];
        const heading = textField(value.date, value.destination, 'Day ' + (index + 1));
        const subheading = [textField(value.destination), textField(value.timezone)]
          .filter(Boolean)
          .filter((value, position, values) => values.indexOf(value) === position)
          .join(' · ');
        const warnings = Array.isArray(value.warnings)
          ? value.warnings.filter((warning) => typeof warning === 'string')
          : [];
        const transfer = value.open_transfer?.note;
        if (typeof transfer === 'string' && transfer) warnings.push(transfer);
        return (
          '<article class="lab-plan-day"><div class="lab-plan-day-heading"><div><strong>' +
          escapeHTML(heading) +
          '</strong><span>' +
          escapeHTML(subheading || 'Observed day metadata') +
          '</span></div><span class="lab-count">' +
          schedule.length +
          ' item' +
          (schedule.length === 1 ? '' : 's') +
          '</span></div>' +
          (schedule.length
            ? '<ol class="lab-plan-items">' +
              schedule
                .map((item, itemIndex) => observedPlanItem(item, itinerary, itemIndex))
                .join('') +
              '</ol>'
            : '<p class="lab-plan-empty">No schedule items were recorded for this day.</p>') +
          (warnings.length
            ? '<ul class="lab-plan-notes">' +
              warnings.map((warning) => '<li>' + escapeHTML(warning) + '</li>').join('') +
              '</ul>'
            : '') +
          '</article>'
        );
      })
      .join('');
    return (
      '<div class="lab-plan-observed">' +
      (summary.length
        ? '<p class="lab-plan-summary">' + escapeHTML(summary.join(' · ')) + '</p>'
        : '') +
      (dayMarkup ||
        '<p class="lab-plan-empty">The itinerary object contains no observed days.</p>') +
      '<details class="lab-disclosure lab-plan-json"><summary>Raw observed itinerary JSON</summary><pre class="lab-code-block">' +
      escapeHTML(safeJSON(itinerary)) +
      '</pre></details></div>'
    );
  }

  function renderPlan(view) {
    const finalState = view?.final_state || {};
    const itinerary = finalState.itinerary;
    $('plan-status').className =
      'lab-badge ' + (itinerary ? 'lab-badge-passed' : 'lab-badge-neutral');
    $('plan-status').textContent = itinerary ? 'Observed draft' : 'No draft';
    $('plan-content').innerHTML = itinerary
      ? observedItineraryMarkup(itinerary)
      : '<p class="lab-empty">No itinerary draft was returned by the runtime.</p>';
    const approvals = view?.approvals || [];
    $('approvals-count').textContent = String(approvals.length);
    renderCompactList('approvals', approvals, 'No approval records.', (item) => {
      const row = document.createElement('div');
      row.className = 'lab-compact-row';
      row.innerHTML =
        '<div><strong>' +
        escapeHTML(item.title || item.action_type || 'Approval') +
        '</strong><span>' +
        escapeHTML(item.description || 'Description unavailable') +
        '</span></div>' +
        badge(item.status);
      return row;
    });
    const failures = [
      ...(view?.jobs || [])
        .filter((item) => item.status === 'failed' || item.error_code)
        .map((item) => ({
          type: 'infrastructure',
          label: item.error_code || item.stage || 'Worker failure',
          status: item.status,
        })),
      ...(view?.runs || [])
        .filter((item) => item.status === 'failed')
        .map((item) => ({
          type: 'runtime',
          label: item.task_type || 'Agent run',
          status: item.status,
        })),
    ];
    $('failures-count').textContent = String(failures.length);
    renderCompactList(
      'failures',
      failures,
      'No recorded tool or infrastructure failures.',
      (item) => {
        const row = document.createElement('div');
        row.className = 'lab-compact-row lab-failure-row';
        row.innerHTML =
          '<div><strong>' +
          escapeHTML(item.label) +
          '</strong><span>' +
          escapeHTML(item.type) +
          ' failure</span></div>' +
          badge(item.status, 'failed');
        return row;
      },
    );
    const runs = view?.runs || [];
    $('runs-count').textContent = String(runs.length);
    renderCompactList('runs', runs, 'No runtime steps yet.', (item) => {
      const row = document.createElement('div');
      row.className = 'lab-compact-row';
      const cost = formatCost(item.estimated_cost, item.cost_status);
      row.innerHTML =
        '<div><strong>' +
        escapeHTML(item.task_type || 'Agent run') +
        '</strong><span>' +
        escapeHTML(shortId(item.run_id)) +
        ' · ' +
        escapeHTML(formatDuration(item.latency_ms)) +
        ' · cost ' +
        escapeHTML(cost) +
        '</span></div>' +
        badge(item.status);
      return row;
    });
    $('state').textContent = safeJSON(finalState);
    syncAccountControls();
  }

  function renderSession(view) {
    state.session = view;
    state.mode = view?.mode || 'mock';
    if (['mock', 'live'].includes(state.mode)) $('mode').value = state.mode;
    renderContext(view);
    renderTranscript(view);
    renderPlan(view);
    $('send').disabled = state.busy || (!isAccountMode() && !state.sessionId);
    $('reset-session').disabled = state.busy || !state.sessionId;
    $('mode').title = view?.live_available
      ? 'Live mode is available'
      : 'Live mode may be unavailable';
    $('send-note').textContent =
      view?.mode === 'live'
        ? 'Live mode is gated by configured providers and budget.'
        : 'Messages are recorded in this synthetic session.';
    syncAccountControls();
  }

  function renderHistory() {
    const search = $('history-search').value.trim().toLowerCase();
    const filter = $('history-filter').value;
    const entries = state.history.evaluations.filter((item) => {
      const matchesSearch =
        !search ||
        [item.case_id, item.suite_id, item.status, item.evaluation_id]
          .join(' ')
          .toLowerCase()
          .includes(search);
      const matchesFilter =
        filter === 'all' ||
        (filter === 'failed' && item.hard_passed === false) ||
        (filter === 'passed' && item.hard_passed === true) ||
        (filter === 'unknown' && !['passed', 'failed'].includes(item.status));
      return matchesSearch && matchesFilter;
    });
    const list = $('history');
    list.replaceChildren();
    if (!entries.length) {
      list.innerHTML = '<p class="lab-empty">No reviewable evaluation rows match this filter.</p>';
    } else {
      entries.forEach((item) => list.append(historyRow(item)));
    }
    $('history-status').textContent = state.historyBusy
      ? 'Loading history…'
      : String(entries.length) +
        ' visible of ' +
        state.history.evaluations.length +
        ' loaded · case rows are owner-scoped';
    $('history-load-more').hidden = !state.history.has_more;
    renderRunMetrics();
    renderOverview();
    renderScenarios();
  }

  function historyRow(item) {
    const row = document.createElement('article');
    row.className = 'lab-history-item';
    row.tabIndex = 0;
    row.dataset.evaluationId = item.evaluation_id;
    const result =
      item.hard_passed === true
        ? 'passed'
        : item.hard_passed === false
          ? 'failed'
          : item.status || 'unknown';
    row.innerHTML =
      '<div class="lab-history-main"><div class="lab-history-title"><strong>' +
      escapeHTML(item.case_id) +
      '</strong>' +
      badge(result, result) +
      '</div><span>' +
      escapeHTML(item.suite_id) +
      ' · ' +
      escapeHTML(formatTime(item.created_at)) +
      '</span></div><div class="lab-history-values"><span>Hard checks <strong>' +
      (item.hard_passed === null || item.hard_passed === undefined
        ? 'Unknown'
        : item.hard_passed
          ? 'Pass'
          : 'Fail') +
      '</strong></span><span>Preference <strong>' +
      (item.quality_score ?? 'Not judged') +
      '</strong></span><span>Latency <strong>' +
      escapeHTML(formatDuration(item.latency_ms)) +
      '</strong></span><span>Cost <strong>' +
      escapeHTML(formatCost(item.estimated_cost, item.cost_status)) +
      '</strong></span></div><button class="lab-text-button" type="button">Inspect →</button>';
    const open = () => openEvaluation(item.evaluation_id);
    row.addEventListener('click', (event) => {
      if (event.target.closest('button') || event.target === row) open();
    });
    row.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        open();
      }
    });
    row.querySelector('button').addEventListener('click', open);
    return row;
  }

  function renderRunMetrics() {
    const entries = state.history.evaluations;
    const passed = entries.filter((item) => item.hard_passed === true).length;
    const failed = entries.filter((item) => item.hard_passed === false).length;
    const unknown = entries.length - passed - failed;
    $('run-metrics').innerHTML = [
      ['Case evaluations', entries.length || '—', 'Persisted rows'],
      [
        'Hard passed',
        entries.length ? passed + '/' + entries.length : '—',
        entries.length ? failed + ' failed · ' + unknown + ' unknown' : 'No rows yet',
      ],
      [
        'Judge values',
        entries.filter((item) => item.quality_score !== null && item.quality_score !== undefined)
          .length || '—',
        'Only actual judge output',
      ],
      [
        'Latest evidence',
        entries[0] ? formatTime(entries[0].created_at) : '—',
        entries[0] ? entries[0].case_id : 'No run loaded',
      ],
    ]
      .map(
        ([label, value, note]) =>
          '<article class="lab-run-metric"><span>' +
          escapeHTML(label) +
          '</span><strong>' +
          escapeHTML(value) +
          '</strong><small>' +
          escapeHTML(note) +
          '</small></article>',
      )
      .join('');
  }

  function renderOverview() {
    const entries = state.history.evaluations;
    const passed = entries.filter((item) => item.hard_passed === true).length;
    const failed = entries.filter((item) => item.hard_passed === false).length;
    const judged = entries.filter(
      (item) => item.quality_score !== null && item.quality_score !== undefined,
    );
    const withLatency = entries.filter((item) => Number.isFinite(Number(item.latency_ms)));
    const latency = withLatency.length
      ? withLatency.reduce((sum, item) => sum + Number(item.latency_ms), 0) / withLatency.length
      : null;
    $('overview-hard-value').textContent = entries.length ? passed + '/' + entries.length : '—';
    $('overview-hard-note').textContent = entries.length
      ? failed + ' failed · ' + (entries.length - passed - failed) + ' unknown'
      : 'No run selected';
    $('overview-pass-value').textContent = judged.length
      ? judged.length + '/' + entries.length
      : '—';
    $('overview-pass-note').textContent = judged.length
      ? 'Actual judge values only'
      : 'Not evaluated';
    $('overview-tool-value').textContent = state.session
      ? String(
          (state.session.jobs || []).filter((item) => item.status === 'failed' || item.error_code)
            .length,
        )
      : '—';
    $('overview-tool-note').textContent = state.session
      ? 'Session tool / worker failures'
      : 'No session loaded';
    $('overview-latency-value').textContent = latency === null ? '—' : Math.round(latency) + ' ms';
    $('overview-latency-note').textContent = withLatency.length
      ? withLatency.length + ' reported values'
      : 'Missing values stay unknown';
    const latest = entries[0];
    const gateMark = $('overview-gate-mark');
    gateMark.className =
      'lab-gate-mark ' +
      (latest
        ? latest.hard_passed
          ? 'is-pass'
          : latest.hard_passed === false
            ? 'is-fail'
            : 'is-unknown'
        : 'is-unknown');
    gateMark.textContent = latest
      ? latest.hard_passed
        ? '✓'
        : latest.hard_passed === false
          ? '!'
          : '?'
      : '?';
    $('overview-gate-title').textContent = latest
      ? statusLabel(latest.status) + ' · ' + latest.case_id
      : 'No evaluation loaded';
    $('overview-gate-copy').textContent = latest
      ? (latest.hard_passed === true
          ? 'Hard checks passed.'
          : latest.hard_passed === false
            ? 'A hard check failed.'
            : 'The result is not verified.') + ' Open the run to inspect its evidence.'
      : 'Run a protected suite to populate this workspace with actual results.';
    const attention = entries.filter((item) => item.hard_passed === false);
    $('attention-count').textContent = String(attention.length);
    $('attention-table-body').replaceChildren();
    attention.slice(0, 5).forEach((item) => {
      const row = document.createElement('tr');
      row.innerHTML =
        '<td><button class="lab-table-link" type="button">' +
        escapeHTML(item.case_id) +
        '</button></td><td>' +
        badge('Hard check failed', 'failed') +
        '</td><td>' +
        escapeHTML(shortId(item.evaluation_id)) +
        '</td>';
      row
        .querySelector('button')
        .addEventListener('click', () => openEvaluation(item.evaluation_id));
      $('attention-table-body').append(row);
    });
    $('attention-empty').hidden = attention.length > 0;
    const categories = [
      [
        'Hard checks',
        entries.length ? passed + '/' + entries.length : '—',
        passed === entries.length && entries.length ? 'pass' : failed ? 'fail' : 'unknown',
      ],
      [
        'Preference',
        judged.length ? judged.length + '/' + entries.length : '—',
        judged.length ? 'observed' : 'unknown',
      ],
      [
        'Tool / infra',
        state.session
          ? String(
              (state.session.jobs || []).filter(
                (item) => item.status === 'failed' || item.error_code,
              ).length,
            )
          : '—',
        state.session ? 'observed' : 'unknown',
      ],
      [
        'Human review',
        state.history.candidates.length ? String(state.history.candidates.length) : '—',
        state.history.candidates.length ? 'observed' : 'unknown',
      ],
    ];
    $('category-results').innerHTML = categories
      .map(
        ([label, value, kind]) =>
          '<div class="lab-category-row"><span>' +
          escapeHTML(label) +
          '</span><strong>' +
          escapeHTML(value) +
          '</strong>' +
          badge(kind, kind) +
          '</div>',
      )
      .join('');
    const recent = $('recent-work');
    recent.replaceChildren();
    if (!entries.length)
      recent.innerHTML =
        '<p class="lab-empty">No recent evidence. Start with the protected suite.</p>';
    entries.slice(0, 4).forEach((item) => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'lab-recent-row';
      row.innerHTML =
        '<span><strong>' +
        escapeHTML(item.case_id) +
        '</strong><small>' +
        escapeHTML(formatTime(item.created_at)) +
        '</small></span><span>' +
        badge(item.status) +
        ' <span class="lab-arrow">→</span></span>';
      row.addEventListener('click', () => openEvaluation(item.evaluation_id));
      recent.append(row);
    });
    $('nav-runs-count').textContent = entries.length ? String(entries.length) : '—';
  }

  function scenarioChecks(scenario) {
    if (Array.isArray(scenario?.checks) && scenario.checks.length) return scenario.checks;
    const labels = [];
    if (scenario?.expected && typeof scenario.expected === 'object') {
      Object.keys(scenario.expected).forEach((key) => labels.push(key));
    }
    (scenario?.turns || []).forEach((turn, index) => {
      if (!turn?.expect || typeof turn.expect !== 'object') return;
      Object.keys(turn.expect).forEach((key) => labels.push('Turn ' + (index + 1) + ' · ' + key));
    });
    return [...new Set(labels)];
  }

  function scenarioDetailMarkup(scenario, suite, result) {
    const turns = Array.isArray(scenario?.turns) ? scenario.turns : [];
    const checks = scenarioChecks(scenario);
    const limitations = Array.isArray(scenario?.limitations)
      ? scenario.limitations
      : scenario?.limitations
        ? [scenario.limitations]
        : [];
    const initialState = scenario?.initial_state;
    const expected = scenario?.expected;
    return (
      '<p class="lab-scenario-context">' +
      escapeHTML(suite?.title || 'Scenario catalog') +
      ' · ' +
      escapeHTML(scenario?.case_id || 'case unavailable') +
      '</p><div class="lab-scenario-facts"><div><span class="lab-eyebrow">Family</span><strong>' +
      escapeHTML(scenario?.family_id || 'Not recorded') +
      '</strong></div><div><span class="lab-eyebrow">Source</span><strong>' +
      escapeHTML(scenario?.source || 'Not recorded') +
      '</strong></div><div><span class="lab-eyebrow">Last result</span><strong>' +
      escapeHTML(result ? statusLabel(result.status) : 'Not run') +
      '</strong></div></div><section class="lab-scenario-section"><div class="lab-card-heading"><div><p class="lab-eyebrow">Scripted traveler turns</p><h3>What the case sends</h3></div><span class="lab-count">' +
      turns.length +
      '</span></div>' +
      (turns.length
        ? '<ol class="lab-scenario-turns">' +
          turns
            .map((turn, index) => {
              const expectations =
                turn?.expect && typeof turn.expect === 'object' ? turn.expect : {};
              return (
                '<li class="lab-scenario-turn"><span class="lab-scenario-turn-number">' +
                (index + 1) +
                '</span><div><strong>' +
                escapeHTML(displayValue(turn?.text, 'Text not recorded')) +
                '</strong><small>Turn expectations · ' +
                escapeHTML(Object.keys(expectations).join(', ') || 'Not recorded') +
                '</small></div></li>'
              );
            })
            .join('') +
          '</ol>'
        : '<p class="lab-empty">No scripted traveler turns were returned.</p>') +
      '</section><section class="lab-scenario-section"><div class="lab-card-heading"><div><p class="lab-eyebrow">Checks covered</p><h3>Existing evaluator expectations</h3></div><span class="lab-count">' +
      checks.length +
      '</span></div>' +
      (checks.length
        ? '<ul class="lab-scenario-checks">' +
          checks.map((check) => '<li>' + escapeHTML(displayValue(check)) + '</li>').join('') +
          '</ul>'
        : '<p class="lab-empty">No check metadata was returned by the catalog.</p>') +
      '</section><section class="lab-scenario-section"><div class="lab-card-heading"><div><p class="lab-eyebrow">Fixture context</p><h3>Initial state</h3></div></div>' +
      (initialState
        ? '<pre class="lab-code-block">' + escapeHTML(safeJSON(initialState)) + '</pre>'
        : '<p class="lab-empty">No initial state fixture was recorded.</p>') +
      '</section><section class="lab-scenario-section"><div class="lab-card-heading"><div><p class="lab-eyebrow">Operator-only fixture</p><h3>Expected grade</h3></div></div><p class="lab-source-note lab-scenario-note">This expected payload describes the fixture and evaluator contract. It is not agent output or new coverage.</p>' +
      (expected
        ? '<details class="lab-disclosure"><summary>Show expected fixture JSON</summary><pre class="lab-code-block">' +
          escapeHTML(safeJSON(expected)) +
          '</pre></details>'
        : '<p class="lab-empty">Expected grade was not returned by the catalog.</p>') +
      '</section><section class="lab-scenario-section"><div class="lab-card-heading"><div><p class="lab-eyebrow">Limitations</p><h3>Known boundaries</h3></div></div>' +
      (limitations.length
        ? '<ul class="lab-scenario-checks">' +
          limitations.map((item) => '<li>' + escapeHTML(displayValue(item)) + '</li>').join('') +
          '</ul>'
        : '<p class="lab-empty">No limitation metadata was returned by the catalog.</p>') +
      '</section>' +
      (result
        ? '<button class="lab-button lab-button-secondary" type="button" data-open-evaluation="' +
          escapeHTML(result.evaluation_id) +
          '">Open latest evidence</button>'
        : '')
    );
  }

  function openScenarioDetail(scenario, suite, result, returnFocus = null) {
    $('scenario-dialog-title').textContent =
      scenario?.title || scenario?.case_id || 'Scenario detail';
    const body = $('scenario-dialog-body');
    body.innerHTML = scenarioDetailMarkup(scenario, suite, result);
    const evidence = body.querySelector('[data-open-evaluation]');
    if (evidence) {
      evidence.addEventListener('click', () => {
        closeDialog('scenario-dialog');
        openEvaluation(evidence.dataset.openEvaluation);
      });
    }
    openDialog('scenario-dialog', returnFocus);
  }

  function renderScenarios() {
    const suiteId = $('scenario-suite').value || 'traveler-protected';
    const suite = (state.catalog?.suites || []).find((item) => item.suite_id === suiteId);
    const search = $('scenario-search').value.trim().toLowerCase();
    const filter = $('scenario-filter').value;
    const rows = (suite?.cases || []).filter((item) => {
      const result = recordHistoryResult(item.case_id);
      const matchesSearch =
        !search ||
        (item.case_id + ' ' + item.title + ' ' + (item.tags || []).join(' '))
          .toLowerCase()
          .includes(search);
      const matchesFilter =
        filter === 'all' ||
        (filter === 'failed' && result?.hard_passed === false) ||
        (filter === 'passed' && result?.hard_passed === true) ||
        (filter === 'unrun' && !result);
      return matchesSearch && matchesFilter;
    });
    const body = $('scenario-table-body');
    body.replaceChildren();
    rows.forEach((item) => {
      const result = recordHistoryResult(item.case_id);
      const row = document.createElement('tr');
      const selected = state.selectedScenarioIds.has(item.case_id);
      row.innerHTML =
        '<td class="lab-check-cell"><input type="checkbox" aria-label="Select ' +
        escapeHTML(item.case_id) +
        '" data-scenario-id="' +
        escapeHTML(item.case_id) +
        '" ' +
        (selected ? 'checked' : '') +
        ' /></td><td><strong>' +
        escapeHTML(item.title) +
        '</strong><small>' +
        escapeHTML(item.case_id) +
        '</small></td><td>' +
        escapeHTML(suiteId) +
        '</td><td>' +
        (result
          ? badge(
              result.status,
              result.hard_passed === true
                ? 'passed'
                : result.hard_passed === false
                  ? 'failed'
                  : 'unknown',
            )
          : badge('not run', 'unknown')) +
        '</td><td>' +
        (result
          ? '<button class="lab-table-link evidence-link" type="button">Open evidence</button>'
          : '<span class="lab-muted">Not available</span>') +
        '</td><td><button class="lab-text-button inspect-scenario" type="button">Inspect →</button></td>';
      const checkbox = row.querySelector('input');
      checkbox.addEventListener('change', () => {
        if (checkbox.checked) state.selectedScenarioIds.add(item.case_id);
        else state.selectedScenarioIds.delete(item.case_id);
        renderScenarios();
      });
      row.querySelector('.inspect-scenario').addEventListener('click', () => {
        openScenarioDetail(item, suite, result, row.querySelector('.inspect-scenario'));
      });
      const evidence = row.querySelector('.evidence-link');
      if (evidence) evidence.addEventListener('click', () => openEvaluation(result.evaluation_id));
      body.append(row);
    });
    $('scenario-empty').hidden = rows.length > 0;
    $('scenario-note').textContent = suite
      ? (suite.case_count || suite.cases?.length || 0) +
        ' cases in ' +
        suite.title +
        '. Last result is from loaded history, not a fixture substitute.'
      : 'Scenario catalog unavailable.';
    $('scenario-selection-count').textContent = String(state.selectedScenarioIds.size);
  }

  function renderCandidates() {
    const list = $('improvement-candidates');
    list.replaceChildren();
    const candidates = state.history.candidates || [];
    if (!candidates.length) {
      list.innerHTML = '<p class="lab-empty">No regression drafts in this owner scope.</p>';
      return;
    }
    candidates.forEach((candidate) => {
      const row = document.createElement('article');
      row.className = 'lab-candidate-row';
      const source = candidate.artifact || candidate.patch || {};
      const sourceSession = first(
        candidate.source_session_id,
        source.source_session_id,
        candidate.evaluation?.source_session_id,
      );
      row.innerHTML =
        '<div><div class="lab-history-title"><strong>' +
        escapeHTML(candidate.title || candidate.case_id || 'Regression draft') +
        '</strong>' +
        badge(candidate.status) +
        '</div><p>' +
        escapeHTML(candidate.note || 'Expected behavior review required.') +
        '</p><small>' +
        escapeHTML(candidate.case_id || 'case unavailable') +
        ' · source ' +
        escapeHTML(sourceSession ? shortId(sourceSession) : 'unlinked') +
        '</small></div><div class="lab-candidate-actions"></div>';
      const actions = row.querySelector('.lab-candidate-actions');
      if (sourceSession) {
        const inspect = document.createElement('button');
        inspect.className = 'lab-button lab-button-secondary';
        inspect.type = 'button';
        inspect.textContent = 'Open source';
        inspect.addEventListener('click', () => openSourceSession(sourceSession));
        actions.append(inspect);
      }
      list.append(row);
    });
  }

  async function loadHistory({ reset = true } = {}) {
    if (!state.sessionId || state.historyBusy) return;
    state.historyBusy = true;
    if (reset) {
      state.historyOffset = 0;
      state.history = { evaluations: [], candidates: [], next_offset: null, has_more: false };
    }
    renderHistory();
    try {
      const result = await request(
        API +
          '/history?session_id=' +
          encodeURIComponent(state.sessionId) +
          '&offset=' +
          state.historyOffset,
      );
      state.history.evaluations = reset
        ? result.evaluations || []
        : state.history.evaluations.concat(result.evaluations || []);
      state.history.candidates = result.candidates || [];
      state.history.next_offset = result.next_offset;
      state.history.has_more = Boolean(result.has_more);
      renderCandidates();
    } catch (error) {
      $('history-status').textContent = 'History unavailable: ' + errorText(error);
      $('history').innerHTML =
        '<p class="lab-empty">No history response. Values are not inferred.</p>';
      setStatus('History unavailable: ' + errorText(error), true);
    } finally {
      state.historyBusy = false;
      renderHistory();
    }
  }

  async function refreshSession() {
    if (!state.sessionId) return;
    const view = await request(apiSession());
    renderSession(view);
    await loadHistory();
    renderSettings();
  }

  async function createSession(mode = $('mode').value || 'mock') {
    if (isAccountMode() && mode === 'live') {
      window.location.assign('/admin/lab/launch');
      return;
    }
    try {
      setBusy(true, 'Creating ' + mode + ' session…');
      const result = await request(API + '/sessions', {
        method: 'POST',
        body: JSON.stringify({ mode }),
      });
      saveSessionId(result.session_id);
      state.details.clear();
      state.selectedEvaluationId = null;
      await refreshSession();
      setStatus(
        'Ready in ' + (result.mode || mode) + ' mode. This session is synthetic and owner-scoped.',
      );
    } catch (error) {
      saveSessionId(null);
      setStatus('Session unavailable: ' + errorText(error), true);
    } finally {
      setBusy(false);
    }
  }

  async function resetSession() {
    if (!state.sessionId) return createSession($('mode').value);
    try {
      setBusy(true, 'Resetting isolated session…');
      const result = await request(apiSession('/reset'), { method: 'POST' });
      saveSessionId(result.session_id);
      state.details.clear();
      state.selectedEvaluationId = null;
      await refreshSession();
      setStatus('Reset complete. A new isolated synthetic session is active.');
    } catch (error) {
      setStatus('Reset failed: ' + errorText(error), true);
    } finally {
      setBusy(false);
    }
  }

  async function pollJob(statusUrl) {
    for (let attempt = 0; attempt < 90; attempt += 1) {
      const job = await request(statusUrl);
      const done = !['pending', 'running'].includes(job.status);
      setStatus(
        'Worker status: ' + statusLabel(job.status) + (job.stage ? ' · ' + job.stage : ''),
        job.status === 'failed',
      );
      if (done) return job;
      await new Promise((resolve) => setTimeout(resolve, 800));
    }
    throw new Error('The durable job is still running; refresh to continue watching.');
  }

  async function sendMessage(event) {
    event.preventDefault();
    const text = $('message').value.trim();
    if (!text || state.busy || (!isAccountMode() && !state.sessionId)) return;
    if (isAccountMode()) {
      try {
        sessionStorage.setItem(PLANNING_DRAFT_KEY, text);
        setStatus('Draft saved. Review execution, confirmation, and history in Run Center.');
        window.location.assign('/admin/lab/launch');
      } catch (error) {
        setStatus('Draft could not be saved for Run Center: ' + errorText(error), true);
      }
      return;
    }
    $('message').value = '';
    try {
      setBusy(true, 'Queueing message on the protected runtime…');
      const result = await request(apiSession('/messages'), {
        method: 'POST',
        body: JSON.stringify({ text }),
      });
      const trigger = result.worker_trigger?.status;
      if (trigger !== 'started') {
        setStatus(
          'Worker status: ' + (trigger || 'unknown') + '; the durable job was retained.',
          true,
        );
      } else {
        setStatus('Queued on the durable inbox…');
      }
      if (result.status_url) await pollJob(result.status_url);
      await refreshSession();
    } catch (error) {
      setStatus('Message failed: ' + errorText(error), true);
    } finally {
      setBusy(false);
    }
  }

  function reportFor(detail) {
    return detail?.report && typeof detail.report === 'object' ? detail.report : {};
  }

  function evaluationTitle(detail) {
    const report = reportFor(detail);
    const item = (state.catalog?.suites || [])
      .flatMap((suite) => suite.cases || [])
      .find((entry) => entry.case_id === detail?.case_id);
    return (
      detail?.case_id +
      (item?.title ? ' · ' + item.title : report.title ? ' · ' + report.title : '')
    );
  }

  function observableEvents(detail) {
    const report = reportFor(detail);
    const events = [
      {
        label: 'Evaluation recorded',
        kind: 'evaluation',
        at: detail?.created_at,
        data: { status: detail?.status, suite_id: detail?.suite_id },
      },
    ];
    (report.observations || []).forEach((observation, index) => {
      events.push({
        label:
          'Turn ' +
          (observation.turn || index + 1) +
          ' · ' +
          (observation.input || 'input unavailable'),
        kind: 'conversation',
        at: null,
        data: observation,
      });
      (observation.tool_calls || []).forEach((tool) => {
        events.push({
          label: 'Tool · ' + (tool.name || tool.tool_name || 'unnamed'),
          kind: 'tool',
          at: null,
          data: tool,
        });
      });
      if (observation.process_status && observation.process_status !== 'completed') {
        events.push({
          label: 'Worker · ' + observation.process_status,
          kind: 'infrastructure',
          at: null,
          data: observation,
        });
      }
    });
    (report.hard_checks || []).forEach((check) => {
      events.push({
        label: 'Check · ' + (check.rule_id || check.message || 'unnamed'),
        kind: check.passed ? 'check-pass' : 'check-fail',
        at: null,
        data: check,
      });
    });
    return events;
  }

  function renderDebuggerEvents(detail) {
    const events = observableEvents(detail);
    const list = $('debug-events');
    list.replaceChildren();
    events.forEach((event, index) => {
      const item = document.createElement('li');
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'lab-event-button' + (index === 0 ? ' is-selected' : '');
      button.innerHTML =
        '<span class="lab-event-marker lab-event-' +
        escapeHTML(event.kind) +
        '"></span><span><strong>' +
        escapeHTML(event.label) +
        '</strong><small>' +
        escapeHTML(event.at ? formatTime(event.at) : 'Observable trace') +
        '</small></span>';
      button.addEventListener('click', () => {
        all('.lab-event-button').forEach((node) => node.classList.remove('is-selected'));
        button.classList.add('is-selected');
        renderDebugEvent(event, detail);
      });
      item.append(button);
      list.append(item);
    });
    $('debug-event-count').textContent = String(events.length);
    renderDebugEvent(events[0], detail);
  }

  function resultSummaryMarkup(detail) {
    const report = reportFor(detail);
    const finalState =
      report.final_state && typeof report.final_state === 'object' ? report.final_state : {};
    const observations = Array.isArray(report.observations) ? report.observations : [];
    const reply = [...observations]
      .reverse()
      .find((item) => typeof item?.reply === 'string' && item.reply.trim())?.reply;
    const itinerary = finalState.itinerary;
    const explicitProposal = [
      report.proposal,
      report.proposals,
      finalState.proposal,
      finalState.proposals,
    ].find((value) => value && (!Array.isArray(value) || value.length));
    const explicitExecution = [
      report.execution,
      report.executions,
      finalState.execution,
      finalState.executions,
    ].find((value) => value && (!Array.isArray(value) || value.length));
    const executionRuns = observations
      .map((item) => item?.run)
      .filter((run) => run && typeof run === 'object');
    const checks = Array.isArray(report.hard_checks) ? report.hard_checks : [];
    const passedChecks = checks.filter((check) => check?.passed === true).length;
    const unknownChecks = checks.filter(
      (check) => check?.passed !== true && check?.passed !== false,
    ).length;
    const quality = report.quality && typeof report.quality === 'object' ? report.quality : {};
    const proposal = itinerary
      ? '<p class="lab-result-label">Observed final itinerary draft</p>' +
        observedItineraryMarkup(itinerary)
      : explicitProposal
        ? '<pre class="lab-code-block">' + escapeHTML(safeJSON(explicitProposal)) + '</pre>'
        : '<p class="lab-empty">No proposal or itinerary was recorded.</p>';
    const execution = explicitExecution
      ? displayValue(explicitExecution)
      : executionRuns.length
        ? executionRuns
            .map((run) => textField(run.status, run.task_type, run.run_id))
            .filter(Boolean)
            .join(' · ')
        : 'Not recorded';
    const hardGrade = checks.length
      ? passedChecks +
        '/' +
        checks.length +
        ' hard checks passed' +
        (unknownChecks ? ' · ' + unknownChecks + ' unknown' : '')
      : 'Hard checks not recorded';
    const semanticGrade = detail?.quality_score ?? quality.mean_score ?? 'Not judged';
    return (
      '<div class="lab-result-summary"><div class="lab-result-grid"><article class="lab-result-block lab-result-outcome"><span class="lab-eyebrow">Assistant outcome</span><p>' +
      escapeHTML(reply || 'No assistant reply was recorded.') +
      '</p><small>Observed from the evaluation transcript; this is not a model explanation.</small></article><article class="lab-result-block lab-result-proposal"><span class="lab-eyebrow">Proposal</span>' +
      proposal +
      '</article><article class="lab-result-block"><span class="lab-eyebrow">Execution</span><strong>' +
      escapeHTML(execution) +
      '</strong><small>' +
      (explicitExecution
        ? 'Explicit execution record returned by the evaluation.'
        : executionRuns.length
          ? executionRuns.length +
            ' observed runtime execution trace' +
            (executionRuns.length === 1 ? '' : 's') +
            '.'
          : 'No execution record was returned.') +
      '</small></article><article class="lab-result-block"><span class="lab-eyebrow">Grade</span><strong>' +
      escapeHTML(hardGrade) +
      '</strong><small>Preference assessment: ' +
      escapeHTML(String(semanticGrade)) +
      (quality.provider ? ' · ' + escapeHTML(String(quality.provider)) : '') +
      '</small></article></div></div>'
    );
  }

  function renderDebugEvent(event, detail) {
    if (!event) return;
    $('debug-observable-title').textContent =
      event.kind === 'conversation' ? 'Observable turn' : statusLabel(event.kind);
    const data = event.data || {};
    const reply = data.reply ?? data.response;
    const stateDiff = data.state_diff || data.stateDiff;
    $('debug-observable').innerHTML =
      resultSummaryMarkup(detail) +
      '<section class="lab-debug-section"><div class="lab-observable-callout"><span class="lab-eyebrow">Selected observable event</span><strong>' +
      escapeHTML(event.label) +
      '</strong><p>' +
      escapeHTML(displayValue(reply || data.message, 'No response recorded for this event.')) +
      '</p></div>' +
      '<div class="lab-observable-grid"><div><span class="lab-eyebrow">Route</span><strong>' +
      escapeHTML(data.route_decision?.route || data.route_decision?.handler || 'Not recorded') +
      '</strong></div><div><span class="lab-eyebrow">Tool calls</span><strong>' +
      escapeHTML(data.tool_calls ? String(data.tool_calls.length) : 'Not recorded') +
      '</strong></div><div><span class="lab-eyebrow">Latency</span><strong>' +
      escapeHTML(formatDuration(data.latency_ms)) +
      '</strong></div><div><span class="lab-eyebrow">Cost</span><strong>' +
      escapeHTML(formatCost(data.cost, data.cost_status)) +
      '</strong></div></div>' +
      '<div class="lab-debug-section"><div class="lab-subheading"><span>Plan / state change</span></div><pre class="lab-code-block">' +
      escapeHTML(safeJSON(stateDiff || { status: 'No state diff recorded' })) +
      '</pre></div></section>';
  }

  function checkEvidence(check) {
    return check?.evidence && typeof check.evidence === 'object'
      ? check.evidence
      : { message: check?.message || 'No evidence payload recorded.' };
  }

  function openEvidence(check, label) {
    $('evidence-dialog-title').textContent = label || check?.rule_id || 'Source evidence';
    $('evidence-dialog-body').textContent = safeJSON(checkEvidence(check));
    openDialog('evidence-dialog', $('debug-checks'));
  }

  function renderDebuggerChecks(detail) {
    const report = reportFor(detail);
    const checks = report.hard_checks || [];
    const container = $('debug-checks');
    container.replaceChildren();
    if (!checks.length) {
      container.innerHTML =
        '<p class="lab-empty">No deterministic checks were recorded. This is not a pass.</p>';
    } else {
      checks.forEach((check) => {
        const row = document.createElement('article');
        row.className = 'lab-check-row ' + (check.passed ? 'is-pass' : 'is-fail');
        const evidence = checkEvidence(check);
        row.innerHTML =
          '<div class="lab-check-heading"><strong>' +
          escapeHTML(check.rule_id || 'Deterministic check') +
          '</strong>' +
          badge(check.passed ? 'passed' : 'failed', check.passed ? 'passed' : 'failed') +
          '</div><p>' +
          escapeHTML(check.message || 'Message unavailable') +
          '</p><div class="lab-expected-observed"><span><small>Expected</small><strong>' +
          escapeHTML(first(evidence.expected, evidence.expected_value, 'Not recorded')) +
          '</strong></span><span><small>Observed</small><strong>' +
          escapeHTML(
            first(evidence.observed, evidence.actual, evidence.observed_value, 'Not recorded'),
          ) +
          '</strong></span></div><button class="lab-table-link" type="button">Open source evidence</button>';
        row
          .querySelector('button')
          .addEventListener('click', () => openEvidence(check, check.rule_id || 'Source evidence'));
        container.append(row);
      });
    }
    $('debug-evidence-count').textContent = String(checks.length);
    $('debug-evidence').innerHTML = checks.length
      ? '<p class="lab-source-note">Evidence is report-backed and sanitized before persistence. Select a check to inspect its payload.</p>'
      : '<p class="lab-source-note">No evidence is available for this result.</p>';
  }

  function renderDebugTabs(detail) {
    const report = reportFor(detail);
    $('debug-trace').innerHTML =
      '<p class="lab-source-note">Trace contains observable calls and state transitions. Internal model reasoning is not exposed.</p><pre class="lab-code-block">' +
      escapeHTML(safeJSON(report.observations || [])) +
      '</pre>';
    $('debug-state').textContent = safeJSON({
      final_state: report.final_state,
      observations: (report.observations || []).map((item) => ({
        turn: item.turn,
        state_diff: item.state_diff,
      })),
    });
    const quality = report.quality;
    $('debug-review').innerHTML =
      '<div class="lab-review-grid">' +
      '<div><span class="lab-eyebrow">Deterministic</span><strong>' +
      escapeHTML(
        detail?.hard_passed === true
          ? 'Passed'
          : detail?.hard_passed === false
            ? 'Failed'
            : 'Unknown',
      ) +
      '</strong><small>Hard checks are authoritative.</small></div>' +
      '<div><span class="lab-eyebrow">Preference assessment</span><strong>' +
      escapeHTML(detail?.quality_score ?? 'Not judged') +
      '</strong><small>' +
      escapeHTML(quality?.provider || 'No model-judge result') +
      '</small></div>' +
      '<div><span class="lab-eyebrow">Human review</span><strong>' +
      escapeHTML(
        state.history.candidates.some((item) => item.case_id === detail?.case_id)
          ? 'Draft exists'
          : 'Not recorded',
      ) +
      '</strong><small>Review is separate from automated checks.</small></div>' +
      '<div><span class="lab-eyebrow">Provenance</span><strong>' +
      escapeHTML(detail?.provenance?.synthetic ? 'Synthetic' : 'Not recorded') +
      '</strong><small>Fixture/runtime status comes from the API.</small></div>' +
      '</div>';
  }

  function setDebugTab(tab) {
    state.debugTab = tab;
    all('[data-debug-tab]').forEach((button) => {
      const selected = button.dataset.debugTab === tab;
      button.classList.toggle('is-active', selected);
      button.setAttribute('aria-selected', String(selected));
    });
    $('debug-observable').hidden = tab !== 'result';
    $('debug-trace').hidden = tab !== 'trace';
    $('debug-state').hidden = tab !== 'state';
    $('debug-review').hidden = tab !== 'review';
  }

  function renderDebugger(detail) {
    const report = reportFor(detail);
    $('debugger-case-title').textContent = evaluationTitle(detail);
    $('debugger-run-meta').textContent = detail
      ? [detail.suite_id, formatTime(detail.created_at), detail.evaluation_id]
          .filter(Boolean)
          .join(' · ')
      : 'No evaluation selected.';
    $('debugger-status').className =
      'lab-badge lab-badge-' +
      (detail?.hard_passed === true
        ? 'passed'
        : detail?.hard_passed === false
          ? 'failed'
          : 'unknown');
    $('debugger-status').textContent = statusLabel(detail?.status);
    $('debug-open-source').disabled = !first(
      report.source_session_id,
      detail?.provenance?.source_session_id,
    );
    $('debug-open-source').title = $('debug-open-source').disabled
      ? 'No accessible source session was returned'
      : 'Restore the source session';
    $('debug-save-regression').disabled = !detail?.case_id || !state.sessionId;
    renderDebuggerEvents(detail);
    renderDebuggerChecks(detail);
    renderDebugTabs(detail);
    setDebugTab(state.debugTab);
  }

  async function openEvaluation(evaluationId, updateLocation = true) {
    if (!evaluationId || !state.sessionId) return;
    try {
      setStatus('Loading observable evidence…');
      const detail = await request(
        API +
          '/evaluations/' +
          encodeURIComponent(evaluationId) +
          '?session_id=' +
          encodeURIComponent(state.sessionId),
      );
      state.details.set(evaluationId, detail);
      state.selectedEvaluationId = evaluationId;
      renderDebugger(detail);
      showView('debugger');
      if (updateLocation)
        history.replaceState(
          null,
          '',
          '#panel-evaluations?evaluation=' + encodeURIComponent(evaluationId),
        );
      setStatus('Evidence loaded. Observable traces are shown; internal model reasoning is not.');
    } catch (error) {
      setStatus('Evaluation unavailable: ' + errorText(error), true);
      if (updateLocation) navigate('runs');
    }
  }

  async function openSourceSession() {
    const detail = currentEvaluation();
    const source = first(
      reportFor(detail).source_session_id,
      detail?.provenance?.source_session_id,
    );
    if (!source) {
      setStatus('This evaluation did not return an accessible source session.', true);
      return;
    }
    try {
      saveSessionId(source);
      await refreshSession();
      navigate('playground');
      $('message').focus();
      setStatus('Source session restored. Review the transcript before saving any draft.');
    } catch (error) {
      setStatus('Source session unavailable: ' + errorText(error), true);
    }
  }

  let regressionSource = 'session';

  function openRegressionDialog(source = 'session') {
    const detail = currentEvaluation();
    regressionSource = source;
    const expected = source === 'evaluation' ? reportFor(detail).expected : {};
    $('expected').value = safeJSON(expected);
    $('expected').readOnly = source === 'evaluation';
    $('expected-label').textContent =
      source === 'evaluation'
        ? 'Expected behavior JSON (server-recorded evaluation expectation)'
        : 'Expected behavior JSON';
    $('regression-note').value =
      source === 'evaluation' ? 'Reviewed failing case: ' + (detail?.case_id || 'case') : '';
    $('reviewed').checked = false;
    $('export-note').textContent =
      source === 'evaluation'
        ? 'This accepts the evaluated case into the owner-scoped review queue. Git review is still required.'
        : 'This saves an API-backed draft from the current session. It does not edit Git.';
    openDialog('regression-dialog', $('debug-save-regression'));
  }

  async function saveRegression(event) {
    event.preventDefault();
    if (!state.sessionId || !$('reviewed').checked) {
      $('export-note').textContent =
        'Review the evidence and check the confirmation before saving.';
      return;
    }
    let expected;
    try {
      expected = JSON.parse($('expected').value);
    } catch (_error) {
      $('export-note').textContent = 'Expected behavior must be valid JSON.';
      return;
    }
    try {
      $('export').disabled = true;
      const detail = currentEvaluation();
      const result =
        regressionSource === 'evaluation' && detail?.case_id
          ? await request(API + '/cases/' + encodeURIComponent(detail.case_id) + '/accept', {
              method: 'POST',
              body: JSON.stringify({
                session_id: state.sessionId,
                note: $('regression-note').value.trim(),
              }),
            })
          : await request(API + '/regression', {
              method: 'POST',
              body: JSON.stringify({
                session_id: state.sessionId,
                expected,
                note: $('regression-note').value.trim(),
                reviewed: true,
              }),
            });
      $('export-note').textContent =
        'Saved candidate ' + shortId(result.candidate_id) + '. Git review remains required.';
      await loadHistory();
      setStatus(
        'Regression draft saved as a reviewable candidate. No Git or provider action was invoked.',
      );
      setTimeout(() => $('regression-dialog').close(), 250);
    } catch (error) {
      $('export-note').textContent = 'Draft was not saved: ' + errorText(error);
    } finally {
      $('export').disabled = false;
    }
  }

  async function runEvaluation(caseIds = null) {
    if (!state.sessionId) {
      setStatus('Create a session before evaluating cases.', true);
      navigate('playground');
      return;
    }
    const suiteId = $('suite-id').value || 'traveler-protected';
    const selected =
      caseIds || Array.from($('case-selection').selectedOptions).map((option) => option.value);
    if (!selected.length) {
      setStatus('Select at least one case.', true);
      return;
    }
    const executionMode = $('execution-mode').value;
    const judgeMode = $('judge-mode').value;
    const mode =
      judgeMode === 'ollama' ? 'ollama' : judgeMode === 'openai' ? 'openai_compare' : 'mock';
    const calibration = $('calibration-id').value.trim();
    const body = {
      suite_id: suiteId,
      mode,
      case_ids: selected,
      session_id: state.sessionId,
      calibration_ok: false,
      execution_mode: executionMode,
      judge_mode: judgeMode,
      purpose: $('purpose').value,
    };
    if (calibration) body.calibration_id = calibration;
    try {
      setBusy(true, 'Running protected cases with the existing traveler harness…');
      const result = await request(API + '/evaluations', {
        method: 'POST',
        body: JSON.stringify(body),
      });
      await loadHistory();
      const firstResult = result.evaluations?.[0];
      if (firstResult?.evaluation_id) await openEvaluation(firstResult.evaluation_id);
      setStatus('Evaluation recorded. Open each case to inspect its evidence and checks.');
    } catch (error) {
      setStatus('Evaluation did not complete: ' + errorText(error), true);
    } finally {
      setBusy(false);
    }
  }

  async function loadMoreHistory() {
    if (!state.history.has_more || state.historyBusy) return;
    state.historyOffset =
      state.history.next_offset || state.historyOffset + (state.history.evaluations.length || 0);
    await loadHistory({ reset: false });
  }

  async function runComparison() {
    const baseline = $('comparison-baseline')
      .value.split(',')
      .map((value) => value.trim())
      .filter(Boolean);
    const candidate = $('comparison-candidate')
      .value.split(',')
      .map((value) => value.trim())
      .filter(Boolean);
    const calibration = $('calibration-id').value.trim();
    if (!baseline.length || !candidate.length || !calibration) {
      $('comparison-output').textContent =
        'Comparison requires baseline IDs, candidate IDs, and a calibration ID.';
      return;
    }
    try {
      $('comparison-output').textContent = 'Running actual matched-case comparison…';
      const result = await request(API + '/comparison', {
        method: 'POST',
        body: JSON.stringify({
          session_id: state.sessionId,
          baseline_ids: baseline,
          candidate_ids: candidate,
          calibration_id: calibration,
        }),
      });
      $('comparison-output').textContent = safeJSON(result);
      setStatus('Matched comparison returned by the evaluation service.');
    } catch (error) {
      $('comparison-output').textContent = 'Comparison unavailable: ' + errorText(error);
      setStatus('Comparison unavailable: ' + errorText(error), true);
    }
  }

  async function runCalibration() {
    const count = Number($('calibration-examples').value);
    if (!Number.isInteger(count) || count < 40) {
      $('calibration-status').textContent =
        'Calibration requires 40 reviewed examples. No examples are fabricated by the lab.';
      return;
    }
    $('calibration-status').textContent =
      'Calibration needs the reviewed examples payload; this UI does not synthesize one.';
    setStatus('Calibration is unavailable until reviewed examples are supplied.', true);
  }

  function renderTools() {
    const sessionAvailable = Boolean(state.session);
    const judge = state.catalog?.judge || {};
    const tools = [
      {
        name: 'Traveler runtime',
        boundary: sessionAvailable
          ? 'Available through the session API'
          : 'Unknown until a session loads',
        status: sessionAvailable ? 'available' : 'unknown',
        detail: sessionAvailable
          ? 'Uses the existing Agent Lab conversation worker. Session mode is ' +
            state.session.mode +
            '.'
          : 'No runtime response was returned.',
      },
      {
        name: 'Protected evaluator',
        boundary: state.catalog
          ? (state.catalog.suites?.length || 0) + ' repository-backed suites'
          : 'Catalog unavailable',
        status: state.catalog ? 'available' : 'unknown',
        detail: 'Runs the existing traveler harness and persists compact sanitized reports.',
      },
      {
        name: 'Model judge',
        boundary: judge.model || 'Not configured',
        status: judge.health?.status || (state.catalog ? 'not reported' : 'unknown'),
        detail: judge.health
          ? safeJSON(judge.health)
          : 'No judge health response. A missing judge is not a passing result.',
      },
      {
        name: 'Booking provider writes',
        boundary: 'Not exposed by Agent Lab',
        status: 'blocked',
        detail: 'This internal surface cannot book, cancel, reschedule, or send traveler messages.',
      },
      {
        name: 'Source evidence',
        boundary: 'Persisted report evidence only',
        status: 'available',
        detail:
          'Evidence is opened from the selected evaluation payload. No live provenance is invented.',
      },
    ];
    $('tools-boundary').innerHTML =
      '<strong>Capability boundary</strong><span>Tool and infrastructure status is separate from deterministic checks, preference assessments, and human review.</span>';
    const list = $('tool-list');
    list.replaceChildren();
    tools.forEach((tool) => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'lab-tool-row';
      row.innerHTML =
        '<span class="lab-tool-icon">' +
        (tool.status === 'available' ? '↗' : tool.status === 'blocked' ? '×' : '?') +
        '</span><span class="lab-tool-copy"><strong>' +
        escapeHTML(tool.name) +
        '</strong><small>' +
        escapeHTML(tool.boundary) +
        '</small></span>' +
        badge(tool.status, tool.status);
      row.addEventListener('click', () => {
        $('tool-dialog-title').textContent = tool.name;
        $('tool-dialog-body').innerHTML =
          '<p>' +
          escapeHTML(tool.detail) +
          '</p><p class="lab-source-note">Status is an observation of this lab boundary, not a claim about an external provider.</p>';
        openDialog('tool-dialog', row);
      });
      list.append(row);
    });
  }

  function renderSettings() {
    const budget = state.session?.daily_model_budget || state.catalog?.cloud_budget;
    const versions = state.catalog?.versions || {};
    const rows = [
      [
        'Session',
        state.sessionId ? shortId(state.sessionId) : 'Not loaded',
        state.sessionId ? 'Owner-scoped identifier' : 'Unknown',
      ],
      [
        'Execution mode',
        state.session?.mode || 'Unknown',
        state.session?.synthetic ? 'Synthetic flag returned by API' : 'Not reported',
      ],
      [
        'Live runtime',
        state.session ? (state.session.live_available ? 'Available' : 'Unavailable') : 'Unknown',
        'No credentials exposed',
      ],
      [
        'Evaluation suites',
        state.catalog ? String(state.catalog.suites?.length || 0) : 'Unknown',
        'Repository-backed catalog',
      ],
      ['Workspace version', versions.commit || 'Unavailable', 'Read-only release metadata'],
      [
        'Judge',
        state.catalog?.judge?.model || 'Unknown',
        state.catalog?.judge?.health?.status || 'Health not reported',
      ],
      [
        'Cloud evaluation',
        state.catalog ? (state.catalog.cloud_enabled ? 'Enabled' : 'Disabled') : 'Unknown',
        'Server configuration only',
      ],
      [
        'Budget',
        budget ? formatCost(budget.remaining_usd ?? budget.remaining) + ' remaining' : 'Unknown',
        budget ? 'Missing costs stay unknown' : 'No budget response',
      ],
    ];
    $('settings-list').innerHTML = rows
      .map(
        ([label, value, note]) =>
          '<div class="lab-setting-row"><span>' +
          escapeHTML(label) +
          '</span><strong>' +
          escapeHTML(value) +
          '</strong><small>' +
          escapeHTML(note) +
          '</small></div>',
      )
      .join('');
  }

  let dialogReturnFocus = null;

  function openDialog(id, returnFocus = null) {
    const dialog = $(id);
    if (!dialog) return;
    dialogReturnFocus = returnFocus || document.activeElement;
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    const focusable = dialog.querySelector('input, textarea, button');
    if (focusable) setTimeout(() => focusable.focus(), 0);
  }

  function closeDialog(id) {
    const dialog = $(id);
    if (dialog?.open) dialog.close();
    if (dialogReturnFocus?.focus) dialogReturnFocus.focus();
    dialogReturnFocus = null;
  }

  function renderCommands() {
    const commands = [
      ['Overview', 'overview'],
      ['Playground', 'playground'],
      ['Scenarios', 'scenarios'],
      ['Runs', 'runs'],
      ['Version comparison', 'runs?view=compare'],
      ['Tool bench', 'tools'],
      ['Settings', 'settings'],
    ];
    const query = $('command-search').value.trim().toLowerCase();
    const list = $('command-list');
    list.replaceChildren();
    commands
      .filter(([label]) => !query || label.toLowerCase().includes(query))
      .forEach(([label, target]) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'lab-command-item';
        button.textContent = label;
        button.addEventListener('click', () => {
          const [view, search] = target.split('?');
          closeDialog('command-dialog');
          navigate(view, search ? { view: 'compare' } : {});
        });
        list.append(button);
      });
    if (!list.children.length)
      list.innerHTML = '<p class="lab-empty">No workspace destination matches.</p>';
  }

  function setupDialogs() {
    $('command-trigger').addEventListener('click', () => {
      $('command-search').value = '';
      renderCommands();
      openDialog('command-dialog', $('command-trigger'));
    });
    $('command-search').addEventListener('input', renderCommands);
    $('command-close').addEventListener('click', () => closeDialog('command-dialog'));
    $('evidence-close').addEventListener('click', () => closeDialog('evidence-dialog'));
    $('scenario-close').addEventListener('click', () => closeDialog('scenario-dialog'));
    $('tool-close').addEventListener('click', () => closeDialog('tool-dialog'));
    $('regression-close').addEventListener('click', () => closeDialog('regression-dialog'));
    $('regression-cancel').addEventListener('click', () => closeDialog('regression-dialog'));
    all('dialog').forEach((dialog) => {
      dialog.addEventListener('click', (event) => {
        if (event.target === dialog) closeDialog(dialog.id);
      });
    });
    document.addEventListener('keydown', (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        $('command-trigger').click();
      }
      if (event.key === 'Escape') {
        const open = all('dialog[open]')[0];
        if (open) closeDialog(open.id);
      }
    });
  }

  function setupEvents() {
    $('message-form').addEventListener('submit', sendMessage);
    $('new-session').addEventListener('click', () => createSession($('mode').value));
    $('reset-session').addEventListener('click', resetSession);
    $('quick-run-evaluation').addEventListener('click', () => {
      $('suite-id').value = 'traveler-protected';
      renderCaseSelection();
      runEvaluation();
    });
    $('runs-run-suite').addEventListener('click', () => {
      $('suite-id').value = 'traveler-protected';
      renderCaseSelection();
      runEvaluation();
    });
    $('run-selected-scenarios').addEventListener('click', () => {
      const suite = currentSuite();
      const ids = (suite?.cases || [])
        .map((item) => item.case_id)
        .filter((id) => state.selectedScenarioIds.has(id));
      runEvaluation(ids);
    });
    $('refresh-history').addEventListener('click', async () => {
      try {
        setStatus('Refreshing session and evaluation history…');
        await refreshSession();
        setStatus('History refreshed from the owner-scoped API.');
      } catch (error) {
        setStatus('Refresh failed: ' + errorText(error), true);
      }
    });
    $('history-load-more').addEventListener('click', loadMoreHistory);
    $('history-search').addEventListener('input', renderHistory);
    $('history-filter').addEventListener('change', renderHistory);
    $('scenario-search').addEventListener('input', renderScenarios);
    $('scenario-filter').addEventListener('change', renderScenarios);
    $('scenario-suite').addEventListener('change', () => {
      $('suite-id').value = $('scenario-suite').value;
      renderCaseSelection();
      renderScenarios();
    });
    $('suite-id').addEventListener('change', () => {
      $('scenario-suite').value = $('suite-id').value;
      renderCaseSelection();
    });
    $('mode').addEventListener('change', () => {
      $('playground-mode-note').textContent =
        isAccountMode() && $('mode').value === 'live'
          ? 'Live planning runs open in Run Center with confirmation and history.'
          : 'Selected ' +
            $('mode').value +
            ' for the next session. Current session remains ' +
            (state.session?.mode || 'unknown') +
            '.';
      syncAccountControls();
    });
    $('execution-mode').addEventListener('change', () => {
      $('suite-health').textContent =
        suiteHealthText() + ' Selected execution: ' + $('execution-mode').value + '.';
    });
    $('judge-mode').addEventListener('change', () => {
      $('suite-health').textContent =
        suiteHealthText() + ' Selected judge: ' + $('judge-mode').value + '.';
    });
    $('run-evaluation').addEventListener('click', () => runEvaluation());
    $('run-calibration').addEventListener('click', runCalibration);
    $('run-comparison').addEventListener('click', runComparison);
    $('tools-refresh').addEventListener('click', () => {
      renderTools();
      renderSettings();
      setStatus('Tool boundary status refreshed from loaded data.');
    });
    all('[data-debug-tab]').forEach((button) =>
      button.addEventListener('click', () => setDebugTab(button.dataset.debugTab)),
    );
    $('debug-open-source').addEventListener('click', openSourceSession);
    $('debug-save-regression').addEventListener('click', () => openRegressionDialog('evaluation'));
    $('regression-form').addEventListener('submit', saveRegression);
    $('overview-suite').addEventListener('change', () => {
      $('suite-id').value = $('overview-suite').value;
      $('scenario-suite').value = $('overview-suite').value;
      renderCaseSelection();
      renderScenarios();
    });
  }

  async function start() {
    setupNavigation();
    setupDialogs();
    setupEvents();
    await loadAccountSession();
    renderHistory();
    renderCandidates();
    renderTools();
    renderSettings();
    applyLocation();
    const catalogPromise = loadSuites();
    if (state.sessionId) {
      try {
        await refreshSession();
        setStatus('Restored synthetic session ' + shortId(state.sessionId) + '.');
      } catch (_error) {
        saveSessionId(null);
        await createSession($('mode').value);
      }
    } else {
      await createSession($('mode').value);
    }
    await catalogPromise;
    renderTools();
    renderSettings();
    applyLocation();
  }

  start();
})();
