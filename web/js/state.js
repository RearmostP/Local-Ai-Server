/* מצב משותף של הממשק המחובר.
   agent מתחיל null: האג'נט הפעיל נקבע רק מרשימת האג'נטים מהשרת
   (js/main.js), בלי ברירת מחדל קשיחה שיכולה לרוץ לפני הרשימה. */
const AppState = {
  sidebarOpen: window.innerWidth >= 768,
  rootMode: false,
  settingsView: 'home',
  agent: null,
  agentName: '',
  agents: [],
  session: 'web-' + Date.now(),
  attachment: null,
  sending: false,
  currentRequest: null,
  engines: {},
  engineBusy: false,
  selectedEngine: null,
  hardwareTimer: null,
};
const isMobile = () => window.innerWidth < 768;
