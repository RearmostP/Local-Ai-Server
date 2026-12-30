/* אתחול */
window.addEventListener('resize', () => {
  if (!isMobile() && !document.getElementById('sidebarBackdrop').classList.contains('hidden')) {
    applySidebarState();
  }
});
applySidebarState();
