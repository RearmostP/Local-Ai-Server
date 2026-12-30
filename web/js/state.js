/* מצב משותף של הממשק המחובר */
const AppState = {
  sidebarOpen: window.innerWidth >= 768,
  rootMode: false,
  settingsView: 'home',
  agent: 'adam',
  agentName: 'אדם',
  agents: [],
  session: 'web-' + Date.now(),
  attachment: null,
  sending: false,
  engines: {},
  engineBusy: false,
  selectedEngine: null,
};
const isMobile = () => window.innerWidth < 768;
