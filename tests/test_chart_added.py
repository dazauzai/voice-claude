"""A chart put into an Excel file that somebody else has made (office_add.py, office_tables.py): that every part of the file is as it was, that the right table is found on sheets as people make them,
that nothing is covered, and that a file which cannot be kept whole is refused and stays untouched."""
from __future__ import annotations

import re
import unittest
import zipfile
import io
from pathlib import Path
from typing import Any, NamedTuple
from xml.etree import ElementTree as ET

from unittest import mock

from tests import test_charts
from tests import test_engine_native as engine
from tests.test_charts import C, X, refs, shown
from tests.test_documents import packed, parts_of
from voiceclaude import changed, documents, office, office_tables
from voiceclaude.office_make import esc

MAIN = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
TOP = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
DATE, PERCENT, MONEY, TEXT, MONTH, WHOLE = range(1, 7)  # styles


class V(NamedTuple):
    """A cell: what it holds, how it looks, the formula behind it."""
    v: Any
    s: int = 0
    f: str = ""


def rels(*some: tuple[str, str, str]) -> str:
    return TOP + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
        f'<Relationship Id="{i}" Type="{k if k.startswith("http") else R + k}" Target="{t}"/>' for i, k, t in some) + "</Relationships>"


def cell(ref: str, x: Any) -> str:
    v = x if isinstance(x, V) else V(x)
    f = f"<f>{esc(v.f)}</f>" if v.f else ""
    if v.v is None and not f:
        return f'<c r="{ref}" s="{v.s}"/>' if v.s else ""
    if isinstance(v.v, str) and v.v.startswith("#"):
        return f'<c r="{ref}" s="{v.s}" t="e">{f}<v>{v.v}</v></c>'
    if isinstance(v.v, str):
        return f'<c r="{ref}" s="{v.s}" t="str">{f}<v>{esc(v.v)}</v></c>' if f else f'<c r="{ref}" s="{v.s}" t="inlineStr"><is><t>{esc(v.v)}</t></is></c>'
    return f'<c r="{ref}" s="{v.s}">{f}' + ("" if v.v is None else f"<v>{v.v}</v>") + "</c>"


def sheet(rows: list[list[Any]], before: str = "", after: str = "", hidden: tuple[int, ...] = ()) -> str:
    """before: what stands before the cells, after: behind them. hidden: rows, from 1."""
    data = "".join(f'<row r="{i}"{" hidden=" + chr(34) + "1" + chr(34) if i in hidden else ""}>' + "".join(cell(f"{office.column_name(j)}{i}", x) for j, x in enumerate(r)) + "</row>"
                   for i, r in enumerate(rows, 1) if r)
    return f"{TOP}<worksheet {MAIN}>{before}<sheetData>{data}</sheetData>{after}</worksheet>"


STYLES = (f'{TOP}<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><numFmts count="2"><numFmt numFmtId="176" formatCode="yyyy&quot;年&quot;m&quot;月&quot;"/><numFmt numFmtId="177" formatCode="0"/></numFmts>'
          '<fonts count="1"><font><sz val="11"/><name val="等线"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
          '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="7">'
          + "".join(f'<xf numFmtId="{n}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' for n in (0, 14, 10, 4, 49, 176, 177)) + "</cellXfs></styleSheet>")


def parts(sheets: dict[str, Any], more: dict[str, Any] | None = None, kind: str = "sheet", defined: str = "", states: dict[str, str] | None = None) -> dict[str, Any]:
    """A workbook of these sheets: rows, or the XML of one."""
    xmls = {n: x if isinstance(x, str) else sheet(x) for n, x in sheets.items()}
    names = [*xmls]
    out = {"[Content_Types].xml": "", "_rels/.rels": rels(("rId1", "officeDocument", "xl/workbook.xml")),
           "xl/workbook.xml": f'{TOP}<workbook {MAIN}><sheets>' + "".join(f'<sheet name="{esc(n)}" sheetId="{i}"' + (f' state="{(states or {})[n]}"' if n in (states or {}) else "") + f' r:id="rId{i}"/>' for i, n in enumerate(names, 1))
           + "</sheets>" + (f"<definedNames>{defined}</definedNames>" if defined else "") + "</workbook>",
           "xl/_rels/workbook.xml.rels": rels(*((f"rId{i}", "worksheet", f"worksheets/sheet{i}.xml") for i in range(1, len(names) + 1)), ("rId99", "styles", "styles.xml")),
           "xl/styles.xml": STYLES, **{f"xl/worksheets/sheet{i}.xml": x for i, x in enumerate(xmls.values(), 1)}, **(more or {})}
    form = "application/vnd.openxmlformats-officedocument."
    known = {r"xl/workbook\.xml": "application/vnd.ms-excel.sheet.macroEnabled.main+xml" if kind == "macro" else form + "spreadsheetml.sheet.main+xml", r"xl/worksheets/sheet\d+\.xml": form + "spreadsheetml.worksheet+xml",
             r"xl/styles\.xml": form + "spreadsheetml.styles+xml", r"xl/sharedStrings\.xml": form + "spreadsheetml.sharedStrings+xml", r"xl/theme/.*": form + "theme+xml", r"xl/drawings/drawing\d+\.xml": form + "drawing+xml",
             r"xl/charts/chart\d+\.xml": form + "drawingml.chart+xml", r"xl/comments\d+\.xml": form + "spreadsheetml.comments+xml", r"xl/tables/.*": form + "spreadsheetml.table+xml",
             r"xl/pivotTables/[^_].*xml": form + "spreadsheetml.pivotTable+xml", r"xl/pivotCache/pivotCacheDef[^_]*xml": form + "spreadsheetml.pivotCacheDefinition+xml", r"xl/pivotCache/pivotCacheRec[^_]*xml": form + "spreadsheetml.pivotCacheRecords+xml",
             r"xl/calcChain\.xml": form + "spreadsheetml.calcChain+xml", r"customXml/itemProps1\.xml": form + "customXmlProperties+xml"}
    given = {n: t for n in out for k, t in known.items() if re.fullmatch(k, n)}
    out["[Content_Types].xml"] = (f'{TOP}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                                  '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Default Extension="vml" ContentType="application/vnd.openxmlformats-officedocument.vmlDrawing"/>'
                                  '<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/>' + "".join(f'<Override PartName="/{n}" ContentType="{t}"/>' for n, t in given.items()) + "</Types>")
    return out


def book(sheets: dict[str, Any] | list, **more: Any) -> bytes:
    return packed(parts(sheets if isinstance(sheets, dict) else {"销售": sheets}, **more))


def theme() -> str:
    a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    colours = "".join(f'<a:{n}><a:srgbClr val="{c}"/></a:{n}>' for n, c in zip("dk1 lt1 dk2 lt2 accent1 accent2 accent3 accent4 accent5 accent6 hlink folHlink".split(),
                                                                          "000000 FFFFFF 44546A E7E6E6 4472C4 ED7D31 A5A5A5 FFC000 5B9BD5 70AD47 0563C1 954F72".split()))
    font = '<a:latin typeface="等线"/><a:ea typeface=""/><a:cs typeface=""/>'
    fill, line = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>', '<a:ln w="6350"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
    return (f'{TOP}<a:theme {a} name="Office"><a:themeElements><a:clrScheme name="Office">{colours}</a:clrScheme><a:fontScheme name="Office"><a:majorFont>{font}</a:majorFont><a:minorFont>{font}</a:minorFont></a:fontScheme>'
            f'<a:fmtScheme name="Office"><a:fillStyleLst>{fill * 3}</a:fillStyleLst><a:lnStyleLst>{line * 3}</a:lnStyleLst><a:effectStyleLst>{"<a:effectStyle><a:effectLst/></a:effectStyle>" * 3}</a:effectStyleLst>'
            f"<a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>")


PICTURE = (f'{TOP}<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><xdr:oneCellAnchor><xdr:from><xdr:col>5</xdr:col>'
           '<xdr:colOff>0</xdr:colOff><xdr:row>1</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from><xdr:ext cx="381000" cy="381000"/><xdr:pic><xdr:nvPicPr><xdr:cNvPr id="1" name="logo"/><xdr:cNvPicPr/></xdr:nvPicPr><xdr:blipFill>'
           '<a:blip xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:embed="rId1"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill><xdr:spPr><a:prstGeom prst="rect"/></xdr:spPr></xdr:pic>'
           "<xdr:clientData/></xdr:oneCellAnchor></xdr:wsDr>")  # all of it plain ASCII

SHOPS = [["店", "销售额", "成本"], ["人民路", 120, 70], ["解放路", 98, 60], ["开发区", 64, 41], ["合计", V(282, f="SUM(B2:B4)"), V(171, f="SUM(C2:C4)")]]


def full() -> dict[str, Any]:
    """Two sheets with a bit of everything: a picture and a chart, comments, a table of Excel's own, conditional colours, lists to choose from, links, what a printer wants, a pivot table, macros, parts of other programs."""
    old_chart = parts_of(documents.made(Path("a.xlsx"), "| 店 | 数 |\n|---|---|\n| 甲 | 3 |\n| 乙 | 5 |\n图表：饼图，标题：原来的图\n"))["xl/charts/chart1.xml"].decode()
    drawing = (f'{TOP}<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
               '<xdr:twoCellAnchor editAs="oneCell"><xdr:from><xdr:col>4</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>0</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from><xdr:to><xdr:col>6</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>4</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>'
               '<xdr:pic><xdr:nvPicPr><xdr:cNvPr id="2" name="标志"/><xdr:cNvPicPr/></xdr:nvPicPr><xdr:blipFill><a:blip xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:embed="rId1"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill>'
               '<xdr:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1000" cy="1000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr></xdr:pic><xdr:clientData/></xdr:twoCellAnchor>'
               '<xdr:oneCellAnchor><xdr:from><xdr:col>4</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>6</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from><xdr:ext cx="3600000" cy="1800000"/><xdr:graphicFrame macro=""><xdr:nvGraphicFramePr><xdr:cNvPr id="7" name="图表 6"/>'
               '<xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr><xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></xdr:xfrm><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
               '<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rId2"/></a:graphicData></a:graphic></xdr:graphicFrame><xdr:clientData/></xdr:oneCellAnchor></xdr:wsDr>')
    one = sheet([[V("2026 年各店情况")], [V("单位：万元")], *SHOPS], '<sheetPr codeName="Sheet1"><tabColor rgb="FF2F6DB5"/></sheetPr><dimension ref="A1:C7"/><sheetViews><sheetView workbookViewId="0"><pane ySplit="3" topLeftCell="A4" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
                '<sheetFormatPr defaultRowHeight="14.25"/><cols><col min="1" max="1" width="18" customWidth="1"/></cols>',
                '<autoFilter ref="A3:C6"/><mergeCells count="1"><mergeCell ref="A1:C1"/></mergeCells><conditionalFormatting sqref="B4:B6"><cfRule type="cellIs" priority="1" operator="greaterThan"><formula>100</formula></cfRule></conditionalFormatting>'
                '<dataValidations count="1"><dataValidation type="list" allowBlank="1" sqref="A4:A6"><formula1>"人民路,解放路,开发区"</formula1></dataValidation></dataValidations><hyperlinks><hyperlink ref="A4" r:id="rId4"/></hyperlinks>'
                '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/><pageSetup paperSize="9" orientation="landscape" r:id="rId5"/><headerFooter><oddFooter>&amp;P</oddFooter></headerFooter>'
                '<drawing r:id="rId1"/><legacyDrawing r:id="rId2"/>')
    two = sheet([["月份", "费用"], ["1月", 12.5], ["2月", 13.25], ["3月", 11]], "", '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/><legacyDrawing r:id="rId1"/><tableParts count="1"><tablePart r:id="rId2"/></tableParts>'
                '<extLst><ext uri="{78C0D931-6437-407d-A8EE-F0AAD7539E65}" xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"><x14:conditionalFormattings/></ext></extLst>')
    three = sheet([["地区", "求和项:数量"], ["华东", 5], ["总计", 5]])
    vml = ('<xml xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:x="urn:schemas-microsoft-com:office:excel"><v:shape id="_x0000_s1025" type="#_x0000_t202" style="visibility:hidden">'
           '<x:ClientData ObjectType="Note"><x:Row>3</x:Row><x:Column>0</x:Column></x:ClientData></v:shape></xml>')
    note = f'{TOP}<comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><authors><author>甲</author></authors><commentList><comment ref="A2" authorId="0"><text><t>核对过</t></text></comment></commentList></comments>'
    return parts({"情况": one, "费用": two, "透视": three}, {
        "xl/_rels/workbook.xml.rels": rels(*((f"rId{i}", "worksheet", f"worksheets/sheet{i}.xml") for i in (1, 2, 3)), ("rId99", "styles", "styles.xml"), ("rId5", "theme", "theme/theme1.xml"), ("rId6", "calcChain", "calcChain.xml"),
                                           ("rId7", "pivotCacheDefinition", "pivotCache/pivotCacheDefinition1.xml"), ("rId8", "http://schemas.microsoft.com/office/2006/relationships/vbaProject", "vbaProject.bin"), ("rId9", "customXml", "../customXml/item1.xml")),
        "xl/theme/theme1.xml": theme(), "xl/calcChain.xml": f'{TOP}<calcChain xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><c r="B7" i="1"/><c r="C7" i="1"/></calcChain>',
        "xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "drawing", "../drawings/drawing1.xml"), ("rId2", "vmlDrawing", "../drawings/vmlDrawing1.vml"), ("rId3", "comments", "../comments1.xml"),
                                                    ("rId5", "printerSettings", "../printerSettings/printerSettings1.bin")).replace("</Relationships>", f'<Relationship Id="rId4" Type="{R}hyperlink" Target="https://example.com/" TargetMode="External"/></Relationships>'),
        "xl/worksheets/_rels/sheet2.xml.rels": rels(("rId1", "vmlDrawing", "../drawings/vmlDrawing2.vml"), ("rId2", "table", "../tables/table1.xml"), ("rId3", "comments", "../comments2.xml")),
        "xl/worksheets/_rels/sheet3.xml.rels": rels(("rId1", "pivotTable", "../pivotTables/pivotTable1.xml")),
        "xl/drawings/drawing1.xml": drawing, "xl/drawings/_rels/drawing1.xml.rels": rels(("rId1", "image", "../media/image1.png"), ("rId2", "chart", "../charts/chart1.xml")),
        "xl/charts/chart1.xml": old_chart, "xl/media/image1.png": b"\x89PNG\r\n\x1a\n" + bytes(range(256)), "xl/drawings/vmlDrawing1.vml": vml, "xl/drawings/vmlDrawing2.vml": vml, "xl/comments1.xml": note, "xl/comments2.xml": note,
        "xl/printerSettings/printerSettings1.bin": bytes(range(200)), "xl/vbaProject.bin": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(700) + "Sub 汇总()".encode("gbk"),
        "xl/tables/table1.xml": f'{TOP}<table xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" id="1" name="费用表" displayName="费用表" ref="A1:B4" totalsRowShown="0"><autoFilter ref="A1:B4"/><tableColumns count="2"><tableColumn id="1" name="月份"/><tableColumn id="2" name="费用"/></tableColumns></table>',
        "xl/pivotTables/pivotTable1.xml": f'{TOP}<pivotTableDefinition xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" name="数据透视表1" cacheId="1" dataCaption="值"><location ref="A1:B3" firstHeaderRow="1" firstDataRow="1" firstDataCol="1"/></pivotTableDefinition>',
        "xl/pivotTables/_rels/pivotTable1.xml.rels": rels(("rId1", "pivotCacheDefinition", "../pivotCache/pivotCacheDefinition1.xml")),
        "xl/pivotCache/pivotCacheDefinition1.xml": f'{TOP}<pivotCacheDefinition xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" recordCount="0"><cacheSource type="worksheet"><worksheetSource ref="A3:C6" sheet="情况"/></cacheSource><cacheFields count="0"/></pivotCacheDefinition>',
        "customXml/item1.xml": '<data xmlns="urn:x-own">别的程序放在这里的</data>', "customXml/_rels/item1.xml.rels": rels(("rId1", "customXmlProps", "itemProps1.xml")),
        "customXml/itemProps1.xml": '<ds:datastoreItem xmlns:ds="http://schemas.openxmlformats.org/officeDocument/2006/customXml" ds:itemID="{11111111-2222-3333-4444-555555555555}"/>'},
        kind="macro", defined='<definedName name="_xlnm._FilterDatabase" localSheetId="0" hidden="1">情况!$A$3:$C$6</definedName><definedName name="税率">0.13</definedName>')


def add(raw: bytes, charts: Any = "图表：柱形图", cells: Any = None, name: str = "a.xlsx") -> tuple[bytes, str]:
    new, notes = documents.with_cells(Path(name), raw, cells, charts)
    return new, "\n".join(notes)


class Case(test_charts.Case):
    def new_ones(self, before: bytes, after: bytes) -> list[ET.Element]:
        """The charts that were not there before."""
        a, b = parts_of(before), parts_of(after)
        return [ET.fromstring(b[n]) for n in b if n not in a and "/charts/chart" in n]

    def one(self, raw: bytes, line: str = "图表：柱形图", cells: Any = None) -> tuple[ET.Element, str]:
        after, told = add(raw, line, cells)
        self.kept(raw, after, bool(cells))
        root, = self.new_ones(raw, after)
        return root, told

    def drawn(self, raw: bytes, line: str = "图表：柱形图") -> dict[str, dict[str, str]]:
        return shown(self.one(raw, line)[0])[2]

    def refused(self, why: str, raw: bytes, line: Any = "图表：柱形图", error: type = ValueError, cells: Any = None, name: str = "a.xlsx") -> str:
        with self.assertRaises(error) as e:
            add(raw, line, cells, name)
        self.assertIn(why, str(e.exception))
        return str(e.exception)

    def kept(self, before: bytes, after: bytes, cells: bool = False) -> set[str]:
        """Every part that was there is there, in its order, byte for byte; those that had to learn of the chart are as they were with something put in at one place. Hands back which those are."""
        with zipfile.ZipFile(io.BytesIO(before)) as a, zipfile.ZipFile(io.BytesIO(after)) as b:
            self.assertIsNone(b.testzip())
            names = a.namelist()
            self.assertEqual(b.namelist()[:len(names)], names)
            self.assertEqual(len({n.lower() for n in b.namelist()}), len(b.namelist()), "a name stands there twice")
            self.assertEqual([(i.compress_type, i.date_time, i.external_attr) for i in a.infolist()], [(i.compress_type, i.date_time, i.external_attr) for i in b.infolist()[:len(names)]])
            touched = {n for n in names if a.read(n) != b.read(n)}
            if not cells:
                self.assertTrue(all(n == "[Content_Types].xml" or re.fullmatch(r"xl/(?:worksheets/sheet\d+\.xml|(?:worksheets|drawings)/_rels/.*|drawings/drawing\d+\.xml)", n) for n in touched), touched)
                for n in touched:
                    old, new = a.read(n), b.read(n)
                    same = next((i for i in range(len(old)) if old[i] != new[i]), len(old))
                    self.assertTrue(new.endswith(old[same:]) and len(new) > len(old), f"{n} says something else than before")
        return touched


class KeptTests(Case):
    """What was there."""

    def test_a_file_with_everything_in_it(self):
        raw = packed(full())
        self.assertEqual(self.whole_ids(raw), None)
        for line, touched, new in (("图表：柱形图，表：情况", {"xl/drawings/drawing1.xml", "xl/drawings/_rels/drawing1.xml.rels"}, {"xl/charts/chart2.xml"}),
                                   ("图表：折线图，表：费用", {"xl/worksheets/sheet2.xml", "xl/worksheets/_rels/sheet2.xml.rels"}, {"xl/charts/chart2.xml", "xl/drawings/drawing2.xml", "xl/drawings/_rels/drawing2.xml.rels"}),
                                   ("图表：条形图，表：透视，全画", {"xl/worksheets/sheet3.xml", "xl/worksheets/_rels/sheet3.xml.rels"}, {"xl/charts/chart2.xml", "xl/drawings/drawing2.xml", "xl/drawings/_rels/drawing2.xml.rels"})):
            with self.subTest(line):
                after, told = add(raw, line, name="a.xlsm")
                self.assertEqual(self.kept(raw, after), touched | {"[Content_Types].xml"})
                self.assertEqual(parts_of(after).keys() - parts_of(raw).keys(), new)
                self.whole_ids(after)
                self.assertIn("图表：饼图，标题：原来的图", office.read(after))
                self.assertIn("加了图表", told)

    def test_several_at_once_and_one_after_another(self):
        raw = packed(full())
        both, _ = add(raw, "图表：柱形图，表：情况\n图表：折线图，表：费用\n图表：饼图，表：情况，数据：销售额")
        self.kept(raw, both)
        self.whole_ids(both)
        self.assertEqual(len(self.new_ones(raw, both)), 3)
        twice, _ = add(both, "图表：条形图，表：费用")
        self.kept(both, twice)
        self.whole_ids(twice)
        self.assertIn("xl/charts/chart5.xml", parts_of(twice))
        self.assertEqual(len(re.findall("^图表：", office.read(twice), re.M)), 5)

    def test_cells_first_and_then_the_chart(self):
        raw = packed(full())
        after, told = add(raw, "图表：柱形图，表：情况", {"情况!B4": "150", "情况!A6": "高新区"})
        root, = self.new_ones(raw, after)
        self.assertEqual(shown(root)[2]["销售额"], {"人民路": "150", "解放路": "98", "高新区": "64"})
        self.assertEqual({n for n, x in parts_of(raw).items() if parts_of(after).get(n) != x},  # (calcChain: in which order Excel works the cells out; it makes a new one)
                         {"[Content_Types].xml", "xl/worksheets/sheet1.xml", "xl/drawings/drawing1.xml", "xl/drawings/_rels/drawing1.xml.rels", "xl/workbook.xml", "xl/calcChain.xml", "xl/_rels/workbook.xml.rels"})
        self.assertIn("重新算", told)

    def test_where_the_word_for_it_goes_in_the_sheet(self):
        margins, legacy = '<pageMargins left="1" right="1" top="1" bottom="1" header="0" footer="0"/>', '<legacyDrawing r:id="rId1"/>'
        control = ('<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="x14"><controls><mc:AlternateContent><mc:Choice Requires="x14"><control shapeId="1" r:id="rId2" name="钮"/>'
                   "</mc:Choice></mc:AlternateContent></controls></mc:Choice></mc:AlternateContent>")
        for after, end in ((margins, "</worksheet>"), (margins + legacy, legacy), (margins + control, control), (margins + "<extLst/>", "<extLst/>"), (margins + '<picture r:id="rId1"/><tableParts count="0"/>', "<picture"),
                           ("<!-- <legacyDrawing/> -->" + margins, "</worksheet>"), ("", "</worksheet>")):
            with self.subTest(after):
                raw = book({"销售": sheet(SHOPS, after=after)}, more={"xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "vmlDrawing", "../a.vml"), ("rId2", "ctrlProp", "../b.xml"))})
                new, _ = add(raw)
                self.kept(raw, new)
                xml = parts_of(new)["xl/worksheets/sheet1.xml"].decode()
                m = re.search(r'<drawing xmlns:r="[^"]+" r:id="(\w+)"/>', xml)
                self.assertTrue(xml[m.end():].startswith(end), xml[m.end():][:80])
                self.assertEqual(m[1], "rId3")

    def test_other_ways_to_write_the_same_xml(self):
        """With prefixes, with an empty drawing, without relations, with a byte order mark: as openpyxl, WPS or a script may have it."""
        its = parts({"销售": SHOPS})
        body = its["xl/worksheets/sheet1.xml"]
        its["xl/worksheets/sheet1.xml"] = "\ufeff" + re.sub(r"<(/?)(?=[a-z])", r"<\1x:", body).replace("xmlns=", "xmlns:x=")
        its["[Content_Types].xml"] = re.sub(r"<(/?)(?=[A-Z])", r"<\1t:", its["[Content_Types].xml"]).replace("xmlns=", "xmlns:t=")
        raw = packed(its)
        new, _ = add(raw)
        self.kept(raw, new)
        self.whole_ids(new)
        self.assertIn("<x:drawing ", parts_of(new)["xl/worksheets/sheet1.xml"].decode())
        self.assertIn('<t:Override PartName="/xl/charts/chart1.xml"', parts_of(new)["[Content_Types].xml"].decode())
        for empty in ('<wsDr xmlns="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"/>', '<d:wsDr xmlns:d="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"></d:wsDr>'):
            raw = packed(parts({"销售": sheet(SHOPS, after='<drawing r:id="rId9"/>')}, {"xl/worksheets/_rels/sheet1.xml.rels": rels(("rId9", "drawing", "/xl/drawings/Drawing1.xml")), "xl/drawings/Drawing1.xml": empty}))
            new, _ = add(raw)
            self.assertEqual(self.new_ones(raw, new)[0].tag, C + "chartSpace")
            self.assertEqual([x.tag for x in ET.fromstring(parts_of(new)["xl/drawings/Drawing1.xml"])], [X + "oneCellAnchor"])
            self.assertIn("图表：柱形图", office.read(new))

    def with_a_picture(self, *sheets: str, target: str = "../drawings/drawing1.xml", body: Any = None) -> dict[str, Any]:
        """Workbooks whose sheets show a picture each: as openpyxl writes them."""
        names, more = sheets or ("销售",), {}
        for i, _ in enumerate(names, 1):
            more |= {f"xl/worksheets/_rels/sheet{i}.xml.rels": rels(("rId1", "drawing", target.replace("1.xml", f"{i}.xml"))), f"xl/drawings/drawing{i}.xml": body or PICTURE,
                     f"xl/drawings/_rels/drawing{i}.xml.rels": rels(("rId1", "image", "../media/image1.png"))}
        return parts({n: sheet(SHOPS, after='<drawing r:id="rId1"/>') for n in names}, {**more, "xl/media/image1.png": b"\x89PNG" + bytes(range(256))})

    def all_there(self, its: dict[str, Any], line: str = "图表：柱形图", charts: int = 1) -> dict[str, bytes]:
        """The chart is on the sheet: its frame leads to it, and all that was there is there."""
        raw = packed(its)
        new, _ = add(raw, line)
        self.kept(raw, new)
        self.whole_ids(new)
        self.assertEqual(len(re.findall("^图表：", office.read(new), re.M)), charts)
        for n, x in parts_of(new).items():
            if "/worksheets/sheet" in n and n.endswith(".xml"):
                self.assertLessEqual(len([e for e in ET.fromstring(x) if e.tag.endswith("}drawing")]), 1, "a sheet has one drawing")
        return parts_of(new)

    def test_names_of_parts_in_capitals_or_with_escapes(self):
        """Names of parts are the same in capitals and in small letters, as %31 and as 1, and some write them with a backslash."""
        for target in ("../drawings/Drawing1.xml", "..\\drawings\\drawing1.xml", "../drawings/drawing%31.xml", "/XL/drawings/drawing1.xml"):
            with self.subTest(target):
                its = self.all_there(self.with_a_picture(target=target))
                self.assertEqual([n for n in its if "drawings/drawing" in n], ["xl/drawings/drawing1.xml"])
                self.assertIn(b"<xdr:pic>", its["xl/drawings/drawing1.xml"])
        for old, new in (("xl/worksheets/_rels/sheet1.xml.rels", "xl/worksheets/_rels/Sheet1.xml.rels"), ("xl/drawings/_rels/drawing1.xml.rels", "xl/drawings/_rels/Drawing1.xml.rels")):
            with self.subTest(new):
                its = self.with_a_picture()
                its = {new if n == old else n: x for n, x in its.items()}
                raw = packed(its)
                after, _ = add(raw)
                self.kept(raw, after)  # (says so when a name stands there twice)
                self.assertIn("图表：柱形图", office.read(after))
        its = parts({"销售": sheet([[V("店"), V("数")], *SHOPS[1:4]]).replace('t="inlineStr"><is><t>店</t></is>', 't="s"><v>0</v>').replace('t="inlineStr"><is><t>数</t></is>', 't="s"><v>1</v>')},
                    {"xl/SharedStrings.xml": f'{TOP}<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>门店</t></si><si><t>收入</t></si></sst>'})
        its["xl/_rels/workbook.xml.rels"] = its["xl/_rels/workbook.xml.rels"].replace("</Relationships>", f'<Relationship Id="rId50" Type="{R}sharedStrings" Target="sharedStrings.xml"/></Relationships>')
        self.assertIn("横轴是门店：人民路、解放路、开发区；画的是收入", add(packed(its))[1])

    def test_a_file_that_gives_each_part_its_type(self):
        """Without <Default Extension="rels">, as old LibreOffice writes it: the new lists of relations get a type as well."""
        kind = "application/vnd.openxmlformats-package.relationships+xml"
        its = parts({"销售": SHOPS})
        its["[Content_Types].xml"] = re.sub(r'<Default Extension="rels"[^>]*/>', "".join(f'<Override PartName="/{n}" ContentType="{kind}"/>' for n in its if n.endswith(".rels")), its["[Content_Types].xml"])
        new = self.all_there(its)
        given = {e.get("PartName"): e.get("ContentType") for e in ET.fromstring(new["[Content_Types].xml"])}
        self.assertEqual({n: given.get("/" + n) for n in new if n.endswith(".rels")}, dict.fromkeys((n for n in new if n.endswith(".rels")), kind))

    def test_what_a_deleted_chart_has_left_behind(self):
        form = "application/vnd.openxmlformats-officedocument."
        its = parts({"销售": SHOPS}, {"xl/drawings/_rels/drawing1.xml.rels": rels(("rId1", "image", "../media/image1.png"))})  # a list of relations without its drawing, and types without their parts
        its["[Content_Types].xml"] = its["[Content_Types].xml"].replace("</Types>", f'<Override PartName="/xl/charts/chart1.xml" ContentType="{form}drawingml.chart+xml"/></Types>')
        raw = packed(its)
        new, _ = add(raw)
        self.kept(raw, new)
        self.assertEqual(parts_of(new).keys() - its.keys(), {"xl/charts/chart2.xml", "xl/drawings/drawing2.xml", "xl/drawings/_rels/drawing2.xml.rels", "xl/worksheets/_rels/sheet1.xml.rels"})
        self.assertEqual([(e.get("Id"), e.get("Target")) for e in ET.fromstring(parts_of(new)["xl/drawings/_rels/drawing2.xml.rels"])], [("rId1", "../charts/chart2.xml")])
        its = self.with_a_picture()  # the sheet itself no longer shows its drawing
        its["xl/worksheets/sheet1.xml"] = its["xl/worksheets/sheet1.xml"].replace('<drawing r:id="rId1"/>', "")
        new = self.all_there(its)
        self.assertEqual(new["xl/drawings/drawing1.xml"].decode(), PICTURE)
        self.assertIn(b'r:id="rId2"/>', new["xl/worksheets/sheet1.xml"])

    def test_a_drawing_in_another_encoding(self):
        """A script has written it, and says that it is us-ascii: 图表 1 stands in it as numbers then."""
        for code in ("us-ascii", "windows-1252", "UTF-8"):
            with self.subTest(code):
                body = f"<?xml version='1.0' encoding='{code}'?>\n" + PICTURE.removeprefix(TOP)
                new = self.all_there(self.with_a_picture(body=body))["xl/drawings/drawing1.xml"]
                self.assertEqual([e.get("name") for e in ET.fromstring(new).iter(X + "cNvPr")], ["logo", "图表 1"])

    def test_two_sheets_that_share_a_drawing(self):
        its = self.with_a_picture("一店", "二店")
        its["xl/worksheets/_rels/sheet2.xml.rels"] = its["xl/worksheets/_rels/sheet1.xml.rels"]
        raw = packed(its)
        new = parts_of(add(raw, "图表：柱形图，表：一店\n图表：条形图，表：二店")[0])
        self.assertEqual(len([*ET.fromstring(new["xl/drawings/drawing1.xml"]).iter(C + "chart")]), 2)
        self.assertEqual(len(ET.fromstring(new["xl/drawings/_rels/drawing1.xml.rels"])), 3)

    def test_a_picture_with_a_chinese_name(self):
        """PHP and others write names in UTF-8 without saying so: Python takes them for another code, and must not write them down as it has read them."""
        its = self.with_a_picture()
        its["xl/media/商品图1.png"] = its.pop("xl/media/image1.png")
        its["xl/drawings/_rels/drawing1.xml.rels"] = rels(("rId1", "image", "../media/商品图1.png"))
        raw = bytearray(packed(its))
        for sign, at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            for m in re.finditer(re.escape(sign), bytes(raw)):
                raw[m.start() + at + 1] &= 0xF7
        raw, name = bytes(raw), "xl/media/商品图1.png".encode()
        for new in (add(raw)[0], add(raw, None, {"B2": "5"})[0], add(raw, "图表：柱形图", {"B2": "5"})[0]):
            self.assertEqual((raw.count(name), new.count(name)), (2, 2))

    def test_the_same_change_twice_gives_the_same_file(self):
        raw = packed(full())
        self.assertEqual(add(raw, "图表：柱形图，表：情况"), add(raw, "图表：柱形图，表：情况"))

    def whole_ids(self, data: bytes) -> None:
        """What test_charts.Case.whole looks at, as far as it holds for files of others; and no number twice in a drawing."""
        its = parts_of(data)
        for n, x in its.items():
            if n.endswith((".xml", ".rels")):
                ET.fromstring(x)
        types = ET.fromstring(its["[Content_Types].xml"])
        given = [e.get("PartName") for e in types if e.get("PartName")]
        self.assertEqual(len({x.lower() for x in given}), len(given))
        self.assertEqual([x for x in given if x[1:] not in its], [])
        for n, x in its.items():
            if re.search(r"/(?:charts/chart|drawings/drawing)\d+\.xml$", n):
                self.assertIn("/" + n, given)
            if n.endswith(".rels"):
                ids = [e.get("Id") for e in ET.fromstring(x)]
                self.assertEqual(len({*ids}), len(ids), n)
            if re.search(r"/drawings/drawing\d+\.xml$", n):
                ids = [e.get("id") for e in ET.fromstring(x).iter(X + "cNvPr")]
                self.assertEqual(len({*ids}), len(ids), n)
                folder, _, own = n.rpartition("/")
                known = {e.get("Id"): e.get("Target") for e in ET.fromstring(its[f"{folder}/_rels/{own}.rels"])}
                for e in ET.fromstring(x).iter(C + "chart"):
                    self.assertIn(known[e.get("{" + R[:-1] + "}id")].replace("..", "xl"), its)


class TableTests(Case):
    """Which cells the table is, on sheets as people make them."""

    def test_the_only_one(self):
        root, told = self.one(book(SHOPS))
        self.assertEqual(shown(root), ("柱形图", "", {"销售额": {"人民路": "120", "解放路": "98", "开发区": "64"}, "成本": {"人民路": "70", "解放路": "60", "开发区": "41"}}))
        self.assertEqual(refs(root), ["'销售'!$B$1", "'销售'!$A$2:$A$4", "'销售'!$B$2:$B$4", "'销售'!$C$1", "'销售'!$A$2:$A$4", "'销售'!$C$2:$C$4"])
        self.assertEqual(told, "加了图表，在表「销售」里，表格右边，从 E1 起：柱形图，横轴是店：人民路、解放路、开发区；画的是销售额、成本。没有画：合计（行）。")

    def test_a_title_a_unit_and_remarks(self):
        rows = [["2026 年各店情况"], [None, None, "单位：万元"], [], *SHOPS, [], ["注：不含税"], ["制表人：甲", None, "2026-03-02"]]
        root, told = self.one(book({"销售": sheet(rows, after='<mergeCells count="1"><mergeCell ref="A1:C1"/></mergeCells>')}), "图表：柱形图，标题：各店")
        self.assertEqual(refs(root)[:3], ["'销售'!$B$4", "'销售'!$A$5:$A$7", "'销售'!$B$5:$B$7"])
        self.assertEqual(shown(root)[1], "各店（万元）")
        close = [["2026 年各店情况"], ["单位：万元"], *SHOPS, ["注：不含税"], ["数据由各店自己上报，月底以前可能还会改"]]  # without an empty line anywhere
        root, _ = self.one(book({"销售": sheet(close, after='<mergeCells count="1"><mergeCell ref="A1:C1"/></mergeCells>')}), "图表：柱形图，标题：各店")
        self.assertEqual((refs(root)[:3], shown(root)[1]), (["'销售'!$B$3", "'销售'!$A$4:$A$6", "'销售'!$B$4:$B$6"], "各店（万元）"))

    def test_two_rows_of_names(self):
        rows = [["店", "一季度", None, "二季度", None], [None, "销售额", "成本", "销售额", "成本"], ["甲", 10, 7, 12, 8], ["乙", 9, 5, 11, 6]]
        merged = '<mergeCells count="3"><mergeCell ref="A1:A2"/><mergeCell ref="B1:C1"/><mergeCell ref="D1:E1"/></mergeCells>'
        root, _ = self.one(book({"销售": sheet(rows, after=merged)}))
        self.assertEqual(shown(root)[2], {"一季度 销售额": {"甲": "10", "乙": "9"}, "一季度 成本": {"甲": "7", "乙": "5"}, "二季度 销售额": {"甲": "12", "乙": "11"}, "二季度 成本": {"甲": "8", "乙": "6"}})
        self.assertEqual([e.text for s in root.iter(C + "ser") for e in s.iterfind(f"{C}tx/{C}v")], ["一季度 销售额", "一季度 成本", "二季度 销售额", "二季度 成本"])
        self.assertEqual(refs(root)[:2], ["'销售'!$A$3:$A$4", "'销售'!$B$3:$B$4"])
        units = [["店", "销售额", "客流"], [None, "万元", "人"], ["甲", 10, 300], ["乙", 9, 280]]  # what they are in, in a row of its own
        self.assertEqual(self.drawn(book(units)), {"销售额（万元）": {"甲": "10", "乙": "9"}})
        across = [["店", "2024 年", None, "2025 年", None], [None, "上半年", "下半年", "上半年", "下半年"], ["甲", 1, 2, 3, 4]]
        root, _ = self.one(book({"销售": sheet(across, after='<mergeCells count="2"><mergeCell ref="B1:C1"/><mergeCell ref="D1:E1"/></mergeCells>')}), "图表：折线图")
        self.assertEqual(shown(root)[2], {"甲": {"2024 年 上半年": "1", "2024 年 下半年": "2", "2025 年 上半年": "3", "2025 年 下半年": "4"}})
        self.assertEqual(len([*root.iter(C + "strLit")]), 1)

    def test_years_as_numbers_are_names(self):
        self.assertEqual(self.drawn(book([["店", 2023, 2024, 2025], ["甲", 10, 12, 15], ["乙", 9, 8, 11]]), "图表：折线图"), {"甲": {"2023": "10", "2024": "12", "2025": "15"}, "乙": {"2023": "9", "2024": "8", "2025": "11"}})
        root, _ = self.one(book([["年份", "销售额"], [2023, 2001], [2024, 1998], [2025, 2050]]), "图表：折线图")
        self.assertEqual((shown(root)[2], [e.tag for e in root.iter(C + "cat") for e in e]), ({"销售额": {"2023": "2001", "2024": "1998", "2025": "2050"}}, [C + "numRef"]))
        self.assertEqual(self.drawn(book([["店", 1, 2, 3], ["甲", 10, 12, 15], ["乙", 9, 8, 11]]), "图表：折线图，按行")["甲"], {"1": "10", "2": "12", "3": "15"})
        self.assertEqual(self.drawn(book([["店", "一", "二", "三"], ["甲", 1, 2, 3], ["乙", 9, 8, 11]])), {"一": {"甲": "1", "乙": "9"}, "二": {"甲": "2", "乙": "8"}, "三": {"甲": "3", "乙": "11"}})

    def test_dates_and_formats_are_those_of_the_cells(self):
        rows = [["月份", "销售额", "占比"], [V(46023, MONTH), V(12.345, WHOLE), V(0.4, PERCENT)], [V(46054, MONTH), V(8.5, WHOLE), V(0.6, PERCENT)]]
        root, told = self.one(book(rows), "图表：折线图")
        self.assertEqual([e.text for e in root.iter(C + "formatCode")], ['yyyy"年"m"月"', "0"])
        self.assertEqual([e.text for e in next(root.iter(C + "cat")).iter(C + "v")], ["46023", "46054"])
        self.assertIn("没有画：占比", told)
        self.assertEqual(self.drawn(book(rows), "图表：柱形图，数据：占比"), {"占比": {"2026-01-01": "40%", "2026-02-01": "60%"}})

    def test_days_counted_from_1904(self):
        """Workbooks from an old Mac: the same day is another number there, and the chart has to say from where it counts."""
        its = parts({"销售": [["日期", "销量"], [V(44561, DATE), 3], [V(44562, DATE), 5]]})
        for since, days in (("0", ["2021-12-31", "2022-01-01"]), ("1", ["2026-01-01", "2026-01-02"])):
            its["xl/workbook.xml"] = re.sub(r"(?:<workbookPr[^>]*/>)?<sheets>", f'<workbookPr date1904="{since}"/><sheets>', its["xl/workbook.xml"])
            raw = packed(its)
            root, _ = self.one(raw, "图表：折线图")
            self.assertEqual(([*shown(root)[2]["销量"]], root.find(C + "date1904").get("val")), (days, since))
            self.assertIn(f"| {days[1]} | 5 |", office.read(raw))

    def test_formulas_with_what_came_out(self):
        rows = [["店", "单价", "数量", "金额"], ["甲", 2, 30, V(60, f="B2*C2")], ["乙", 3, 25, V(75, f="B3*C3")], ["合计", None, V(55, f="SUM(C2:C3)"), V(135, f="SUM(D2:D3)")]]
        self.assertEqual(self.drawn(book(rows), "图表：柱形图，数据：金额"), {"金额": {"甲": "60", "乙": "75"}})
        sums = [["店", "线上", "线下", "两样"], ["甲", 5, 6, V(11, f="SUM(B2:C2)")], ["乙", 7, 3, V(10, f="SUM(B3:C3)")], ["最后", V(12, f="SUBTOTAL(9,B2:B3)"), V(9, f="SUBTOTAL(109,C2:C3)"), V(21, f="SUM(D2:D3)")]]
        self.assertEqual(self.drawn(book(sums)), {"线上": {"甲": "5", "乙": "7"}, "线下": {"甲": "6", "乙": "3"}})  # by what the formulas say, whatever their names are
        unknown = [["店", "数"], ["甲", V(None, f="C2*2")], ["乙", V(None, f="C3*2")]]  # a script has written it, and nobody has opened it since
        root, _ = self.one(book(unknown))
        self.assertEqual((refs(root), [e.text for e in root.iter(C + "v")]), (["'销售'!$B$1", "'销售'!$A$2:$A$3", "'销售'!$B$2:$B$3"], ["数", "数", "甲", "乙"]))

    def test_several_tables(self):
        rows = [["店", "销售额", None, "月份", "费用"], ["甲", 3, None, "1月", 7], ["乙", 5, None, "2月", 8], [], ["产品", "库存"], ["茶", 40], ["咖啡", 60]]
        raw = book({"销售": rows, "人员": [["部门", "人数"], ["行政", 4], ["销售", 9]]})
        why = self.refused("有 4 块数据，不知道画哪一块：表「销售」A1:B3（店、销售额）；表「销售」D1:E3（月份、费用）；表「销售」A5:B7（产品、库存）；表「人员」A1:B3（部门、人数）", raw)
        self.assertIn("例如「，表：销售，区域：A1:B3」", why)
        for more, what in (("数据：费用", "费用"), ("标题：各店销售额", "销售额"), ("区域：A5:B7", "库存"), ("区域：A6", "库存"), ("数据：E列", "费用"), ("表：销售，数据：B2:B3", "销售额"), ("表：人员", "人数"), ("表：人员", "人数"), ("区域：人员!A1:B3", "人数"),
                           ("数据：'人员'!A1:B3", "人数"), ("横轴：产品", "库存"), ("标题：人员", "人数"), ("数据：E2:E3，横轴：D2:D3", "费用")):
            with self.subTest(more):
                self.assertEqual([*self.drawn(raw, f"图表：柱形图，{more}")], [what])
        self.assertIn("不知道画哪一块", self.refused("区域：A1:B3", raw, "图表：柱形图，表：销售"))
        self.refused("有 2 块数据", raw, "图表：柱形图，数据：B2:B3")
        beside = [[*r, *x] for r, x in zip(SHOPS, ([None, "汇率", 7.1], [], [None, "填表说明"], [None, V(None, f="B2*2")]))]
        self.assertEqual(self.drawn(book({"销售": beside + SHOPS[len(beside):], "说明": [["填表说明"], [3], [4]]})).keys(), {"销售额", "成本"})
        self.refused("在几张表里都有内容，写清楚是哪一张：表：销售、人员", raw, "图表：柱形图，区域：A1:B3")
        beside = [["汇率", 7.2], [], *SHOPS]  # a single number with its name is no table
        self.assertEqual([*self.drawn(book(beside))], ["销售额", "成本"])

    def test_a_pivot_table(self):
        its = parts({"透视": [["行标签", "求和项:销售额"], ["华东", 120], ["华南", 90], ["总计", 210]], "销售": SHOPS}, {"xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "pivotTable", "../pivotTables/pivotTable1.xml")),
                    "xl/pivotTables/pivotTable1.xml": f'{TOP}<pivotTableDefinition xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" name="透视表1" cacheId="1" dataCaption="值"><location ref="A1:B4" firstHeaderRow="1" firstDataRow="1" firstDataCol="1"/></pivotTableDefinition>'})
        root, told = self.one(packed(its), "图表：柱形图，表：透视")
        self.assertEqual(shown(root)[2], {"求和项:销售额": {"华东": "120", "华南": "90"}})
        self.assertIn("数来自透视表：透视表变大、变小以后，图的范围不会跟着变", told)
        self.assertNotIn("透视表", self.one(packed(its), "图表：柱形图，表：销售")[1])

    def test_a_table_that_goes_on(self):
        merged = '<mergeCells count="2"><mergeCell ref="A2:B2"/><mergeCell ref="A5:B5"/></mergeCells>'
        rows = [["店", "数"], ["一、华东区"], ["甲", 3], ["乙", 5], ["二、华南区"], ["丙", 4], [], ["丁", 6], ["戊", 7]]
        root, _ = self.one(book({"销售": sheet(rows, after=merged)}))
        self.assertEqual((shown(root)[2], refs(root)[1:]), ({"数": {"甲": "3", "乙": "5", "丙": "4", "丁": "6", "戊": "7"}}, ["('销售'!$A$3:$A$4,'销售'!$A$6,'销售'!$A$8:$A$9)", "('销售'!$B$3:$B$4,'销售'!$B$6,'销售'!$B$8:$B$9)"]))
        spaced = [["店", "数", "说明"], [], ["甲", 3], ["乙", 5, V("", f='IF(B4>9,"多","")')]]  # an empty line for the looks, below the names
        self.assertEqual(self.drawn(book(spaced)), {"数": {"甲": "3", "乙": "5"}})
        plan = [["月份", "销售额"], ["1月", 3], ["2月", 4], ["3月"], ["4月"]]  # months that are still to come
        self.assertEqual(self.drawn(book(plan), "图表：折线图"), {"销售额": {"1月": "3", "2月": "4", "3月": "", "4月": ""}})

    def test_one_number_beside_it(self):
        self.assertEqual(self.drawn(book([["店", "数", None, "币种", "汇率"], ["甲", 3, None, "美元", 7.1], ["乙", 5]])), {"数": {"甲": "3", "乙": "5"}})

    def test_excels_own_table(self):
        more = {"xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "table", "../tables/table1.xml")),
                "xl/tables/table1.xml": f'{TOP}<table xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" id="1" name="表1" displayName="表1" ref="B2:C5" totalsRowCount="1"><tableColumns count="2"><tableColumn id="1" name="店"/><tableColumn id="2" name="数"/></tableColumns></table>'}
        rows = [["左边写的"], [None, "店", "数", "别的"], [None, "甲", 3, 1], [None, "乙", 5, 1], [None, "汇总", V(8, f="SUBTOTAL(109,表1[数])"), 1]]
        root, _ = self.one(book({"销售": rows}, more=more), "图表：柱形图，区域：B2:C5")
        self.assertEqual((shown(root)[2], refs(root)), ({"数": {"甲": "3", "乙": "5"}}, ["'销售'!$C$2", "'销售'!$B$3:$B$4", "'销售'!$C$3:$C$4"]))

    def test_what_is_hidden(self):
        root, told = self.one(book({"销售": sheet([["店", "数", "底价"], *([f"店{i}", i, 9] for i in range(1, 9))], '<cols><col min="3" max="3" width="0" hidden="1" customWidth="1"/></cols>', '<autoFilter ref="A1:C9"/>', hidden=(2, 4, 5, 9))}))
        self.assertEqual((shown(root)[2], refs(root)), ({"数": {"店2": "2", "店5": "5", "店6": "6", "店7": "7"}}, ["'销售'!$B$1", "'销售'!$A$2:$A$9", "'销售'!$B$2:$B$9"]))  # so it goes with the filter
        self.assertIn("有 4 行现在是隐藏的，没有画；取消隐藏或筛选后，图里就有。隐藏的列没有画：底价", told)
        self.refused("这张表里没有数，画不成图。隐藏的列画不出来：数。", book({"销售": sheet([["店", "数"], ["甲", 3], ["乙", 5]], '<cols><col min="2" max="2" width="9" hidden="1"/></cols>')}))
        self.refused("「底价」这一列是隐藏的", book({"销售": sheet([["店", "数", "底价"], ["甲", 3, 2], ["乙", 5, 4]], '<cols><col min="3" max="3" width="9" hidden="1"/></cols>')}), "图表：柱形图，数据：底价")
        two = book({"藏着的": SHOPS, "销售": [["店", "数"], ["甲", 3], ["乙", 5]]}, states={"藏着的": "hidden"})
        self.assertEqual(self.drawn(two), {"数": {"甲": "3", "乙": "5"}})
        self.assertEqual([*self.drawn(two, "图表：柱形图，表：藏着的")], ["销售额", "成本"])

    def test_what_is_no_number(self):
        raw = book([["店", "堂食", "外卖"], ["甲", 3, V("1,200")], ["乙", "-", V("900")], ["丙", V("#DIV/0!", f="1/0"), 5]])
        root, told = self.one(raw)
        self.assertEqual((shown(root)[2], refs(root)[-1]), ({"堂食": {"甲": "3", "乙": "", "丙": ""}}, "'销售'!$B$2:$B$4"))
        self.assertIn("「外卖」没有画：C2 写着「1,200」，存成了文字，Excel 会把它画成 0。先用 cells 照写一遍，例如 {\"C2\": \"1,200\"}，就成了数", told)
        self.assertIn("B3、B4 里是「-」、「#DIV/0!」，不是数，Excel 会当成 0", told)
        self.refused('折线会掉到底。换成柱形图；或者同一次里用 cells 清空这些格子（{"B3": "", "B4": ""}）', raw, "图表：折线图，数据：堂食")
        new, _ = add(raw, "图表：折线图，数据：堂食、外卖", {"B3": "", "B4": "4", "C2": "1200", "C3": "900"})
        self.assertEqual(shown(self.new_ones(raw, new)[0])[2], {"堂食": {"甲": "3", "乙": "", "丙": "4"}, "外卖": {"甲": "1200", "乙": "900", "丙": "5"}})
        self.refused("选「转换为数字」", book([["店", "数"], ["甲", V("12", TEXT)], ["乙", V("13", TEXT)]]))
        self.refused("B3 写着「停业」，不算数，Excel 会把它画成 0。没有数就用 cells 清空它：{\"B3\": \"\"}", book([["店", "数"], ["甲", 3], ["乙", "停业"], ["丙", 4]]))
        self.refused("改成只写数，单位写进表头", book([["店", "数"], ["甲", "3元"], ["乙", "5元"]]))
        self.refused("先用 cells 在旁边空的地方列一块汇总", book([["日期", "店", "数"], [V(46023, DATE), "甲", 3], [V(46023, DATE), "乙", 4], [V(46024, DATE), "甲", 5]]))
        self.refused("没有数，画不成图", book([["店", "负责人"], ["甲", "陈一"]]))


class WhereTests(Case):
    """Where on the sheet it stands, and what the line says of it."""

    def test_too_many_columns(self):
        days = [["日期", "销量"], *([V(46000 + i, DATE), i % 7 + 1] for i in range(90))]
        for kind, told in (("柱形图", True), ("折线图", False)):
            self.assertEqual("有 90 根柱子，挤在一起看不清：随时间变的换折线图" in add(book(days), f"图表：{kind}")[1], told, kind)

    def corner(self, raw: bytes, line: str = "图表：柱形图") -> str:
        """The cell of the last chart that was added."""
        new, _ = add(raw, line)
        self.kept(raw, new)
        its = {n: x for n, x in parts_of(new).items() if re.search(r"/drawings/drawing\d+\.xml$", n) and parts_of(raw).get(n) != x}
        at = [e for x in its.values() for e in ET.fromstring(x)][-1].find(X + "from")
        return office.column_name(int(at.find(X + "col").text)) + str(int(at.find(X + "row").text) + 1)

    def test_beside_its_table_and_over_nothing(self):
        self.assertEqual(self.corner(book(SHOPS)), "E1")
        self.assertEqual(self.corner(book([[], [], *([None, *r] for r in SHOPS)])), "F3")
        far = [r + [None, None, "看这里"] if i == 3 else r for i, r in enumerate(SHOPS)]
        self.assertEqual(self.corner(book(far), "图表：柱形图，区域：A1:C5"), "H1")
        first, _ = add(book(SHOPS))
        self.assertEqual(self.corner(first), "E20")  # under the one that is there
        self.assertEqual(self.corner(packed(full()), "图表：柱形图，表：情况"), "E18")  # under a picture and a chart

    def test_below_when_beside_is_out_of_sight(self):
        wide = [["店", *(f"{i}月" for i in range(1, 13))], *([n, *range(1, 13)] for n in ("甲", "乙"))]
        self.assertEqual(self.corner(book(wide)), "A5")
        self.assertEqual(self.corner(book([*wide, [], ["备注写在这里"]])), "A7")
        self.assertEqual(self.corner(book([wide[0], *([f"店{i}", *range(1, 13)] for i in range(60))])), "O1")  # it is long as well
        self.assertEqual(self.corner(book(wide), "图表：柱形图，位置：右边"), "O1")
        self.assertEqual(self.corner(book(SHOPS), "图表：柱形图，位置：表格下面"), "A7")

    def test_where_the_user_wants_it(self):
        self.assertEqual(self.corner(book(SHOPS), "图表：柱形图，位置：H3"), "H3")
        self.assertEqual(self.corner(book(SHOPS), "图表：柱形图，放在：F2 开始"), "F2")
        self.refused("图放在 B2 会盖住 B2:K19 里已有的内容。换个位置，或者不写位置：会放在表格右边，E1", book(SHOPS), "图表：柱形图，位置：B2")
        self.refused("图放在 XFB2 放不下，那里靠着表的尽头，或者都是隐藏的。换个位置，或者不写位置：会放在表格右边，E1", book(SHOPS), "图表：柱形图，位置：XFB2")

    def test_never_where_nobody_sees_it(self):
        """The columns, or the rows, that are not used are hidden, so that it looks like a page."""
        no_columns, no_rows = '<cols><col min="12" max="16384" width="9" hidden="1"/></cols>', '<sheetFormatPr defaultRowHeight="14.25" zeroHeight="1"/>'
        self.assertEqual(self.corner(book({"销售": sheet(SHOPS, no_columns)})), "A7")
        self.assertEqual(self.corner(book({"销售": sheet(SHOPS, '<cols><col min="4" max="6" width="9" hidden="1"/></cols>')})), "G1")
        self.refused("这张表里没有空地方放图", book({"销售": sheet(SHOPS, no_rows + no_columns)}))
        numbered = sheet([[x, *r] for x, r in zip(("序号", 1, 2, 3, None), SHOPS)], '<cols><col min="1" max="1" width="9" hidden="1"/><col min="12" max="16384" width="9" hidden="1"/></cols>')
        self.assertEqual(self.corner(book({"销售": numbered})), "B7")
        for line in ("横轴：A列", "数据：A2:A4", "数据：序号"):
            self.refused("这一列是隐藏的，Excel 不画隐藏的格子。请用户先取消隐藏", book({"销售": numbered}), "图表：柱形图，" + line)
        gap = sheet(SHOPS, no_columns).replace("</sheetData>", "".join(f'<row r="{r}" hidden="1"/>' for r in range(6, 12)) + "</sheetData>")
        self.assertEqual(self.corner(book({"销售": gap})), "A12")  # below what is hidden
        everywhere = f'<xdr:wsDr xmlns:xdr="{X[1:-1]}"><xdr:twoCellAnchor><xdr:from><xdr:col>3</xdr:col><xdr:row>0</xdr:row></xdr:from><xdr:to><xdr:col>16383</xdr:col><xdr:row>1048575</xdr:row></xdr:to></xdr:twoCellAnchor></xdr:wsDr>'
        its = parts({"销售": sheet(SHOPS, after=f'<drawing xmlns:r="{R[:-1]}" r:id="rId1"/>')}, {"xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "drawing", "../drawings/drawing1.xml")), "xl/drawings/drawing1.xml": everywhere})
        self.refused("这张表里没有空地方放图", packed(its))

    def test_a_remark_over_the_whole_width_and_a_button(self):
        """Neither has anything in the cells that the chart would cover: the words of a joined cell stand in its first one, and of a button the sheet only says from where to where it is."""
        joined = lambda at: book({"销售": sheet([*SHOPS, [], [], ["说明：数由店长报，还没有核对"]], after=f'<mergeCells><mergeCell ref="{at}"/></mergeCells>')})
        self.assertEqual([self.corner(joined("A8:M9")), self.corner(joined("A8:M9"), "图表：柱形图，位置：下面"), self.corner(joined("A8:M9"), "图表：柱形图，位置：右边")], ["A11", "A11", "O1"])
        self.refused("图放在 E1 会盖住 E1:", joined("A8:M9"), "图表：柱形图，位置：E1")
        inside = sheet([*SHOPS, [], [], ["说明"], *[[]] * 28, ["备注"]], after='<mergeCells><mergeCell ref="A8:C12"/></mergeCells>')  # of its five rows only the first one has a cell
        self.assertEqual(self.corner(book({"销售": inside}), "图表：柱形图，位置：下面"), "A14")
        at = "".join(f"<{n}>" + "".join(f'<xdr:{x} xmlns:xdr="{X[1:-1]}">{{}}</xdr:{x}>' for x in ("col", "colOff", "row", "rowOff")) + f"</{n}>" for n in ("from", "to"))
        control = f'<controls><control shapeId="1025" name="按钮 1"><controlPr defaultSize="0"><anchor moveWithCells="1">{at}</anchor></controlPr></control></controls>'
        whole = '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="x14" xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main">{}</mc:Choice></mc:AlternateContent>'
        for wrap in ("{}", whole):  # (Excel wraps them)
            button = lambda *its: book({"销售": sheet(SHOPS, '<cols><col min="1" max="1" width="20" customWidth="1"/></cols>', after=wrap.format(control.format(*its)))})
            self.assertEqual(self.corner(button(5, 0, 1, 0, 7, 0, 3, 0)), "E6")
            self.assertEqual(self.corner(button(0, 0, 7, 0, 2, 0, 9, 0), "图表：柱形图，位置：下面"), "A12")
            self.refused("图放在 E2 会盖住 E2:", button(5, 0, 1, 0, 7, 0, 3, 0), "图表：柱形图，位置：E2")

    def test_columns_with_widths_of_their_own(self):
        """What the file says of a width has the edges of the cell in it: a chart that is thought to end a column earlier covers what stands there."""
        rows = [[*r, *[None] * 20, "负责人：甲"] if i == 1 else r for i, r in enumerate(SHOPS)]
        self.assertEqual(self.corner(book({"销售": sheet(rows, '<cols><col min="5" max="60" width="3.71" customWidth="1"/></cols>')}), "图表：柱形图，区域：A1:C5"), "A7")  # 20 x 26 pixels are not enough for 595
        self.assertEqual(self.corner(book({"销售": sheet(rows, '<cols><col min="5" max="60" width="5" customWidth="1"/></cols>')}), "图表：柱形图，区域：A1:C5"), "E1")  # 20 x 35 are
        self.assertEqual(self.corner(book({"销售": sheet(rows, '<cols><col min="5" max="60" width="3.71" customWidth="1"/></cols>')}), "图表：柱形图，区域：A1:C5，位置：右边"), "Z1")

    def test_the_end_of_a_sheet(self):
        """There is no cell behind XFD1048576."""
        last = f'<row r="1048574"><c r="A1048574" t="inlineStr"><is><t>店</t></is></c><c r="B1048574"><v>2024</v></c><c r="C1048574"><v>2025</v></c></row>'
        last += "".join(f'<row r="{r}"><c r="A{r}" t="inlineStr"><is><t>店{r}</t></is></c><c r="B{r}"><v>{r % 7 + 1}</v></c><c r="C{r}"><v>{r % 5 + 1}</v></c></row>' for r in (1048575, 1048576))
        low = book({"销售": sheet([]).replace("<sheetData></sheetData>", f"<sheetData>{last}</sheetData>")})
        for place in ("", "，位置：下面", "，位置：右边"):  # neither below nor beside it is there room for a chart
            self.refused("这张表里没有空地方放图", low, "图表：柱形图" + place)
        letters = [office.column_name(c) for c in (16381, 16382, 16383)]
        wide = "".join(f'<row r="{r}">' + "".join(f'<c r="{x}{r}"' + (f"><v>{r}</v></c>" if isinstance(v, int) else f' t="inlineStr"><is><t>{v}</t></is></c>') for x, v in zip(letters, its)) + "</row>"
                       for r, its in ((1, ("店", "收入", "成本")), (2, ("甲", 3, 4)), (3, ("乙", 5, 6))))
        far = book({"销售": sheet([]).replace("<sheetData></sheetData>", f"<sheetData>{wide}</sheetData>")})
        self.refused("这张表里没有空地方放图", far, "图表：柱形图，位置：右边")

    def test_on_another_sheet(self):
        raw = book({"一月": SHOPS, "汇总": [["说明"], [], ["写在这里"]], "空的": []})
        for place, told in {"汇总!H2": "，在表「汇总」里，从 H2 起", "汇总": "，在表「汇总」里，原有内容右边，从 C1 起", "放在汇总表里": "，在表「汇总」里，原有内容右边，从 C1 起", "「汇总」下面": "，在表「汇总」里，原有内容下面，从 A5 起",
                            "空的": "，在表「空的」里，从 A1 起", "汇总！A5": "，在表「汇总」里，从 A5 起", "一月!H2": "，在表「一月」里，从 H2 起", "一月": "，在表「一月」里，表格右边，从 E1 起", "$F$3": "，在表「一月」里，从 F3 起"}.items():
            with self.subTest(place):
                new, notes = add(raw, "图表：柱形图，表：一月，位置：" + place)
                self.kept(raw, new)
                self.assertIn(told, notes)
                self.assertEqual(refs(self.new_ones(raw, new)[0])[0], "'一月'!$B$1")
        self.refused("图放在 A1 会盖住 A1:", raw, "图表：柱形图，表：一月，位置：汇总!A1")
        self.refused("没有叫「三月」的工作表", raw, "图表：柱形图，表：一月，位置：三月!H2")
        for place in ("H列", "第 20 行", "左边", "新的工作表里"):
            self.refused(f"「位置：{place}」看不懂。能写一个格子（H2；别的工作表写 空的!H2）、表格右边、表格下面，或者不写", raw, "图表：柱形图，表：一月，位置：" + place)

    def test_a_sheet_that_is_too_large(self):
        """It is no reason not to draw the small table beside it; and it is not called broken."""
        long = [["店", *"甲乙丙丁戊己庚辛壬"], *([f"第{i}", *range(1, 10)] for i in range(30))]
        raw = book({"明细": long, "汇总": SHOPS})
        with mock.patch.object(office_tables, "MOST_CELLS", 200):
            self.assertEqual([*self.drawn(raw)], ["销售额", "成本"])
            self.assertEqual([*self.drawn(raw, "图表：柱形图，表：汇总")], ["销售额", "成本"])
            for line in ("图表：柱形图，表：明细", "图表：柱形图，区域：明细!A1:C5"):
                self.refused("表「明细」太大了，画出来看不清。先另做一张小的汇总表再画", raw, line)
            self.refused("表「明细」太大了", book({"明细": long, "说明": [["写在这里"]]}))
        with mock.patch.object(office, "MAX_PART", 200):
            self.refused("太大了，读不了", raw, error=office.Unreadable)

    def test_a_print_area(self):
        raw = book({"销售": SHOPS}, defined='<definedName name="_xlnm.Print_Area" localSheetId="0">销售!$A$1:$C$5</definedName>')
        self.assertIn("这张表设了打印区域（A1:C5），图不在里面，打印不出来", add(raw)[1])

    def test_colours_of_the_workbook(self):
        of_theme = lambda root: [e.get("val") for s in root.iter(C + "ser") for e in s.find(C + "spPr").iter() if e.tag.endswith("schemeClr")]
        self.assertEqual(of_theme(self.one(packed(full()), "图表：柱形图，表：情况")[0]), ["accent1", "accent2"])
        self.assertEqual(of_theme(self.one(book(SHOPS))[0]), [])

    def test_how_the_line_may_be_written(self):
        raw = book({"一月": SHOPS, "二月": [["店", "数"], ["甲", 3], ["乙", 5]]})
        for line in ("图表：柱形图，表：二月", "柱形图，表：二月", "图表：柱形图\n表：二月", "图表：柱形图，工作表：「二月」", "图表：柱状图，区域：二月!A1:B3", "图表：柱形图，区域：二月!$A$1:$B$3", "图表：柱形图，区域：二月！A1：B3", "- 图表：柱形图，表：第2张", ["图表：柱形图，表：二月"],
                     {"类型": "柱形图", "表": "二月"}, [{"type": "柱形图", "sheet": "二月", "range": "A1:B3"}], {"图表": "柱形图", "表": "二月", "数据": ["数"]}, "图表：柱形图，表：二月，数据：B2:B3，横轴：A2:A3", "图表：柱形图，表：二月，数据：数"):
            with self.subTest(line):
                self.assertEqual(self.drawn(raw, line), {"数": {"甲": "3", "乙": "5"}})
        self.assertEqual(self.drawn(raw, "图表：柱形图，表：一月，区域：A1:B3"), {"销售额": {"人民路": "120", "解放路": "98"}})
        self.assertEqual(self.drawn(raw, "图表：柱形图，表：一月，区域：B2:B3"), {"销售额": {"人民路": "120", "解放路": "98"}})  # without its header and the names: they go with it
        self.assertEqual(self.drawn(raw, "图表：柱形图，表：一月，数据：C列"), {"成本": {"人民路": "70", "解放路": "60", "开发区": "41"}})
        self.assertEqual(self.drawn(raw, "图表：柱形图，表：一月，数据：B:C"), self.drawn(raw, "图表：柱形图，表：一月"))
        for line in ("图表：柱形图，表：一月，标题：甲；图表：饼图，标题：乙，表：二月", "1. 图表：柱形图，表：一月，标题：甲 2. 图表：饼图，标题：乙，表：二月", "图表1：柱形图，标题：甲，表：一月；图表2：饼图，标题：乙，表：二月", ["柱形图，表：一月，标题：甲", "饼图，标题：乙，表：二月"],
                     '[{"type": "bar", "sheet_name": "一月", "title": "甲"}, {"chart_type": "pie", "title": "乙", "sheet": "二月"}]'):
            with self.subTest(line):
                new, _ = add(raw, line)
                self.assertEqual([(k, t[0]) for k, t, _ in map(shown, self.new_ones(raw, new))], [("柱形图", "甲"), ("饼图", "乙")])
        one = book(SHOPS)
        for asked, want in (({"type": "bar", "title": "各店", "x_axis": "店", "y_axis": "成本"}, ("柱形图", "各店", ["成本"])), ('{"type": "line", "data_range": "A1:B4"}', ("折线图", "销售额", ["销售额"])), ("图表：柱形图，A1:B4", ("柱形图", "销售额", ["销售额"])),
                            ({"type": "bar", "unit": "万元", "stacked": True}, ("堆积柱形图", "单位：万元", ["销售额", "成本"])), ({"图表类型": "柱形图", "数据列": "成本"}, ("柱形图", "成本", ["成本"])), ("图表类型=条形图", ("条形图", "", ["销售额", "成本"])),
                            ({"type": "column", "categories": "店", "values": ["销售额", "成本"]}, ("柱形图", "", ["销售额", "成本"])), ("图表：柱形图，标题：2026 年：各店", ("柱形图", "2026 年：各店", ["销售额", "成本"]))):
            with self.subTest(asked):
                kind, title, its = shown(self.one(one, asked)[0])
                self.assertEqual((kind, title, [*its]), want)
        self.assertIn("「width：600」、「颜色：蓝色」没有用上：能写的有 标题、表、区域、位置、数据、", add(one, {"type": "bar", "width": 600, "颜色": "蓝色"})[1])
        for nothing in ([], {}, [""], " ", "null", "[]", "无", None, False):
            with self.subTest(nothing):
                self.refused("要给 cells，例如", one, nothing)
                self.assertEqual(add(one, nothing, {"B2": "130"}), add(one, None, {"B2": "130"}))
        for cells in ('{"B2": "130"}', "B2: 130", "B2=130", {"B2": 130}):
            self.assertEqual(shown(self.one(one, "图表：柱形图，数据：销售额", cells)[0])[2]["销售额"]["人民路"], "130")
        for cells in ("B2 改成 130", "{'B2': '130'}", ["B2=130"], [{"cell": "B2", "value": 1}], 5):  # nothing of it is left out without a word
            self.refused("要给 cells，例如", one, "图表：柱形图", cells=cells)
        self.refused("CSV 只存文字，放不了图表。照它的内容新做一份 .xlsx", "店,数\n甲,1\n乙,2\n".encode(), cells=None, name="a.csv")
        for why, line in (("没有叫「三月」的工作表。文件里有：一月、二月", "图表：柱形图，表：三月"), ("有好几张「月」的工作表", "图表：柱形图，表：月"), ("看不懂", "图表：柱形图，区域：左上角那块"), ("里没有内容", "图表：柱形图，表：一月，区域：H1:J5"),
                          ("没看出要画哪种图", "图表：各店"), ("还画不了", "图表：雷达图，表：一月"), ("没有叫「利润」的列", "图表：散点图，表：一月，横轴：利润"), ("没有叫「利润」的列或行", "图表：柱形图，表：一月，数据：利润"), ("要给 cells，例如", " \n ")):
            with self.subTest(line):
                self.refused(why, raw, line)

    def test_in_a_new_file_these_words_mean_nothing(self):
        told: list[str] = []
        documents.made(Path("a.xlsx"), "| 店 | 数 |\n|---|---|\n| 甲 | 3 |\n| 乙 | 5 |\n图表：柱形图，区域：A1:B3，位置：F2\n", told)
        self.assertIn("「区域：A1:B3」、「位置：F2」没有用上", told[0])
        kept = documents.made(Path("a.xlsx"), "| 店 | 数 |\n|---|---|\n| 甲 | 3 |\n| 乙 | 5 |\n图表：柱形图\n区域：华东\n")
        self.assertIn("区域：华东", office.read(kept))


class RefusedTests(Case):
    """What cannot be kept whole is said so, and nothing is handed back."""

    def test_files_that_are_left_alone(self):
        its = parts({"销售": SHOPS})
        self.refused("有数字签名", packed({**its, "_xmlsignatures/origin.sigs": "x"}))
        self.refused("共享工作簿", packed({**its, "xl/revisions/revisionHeaders.xml": "<headers/>"}))
        self.refused("严格 Open XML", packed({**its, "xl/workbook.xml": its["xl/workbook.xml"].replace("http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://purl.oclc.org/ooxml/spreadsheetml/main")}))
        binary = packed({"[Content_Types].xml": its["[Content_Types].xml"], "_rels/.rels": rels(("rId1", "officeDocument", "xl/workbook.bin")), "xl/workbook.bin": "\x01", "xl/theme/theme1.xml": theme()})
        self.refused("是二进制工作簿（.xlsb），读不了。请用户在 Excel 里另存为 .xlsx", binary)
        self.assertRaisesRegex(office.Unreadable, "二进制工作簿", office.read, binary)
        self.refused("有密码", b"\xd0\xcf\x11\xe0" + bytes(600) + "EncryptedPackage".encode("utf-16-le"))
        self.refused("旧格式", b"\xd0\xcf\x11\xe0" + bytes(600))
        self.refused("文件坏了", packed({**its, "xl/worksheets/sheet1.xml": its["xl/worksheets/sheet1.xml"].replace("</sheetData>", "")}))
        self.refused("图形信息坏了", packed({**its, "xl/worksheets/sheet1.xml": sheet(SHOPS, after=f'<drawing xmlns:r="{R[:-1]}" r:id="rId9"/>')}))
        self.refused("要给 cells", book(SHOPS), "图表：柱形图", cells=["B2", "5"])
        self.refused("设了保护，加不了图", book({"销售": sheet(SHOPS, after='<sheetProtection sheet="1" objects="1" scenarios="1"/>')}))
        self.assertTrue(self.drawn(book({"销售": sheet(SHOPS, after='<sheetProtection sheet="1"/>')})))  # drawings are allowed there

    def test_broken_in_every_way(self):
        """Never with an error of Python's, and never with half a chart."""
        whole = {**parts({"销售": sheet(SHOPS, after='<drawing r:id="rId1"/>')}, {"xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "drawing", "../drawings/drawing1.xml")), "xl/drawings/drawing1.xml": PICTURE,
                 "xl/drawings/_rels/drawing1.xml.rels": rels(("rId1", "image", "../media/image1.png")), "xl/media/image1.png": b"\x89PNG"})}
        self.assertTrue(self.drawn(packed(whole)))
        for part in whole:
            for how, body in (("cut", str(whole[part])[:-20]), ("empty", ""), ("no xml", "abc"), ("of another kind", f"{TOP}<a><b/></a>"), ("not there", None)):
                if part == "xl/media/image1.png" or (part, how) in {("xl/styles.xml", "not there"), ("xl/styles.xml", "of another kind"), ("xl/drawings/_rels/drawing1.xml.rels", "not there"), ("xl/_rels/workbook.xml.rels", "not there")}:
                    continue  # (that can be done without)
                with self.subTest(part, how=how):
                    its = {n: body if n == part else x for n, x in whole.items() if n != part or body is not None}
                    self.refused("", packed(its), error=ValueError)
        raw = packed(whole)
        for data in (raw[:-60], raw[:len(raw) // 2], raw[:30], b"", b"PK\x05\x06" + bytes(18)):
            self.refused("", data)
        at = raw.index(b"<sheetData>") if b"<sheetData>" in raw else raw.index(b"xl/worksheets/sheet1.xml") + 40
        self.refused("文件坏了", raw[:at] + bytes([raw[at] ^ 0x55, raw[at + 1] ^ 0x55]) + raw[at + 2:])  # what is unpacked is not what was packed

    def test_odd_numbers_and_long_words(self):
        self.assertEqual(self.drawn(book([["店", "数"], ["甲", 3], ["乙", V("1E308")._replace(v=1e308)]]))["数"]["甲"], "3")
        self.assertEqual(len(self.drawn(book([["编码", "数"], ["1" * 400, 3], ["2", 4]]))["数"]), 2)
        self.refused("没看出要画哪种图", book(SHOPS), "[" * 5000)
        its = parts({"销售": SHOPS}, {"xl/worksheets/_rels/sheet1.xml.rels": rels(("rId1", "table", "../tables/table1.xml")), "xl/tables/table1.xml": f'{TOP}<table xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" id="1" '
                                     'name="表1" displayName="表1" ref="A1:C4" headerRowCount="99999999999"><tableColumns count="0"/></table>'})
        self.assertEqual([*self.drawn(packed(its), "图表：柱形图，区域：A1:C4")], ["销售额", "成本"])
        its = parts({"销售": SHOPS})
        its["[Content_Types].xml"] = re.sub(r"(<Types[^>]*>)", r'\1<Default Extension="a" ContentType="a/b"></Default>' + "<!--x-->" * 60, its["[Content_Types].xml"])
        self.assertTrue(self.drawn(packed(its)))  # (each of them once doubled the time)

    def test_a_sheet_that_is_a_chart(self):
        its = parts({"销售": SHOPS, "图": "<chartsheet/>"})
        its["xl/_rels/workbook.xml.rels"] = its["xl/_rels/workbook.xml.rels"].replace("worksheets/sheet2.xml", "chartsheets/sheet1.xml").replace('Id="rId2" Type="' + R + "worksheet", 'Id="rId2" Type="' + R + "chartsheet")
        its["xl/chartsheets/sheet1.xml"] = its.pop("xl/worksheets/sheet2.xml")
        self.assertTrue(self.drawn(packed(its)))
        self.refused("不是普通的工作表", packed(its), "图表：柱形图，表：图")


class ToolTests(engine.Case):
    """Through the tool that a model uses."""

    def test_asked_about_told_and_put_back(self):
        f, raw = self.tmp / "销售.xlsm", packed(full())
        f.write_bytes(raw)
        c = engine.tools(engine.call("edit_sheet", path="销售.xlsm", charts="图表：柱形图，标题：各店，表：情况"))
        self.answer = False
        self.turn("加个柱状图", c, engine.says("没有加"))
        self.assertEqual((f.read_bytes(), self.asked[-1][1]), (raw, "要修改 销售.xlsm：在表「情况」里加柱形图「各店（万元）」，可以吗？"))
        self.assertIn("图表：在表「情况」里加了柱形图「各店（万元）」", self.asked[-1][2])
        self.answer = True
        self.turn("加个柱状图", c, engine.says("加好了"))
        out = self.result()["output"]
        self.assertIn("加了图表，在表「情况」里，表格右边，从 E18 起：柱形图「各店（万元）」，横轴是店：人民路、解放路、开发区；画的是销售额、成本。没有画：合计（行）。", out)
        self.assertIn("加了 1 个图表：\n- 图表：在表「情况」里加了柱形图「各店（万元）」", out)
        self.assertIn("图表：柱形图，标题：各店（万元）", documents.text(f))
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual(f.read_bytes(), raw)

    def test_a_refusal_leaves_the_file_alone(self):
        f, raw = self.tmp / "销售.xlsx", book({"一月": SHOPS, "二月": SHOPS})
        f.write_bytes(raw)
        for args, why in (({"charts": "图表：柱形图"}, "没有改 销售.xlsx：「图表：柱形图」：有 2 块数据"), ({"charts": "图表：饼图，表：一月，数据：利润", "cells": {"一月!B2": "5"}}, "没有叫「利润」的列或行"), ({}, "加图表给 charts")):
            self.turn("加", engine.tools(engine.call("edit_sheet", path="销售.xlsx", **args)), engine.says("不行"))
            self.assertFalse(self.result()["ok"])
            self.assertIn(why, self.result()["output"])
        self.assertEqual((f.read_bytes(), self.asked), (raw, []))

    def test_a_file_of_the_same_name_elsewhere(self):
        """去年/销售.xlsx is not the file that gets the chart."""
        f, other = self.tmp / "销售.xlsx", self.tmp / "去年" / "销售.xlsx"
        other.parent.mkdir()
        for p, rows in ((f, SHOPS), (other, [["店", "销售额"], ["甲", 3], ["乙", 5]])):
            p.write_bytes(book(rows))
        raw = f.read_bytes()
        for said, ok in (("去年/销售.xlsx", False), (str(other), False), ("销售.xlsx", True), (str(f), True)):
            f.write_bytes(raw)
            self.turn("加", engine.tools(engine.call("edit_sheet", path="销售.xlsx", charts=f"图表：柱形图，文件：{said}")), engine.says("好"))
            self.assertEqual(self.result()["ok"], ok, self.result()["output"])
            self.assertEqual("加在 Excel 里的图只能画这份文件自己的表，不能从" in self.result()["output"], not ok)

    def test_cells_and_charts_in_one_question(self):
        f = self.tmp / "销售.xlsx"
        f.write_bytes(book(SHOPS))
        self.turn("改", engine.tools(engine.call("edit_sheet", path="销售.xlsx", cells={"B2": "130"}, charts=["图表：柱形图，数据：销售额", "图表：饼图，数据：成本"])), engine.says("好了"))
        self.assertTrue(self.result()["ok"], self.result()["output"])
        self.assertEqual([x[1] for x in self.asked], ["要修改 销售.xlsx：动 1 格；在表「销售」里加柱形图「销售额」；在表「销售」里加饼图「成本」，可以吗？"])
        self.assertIn("动了 1 格，加了 2 个图表：\n- 图表：在表「销售」里加了柱形图「销售额」\n- 图表：在表「销售」里加了饼图「成本」\n- B2", self.result()["output"])


class ToldTests(unittest.TestCase):
    def test_which_chart_was_added(self):
        raw = packed(full())
        new, _ = add(raw, "图表：折线图，表：费用")
        self.assertEqual(changed.text(changed.told("a.xlsx", raw, new)), "加了 1 个图表：\n- 图表：在表「费用」里加了折线图「费用」")
        self.assertEqual(changed.text(changed.told("a.xlsx", new, raw)), "少了 1 个图表：\n- 图表：删掉了折线图「费用」")
        key = "sk-0123456789abcdef0123456789"
        self.assertNotIn(key, changed.text(changed.told("a.xlsx", raw, add(raw, f"图表：折线图，表：费用，标题：{key}")[0])))


if __name__ == "__main__":
    unittest.main()
