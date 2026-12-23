---
name: office-files
description: 用户说"这份合同讲了什么""写个通知存成 Word""做个表格""做个 PPT""把租金改成 3500""把 B3 改成 1200"，"转成 PDF"，或提到 .docx、.xlsx、.pptx、.pdf 文件时用。看、做、改 Word、Excel、PPT，看 PDF 和扫描件，都走这里，不用装 Office。
---

# Word、Excel、PPT、PDF

工具有两套名字，做的是同一件事：没有 `read_file` 的（Claude Code、Codex），用括号里那个。

| 用户说 | 你敲 |
|---|---|
| "这份合同讲了什么 / 表里哪个月最高" | `read_file`（`read_document`） |
| "这个 PDF / 扫描件讲了什么" | 同上；长的分几次，pages="5-12" |
| "写个放假通知，存成 Word" | `write_file`（`write_document`），path 以 .docx 结尾，content 写 Markdown |
| "把这些数做成表格，加一行合计" | 同上，.xlsx：Markdown 表格，合计写 `=SUM(B2:B9)` |
| "用这篇文章做个 PPT" | 同上，.pptx：封面一个 `#`，每页一个 `##` |
| "把租金改成 3500 / 删掉第三条" | 先读，再 `edit_file`（`edit_document`），old_text 照读出来的抄 |
| "改的地方标出来给对方看" | 同上，加 track=true（只有 Word） |
| "B3 改成 1200 / 加一列单价" | `edit_sheet`，cells 写 {"B3": "1200"} |
| "转成 PDF" | 先有 Word 文件，再运行下面那条命令 |

## 摊牌

不用摊，直接做一版。只有题目、没有内容的 PPT，动手前说一句打算做几页、讲哪几块，用户没意见就做。

## 选择

存在哪、叫什么：用户没说就放工作目录，按内容起名。PPT 颜色默认蓝；机关、党建的用红，写在最前面一行"主题：红"。

## 走完

1. 【你】改之前先读一遍。原文以读出来的为准，不以用户念的为准。
2. 【你】写 Word：第一行 `#` 写标题，层次用 `##`、`###`，条目用列表，数字放表格。
3. 【你】写 PPT：封面下面一两行写单位、日期；一页一件事，四到六条，一条一句话；数字放表格；两边对比就写两个 `###`；要讲的话放"备注："。
4. 【你】用户有模板的：先复制一份模板（.dotx、.xltx、.potx 的，副本名字写成 .docx、.xlsx、.pptx），再在副本上一处一处改，版式全留着。
5. 【你】做完说文件在哪、有几页或几行。

转成 PDF（电脑上装了 Word 或 WPS 才行，路径写绝对路径；只有 WPS 就把 `Word.Application` 换成 `KWPS.Application`）：

```powershell
$w = New-Object -ComObject Word.Application; try { $d = $w.Documents.Open('C:\路径\通知.docx', $false, $true); $d.ExportAsFixedFormat('C:\路径\通知.pdf', 17); $d.Close(0) } finally { $w.Quit() }
```

PPT 换成 `PowerPoint.Application`、`$w.Presentations.Open('…', -1, 0, 0)`、`$d.SaveAs('….pdf', 32)`、`$d.Close()`。

## 停下让用户做的

- 没装 Word 和 WPS 又要 PDF：做好 Word 文件，请用户找一台有的电脑另存为 PDF。
- .doc、.xls、.ppt 老格式和加了密码的：请用户在 Word 或 WPS 里打开，另存为新格式。
- 说"正开着，写不进去"：请用户先把那个文件关掉。

## 验证

改完再读一遍，看到新的内容才算改好。公式的结果要等 Excel 打开才算出来：要报合计，自己先算一遍。

## 坑

| 现象 | 做法 |
|---|---|
| 说找不到那段原文 | 空格、标点、全角半角不一样。重新读那一段，照抄 |
| 说有好几处 | 多抄一句前后文，或 replace_all |
| 说"这一页是图，下面是认出来的字" | 扫描件：金额、日期、证件号这些数字念给用户核对，不要当准的用 |
| PDF 要改 | 改不了。要原来的 Word；没有就读出来重新做一份 Word |
| 用户要图表、合并单元格、公文红头 | 这几样做不出来，直说；有模板就在模板的副本上填 |
| 图片没进去，出现了 [说明] | 图片路径写错了，或不是图片。写绝对路径，或放在同一个文件夹 |
