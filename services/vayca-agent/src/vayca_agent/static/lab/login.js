(() => {
  const $ = (id) => document.getElementById(id);
  const token = new URLSearchParams(location.hash.slice(1)).get('setup');
  // Keep the credential only in memory, out of history and subsequent URLs.
  if (location.hash) history.replaceState(null, '', location.pathname + location.search);
  let mode = token ? 'setup' : 'login';
  let options = null;
  let csrf = null;
  let busy = false;

  function status(message, error = false) {
    $('login-status').textContent = message;
    $('login-status').classList.toggle('is-error', error);
  }

  function render() {
    const setup = mode === 'setup' || mode === 'bootstrap';
    const copy = {
      login: ['Welcome back.', 'Sign in with your Lab account.', 'Sign in'],
      setup: [
        'Set your password.',
        'Accept your invitation or reset your Lab password.',
        'Save password',
      ],
      reset: ['Reset your password.', 'Request a password reset link by email.', 'Send reset link'],
      bootstrap: [
        'Set up workspace owner.',
        'Use the configured owner email and existing Lab admin password.',
        'Create owner account',
      ],
    }[mode];
    $('login-title').textContent = copy[0];
    $('login-description').textContent = copy[1];
    $('login-submit').textContent = busy ? 'Please wait…' : copy[2];
    $('email-label').hidden = mode === 'setup';
    $('email').required = mode !== 'setup';
    $('email').disabled = busy || mode === 'setup';
    $('password-label').hidden = mode === 'reset';
    $('password').required = mode !== 'reset';
    $('password').disabled = busy || mode === 'reset';
    $('password').autocomplete = setup ? 'new-password' : 'current-password';
    $('password').minLength = setup ? 12 : 1;
    $('password').maxLength = 128;
    $('password').placeholder = setup ? '12–128 characters' : '';
    $('confirm-label').hidden = !setup;
    $('password-confirm').required = setup;
    $('password-confirm').disabled = busy || !setup;
    $('admin-password-label').hidden = mode !== 'bootstrap';
    $('admin-password').required = mode === 'bootstrap';
    $('admin-password').disabled = busy || mode !== 'bootstrap';
    $('forgot-password').hidden = mode !== 'login';
    $('back-login').hidden = mode === 'login';
    $('owner-setup').hidden = mode !== 'login' || options?.owner_setup_available !== true;
    $('login-submit').disabled = busy || (mode === 'reset' && options?.email_available === false);
    for (const id of ['forgot-password', 'back-login', 'owner-setup']) $(id).disabled = busy;
  }

  function changeMode(next) {
    mode = next;
    $('password').value = '';
    $('password-confirm').value = '';
    $('admin-password').value = '';
    $('password-confirm').setCustomValidity('');
    status(
      mode === 'reset' && options?.email_available === false
        ? 'Email delivery is not configured. Ask the workspace owner to configure email before requesting a reset.'
        : '',
      mode === 'reset' && options?.email_available === false,
    );
    render();
  }

  $('forgot-password').addEventListener('click', () => changeMode('reset'));
  $('back-login').addEventListener('click', () => changeMode('login'));
  $('owner-setup').addEventListener('click', () => changeMode('bootstrap'));
  $('password-confirm').addEventListener('input', () =>
    $('password-confirm').setCustomValidity(''),
  );
  $('password').addEventListener('input', () => $('password-confirm').setCustomValidity(''));
  $('login-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy) return;
    if (
      ['setup', 'bootstrap'].includes(mode) &&
      $('password').value !== $('password-confirm').value
    ) {
      $('password-confirm').setCustomValidity('Passwords must match.');
      $('password-confirm').reportValidity();
      return;
    }
    const body =
      mode === 'setup'
        ? { token, password: $('password').value }
        : mode === 'reset'
          ? { email: $('email').value.trim() }
          : { email: $('email').value.trim(), password: $('password').value };
    if (mode === 'bootstrap') body.admin_password = $('admin-password').value;
    busy = true;
    status('');
    render();
    try {
      const headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
      if (csrf) headers['X-CSRF-Token'] = csrf;
      const response = await fetch(`/v1/admin/lab/auth/${mode}`, {
        method: 'POST',
        credentials: 'same-origin',
        headers,
        body: JSON.stringify(body),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok)
        throw new Error(
          typeof data.detail === 'string'
            ? data.detail
            : `Request failed (${response.status}). Please try again.`,
        );
      if (data.csrf_token) csrf = data.csrf_token;
      if (mode === 'reset') {
        status(
          'If an eligible account exists, a password reset link will be sent. Check your email.',
        );
      } else if (mode === 'setup' && !data.member) {
        changeMode('login');
        status('Password saved. Sign in to continue.');
      } else {
        location.assign('/admin/lab');
      }
      $('password').value = '';
      $('password-confirm').value = '';
      $('admin-password').value = '';
    } catch (error) {
      status(error.message, true);
    } finally {
      busy = false;
      render();
    }
  });

  render();
  fetch('/v1/admin/lab/auth/options', {
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
  })
    .then(async (response) => {
      if (!response.ok)
        throw new Error(
          'Account options unavailable. Refresh to check owner setup and email delivery.',
        );
      options = await response.json();
      csrf = options.csrf_token || null;
      render();
    })
    .catch((error) => status(error.message, true));
})();
