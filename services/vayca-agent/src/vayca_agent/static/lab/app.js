(() => {
  const state = { sessionId: null, polling: false, evalResult: null };
  const $ = (id) => document.getElementById(id);
  const setStatus = (text, bad = false) => {
    $('status').textContent = text;
    $('status').style.color = bad ? '#9b3f35' : '';
  };
  const request = async (path, options = {}) => {
    const response = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
    return body;
  };
  const render = (view) => {
    $('session-label').textContent = `${view.mode} · ${view.session_id.slice(0, 8)}`;
    $('state').textContent = JSON.stringify(view.final_state, null, 2);
    const budget = view.daily_model_budget || {};
    $('budget').textContent = budget.limit_usd
      ? `Live-model budget today: $${budget.used_usd} / $${budget.limit_usd}`
      : 'Live-model budget: —';
    const transcript = $('transcript');
    transcript.replaceChildren();
    (view.transcript || []).forEach((item) => {
      const bubble = document.createElement('div');
      bubble.className = `message ${item.role === 'user' ? 'user' : 'assistant'}`;
      bubble.append(document.createTextNode(item.text || ''));
      if (item.question_key) {
        const key = document.createElement('small');
        key.textContent = `question: ${item.question_key}`;
        bubble.append(key);
      }
      transcript.append(bubble);
    });
    const approvals = $('approvals');
    approvals.replaceChildren();
    const pending = (view.approvals || []).filter((item) => item.status === 'pending');
    if (!pending.length) approvals.textContent = 'No pending actions.';
    pending.forEach((item) => {
      const card = document.createElement('div');
      card.className = 'approval';
      const title = document.createElement('strong');
      title.textContent = item.title || item.action_type || 'Simulated action';
      card.append(title);
      const description = document.createElement('p');
      description.textContent =
        item.description || 'Approval is required before a simulated mutation.';
      card.append(description);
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
        button.onclick = () => decide(item.id, approved);
        actions.append(button);
      });
      card.append(actions);
      approvals.append(card);
    });
    const runs = $('runs');
    runs.replaceChildren();
    if (!(view.runs || []).length) runs.textContent = 'No runs yet.';
    (view.runs || []).forEach((item) => {
      const row = document.createElement('div');
      row.className = 'run';
      const left = document.createElement('div');
      const strong = document.createElement('strong');
      strong.textContent = `${item.task_type} · ${item.status}`;
      const meta = document.createElement('span');
      const route = item.routing_decision?.route ? ` · ${item.routing_decision.route}` : '';
      meta.textContent = `run ${item.run_id} · ${item.model_calls} model calls · ${item.latency_ms}ms${route}`;
      left.append(strong, document.createElement('br'), meta);
      const feedback = document.createElement('button');
      feedback.className = 'button quiet';
      feedback.type = 'button';
      feedback.textContent = 'Feedback';
      feedback.onclick = () => giveFeedback(item.run_id);
      row.append(left, feedback);
      runs.append(row);
    });
    $('send').disabled = false;
    $('reset-session').disabled = false;
    $('export').disabled = false;
    renderEvaluation();
  };
  const renderEvaluation = () => {
    $('evaluation').textContent = state.evalResult
      ? JSON.stringify(state.evalResult, null, 2)
      : 'No evaluation run yet.';
    const actions = $('evaluation-actions');
    actions.replaceChildren();
    (state.evalResult?.evaluations || []).forEach((evaluation) => {
      const row = document.createElement('div');
      row.className = 'evaluation-action';
      const label = document.createElement('span');
      label.textContent = `${evaluation.case_id} · ${evaluation.status}`;
      row.append(label);
      if (!evaluation.candidate_id) {
        const accept = document.createElement('button');
        accept.className = 'button quiet';
        accept.type = 'button';
        accept.textContent = 'Accept as regression case';
        accept.onclick = async () => {
          const note = window.prompt('Why should this become a protected case?', '') ?? '';
          try {
            const result = await request(
              `/v1/admin/lab/cases/${encodeURIComponent(evaluation.case_id)}/accept`,
              {
                method: 'POST',
                body: JSON.stringify({ session_id: state.sessionId, note }),
              },
            );
            evaluation.candidate_id = result.candidate_id;
            evaluation.candidate_status = result.status;
            renderEvaluation();
            setStatus('Regression draft recorded; add it to Git after review.');
          } catch (error) {
            setStatus(error.message, true);
          }
        };
        row.append(accept);
      } else {
        const candidateStatus = document.createElement('small');
        candidateStatus.textContent = `candidate ${evaluation.candidate_status}`;
        row.append(candidateStatus);
        if (evaluation.candidate_status === 'draft') {
          for (const [labelText, approved] of [
            ['Approve', true],
            ['Reject', false],
          ]) {
            const button = document.createElement('button');
            button.className = `button ${approved ? '' : 'quiet'}`;
            button.type = 'button';
            button.textContent = labelText;
            button.onclick = async () => {
              try {
                const result = await request(
                  `/v1/admin/lab/candidates/${evaluation.candidate_id}/${
                    approved ? 'approve' : 'reject'
                  }`,
                  {
                    method: 'POST',
                    body: JSON.stringify({ session_id: state.sessionId, note: '' }),
                  },
                );
                evaluation.candidate_status = result.status;
                renderEvaluation();
                setStatus(`Candidate ${result.status}; Git review is still required.`);
              } catch (error) {
                setStatus(error.message, true);
              }
            };
            row.append(button);
          }
        }
      }
      actions.append(row);
    });
  };
  const refresh = async () => {
    if (state.sessionId) render(await request(`/v1/admin/lab/sessions/${state.sessionId}`));
  };
  const poll = async (statusUrl) => {
    state.polling = true;
    for (let index = 0; index < 90; index += 1) {
      const job = await request(statusUrl);
      setStatus(`Worker status: ${job.status}${job.stage ? ` · ${job.stage}` : ''}`);
      if (!['pending', 'running'].includes(job.status)) {
        state.polling = false;
        await refresh();
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, 800));
    }
    state.polling = false;
    setStatus('The durable job is still running; refresh to continue watching.', true);
  };
  const create = async (mode = $('mode').value) => {
    try {
      setStatus('Creating synthetic session…');
      const result = await request('/v1/admin/lab/sessions', {
        method: 'POST',
        body: JSON.stringify({ mode }),
      });
      state.sessionId = result.session_id;
      await refresh();
      setStatus(`Ready in ${result.mode} mode. No channel delivery is enabled.`);
    } catch (error) {
      setStatus(error.message, true);
    }
  };
  const loadSuites = async () => {
    try {
      const result = await request('/v1/admin/lab/suites');
      const suite = result.suites?.[0];
      const health = result.judge?.health;
      $('suite-health').textContent = suite
        ? `${suite.case_count} protected cases · ${result.judge?.model || 'judge'} · ${
            health?.model_available
              ? 'Ollama model available'
              : 'Ollama unavailable or model missing (runs will be blocked)'
          }`
        : 'No evaluation suite is available.';
    } catch (error) {
      $('suite-health').textContent = error.message;
    }
  };
  const runEvaluation = async () => {
    if (!state.sessionId) await create('mock');
    try {
      setStatus('Replaying protected cases…');
      const result = await request('/v1/admin/lab/evaluations', {
        method: 'POST',
        body: JSON.stringify({
          suite_id: 'traveler-protected',
          mode: $('eval-mode').value,
          session_id: state.sessionId,
          calibration_ok: $('calibrated').checked,
        }),
      });
      state.evalResult = result;
      renderEvaluation();
      setStatus(`Evaluation finished: ${result.status}. Hard checks remain authoritative.`);
    } catch (error) {
      setStatus(error.message, true);
    }
  };
  const decide = async (approvalId, approved) => {
    try {
      setStatus('Recording simulated decision…');
      const result = await request(
        `/v1/admin/lab/sessions/${state.sessionId}/approvals/${approvalId}`,
        { method: 'POST', body: JSON.stringify({ approved, response: '' }) },
      );
      if (result.worker_trigger?.status === 'failed')
        await request(
          `/v1/admin/lab/jobs/${result.work_id}/trigger?session_id=${state.sessionId}`,
          { method: 'POST' },
        );
      if (result.status_url) await poll(result.status_url);
      else await refresh();
    } catch (error) {
      setStatus(error.message, true);
    }
  };
  const giveFeedback = async (runId) => {
    const correction = window.prompt('Correction note (optional):', '') ?? '';
    const helpful = window.confirm('Was this response helpful?');
    try {
      await request(`/v1/admin/lab/sessions/${state.sessionId}/feedback`, {
        method: 'POST',
        body: JSON.stringify({ run_id: runId, helpful, correction: correction || null }),
      });
      await refresh();
      setStatus('Feedback recorded as review input, not truth.');
    } catch (error) {
      setStatus(error.message, true);
    }
  };
  $('new-session').onclick = () => create();
  $('run-evaluation').onclick = runEvaluation;
  $('reset-session').onclick = async () => {
    try {
      const result = await request(`/v1/admin/lab/sessions/${state.sessionId}/reset`, {
        method: 'POST',
      });
      state.sessionId = result.session_id;
      await refresh();
      setStatus('Reset complete: this is a new isolated synthetic session.');
    } catch (error) {
      setStatus(error.message, true);
    }
  };
  $('message-form').onsubmit = async (event) => {
    event.preventDefault();
    const text = $('message').value.trim();
    if (!text || !state.sessionId || state.polling) return;
    $('message').value = '';
    try {
      const result = await request(`/v1/admin/lab/sessions/${state.sessionId}/messages`, {
        method: 'POST',
        body: JSON.stringify({ text }),
      });
      if (result.worker_trigger?.status === 'failed') {
        setStatus('Worker start failed; retrying the durable job…', true);
        await request(
          `/v1/admin/lab/jobs/${result.work_id}/trigger?session_id=${state.sessionId}`,
          { method: 'POST' },
        );
      } else {
        setStatus('Queued on the durable inbox…');
      }
      await poll(result.status_url);
    } catch (error) {
      setStatus(error.message, true);
    }
  };
  $('export').onclick = async () => {
    try {
      const expected = $('expected').value.trim() ? JSON.parse($('expected').value) : {};
      const result = await request(`/v1/admin/lab/sessions/${state.sessionId}/export`, {
        method: 'POST',
        body: JSON.stringify({ expected, reviewed: $('reviewed').checked }),
      });
      const blob = new Blob([result.jsonl], { type: 'application/x-ndjson' });
      const link = document.createElement('a');
      link.href = URL.createObjectURL(blob);
      link.download = `${result.case.case_id}.jsonl`;
      link.click();
      URL.revokeObjectURL(link.href);
      setStatus('Exported a reviewable regression case.');
    } catch (error) {
      setStatus(error.message, true);
    }
  };
  loadSuites();
  create();
})();
