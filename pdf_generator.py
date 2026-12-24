"""
Cityscope Accounts — Automated PDF Payslip & Commission Statement Generator
Uses fpdf2 to produce branded, executive-ready PDF statements.
"""

from datetime import datetime
from pathlib import Path
from fpdf import FPDF

LOGO_PATH = Path(__file__).resolve().parent / 'static' / 'images' / 'logo.png'


def _fmt_rs(amount: float) -> str:
    """ASCII-safe Indian Rupee formatting for PDF Helvetica font."""
    try:
        val = float(amount or 0)
    except (TypeError, ValueError):
        val = 0.0
    negative = val < 0
    val = abs(val)
    integer_part = int(round(val))
    s = str(integer_part)
    if len(s) <= 3:
        formatted = s
    else:
        last3 = s[-3:]
        rest = s[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        formatted = ','.join(groups) + ',' + last3
    prefix = "-Rs. " if negative else "Rs. "
    return f"{prefix}{formatted}"


def _safe_text(text: str, max_len: int = 60) -> str:
    if not text:
        return "-"
    cleaned = str(text).encode('latin-1', 'replace').decode('latin-1')
    return cleaned[:max_len]


class StatementPDF(FPDF):
    def header(self):
        self.set_fill_color(255, 255, 255)
        self.rect(0, 0, 210, 26, 'F')
        if LOGO_PATH.is_file():
            self.image(str(LOGO_PATH), x=14, y=7, h=11)
        else:
            self.set_text_color(15, 23, 42)
            self.set_font('Helvetica', 'B', 15)
            self.set_xy(14, 8)
            self.cell(60, 8, 'CITYSCOPE')

        self.set_text_color(15, 23, 42)
        self.set_font('Helvetica', 'B', 11)
        self.set_xy(110, 7)
        self.cell(86, 6, 'Commission Statement & Payout Summary', align='R', ln=True)
        self.set_text_color(100, 116, 139)
        self.set_font('Helvetica', '', 8.5)
        self.set_x(110)
        self.cell(86, 5, 'Official Accounts Record', align='R', ln=True)

        # Crisp navy + gold divider line
        self.set_fill_color(15, 23, 42)
        self.rect(0, 25, 210, 1.2, 'F')
        self.set_fill_color(212, 175, 55)
        self.rect(0, 26.2, 210, 0.8, 'F')
        self.ln(10)

    def footer(self):
        self.set_y(-14)
        self.set_font('Helvetica', 'I', 8)
        self.set_text_color(100, 116, 139)
        self.cell(0, 8, f'Generated on {datetime.now().strftime("%d %b %Y, %I:%M %p")} | Page {self.page_no()}', align='C')


def generate_employee_statement_pdf(
    employee: dict,
    transactions: list,
    advances: list,
    period_label: str = "All Time",
) -> bytes:
    """Build a complete PDF commission statement for an employee and return bytes."""
    pdf = StatementPDF()
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()

    # Employee Metadata Box
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(226, 232, 240)
    pdf.rect(14, 33, 182, 23, 'DF')

    pdf.set_xy(18, 36)
    pdf.set_text_color(15, 23, 42)
    pdf.set_font('Helvetica', 'B', 12)
    pdf.cell(95, 6, _safe_text(employee.get('name', 'Employee'), 40))
    pdf.set_font('Helvetica', 'B', 10)
    pdf.cell(80, 6, f"Period: {_safe_text(period_label, 30)}", align='R', ln=True)

    pdf.set_x(18)
    pdf.set_font('Helvetica', '', 9)
    pdf.set_text_color(71, 85, 105)
    pdf.cell(95, 5.5, f"Email: {_safe_text(employee.get('email', '-'), 45)}")
    pdf.cell(80, 5.5, f"Total Deals: {len(transactions)}", align='R', ln=True)

    pdf.set_x(18)
    pdf.cell(95, 5.5, f"Base Monthly Salary: {_fmt_rs(employee.get('salary', 0))}", ln=True)

    pdf.ln(8)

    # Summary Metrics
    total_net_comm = sum(float(t.get('net_commission') or 0) for t in transactions)
    total_emp_comm = sum(float(t.get('employee_commission') or 0) for t in transactions)
    paid_comm = sum(float(t.get('employee_commission') or 0) for t in transactions if t.get('emp_payout_status') == 'PAID')
    unpaid_comm = sum(float(t.get('employee_commission') or 0) for t in transactions if t.get('emp_payout_status') != 'PAID')
    active_advances = sum(float(a.get('amount') or 0) for a in advances if a.get('status') == 'ACTIVE')
    net_payable = unpaid_comm - active_advances

    pdf.set_font('Helvetica', 'B', 10)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 7, 'FINANCIAL SUMMARY', ln=True)

    summary_items = [
        ('Net Brokerage Generated', _fmt_rs(total_net_comm)),
        ('Gross Employee Commission', _fmt_rs(total_emp_comm)),
        ('Commission Already Paid', _fmt_rs(paid_comm)),
        ('Unpaid Commission Due', _fmt_rs(unpaid_comm)),
        ('Active Unsettled Advances', _fmt_rs(active_advances)),
        ('Net Payable (Due - Advances)', _fmt_rs(net_payable)),
    ]
    for label, val in summary_items:
        is_final = label.startswith('Net Payable')
        pdf.set_fill_color(241, 245, 249) if is_final else pdf.set_fill_color(255, 255, 255)
        pdf.set_font('Helvetica', 'B' if is_final else '', 9.5)
        pdf.cell(120, 7, f"  {label}", border=1, fill=is_final)
        pdf.cell(62, 7, f"{val}  ", border=1, align='R', fill=is_final, ln=True)

    pdf.ln(8)

    # Transactions Table
    pdf.set_font('Helvetica', 'B', 10)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 7, 'DEAL & COMMISSION BREAKDOWN', ln=True)

    pdf.set_fill_color(15, 23, 42)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font('Helvetica', 'B', 8.5)
    headers = [('Property ID', 28), ('Property Name', 56), ('Net Comm.', 30), ('Emp. Share', 30), ('Deal', 19), ('Payout', 19)]
    for h_text, w in headers:
        pdf.cell(w, 7, h_text, border=1, align='C', fill=True)
    pdf.ln()

    pdf.set_font('Helvetica', '', 8.5)
    pdf.set_text_color(30, 41, 59)
    if not transactions:
        pdf.cell(182, 8, 'No transactions recorded for this period.', border=1, align='C', ln=True)
    else:
        for t in transactions:
            pdf.cell(28, 6.5, _safe_text(t.get('property_id', '-'), 14), border=1)
            pdf.cell(56, 6.5, _safe_text(t.get('property_name', '-'), 28), border=1)
            pdf.cell(30, 6.5, _fmt_rs(t.get('net_commission', 0)), border=1, align='R')
            pdf.cell(30, 6.5, _fmt_rs(t.get('employee_commission', 0)), border=1, align='R')
            pdf.cell(19, 6.5, _safe_text(t.get('payment_status', '-'), 10), border=1, align='C')
            pdf.cell(19, 6.5, _safe_text(t.get('emp_payout_status', 'UNPAID'), 10), border=1, align='C', ln=True)

    # Active Advances Table (if any)
    active_list = [a for a in advances if a.get('status') == 'ACTIVE']
    if active_list:
        pdf.ln(8)
        pdf.set_font('Helvetica', 'B', 10)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(0, 7, 'ACTIVE ADVANCES', ln=True)
        pdf.set_fill_color(241, 245, 249)
        pdf.set_font('Helvetica', 'B', 8.5)
        pdf.cell(32, 6.5, 'Date', border=1, fill=True)
        pdf.cell(32, 6.5, 'Type', border=1, fill=True)
        pdf.cell(82, 6.5, 'Reason', border=1, fill=True)
        pdf.cell(36, 6.5, 'Amount', border=1, align='R', fill=True, ln=True)
        pdf.set_font('Helvetica', '', 8.5)
        for a in active_list:
            pdf.cell(32, 6.5, _safe_text(str(a.get('advance_date', '-')), 14), border=1)
            pdf.cell(32, 6.5, _safe_text(a.get('advance_type', '-'), 14), border=1)
            pdf.cell(82, 6.5, _safe_text(a.get('reason') or '-', 42), border=1)
            pdf.cell(36, 6.5, _fmt_rs(a.get('amount', 0)), border=1, align='R', ln=True)

    return bytes(pdf.output())
