(() => {
  const base = '/v1/admin/lab';
  const $ = (id) => document.getElementById(id);
  const state = { sessionId: null, csrf: null, busy: false };

  function node(tag, content, className) {
    const element = document.createElement(tag);
    if (content != null) element.textContent = String(content);
    if (className) element.className = className;
    return element;
  }

  async function request(path, body) {
    if (body !== undefined && !state.csrf) {
      const auth = await request('/auth/me');
      state.csrf = auth.csrf_token;
    }
    const headers = { Accept: 'application/json' };
    if (body !== undefined) {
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
    if (!response.ok) {
      throw new Error(
        typeof data?.detail === 'string' ? data.detail : `Request failed (${response.status})`,
      );
    }
    return data;
  }

  function renderTranscript(view) {
    const target = $('mock-transcript');
    const messages = Array.isArray(view?.transcript) ? view.transcript : [];
    if (!messages.length) {
      target.textContent = 'No messages recorded yet.';
      return;
    }
    target.replaceChildren(
      ...messages.map((message) => {
        const item = document.createElement('article');
        item.className = 'center-record';
        item.append(
          node('strong', message.role === 'assistant' ? 'VAYCA' : 'Mock traveler'),
          node('p', message.text || ''),
          node('small', `${message.transport || 'private inbox'} · ${message.at || ''}`),
        );
        return item;
      }),
    );
  }

  function renderReview(review, view) {
    const panel = $('mock-consumer-review');
    const content = $('mock-review-content');
    const finalState = view?.final_state || {};
    const itinerary = finalState.itinerary;
    const suggestions = Array.isArray(review?.suggestions) ? review.suggestions : [];
    const luna = review?.luna || {};
    $('mock-review-source').textContent = review?.source || 'review unavailable';
    content.replaceChildren(
      node(
        'p',
        itinerary
          ? `Itinerary: ${finalState.destination || 'destination not recorded'} · ${
              Array.isArray(itinerary.days) ? itinerary.days.length : 0
            } day(s)`
          : 'Itinerary is not available yet.',
        'center-note',
      ),
      node(
        'p',
        `Luna Max: ${luna.status || 'unavailable'}${
          luna.reason ? ` · ${luna.reason.replaceAll('_', ' ')}` : ''
        }`,
        'center-note',
      ),
      suggestions.length
        ? node('ul', null, 'center-fact-list')
        : node('p', 'No review suggestions were recorded for this itinerary.', 'center-note'),
    );
    const list = content.querySelector('ul');
    if (list) {
      list.replaceChildren(
        ...suggestions.map((suggestion) => {
          const item = document.createElement('li');
          item.append(
            node('strong', suggestion.title || 'Suggestion'),
            node('p', suggestion.suggestion || ''),
            node(
              'small',
              `Evidence: ${suggestion.evidence || 'not recorded'} · Impact: ${
                suggestion.impact || 'not recorded'
              } · Confidence: ${
                suggestion.confidence == null ? 'not recorded' : suggestion.confidence
              }`,
            ),
          );
          return item;
        }),
      );
    }
    panel.hidden = false;
  }

  function showError(error) {
    const target = $('mock-error');
    target.textContent = error instanceof Error ? error.message : String(error);
    target.hidden = false;
  }

  async function send(event) {
    event.preventDefault();
    if (state.busy) return;
    state.busy = true;
    $('mock-error').hidden = true;
    $('mock-send').disabled = true;
    $('mock-new').disabled = true;
    try {
      const text = $('mock-text').value.trim();
      const sender = $('mock-sender').value.trim();
      const payload = await request('/mock-webhook', {
        ...(state.sessionId ? { session_id: state.sessionId } : {}),
        sender,
        text,
        message_id: `mock-${crypto.randomUUID()}`,
      });
      state.sessionId = payload.session_id;
      $('mock-session-note').textContent =
        `Synthetic session ${state.sessionId} · ${payload.processing}`;
      renderTranscript(payload.view);
      renderReview(payload.consumer_review, payload.view);
    } catch (error) {
      showError(error);
    } finally {
      state.busy = false;
      $('mock-send').disabled = false;
      $('mock-new').disabled = false;
    }
  }

  $('mock-webhook-form').addEventListener('submit', send);
  $('mock-new').addEventListener('click', () => {
    state.sessionId = null;
    $('mock-session-note').textContent = 'No synthetic instance selected.';
    $('mock-transcript').textContent = 'Send a message to populate the durable transcript.';
    $('mock-consumer-review').hidden = true;
    $('mock-error').hidden = true;
    $('mock-text').value = 'Plan my trip';
  });
})();
