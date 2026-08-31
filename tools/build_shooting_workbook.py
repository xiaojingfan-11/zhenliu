from __future__ import annotations

"""Build the human shooting workbook without an external Node runtime."""

import json
import sys
import zipfile
from datetime import datetime, timezone
from html import escape
from pathlib import Path


VISUAL_NAMES = {
    "talking-head": "真人口播/正面镜头",
    "screen-recording": "屏幕录制或软件操作",
    "proof-screen": "证据截图或结果画面",
    "text-card": "重点文字卡",
    "b-roll": "补充画面",
    "diagram": "结构图或流程图",
}
TRANSITION_NAMES = {
    "cut": "直接切换",
    "crossfade": "柔和淡入淡出",
    "match-cut": "动作/构图匹配切换",
    "wipe": "方向擦除",
    "none": "无",
}


def _human_text(value: object) -> str:
    if isinstance(value, dict):
        return str(value.get("text") or value.get("description") or value.get("type") or "").strip()
    if isinstance(value, list):
        return "；".join(str(item).strip() for item in value if str(item).strip())
    return str(value or "").strip()


def _scene_time(scene: dict[str, object], edge: str) -> object:
    return scene.get(f"{edge}_seconds", scene.get(f"{edge}_time", ""))


def _cell(ref: str, value: object, style: int = 0) -> str:
    text = escape(str(value if value is not None else ""))
    preserve = ' xml:space="preserve"' if text != text.strip() or "\n" in text else ""
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t{preserve}>{text}</t></is></c>'


def _column_name(number: int) -> str:
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def build_workbook(scene_path: Path, output_path: Path, title: str = "拍摄执行表") -> Path:
    payload = json.loads(scene_path.read_text(encoding="utf-8"))
    scenes = payload.get("scenes", []) if isinstance(payload, dict) else []
    scenes = scenes if isinstance(scenes, list) else []
    headers = ["镜头", "时长", "逐字口播", "画面内容", "屏幕文字", "字幕重点", "转场", "拍摄动作/情绪", "录音备注"]
    rows: list[list[object]] = []
    for index, raw in enumerate(scenes, 1):
        scene = raw if isinstance(raw, dict) else {}
        emphasis = scene.get("caption_emphasis", "")
        if isinstance(emphasis, list):
            emphasis = "、".join(str(item) for item in emphasis)
        visual_value = scene.get("visual_asset", "")
        visual = _human_text(visual_value)
        visual_type = str(visual_value.get("type", "")) if isinstance(visual_value, dict) else visual
        visual_label = visual if isinstance(visual_value, dict) and visual_value.get("description") else VISUAL_NAMES.get(visual_type, visual)
        transition = str(scene.get("transition", ""))
        rows.append([
            index,
            f"{_scene_time(scene, 'start')}—{_scene_time(scene, 'end')} 秒",
            _human_text(scene.get("narration_range", "")),
            visual_label,
            _human_text(scene.get("on_screen_text", "")),
            emphasis,
            TRANSITION_NAMES.get(transition, transition),
            "",
            "",
        ])

    sheet_rows = [
        f'<row r="1" ht="30" customHeight="1">{_cell("A1", title, 1)}</row>',
        '<row r="2" ht="28" customHeight="1">'
        + "".join(_cell(f"{_column_name(i)}2", value, 2) for i, value in enumerate(headers, 1))
        + "</row>",
    ]
    for row_index, values in enumerate(rows, 3):
        cells = "".join(_cell(f"{_column_name(i)}{row_index}", value, 3) for i, value in enumerate(values, 1))
        sheet_rows.append(f'<row r="{row_index}" ht="72" customHeight="1">{cells}</row>')
    final_row = max(2, len(rows) + 2)
    widths = [9, 13, 42, 28, 24, 20, 16, 24, 24]
    columns = "".join(f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>' for i, width in enumerate(widths, 1))
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetViews><sheetView workbookViewId="0" showGridLines="0"><pane ySplit="2" topLeftCell="A3" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f'<cols>{columns}</cols><sheetData>{"".join(sheet_rows)}</sheetData>'
        f'<mergeCells count="1"><mergeCell ref="A1:I1"/></mergeCells><autoFilter ref="A2:I{final_row}"/>'
        '</worksheet>'
    )
    styles_xml = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<fonts count="3"><font><sz val="11"/><name val="PingFang SC"/></font><font><b/><color rgb="FFFFFFFF"/><sz val="14"/><name val="PingFang SC"/></font><font><b/><color rgb="FF17365D"/><sz val="11"/><name val="PingFang SC"/></font></fonts>
<fills count="4"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF17365D"/><bgColor indexed="64"/></patternFill></fill><fill><patternFill patternType="solid"><fgColor rgb="FFD9EAF7"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="2"><border/><border><left style="thin"><color rgb="FFD9E2F3"/></left><right style="thin"><color rgb="FFD9E2F3"/></right><top style="thin"><color rgb="FFD9E2F3"/></top><bottom style="thin"><color rgb="FFD9E2F3"/></bottom></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf><xf numFmtId="0" fontId="2" fillId="3" borderId="1" xfId="0" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf><xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'''
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    files = {
        "[Content_Types].xml": '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/><Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/><Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/></Types>''',
        "_rels/.rels": '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/><Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/></Relationships>''',
        "xl/workbook.xml": '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="拍摄执行表" sheetId="1" r:id="rId1"/></sheets></workbook>''',
        "xl/_rels/workbook.xml.rels": '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>''',
        "xl/worksheets/sheet1.xml": sheet_xml,
        "xl/styles.xml": styles_xml,
        "docProps/core.xml": f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>{escape(title)}</dc:title><dc:creator>蒸馏</dc:creator><dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created></cp:coreProperties>''',
        "docProps/app.xml": '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>蒸馏</Application></Properties>''',
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return output_path


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        raise SystemExit("usage: build_shooting_workbook.py scene-plan.json output.xlsx [title]")
    build_workbook(Path(argv[1]), Path(argv[2]), argv[3] if len(argv) > 3 else "拍摄执行表")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
