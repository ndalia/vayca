(() => {
  const SESSION_KEY = 'vayca.agentLab.sessionId';
  const tabs = ['overview', 'playground', 'evaluations', 'improvements'];
  const state = {
    sessionId: readSessionId(),
    polling: false,
    evaluationRunning: false,
    evalResult: null,
    evalDetails: new Map(),
    suiteResult: null,
    history: { evaluations: [], candidates: [] },
    calibrationExamples: null,
  };
  const $ = (id) => document.getElementById(id);
  const DOM_IDS = [
    'status',
    'open-playground',
    'send',
    'reset-session',
    'export',
    'run-evaluation',
    'run-calibration',
    'run-comparison',
    'transcript',
    'approvals',
    'failures',
    'runs',
    'feedback',
    'session-label',
    'overview-session-mode',
    'overview-session',
    'overview-cost',
    'overview-failures',
    'state',
    'budget',
    'message',
    'history',
    'overview-history-count',
    'history-status',
    'improvement-candidates',
    'mode',
    'case-selection',
    'suite-id',
    'suite-health',
    'evaluation-budget',
    'evaluation-actions',
    'evaluation-evidence',
    'expected',
    'evaluation-summary',
    'evaluation-failures',
    'evaluation',
    'execution-mode',
    'regression-calibration-id',
    'judge-mode',
    'purpose',
    'calibration-dataset-version',
    'calibration-id',
    'reviewed',
    'regression-note',
    'calibration-file-status',
    'new-session',
    'refresh-history',
    'calibration-file',
    'message-form',
  ];

  function assertDomContract() {
    const missing = DOM_IDS.filter((id) => !$(id));
    if (!document.querySelector('a[href="#panel-playground"]'))
      missing.push('a[href="#panel-playground"]');
    if (!missing.length) return;
    const message = `Agent Lab UI is incomplete; missing: ${missing.join(', ')}`;
    if ($('status')) {
      $('status').textContent = message;
      $('status').classList.add('is-error');
    }
    throw new Error(message);
  }

  function readSessionId() {
    try {
      return window.localStorage.getItem(SESSION_KEY);
    } catch (_error) {
      return null;
    }
  }

  function saveSessionId(sessionId) {
    state.sessionId = sessionId;
    try {
      window.localStorage.setItem(SESSION_KEY, sessionId);
    } catch (_error) {
      // A private browser can disable storage; the in-memory session still works.
    }
  }

  function clearSessionId() {
    state.sessionId = null;
    try {
      window.localStorage.removeItem(SESSION_KEY);
    } catch (_error) {
      // Nothing else is required when storage is unavailable.
    }
  }

  function setStatus(message, bad = false) {
    $('status').textContent = message;
    $('status').classList.toggle('is-error', bad);
  }

  function setOutput(id, message, bad = false) {
    const output = $(id);
    output.textContent = message;
    output.classList.toggle('is-error', bad);
  }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set('Accept', 'application/json');
    if (options.body && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json');
    }
    const response = await fetch(path, { ...options, credentials: 'same-origin', headers });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = body.detail;
      const message = typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : '';
      throw new Error(message || `Request failed (${response.status})`);
    }
    return body;
  }

  function formatCost(value, costStatus) {
    const normalizedStatus = String(costStatus || '').toLowerCase();
    if (normalizedStatus === 'unavailable' || normalizedStatus === 'unknown') return 'Unavailable';
    if (value === null || value === undefined || value === '') return '—';
    const amount = Number(value);
    if (!Number.isFinite(amount)) return `$${String(value)}`;
    return `$${amount === 0 ? '0.00' : Math.abs(amount) < 0.01 ? amount.toFixed(4) : amount.toFixed(2)}`;
  }

  function costValue(item) {
    if (Object.prototype.hasOwnProperty.call(item || {}, 'estimated_cost'))
      return item.estimated_cost;
    return firstDefined(item?.cost, item?.report?.estimated_cost);
  }

  function costStatus(item) {
    return firstDefined(item?.cost_status, item?.report?.cost_status);
  }

  function summarizeCosts(items) {
    let total = 0;
    let unavailable = false;
    (items || []).forEach((item) => {
      const value = costValue(item);
      const status = String(costStatus(item) || '').toLowerCase();
      if (
        status === 'unavailable' ||
        status === 'unknown' ||
        value === null ||
        value === undefined ||
        value === ''
      ) {
        unavailable = true;
        return;
      }
      const amount = Number(value);
      if (!Number.isFinite(amount)) unavailable = true;
      else total += amount;
    });
    return { total, unavailable };
  }

  function summarizedCost(items) {
    const summary = summarizeCosts(items);
    return summary.unavailable ? 'Unavailable' : formatCost(summary.total, 'estimated');
  }

  function formatTime(value) {
    if (!value) return 'time unavailable';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
  }

  function shortId(value) {
    return value ? String(value).slice(0, 8) : '—';
  }

  function firstDefined(...values) {
    return values.find((value) => value !== undefined && value !== null && value !== '');
  }

  function safeJson(value) {
    return JSON.stringify(value, null, 2);
  }

  function statusClass(value) {
    const normalized = String(value || 'unknown').toLowerCase();
    return [
      'passed',
      'failed',
      'blocked',
      'unverified',
      'draft',
      'accepted_case',
      'approved_candidate',
      'merged',
      'deployed',
    ].includes(normalized)
      ? normalized
      : 'unknown';
  }

  function badge(text, value = text) {
    const element = document.createElement('span');
    element.className = `status-badge ${statusClass(value)}`;
    element.textContent = text;
    return element;
  }

  function selectTab(name, focus = false) {
    const selected = tabs.includes(name) ? name : 'overview';
    document.querySelectorAll('[role="tab"]').forEach((button) => {
      const active = button.dataset.tab === selected;
      button.setAttribute('aria-selected', String(active));
      button.tabIndex = active ? 0 : -1;
    });
    tabs.forEach((tab) => {
      const panel = $(`panel-${tab}`);
      if (panel) panel.hidden = tab !== selected;
    });
    if (focus) $(`tab-${selected}`).focus();
  }

  function setupTabs() {
    const buttons = [...document.querySelectorAll('[role="tab"]')];
    buttons.forEach((button, index) => {
      button.addEventListener('click', () => selectTab(button.dataset.tab));
      button.addEventListener('keydown', (event) => {
        if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const next =
          event.key === 'Home'
            ? 0
            : event.key === 'End'
              ? buttons.length - 1
              : (index + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length;
        selectTab(buttons[next].dataset.tab, true);
      });
    });
    $('open-playground').addEventListener('click', () => selectTab('playground', true));
    document.querySelector('a[href="#panel-playground"]').addEventListener('click', (event) => {
      event.preventDefault();
      selectTab('playground', true);
    });
  }

  function updateActionState() {
    $('send').disabled = !state.sessionId || state.polling;
    $('reset-session').disabled = !state.sessionId || state.polling;
    $('export').disabled = !state.sessionId || state.polling;
    $('run-evaluation').disabled = state.evaluationRunning;
    $('run-calibration').disabled = state.evaluationRunning;
    $('run-comparison').disabled = state.evaluationRunning;
  }

  function failureMessages(item) {
    const report = item.report || {};
    const issues = firstDefined(item.failures, item.issues, report.issues) || [];
    const hardChecks = firstDefined(item.hard_checks, report.hard_checks) || [];
    const messages = [];
    (Array.isArray(issues) ? issues : [issues]).forEach((issue) => {
      if (typeof issue === 'string') messages.push(issue);
      else if (issue && typeof issue === 'object')
        messages.push(issue.message || issue.rule_id || safeJson(issue));
    });
    (Array.isArray(hardChecks) ? hardChecks : [hardChecks]).forEach((check) => {
      if (check && check.passed === false)
        messages.push(check.message || check.rule_id || 'Hard check failed');
    });
    return [...new Set(messages.filter(Boolean).map(String))];
  }

  function renderTranscript(view) {
    const transcript = $('transcript');
    transcript.replaceChildren();
    const messages = view.transcript || [];
    if (!messages.length) {
      transcript.textContent = 'No messages yet. Start with a short planning request.';
      return;
    }
    messages.forEach((item) => {
      const bubble = document.createElement('div');
      bubble.className = `message ${item.role === 'user' ? 'user' : 'assistant'}`;
      bubble.append(document.createTextNode(item.text || ''));
      const metadata = [];
      if (item.question_key) metadata.push(`question: ${item.question_key}`);
      if (item.delivery_status) metadata.push(`delivery: ${item.delivery_status}`);
      if (metadata.length) {
        const note = document.createElement('small');
        note.textContent = metadata.join(' · ');
        bubble.append(note);
      }
      transcript.append(bubble);
    });
    transcript.scrollTop = transcript.scrollHeight;
  }

  function renderApprovals(view) {
    const approvals = $('approvals');
    approvals.replaceChildren();
    const pending = (view.approvals || []).filter((item) => item.status === 'pending');
    if (!pending.length) {
      approvals.textContent = 'No pending actions.';
      return;
    }
    pending.forEach((item) => {
      const card = document.createElement('div');
      card.className = 'approval';
      const title = document.createElement('strong');
      title.textContent = item.title || item.action_type || 'Simulated action';
      const description = document.createElement('p');
      description.textContent =
        item.description || 'Approval is required before a simulated mutation.';
      const actions = document.createElement('div');
      actions.className = 'approval-actions';
      [
        ['Approve', true],
        ['Reject', false],
      ].forEach(([label, approved]) => {
        const button = document.createElement('button');
        button.className = `button ${approved ? '' : 'quiet'}`;
        button.type = 'button';
        button.textContent = label;
        button.addEventListener('click', () => decide(item.id, approved));
        actions.append(button);
      });
      card.append(title, description, actions);
      approvals.append(card);
    });
  }

  function renderFailures(view) {
    const failures = $('failures');
    failures.replaceChildren();
    const failedJobs = (view.jobs || []).filter((job) => job.status === 'failed' || job.error_code);
    const failedRuns = (view.runs || []).filter((run) => run.status === 'failed');
    if (!failedJobs.length && !failedRuns.length) {
      failures.textContent = 'No recorded failures.';
      return;
    }
    failedJobs.forEach((job) => {
      const item = document.createElement('div');
      item.className = 'failure';
      item.append(badge(`Job ${job.status}`, job.status));
      const text = document.createElement('p');
      text.textContent = [job.error_code, job.stage, job.attempts ? `${job.attempts} attempts` : '']
        .filter(Boolean)
        .join(' · ');
      item.append(text);
      failures.append(item);
    });
    failedRuns.forEach((run) => {
      const item = document.createElement('div');
      item.className = 'failure';
      item.append(badge(`Run ${run.status}`, run.status));
      const text = document.createElement('p');
      text.textContent = `${run.task_type || 'Agent run'} · ${formatCost(run.estimated_cost, run.cost_status)}`;
      item.append(text);
      failures.append(item);
    });
  }

  function renderRuns(view) {
    const runs = $('runs');
    runs.replaceChildren();
    if (!(view.runs || []).length) {
      runs.textContent = 'No runs yet.';
      return;
    }
    view.runs.forEach((item) => {
      const row = document.createElement('div');
      row.className = 'run';
      const details = document.createElement('div');
      const heading = document.createElement('div');
      heading.className = 'run-heading';
      heading.append(
        document.createTextNode(`${item.task_type || 'agent run'} · `),
        badge(item.status, item.status),
      );
      const route = item.routing_decision?.route ? ` · ${item.routing_decision.route}` : '';
      const tokens = item.tokens
        ? ` · ${item.tokens.input || 0}/${item.tokens.output || 0} tokens`
        : '';
      const meta = document.createElement('span');
      meta.textContent = `run ${item.run_id} · ${item.model_calls || 0} model calls · ${item.latency_ms || 0}ms${tokens}${route} · ${formatCost(item.estimated_cost, item.cost_status)}`;
      details.append(heading, meta);
      const feedback = document.createElement('button');
      feedback.className = 'button quiet';
      feedback.type = 'button';
      feedback.textContent = 'Give feedback';
      feedback.setAttribute('aria-label', `Give feedback for run ${shortId(item.run_id)}`);
      feedback.addEventListener('click', () => giveFeedback(item.run_id));
      row.append(details, feedback);
      runs.append(row);
    });
  }

  function renderFeedback(view) {
    const feedback = $('feedback');
    feedback.replaceChildren();
    if (!(view.feedback || []).length) {
      feedback.textContent = 'No feedback yet. Use Give feedback on a run in the playground.';
      return;
    }
    view.feedback
      .slice()
      .reverse()
      .forEach((item) => {
        const row = document.createElement('div');
        row.className = 'feedback-item';
        const heading = document.createElement('strong');
        heading.textContent = `${item.helpful ? 'Helpful' : 'Needs correction'} · run ${shortId(item.run_id)}`;
        const note = document.createElement('p');
        note.textContent = item.correction || 'No correction note.';
        const time = document.createElement('small');
        time.textContent = formatTime(item.at);
        row.append(heading, note, time);
        feedback.append(row);
      });
  }

  function render(view) {
    const mode = view.mode || view.execution_mode || 'mock';
    const sessionText = `${mode} · ${shortId(view.session_id)}`;
    $('session-label').textContent = sessionText;
    $('overview-session-mode').textContent = mode;
    $('overview-session').textContent = shortId(view.session_id);
    const failedJobs = (view.jobs || []).filter((job) => job.status === 'failed' || job.error_code);
    const failedRuns = (view.runs || []).filter((run) => run.status === 'failed');
    $('overview-cost').textContent = summarizedCost(view.runs || []);
    $('overview-failures').textContent = String(failedJobs.length + failedRuns.length);
    $('state').textContent = safeJson(view.final_state || {});
    const budget = view.daily_model_budget || {};
    $('budget').textContent = budget.limit_usd
      ? `Live-model budget today: ${formatCost(budget.used_usd)} / ${formatCost(budget.limit_usd)} · ${formatCost(budget.remaining_usd)} remaining`
      : 'Live-model budget: —';
    renderTranscript(view);
    renderApprovals(view);
    renderFailures(view);
    renderRuns(view);
    renderFeedback(view);
    updateActionState();
  }

  function populateEvaluationSelects(evaluations) {
    ['baseline-evaluations', 'candidate-evaluations'].forEach((id) => {
      const select = $(id);
      const previous = new Set([...select.selectedOptions].map((option) => option.value));
      select.replaceChildren();
      evaluations.forEach((item) => {
        const option = document.createElement('option');
        option.value = item.evaluation_id || '';
        option.textContent = `${shortId(item.evaluation_id)} · ${item.case_id || 'case'} · ${item.status || 'unknown'} · ${formatCost(item.estimated_cost, item.cost_status)}`;
        option.selected = previous.has(option.value);
        select.append(option);
      });
      select.disabled = !evaluations.length;
    });
  }

  function sourceRefs(candidate) {
    const source =
      candidate.source || candidate.patch || candidate.patch_json || candidate.artifact || {};
    const evaluation = candidate.evaluation || {};
    return {
      sessionId: firstDefined(
        candidate.source_session_id,
        source.source_session_id,
        evaluation.source_session_id,
      ),
      runId: firstDefined(candidate.source_run_id, source.source_run_id, evaluation.source_run_id),
    };
  }

  async function reviewCandidate(candidate) {
    const refs = sourceRefs(candidate);
    if (!refs.sessionId) {
      setStatus(
        'This draft has no source session reference; inspect its evidence before recreating it.',
        true,
      );
      selectTab('improvements', true);
      return;
    }
    await openSourceSession(refs.sessionId);
  }

  async function openSourceSession(sessionId) {
    if (!sessionId) return;
    try {
      saveSessionId(sessionId);
      await refresh();
      selectTab('playground', true);
      $('message').focus();
      setStatus(
        `Source session ${shortId(sessionId)} restored in Playground. Review the transcript, then open Improvements to save expected JSON.`,
      );
    } catch (error) {
      setStatus(`Could not restore source session: ${error.message}`, true);
    }
  }

  async function decideCandidate(candidate, approved) {
    if (candidate.candidate_type === 'regression_case' && approved) {
      await reviewCandidate(candidate);
      return;
    }
    try {
      const endpoint = approved ? 'approve' : 'reject';
      await request(
        `/v1/admin/lab/candidates/${encodeURIComponent(candidate.candidate_id)}/${endpoint}`,
        {
          method: 'POST',
          body: JSON.stringify({ session_id: state.sessionId, note: '' }),
        },
      );
      await refreshHistory();
      setStatus(`Candidate ${approved ? 'approved' : 'rejected'}; Git review remains required.`);
    } catch (error) {
      setStatus(error.message, true);
    }
  }

  function candidateCommit(candidate) {
    const patch = candidate.patch_json || candidate.patch || {};
    const evaluation = candidate.evaluation || {};
    return (
      firstDefined(
        patch.commit,
        patch.candidate_version,
        evaluation.candidate_version,
        candidate.candidate_version,
      ) || ''
    );
  }

  async function recordRelease(candidate, form) {
    const status = form.elements.releaseStatus.value;
    const commit = form.elements.commit.value.trim().toLowerCase();
    const reviewUrl = form.elements.reviewUrl.value.trim();
    if (!/^[0-9a-f]{40}$/.test(commit)) {
      setStatus('Release evidence needs a 40-character commit.', true);
      return;
    }
    if (!/^https:\/\//.test(reviewUrl)) {
      setStatus('Review URL must use HTTPS.', true);
      return;
    }
    const body = {
      session_id: state.sessionId,
      status,
      commit,
      review_url: reviewUrl,
      evidence: { operator_attested: true, synthetic_smoke: 'unverified' },
    };
    if (status === 'deployed') {
      const deploymentUrl = form.elements.deploymentUrl.value.trim();
      const rollbackCommit = form.elements.rollbackCommit.value.trim().toLowerCase();
      if (!/^https:\/\//.test(deploymentUrl) || !/^[0-9a-f]{40}$/.test(rollbackCommit)) {
        setStatus(
          'Deployed evidence needs HTTPS deployment URL and a 40-character rollback commit.',
          true,
        );
        return;
      }
      body.deployment_url = deploymentUrl;
      body.rollback_commit = rollbackCommit;
    }
    try {
      await request(
        `/v1/admin/lab/candidates/${encodeURIComponent(candidate.candidate_id)}/release`,
        {
          method: 'POST',
          body: JSON.stringify(body),
        },
      );
      await refreshHistory();
      setStatus(
        `${status} evidence recorded for the evaluated commit. No Git or deployment action was invoked.`,
      );
    } catch (error) {
      setStatus(error.message, true);
    }
  }

  function appendReleaseForm(row, candidate) {
    const nextStatus =
      candidate.status === 'approved_candidate'
        ? 'merged'
        : candidate.status === 'merged'
          ? 'deployed'
          : null;
    if (!nextStatus) return;
    const form = document.createElement('form');
    form.className = 'release-form';
    const legend = document.createElement('strong');
    legend.textContent = `Record ${nextStatus} evidence`;
    const status = document.createElement('input');
    status.type = 'hidden';
    status.name = 'releaseStatus';
    status.value = nextStatus;
    const commitLabel = document.createElement('label');
    commitLabel.textContent = 'Evaluated commit';
    const commit = document.createElement('input');
    commit.name = 'commit';
    commit.required = true;
    commit.pattern = '[0-9a-fA-F]{40}';
    commit.value = candidateCommit(candidate);
    commit.placeholder = '40-character commit';
    commitLabel.append(commit);
    const reviewLabel = document.createElement('label');
    reviewLabel.textContent = 'Review URL (HTTPS)';
    const reviewUrl = document.createElement('input');
    reviewUrl.name = 'reviewUrl';
    reviewUrl.type = 'url';
    reviewUrl.required = true;
    reviewUrl.placeholder = 'https://…';
    reviewLabel.append(reviewUrl);
    form.append(legend, status, commitLabel, reviewLabel);
    if (nextStatus === 'deployed') {
      const deploymentLabel = document.createElement('label');
      deploymentLabel.textContent = 'Deployment URL (HTTPS)';
      const deploymentUrl = document.createElement('input');
      deploymentUrl.name = 'deploymentUrl';
      deploymentUrl.type = 'url';
      deploymentUrl.required = true;
      deploymentUrl.placeholder = 'https://…';
      deploymentLabel.append(deploymentUrl);
      const rollbackLabel = document.createElement('label');
      rollbackLabel.textContent = 'Rollback commit';
      const rollbackCommit = document.createElement('input');
      rollbackCommit.name = 'rollbackCommit';
      rollbackCommit.required = true;
      rollbackCommit.pattern = '[0-9a-fA-F]{40}';
      rollbackCommit.placeholder = '40-character commit';
      rollbackLabel.append(rollbackCommit);
      form.append(deploymentLabel, rollbackLabel);
    }
    const note = document.createElement('small');
    note.textContent =
      'Operator-attested synthetic smoke evidence is recorded as unverified; this form never runs Git or deploys.';
    const submit = document.createElement('button');
    submit.className = 'button quiet';
    submit.type = 'submit';
    submit.textContent = `Record ${nextStatus}`;
    form.append(note, submit);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      recordRelease(candidate, form);
    });
    row.append(form);
  }

  function renderCandidate(candidate) {
    const row = document.createElement('div');
    row.className = 'history-item candidate-item';
    const heading = document.createElement('strong');
    heading.textContent = `${candidate.title || candidate.case_id || 'Candidate'} · ${candidate.status || 'unknown'}`;
    const meta = document.createElement('span');
    meta.textContent = `${candidate.candidate_type || 'candidate'} · ${candidate.candidate_id || 'id unavailable'}`;
    row.append(heading, meta);
    if (candidate.note) {
      const note = document.createElement('p');
      note.textContent = candidate.note;
      row.append(note);
    }
    const refs = sourceRefs(candidate);
    if (refs.sessionId || refs.runId) {
      const source = document.createElement('small');
      source.textContent = `source session ${shortId(refs.sessionId)}${refs.runId ? ` · run ${shortId(refs.runId)}` : ''}`;
      row.append(source);
    }
    const patch = candidate.patch_json || candidate.patch;
    if (patch) {
      const evidence = document.createElement('details');
      const summary = document.createElement('summary');
      summary.textContent = 'Inspect candidate evidence';
      const payload = document.createElement('pre');
      payload.textContent = safeJson(patch);
      evidence.append(summary, payload);
      row.append(evidence);
    }
    const actions = document.createElement('div');
    actions.className = 'history-actions';
    if (candidate.candidate_type === 'regression_case' && candidate.status === 'draft') {
      const review = document.createElement('button');
      review.className = 'button';
      review.type = 'button';
      review.textContent = 'Review in Playground';
      review.addEventListener('click', () => reviewCandidate(candidate));
      actions.append(review);
      const reject = document.createElement('button');
      reject.className = 'button quiet';
      reject.type = 'button';
      reject.textContent = 'Reject draft';
      reject.addEventListener('click', () => decideCandidate(candidate, false));
      actions.append(reject);
    } else if (candidate.status === 'draft') {
      [
        ['Approve', true],
        ['Reject', false],
      ].forEach(([label, approved]) => {
        const button = document.createElement('button');
        button.className = `button ${approved ? '' : 'quiet'}`;
        button.type = 'button';
        button.textContent = label;
        button.addEventListener('click', () => decideCandidate(candidate, approved));
        actions.append(button);
      });
    }
    if (actions.children.length) row.append(actions);
    appendReleaseForm(row, candidate);
    return row;
  }

  function renderHistory(data) {
    state.history = {
      evaluations: Array.isArray(data.evaluations) ? data.evaluations : [],
      candidates: Array.isArray(data.candidates) ? data.candidates : [],
    };
    const history = $('history');
    history.replaceChildren();
    const evaluations = state.history.evaluations;
    const candidates = state.history.candidates;
    $('overview-history-count').textContent = String(evaluations.length + candidates.length);
    populateEvaluationSelects(evaluations);
    $('history-status').textContent = state.evaluationRunning
      ? 'Evaluation is in progress; persisted case rows refresh every 2 seconds.'
      : 'Loaded from the authenticated server session.';
    if (!evaluations.length && !candidates.length) {
      history.textContent = 'No persisted evaluation or improvement records yet.';
      renderCandidates();
      return;
    }
    if (evaluations.length) {
      const heading = document.createElement('h3');
      heading.textContent = 'Evaluations';
      history.append(heading);
      evaluations.forEach((item) => {
        const row = document.createElement('div');
        row.className = 'history-item';
        const title = document.createElement('strong');
        title.textContent = `${item.case_id || 'case'} · ${item.status || 'unknown'}`;
        const meta = document.createElement('span');
        meta.textContent = `${item.suite_id || 'suite'} · ${item.mode || 'mode'} · hard checks ${item.hard_passed ? 'passed' : 'failed'} · quality ${item.quality_score ?? '—'} · ${formatCost(item.estimated_cost, item.cost_status)}`;
        const time = document.createElement('small');
        time.textContent = `${shortId(item.evaluation_id)} · ${formatTime(item.created_at)} · ${item.candidate_version || 'version unavailable'}`;
        row.append(title, meta, time);
        history.append(row);
      });
    }
    if (candidates.length) {
      const heading = document.createElement('h3');
      heading.textContent = 'Improvement candidates';
      history.append(heading);
      candidates.forEach((candidate) => history.append(renderCandidate(candidate)));
    }
    renderCandidates();
  }

  function renderCandidates() {
    const target = $('improvement-candidates');
    target.replaceChildren();
    const candidates = state.history.candidates;
    if (!candidates.length) {
      target.textContent = 'No candidates yet. Negative feedback may create a draft for review.';
      return;
    }
    candidates.forEach((candidate) => target.append(renderCandidate(candidate)));
  }

  async function refreshHistory() {
    if (!state.sessionId) {
      $('history-status').textContent = 'Start a synthetic session to load persisted history.';
      return;
    }
    try {
      const data = await request(
        `/v1/admin/lab/history?session_id=${encodeURIComponent(state.sessionId)}`,
      );
      renderHistory(data);
      $('history').classList.remove('is-error');
    } catch (error) {
      $('history-status').textContent = `History unavailable: ${error.message}`;
      $('history').textContent = 'The session view is available; history could not be loaded.';
      $('history').classList.add('is-error');
    }
  }

  async function pollHistoryDuringEvaluation(control) {
    while (!control.done) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      if (control.done) return;
      await refreshHistory();
    }
  }

  async function refresh() {
    if (!state.sessionId) return;
    const view = await request(`/v1/admin/lab/sessions/${encodeURIComponent(state.sessionId)}`);
    render(view);
    await refreshHistory();
  }

  async function poll(statusUrl) {
    state.polling = true;
    updateActionState();
    try {
      for (let index = 0; index < 90; index += 1) {
        const job = await request(statusUrl);
        const done = !['pending', 'running'].includes(job.status);
        setStatus(
          `Worker status: ${job.status}${job.stage ? ` · ${job.stage}` : ''}`,
          job.status === 'failed',
        );
        if (done) {
          await refresh();
          return;
        }
        await new Promise((resolve) => setTimeout(resolve, 800));
      }
      setStatus('The durable job is still running; refresh to continue watching.', true);
    } finally {
      state.polling = false;
      updateActionState();
    }
  }

  async function create(mode = $('mode').value) {
    try {
      setStatus('Creating synthetic session…');
      const result = await request('/v1/admin/lab/sessions', {
        method: 'POST',
        body: JSON.stringify({ mode }),
      });
      saveSessionId(result.session_id);
      state.evalResult = null;
      state.evalDetails.clear();
      await refresh();
      $('mode').value = result.mode || mode;
      setStatus(`Ready in ${result.mode || mode} mode. No channel delivery is enabled.`);
    } catch (error) {
      setStatus(error.message, true);
    }
  }

  function renderCaseSelection(suite) {
    const selection = $('case-selection');
    selection.replaceChildren();
    if (!suite || !(suite.cases || []).length) {
      selection.textContent = 'No cases are available for this suite.';
      return;
    }
    suite.cases.forEach((item, index) => {
      const wrapper = document.createElement('label');
      wrapper.className = 'case-option';
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.name = 'case_ids';
      input.value = item.case_id;
      input.checked = true;
      input.id = `case-${index}`;
      const text = document.createElement('span');
      text.textContent = `${item.title || item.case_id} · ${item.case_id}`;
      wrapper.append(input, text);
      selection.append(wrapper);
    });
  }

  async function loadSuites() {
    try {
      const result = await request('/v1/admin/lab/suites');
      state.suiteResult = result;
      const suites = result.suites || [];
      const suiteSelect = $('suite-id');
      suiteSelect.replaceChildren();
      suites.forEach((suite) => {
        const option = document.createElement('option');
        option.value = suite.suite_id;
        option.textContent = `${suite.title || suite.suite_id} · ${suite.case_count || 0} cases`;
        suiteSelect.append(option);
      });
      renderCaseSelection(suites[0]);
      const health = result.judge?.health;
      const judge = result.judge?.model || 'configured judge';
      $('suite-health').textContent = suites.length
        ? `${suites.length} suite${suites.length === 1 ? '' : 's'} · ${judge} · ${health?.model_available ? 'judge available' : 'judge unavailable or not checked'}`
        : 'No evaluation suite is available.';
      if (result.cloud_budget) {
        const budget = result.cloud_budget;
        $('evaluation-budget').textContent =
          `Evaluation budget ledger · used ${formatCost(budget.used_usd)} · reserved ${formatCost(budget.reserved_usd)} · remaining ${formatCost(budget.remaining_usd)} · limit ${formatCost(budget.limit_usd)}`;
      } else {
        $('evaluation-budget').textContent = 'Evaluation budget ledger unavailable.';
      }
    } catch (error) {
      $('suite-health').textContent = error.message;
    }
  }

  function selectedCaseIds() {
    return [...document.querySelectorAll('#case-selection input[name="case_ids"]:checked')].map(
      (input) => input.value,
    );
  }

  function selectedValues(id) {
    return [...$(id).selectedOptions].map((option) => option.value).filter(Boolean);
  }

  async function hydrateEvaluationDetails(result) {
    const evaluationIds = (result.evaluations || [])
      .map((item) => item.evaluation_id)
      .filter(Boolean);
    const sessionId = state.sessionId;
    await Promise.all(
      evaluationIds.map(async (evaluationId) => {
        if (state.evalDetails.has(evaluationId)) return;
        try {
          const detail = await request(
            `/v1/admin/lab/evaluations/${encodeURIComponent(evaluationId)}?session_id=${encodeURIComponent(sessionId)}`,
          );
          state.evalDetails.set(evaluationId, detail);
        } catch (_error) {
          // The summary remains useful when an older server lacks detail records.
        }
      }),
    );
    renderEvaluation();
  }

  function renderEvaluationActions() {
    const actions = $('evaluation-actions');
    actions.replaceChildren();
    (state.evalResult?.evaluations || []).forEach((evaluation) => {
      const row = document.createElement('div');
      row.className = 'evaluation-action';
      const label = document.createElement('span');
      label.textContent = `${evaluation.case_id || 'case'} · ${evaluation.status || 'unknown'}`;
      row.append(label);
      const review = document.createElement('button');
      review.className = 'button quiet';
      review.type = 'button';
      review.textContent = 'Review regression form';
      review.addEventListener('click', () => {
        selectTab('improvements', true);
        $('expected').focus();
        setStatus('Review the playground transcript and expected JSON before saving a regression.');
      });
      row.append(review);
      actions.append(row);
    });
  }

  function reportSourceSessionId(detail) {
    const report = detail?.report || {};
    const provenance = detail?.provenance || {};
    return firstDefined(
      detail?.source_session_id,
      report.source_session_id,
      provenance.source_session_id,
    );
  }

  function shortText(value, limit = 96) {
    const text = value == null ? '' : String(value).replace(/\s+/g, ' ').trim();
    if (!text) return 'No input recorded';
    return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
  }

  function routeText(observation) {
    const route = firstDefined(
      observation?.route_decision,
      observation?.routing_decision,
      observation?.route,
    );
    if (!route) return 'Not recorded';
    if (typeof route === 'string') return route;
    if (typeof route === 'object') {
      const label = [route.route, route.handler].filter(Boolean).join(' · ');
      return label || safeJson(route);
    }
    return String(route);
  }

  function appendObservationField(parent, label, value, className = '') {
    const field = document.createElement('div');
    field.className = `observation-field${className ? ` ${className}` : ''}`;
    const labelNode = document.createElement('dt');
    labelNode.textContent = label;
    const valueNode = document.createElement('dd');
    valueNode.textContent = value == null || value === '' ? 'Not recorded' : String(value);
    field.append(labelNode, valueNode);
    parent.append(field);
  }

  function appendJsonDetails(parent, label, value) {
    const details = document.createElement('details');
    details.className = 'observation-json';
    const summary = document.createElement('summary');
    const count = Array.isArray(value) ? ` (${value.length})` : '';
    summary.textContent = `${label}${count}`;
    const pre = document.createElement('pre');
    pre.textContent = value == null ? 'Not recorded' : safeJson(value);
    details.append(summary, pre);
    parent.append(details);
  }

  function observationHardChecks(detail, observation, index) {
    if (Array.isArray(observation?.hard_checks)) return observation.hard_checks;
    const report = detail?.report || {};
    const checks =
      [detail?.hard_checks, report.hard_checks, detail?.checks, report.checks].find((item) =>
        Array.isArray(item),
      ) || [];
    const turn = observation?.turn || index + 1;
    const prefix = `turn.${turn}.`;
    return checks.filter((check) => String(check?.rule_id || '').startsWith(prefix));
  }

  function appendHardChecks(parent, checks) {
    const section = document.createElement('div');
    section.className = 'observation-checks';
    const heading = document.createElement('strong');
    heading.textContent = 'Hard checks';
    section.append(heading);
    if (!checks.length) {
      const note = document.createElement('p');
      note.textContent = 'No turn-specific hard checks recorded.';
      section.append(note);
      parent.append(section);
      return;
    }
    const list = document.createElement('ul');
    checks.forEach((check) => {
      const item = document.createElement('li');
      item.append(
        badge(
          check?.passed === true ? 'passed' : 'failed',
          check?.passed === true ? 'passed' : 'failed',
        ),
        document.createTextNode(` ${check?.message || check?.rule_id || 'Hard check'}`),
      );
      list.append(item);
    });
    section.append(list);
    parent.append(section);
  }

  function renderObservation(detail, observation, index) {
    const turn = observation?.turn || index + 1;
    const input = firstDefined(observation?.input, observation?.text);
    const response = firstDefined(observation?.response, observation?.reply);
    const route = routeText(observation);
    const toolCalls = Array.isArray(observation?.tool_calls) ? observation.tool_calls : [];
    const details = document.createElement('details');
    details.className = 'observation';
    const summary = document.createElement('summary');
    const summaryText = document.createElement('span');
    summaryText.textContent = `Turn ${turn} · ${shortText(input)}`;
    const summaryMeta = document.createElement('span');
    summaryMeta.className = 'observation-summary-meta';
    summaryMeta.textContent = `${route} · ${toolCalls.length} tool call${toolCalls.length === 1 ? '' : 's'}`;
    summary.append(summaryText, summaryMeta);

    const content = document.createElement('div');
    content.className = 'observation-content';
    const facts = document.createElement('dl');
    facts.className = 'observation-facts';
    appendObservationField(facts, 'Input', input, 'observation-text');
    appendObservationField(facts, 'Response', response, 'observation-text');
    appendObservationField(facts, 'Route', route);
    appendObservationField(facts, 'Process', observation?.process_status || 'Not recorded');
    content.append(facts);
    appendHardChecks(content, observationHardChecks(detail, observation, index));

    const jsonGrid = document.createElement('div');
    jsonGrid.className = 'observation-json-grid';
    appendJsonDetails(
      jsonGrid,
      'State before',
      firstDefined(observation?.state_before, observation?.before_state, {}),
    );
    appendJsonDetails(jsonGrid, 'State diff', observation?.state_diff || {});
    appendJsonDetails(jsonGrid, 'Tool calls', toolCalls);
    content.append(jsonGrid);
    details.append(summary, content);
    return details;
  }

  function evaluationEvidenceId(detail) {
    return `evaluation-case-${String(detail?.evaluation_id || detail?.case_id || 'case').replace(
      /[^A-Za-z0-9_-]/g,
      '-',
    )}`;
  }

  function renderEvaluationEvidence(detail) {
    const report = detail?.report || {};
    const observations = Array.isArray(report.observations) ? report.observations : [];
    const article = document.createElement('article');
    article.className = 'evaluation-case';
    article.id = evaluationEvidenceId(detail);
    const heading = document.createElement('div');
    heading.className = 'evaluation-case-heading';
    const title = document.createElement('h3');
    title.textContent = `${detail.case_id || report.case_id || 'Case'} · per-turn evidence`;
    const meta = document.createElement('div');
    meta.className = 'evaluation-case-meta';
    meta.append(
      badge(detail.status || report.status || 'unknown', detail.status || report.status),
      document.createTextNode(
        `hard checks ${detail.hard_passed === true || report.hard_passed === true ? 'passed' : 'failed'} · ${observations.length} observation${observations.length === 1 ? '' : 's'}`,
      ),
    );
    heading.append(title, meta);
    article.append(heading);

    const sourceSessionId = reportSourceSessionId(detail);
    if (sourceSessionId) {
      const source = document.createElement('a');
      source.className = 'button quiet source-session-link';
      source.href = '#panel-playground';
      source.textContent = `Review source session ${shortId(sourceSessionId)} in Playground`;
      source.addEventListener('click', (event) => {
        event.preventDefault();
        openSourceSession(sourceSessionId);
      });
      article.append(source);
    }

    const timeline = document.createElement('div');
    timeline.className = 'observation-list';
    if (!observations.length) {
      timeline.textContent = 'No per-turn observation trace was returned for this case.';
    } else {
      observations.forEach((observation, index) => {
        timeline.append(renderObservation(detail, observation, index));
      });
    }
    article.append(timeline);
    return article;
  }

  function renderEvaluation() {
    const summary = $('evaluation-summary');
    const failures = $('evaluation-failures');
    const evidence = $('evaluation-evidence');
    const result = state.evalResult;
    summary.replaceChildren();
    failures.replaceChildren();
    evidence.replaceChildren();
    if (!result) {
      summary.textContent = 'No evaluation run yet.';
      failures.textContent = 'No evaluation failures.';
      evidence.textContent = 'No per-turn evidence yet.';
      $('evaluation').textContent = 'No evaluation run yet.';
      $('evaluation-actions').replaceChildren();
      return;
    }
    const evaluations = result.evaluations || [];
    const resultCost = Object.prototype.hasOwnProperty.call(result, 'estimated_cost')
      ? result.estimated_cost
      : firstDefined(result.total_cost, result.cost);
    const resultCostStatus = firstDefined(result.cost_status, result.report?.cost_status);
    const detailedEvaluations = evaluations.map((item) => ({
      ...item,
      ...(state.evalDetails.get(item.evaluation_id) || {}),
    }));
    const aggregateCost =
      resultCost !== null && resultCost !== undefined && resultCost !== ''
        ? formatCost(resultCost, resultCostStatus)
        : summarizedCost(detailedEvaluations);
    const metadata = document.createElement('div');
    metadata.className = 'result-summary-line';
    metadata.append(
      badge(result.status || 'unknown', result.status),
      document.createTextNode(
        `${evaluations.length} case${evaluations.length === 1 ? '' : 's'} · execution ${result.execution_mode || 'mock'} · judge ${result.judge_mode || 'none'} · purpose ${result.purpose || 'regression'} · cost ${aggregateCost}`,
      ),
    );
    summary.append(metadata);
    if (!evaluations.length) {
      failures.textContent = 'No case results returned.';
    } else {
      let failureCount = 0;
      evaluations.forEach((item) => {
        const detail = { ...item, ...(state.evalDetails.get(item.evaluation_id) || {}) };
        const messages = failureMessages(detail);
        if (detail.status !== 'passed' || messages.length) {
          failureCount += 1;
          const card = document.createElement('div');
          card.className = detail.status === 'failed' ? 'failure' : 'review-warning';
          const heading = document.createElement('strong');
          heading.textContent = `${detail.case_id || 'case'} · ${detail.status || 'unknown'} · hard checks ${detail.hard_passed ? 'passed' : 'failed'} · ${formatCost(detail.estimated_cost, detail.cost_status)}`;
          card.append(heading);
          if (messages.length) {
            const list = document.createElement('ul');
            messages.forEach((message) => {
              const entry = document.createElement('li');
              entry.textContent = message;
              list.append(entry);
            });
            card.append(list);
          } else {
            const note = document.createElement('p');
            note.textContent =
              detail.status === 'blocked'
                ? 'Evaluation was blocked before semantic review.'
                : 'No failure detail was returned.';
            card.append(note);
          }
          const evidenceLink = document.createElement('a');
          evidenceLink.className = 'evidence-link';
          evidenceLink.href = `#${evaluationEvidenceId(detail)}`;
          evidenceLink.textContent = 'View per-turn evidence';
          card.append(evidenceLink);
          failures.append(card);
        }
      });
      if (!failureCount)
        failures.textContent = `No failures returned. Total evaluation cost: ${aggregateCost}.`;
    }
    detailedEvaluations.forEach((detail) => evidence.append(renderEvaluationEvidence(detail)));
    $('evaluation').textContent = safeJson(result);
    renderEvaluationActions();
  }

  async function runEvaluation() {
    if (!state.sessionId) await create($('execution-mode').value);
    if (!state.sessionId) return;
    const caseIds = selectedCaseIds();
    if (!caseIds.length) {
      setStatus('Select at least one evaluation case.', true);
      selectTab('evaluations', true);
      return;
    }
    state.evaluationRunning = true;
    updateActionState();
    const historyControl = { done: false };
    const historyWatcher = pollHistoryDuringEvaluation(historyControl);
    const calibrationId = $('regression-calibration-id').value.trim() || null;
    const body = {
      session_id: state.sessionId,
      suite_id: $('suite-id').value || 'traveler-protected',
      case_ids: caseIds,
      execution_mode: $('execution-mode').value,
      judge_mode: $('judge-mode').value,
      purpose: $('purpose').value,
      calibration_id: calibrationId,
    };
    try {
      setStatus(
        'Regression suite is running; persisted case rows will appear in Overview as they finish.',
      );
      const result = await request('/v1/admin/lab/evaluations', {
        method: 'POST',
        body: JSON.stringify(body),
      });
      state.evalResult = result;
      state.evalDetails.clear();
      renderEvaluation();
      await hydrateEvaluationDetails(result);
      await refreshHistory();
      setStatus(
        `Evaluation finished: ${result.status || 'unknown'}. Hard checks remain authoritative.`,
      );
    } catch (error) {
      setStatus(error.message, true);
    } finally {
      historyControl.done = true;
      await historyWatcher;
      state.evaluationRunning = false;
      updateActionState();
    }
  }

  async function runCalibration() {
    if (!state.sessionId) await create('mock');
    const examples = state.calibrationExamples;
    if (!state.sessionId || !examples) {
      setOutput('calibration-result', 'Choose a reviewed examples JSON file first.', true);
      return;
    }
    const datasetVersion = $('calibration-dataset-version').value.trim();
    if (!datasetVersion) {
      setOutput('calibration-result', 'Enter a dataset version.', true);
      return;
    }
    state.evaluationRunning = true;
    updateActionState();
    try {
      setStatus('Running reviewed calibration…');
      const result = await request('/v1/admin/lab/calibration', {
        method: 'POST',
        body: JSON.stringify({
          session_id: state.sessionId,
          examples,
          dataset_version: datasetVersion,
        }),
      });
      const calibrationId = result.calibration_id || result.evaluation_id;
      if (calibrationId) {
        $('calibration-id').value = calibrationId;
        $('regression-calibration-id').value = calibrationId;
      }
      setOutput(
        'calibration-result',
        `${result.status || 'completed'}${calibrationId ? ` · calibration ${calibrationId}` : ''}`,
      );
      await refreshHistory();
      setStatus(`Calibration finished: ${result.status || 'unknown'}.`);
    } catch (error) {
      setOutput('calibration-result', error.message, true);
      setStatus(error.message, true);
    } finally {
      state.evaluationRunning = false;
      updateActionState();
    }
  }

  async function runComparison() {
    if (!state.sessionId) await create('mock');
    if (!state.sessionId) return;
    const baselineIds = selectedValues('baseline-evaluations');
    const candidateIds = selectedValues('candidate-evaluations');
    const calibrationId = $('calibration-id').value.trim();
    if (!baselineIds.length || !candidateIds.length || !calibrationId) {
      setOutput(
        'comparison-result',
        'Select baseline and candidate evaluations and enter a calibration ID.',
        true,
      );
      return;
    }
    state.evaluationRunning = true;
    updateActionState();
    try {
      setStatus('Running blinded comparison…');
      const result = await request('/v1/admin/lab/comparison', {
        method: 'POST',
        body: JSON.stringify({
          session_id: state.sessionId,
          baseline_ids: baselineIds,
          candidate_ids: candidateIds,
          calibration_id: calibrationId,
        }),
      });
      setOutput(
        'comparison-result',
        `${result.status || 'completed'}${result.candidate_id ? ` · candidate ${result.candidate_id}` : ''}`,
      );
      await refreshHistory();
      setStatus(`Comparison finished: ${result.status || 'unknown'}.`);
    } catch (error) {
      setOutput('comparison-result', error.message, true);
      setStatus(error.message, true);
    } finally {
      state.evaluationRunning = false;
      updateActionState();
    }
  }

  async function decide(approvalId, approved) {
    try {
      setStatus('Recording simulated decision…');
      const result = await request(
        `/v1/admin/lab/sessions/${state.sessionId}/approvals/${encodeURIComponent(approvalId)}`,
        {
          method: 'POST',
          body: JSON.stringify({ approved, response: '' }),
        },
      );
      if (result.worker_trigger?.status === 'failed') {
        await request(
          `/v1/admin/lab/jobs/${result.work_id}/trigger?session_id=${encodeURIComponent(state.sessionId)}`,
          { method: 'POST' },
        );
      }
      if (result.status_url) await poll(result.status_url);
      else await refresh();
    } catch (error) {
      setStatus(error.message, true);
    }
  }

  async function giveFeedback(runId) {
    const correction = window.prompt('Correction note (optional):', '') ?? '';
    const helpful = window.confirm('Was this response helpful?');
    try {
      await request(`/v1/admin/lab/sessions/${state.sessionId}/feedback`, {
        method: 'POST',
        body: JSON.stringify({ run_id: runId, helpful, correction: correction || null }),
      });
      await refresh();
      setStatus(
        helpful
          ? 'Helpful feedback recorded.'
          : 'Negative feedback recorded as a draft regression candidate for review.',
      );
      selectTab('improvements');
    } catch (error) {
      setStatus(error.message, true);
    }
  }

  async function saveRegression() {
    if (!state.sessionId) {
      setOutput('export-note', 'Start or restore a playground session first.', true);
      return;
    }
    let expected;
    try {
      expected = $('expected').value.trim() ? JSON.parse($('expected').value) : {};
    } catch (_error) {
      setOutput('export-note', 'Expected JSON is not valid JSON.', true);
      return;
    }
    if (!expected || Array.isArray(expected) || typeof expected !== 'object') {
      setOutput('export-note', 'Expected JSON must be an object.', true);
      return;
    }
    if (!$('reviewed').checked) {
      setOutput('export-note', 'Review the expected behavior before saving a regression.', true);
      return;
    }
    try {
      setStatus('Saving reviewed regression artifact…');
      const result = await request('/v1/admin/lab/regression', {
        method: 'POST',
        body: JSON.stringify({
          session_id: state.sessionId,
          expected,
          note: $('regression-note').value.trim(),
          reviewed: true,
        }),
      });
      setOutput(
        'export-note',
        `Saved ${result.status || 'reviewed regression'}${result.candidate_id ? ` · candidate ${result.candidate_id}` : ''}. Git review is still required.`,
      );
      await refreshHistory();
      setStatus(
        'Reviewed regression recorded from the playground; add the returned artifact to Git deliberately.',
      );
    } catch (error) {
      setOutput('export-note', error.message, true);
      setStatus(error.message, true);
    }
  }

  async function loadCalibrationFile(event) {
    const file = event.target.files?.[0];
    state.calibrationExamples = null;
    $('calibration-file-status').classList.remove('is-error');
    if (!file) {
      $('calibration-file-status').textContent = 'No file selected.';
      return;
    }
    try {
      const parsed = JSON.parse(await file.text());
      const examples = Array.isArray(parsed) ? parsed : parsed.examples;
      if (!Array.isArray(examples) || examples.length !== 40)
        throw new Error('Upload exactly 40 examples.');
      if (examples.some((example) => example?.reviewed !== true))
        throw new Error('Every calibration example must have reviewed: true.');
      state.calibrationExamples = examples;
      $('calibration-file-status').textContent =
        `${file.name} · ${examples.length} reviewed examples loaded.`;
    } catch (error) {
      $('calibration-file-status').textContent = error.message;
      $('calibration-file-status').classList.add('is-error');
    }
  }

  assertDomContract();
  $('new-session').addEventListener('click', () => create());
  $('run-evaluation').addEventListener('click', runEvaluation);
  $('run-calibration').addEventListener('click', runCalibration);
  $('run-comparison').addEventListener('click', runComparison);
  $('refresh-history').addEventListener('click', refreshHistory);
  $('export').addEventListener('click', saveRegression);
  $('calibration-file').addEventListener('change', loadCalibrationFile);
  $('suite-id').addEventListener('change', () => {
    const suite = (state.suiteResult?.suites || []).find(
      (item) => item.suite_id === $('suite-id').value,
    );
    renderCaseSelection(suite);
  });
  $('reset-session').addEventListener('click', async () => {
    try {
      const result = await request(
        `/v1/admin/lab/sessions/${encodeURIComponent(state.sessionId)}/reset`,
        { method: 'POST' },
      );
      saveSessionId(result.session_id);
      state.evalResult = null;
      state.evalDetails.clear();
      await refresh();
      setStatus('Reset complete: this is a new isolated synthetic session.');
    } catch (error) {
      setStatus(error.message, true);
    }
  });
  $('message-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const text = $('message').value.trim();
    if (!text || !state.sessionId || state.polling) return;
    $('message').value = '';
    try {
      const result = await request(
        `/v1/admin/lab/sessions/${encodeURIComponent(state.sessionId)}/messages`,
        {
          method: 'POST',
          body: JSON.stringify({ text }),
        },
      );
      if (result.worker_trigger?.status === 'failed') {
        setStatus('Worker start failed; retrying the durable job…', true);
        await request(
          `/v1/admin/lab/jobs/${result.work_id}/trigger?session_id=${encodeURIComponent(state.sessionId)}`,
          { method: 'POST' },
        );
      } else {
        setStatus('Queued on the durable inbox…');
      }
      await poll(result.status_url);
    } catch (error) {
      setStatus(error.message, true);
    }
  });

  async function start() {
    setupTabs();
    selectTab('overview');
    const suitePromise = loadSuites();
    if (state.sessionId) {
      try {
        await refresh();
        setStatus(`Restored synthetic session ${shortId(state.sessionId)}.`);
      } catch (_error) {
        clearSessionId();
        await create($('mode').value);
      }
    } else {
      await create($('mode').value);
    }
    await suitePromise;
    updateActionState();
  }

  start();
})();
