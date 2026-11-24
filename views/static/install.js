(() => {
  const install = document.getElementById('install-app');
  const help = document.getElementById('install-help');
  const standalone = window.matchMedia('(display-mode: standalone)');
  let pending;
  let installed = standalone.matches || navigator.standalone === true;
  if (!window.isSecureContext || !('serviceWorker' in navigator)) return;
  navigator.serviceWorker.register('/service-worker.js').catch(error => console.warn('Kurulum servisi başlatılamadı', error));
  install.hidden = installed;
  window.addEventListener('beforeinstallprompt', event => {
    event.preventDefault();
    pending = event;
    install.hidden = installed;
  });
  window.addEventListener('appinstalled', () => {
    installed = true;
    install.hidden = true;
    pending = null;
    if (help.open) help.close();
  });
  install.addEventListener('click', async () => {
    if (!pending) {
      help.showModal();
      return;
    }
    const request = pending;
    pending = null;
    try {
      await request.prompt();
      await request.userChoice;
    } catch {
      help.showModal();
    }
  });
})();
