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
    const states = Object.values(AppState.engines || {})
      .map(e => e && e.state);
    welcome.textContent = 'שלום! אני ' + AppState.agentName + '. ' +
      (states.includes('loaded') ? 'המוח טעון ומוכן.'
       : states.includes('on')
         ? 'המנוע דלוק אבל אין מודל טעון, אפשר לטעון בהגדרות, מנוע ומודלים.'
         : 'המוח כבוי כרגע, אפשר להדליק בהגדרות, מנוע ומודלים.');
  }
  if (AppState.agent) loadHistory();
})();
