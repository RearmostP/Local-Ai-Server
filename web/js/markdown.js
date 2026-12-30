/* Markdown להודעות אג'נט בלבד: כותרות, הדגשה, טבלאות, קישורים, קוד, רשימות.
   קודם בורחים מ-HTML, ורק אז בונים תגיות בטוחות משלנו. */

function escMd(s) {
  /* תווי הבקרה \u0001/\u0002 הם ה-placeholders של inlineMd; מסירים
     אותם מהקלט כדי שטקסט זר לא יתחזה ל-placeholder */
  return String(s)
    .replace(/[\u0001\u0002]/g, '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/* עיצוב בתוך שורה: קוד, קישורים, הדגשה, נטוי.
   חלקים שכבר הפכו ל-HTML נשמרים בצד, כדי שעיצוב נוסף לא ייגע בהם. */
function inlineMd(s) {
  const stash = [];
  const keep = html => {
    stash.push(html);
    return '\u0001' + (stash.length - 1) + '\u0002';
  };

  let out = escMd(s);

  /* קוד בתוך שורה: `code` */
  out = out.replace(/`([^`\n]+)`/g, (m, code) => keep('<code>' + code + '</code>'));

  /* קישור Markdown: [טקסט](כתובת) */
  out = out.replace(/\[([^\]\n]+)\]\((https?:[^)\s]+)\)/g, (m, text, url) =>
    keep('<a href="' + url + '" target="_blank" rel="noopener">' + inlineMd(text) + '</a>'));

  /* כתובת חשופה הופכת לקישור, בלי סימני פיסוק שנדבקו בסוף המשפט */
  out = out.replace(/https?:\/\/[^\s<]+/g, url => {
    let tail = '';
    while (/[.,;:!?]$/.test(url)) { tail = url.slice(-1) + tail; url = url.slice(0, -1); }
    while (url.endsWith(')') && !url.includes('(')) { tail = ')' + tail; url = url.slice(0, -1); }
    return keep('<a href="' + url + '" target="_blank" rel="noopener">' + url + '</a>') + tail;
  });

  out = out
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/__([^_\n]+)__/g, '<strong>$1</strong>')
    .replace(/~~([^~\n]+)~~/g, '<del>$1</del>')
    .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
    .replace(/(^|[\s(])_([^_\n]+)_(?=[\s).,;:!?]|$)/g, '$1<em>$2</em>');

  return out.replace(/\u0001(\d+)\u0002/g, (m, n) => stash[Number(n)]);
}

/* שורת טבלה לתאים: עם או בלי | בקצוות, עם רווחים, ועם \| בתוך תא */
function tableCells(line) {
  let s = line.trim().replace(/\\\|/g, '\u0003');
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|')) s = s.slice(0, -1);
  return s.split('|').map(c => c.trim().replace(/\u0003/g, '|'));
}

/* שורת הפרדה של טבלה: |---|:---:|--- וכדומה, גם בלי | בקצוות */
function isTableSeparator(line) {
  if (!line || !line.includes('-')) return false;
  const cells = tableCells(line);
  return cells.length > 0 && cells.every(c => /^:?-{1,}:?$/.test(c));
}

function isTableRow(line) {
  return !!line && line.includes('|') && line.trim() !== '';
}

/* טבלה אחת שלמה, גם אם יש שורות ריקות או שורת הפרדה נוספת באמצע.
   מחזיר [html, אינדקס השורה הבאה]. */
function renderTable(lines, start, hasHeader) {
  let i = start;
  let head = '';
  if (hasHeader) {
    head = '<thead><tr>' +
      tableCells(lines[i]).map(c => '<th>' + inlineMd(c) + '</th>').join('') +
      '</tr></thead>';
    i += 2; /* שורת כותרת + שורת הפרדה */
  }
  let rows = '';
  while (i < lines.length) {
    const line = lines[i];
    if (isTableSeparator(line)) { i++; continue; }
    if (isTableRow(line)) {
      rows += '<tr>' +
        tableCells(line).map(c => '<td>' + inlineMd(c) + '</td>').join('') +
        '</tr>';
      i++;
      continue;
    }
    /* שורה ריקה או תו בודד בין שורות טבלה לא שוברים את הטבלה,
       כל עוד השורה הבאה ממשיכה אותה */
    if ((line.trim() === '' || /^[/\\|.\-—–\s]+$/.test(line)) &&
        i + 1 < lines.length && isTableRow(lines[i + 1])) {
      i++;
      continue;
    }
    break;
  }
  const html = '<div class="tablewrap"><table>' + head +
    '<tbody>' + rows + '</tbody></table></div>';
  return [html, i];
}

/* צביעת סינטקס בבלוק קוד, highlight.js מקומי ב-js/vendor.
   שפה מוכרת נצבעת, אחרת טקסט רגיל בורח מ-HTML. highlight.js עצמו
   בורח מהקוד לפני שהוא מוסיף תגיות צבע משלו. */
const LANG_ALIASES = {
  shell: 'bash', zsh: 'bash', htm: 'xml', xhtml: 'xml',
  jsx: 'javascript', tsx: 'typescript', py3: 'python',
};
function highlightCode(code, lang) {
  const name = LANG_ALIASES[String(lang || '').toLowerCase()] ||
    String(lang || '').toLowerCase();
  if (name && typeof hljs !== 'undefined' && hljs.getLanguage(name)) {
    try {
      return hljs.highlight(code, { language: name }).value;
    } catch (e) { /* נופלים לטקסט רגיל למטה */ }
  }
  return escMd(code);
}

function isBlockStart(lines, i) {
  const line = lines[i];
  return /^\s*(```|~~~)/.test(line) ||
    /^#{1,6}\s/.test(line) ||
    /^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line) ||
    /^\s*>\s?/.test(line) ||
    /^\s*[-*+]\s+/.test(line) ||
    /^\s*\d+[.)]\s+/.test(line) ||
    (isTableRow(line) && i + 1 < lines.length && isTableSeparator(lines[i + 1]));
}

function markdown(text) {
  const lines = String(text == null ? '' : text)
    .replace(/[\u0001\u0002]/g, '').replace(/\r\n?/g, '\n').split('\n');
  let html = '';
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (line.trim() === '') { i++; continue; }

    /* בלוק קוד: ```lang ... ``` — תמיד משמאל לימין, עם גלילה אופקית */
    const fence = line.match(/^\s*(```+|~~~+)\s*([\w+-]*)\s*$/);
    if (fence) {
      const marker = fence[1][0];
      const lang = fence[2] || '';
      const code = [];
      i++;
      while (i < lines.length &&
             !new RegExp('^\\s*' + (marker === '`' ? '```+' : '~~~+') + '\\s*$').test(lines[i])) {
        code.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++; /* שורת הסגירה */
      html += '<pre dir="ltr"><code class="hljs' +
        (lang ? ' language-' + escMd(lang) : '') + '">' +
        highlightCode(code.join('\n'), lang) + '</code></pre>';
      continue;
    }

    /* טבלה עם כותרת ושורת הפרדה */
    if (isTableRow(line) && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const [tableHtml, next] = renderTable(lines, i, true);
      html += tableHtml;
      i = next;
      continue;
    }

    /* שורות | בלי שורת הפרדה תקינה עדיין מוצגות כטבלה, לא כטקסט גולמי */
    if (isTableRow(line) && i + 1 < lines.length && isTableRow(lines[i + 1])) {
      const [tableHtml, next] = renderTable(lines, i, false);
      html += tableHtml;
      i = next;
      continue;
    }

    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      const level = Math.min(heading[1].length + 1, 4);
      html += '<h' + level + '>' + inlineMd(heading[2].trim()) + '</h' + level + '>';
      i++;
      continue;
    }

    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { html += '<hr>'; i++; continue; }

    /* ציטוט: שורות > רצופות */
    if (/^\s*>\s?/.test(line)) {
      const quoted = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quoted.push(lines[i].replace(/^\s*>\s?/, ''));
        i++;
      }
      html += '<blockquote>' + markdown(quoted.join('\n')) + '</blockquote>';
      continue;
    }

    /* רשימה לא ממוספרת */
    if (/^\s*[-*+]\s+/.test(line)) {
      let items = '';
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items += '<li>' + inlineMd(lines[i].replace(/^\s*[-*+]\s+/, '')) + '</li>';
        i++;
      }
      html += '<ul>' + items + '</ul>';
      continue;
    }

    /* רשימה ממוספרת */
    if (/^\s*\d+[.)]\s+/.test(line)) {
      let items = '';
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        items += '<li>' + inlineMd(lines[i].replace(/^\s*\d+[.)]\s+/, '')) + '</li>';
        i++;
      }
      html += '<ol>' + items + '</ol>';
      continue;
    }

    /* פסקה: שורות רצופות עד שורה ריקה או תחילת בלוק אחר */
    const para = [line];
    i++;
    while (i < lines.length && lines[i].trim() !== '' && !isBlockStart(lines, i)) {
      para.push(lines[i]);
      i++;
    }
    html += '<p>' + para.map(inlineMd).join('<br>') + '</p>';
  }

  return html;
}
