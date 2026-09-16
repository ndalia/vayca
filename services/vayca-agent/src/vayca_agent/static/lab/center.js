(() => {
  const $ = (id) => document.getElementById(id);
  const base = '/v1/admin/lab';
  const state = {
    member: null,
    csrf: null,
    status: null,
    simulations: null,
    simulationPreview: null,
    previewCaseIndex: 0,
    familyId: 'delayed_arrival_family_v1',
    versions: [],
    versionDetail: null,
    versionBusy: false,
    run: null,
    accessibleRuns: [],
    comparison: null,
    comparisonBusy: false,
    recommendations: null,
    adviceError: null,
    scope: 'mine',
    tab: 'outcome',
    session: null,
    busy: false,
    previewBusy: false,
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
  function repairSource() {
    return document.querySelector('[name="repair-source"]:checked')?.value || 'fixed';
  }
  function updateRunActionControls() {
    const run = state.run;
    const own = ownRun();
    $('run-actions').hidden = !run;
    $('regression-controls').hidden = !run || !own;
    $('regression-title').disabled = !run || !own || state.busy;
    $('save-regression').disabled =
      !run ||
      !own ||
      state.busy ||
      run.kind !== 'replanning' ||
      ['queued', 'running'].includes(run.status);
    renderBaselineOptions();
  }
  function updateControls() {
    const live = $('execution-mode').value === 'live';
    const source = repairSource();
    const generated = source === 'generated';
    const saved = source === 'version';
    const blocked =
      !state.status ||
      !state.csrf ||
      state.busy ||
      state.previewBusy ||
      (live && (!liveAllowed() || !$('confirm-live').checked));
    $('run-plan').disabled = blocked;
    $('run-repair').disabled = blocked || (saved && !$('scenario-version').value);
    $('confirmation-label').hidden = !live;
    $('confirm-live').disabled = state.busy || !liveAllowed();
    $('run-model').disabled = state.busy || !live || !$('run-model').options.length;
    $('execution-mode').disabled = state.busy;
    $('mode-note').textContent = live
      ? 'Live runs require confirmation for each submission.'
      : 'Offline uses fixture providers. It does not verify live provider behavior.';
    $('generated-controls').hidden = !generated;
    $('version-controls').hidden = !saved;
    $('simulation-family').disabled =
      !generated || state.busy || state.previewBusy || !simulationFamilies().length;
    $('case-count').disabled = !generated || state.busy;
    $('case-seed').disabled = !generated || state.busy;
    $('preview-cases').disabled =
      !generated || state.busy || state.previewBusy || !$('simulation-family').value;
    $('scenario-version').disabled = state.busy || state.versionBusy || !state.versions.length;
    $('inspect-version').disabled = state.busy || state.versionBusy || !$('scenario-version').value;
    const version = state.versions.find((item) => String(item.id) === $('scenario-version').value);
    $('run-repair').textContent =
      source === 'version'
        ? 'Run saved version'
        : source === 'generated'
          ? 'Run generated batch'
          : 'Repair reference case';
    $('repair-note').textContent = generated
      ? 'Generate a preview, save an exact case if you want to rerun it, or run the batch directly.'
      : saved
        ? version
          ? `Runs immutable version “${version.title || version.id}”.`
          : 'Select a saved scenario version before running.'
        : 'Runs the fixed repair case once.';
    const saveTitle = $('version-title');
    const saveVersion = $('save-version');
    if (saveTitle && saveVersion) {
      saveTitle.disabled = state.busy || state.versionBusy || !state.simulationPreview;
      saveVersion.disabled =
        state.busy || state.versionBusy || !state.simulationPreview || !selectedPreviewCase();
    }
    updateRunActionControls();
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
    document.querySelectorAll('[data-owner-only]').forEach((element) => {
      element.hidden = !isOwner();
    });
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
  function simulationFamilies() {
    const families = Array.isArray(state.simulations?.families)
      ? state.simulations.families.filter((family) => family?.id)
      : [];
    if (families.length) return families;
    return Array.isArray(state.simulations?.presets)
      ? state.simulations.presets
          .filter((preset) => preset?.id)
          .map((preset) => ({
            id: preset.family_id || preset.id,
            title: preset.title || preset.id,
            description: preset.description,
          }))
      : [];
  }
  function selectedFamily() {
    return simulationFamilies().find(
      (family) => String(family.id) === $('simulation-family').value,
    );
  }
  function renderFamilyDetails() {
    const family = selectedFamily();
    $('family-note').textContent = family
      ? family.description || `${family.title || family.id} · description not recorded.`
      : state.simulations
        ? 'No scenario family is available for this workspace. The fixed reference case remains available.'
        : 'Scenario families are unavailable. The fixed reference case remains available.';
  }
  function renderSimulationReference() {
    const scenario = state.simulations?.reference?.scenario;
    const target = $('simulation-reference');
    target.replaceChildren();
    target.hidden = !scenario;
    if (!scenario) return;
    target.append(
      node(
        'p',
        `Reference case: ${scenario.case_id || 'case ID not recorded'} · fixed fixture remains unchanged.`,
        'center-note',
      ),
    );
  }
  function renderSimulations() {
    const select = $('simulation-family');
    const previous = select.value;
    const families = simulationFamilies();
    select.replaceChildren(
      ...families.map((family) => {
        const option = node('option', family.title || family.id);
        option.value = String(family.id);
        return option;
      }),
    );
    if (families.length)
      select.value = families.some((family) => String(family.id) === previous)
        ? previous
        : families.some((family) => String(family.id) === state.familyId)
          ? state.familyId
          : String(families[0].id);
    state.familyId = select.value;
    renderFamilyDetails();
    renderSimulationReference();
    updateControls();
  }
  async function refreshSimulations() {
    try {
      state.simulations = await request('/simulations');
      renderSimulations();
    } catch (error) {
      state.simulations = null;
      renderSimulations();
      $('family-note').textContent =
        'Scenario families unavailable: ' +
        error.message +
        ' The fixed reference case remains available.';
    }
  }
  function caseInputs() {
    const count = Number($('case-count').value);
    const seed = Number($('case-seed').value);
    if (
      !Number.isSafeInteger(count) ||
      count < 1 ||
      (state.status?.limits?.max_cases != null && count > state.status.limits.max_cases) ||
      !Number.isSafeInteger(seed)
    )
      throw new Error('Use an integer seed and a case count within the workspace limit.');
    return { count, seed };
  }
  async function previewSimulations() {
    if (state.previewBusy) return;
    const familyId = $('simulation-family').value;
    if (!familyId) throw new Error('Select a scenario family before generating a preview.');
    const { count, seed } = caseInputs();
    state.previewBusy = true;
    updateControls();
    $('simulation-preview').hidden = false;
    $('simulation-preview').replaceChildren(
      node('p', 'Loading recorded preview cases…', 'center-note'),
    );
    try {
      state.simulationPreview = await request(
        `/simulations/preview?family_id=${encodeURIComponent(familyId)}&seed=${seed}&count=${count}`,
      );
      state.familyId = familyId;
      state.previewCaseIndex = 0;
      renderSimulationPreview();
    } finally {
      state.previewBusy = false;
      updateControls();
    }
  }
  function selectedPreviewCase() {
    const cases = Array.isArray(state.simulationPreview?.cases)
      ? state.simulationPreview.cases
      : [];
    return cases[state.previewCaseIndex] || null;
  }
  function versionTitle(version) {
    return `${version.title || 'Untitled version'} · ${version.id || 'ID unknown'}`;
  }
  function renderScenarioVersionDetail() {
    const target = $('scenario-version-detail');
    target.replaceChildren();
    const version = state.versionDetail;
    target.hidden = !version;
    if (!version) return;
    const scenario = version.scenario;
    target.append(node('h3', version.title || 'Saved scenario version'));
    const details = node('dl');
    [
      ['ID', version.id],
      ['Fingerprint', version.fingerprint],
      ['Family', scenario?.family_id],
      ['Case', scenario?.case_id],
      ['Source', scenario?.source],
      ['Scenario revision', scenario?.scenario_version],
    ].forEach(([label, value]) => details.append(node('dt', label), node('dd', value)));
    target.append(details);
    const facts = previewScenarioFacts(scenario);
    if (facts) target.append(facts);
    target.append(
      node(
        'p',
        'This is immutable test input, not an approved expected answer. Source runs may have failed. Inspect the run artifacts and review the independent checks before interpreting results.',
        'center-note',
      ),
    );
  }
  function renderScenarioVersions() {
    const select = $('scenario-version');
    const previous = select.value;
    const versions = Array.isArray(state.versions) ? state.versions.filter((item) => item?.id) : [];
    select.replaceChildren(
      ...versions.map((version) => {
        const option = node('option', versionTitle(version));
        option.value = String(version.id);
        return option;
      }),
    );
    if (versions.length)
      select.value = versions.some((version) => String(version.id) === previous)
        ? previous
        : String(versions[0].id);
    if (!versions.length) {
      select.append(node('option', 'No saved versions yet'));
      select.value = '';
      state.versionDetail = null;
    }
    $('version-note').textContent = versions.length
      ? `${versions.length} saved scenario version${versions.length === 1 ? '' : 's'} available. Review before running.`
      : 'No saved scenario version selected.';
    renderScenarioVersionDetail();
    updateControls();
  }
  async function loadScenarioVersions() {
    try {
      const data = await request('/scenario-versions');
      state.versions = Array.isArray(data.versions) ? data.versions : [];
      renderScenarioVersions();
    } catch (error) {
      state.versions = [];
      state.versionDetail = null;
      renderScenarioVersions();
      $('version-note').textContent = `Saved versions unavailable: ${error.message}`;
    }
  }
  async function inspectScenarioVersion(id = $('scenario-version').value) {
    if (!id) throw new Error('Select a saved scenario version first.');
    state.versionBusy = true;
    updateControls();
    try {
      const data = await request(`/scenario-versions/${encodeURIComponent(id)}`);
      state.versionDetail = data.version || null;
      if (!state.versionDetail) throw new Error('The server did not return a scenario version.');
      renderScenarioVersionDetail();
      $('version-note').textContent = `Inspecting ${versionTitle(state.versionDetail)}.`;
    } finally {
      state.versionBusy = false;
      updateControls();
    }
  }
  async function saveScenarioVersion() {
    const selected = selectedPreviewCase();
    const title = $('version-title')?.value.trim();
    if (!selected?.scenario) throw new Error('Select a preview case before saving a version.');
    if (!title) throw new Error('Enter a title for the saved scenario version.');
    state.versionBusy = true;
    updateControls();
    try {
      const data = await request('/scenario-versions', { title, scenario: selected.scenario });
      const version = data.version;
      if (!version?.id) throw new Error('The server did not return a saved version ID.');
      await loadScenarioVersions();
      $('scenario-version').value = String(version.id);
      document.querySelector('[name="repair-source"][value="version"]').checked = true;
      state.versionDetail = version;
      renderScenarioVersionDetail();
      updateControls();
      notice(`Saved ${versionTitle(version)}. Review it before running.`);
    } finally {
      state.versionBusy = false;
      updateControls();
    }
  }
  function renderBaselineOptions() {
    const select = $('baseline-run');
    if (!select) return;
    const current = state.run?.id;
    const candidates = (state.accessibleRuns || []).filter((run) => run?.id && run.id !== current);
    const previous = select.value;
    select.replaceChildren(node('option', 'Select an accessible baseline'));
    select.options[0].value = '';
    candidates.forEach((run) => {
      const option = node(
        'option',
        `${run.kind || 'Run'} · ${run.id} · ${run.status || 'status unknown'}`,
      );
      option.value = String(run.id);
      select.append(option);
    });
    select.value = candidates.some((run) => String(run.id) === previous)
      ? previous
      : candidates[0]?.id || '';
    select.disabled = !candidates.length || state.comparisonBusy;
    $('compare-run').disabled = select.disabled || !select.value;
  }
  function renderComparison() {
    const target = $('run-comparison');
    target.replaceChildren();
    const comparison = state.comparison;
    target.hidden = !comparison;
    target.classList.toggle('is-not-comparable', comparison?.comparable !== true);
    if (!comparison) return;
    const comparable = comparison.comparable === true;
    target.append(
      node('h3', 'Baseline comparison'),
      node('p', comparable ? 'Comparable runs' : 'Not comparable', 'center-comparison-status'),
      node('p', `Reason: ${comparison.reason || 'Reason not recorded.'}`, 'center-note'),
    );
    const details = node('dl');
    [
      ['Baseline run', comparison.baseline_run_id],
      ['Candidate run', comparison.candidate_run_id],
    ].forEach(([label, value]) => details.append(node('dt', label), node('dd', value)));
    target.append(details);
    const findings = Array.isArray(comparison.findings) ? comparison.findings : [];
    if (!findings.length) {
      target.append(
        node(
          'p',
          comparable
            ? 'No comparison findings were recorded.'
            : 'No comparison findings were recorded. This is not a pass and no outcome is inferred.',
          'center-note',
        ),
      );
      return;
    }
    findings.forEach((finding) =>
      target.append(
        record(
          {
            baseline: finding.baseline,
            candidate: finding.candidate,
            change: finding.change,
          },
          `Finding · ${finding.check_id || 'Check ID not recorded'}`,
        ),
      ),
    );
  }
  async function compareRun() {
    const baselineId = $('baseline-run').value;
    if (!baselineId || !state.run?.id) throw new Error('Select an accessible baseline first.');
    const candidateId = state.run.id;
    state.comparisonBusy = true;
    renderBaselineOptions();
    try {
      const data = await request(
        `${runPath()}/compare?baseline_id=${encodeURIComponent(baselineId)}`,
      );
      if (state.run?.id !== candidateId) return;
      state.comparison = data.comparison || null;
      renderComparison();
      notice(
        state.comparison?.comparable === true
          ? 'Comparison recorded.'
          : 'Comparison is not comparable; no pass was inferred.',
      );
    } finally {
      state.comparisonBusy = false;
      renderBaselineOptions();
    }
  }
  function renderRecommendations() {
    const target = $('advice-panel');
    target.replaceChildren();
    const advice = state.recommendations;
    target.hidden = !advice && !state.adviceError;
    if (state.adviceError) {
      target.append(
        node('h3', 'Next evaluation suggestions'),
        node('p', `Recommendations unavailable: ${state.adviceError}`, 'center-note'),
      );
      return;
    }
    if (!advice) return;
    const ruleBased = advice.source === 'deterministic_rules';
    target.append(
      node('h3', 'Next evaluation suggestions'),
      node(
        'p',
        ruleBased
          ? 'Review required · rule-based advice, not real agent insight. A future agent can emit this same structured contract.'
          : 'Review required · advice is not proof of an outcome.',
        'center-note',
      ),
      node('p', `Source: ${advice.source || 'unknown'}`, 'center-advice-badge'),
    );
    const recommendations = Array.isArray(advice.recommendations) ? advice.recommendations : [];
    if (!recommendations.length)
      target.append(
        node(
          'p',
          'No recommendations were recorded for this run. This is an empty advice result, not a passing evaluation.',
          'center-note',
        ),
      );
    recommendations.forEach((item) => {
      const card = node('article', null, 'center-record');
      card.append(
        node(
          'span',
          item.review_required === true ? 'Review required' : 'Review status unknown',
          'center-advice-badge',
        ),
        node('h4', item.title || 'Untitled recommendation'),
        node('p', item.rationale || 'Rationale not recorded.'),
        node('p', `Suggested action: ${item.suggested_action || 'Not recorded.'}`),
        node(
          'p',
          `Evidence refs: ${Array.isArray(item.evidence_refs) && item.evidence_refs.length ? item.evidence_refs.join(', ') : 'No evidence refs recorded.'}`,
          'center-note',
        ),
      );
      if (item.target_family_id)
        card.append(node('p', `Target family: ${item.target_family_id}`, 'center-note'));
      target.append(card);
    });
    const limitations = Array.isArray(advice.limitations) ? advice.limitations : [];
    target.append(
      node('h4', 'Limitations'),
      node(
        'p',
        limitations.length ? limitations.join(' · ') : 'Limitations not recorded.',
        'center-note',
      ),
    );
  }
  async function loadRecommendations(id, selection) {
    state.recommendations = null;
    state.adviceError = null;
    renderRecommendations();
    try {
      const data = await request(`${runPath({ id })}/recommendations`);
      if (selection !== state.selection) return;
      state.recommendations = data;
    } catch (error) {
      if (selection !== state.selection) return;
      state.adviceError = error.message;
    }
    renderRecommendations();
  }
  async function loadRuns() {
    const scope = state.scope;
    const data = await request(`/runs?scope=${scope}`);
    if (scope !== state.scope) return;
    const runs = Array.isArray(data.runs) ? data.runs : [];
    state.accessibleRuns = runs;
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
          node(
            'td',
            run.scenario_version_title || run.scenario_version_id || run.family_id || 'Unknown',
          ),
          node('td', run.status || 'Unknown'),
          node('td', `${run.mode || 'Unknown'} / ${run.model || 'Not recorded'}`),
          node('td', run.visibility || 'Unknown'),
          node('td', Number.isNaN(date.getTime()) ? 'Unknown' : date.toLocaleString()),
        );
        return row;
      }),
    );
    renderBaselineOptions();
    try {
      const accessible = await request('/runs?scope=all');
      if (scope === state.scope && Array.isArray(accessible.runs)) {
        state.accessibleRuns = accessible.runs;
        renderBaselineOptions();
      }
    } catch {
      // The visible scope already provides the best available baseline list.
    }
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
    const source = repairSource();
    const generated = kind === 'batch';
    const saved = kind === 'replanning' && source === 'version';
    const { count, seed } = generated ? caseInputs() : { count: 1, seed: 7 };
    const familyId = generated ? $('simulation-family').value : '';
    if (generated && !familyId)
      throw new Error('Select a scenario family before running generated cases.');
    const versionId = saved ? $('scenario-version').value : '';
    if (saved && !versionId) throw new Error('Select a saved scenario version before running it.');
    const body = {
      kind,
      mode,
      confirm_live: mode === 'live',
      message:
        kind === 'planning'
          ? message
          : saved
            ? 'Repair the saved scenario version'
            : generated
              ? 'Run the generated scenario family'
              : 'Repair the reference trip',
      seed,
      count,
    };
    if (generated) body.family_id = familyId;
    if (saved) body.scenario_version_id = versionId;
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
    if (state.run?.id !== run.id) {
      state.caseId = '';
      state.comparison = null;
    }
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
    await loadRecommendations(id, selection);
    if (selection !== state.selection) return;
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
  function evaluationLabel(value) {
    return value === true ? 'passed' : value === false ? 'failed' : 'unverified';
  }
  function runSummary(run, evaluationPassed) {
    return `Execution: ${run.status || 'Unknown'} · ${run.mode || 'Unknown mode'} · Model: ${run.model || 'Not recorded'} · ${run.visibility || 'Unknown visibility'} · Agent checks: ${evaluationLabel(evaluationPassed)}`;
  }
  function scopeLabel(value) {
    if (value === null || value === undefined || value === '') return 'unknown';
    if (typeof value === 'boolean') return value ? 'evaluated' : 'not evaluated';
    if (typeof value === 'object') {
      const status = value.status ?? value.evaluated ?? value.scope;
      if (status !== undefined) return scopeLabel(status);
      const name = value.name ?? value.mode ?? value.provider;
      if (name !== undefined) return String(name);
      return 'recorded object';
    }
    return String(value);
  }
  function renderExecutionScope(run) {
    const candidates = [
      run?.evaluation_scope,
      run?.execution_scope,
      run?.artifacts?.evaluation_scope,
      run?.artifacts?.execution_scope,
    ];
    const scope = candidates.find((value) => value && typeof value === 'object') || {};
    const declared = candidates.find((value) => typeof value === 'string');
    const plannerPath = ['planner_evaluation', 'planner_evaluation_with_model_selection'].includes(
      declared,
    );
    const planner =
      scope.planner ??
      scope.planner_scope ??
      scope.planner_execution ??
      run?.planner_scope ??
      (plannerPath ? 'production replanner; harness-controlled tools' : undefined);
    const modelSelection =
      scope.model_selection ??
      scope.model_selection_scope ??
      scope.model ??
      run?.model_selection_scope ??
      (plannerPath
        ? declared === 'planner_evaluation_with_model_selection'
          ? 'configured'
          : 'not configured'
        : undefined);
    const scenario =
      run?.scenario_version_title ||
      run?.scenario_version_id ||
      run?.family_id ||
      run?.artifacts?.scenario?.family_id;
    $('run-scope-summary').textContent = [
      `Recorded execution scope · planner: ${scopeLabel(planner)} · model selection: ${scopeLabel(modelSelection)}`,
      scenario ? `Scenario: ${scenario}` : null,
      run?.artifacts?.execution_versions?.commit
        ? `Worker revision: ${run.artifacts.execution_versions.commit}`
        : null,
    ]
      .filter(Boolean)
      .join(' · ');
  }
  function renderRun() {
    const run = state.run;
    $('debugger').hidden = false;
    $('debugger-title').textContent = `${run.kind || 'Run'} · ${run.id}`;
    $('run-summary').textContent = runSummary(run);
    renderExecutionScope(run);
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
    renderComparison();
    state.recommendations = null;
    state.adviceError = null;
    renderRecommendations();
    updateRunActionControls();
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
  function artifactData(artifacts, suffix) {
    const artifact = artifacts.find(
      (item) => item.name === suffix || item.name.endsWith('/' + suffix),
    );
    return artifact && 'data' in artifact ? artifact.data : undefined;
  }
  function recordedValue(...values) {
    return values.find((value) => value !== null && value !== undefined && value !== '');
  }
  function formatLocalClock(value, timezone) {
    const match = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/.exec(
      String(value),
    );
    if (!match) return `${String(value).replace('T', ' ')} (${timezone} local time)`;
    const [, year, month, day, hour, minute, second] = match;
    const date = new Date(
      Date.UTC(
        Number(year),
        Number(month) - 1,
        Number(day),
        Number(hour || 0),
        Number(minute || 0),
        Number(second || 0),
      ),
    );
    if (Number.isNaN(date.getTime()))
      return `${String(value).replace('T', ' ')} (${timezone} local time)`;
    const options = { dateStyle: 'medium', timeZone: 'UTC' };
    if (hour != null) options.timeStyle = 'short';
    try {
      return `${new Intl.DateTimeFormat(undefined, options).format(date)} (${timezone} local time)`;
    } catch {
      return `${String(value).replace('T', ' ')} (${timezone} local time)`;
    }
  }
  function formatLabTime(value, timezone) {
    if (!value || !timezone) return 'Time unknown (timezone not recorded)';
    if (typeof value === 'string' && !/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value))
      return formatLocalClock(value, timezone);
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return 'Time unknown';
    try {
      return new Intl.DateTimeFormat(undefined, {
        dateStyle: 'medium',
        timeStyle: 'short',
        timeZone: timezone,
      }).format(date);
    } catch {
      return 'Time unknown';
    }
  }
  function formatLabRange(item, timezone, day) {
    const start = recordedValue(item.starts_local, item.starts_at, item.start_at, item.start);
    const end = recordedValue(item.ends_local, item.ends_at, item.end_at, item.end);
    if (!start && !end) return day ? 'Time not recorded for this day' : 'Time not recorded';
    if (!timezone) return 'Time unknown (timezone not recorded)';
    const startText = start ? formatLabTime(start, timezone) : 'Start time not recorded';
    const endText = end ? formatLabTime(end, timezone) : 'End time not recorded';
    return start && end ? `${startText} → ${endText}` : startText || endText;
  }
  function appendList(parent, values, empty = 'None recorded.') {
    const list = node('ul', null, 'center-fact-list');
    if (!values.length) list.append(node('li', empty));
    else values.forEach((value) => list.append(node('li', value)));
    parent.append(list);
  }
  function timeCard(item, timezone, day) {
    const card = node('article', null, 'center-time-card');
    const title = recordedValue(item.title, item.name, item.venue, item.location);
    card.append(
      node('h4', title || 'Title not recorded'),
      node('p', formatLabRange(item, timezone, day), 'center-time'),
    );
    const location = recordedValue(item.venue, item.location, item.place_name);
    if (location && location !== title) card.append(node('p', location, 'center-location'));
    if (item.booking_status)
      card.append(node('p', `Booking status: ${item.booking_status}`, 'center-note'));
    if (item.action_status)
      card.append(node('p', `Action status: ${item.action_status}`, 'center-note'));
    else if (item.status && item.status !== item.booking_status)
      card.append(node('p', `Item status: ${item.status}`, 'center-note'));
    return card;
  }
  function resolveItineraryItem(item, itinerary) {
    if (!item || typeof item !== 'object') return item;
    const index = Number.isInteger(item.option_index) ? item.option_index : null;
    const option =
      index != null && Array.isArray(itinerary?.options) ? itinerary.options[index] : null;
    if (!option || typeof option !== 'object') return item;
    const resolved = { ...option, ...item };
    resolved.title = recordedValue(item.title, item.name, option.title, option.name);
    resolved.venue = recordedValue(item.venue, item.location, option.venue, option.location);
    resolved.location = recordedValue(item.location, item.venue, option.location, option.venue);
    return resolved;
  }
  function scheduleSection(title, days, timezone, empty, itinerary) {
    const section = node('section', null, 'center-outcome-section');
    section.append(node('h3', title));
    if (!days.length) {
      section.append(node('p', empty || 'No schedule was recorded.', 'center-note'));
      return section;
    }
    days.forEach((day, index) => {
      const dayCard = node('div', null, 'center-day-card');
      const dayLabel = recordedValue(day.date, day.day, `Day ${index + 1}`);
      dayCard.append(node('h4', dayLabel));
      const schedule = Array.isArray(day.schedule) ? day.schedule : [];
      if (!schedule.length)
        dayCard.append(node('p', 'No timecards were recorded for this day.', 'center-note'));
      else
        schedule.forEach((item) =>
          dayCard.append(
            timeCard(resolveItineraryItem(item, itinerary), day.timezone || timezone, day),
          ),
        );
      section.append(dayCard);
    });
    return section;
  }
  function scenarioItems(scenario) {
    return Array.isArray(scenario?.trip?.items) ? scenario.trip.items : [];
  }
  function itemById(scenario, itemId) {
    return [...scenarioItems(scenario), ...(scenario?.trip?.alternatives || [])].find(
      (item) => item.id === itemId,
    );
  }
  function renderScenarioBefore(scenario) {
    const trip = scenario?.trip;
    const section = node('section', null, 'center-outcome-section');
    section.append(
      node('h3', 'Before / starting fixture'),
      node(
        'p',
        'This scenario artifact is the recorded fixture, not an agent observation.',
        'center-note',
      ),
    );
    if (!trip) {
      section.append(
        node('p', 'The recorded scenario did not include a starting fixture trip.', 'center-note'),
      );
      return section;
    }
    const arrival = node('div', null, 'center-fact-grid');
    arrival.append(
      record(
        {
          original: formatLabTime(trip.original_arrival_at, trip.timezone),
          updated: formatLabTime(trip.current_arrival_at, trip.timezone),
        },
        'Starting fixture arrival',
      ),
    );
    section.append(arrival);
    const items = scenarioItems(scenario);
    if (!items.length)
      section.append(
        node('p', 'No starting fixture itinerary items were recorded.', 'center-note'),
      );
    else {
      const cards = node('div', null, 'center-time-grid');
      items.forEach((item) => cards.append(timeCard(item, trip.timezone)));
      section.append(cards);
    }
    return section;
  }
  function renderBatchOverview(artifacts) {
    const section = node('section', null, 'center-outcome-section');
    section.append(
      node('h3', 'Batch outcome'),
      node(
        'p',
        'Select a case to inspect its starting fixture, proposal, and evaluator findings. This overview uses the recorded batch artifacts.',
        'center-note',
      ),
    );
    const summary = artifactData(artifacts, 'summary.json');
    section.append(
      summary
        ? record(summary.counts || summary, 'Recorded batch summary')
        : node('p', 'summary.json was not recorded.', 'center-note'),
    );
    const manifest = artifactData(artifacts, 'manifest.json');
    const cases = Array.isArray(manifest?.cases) ? manifest.cases : [];
    section.append(node('h4', 'Recorded case results'));
    for (const item of cases) {
      const run = state.run.artifacts.files?.[`${item.run || `runs/${item.case_id}`}/run.json`];
      section.append(
        record(
          {
            execution: run?.status || 'Not recorded',
            agent_checks:
              run?.evaluation_passed === true
                ? 'passed'
                : run?.evaluation_passed === false
                  ? 'failed'
                  : 'unverified',
          },
          item.case_id,
        ),
      );
    }
    if (!cases.length)
      section.append(node('p', 'No batch cases were recorded in manifest.json.', 'center-note'));
    return section;
  }
  function renderProposalOutcome(scenario, proposalArtifact) {
    const section = node('section', null, 'center-outcome-section');
    section.append(node('h3', 'After / proposal schedule'));
    if (proposalArtifact?.status !== 'valid' || !proposalArtifact.proposal) {
      section.append(
        node(
          'p',
          proposalArtifact
            ? proposalArtifact.parse_error ||
                proposalArtifact.error ||
                'No valid proposal was recorded.'
            : 'No proposal artifact was recorded.',
          'center-note',
        ),
      );
      return section;
    }
    const proposal = proposalArtifact.proposal;
    const timezone = scenario?.trip?.timezone;
    section.append(
      record(
        {
          conflict_status: proposal.conflict_status ?? 'Not recorded',
          resolution: proposal.resolution ?? 'Not recorded',
          removed_from_schedule_ids: Array.isArray(proposal.removed_from_schedule_ids)
            ? proposal.removed_from_schedule_ids.join(', ') || 'None recorded'
            : 'Not recorded',
        },
        'Recorded proposal status',
      ),
    );
    const proposedItems = Array.isArray(proposal.proposed_items) ? proposal.proposed_items : [];
    if (!proposedItems.length) {
      section.append(
        node(
          'p',
          'No proposed itinerary items were recorded. The recorded status above is shown without inferring why the list is empty.',
          'center-note',
        ),
      );
    } else {
      const cards = node('div', null, 'center-time-grid');
      proposedItems.forEach((item) => cards.append(timeCard(item, timezone)));
      section.append(cards);
    }
    if (proposal.assistant_message)
      section.append(
        node('p', `Recorded response: ${proposal.assistant_message}`, 'center-outcome-message'),
      );
    return section;
  }
  function renderProtectedCommitments(scenario, proposal) {
    const commitments = Array.isArray(proposal?.protected_commitments)
      ? proposal.protected_commitments
      : (scenario?.trip?.protected_item_ids || [])
          .map((itemId) => itemById(scenario, itemId))
          .filter(Boolean);
    const section = node('section', null, 'center-outcome-section');
    section.append(node('h3', 'Protected commitments'));
    if (!commitments.length) {
      section.append(node('p', proposal ? 'None recorded.' : 'Not recorded.', 'center-note'));
      return section;
    }
    const cards = node('div', null, 'center-time-grid');
    commitments.forEach((item) => cards.append(timeCard(item, scenario?.trip?.timezone)));
    section.append(cards);
    return section;
  }
  function renderOutcomeFacts(scenario, proposal) {
    const section = node('section', null, 'center-outcome-section');
    section.append(node('h3', 'Infeasible and unverified facts'));
    if (!proposal) {
      section.append(
        node('p', 'Not recorded because no structured proposal was available.', 'center-note'),
      );
      return section;
    }
    const facts = [];
    for (const itemId of proposal.infeasible_item_ids || []) {
      const item = itemById(scenario, itemId);
      facts.push(`Infeasible item: ${item?.title || itemId}`);
    }
    for (const itemId of proposal.unavailable_item_ids || []) {
      const item = itemById(scenario, itemId);
      facts.push(`Unavailable item: ${item?.title || itemId}`);
    }
    for (const value of proposal.unverified_information || []) facts.push(`Unverified: ${value}`);
    appendList(section, facts);
    return section;
  }
  function renderNoItinerary(view) {
    const section = node('section', null, 'center-outcome-section center-no-itinerary');
    section.append(node('h3', 'No itinerary was generated'));
    const finalState = view?.final_state || {};
    const question = finalState.pending_flow?.question || finalState.pending_question;
    section.append(
      node(
        'p',
        question
          ? `Recorded clarification requested: ${question}.`
          : 'No itinerary draft was recorded by the runtime.',
        'center-note',
      ),
    );
    const response = [...(view?.transcript || [])]
      .reverse()
      .find((message) => message.role === 'assistant' && message.text);
    if (response)
      section.append(
        node(
          'p',
          `${question ? 'Recorded clarification response' : 'Recorded response'}: ${response.text}`,
          'center-outcome-message',
        ),
      );
    return section;
  }
  function renderPlanningOutcome(view) {
    const itinerary =
      view?.final_state?.itinerary || view?.itinerary || state.run?.artifacts?.itinerary;
    const days = Array.isArray(itinerary?.days) ? itinerary.days : [];
    if (!days.length) return renderNoItinerary(view);
    return scheduleSection(
      'Generated itinerary',
      days,
      days.find((day) => day.timezone)?.timezone || itinerary.timezone,
      'No timecards were recorded.',
      itinerary,
    );
  }
  function renderOutcome() {
    const panel = $('artifact-panel');
    const run = state.run;
    const artifacts = selectedArtifacts();
    const scenario = state.caseId
      ? artifactData(artifacts, `fixtures/${state.caseId}.json`)
      : state.run?.artifacts?.scenario || artifactData(artifacts, 'scenario');
    const proposalArtifact = artifactData(artifacts, 'proposal.json');
    const proposal = proposalArtifact?.status === 'valid' ? proposalArtifact.proposal : null;
    const view = run?.artifacts?.view;
    const heading = node('div', null, 'center-outcome-heading');
    heading.append(
      node('div', null, 'center-outcome-title'),
      node('span', run.kind === 'planning' ? 'Planning outcome' : 'Repair outcome', 'center-note'),
    );
    heading.firstChild.append(
      node('p', 'Recorded result', 'lab-eyebrow'),
      node('h3', run.kind === 'planning' ? 'What VAYCA generated' : 'What VAYCA proposed'),
    );
    panel.append(heading);
    if (run.kind === 'batch' && !state.caseId) {
      panel.append(renderBatchOverview(artifacts));
      return;
    }
    if (run.kind === 'planning') {
      panel.append(renderPlanningOutcome(view));
      return;
    }
    panel.append(
      scenario
        ? renderScenarioBefore(scenario)
        : node(
            'p',
            'No recorded scenario was available for before/after comparison.',
            'center-note',
          ),
      renderProposalOutcome(scenario, proposalArtifact),
      renderProtectedCommitments(scenario, proposal),
      renderOutcomeFacts(scenario, proposal),
    );
  }
  function previewScenarioFacts(scenario) {
    const trip = scenario?.trip;
    if (!trip) return;
    const timezone = trip.timezone;
    const facts = node('div', null, 'center-preview-facts');
    facts.append(
      node(
        'p',
        `Arrival: ${formatLabTime(trip.original_arrival_at, timezone)} → ${formatLabTime(trip.current_arrival_at, timezone)}`,
      ),
    );
    if (Array.isArray(trip.routes) && trip.routes.length) {
      facts.append(node('h5', 'Operator-provided routes (not agent-observed)'));
      trip.routes.forEach((route) =>
        facts.append(
          node(
            'p',
            `${route.origin_id} → ${route.destination_id}: ${route.travel_minutes ?? 'Unknown'} min + ${route.required_buffer_minutes ?? 'Unknown'} min buffer`,
          ),
        ),
      );
    }
    if (Array.isArray(trip.availability) && trip.availability.length) {
      facts.append(node('h5', 'Operator-provided availability (not agent-observed)'));
      trip.availability.forEach((item) =>
        facts.append(
          node(
            'p',
            `${item.activity_id}: ${item.available === true ? 'available' : item.available === false ? 'unavailable' : 'unknown'} · ${item.reason || 'Reason not recorded'}`,
          ),
        ),
      );
    }
    return facts;
  }
  function renderSimulationPreview() {
    const target = $('simulation-preview');
    target.replaceChildren();
    const cases = Array.isArray(state.simulationPreview?.cases)
      ? state.simulationPreview.cases
      : [];
    if (!cases.length) {
      target.append(node('p', 'No preview cases were recorded.', 'center-note'));
      return;
    }
    target.append(node('h3', 'Previewed cases'));
    cases.forEach((item, index) => {
      const scenario = item.scenario || {};
      const details = document.createElement('details');
      details.className = 'center-preview-case';
      const body = node('div', null, 'center-preview-case-body');
      let conditionLabel = '';
      if (item.condition != null) {
        const condition =
          item.condition && typeof item.condition === 'object'
            ? Object.entries(item.condition)
                .map(([key, value]) => `${key.replaceAll('_', ' ')}: ${text(value)}`)
                .join(' · ')
            : text(item.condition);
        conditionLabel = condition.replaceAll('_', ' ');
        body.append(node('p', `Condition: ${conditionLabel}`));
      }
      details.append(
        node(
          'summary',
          [scenario.case_id || `Case ${index + 1}`, conditionLabel].filter(Boolean).join(' · '),
        ),
        body,
      );
      const choice = node('label', null, 'center-preview-choice');
      const input = document.createElement('input');
      input.type = 'radio';
      input.name = 'preview-case';
      input.value = String(index);
      input.checked = index === state.previewCaseIndex;
      input.addEventListener('change', () => {
        state.previewCaseIndex = index;
        updateControls();
      });
      choice.append(input, node('span', 'Save this exact case'));
      body.prepend(choice);
      Array.from(previewScenarioFacts(scenario)?.childNodes || []).forEach((child) =>
        body.append(child),
      );
      body.append(node('h5', 'Checks to run (not executed)'));
      const checks = Array.isArray(item.checks) ? item.checks : [];
      appendList(
        body,
        checks.map((check) => {
          if (check && typeof check === 'object')
            return `${check.check_id || check.id || check.name || 'Check'}${check.description || check.message ? ` · ${check.description || check.message}` : ''}`;
          return text(check);
        }),
        'No planned checks recorded.',
      );
      target.append(details);
    });
    const save = node('div', null, 'center-preview-save');
    const titleLabel = document.createElement('label');
    titleLabel.append(node('span', 'Version title'));
    const titleInput = document.createElement('input');
    titleInput.id = 'version-title';
    titleInput.maxLength = 200;
    titleInput.placeholder = 'e.g. Cascading disruption / case 1';
    titleLabel.append(titleInput);
    const saveButton = node('button', 'Save selected case', 'lab-button');
    saveButton.id = 'save-version';
    saveButton.type = 'button';
    saveButton.addEventListener('click', () => safely(saveScenarioVersion));
    save.append(titleLabel, saveButton);
    target.append(save);
    if (state.simulationPreview.configuration) {
      const details = document.createElement('details');
      details.className = 'center-preview-configuration';
      details.append(
        node('summary', 'Preview configuration'),
        record(state.simulationPreview.configuration, 'Preview configuration'),
      );
      target.append(details);
    }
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
    const evaluationPassed =
      measurement?.evaluation_passed ?? run.agent_passed ?? run.evaluation_passed;
    $('run-summary').textContent = runSummary(run, evaluationPassed);
    renderExecutionScope({
      ...run,
      ...(measurement && typeof measurement === 'object' ? measurement : {}),
    });
    if (state.tab === 'outcome') {
      renderOutcome();
      return;
    }
    if (state.tab === 'raw') {
      const links = node('div', null, 'center-downloads');
      const downloads = ['run.json', 'artifacts.json'];
      if (state.artifacts.some((artifact) => artifact.name === 'generator.json'))
        downloads.push('generator.json');
      if (state.artifacts.some((artifact) => artifact.name === 'planner_output.json'))
        downloads.push('planner_output.json');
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
  async function saveRegression() {
    const title = $('regression-title').value.trim();
    if (!state.run?.id) throw new Error('Open a run before saving a regression.');
    if (!title) throw new Error('Enter a title before saving a regression.');
    const data = await request(`${runPath()}/regression`, { title });
    const version = data.version;
    if (!version?.id) throw new Error('The server did not return a regression version.');
    await loadScenarioVersions();
    $('scenario-version').value = String(version.id);
    state.versionDetail = version;
    renderScenarioVersionDetail();
    notice(`Saved regression ${versionTitle(version)}. Review it before running.`);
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
  $('simulation-family').addEventListener('change', () => {
    state.familyId = $('simulation-family').value;
    state.simulationPreview = null;
    $('simulation-preview').hidden = true;
    renderFamilyDetails();
    updateControls();
  });
  $('preview-cases').addEventListener('click', () => safely(previewSimulations));
  $('scenario-version').addEventListener('change', () => {
    state.versionDetail = null;
    renderScenarioVersionDetail();
    updateControls();
  });
  $('inspect-version').addEventListener('click', () => safely(inspectScenarioVersion));
  $('compare-run').addEventListener('click', () => safely(compareRun));
  $('save-regression').addEventListener('click', () => safely(saveRegression));
  for (const link of document.querySelectorAll('[data-run-scope]'))
    link.addEventListener('click', () => {
      $('run-scope').value = link.dataset.runScope;
      state.scope = $('run-scope').value;
      safely(loadRuns);
    });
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
  function consumePlanningDraft() {
    const key = 'vayca.lab.planningDraft';
    let raw;
    try {
      raw = sessionStorage.getItem(key);
      sessionStorage.removeItem(key);
    } catch {
      return;
    }
    if (!raw) return;
    if (!raw.trim()) return;
    $('plan-message').value = raw.trim();
    $('plan-form').classList.add('is-selected');
    $('session-note').textContent = 'Draft handed off from Playground. Review before submitting.';
    setTimeout(() => $('plan-message').focus(), 0);
  }
  consumePlanningDraft();
  safely(async () => {
    const auth = await request('/auth/me');
    if (!auth.member) {
      location.assign('/admin/lab/login');
      return;
    }
    state.member = auth.member;
    state.csrf = auth.csrf_token;
    await refreshStatus();
    await refreshSimulations();
    await loadScenarioVersions();
    await loadRuns();
    await loadMembers();
    const runId = new URL(location.href).searchParams.get('run');
    if (runId) await openRun(runId);
    notice('Ready. Runs start personal; share individual runs with your team when useful.');
  });
})();
