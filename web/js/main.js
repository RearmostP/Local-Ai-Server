/* אתחול: סרגל, אג'נטים, היסטוריה, מצב מנועים */
window.addEventListener('resize', () => {
  if (!isMobile() && !document.getElementById('sidebarBackdrop').classList.contains('hidden')) {
    applySidebarState();
  }
});
applySidebarState();
(async () => {
  try {
    const [agents, status] = await Promise.all([apiGet('/api/agents'), apiGet('/api/status')]);
    AppState.engines = status || {};
    renderAgents(agents.agents || []);
    renderEngines();
    const first = AppState.agents[0];
    if (first) { AppState.agent = first.id; AppState.agentName = first.name; }
    const basalt = AppState.engines.basalt && AppState.engines.basalt.state === 'loaded';
    document.getElementById('welcomeText').textContent =
      'שלום! אני ' + AppState.agentName + '. ' +
      (basalt ? 'המוח טעון ומוכן.' : 'המוח כבוי כרגע, אפשר להדליק בהגדרות, מנוע ומודלים.');
  } catch (e) { /* השרת לא זמין, הממשק נשאר */ }
  loadHistory();
})();
