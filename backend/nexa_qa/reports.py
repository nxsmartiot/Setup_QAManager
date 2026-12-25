"""Immutable, evidence-based technical reports and approved certificates."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether,
)

GREEN = colors.HexColor("#12503D")
DARK = colors.HexColor("#16382E")
MUTED = colors.HexColor("#53665F")
LIGHT = colors.HexColor("#EAF3EE")
BORDER = colors.HexColor("#D4E1D9")
ORANGE = colors.HexColor("#9C5424")

TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
SECRET_KEYS = {
    "password", "passwd", "token", "api_key", "apikey", "authorization",
    "secret", "credentials", "access_token", "refresh_token", "private_key",
    "auth_token", "jwt", "session_cookie",
}

class ReportUnavailable(RuntimeError):
    """Evidence is not eligible for the requested document."""


def _clean(data):
    if isinstance(data, dict):
        return {
            str(key): _clean(value)
            for key, value in data.items()
            if str(key).lower().replace("-", "_") not in SECRET_KEYS
        }
    if isinstance(data, (list, tuple)):
        return [_clean(item) for item in data]
    return data


def _fmt(value):
    if value is None or value == "":
        return "Not recorded"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value))


def _certificate_guard(session):
    results = session.get("results") or []
    mandatory = [
        item for item in results if str(item.get("classification", "")).lower() == "mandatory"
    ]
    approval = session.get("approval") or {}
    if (
        str(session.get("mode", "")).lower() not in {"simulation", "real", "hybrid", "regression"}
        or session.get("hardware_verified") is not True
        or str(session.get("state", "")).lower() != "completed"
        or session.get("cleanup_verified") is not True
        or not mandatory
        or any(str(item.get("status", "")).lower() != "passed" for item in mandatory)
        or approval.get("status") != "Tested & Approved"
        or not approval.get("engineer")
        or not approval.get("at")
        or not (session.get("controller") or {}).get("serial")
    ):
        raise ReportUnavailable(
            "Customer certificate unavailable: completed independent hardware evidence, "
            "all mandatory checks passed, verified cleanup and authorized approval are required"
        )


def _duration(session):
    try:
        start = datetime.fromisoformat(str(session["created_at"]).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(session["finished_at"]).replace("Z", "+00:00"))
        elapsed = int((end - start).total_seconds())
        if elapsed < 0:
            return None
        hours, rest = divmod(elapsed, 3600)
        minutes, seconds = divmod(rest, 60)
        return f"{hours}h {minutes:02d}m {seconds:02d}s"
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _reference(session):
    sid = str(session.get("id") or "unassigned")
    stamp = str(session.get("created_at") or "")
    year = stamp[:4] if stamp[:4].isdigit() else "UNDATED"
    return f"QA-{year}-{sid}"


def _p_styles():
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("NexaTitle", parent=styles["Title"], fontName="Helvetica-Bold",
        fontSize=24, leading=29, textColor=DARK, alignment=TA_CENTER, spaceAfter=6))
    styles.add(ParagraphStyle("NexaHeading", fontName="Helvetica-Bold", fontSize=13,
        leading=16, textColor=GREEN, spaceBefore=13, spaceAfter=6, keepWithNext=True))
    styles.add(ParagraphStyle("NexaBody", fontName="Helvetica", fontSize=9.2,
        leading=13, textColor=DARK, spaceAfter=5, splitLongWords=True))
    styles.add(ParagraphStyle("NexaSmall", parent=styles["NexaBody"], fontSize=8.2, leading=11))
    styles.add(ParagraphStyle("NexaHeader", parent=styles["NexaSmall"], textColor=colors.white,
        fontName="Helvetica-Bold"))
    styles.add(ParagraphStyle("NexaCenter", parent=styles["NexaBody"], alignment=TA_CENTER))
    styles.add(ParagraphStyle("NexaStamp", parent=styles["NexaCenter"], fontSize=16,
        leading=20, textColor=GREEN, fontName="Helvetica-Bold"))
    styles.add(ParagraphStyle("NexaAlert", parent=styles["NexaBody"], textColor=ORANGE,
        fontName="Helvetica-Bold"))
    return styles


def _paragraph(value, style):
    return Paragraph(escape(_fmt(value)).replace("\n", "<br/>"), style)


def _table(rows, styles, widths, *, header=False):
    body = [
        [_paragraph(c, styles["NexaHeader"] if header and i == 0 else styles["NexaSmall"])
            for c in row]
        for i, row in enumerate(rows)
    ]
    t = Table(body, colWidths=[w * mm for w in widths], repeatRows=1 if header else 0,
              hAlign="LEFT")
    rules = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, BORDER),
    ]
    if header:
        rules.extend([
            ("BACKGROUND", (0, 0), (-1, 0), GREEN),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
        ])
    else:
        rules.append(("BACKGROUND", (0, 0), (0, -1), LIGHT))
    t.setStyle(TableStyle(rules))
    return t


def _page(canvas, doc, scope):
    w, h = A4
    canvas.setFillColor(GREEN)
    canvas.rect(0, h - 14 * mm, w, 14 * mm, stroke=0, fill=1)
    canvas.setFillColor(colors.white)
    canvas.setFont("Helvetica-Bold", 15)
    canvas.drawString(18 * mm, h - 9.6 * mm, "N E X A")
    canvas.setFont("Helvetica", 9)
    canvas.drawRightString(w - 18 * mm, h - 9.4 * mm, "QUALITY CONTROL")
    canvas.setStrokeColor(BORDER)
    canvas.line(18 * mm, 16 * mm, w - 18 * mm, 16 * mm)
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 8)
    canvas.drawString(18 * mm, 10.4 * mm, scope)
    canvas.drawRightString(w - 18 * mm, 10.4 * mm, f"Page {doc.page}")


def _metric_chart(metrics, label, aliases, scope):
    # Use only observed samples and do not infer values for missing data.
    datasets = []
    for alias in aliases:
        series = []
        for i, item in enumerate(metrics):
            if not isinstance(item, dict):
                continue
            value = item.get(alias)
            if value is None and "." in alias:
                group, field = alias.split(".", 1)
                group_data = item.get(group)
                if isinstance(group_data, dict):
                    value = group_data.get(field)
            if isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value <= 100:
                series.append((i + 1, value))
        if len(series) >= 2:
            datasets = series
            break
    if not datasets:
        return None
    d = Drawing(475, 135)
    d.add(String(0, 122, f"{scope} {label} (%)", fontName="Helvetica-Bold",
                 fontSize=9, fillColor=GREEN))
    plot = LinePlot()
    plot.x, plot.y = 44, 25
    plot.width, plot.height = 414, 87
    plot.data = [datasets]
    plot.lines[0].strokeColor = GREEN
    plot.lines[0].strokeWidth = 1.7
    plot.yValueAxis.valueMin = 0
    plot.yValueAxis.valueMax = 100
    plot.yValueAxis.valueStep = 25
    plot.xValueAxis.valueMin = 1
    plot.xValueAxis.valueMax = max(2, len(metrics))
    plot.xValueAxis.valueStep = max(1, (max(2, len(metrics))-1)//4)
    plot.xValueAxis.labelTextFormat = lambda n: str(int(n))
    d.add(plot)
    d.add(String(188, 5, "Recorded sample index", fontSize=8, fillColor=MUTED))
    return d


def _detailed_pdf(session):
    styles = _p_styles()
    stream = io.BytesIO()
    hardware = session.get("hardware_verified") is True and session.get("mode") != "software"
    scope = "Hardware evidence" if hardware else "Software / incomplete hardware evidence; not a certificate"
    doc = SimpleDocTemplate(stream, pagesize=A4, rightMargin=18*mm,
        leftMargin=18*mm, topMargin=22*mm, bottomMargin=22*mm,
        title="Nexa QA Manager - Detailed Technical Test Report")
    c = session.get("controller") or {}
    approval = session.get("approval") or {}
    story = [
        _paragraph("Technical Test Report", styles["NexaTitle"]),
        _paragraph(_reference(session), styles["NexaCenter"]),
    ]
    if not hardware:
        story.append(_paragraph(
            "SOFTWARE / UNVERIFIED HARDWARE EVIDENCE — not for customer delivery",
            styles["NexaAlert"]))
    story.extend([
        _table([
            ["Controller", f'{c.get("model") or "Model not recorded"} / {c.get("serial") or "Serial not recorded"}'],
            ["Device number / revision", f'{_fmt(c.get("device_number"))} / {_fmt(c.get("revision"))}'],
            ["Firmware / application", f'{_fmt(c.get("firmware"))} / {_fmt(c.get("version"))}'],
            ["MAC / IMEI", f'{_fmt(c.get("mac"))} / {_fmt(c.get("imei"))}'],
            ["Test mode / profile", f'{_fmt(session.get("mode"))} / {_fmt(session.get("profile"))}'],
            ["Started", session.get("created_at")],
            ["Finished", session.get("finished_at")],
            ["Elapsed / planned duration", f'{_fmt(_duration(session))} / {session["duration_seconds"]} seconds' if session.get("duration_seconds") is not None else _duration(session)],
            ["Execution engineer", session.get("created_by")],
            ["Run state", session.get("state")],
            ["Independent hardware evidence", hardware],
            ["Cleanup verified", session.get("cleanup_verified") is True],
            ["Approval", approval.get("status")],
            ["Engineer / approval time", f'{_fmt(approval.get("engineer"))} / {_fmt(approval.get("at"))}'],
            ["Remarks", approval.get("remarks")],
        ], styles, [50, 124]),
        _paragraph("Test results", styles["NexaHeading"]),
    ])
    results = session.get("results") or []
    if results:
        summary = [["Module", "Class", "Status", "Finding"]]
        for item in results:
            summary.append([item.get("label") or item.get("module"), item.get("classification"), item.get("status"),
                            item.get("detail")])
        story.append(_table(summary, styles, [36, 31, 28, 79], header=True))
        story.append(_paragraph("Independent evidence and measurements", styles["NexaHeading"]))
        for item in results:
            story.append(_paragraph(item.get("label") or item.get("module"), styles["NexaHeading"]))
            evidence = item.get("evidence")
            if evidence:
                # Flowing paragraphs can split between pages; avoid an unbreakable
                # table cell containing a large protocol dump.
                if isinstance(evidence, list):
                    story.extend(_paragraph(entry, styles["NexaBody"]) for entry in evidence)
                elif isinstance(evidence, dict):
                    for key, value in evidence.items():
                        if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
                            if any("expected" in row and "actual" in row for row in value):
                                rows = [["Meter / point", "Expected", "Actual", "Matched"]]
                                for sample in value:
                                    if "actual" in sample:
                                        rows.append([
                                            f'{_fmt(sample.get("serial") or sample.get("unit"))} / {_fmt(sample.get("point"))}',
                                            sample.get("expected"), sample.get("actual"), sample.get("matched"),
                                        ])
                                if len(rows) > 1:
                                    story.append(_table(rows, styles, [72,34,34,34], header=True))
                                for sample in value:
                                    if "error" in sample:
                                        story.append(_paragraph(f'Error: {_fmt(sample)}', styles["NexaSmall"]))
                            else:
                                story.extend(_paragraph(v, styles["NexaBody"]) for v in value)
                        else:
                            story.append(_paragraph(f"{key}: {_fmt(value)}", styles["NexaBody"]))
                else:
                    story.append(_paragraph(evidence, styles["NexaBody"]))
            else:
                story.append(_paragraph("No evidence recorded.", styles["NexaBody"]))
    else:
        story.append(_paragraph("No test results recorded.", styles["NexaAlert"]))
    story.append(_paragraph("Performance monitoring", styles["NexaHeading"]))
    metrics = session.get("metrics") or []
    if session.get("metrics_summary"):
        story.append(_paragraph(f'Measurement summary: {_fmt(session["metrics_summary"])}', styles["NexaBody"]))
    if isinstance(metrics, list) and metrics:
        for label, keys, metric_scope in [
            ("CPU", ("controller_cpu", "controller_cpu_percent", "controller.cpu", "controller.cpu_percent"), "Controller"),
            ("RAM", ("controller_ram", "controller_ram_percent", "controller.ram", "controller.ram_percent"), "Controller"),
            ("CPU", ("host_cpu", "host_cpu_percent", "host.cpu", "host.cpu_percent"), "QA host"),
            ("RAM", ("host_ram", "host_ram_percent", "host.ram", "host.ram_percent"), "QA host"),
        ]:
            chart = _metric_chart(metrics, label, keys, metric_scope)
            if chart is not None:
                story.append(chart)
        story.append(_paragraph(f"Recorded {len(metrics)} metric samples. Raw values are in the JSON/Excel exports.", styles["NexaBody"]))
        story.append(_paragraph(f"Latest sample: {_fmt(metrics[-1])}", styles["NexaSmall"]))
    else:
        story.append(_paragraph("No performance samples recorded.", styles["NexaBody"]))
    if session.get("approval_history"):
        story.append(_paragraph("Approval history", styles["NexaHeading"]))
        for entry in session["approval_history"]:
            story.append(_paragraph(entry, styles["NexaSmall"]))
    story.append(_paragraph("Operator and execution log", styles["NexaHeading"]))
    for item in session.get("logs") or []:
        if isinstance(item, dict):
            story.append(_paragraph(f'{_fmt(item.get("at"))} · {_fmt(item.get("message"))}', styles["NexaSmall"]))
        else:
            story.append(_paragraph(item, styles["NexaSmall"]))
    if not session.get("logs"):
        story.append(_paragraph("No events recorded.", styles["NexaBody"]))
    doc.build(story, onFirstPage=lambda can, d:_page(can,d,scope),
        onLaterPages=lambda can,d:_page(can,d,scope))
    return stream.getvalue()


def _certificate_pdf(session):
    _certificate_guard(session)
    styles = _p_styles()
    stream = io.BytesIO()
    c = session["controller"]
    approval = session["approval"]
    # A compressed grouped checklist ensures a one-page certificate even when
    # the technical report has numerous checks. All specific results remain there.
    doc = SimpleDocTemplate(stream, pagesize=A4, rightMargin=18*mm,
        leftMargin=18*mm, topMargin=24*mm, bottomMargin=22*mm,
        title="Nexa NX400 Factory Quality & Test Certificate")
    all_results = session["results"]
    grouped = {}
    groups = {
        "modbus rtu": "Modbus RTU", "modbus tcp": "Modbus TCP",
        "bacnet": "BACnet/IP", "mqtt": "Publishing and buffering",
        "buffering": "Publishing and buffering", "database": "Data storage",
        "rest api": "API and web interface", "web": "API and web interface",
        "cpu": "Performance and resources", "ram": "Performance and resources",
        "storage": "Performance and resources", "network": "Network interfaces",
        "sim": "Network interfaces", "cellular": "Network interfaces",
        "wi-fi": "Network interfaces", "wifi": "Network interfaces",
        "licens": "License verification", "service": "Service and recovery",
        "reboot": "Service and recovery", "usb": "Physical hardware",
        "real hardware": "Physical hardware", "cleanup": "Configuration and data cleanup",
        "m-bus": "M-Bus", "mbus": "M-Bus", "m bus": "M-Bus",
    }
    for item in all_results:
        module = str(item.get("module", "Other"))
        low = (str(item.get("label") or module)).lower().replace("_", " ")
        group = next((name for key, name in groups.items() if key in low), "Other configured checks")
        status = str(item.get("status", "")).lower().replace("_", " ")
        if status == "skipped" and str(item.get("classification", "")).lower() == "disabled":
            status = "disabled"
        elif status == "skipped" and str(item.get("classification", "")).lower() == "deferred":
            status = "deferred"
        grouped.setdefault(group, []).append(status)
    rows = [["Check group", "Verified outcome"]]
    for group, statuses in grouped.items():
        counts = []
        for status in ("passed", "failed", "blocked", "skipped", "disabled", "deferred", "not applicable", "cancelled", "pending", "running"):
            n = statuses.count(status)
            if n:
                counts.append(f"{n} {status}")
        unknown = len(statuses) - sum(statuses.count(s) for s in
            ("passed", "failed", "blocked", "skipped", "disabled", "deferred", "not applicable", "cancelled", "pending", "running"))
        if unknown:
            counts.append(f"{unknown} not recorded")
        rows.append([group, "; ".join(counts)])
    stamp = Table(
        [[_paragraph("TESTED & APPROVED", styles["NexaStamp"])],
         [_paragraph("NEXA QUALITY CONTROL", styles["NexaCenter"])]],
        colWidths=[122*mm], hAlign="CENTER")
    stamp.setStyle(TableStyle([
        ("BOX", (0,0), (-1,-1), 2, GREEN),
        ("BACKGROUND", (0,0), (-1,-1), LIGHT),
        ("TOPPADDING", (0,0), (-1,-1), 6),
    ]))
    story = [
        Spacer(1, 5*mm),
        _paragraph("Factory Quality & Test Certificate", styles["NexaTitle"]),
        _paragraph("Nexa NX400 • Factory acceptance record", styles["NexaCenter"]),
        Spacer(1, 4*mm),
        _table([
            ["Certificate number", _reference(session)],
            ["Device model", c.get("model") or "NX400"],
            ["Device serial", c["serial"]],
            ["Software version", c.get("version") or c.get("firmware")],
            ["Test date", session.get("finished_at")],
        ], styles, [55,119]),
        _paragraph("Completed quality checks", styles["NexaHeading"]),
        _table(rows, styles, [91,83], header=True),
        Spacer(1, 6*mm),
        KeepTogether([
            stamp, Spacer(1, 3*mm),
            _paragraph(f'Authorized QA engineer: {approval["engineer"]}', styles["NexaCenter"]),
            _paragraph(f'Approved: {approval["at"]}', styles["NexaCenter"]),
            _paragraph(f'Verification reference: {_reference(session)}', styles["NexaCenter"]),
            _paragraph("Electronic internal QA approval. Not a cryptographic signature or independent regulatory certification.", styles["NexaCenter"]),
        ])
    ]
    doc.build(story, onFirstPage=lambda can,d:_page(can,d,"Internal factory quality approval"),
        onLaterPages=lambda can,d:_page(can,d,"Internal factory quality approval"))
    if doc.page != 1:
        raise ReportUnavailable("Certificate data exceeds the single-page layout; review unusually long field values")
    return stream.getvalue()


def _safe_cell(value):
    value = _fmt(value)
    # Formula injection protection, including leading whitespace/newline.
    if value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value[:32760]


def _excel(session):
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    c = session.get("controller") or {}
    a = session.get("approval") or {}
    summary.append(["Field", "Value"])
    for k, v in {
        "Reference": _reference(session), "Session": session.get("id"), "Mode": session.get("mode"),
        "State": session.get("state"), "Profile": session.get("profile"),
        "Serial": c.get("serial"), "Model": c.get("model"), "Version": c.get("version"),
        "Firmware": c.get("firmware"), "Started": session.get("created_at"), "Finished": session.get("finished_at"),
        "Hardware verified": session.get("hardware_verified") is True,
        "Cleanup verified": session.get("cleanup_verified") is True,
        "Approval": a.get("status"), "Engineer": a.get("engineer"), "Approval time": a.get("at"),
        "Remarks": a.get("remarks"),
    }.items():
        summary.append([k, _safe_cell(v)])
    rows = workbook.create_sheet("Test Results")
    columns = ("module", "classification", "status", "detail", "evidence")
    rows.append(list(columns))
    for item in session.get("results") or []:
        rows.append([_safe_cell(item.get(col)) for col in columns])
    logs = workbook.create_sheet("Log")
    logs.append(["Timestamp", "Message"])
    for item in session.get("logs") or []:
        logs.append([_safe_cell(item.get("at")), _safe_cell(item.get("message"))]
                    if isinstance(item,dict) else ["", _safe_cell(item)])
    metrics = workbook.create_sheet("Metrics")
    samples = session.get("metrics") or []
    keys = sorted({str(k) for row in samples if isinstance(row,dict) for k in row})
    if keys:
        metrics.append(keys)
        for item in samples:
            if isinstance(item, dict):
                metrics.append([item.get(k) if isinstance(item.get(k),(float,int)) else _safe_cell(item.get(k)) for k in keys])
    else:
        metrics.append(["No metrics recorded"])
    for sheet in workbook.worksheets:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="12503D")
        for col in sheet.columns:
            letter = get_column_letter(col[0].column)
            sheet.column_dimensions[letter].width = min(65,max(16, max(len(str(cell.value or "")) for cell in col)+3))
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top",wrap_text=True)
    stream = io.BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def generate_report(session: dict, kind: str, output_dir: Path) -> Path:
    """Create a deterministic immutable file; never overwrite earlier run snapshots."""
    kind = {
        "pdf": "detailed", "report": "detailed", "technical": "detailed",
        "xlsx": "excel", "quality": "certificate"
    }.get(kind.lower(), kind.lower())
    if kind not in {"detailed", "certificate", "json", "excel"}:
        raise ReportUnavailable("Unsupported report kind")
    if str(session.get("state", "")).lower() not in TERMINAL:
        raise ReportUnavailable("Finish or cancel the test before generating a retained report")
    data = _clean(session)
    canonical = json.dumps(data,sort_keys=True,ensure_ascii=False,default=str).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()[:16]
    slug = re.sub(r"[^A-Za-z0-9_-]","-",str(session.get("id") or "unassigned"))[:64]
    ext = {"detailed": "pdf", "certificate": "pdf", "excel": "xlsx", "json": "json"}[kind]
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True,exist_ok=True)
    path = output_dir / f"Nexa-QA-{slug}-{kind}-{digest}.{ext}"
    if kind == "certificate":
        _certificate_guard(data)
    if path.exists():
        return path
    if kind == "detailed":
        raw = _detailed_pdf(data)
    elif kind == "certificate":
        raw = _certificate_pdf(data)
    elif kind == "excel":
        raw = _excel(data)
    else:
        raw = json.dumps(data,indent=2,ensure_ascii=False,default=str).encode("utf-8")
    # Write to a local temporary file, then atomically publish a hard link.
    # This prevents another request seeing an incomplete destination and
    # preserves the first committed report, even when requests race.
    temporary = None
    try:
        with NamedTemporaryFile(dir=output_dir, prefix=".report-", delete=False) as file:
            temporary = Path(file.name)
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
        except OSError:
            # Some managed filesystems prohibit hardlinks. Fail closed rather
            # than overwriting a previously completed destination.
            raise ReportUnavailable("Report storage needs a local filesystem supporting atomic hard links") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path
