(() => {
  const $ = (id) => document.getElementById(id);
  const base = '/v1/admin/lab';
  const state = {
    member: null,
    csrf: null,
    status: null,
    run: null,
    scope: 'mine',
    tab: 'messages',
    session: null,
    busy: false,
    selection: 0,
    artifacts: [],
    cases: [],
    caseId: '',
    downloadUrls: [],
    timer: null,
  };
  const text = (value) =>
    value == null
      ? 'Unknown'
      : typeof value === 'object'
        ? JSON.stringify(value, null, 2)
        : String(value);
  function node(tag, content, className) {
    const element = document.createElement(tag);
    if (content != null) element.textContent = text(content);
    if (className) element.className = className;
    return element;
  }
  function notice(message, error = false) {
    $('page-status').textContent = message;
    $('page-status').classList.toggle('is-error', error);
  }
  async function request(path, body) {
    const headers = { Accept: 'application/json' };
    if (body !== undefined) {
      if (!state.csrf) throw new Error('Your session needs to be refreshed before making changes.');
      headers['Content-Type'] = 'application/json';
      headers['X-CSRF-Token'] = state.csrf;
    }
    const response = await fetch(base + path, {
      credentials: 'same-origin',
      method: body === undefined ? 'GET' : 'POST',
      headers,
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    if (response.status === 401) {
      location.assign('/admin/lab/login');
      throw new Error('Sign in to continue.');
    }
    const raw = await response.text();
    let data;
    try {
      data = raw ? JSON.parse(raw) : {};
    } catch {
      data = raw;
    }
    if (!response.ok)
      throw new Error(
        typeof data?.detail === 'string' ? data.detail : `Request failed (${response.status})`,
      );
    return data;
  }
  function runPath(run = state.run) {
    return `/runs/${encodeURIComponent(run.id)}`;
  }
  function isOwner() {
    return state.member?.role === 'owner';
  }
  function ownRun() {
    return state.run && state.run.owner_id === state.member?.id;
  }
  function liveAllowed() {
    return (
      state.status?.live_available === true &&
      state.status?.budget?.blocked === false &&
      state.status?.admission?.blocked !== true
    );
  }
  function updateControls() {
    const live = $('execution-mode').value === 'live';
    const blocked =
      !state.status ||
      !state.csrf ||
      state.busy ||
      (live && (!liveAllowed() || !$('confirm-live').checked));
    $('run-plan').disabled = blocked;
    $('run-repair').disabled = blocked;
    $('confirmation-label').hidden = !live;
    $('confirm-live').disabled = state.busy || !liveAllowed();
    $('run-model').disabled = state.busy || !live || !$('run-model').options.length;
    $('execution-mode').disabled = state.busy;
    $('mode-note').textContent = live
      ? 'Live runs require confirmation for each submission.'
      : 'Offline uses fixture providers. It does not verify live provider behavior.';
    const generated =
      document.querySelector('[name="repair-source"]:checked').value === 'generated';
    $('generated-controls').hidden = !generated;
    $('case-count').disabled = !generated || state.busy;
    $('case-seed').disabled = !generated || state.busy;
    $('repair-note').textContent = generated
      ? 'Runs a reproducible generated batch within the workspace case limit.'
      : 'Runs the fixed repair case once.';
  }
  function dollars(value) {
    return value === null || value === undefined || value === '' || !Number.isFinite(Number(value))
      ? 'Unknown'
      : `$${Number(value).toFixed(2)}`;
  }
  function renderStatus() {
    const data = state.status;
    $('workspace-name').textContent = data.workspace?.name || 'Private workspace';
    $('environment').textContent = data.environment || 'Environment unknown';
    $('service-details').textContent =
      `${data.service || 'Service unknown'} / ${data.revision || 'Revision unknown'}`;
    $('member-label').textContent = `${state.member.email} · ${state.member.role}`;
    $('availability').textContent =
      data.live_available !== true
        ? 'Live model not configured'
        : data.budget?.blocked === true
          ? 'Live runs blocked: daily provider budget exhausted'
          : data.admission?.blocked === true
            ? 'Live runs blocked: run admission capacity exhausted'
            : data.budget?.blocked !== false
              ? 'Live budget availability unknown'
              : 'Live model configured';
    const facts = [
      ['Daily provider budget remaining', dollars(data.budget?.remaining_usd)],
      [
        'Daily provider cost / limit',
        `${dollars(data.budget?.used_usd)} / ${dollars(data.budget?.limit_usd)}`,
      ],
      ['Outstanding provider holds', dollars(data.budget?.reserved_usd)],
      [
        'Wall clock limit',
        data.limits?.wall_clock_seconds == null ? 'Unknown' : `${data.limits.wall_clock_seconds}s`,
      ],
      [
        'Tool / model calls',
        `${text(data.limits?.max_tool_calls)} / ${text(data.limits?.max_model_calls)}`,
      ],
      ['Maximum cases', data.limits?.max_cases],
      ['Default model', data.model],
    ];
    if (data.admission)
      facts.push(
        ['Run admission remaining', dollars(data.admission.remaining_usd)],
        [
          'Run admission reserved / limit',
          `${dollars(data.admission.reserved_usd)} / ${dollars(data.admission.limit_usd)}`,
        ],
      );
    $('execution-facts').replaceChildren(
      ...facts.map(([label, value]) => {
        const fact = node('div');
        fact.append(node('dt', label), node('dd', text(value)));
        return fact;
      }),
    );
    const previous = $('run-model').value;
    const models = Array.isArray(data.models) ? data.models : Object.keys(data.models || {});
    const names = [
      ...new Set(
        [
          data.model,
          ...models.map((model) =>
            typeof model === 'string' ? model : model.id || model.model || model.name,
          ),
        ].filter(Boolean),
      ),
    ];
    for (const id of ['run-model', 'settings-model']) {
      $(id).replaceChildren(
        ...names.map((name) => {
          const option = node('option', name);
          option.value = name;
          return option;
        }),
      );
      $(id).value =
        id === 'run-model' && names.includes(previous) ? previous : data.model || names[0] || '';
    }
    if (Number.isInteger(data.limits?.max_cases)) $('case-count').max = data.limits.max_cases;
    for (const id of ['owner-link', 'team-settings']) $(id).hidden = !isOwner();
    $('email-status').textContent = data.email_available
      ? 'Email delivery configured.'
      : 'Email delivery is not configured. Invitations and password reset delivery are unavailable.';
    $('invite-member').disabled = !data.email_available;
    $('logout').disabled = false;
    updateControls();
  }
  async function refreshStatus() {
    state.status = await request('/status');
    renderStatus();
  }
  async function loadRuns() {
    const scope = state.scope;
    const data = await request(`/runs?scope=${scope}`);
    if (scope !== state.scope) return;
    const runs = Array.isArray(data.runs) ? data.runs : [];
    $('runs-title').textContent = scope === 'mine' ? 'Personal Runs' : 'Team Runs';
    $('runs-empty').hidden = runs.length > 0;
    $('runs-empty').textContent =
      scope === 'mine'
        ? 'No personal runs yet. Start a plan or repair above.'
        : 'No runs shared with the team yet.';
    $('run-list').replaceChildren(
      ...runs.map((run) => {
        const row = node('tr');
        const name = node('td');
        const button = node('button', `${run.kind || 'Run'} · ${run.id}`, 'lab-table-link');
        button.addEventListener('click', () => safely(() => openRun(run.id, true)));
        name.append(button);
        const date = new Date(run.created_at);
        row.append(
          name,
          node('td', run.status || 'Unknown'),
          node('td', `${run.mode || 'Unknown'} / ${run.model || 'Not recorded'}`),
          node('td', run.visibility || 'Unknown'),
          node('td', Number.isNaN(date.getTime()) ? 'Unknown' : date.toLocaleString()),
        );
        return row;
      }),
    );
  }
  async function safely(action) {
    try {
      await action();
    } catch (error) {
      notice(error.message, true);
    }
  }
  async function submitRun(kind) {
    if (state.busy) return;
    const mode = $('execution-mode').value;
    if (mode === 'live' && (!liveAllowed() || !$('confirm-live').checked))
      throw new Error('Live execution requires available budget and explicit confirmation.');
    const message = $('plan-message').value.trim();
    if (kind === 'planning' && !message) throw new Error('Enter a trip request.');
    const generated = kind === 'batch';
    const count = generated ? Number($('case-count').value) : 1;
    const seed = generated ? Number($('case-seed').value) : 7;
    if (
      !Number.isSafeInteger(count) ||
      count < 1 ||
      (state.status.limits?.max_cases != null && count > state.status.limits.max_cases) ||
      !Number.isSafeInteger(seed)
    )
      throw new Error('Use an integer seed and a case count within the workspace limit.');
    const body = {
      kind,
      mode,
      confirm_live: mode === 'live',
      message: kind === 'planning' ? message : 'Repair the reference trip',
      seed,
      count,
    };
    if (mode === 'live' && $('run-model').value) body.model = $('run-model').value;
    if (kind === 'planning' && state.session) body.session_id = state.session;
    state.busy = true;
    updateControls();
    try {
      const data = await request('/runs', body);
      if (!data.run?.id)
        throw new Error('The server did not return a run ID. Refresh Runs before trying again.');
      $('confirm-live').checked = false;
      notice('Run submitted. Execution and evidence will update below.');
      await openRun(data.run.id, true);
      await loadRuns();
      await refreshStatus();
    } finally {
      state.busy = false;
      updateControls();
    }
  }
  function artifactEntries(run) {
    const artifacts = run.artifacts || {};
    if (Array.isArray(artifacts))
      return artifacts
        .filter(Boolean)
        .map((entry) =>
          typeof entry === 'string' ? { name: entry } : { ...entry, name: String(entry.name) },
        );
    return Object.entries(artifacts).flatMap(([name, data]) => {
      if (name === 'files' && data && typeof data === 'object')
        return Object.entries(data).map(([file, content]) => ({ name: file, data: content }));
      if (data && typeof data === 'object' && (data.url || data.path) && data.name)
        return [{ ...data, name: String(data.name) }];
      return [{ name, data }];
    });
  }
  async function openRun(id, scroll = false) {
    clearTimeout(state.timer);
    const selection = ++state.selection;
    const { run } = await request(`/runs/${encodeURIComponent(id)}`);
    if (selection !== state.selection) return;
    if (!run?.id) throw new Error('Run data is unavailable.');
    if (state.run?.id !== run.id) state.caseId = '';
    state.run = run;
    if (scroll) {
      const url = new URL(location.href);
      if (url.searchParams.get('run') !== run.id) {
        url.searchParams.set('run', run.id);
        history.pushState(null, '', url);
      }
    }
    state.artifacts = artifactEntries(run);
    renderRun();
    renderArtifacts();
    if (scroll) $('debugger').scrollIntoView({ behavior: 'smooth', block: 'start' });
    await Promise.all(
      state.artifacts.map(async (artifact) => {
        if ('data' in artifact) return;
        try {
          artifact.data = await request(
            `${runPath(run)}/artifacts/${encodeURIComponent(artifact.name)}`,
          );
        } catch (error) {
          artifact.error = error.message;
        }
      }),
    );
    if (selection !== state.selection) return;
    renderCases();
    renderArtifacts();
    if (['queued', 'running', 'pending'].includes(run.status)) {
      state.timer = setTimeout(
        () =>
          safely(async () => {
            await openRun(id);
            await loadRuns();
            await refreshStatus();
          }),
        3000,
      );
    }
  }
  function renderRun() {
    const run = state.run;
    $('debugger').hidden = false;
    $('debugger-title').textContent = `${run.kind || 'Run'} · ${run.id}`;
    $('run-summary').textContent =
      `Execution: ${run.status || 'Unknown'} · ${run.mode || 'Unknown mode'} · Model: ${run.model || 'Not recorded'} · ${run.visibility || 'Unknown visibility'}`;
    const recorded = run.artifacts?.files?.['run.json'];
    if (recorded) {
      const verdict =
        recorded.evaluation_passed === true
          ? 'passed'
          : recorded.evaluation_passed === false
            ? 'failed'
            : 'unverified';
      $('run-summary').textContent += ` · Agent checks: ${verdict}`;
    }
    const trigger = run.artifacts?.worker_trigger;
    const dispatchBlocked =
      run.status === 'queued' && ['failed', 'not_configured'].includes(trigger);
    const error =
      run.error ||
      run.artifacts?.error_code ||
      (dispatchBlocked ? `Worker dispatch: ${trigger}` : null);
    $('run-error').hidden = !error;
    $('run-error').textContent = error ? text(error) : '';
    $('visibility-label').hidden = !ownRun();
    $('team-visibility').checked = run.visibility === 'team';
    $('retry-run').hidden = !ownRun() || run.status !== 'queued' || !(run.error || dispatchBlocked);
    $('followup').hidden =
      !ownRun() ||
      run.kind !== 'planning' ||
      !run.session_id ||
      ['queued', 'running', 'pending'].includes(run.status);
    renderCases();
  }
  function renderCases() {
    const files = state.run.artifacts?.files || {};
    const manifest = files['manifest.json'] || state.run.artifacts?.['manifest.json'];
    const cases = Array.isArray(manifest?.cases)
      ? manifest.cases.filter((item) => item?.case_id)
      : [];
    const known = new Map(cases.map((item) => [String(item.case_id), item]));
    for (const name of Object.keys(files)) {
      const match = /^runs\/([^/]+)\//.exec(name);
      if (match && !known.has(match[1])) known.set(match[1], { case_id: match[1] });
    }
    state.cases = [...known.values()];
    if (!known.has(state.caseId)) state.caseId = '';
    $('batch-navigation').hidden = state.run.kind !== 'batch' && !state.cases.length;
    const overview = node('option', 'Batch overview');
    overview.value = '';
    $('batch-case').replaceChildren(
      overview,
      ...state.cases.map((item) => {
        const option = node('option', item.case_id);
        option.value = String(item.case_id);
        return option;
      }),
    );
    $('batch-case').value = state.caseId;
    const selected = state.cases.find((item) => String(item.case_id) === state.caseId);
    const detail = selected && files[`${selected.run || `runs/${selected.case_id}`}/run.json`];
    $('case-summary').textContent = selected
      ? `Case execution: ${detail?.status || 'Not recorded'} · Recorded evaluation: ${detail?.evaluation_passed === true ? 'passed' : detail?.evaluation_passed === false ? 'failed' : 'unverified'}. Inspect Checks for individual findings.`
      : `${state.cases.length} cases available. Select a case to inspect its evidence. Batch variants share one scenario family; they are not independent evidence of generalization.`;
  }
  function selectedArtifacts() {
    if (!state.cases.length) return state.artifacts;
    const selected = state.cases.find((item) => String(item.case_id) === state.caseId);
    if (!selected)
      return state.artifacts.filter(
        (artifact) => !/^(runs|fixtures|expectations)\//.test(artifact.name),
      );
    const prefix = `${selected.run || `runs/${selected.case_id}`}/`;
    return state.artifacts.filter(
      (artifact) =>
        artifact.name.startsWith(prefix) ||
        artifact.name === (selected.fixture || `fixtures/${selected.case_id}.json`) ||
        artifact.name === (selected.expectations || `expectations/${selected.case_id}.json`),
    );
  }
  const aliases = {
    messages: ['messages', 'transcript'],
    tools: ['tools', 'tool_calls', 'tool_results', 'tool_trace', 'tool_events', 'trace'],
    proposal: ['proposal', 'proposals', 'itinerary', 'draft', 'final_state'],
    checks: ['checks', 'evaluation', 'evaluations', 'hard_checks', 'invariants', 'findings'],
    report: ['report', 'summary'],
  };
  function sections(value, keys, path = '', depth = 0) {
    if (!value || typeof value !== 'object' || depth > 8) return [];
    return Object.entries(value).flatMap(([key, child]) => {
      const label = path ? `${path} / ${key}` : key;
      return keys.includes(key)
        ? [{ label, data: child }]
        : sections(child, keys, label, depth + 1);
    });
  }
  function record(value, title) {
    const card = node('article', null, 'center-record');
    card.append(node('h3', title));
    if (value == null) card.append(node('p', 'Not recorded.'));
    else if (typeof value !== 'object') card.append(node('p', text(value)));
    else {
      const facts = node('dl');
      for (const [key, child] of Object.entries(value)) {
        facts.append(node('dt', key.replaceAll('_', ' ')), node('dd', text(child)));
      }
      if (!facts.children.length) card.append(node('p', 'No records supplied.'));
      else card.append(facts);
    }
    return card;
  }
  function renderArtifacts() {
    const panel = $('artifact-panel');
    state.downloadUrls.forEach((url) => URL.revokeObjectURL(url));
    state.downloadUrls = [];
    panel.replaceChildren();
    const run = state.run;
    if (!run) return;
    const artifacts = selectedArtifacts();
    const measurement = artifacts.find((artifact) => /(^|\/)run\.json$/.test(artifact.name))?.data;
    $('run-metrics').textContent =
      `Recorded latency: ${measurement?.latency_ms == null ? 'Unknown' : `${measurement.latency_ms} ms`} · Model calls: ${text(measurement?.model_call_count)} · Tool calls: ${text(measurement?.tool_call_count)}`;
    if (state.tab === 'raw') {
      const links = node('div', null, 'center-downloads');
      const downloads = ['run.json', 'artifacts.json'];
      if (state.artifacts.some((artifact) => artifact.name === 'generator.json'))
        downloads.push('generator.json');
      for (const name of downloads) {
        const link = node('a', `Download ${name}`, 'lab-button');
        link.href = base + runPath() + '/artifacts/' + name;
        const path = runPath() + '/artifacts/' + name;
        link.setAttribute('download', name);
        link.addEventListener('click', (event) => {
          event.preventDefault();
          safely(async () => {
            const data = await request(path);
            const download = node('a');
            download.href = URL.createObjectURL(
              new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }),
            );
            state.downloadUrls.push(download.href);
            download.download = name;
            document.body.append(download);
            download.click();
            download.remove();
          });
        });
        links.append(link);
      }
      panel.append(
        node(
          'p',
          'artifacts.json contains all durable artifacts, including every case, fixture, generator and evaluator expectations. Expectations describe the test; they are not observed results.',
          'center-note',
        ),
      );
      for (const artifact of artifacts) {
        const link = node('a', `Download ${artifact.name}`, 'lab-button');
        if ('data' in artifact) {
          const content =
            typeof artifact.data === 'string'
              ? artifact.data
              : artifact.name.endsWith('.jsonl') && Array.isArray(artifact.data)
                ? artifact.data.map((entry) => JSON.stringify(entry)).join('\n') + '\n'
                : JSON.stringify(artifact.data, null, 2);
          link.href = URL.createObjectURL(new Blob([content], { type: 'text/plain' }));
          state.downloadUrls.push(link.href);
        } else link.href = base + runPath() + '/artifacts/' + encodeURIComponent(artifact.name);
        link.setAttribute('download', artifact.name);
        links.append(link);
      }
      panel.append(
        links,
        node(
          'pre',
          JSON.stringify(
            Object.fromEntries(Object.entries(run).filter(([key]) => key !== 'artifacts')),
            null,
            2,
          ),
        ),
      );
      for (const artifact of artifacts)
        panel.append(
          record(
            artifact.error || ('data' in artifact ? artifact.data : 'Loading…'),
            artifact.name,
          ),
        );
      return;
    }
    const keys = aliases[state.tab];
    const found = state.caseId
      ? []
      : sections(
          Object.fromEntries(Object.entries(run).filter(([key]) => key !== 'artifacts')),
          keys,
        );
    for (const artifact of artifacts) {
      if (/^(fixtures|expectations)\//.test(artifact.name)) continue;
      if (/(^|\/)run\.json$/.test(artifact.name)) continue;
      if (artifact.error) {
        panel.append(node('p', `${artifact.name}: ${artifact.error}`, 'center-error'));
        continue;
      }
      if (!('data' in artifact)) {
        panel.append(node('p', `Loading ${artifact.name}…`, 'center-note'));
        continue;
      }
      if (/(^|\/)trace\.jsonl$/.test(artifact.name) && ['messages', 'tools'].includes(state.tab)) {
        let events = artifact.data;
        if (typeof events === 'string') {
          try {
            events = events
              .split('\n')
              .filter((line) => line.trim())
              .map((line) => JSON.parse(line));
          } catch {
            panel.append(
              node(
                'p',
                `${artifact.name}: trace could not be parsed. Inspect Raw / downloads.`,
                'center-error',
              ),
            );
            continue;
          }
        }
        if (Array.isArray(events)) {
          const selected = events.filter((event) =>
            state.tab === 'messages'
              ? ['user.message', 'assistant.message'].includes(event?.kind)
              : /^(tool\.|tools\.|model\.|mcp\.)/.test(event?.kind || ''),
          );
          for (const event of selected) {
            // Model trace presentation is metadata-only; no hidden reasoning or prompts.
            const fields =
              state.tab === 'messages'
                ? ['event_id', 'timestamp', 'elapsed_ms', 'kind', 'text', 'case_id']
                : String(event.kind).startsWith('model.')
                  ? [
                      'event_id',
                      'timestamp',
                      'elapsed_ms',
                      'kind',
                      'provider',
                      'model',
                      'task',
                      'call_limit',
                      'status',
                      'error',
                      'latency_ms',
                      'input_tokens',
                      'output_tokens',
                      'cost',
                      'cost_usd',
                      'cost_status',
                      'usage',
                    ]
                  : Object.keys(event);
            found.push({
              label: `${artifact.name} / ${event.kind} / ${event.event_id || ''}`,
              data: Object.fromEntries(
                fields.filter((key) => key in event).map((key) => [key, event[key]]),
              ),
            });
          }
          continue;
        }
      }
      const matches = sections(artifact.data, keys, artifact.name);
      found.push(...matches);
      if (!matches.length && keys.some((key) => artifact.name.toLowerCase().includes(key)))
        found.push({ label: artifact.name, data: artifact.data });
    }
    for (const section of found) {
      const findings =
        section.data?.findings || (section.label.endsWith('findings') ? section.data : null);
      if (state.tab === 'checks' && Array.isArray(findings)) {
        if (!Array.isArray(section.data)) {
          const { findings: ignored, ...evaluation } = section.data;
          panel.append(record(evaluation, section.label));
        }
        for (const finding of findings) {
          const label =
            {
              passed: 'Recorded pass',
              failed: 'Recorded failure',
              unsupported: 'Unsupported claim',
              error: 'Evaluator error',
              skipped: 'Skipped / unverified',
            }[finding.status] || 'Unverified finding';
          panel.append(record(finding, `${label} · ${finding.check_id || 'Unnamed check'}`));
        }
        if (!findings.length)
          panel.append(node('p', 'No individual findings recorded.', 'center-note'));
        continue;
      }
      if (Array.isArray(section.data)) {
        if (!section.data.length) panel.append(record([], section.label));
        section.data.forEach((item, index) =>
          panel.append(record(item, `${section.label} / ${item?.role || item?.name || index + 1}`)),
        );
      } else panel.append(record(section.data, section.label));
    }
    if (!found.length)
      panel.append(
        node(
          'p',
          `No ${state.tab} records available. Inspect Raw / downloads for the original artifacts.`,
          'center-note',
        ),
      );
  }
  function selectTab(button) {
    state.tab = button.dataset.tab;
    for (const tab of document.querySelectorAll('[data-tab]')) {
      const selected = tab === button;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
    }
    $('artifact-panel').setAttribute('aria-labelledby', button.id);
    renderArtifacts();
  }
  $('batch-case').addEventListener('change', () => {
    state.caseId = $('batch-case').value;
    renderCases();
    renderArtifacts();
  });
  async function loadMembers() {
    if (!isOwner()) return;
    const { members } = await request('/members');
    $('member-list').replaceChildren(
      ...(members || []).map((member) => {
        const row = node('div', null, 'center-member');
        row.append(
          node(
            'span',
            `${member.email} · ${member.role || 'Member'} · ${member.status || (member.active === false ? 'Revoked' : member.password_set === false ? 'Invited' : member.active === true ? 'Active' : 'Status not recorded')}`,
          ),
        );
        if (
          member.id !== state.member.id &&
          member.role !== 'owner' &&
          member.status !== 'revoked' &&
          member.active !== false
        ) {
          const button = node('button', 'Revoke access', 'lab-button');
          button.addEventListener('click', () =>
            safely(async () => {
              if (!confirm(`Revoke Lab access for ${member.email}?`)) return;
              button.disabled = true;
              try {
                await request(`/members/${encodeURIComponent(member.id)}/revoke`, {});
                await loadMembers();
                notice('Member access revoked.');
              } finally {
                button.disabled = false;
              }
            }),
          );
          row.append(button);
        }
        return row;
      }),
    );
  }
  $('plan-form').addEventListener('submit', (event) => {
    event.preventDefault();
    safely(() => submitRun('planning'));
  });
  $('repair-form').addEventListener('submit', (event) => {
    event.preventDefault();
    safely(() =>
      submitRun(
        document.querySelector('[name="repair-source"]:checked').value === 'generated'
          ? 'batch'
          : 'replanning',
      ),
    );
  });
  for (const id of ['execution-mode', 'run-model'])
    $(id).addEventListener('change', () => {
      $('confirm-live').checked = false;
      updateControls();
    });
  $('confirm-live').addEventListener('change', updateControls);
  for (const radio of document.querySelectorAll('[name="repair-source"]'))
    radio.addEventListener('change', updateControls);
  $('run-scope').addEventListener('change', () => {
    state.scope = $('run-scope').value;
    $('run-list').replaceChildren();
    $('runs-empty').hidden = false;
    $('runs-empty').textContent = 'Loading runs…';
    safely(loadRuns);
  });
  $('refresh-runs').addEventListener('click', () =>
    safely(async () => {
      await loadRuns();
      if (state.run) await openRun(state.run.id);
      await refreshStatus();
      notice('Runs refreshed.');
    }),
  );
  $('logout').addEventListener('click', () =>
    safely(async () => {
      await request('/auth/logout', {});
      location.assign('/admin/lab/login');
    }),
  );
  $('team-visibility').addEventListener('change', () =>
    safely(async () => {
      const control = $('team-visibility');
      const run = state.run;
      control.disabled = true;
      try {
        await request(`${runPath(run)}/visibility`, {
          visibility: control.checked ? 'team' : 'personal',
        });
        if (state.run.id === run.id) await openRun(run.id);
        await loadRuns();
        notice('Run visibility updated.');
      } catch (error) {
        control.checked = state.run.visibility === 'team';
        throw error;
      } finally {
        control.disabled = false;
      }
    }),
  );
  $('retry-run').addEventListener('click', () =>
    safely(async () => {
      $('retry-run').disabled = true;
      try {
        await request(`${runPath()}/retry`, {});
        await openRun(state.run.id);
        notice('Queued dispatch retried.');
      } finally {
        $('retry-run').disabled = false;
      }
    }),
  );
  $('followup').addEventListener('click', () => {
    state.session = state.run.session_id;
    $('session-note').textContent =
      `Follow-up for session ${state.session}. A new run will be recorded.`;
    $('new-session').hidden = false;
    $('run-plan').textContent = 'Send follow-up';
    $('plan-message').value = '';
    $('plan-message').focus();
  });
  $('new-session').addEventListener('click', () => {
    state.session = null;
    $('session-note').textContent = 'Starts a new personal run.';
    $('new-session').hidden = true;
    $('run-plan').textContent = 'Plan trip';
  });
  for (const button of document.querySelectorAll('[data-tab]')) {
    button.addEventListener('click', () => selectTab(button));
    button.addEventListener('keydown', (event) => {
      const tabs = [...document.querySelectorAll('[data-tab]')];
      const offsets = { ArrowRight: 1, ArrowLeft: -1 };
      if (!(event.key in offsets) && !['Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const next =
        event.key === 'Home'
          ? tabs[0]
          : event.key === 'End'
            ? tabs.at(-1)
            : tabs[(tabs.indexOf(button) + offsets[event.key] + tabs.length) % tabs.length];
      selectTab(next);
      next.focus();
    });
  }
  $('invite-form').addEventListener('submit', (event) => {
    event.preventDefault();
    safely(async () => {
      $('invite-member').disabled = true;
      try {
        await request('/members', { email: $('invite-email').value.trim() });
        $('invite-email').value = '';
        await loadMembers();
        notice('Invitation requested.');
      } finally {
        $('invite-member').disabled = !state.status.email_available;
      }
    });
  });
  $('settings-form').addEventListener('submit', (event) => {
    event.preventDefault();
    safely(async () => {
      await request('/settings', { model: $('settings-model').value });
      await refreshStatus();
      notice('Workspace default model updated.');
    });
  });
  if (location.pathname.replace(/\/$/, '').endsWith('/replanning')) {
    $('repair-form').classList.add('is-selected');
    $('repair-form').setAttribute('aria-label', 'Repair trip, selected');
  }
  window.addEventListener('pagehide', () => {
    clearTimeout(state.timer);
    state.downloadUrls.forEach((url) => URL.revokeObjectURL(url));
  });
  window.addEventListener('popstate', () => {
    const runId = new URL(location.href).searchParams.get('run');
    if (runId) safely(() => openRun(runId));
    else {
      clearTimeout(state.timer);
      state.selection += 1;
      state.run = null;
      $('debugger').hidden = true;
    }
  });
  safely(async () => {
    const auth = await request('/auth/me');
    if (!auth.member) {
      location.assign('/admin/lab/login');
      return;
    }
    state.member = auth.member;
    state.csrf = auth.csrf_token;
    await refreshStatus();
    await loadRuns();
    await loadMembers();
    const runId = new URL(location.href).searchParams.get('run');
    if (runId) await openRun(runId);
    notice('Ready. Runs start personal; share individual runs with your team when useful.');
  });
})();
