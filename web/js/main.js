/* אתחול: סרגל, אג'נטים, היסטוריה, מצב מנועים.
   ההיסטוריה נטענת רק אחרי שהאג'נט הפעיל נקבע מהרשימה מהשרת,
   כדי לא לבקש שיחות של אג'נט ברירת מחדל בזמן שהרשימה בדרך. */
window.addEventListener('resize', () => {
  if (!isMobile() && !document.getElementById('sidebarBackdrop').classList.contains('hidden')) {
    applySidebarState();
  }
});
applySidebarState();
(async () => {
  const [agentsResult, statusResult] = await Promise.allSettled([
    apiGet('/api/agents'), apiGet('/api/status'),
  ]);
  if (statusResult.status === 'fulfilled') {
    AppState.engines = statusResult.value || {};
    /* מנוע שכבר טוען בעליית העמוד (מפעולה אחרת): עוקבים
       אחריו עד שהוא לא ב-loading יותר */
    syncLoadingPolling();
  }
  renderEngines();
  if (agentsResult.status === 'fulfilled') {
    const list = agentsResult.value.agents || [];
    const first = list.filter(a => !a.root)[0];
    if (first) { AppState.agent = first.id; AppState.agentName = first.name; }
    renderAgents(list);
  }
  const welcome = document.getElementById('welcomeText');
  if (!AppState.agent) {
    welcome.textContent = 'שלום! לא הצלחתי לטעון את רשימת האג׳נטים מהשרת.';
  } else if (statusResult.status !== 'fulfilled') {
    welcome.textContent = 'שלום! אני ' + AppState.agentName +
      '. מצב המוח לא ידוע כרגע, אפשר לבדוק בהגדרות, מנוע ומודלים.';
  } else {
    const basalt = AppState.engines.basalt &&
      AppState.engines.basalt.state === 'loaded';
    welcome.textContent = 'שלום! אני ' + AppState.agentName + '. ' +
      (basalt ? 'המוח טעון ומוכן.'
              : 'המוח כבוי כרגע, אפשר להדליק בהגדרות, מנוע ומודלים.');
  }
  if (AppState.agent) loadHistory();
})();
