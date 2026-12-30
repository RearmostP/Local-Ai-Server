/* מצב משותף של הממשק. מוק בלבד, בלי חיבור לשרת. */
const AppState = {
  sidebarOpen: window.innerWidth >= 768,
  rootMode: false,
  settingsView: 'home',
};
const isMobile = () => window.innerWidth < 768;
