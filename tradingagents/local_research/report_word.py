"""Local Word output. python-docx is imported only when a report is requested."""

from .reporting import date_str, source_lines


def render(model, path):
    from docx import Document
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    sec = doc.sections[0]
    sec.page_width = Cm(21)
    sec.page_height = Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.05)
    sec.top_margin = Cm(2.0)
    sec.bottom_margin = Cm(1.85)
    sec.header_distance = sec.footer_distance = Cm(0.9)
    ink = "142F49"
    muted = "516C7C"
    teal = "006D68"
    amber = "A44716"
    st = doc.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(10.5)
    st._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    st.paragraph_format.space_after = Pt(0)

    def line(p, text, pt=10, c=ink, bold=False, before=0, after=0):
        f = p.paragraph_format
        f.space_before = Pt(before)
        f.space_after = Pt(after)
        f.line_spacing = Pt(pt * 1.5 + 1.5)
        run = p.add_run(text)
        run.bold = bold
        run.font.size = Pt(pt)
        run.font.color.rgb = RGBColor.from_string(c)
        run.font.name = "Calibri"
        run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        return p

    def para(*args, **kw):
        return line(doc.add_paragraph(), *args, **kw)

    def shade(cell, fill):
        elem = OxmlElement("w:shd")
        elem.set(qn("w:fill"), fill)
        cell._tc.get_or_add_tcPr().append(elem)

    private = model["private"]
    name = "私人组合研究    /    仅限本机" if private else "多资产研究    /    市场复盘"
    doc.core_properties.title = name + "    " + date_str(model["trade_date"])
    doc.core_properties.author = "TradingAgents"
    line(
        sec.header.paragraphs[0],
        name + "                                     TRADINGAGENTS     /     RESEARCH",
        9,
        teal,
        True,
    )
    footer = line(
        sec.footer.paragraphs[0],
        f"报告编号    {model['report_id'][:16]}          |          北京时间          |          ",
        8.5,
        muted,
    )
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for op in ["PAGE", "NUMPAGES"]:
        if op == "NUMPAGES":
            footer.add_run("  /  ")
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), op)
        footer._p.append(field)
    for index, s in enumerate(model["sections"], 1):
        p = para(f"{index:02d}     /     {s['label']}       ·       {s['symbol']}", 11, teal, True, 5, 3)
        p.paragraph_format.page_break_before = index > 1
        h = doc.add_paragraph(style="Heading 1")
        line(h, s["title"], 23, ink, True, 2, 3)
        para(
            "行情日  "
            + date_str(model["trade_date"])
            + "      |      资料截止  "
            + model["as_of"][:19].replace("T", " "),
            9.5,
            muted,
            False,
            0,
            13,
        )
        para(s["headline"], 13, teal, True, 0, 10)
        table = doc.add_table(rows=0, cols=3)
        table.autofit = False
        widths = [4.5, 4.9, 7.5]
        for col, w in zip(table.columns, widths):
            col.width = Cm(w)
        for i, values in enumerate([["指标", "读数", "口径与单位"], *s["rows"]]):
            row = table.add_row()
            row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
            if i == 0:
                row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            for j, (cell, v, w) in enumerate(zip(row.cells, values, widths)):
                cell.width = Cm(w)
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                shade(cell, ink if not i else ("F0F5F8" if i % 2 else "F9FBFC"))
                p = line(
                    cell.paragraphs[0],
                    v,
                    9.5 if j == 2 else 10,
                    "FFFFFF" if not i else (teal if j == 1 else ink),
                    not i or j == 1,
                    5,
                    5,
                )
                if j == 1:
                    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        para("如何解读", 11, ink, True, 15, 3)
        if "citations" in s:
            for paragraph in s["note"].splitlines():
                if paragraph:
                    para(paragraph, 10, ink, False, 0, 6)
            para("引用编号  " + "  ".join(s["citations"]), 8.5, teal, False, 4, 2)
        else:
            para(s["note"], 10, muted, False, 0, 4)
        for warning in s["warnings"]:
            para(warning, 9.5, amber, True, 2, 2)
        para("数据来源与可见时间", 10, ink, True, 10, 3)
        for t in source_lines(s):
            para(t, 8.5, muted)
        para(f"任务  {s['task'][:16]}      /      输入版本  {s['version'][:16]}", 8.5, teal, False, 7, 0)
        para("使用截止时可见的记录复盘，行情日盘中未必已知。", 8.5, muted, False, 2, 0)
    doc.save(str(path))
