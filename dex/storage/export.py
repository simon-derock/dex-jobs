"""
XLSX export — weekly job archive generation.
"""

import io
from datetime import datetime
from dex.utils.logger import get_logger, Timer

log = get_logger("pipeline")


async def generate_xlsx() -> str:
    """Generate XLSX of all jobs and upload to Supabase Storage."""
    from openpyxl import Workbook
    from dex.storage.supabase_client import get_client, upload_file

    client = get_client()
    resp = client.table("jobs").select("*").order("score", desc=True).execute()
    jobs = resp.data or []

    wb = Workbook()
    ws = wb.active
    ws.title = "Jobs"

    # Header
    headers = ["ID", "Title", "Company", "Location", "Salary", "Score",
               "Status", "Source", "URL", "Why Fit", "Scraped At"]
    ws.append(headers)

    for job in jobs:
        ws.append([
            job.get("id", ""),
            job.get("title", ""),
            job.get("company", ""),
            job.get("location", ""),
            job.get("salary", ""),
            job.get("score", 0),
            job.get("status", ""),
            job.get("source", ""),
            job.get("url", ""),
            job.get("why_fit", ""),
            job.get("scraped_at", ""),
        ])

    # Style header
    from openpyxl.styles import Font
    for cell in ws[1]:
        cell.font = Font(bold=True)

    # Auto-width columns
    for col in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 50)

    # Save to buffer
    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()

    filename = f"DEX_Archive_{datetime.utcnow().strftime('%Y%m%d')}.xlsx"
    path = await upload_file("exports", filename, data,
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    log.info("xlsx_exported", jobs=len(jobs), size_kb=len(data) // 1024)
    return path
