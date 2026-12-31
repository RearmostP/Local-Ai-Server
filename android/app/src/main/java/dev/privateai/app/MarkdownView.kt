package dev.privateai.app
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.*
import android.view.Gravity
import android.view.View
import android.widget.*
/** Native markdown: headings, bold/italic/inline code/links, lists, quote, code blocks with simple syntax highlight + copy, tables in horizontal scroll (no wrapping). */
object MarkdownView {
    fun render(ctx: Context, text: String, onCopy: (String) -> Unit): LinearLayout {
        val root = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }
        val lines = text.lines(); var i = 0
        while (i < lines.size) {
            val line = lines[i]
            when {
                line.startsWith("```") -> {
                    val lang = line.drop(3).trim(); val buf = StringBuilder(); i++
                    while (i < lines.size && !lines[i].startsWith("```")) { buf.appendLine(lines[i]); i++ }
                    i++; root.addView(codeBlock(ctx, buf.toString().trimEnd('\n'), lang, onCopy))
                }
                isTableStart(lines, i) -> {
                    val rows = mutableListOf<List<String>>()
                    rows.add(cells(line)); i += 2
                    while (i < lines.size && lines[i].contains('|') && lines[i].isNotBlank()) { rows.add(cells(lines[i])); i++ }
                    root.addView(table(ctx, rows))
                }
                line.isBlank() -> i++
                line.startsWith("#") -> {
                    val level = line.takeWhile { it == '#' }.length.coerceAtMost(3)
                    root.addView(tv(ctx, inline(line.drop(level).trim()), 22f - level * 2, bold = true)); i++
                }
                line.trim() in setOf("---", "***", "___") -> { root.addView(View(ctx).apply { setBackgroundColor(Color.parseColor("#2A2A2E")); layoutParams = LinearLayout.LayoutParams(-1, 2).apply { setMargins(0, 14, 0, 14) } }); i++ }
                line.trimStart().startsWith(">") -> { root.addView(tv(ctx, inline(line.trimStart().drop(1).trim()), 16f, color = "#C7C7CC").apply { setPadding(18, 4, 18, 4) }); i++ }
                Regex("""^\s*[-*+] """).containsMatchIn(line) -> { root.addView(tv(ctx, inline("•  " + line.replace(Regex("""^\s*[-*+] """), "")), 16f)); i++ }
                Regex("""^\s*\d+[.)] """).containsMatchIn(line) -> { root.addView(tv(ctx, inline(line.trim()), 16f)); i++ }
                else -> {
                    val buf = StringBuilder(line); i++
                    while (i < lines.size && lines[i].isNotBlank() && !lines[i].startsWith("#") && !lines[i].startsWith("```") && !isTableStart(lines, i)) { buf.append('\n').append(lines[i]); i++ }
                    root.addView(tv(ctx, inline(buf.toString()), 16f))
                }
            }
        }
        if (root.childCount == 0) root.addView(tv(ctx, inline(text), 16f))
        return root
    }
    private fun isTableStart(lines: List<String>, i: Int): Boolean =
        i + 1 < lines.size && lines[i].contains('|') && Regex("""^\s*\|?[\s:|-]+\|?\s*$""").matches(lines[i + 1]) && lines[i + 1].contains('-')
    private fun cells(line: String) = line.trim().trim('|').split('|').map { it.trim() }
    private fun table(ctx: Context, rows: List<List<String>>): View {
        val table = TableLayout(ctx).apply { isStretchAllColumns = false }
        rows.forEachIndexed { r, row ->
            val tr = TableRow(ctx)
            row.forEach { cell ->
                tr.addView(TextView(ctx).apply {
                    text = inline(cell); setTextColor(Color.parseColor(if (r == 0) "#F5F5F7" else "#E5E5EA"))
                    textSize = 14f; setSingleLine(true); setPadding(22, 12, 22, 12)
                    if (r == 0) setTypeface(typeface, Typeface.BOLD)
                    setBackgroundColor(Color.parseColor(if (r % 2 == 0) "#161618" else "#1B1B1E"))
                })
            }
            table.addView(tr)
        }
        return HorizontalScrollView(ctx).apply {
            isHorizontalScrollBarEnabled = true; addView(table)
            layoutParams = LinearLayout.LayoutParams(-1, -2).apply { setMargins(0, 8, 0, 8) }
        }
    }
    private fun codeBlock(ctx: Context, code: String, lang: String, onCopy: (String) -> Unit): View {
        val wrap = LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL; setBackgroundColor(Color.parseColor("#111113"))
            setPadding(14, 8, 14, 14); layoutParams = LinearLayout.LayoutParams(-1, -2).apply { setMargins(0, 8, 0, 8) }
        }
        val head = LinearLayout(ctx).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        head.addView(TextView(ctx).apply { text = lang.ifBlank { "code" }; setTextColor(Color.parseColor("#8E8E93")); textSize = 12f; layoutParams = LinearLayout.LayoutParams(0, -2, 1f) })
        head.addView(ImageButton(ctx).apply {
            setImageResource(R.drawable.ic_copy); setBackgroundColor(Color.TRANSPARENT); setPadding(14, 14, 14, 14)
            contentDescription = "העתק קוד"; setOnClickListener { onCopy(code) }
            layoutParams = LinearLayout.LayoutParams(88, 88)
        })
        wrap.addView(head)
        val tv = TextView(ctx).apply {
            text = highlight(code); typeface = Typeface.MONOSPACE; textSize = 13.5f
            setTextColor(Color.parseColor("#E5E5EA")); setSingleLine(false)
            textDirection = View.TEXT_DIRECTION_LTR; gravity = Gravity.START
        }
        wrap.addView(HorizontalScrollView(ctx).apply { addView(tv) })
        return wrap
    }
    private fun highlight(code: String): CharSequence {
        val b = SpannableStringBuilder(code)
        fun color(regex: Regex, hex: String) = regex.findAll(code).forEach {
            b.setSpan(ForegroundColorSpan(Color.parseColor(hex)), it.range.first, it.range.last + 1, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        }
        color(Regex("""\b(fun|val|var|class|object|if|else|for|while|return|import|from|def|print|function|const|let|new|public|private|static|void|int|fn|mut|struct|impl|match|true|false|null|None|True|False)\b"""), "#C792EA")
        color(Regex(""""([^"\\]|\\.)*"|'([^'\\]|\\.)*'"""), "#C3E88D")
        color(Regex("""\b\d+(\.\d+)?\b"""), "#F78C6C")
        color(Regex("""(//|#).*$""", RegexOption.MULTILINE), "#6A737D")
        return b
    }
    fun inline(s: String): CharSequence {
        val b = SpannableStringBuilder(); var i = 0
        while (i < s.length) {
            when {
                s.startsWith("**", i) -> { val e = s.indexOf("**", i + 2); if (e > i) { val st = b.length; b.append(inline(s.substring(i + 2, e))); b.setSpan(StyleSpan(Typeface.BOLD), st, b.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE); i = e + 2 } else { b.append(s[i]); i++ } }
                s[i] == '`' -> { val e = s.indexOf('`', i + 1); if (e > i) { val st = b.length; b.append(s.substring(i + 1, e)); b.setSpan(TypefaceSpan("monospace"), st, b.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE); b.setSpan(BackgroundColorSpan(Color.parseColor("#242428")), st, b.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE); i = e + 1 } else { b.append(s[i]); i++ } }
                s[i] == '*' || s[i] == '_' -> { val e = s.indexOf(s[i], i + 1); if (e > i + 1) { val st = b.length; b.append(s.substring(i + 1, e)); b.setSpan(StyleSpan(Typeface.ITALIC), st, b.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE); i = e + 1 } else { b.append(s[i]); i++ } }
                s[i] == '[' -> { val m = Regex("""\[([^\]]+)\]\(([^)]+)\)""").find(s, i); if (m != null && m.range.first == i) { val st = b.length; b.append(m.groupValues[1]); b.setSpan(ForegroundColorSpan(Color.parseColor("#64B5F6")), st, b.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE); b.setSpan(UnderlineSpan(), st, b.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE); i = m.range.last + 1 } else { b.append(s[i]); i++ } }
                else -> { b.append(s[i]); i++ }
            }
        }
        return b
    }
    private fun tv(ctx: Context, text: CharSequence, size: Float, bold: Boolean = false, color: String = "#F5F5F7") =
        TextView(ctx).apply {
            this.text = text; textSize = size; setTextColor(Color.parseColor(color)); setLineSpacing(4f, 1.15f)
            if (bold) setTypeface(typeface, Typeface.BOLD)
            setPadding(0, 5, 0, 5); setTextIsSelectable(true)
        }
}
