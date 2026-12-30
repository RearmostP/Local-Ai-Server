/* עזרי תצוגה משותפים: גדלי קבצים וזיכרון ששוחרר */
function fmtSize(n){
  if(n >= 1024*1024) return (n/1024/1024).toFixed(1) + ' MB';
  if(n >= 1024) return Math.round(n/1024) + ' KB';
  return n + ' B';
}
function fmtFreed(mib) {
  if (typeof mib !== 'number') return '—';
  return mib >= 1024 ? (mib / 1024).toFixed(1) + ' GB'
    : Math.round(mib) + ' MB';
}
