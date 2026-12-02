document.addEventListener('DOMContentLoaded', () => {
  const card = document.getElementById('oauth-done-card');
  const closeBtn = document.getElementById('oauth-done-close-btn');
  if (closeBtn) {
    closeBtn.addEventListener('click', () => {
      try {
        window.close();
      } catch {}
    });
  }
  if (!card) return;
  const payload = {
    type: 'iz_mail_oauth_done',
    flowId: card.dataset.flowId || '',
    status: card.dataset.status || 'error',
    email: card.dataset.email || '',
    message: card.dataset.message || ''
  };
  try {
    if (window.opener && !window.opener.closed) {
      window.opener.postMessage(payload, window.location.origin);
    }
  } catch {}
  try {
    if (typeof BroadcastChannel === 'function') {
      const ch = new BroadcastChannel('iz_mail_oauth');
      ch.postMessage(payload);
      setTimeout(() => {
        try {
          ch.close();
        } catch {}
      }, 250);
    }
  } catch {}
  if (payload.status === 'ok') {
    setTimeout(() => {
      try {
        window.close();
      } catch {}
    }, 1050);
  }
});
