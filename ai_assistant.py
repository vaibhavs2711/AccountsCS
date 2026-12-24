"""
Cityscope Accounts — AI Assistant ("Ask Cityscope") & Anomaly Audit Engine
Supports optional Gemini/OpenAI NL-to-SQL with a built-in zero-config fallback engine.
"""

import json
import re
import difflib
import urllib.request
import urllib.error
from datetime import datetime, date
import config
import models
from commission import format_inr, get_quarter, get_fy_year, MONTH_NAMES


# ---------------------------------------------------------------------------
# Safe Read-Only SQL Guardrails
# ---------------------------------------------------------------------------

FORBIDDEN_SQL_KEYWORDS = re.compile(
    r'\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|REPLACE|GRANT|REVOKE|EXEC|CALL|INTO\s+OUTFILE|LOAD_FILE|SLEEP|BENCHMARK)\b',
    re.IGNORECASE,
)
ALLOWED_TABLES = {'users', 'transactions', 'advances', 'leave_requests', 'commission_payouts', 'commission_payments', 'audit_logs'}

SCHEMA_SUMMARY = """
Tables in MySQL database `cityscope_accounts`:
- users(id, name, email, role ENUM('ADMIN','EMPLOYEE'), team_type ENUM('CORE_TEAM','NORMAL_TEAM','RENT_TEAM','ADMIN_STAFF'), salary, target_multiplier, commission_rate, is_active, created_at)
- transactions(id, property_id, property_name, basic_price, cityscope_commission, buyer_commission_amount, buyer_commission_received, seller_commission_amount, seller_commission_received, net_commission, employee_commission, payment_status ENUM('PENDING','PARTIAL','DONE'), emp_payout_status ENUM('UNPAID','PAID'), transaction_date, month, year, quarter, employee_id)
- advances(id, employee_id, advance_type ENUM('SALARY','COMMISSION'), amount, advance_date, reason, status ENUM('ACTIVE','SETTLED'), created_at)
- leave_requests(id, employee_id, date_of_leave, applied_on, reason, status ENUM('PENDING','APPROVED','REJECTED'), blocked)
- commission_payouts(id, transaction_id, employee_id, amount, paid_date, notes, created_at)
- audit_logs(id, actor_id, actor_name, action, entity_type, entity_id, summary, details, created_at)
"""


def _is_safe_readonly_sql(sql: str) -> bool:
    if not sql:
        return False
    cleaned = sql.strip().rstrip(';').strip()
    if ';' in cleaned:
        return False
    if not re.match(r'^SELECT\b', cleaned, re.IGNORECASE):
        return False
    if FORBIDDEN_SQL_KEYWORDS.search(cleaned):
        return False
    return True


def _serialize_row(row: dict) -> dict:
    out = {}
    for k, v in row.items():
        if isinstance(v, (datetime, date)):
            out[k] = v.strftime('%Y-%m-%d %H:%M') if isinstance(v, datetime) else v.strftime('%Y-%m-%d')
        elif isinstance(v, float):
            out[k] = round(v, 2)
        else:
            out[k] = v
    return out


def _execute_readonly_sql(sql: str) -> list:
    if not _is_safe_readonly_sql(sql):
        raise ValueError("Unsafe SQL rejected by guardrail.")
    cleaned = sql.strip().rstrip(';').strip()
    if not re.search(r'\bLIMIT\s+\d+', cleaned, re.IGNORECASE):
        cleaned += " LIMIT 25"
    db = models.get_db()
    try:
        with db.cursor() as cur:
            cur.execute(cleaned)
            rows = cur.fetchall() or []
            return [_serialize_row(r) for r in rows]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Optional LLM NL-to-SQL (Gemini / OpenAI)
# ---------------------------------------------------------------------------

def _call_llm_nl_to_sql(question: str) -> dict | None:
    """If GEMINI_API_KEY or OPENAI_API_KEY is configured, ask the LLM for a SELECT query + summary."""
    prompt = (
        "You are 'Ask Cityscope', a concise financial & HR analytics assistant for a real-estate brokerage.\n"
        f"{SCHEMA_SUMMARY}\n"
        "Generate a single safe MySQL SELECT query (read-only, LIMIT 20) to answer the user's question. "
        "Do NOT include sensitive columns like `password`. "
        "Respond strictly in JSON with keys: {\"sql\": \"SELECT ...\", \"explanation\": \"one-sentence explanation\"}.\n"
        f"Question: {question}"
    )

    raw_text = None
    if config.GEMINI_API_KEY:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={config.GEMINI_API_KEY}"
            body = json.dumps({
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
            }).encode('utf-8')
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                raw_text = data['candidates'][0]['content']['parts'][0]['text']
        except Exception as e:
            print(f"[AskCityscope] Gemini fallback: {e}")

    elif config.OPENAI_API_KEY:
        try:
            url = "https://api.openai.com/v1/chat/completions"
            body = json.dumps({
                "model": "gpt-4o-mini",
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": prompt}],
            }).encode('utf-8')
            req = urllib.request.Request(
                url, data=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                raw_text = data['choices'][0]['message']['content']
        except Exception as e:
            print(f"[AskCityscope] OpenAI fallback: {e}")

    if not raw_text:
        return None

    try:
        parsed = json.loads(raw_text)
        sql = parsed.get("sql", "")
        if not _is_safe_readonly_sql(sql):
            return None
        rows = _execute_readonly_sql(sql)
        cols = list(rows[0].keys()) if rows else []
        return {
            "answer": parsed.get("explanation") or f"Found {len(rows)} matching record(s).",
            "sql": sql,
            "rows": rows,
            "columns": cols,
            "kpis": [],
            "mode": "llm",
        }
    except Exception as e:
        print(f"[AskCityscope] LLM SQL execution failed, using built-in engine: {e}")
        return None


# ---------------------------------------------------------------------------
# Built-in Zero-Config NL Intent Engine
# ---------------------------------------------------------------------------

def _extract_period_filter(q: str, now: datetime):
    """Detect optional month/quarter filter from natural-language question.
    Returns (sql_where_clause, params_tuple, human_label).
    """
    cur_m, cur_y = now.month, now.year
    if 'this month' in q:
        return "t.month = %s AND t.year = %s", (cur_m, cur_y), f"{MONTH_NAMES[cur_m]} {cur_y}"
    if 'last month' in q:
        lm = 12 if cur_m == 1 else cur_m - 1
        ly = cur_y - 1 if cur_m == 1 else cur_y
        return "t.month = %s AND t.year = %s", (lm, ly), f"{MONTH_NAMES[lm]} {ly}"

    for m_idx in range(1, 13):
        m_full = MONTH_NAMES[m_idx].lower()
        m_short = m_full[:3]
        if re.search(rf'\b({m_full}|{m_short})\b', q):
            return "t.month = %s AND t.year = %s", (m_idx, cur_y), f"{MONTH_NAMES[m_idx]} {cur_y}"

    if 'this quarter' in q:
        cq = get_quarter(cur_m)
        return "t.quarter = %s AND t.year = %s", (cq, cur_y), f"Q{cq} {cur_y}"
    for qi in (1, 2, 3, 4):
        if re.search(rf'\bq{qi}\b', q):
            return "t.quarter = %s AND t.year = %s", (qi, cur_y), f"Q{qi} {cur_y}"

    return "", (), "All Time"


def _fmt_money_cols(rows: list, money_cols: set) -> list:
    out = []
    for r in rows:
        item = {}
        for k, v in r.items():
            item[k] = format_inr(v) if k in money_cols else v
        out.append(item)
    return out


DOMAIN_VOCAB = [
    'leave', 'leaves', 'absent', 'holiday', 'today', 'pending', 'approved', 'rejected',
    'advance', 'advances', 'loan', 'unsettled', 'settled', 'salary', 'commission', 'commissions',
    'unpaid', 'paid', 'payout', 'payouts', 'brokerage', 'revenue', 'business', 'deals', 'deal',
    'transaction', 'transactions', 'property', 'properties', 'buyer', 'seller', 'broker', 'gst',
    'employee', 'employees', 'staff', 'team', 'core', 'normal', 'rent', 'target', 'quota',
    'achievement', 'leaderboard', 'ranking', 'performer', 'performers', 'top', 'best', 'highest',
    'most', 'least', 'lowest', 'bottom', 'worst', 'minimum', 'zero', 'monthly', 'quarter',
    'recent', 'latest', 'newest', 'audit', 'activity', 'history', 'logs', 'anomaly', 'anomalies',
    'january', 'february', 'march', 'april', 'june', 'july', 'august', 'many', 'how',
    'september', 'october', 'november', 'december', 'month', 'this', 'last', 'calculate', 'formula',
]


def _normalize_question(raw_q: str, employee_names: list = None) -> str:
    """Fix common typos and grammar variations using difflib fuzzy matching."""
    q = (raw_q or "").strip().lower()
    vocab = list(DOMAIN_VOCAB)
    if employee_names:
        for nm in employee_names:
            first = nm.strip().lower().split()[0]
            if len(first) >= 4 and first not in ('test', 'admin', 'user', 'demo'):
                vocab.append(first)
    vocab_set = set(vocab)

    def _fix_tok(match):
        tok = match.group(0)
        if tok in vocab_set or len(tok) < 4 or tok.startswith('csid-'):
            return tok
        cutoff = 0.70 if len(tok) >= 5 else 0.78
        hit = difflib.get_close_matches(tok, vocab, n=1, cutoff=cutoff)
        return hit[0] if hit else tok

    return re.sub(r'[a-z0-9\-]+', _fix_tok, q)


def _builtin_nl_engine(question: str) -> dict:
    db = models.get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT id, name, team_type, salary, target_multiplier, commission_rate FROM users WHERE role = 'EMPLOYEE'")
            employees = cur.fetchall() or []
            q = _normalize_question(question, [e['name'] for e in employees])
            now = datetime.now()
            cur_month, cur_year = now.month, now.year
            cur_quarter = get_quarter(cur_month)
            period_sql, period_params, period_label = _extract_period_filter(q, now)

            # 0. Specific Property ID lookup (CSID-...)
            csid_match = re.search(r'\b(csid-[a-z0-9\-]+)\b', q, re.IGNORECASE)
            if csid_match:
                pid = csid_match.group(1).upper()
                cur.execute(
                    """SELECT t.property_id AS Property_ID, t.property_name AS Property,
                              u.name AS Employee, t.net_commission AS Net_Brokerage,
                              t.employee_commission AS Employee_Share,
                              t.payment_status AS Deal_Status, t.emp_payout_status AS Payout_Status,
                              DATE(t.transaction_date) AS Deal_Date
                       FROM transactions t
                       JOIN users u ON t.employee_id = u.id
                       WHERE UPPER(t.property_id) = %s""",
                    (pid,),
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                if rows:
                    r0 = rows[0]
                    return {
                        "answer": (
                            f"**{r0['Property_ID']} ({r0['Property']})** handled by **{r0['Employee']}**: "
                            f"Net brokerage **{format_inr(r0['Net_Brokerage'])}**, Employee share **{format_inr(r0['Employee_Share'])}**, "
                            f"Status **{r0['Deal_Status']}** (Payout: **{r0['Payout_Status']}**)."
                        ),
                        "kpis": [
                            {"label": "Net Brokerage", "value": format_inr(r0['Net_Brokerage'])},
                            {"label": "Employee Share", "value": format_inr(r0['Employee_Share'])},
                            {"label": "Deal Status", "value": r0['Deal_Status']},
                            {"label": "Payout Status", "value": r0['Payout_Status']},
                        ],
                        "rows": _fmt_money_cols(rows, {'Net_Brokerage', 'Employee_Share'}),
                        "columns": list(rows[0].keys()),
                        "mode": "builtin",
                    }
                return {"answer": f"No transaction found with Property ID **{pid}**.", "kpis": [], "rows": [], "columns": [], "mode": "builtin"}

            # 1. Check if question mentions a specific employee by name (avoid generic words like 'test')
            matched_emp = None
            for emp in employees:
                full_l = emp['name'].strip().lower()
                first_name = full_l.split()[0]
                if full_l in q or (len(first_name) >= 4 and first_name not in ('test', 'admin', 'user', 'demo') and re.search(rf'\b{re.escape(first_name)}\b', q)):
                    matched_emp = emp
                    break

            if matched_emp:
                eid = matched_emp['id']
                where_p = f" AND {period_sql}" if period_sql else ""
                cur.execute(
                    f"""SELECT COUNT(*) AS deals,
                              COALESCE(SUM(net_commission), 0) AS net_comm,
                              COALESCE(SUM(employee_commission), 0) AS emp_comm,
                              COALESCE(SUM(CASE WHEN emp_payout_status = 'PAID' THEN employee_commission ELSE 0 END), 0) AS paid_comm,
                              COALESCE(SUM(CASE WHEN emp_payout_status = 'UNPAID' THEN employee_commission ELSE 0 END), 0) AS unpaid_comm
                       FROM transactions t WHERE t.employee_id = %s{where_p}""",
                    (eid,) + period_params,
                )
                stats = cur.fetchone()
                cur.execute(
                    "SELECT COALESCE(SUM(amount), 0) AS active_adv FROM advances WHERE employee_id = %s AND status = 'ACTIVE'",
                    (eid,),
                )
                adv = cur.fetchone()['active_adv']
                cur.execute(
                    f"""SELECT t.property_id AS `Property ID`, t.property_name AS `Property`,
                              t.net_commission AS `Net Brokerage`, t.employee_commission AS `Emp. Share`,
                              t.payment_status AS `Deal Status`, t.emp_payout_status AS `Payout`
                       FROM transactions t WHERE t.employee_id = %s{where_p} ORDER BY t.transaction_date DESC LIMIT 10""",
                    (eid,) + period_params,
                )
                recent = [_serialize_row(r) for r in (cur.fetchall() or [])]
                net_payable = float(stats['unpaid_comm'] or 0) - float(adv or 0)
                return {
                    "answer": (
                        f"**{matched_emp['name']}** ({period_label}):\n"
                        f"• Closed **{stats['deals']}** deal(s) with **{format_inr(stats['net_comm'])}** net brokerage.\n"
                        f"• Total Commission Earned: **{format_inr(stats['emp_comm'])}** (Paid: {format_inr(stats['paid_comm'])}, Unpaid: {format_inr(stats['unpaid_comm'])}).\n"
                        f"• Active Advances: **{format_inr(adv)}** | Net Payable: **{format_inr(net_payable)}**."
                    ),
                    "kpis": [
                        {"label": "Deals Closed", "value": str(stats['deals'])},
                        {"label": "Net Brokerage", "value": format_inr(stats['net_comm'])},
                        {"label": "Unpaid Payout", "value": format_inr(stats['unpaid_comm'])},
                        {"label": "Net Payable", "value": format_inr(net_payable)},
                    ],
                    "rows": _fmt_money_cols(recent, {'Net Brokerage', 'Emp. Share'}),
                    "columns": list(recent[0].keys()) if recent else [],
                    "mode": "builtin",
                }

            # 1.5 Leaves (handle least/most/today/pending leaves BEFORE generic least/top business!)
            if any(w in q for w in ['leave', 'absent', 'off today', 'holiday']):
                if any(w in q for w in ['least', 'lowest', 'fewest', 'zero', 'no leave', 'minimum']):
                    cur.execute(
                        """SELECT u.name AS `Employee`,
                                  SUM(CASE WHEN l.status = 'APPROVED' THEN 1 ELSE 0 END) AS `Approved Leaves`,
                                  COUNT(l.id) AS `Total Requests`
                           FROM users u
                           LEFT JOIN leave_requests l ON l.employee_id = u.id
                           WHERE u.role = 'EMPLOYEE' AND u.is_active = 1
                           GROUP BY u.id, u.name
                           ORDER BY `Approved Leaves` ASC, `Total Requests` ASC, u.name ASC
                           LIMIT 15"""
                    )
                    rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                    zero_cnt = sum(1 for r in rows if r['Approved Leaves'] == 0)
                    top_emp = rows[0]['Employee'] if rows else '-'
                    return {
                        "answer": (
                            f"**{top_emp}** (along with **{zero_cnt}** active employee(s) total) has taken the least approved leaves (**0**)."
                            if zero_cnt > 0 else
                            f"**{top_emp}** has taken the least approved leaves (**{rows[0]['Approved Leaves']}**)."
                        ),
                        "kpis": [
                            {"label": "Least Leaves", "value": f"{rows[0]['Approved Leaves']} ({top_emp})" if rows else "-"},
                            {"label": "Zero-Leave Staff", "value": str(zero_cnt)},
                        ],
                        "rows": rows,
                        "columns": list(rows[0].keys()) if rows else [],
                        "mode": "builtin",
                    }
                if any(w in q for w in ['most', 'highest', 'max', 'top']):
                    cur.execute(
                        """SELECT u.name AS `Employee`,
                                  SUM(CASE WHEN l.status = 'APPROVED' THEN 1 ELSE 0 END) AS `Approved Leaves`,
                                  COUNT(l.id) AS `Total Requests`
                           FROM users u
                           LEFT JOIN leave_requests l ON l.employee_id = u.id
                           WHERE u.role = 'EMPLOYEE' AND u.is_active = 1
                           GROUP BY u.id, u.name
                           ORDER BY `Approved Leaves` DESC, `Total Requests` DESC
                           LIMIT 15"""
                    )
                    rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                    return {
                        "answer": f"**{rows[0]['Employee']}** has the most leaves (**{rows[0]['Approved Leaves']}** approved, **{rows[0]['Total Requests']}** total requests)." if rows else "No leave records found.",
                        "kpis": [{"label": "Highest Leaves", "value": str(rows[0]['Total Requests']) if rows else "0"}],
                        "rows": rows,
                        "columns": list(rows[0].keys()) if rows else [],
                        "mode": "builtin",
                    }
                if 'today' in q:
                    cur.execute(
                        """SELECT u.name AS `Employee`, l.date_of_leave AS `Leave Date`,
                                  l.status AS `Status`, COALESCE(l.reason, '-') AS `Reason`
                           FROM leave_requests l JOIN users u ON l.employee_id = u.id
                           WHERE l.date_of_leave = CURDATE()"""
                    )
                    rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                    return {
                        "answer": f"**{len(rows)}** employee(s) have a leave entry for today.",
                        "kpis": [{"label": "On Leave Today", "value": str(len(rows))}],
                        "rows": rows,
                        "columns": list(rows[0].keys()) if rows else [],
                        "mode": "builtin",
                    }

                cur.execute(
                    """SELECT u.name AS `Employee`, l.date_of_leave AS `Leave Date`,
                              l.status AS `Status`, COALESCE(l.reason, '-') AS `Reason`
                       FROM leave_requests l
                       JOIN users u ON l.employee_id = u.id
                       WHERE l.date_of_leave >= CURDATE() - INTERVAL 7 DAY
                       ORDER BY l.date_of_leave DESC
                       LIMIT 20"""
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                pending_cnt = sum(1 for r in rows if r['Status'] == 'PENDING')
                return {
                    "answer": f"Found **{len(rows)}** recent/upcoming leave request(s) (**{pending_cnt}** pending approval).",
                    "kpis": [
                        {"label": "Recent/Upcoming", "value": str(len(rows))},
                        {"label": "Pending Approval", "value": str(pending_cnt)},
                    ],
                    "rows": rows,
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 2. Least / Lowest / Bottom / Zero Business or Deals
            if any(w in q for w in ['least', 'lowest', 'bottom', 'worst', 'minimum', 'zero deal', 'no deal', 'underperform']) and not any(w in q for w in ['advance', 'unpaid', 'payout']):
                join_cond = f"t.employee_id = u.id" + (f" AND {period_sql}" if period_sql else "")
                cur.execute(
                    f"""SELECT u.name AS Employee,
                              COALESCE(u.team_type, '-') AS Team,
                              COUNT(t.id) AS Deals,
                              COALESCE(SUM(t.net_commission), 0) AS Net_Brokerage,
                              COALESCE(SUM(t.employee_commission), 0) AS Employee_Share
                       FROM users u
                       LEFT JOIN transactions t ON {join_cond}
                       WHERE u.role = 'EMPLOYEE' AND u.is_active = 1
                         AND (u.team_type IS NULL OR u.team_type != 'ADMIN_STAFF')
                       GROUP BY u.id, u.name, u.team_type
                       ORDER BY Net_Brokerage ASC, Deals ASC
                       LIMIT 10""",
                    period_params,
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                if rows:
                    low = rows[0]
                    zero_cnt = sum(1 for r in rows if r['Net_Brokerage'] == 0)
                    ans = (
                        f"For **{period_label}**, **{low['Employee']}** has the lowest business with "
                        f"**{low['Deals']}** deal(s) and **{format_inr(low['Net_Brokerage'])}** net brokerage."
                    )
                    if zero_cnt > 1:
                        ans += f" ({zero_cnt} active employees have ₹0 brokerage in this period.)"
                else:
                    ans = "No active sales employees found."
                return {
                    "answer": ans,
                    "kpis": [
                        {"label": "Period", "value": period_label},
                        {"label": "Lowest Performer", "value": rows[0]['Employee'] if rows else '-'},
                        {"label": "Net Brokerage", "value": format_inr(rows[0]['Net_Brokerage']) if rows else '₹0'},
                    ],
                    "rows": _fmt_money_cols(rows, {'Net_Brokerage', 'Employee_Share'}),
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 3. Top / Highest / Best Performers
            if any(w in q for w in ['top', 'best', 'leaderboard', 'highest', 'most business', 'most deal', 'performer', 'ranking']) and not any(w in q for w in ['advance', 'unpaid', 'payout']):
                join_cond = f"t.employee_id = u.id" + (f" AND {period_sql}" if period_sql else "")
                cur.execute(
                    f"""SELECT u.name AS Employee,
                              COALESCE(u.team_type, '-') AS Team,
                              COUNT(t.id) AS Deals,
                              COALESCE(SUM(t.net_commission), 0) AS Net_Brokerage,
                              COALESCE(SUM(t.employee_commission), 0) AS Employee_Share
                       FROM users u
                       LEFT JOIN transactions t ON {join_cond}
                       WHERE u.role = 'EMPLOYEE' AND u.is_active = 1
                         AND (u.team_type IS NULL OR u.team_type != 'ADMIN_STAFF')
                       GROUP BY u.id, u.name, u.team_type
                       ORDER BY Net_Brokerage DESC, Deals DESC
                       LIMIT 10""",
                    period_params,
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                leader = f" Top performer: **{rows[0]['Employee']}** ({format_inr(rows[0]['Net_Brokerage'])} across {rows[0]['Deals']} deal(s))." if rows else ""
                return {
                    "answer": f"Top performing employees for **{period_label}** ranked by net brokerage.{leader}",
                    "kpis": [
                        {"label": "Period", "value": period_label},
                        {"label": "#1 Performer", "value": rows[0]['Employee'] if rows else '-'},
                        {"label": "Top Brokerage", "value": format_inr(rows[0]['Net_Brokerage']) if rows else '₹0'},
                    ],
                    "rows": _fmt_money_cols(rows, {'Net_Brokerage', 'Employee_Share'}),
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 4. Target / Quota Achievement (current month)
            if any(w in q for w in ['target', 'quota', 'achieve', 'goal']):
                cur.execute(
                    """SELECT u.name AS Employee,
                              (u.salary * u.target_multiplier) AS Monthly_Target,
                              COALESCE(SUM(t.net_commission), 0) AS Business_Done
                       FROM users u
                       LEFT JOIN transactions t ON t.employee_id = u.id AND t.month = %s AND t.year = %s
                       WHERE u.role = 'EMPLOYEE' AND u.is_active = 1
                         AND (u.team_type IS NULL OR u.team_type != 'ADMIN_STAFF')
                       GROUP BY u.id, u.name, u.salary, u.target_multiplier
                       ORDER BY Business_Done DESC""",
                    (cur_month, cur_year),
                )
                raw = cur.fetchall() or []
                rows = []
                for r in raw:
                    tgt = float(r['Monthly_Target'] or 0)
                    done = float(r['Business_Done'] or 0)
                    pct = round((done / tgt * 100), 1) if tgt > 0 else 0.0
                    rows.append({
                        "Employee": r['Employee'],
                        "Target": format_inr(tgt),
                        "Business_Done": format_inr(done),
                        "Achieved": f"{pct}%",
                    })
                return {
                    "answer": f"Monthly target achievement for **{MONTH_NAMES[cur_month]} {cur_year}** across {len(rows)} active sales employee(s).",
                    "kpis": [],
                    "rows": rows,
                    "columns": ["Employee", "Target", "Business_Done", "Achieved"] if rows else [],
                    "mode": "builtin",
                }

            # 5. Team Breakdown
            if any(w in q for w in ['team', 'core', 'normal', 'rent']):
                where_p = f"WHERE {period_sql}" if period_sql else ""
                cur.execute(
                    f"""SELECT COALESCE(u.team_type, 'UNASSIGNED') AS Team,
                              COUNT(t.id) AS Deals,
                              COALESCE(SUM(t.net_commission), 0) AS Net_Brokerage,
                              COALESCE(SUM(t.employee_commission), 0) AS Employee_Share
                       FROM transactions t
                       JOIN users u ON t.employee_id = u.id
                       {where_p}
                       GROUP BY u.team_type
                       ORDER BY Net_Brokerage DESC""",
                    period_params,
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                return {
                    "answer": f"Team-wise brokerage breakdown for **{period_label}**.",
                    "kpis": [],
                    "rows": _fmt_money_cols(rows, {'Net_Brokerage', 'Employee_Share'}),
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 6. Advances
            if any(w in q for w in ['advance', 'loan', 'unsettled advance']):
                cur.execute(
                    """SELECT u.name AS Employee,
                              COUNT(a.id) AS Active_Count,
                              COALESCE(SUM(a.amount), 0) AS Total_Active_Advance
                       FROM advances a
                       JOIN users u ON a.employee_id = u.id
                       WHERE a.status = 'ACTIVE'
                       GROUP BY u.id, u.name
                       ORDER BY Total_Active_Advance DESC"""
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                grand = sum(r['Total_Active_Advance'] for r in rows)
                top_msg = f" Highest: **{rows[0]['Employee']}** ({format_inr(rows[0]['Total_Active_Advance'])})." if rows else ""
                return {
                    "answer": f"There are **{len(rows)}** employee(s) with active unsettled advances totaling **{format_inr(grand)}**.{top_msg}",
                    "kpis": [
                        {"label": "Total Active Advances", "value": format_inr(grand)},
                        {"label": "Employees with Advances", "value": str(len(rows))},
                    ],
                    "rows": _fmt_money_cols(rows, {'Total_Active_Advance'}),
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 7. Unpaid employee commissions / payouts due
            if any(w in q for w in ['unpaid', 'payout', 'owe', 'owed', 'due to employee']):
                cur.execute(
                    """SELECT u.name AS Employee,
                              COUNT(t.id) AS Unpaid_Deals,
                              COALESCE(SUM(t.employee_commission), 0) AS Unpaid_Commission
                       FROM transactions t
                       JOIN users u ON t.employee_id = u.id
                       WHERE t.emp_payout_status = 'UNPAID'
                       GROUP BY u.id, u.name
                       ORDER BY Unpaid_Commission DESC"""
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                total_unpaid = sum(r['Unpaid_Commission'] for r in rows)
                return {
                    "answer": f"Total unpaid employee commission across all deals is **{format_inr(total_unpaid)}** across **{len(rows)}** employee(s).",
                    "kpis": [
                        {"label": "Total Unpaid Payout", "value": format_inr(total_unpaid)},
                        {"label": "Employees Owed", "value": str(len(rows))},
                    ],
                    "rows": _fmt_money_cols(rows, {'Unpaid_Commission'}),
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 8. Pending / Partial deals
            if any(w in q for w in ['pending', 'partial', 'unsettled deal', 'outstanding']):
                cur.execute(
                    """SELECT t.property_id AS Property_ID, t.property_name AS Property,
                              u.name AS Employee, t.net_commission AS Net_Commission,
                              t.payment_status AS Status, DATE(t.transaction_date) AS Deal_Date
                       FROM transactions t
                       JOIN users u ON t.employee_id = u.id
                       WHERE t.payment_status IN ('PENDING', 'PARTIAL')
                       ORDER BY t.transaction_date ASC
                       LIMIT 25"""
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                total_pending = sum(r['Net_Commission'] for r in rows)
                return {
                    "answer": f"There are **{len(rows)}** pending/partial deal(s) representing **{format_inr(total_pending)}** in net brokerage.",
                    "kpis": [
                        {"label": "Pending/Partial Deals", "value": str(len(rows))},
                        {"label": "Brokerage Value", "value": format_inr(total_pending)},
                    ],
                    "rows": _fmt_money_cols(rows, {'Net_Commission'}),
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 9. Leaves
            if any(w in q for w in ['leave', 'absent', 'off today', 'holiday']):
                cur.execute(
                    """SELECT u.name AS Employee, l.date_of_leave AS Leave_Date,
                              l.status AS Status, COALESCE(l.reason, '-') AS Reason
                       FROM leave_requests l
                       JOIN users u ON l.employee_id = u.id
                       WHERE l.date_of_leave >= CURDATE() - INTERVAL 7 DAY
                       ORDER BY l.date_of_leave DESC
                       LIMIT 20"""
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                pending_cnt = sum(1 for r in rows if r['Status'] == 'PENDING')
                return {
                    "answer": f"Found **{len(rows)}** recent/upcoming leave request(s) (**{pending_cnt}** pending approval).",
                    "kpis": [
                        {"label": "Recent/Upcoming Leaves", "value": str(len(rows))},
                        {"label": "Pending Approval", "value": str(pending_cnt)},
                    ],
                    "rows": rows,
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 10. Audit Logs / Recent Activity
            if any(w in q for w in ['audit', 'activity', 'log', 'who changed', 'history']):
                cur.execute(
                    """SELECT actor_name AS Actor, action AS Action, summary AS Summary, created_at AS Time
                       FROM audit_logs ORDER BY id DESC LIMIT 15"""
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                return {
                    "answer": f"Showing the latest **{len(rows)}** recorded audit activity event(s).",
                    "kpis": [],
                    "rows": rows,
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 11. Employees List / Count
            if any(w in q for w in ['how many employee', 'list employee', 'all employee', 'active employee', 'staff']):
                cur.execute(
                    """SELECT name AS Name, COALESCE(team_type, '-') AS Team,
                              salary AS Salary, is_active AS Active
                       FROM users WHERE role = 'EMPLOYEE' ORDER BY is_active DESC, name ASC"""
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                active_cnt = sum(1 for r in rows if r['Active'] == 1)
                return {
                    "answer": f"Cityscope has **{len(rows)}** employee(s) (**{active_cnt}** active).",
                    "kpis": [
                        {"label": "Total Employees", "value": str(len(rows))},
                        {"label": "Active", "value": str(active_cnt)},
                    ],
                    "rows": _fmt_money_cols(rows, {'Salary'}),
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 11.5 Monthly Breakdown / Month by Month comparison
            if any(w in q for w in ['monthly', 'month by month', 'month-wise', 'trend', 'compare month']):
                cur.execute(
                    """SELECT year, month,
                              COUNT(*) AS Deals,
                              COALESCE(SUM(net_commission), 0) AS `Net Brokerage`,
                              COALESCE(SUM(employee_commission), 0) AS `Emp. Commission`
                       FROM transactions
                       GROUP BY year, month
                       ORDER BY year DESC, month DESC
                       LIMIT 12"""
                )
                raw = cur.fetchall() or []
                rows = [
                    {
                        "Month": f"{MONTH_NAMES[r['month']][:3]} {r['year']}",
                        "Deals": r['Deals'],
                        "Net Brokerage": format_inr(r['Net Brokerage']),
                        "Emp. Commission": format_inr(r['Emp. Commission']),
                    }
                    for r in raw
                ]
                return {
                    "answer": f"Month-by-month brokerage and commission breakdown (latest {len(rows)} month(s)):",
                    "kpis": [],
                    "rows": rows,
                    "columns": ["Month", "Deals", "Net Brokerage", "Emp. Commission"] if rows else [],
                    "mode": "builtin",
                }

            # 11.6 Recent / Latest Deals
            if any(w in q for w in ['recent', 'latest', 'last deal', 'newest']):
                cur.execute(
                    """SELECT t.property_id AS `Property ID`, t.property_name AS `Property`,
                              u.name AS `Employee`, t.net_commission AS `Net Brokerage`,
                              t.payment_status AS `Status`
                       FROM transactions t
                       JOIN users u ON t.employee_id = u.id
                       ORDER BY t.transaction_date DESC, t.id DESC LIMIT 10"""
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                return {
                    "answer": f"Here are the **{len(rows)}** most recent deals:",
                    "kpis": [],
                    "rows": _fmt_money_cols(rows, {'Net Brokerage'}),
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 11.7 Broker / GST / Buyer / Seller / Payout History specific queries
            if any(w in q for w in ['broker', 'gst', 'buyer', 'seller']):
                if 'broker' in q:
                    cur.execute(
                        """SELECT t.property_id AS `Property ID`, t.property_name AS `Property`,
                                  u.name AS `Employee`, t.net_commission AS `Net Brokerage`
                           FROM transactions t JOIN users u ON t.employee_id = u.id
                           WHERE t.buyer_is_broker = 1 OR t.seller_is_broker = 1
                           ORDER BY t.transaction_date DESC LIMIT 15"""
                    )
                    rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                    return {
                        "answer": f"Found **{len(rows)}** deal(s) involving an external broker (buyer or seller side).",
                        "kpis": [{"label": "Broker Deals", "value": str(len(rows))}],
                        "rows": _fmt_money_cols(rows, {'Net Brokerage'}),
                        "columns": list(rows[0].keys()) if rows else [],
                        "mode": "builtin",
                    }
                if 'gst' in q:
                    cur.execute(
                        """SELECT COUNT(*) AS cnt, COALESCE(SUM(net_commission), 0) AS net_c
                           FROM transactions WHERE buyer_gst_applied = 1 OR seller_gst_applied = 1 OR gst_applied = 1"""
                    )
                    g = cur.fetchone()
                    cur.execute(
                        """SELECT t.property_id AS `Property ID`, t.property_name AS `Property`,
                                  t.buyer_gst_applied AS `Buyer GST`, t.seller_gst_applied AS `Seller GST`,
                                  t.net_commission AS `Net Brokerage`
                           FROM transactions t
                           WHERE t.buyer_gst_applied = 1 OR t.seller_gst_applied = 1 OR t.gst_applied = 1
                           ORDER BY t.transaction_date DESC LIMIT 15"""
                    )
                    rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                    return {
                        "answer": f"**{g['cnt']}** deal(s) have 6% GST deducted, totaling **{format_inr(g['net_c'])}** in net brokerage.",
                        "kpis": [{"label": "GST Deals", "value": str(g['cnt'])}, {"label": "Net Brokerage", "value": format_inr(g['net_c'])}],
                        "rows": _fmt_money_cols(rows, {'Net Brokerage'}),
                        "columns": list(rows[0].keys()) if rows else [],
                        "mode": "builtin",
                    }

            # 11.8 Software / Rules / How-To Knowledge Base
            if any(w in q for w in ['how does', 'how is', 'rule', 'formula', 'calculate', 'multiplier', 'commission rate', 'financial year', 'whatsapp', 'pdf', 'bulk']):
                return {
                    "answer": (
                        "**Cityscope Accounts — System Rules & Features**:\n"
                        "• **GST**: 6% is deducted from buyer/seller brokerage when GST is enabled.\n"
                        "• **Team Multipliers & Shares**: Core Team (10× salary target, 30% share), Normal Team (7×, 20%), Rent Team (5×, 20%), Admin Staff (leaves only).\n"
                        "• **Indian FY**: Q1 (Apr–Jun), Q2 (Jul–Sep), Q3 (Oct–Dec), Q4 (Jan–Mar).\n"
                        "• **Features**: Ask Cityscope AI, Interactive Analytics, PDF Statements + WhatsApp Send, Audit Timeline, Bulk Deal Actions, and Employee Simulator."
                    ),
                    "kpis": [
                        {"label": "GST Rate", "value": "6%"},
                        {"label": "Core Share", "value": "30%"},
                        {"label": "Normal/Rent", "value": "20%"},
                    ],
                    "rows": [],
                    "columns": [],
                    "mode": "builtin",
                }

            # 11.9 Universal Smart Entity Search (matches any property name, buyer, seller, or advance reason!)
            stop_words = {
                'what', 'which', 'who', 'where', 'when', 'how', 'much', 'many', 'is', 'are', 'was', 'were',
                'the', 'for', 'and', 'with', 'from', 'that', 'this', 'show', 'tell', 'give', 'find', 'me',
                'about', 'details', 'detail', 'status', 'deal', 'deals', 'transaction', 'transactions',
                'employee', 'employees', 'cityscope', 'accounts', 'all', 'any', 'has', 'have', 'had', 'did', 'done'
            }
            tokens = [t for t in re.findall(r'[a-z0-9\-]{3,}', q) if t not in stop_words]
            for tok in sorted(tokens, key=len, reverse=True)[:4]:
                like = f"%{tok}%"
                cur.execute(
                    """SELECT t.property_id AS `Property ID`, t.property_name AS `Property`,
                              u.name AS `Employee`, t.net_commission AS `Net Brokerage`,
                              t.payment_status AS `Status`
                       FROM transactions t
                       JOIN users u ON t.employee_id = u.id
                       WHERE LOWER(t.property_name) LIKE %s OR LOWER(t.property_id) LIKE %s
                          OR LOWER(COALESCE(t.buyer_name, '')) LIKE %s OR LOWER(COALESCE(t.seller_name, '')) LIKE %s
                       ORDER BY t.transaction_date DESC LIMIT 12""",
                    (like, like, like, like),
                )
                found_tx = [_serialize_row(r) for r in (cur.fetchall() or [])]
                if found_tx:
                    tot = sum(r['Net Brokerage'] for r in found_tx)
                    return {
                        "answer": f"Found **{len(found_tx)}** matching deal(s) for **\"{tok}\"** totaling **{format_inr(tot)}** in net brokerage.",
                        "kpis": [{"label": "Matches", "value": str(len(found_tx))}, {"label": "Net Brokerage", "value": format_inr(tot)}],
                        "rows": _fmt_money_cols(found_tx, {'Net Brokerage'}),
                        "columns": list(found_tx[0].keys()),
                        "mode": "builtin",
                    }

                cur.execute(
                    """SELECT u.name AS `Employee`, a.advance_type AS `Type`, a.amount AS `Amount`,
                              a.status AS `Status`, COALESCE(a.reason, '-') AS `Reason`
                       FROM advances a JOIN users u ON a.employee_id = u.id
                       WHERE LOWER(COALESCE(a.reason, '')) LIKE %s OR LOWER(a.advance_type) LIKE %s
                       ORDER BY a.advance_date DESC LIMIT 10""",
                    (like, like),
                )
                found_adv = [_serialize_row(r) for r in (cur.fetchall() or [])]
                if found_adv:
                    return {
                        "answer": f"Found **{len(found_adv)}** advance record(s) matching **\"{tok}\"**.",
                        "kpis": [],
                        "rows": _fmt_money_cols(found_adv, {'Amount'}),
                        "columns": list(found_adv[0].keys()),
                        "mode": "builtin",
                    }

            # 12. Period-specific deals / revenue (e.g. "deals in November", "Q3 revenue", "this month")
            if period_sql:
                cur.execute(
                    f"""SELECT COUNT(*) AS deals,
                               COALESCE(SUM(t.net_commission), 0) AS net_comm,
                               COALESCE(SUM(t.employee_commission), 0) AS emp_comm,
                               COALESCE(SUM(CASE WHEN t.payment_status = 'DONE' THEN t.net_commission ELSE 0 END), 0) AS done_net
                        FROM transactions t WHERE {period_sql}""",
                    period_params,
                )
                agg = cur.fetchone()
                cur.execute(
                    f"""SELECT t.property_id AS `Property ID`, t.property_name AS `Property`,
                               u.name AS `Employee`, t.net_commission AS `Net Brokerage`,
                               t.payment_status AS `Status`
                        FROM transactions t
                        JOIN users u ON t.employee_id = u.id
                        WHERE {period_sql}
                        ORDER BY t.transaction_date DESC LIMIT 25""",
                    period_params,
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                return {
                    "answer": (
                        f"**{period_label} Summary**:\n"
                        f"• **{agg['deals']}** deal(s) totaling **{format_inr(agg['net_comm'])}** net brokerage.\n"
                        f"• Settled: **{format_inr(agg['done_net'])}** | Employee Share: **{format_inr(agg['emp_comm'])}**."
                    ),
                    "kpis": [
                        {"label": "Deals", "value": str(agg['deals'])},
                        {"label": "Net Brokerage", "value": format_inr(agg['net_comm'])},
                        {"label": "Settled", "value": format_inr(agg['done_net'])},
                        {"label": "Emp. Share", "value": format_inr(agg['emp_comm'])},
                    ],
                    "rows": _fmt_money_cols(rows, {'Net Brokerage'}),
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 13. Settled / Collected / Revenue / Deals general summary
            if any(w in q for w in ['settled', 'done', 'collected', 'revenue', 'brokerage', 'deal', 'gst']):
                cur.execute(
                    """SELECT COUNT(*) AS deals,
                              COALESCE(SUM(net_commission), 0) AS net_comm,
                              COALESCE(SUM(employee_commission), 0) AS emp_comm,
                              COALESCE(SUM(CASE WHEN payment_status = 'DONE' THEN net_commission ELSE 0 END), 0) AS done_net,
                              COALESCE(SUM(CASE WHEN payment_status = 'DONE' THEN 1 ELSE 0 END), 0) AS done_cnt,
                              COALESCE(SUM(CASE WHEN gst_applied = 1 THEN 1 ELSE 0 END), 0) AS gst_cnt
                       FROM transactions"""
                )
                s = cur.fetchone()
                return {
                    "answer": (
                        f"Cityscope has **{s['deals']}** total deal(s): **{s['done_cnt']}** settled (**{format_inr(s['done_net'])}**), "
                        f"total net brokerage **{format_inr(s['net_comm'])}**, employee share **{format_inr(s['emp_comm'])}**, "
                        f"and **{s['gst_cnt']}** deal(s) with GST applied."
                    ),
                    "kpis": [
                        {"label": "Total Net Brokerage", "value": format_inr(s['net_comm'])},
                        {"label": "Settled Brokerage", "value": format_inr(s['done_net'])},
                        {"label": "Employee Share", "value": format_inr(s['emp_comm'])},
                        {"label": "GST Deals", "value": str(s['gst_cnt'])},
                    ],
                    "rows": [],
                    "columns": [],
                    "mode": "builtin",
                }

            # 14. Default Overall Executive Summary + Clear Examples
            cur.execute(
                """SELECT COUNT(*) AS deals,
                          COALESCE(SUM(net_commission), 0) AS net_comm,
                          COALESCE(SUM(CASE WHEN payment_status = 'DONE' THEN 1 ELSE 0 END), 0) AS done_deals
                   FROM transactions"""
            )
            overall = cur.fetchone()
            cur.execute(
                """SELECT COUNT(*) AS deals,
                          COALESCE(SUM(net_commission), 0) AS net_comm
                   FROM transactions WHERE month = %s AND year = %s""",
                (cur_month, cur_year),
            )
            this_m = cur.fetchone()
            return {
                "answer": (
                    f"Overall, Cityscope has **{overall['deals']}** deal(s) (**{overall['done_deals']}** settled) totaling "
                    f"**{format_inr(overall['net_comm'])}** in net brokerage. "
                    f"In **{MONTH_NAMES[cur_month]} {cur_year}**: **{this_m['deals']}** deal(s) worth **{format_inr(this_m['net_comm'])}**.\n\n"
                    f"Try asking: *\"Who did least business?\"*, *\"Top performers this month\"*, *\"Unpaid commissions\"*, "
                    f"*\"Target achievement\"*, *\"Team breakdown\"*, *\"CSID-2602\"*, or any employee's name."
                ),
                "kpis": [
                    {"label": "All-Time Deals", "value": str(overall['deals'])},
                    {"label": "Total Net Brokerage", "value": format_inr(overall['net_comm'])},
                    {"label": f"{MONTH_NAMES[cur_month]} Deals", "value": str(this_m['deals'])},
                ],
                "rows": [],
                "columns": [],
                "mode": "builtin",
            }
    finally:
        db.close()


def answer_nl_query(question: str) -> dict:
    """Answer a natural-language admin question using LLM if configured, else built-in engine."""
    if not question or not question.strip():
        return {"answer": "Please enter a question.", "rows": [], "columns": [], "kpis": [], "mode": "builtin"}

    if config.GEMINI_API_KEY or config.OPENAI_API_KEY:
        llm_res = _call_llm_nl_to_sql(question.strip())
        if llm_res is not None:
            return llm_res

    return _builtin_nl_engine(question)


# ---------------------------------------------------------------------------
# AI Anomaly & Audit Alerts Engine
# ---------------------------------------------------------------------------

def detect_anomalies() -> list:
    """Scan live DB for financial, operational, and HR anomalies."""
    anomalies = []
    db = models.get_db()
    try:
        with db.cursor() as cur:
            # 1. Duplicate Property IDs
            cur.execute(
                """SELECT UPPER(property_id) AS prop_id, COUNT(*) AS cnt,
                          GROUP_CONCAT(id ORDER BY id) AS tx_ids
                   FROM transactions
                   GROUP BY UPPER(property_id)
                   HAVING cnt > 1"""
            )
            for row in cur.fetchall() or []:
                anomalies.append({
                    "severity": "high",
                    "category": "Duplicate Deal",
                    "title": f"Duplicate Property ID: {row['prop_id']}",
                    "description": f"{row['cnt']} transactions share Property ID {row['prop_id']} (IDs: {row['tx_ids']}). Verify this isn't a double entry.",
                    "entity_type": "transaction",
                    "tx_ids": [int(x) for x in str(row['tx_ids']).split(',') if x.isdigit()],
                })

            # 2. Settled Deals with Unpaid Employee Commission
            cur.execute(
                """SELECT t.id, t.property_id, t.property_name, t.employee_commission, u.name AS emp_name
                   FROM transactions t
                   JOIN users u ON t.employee_id = u.id
                   WHERE t.payment_status = 'DONE' AND t.emp_payout_status = 'UNPAID'
                     AND t.employee_commission > 0
                   ORDER BY t.transaction_date ASC
                   LIMIT 10"""
            )
            for row in cur.fetchall() or []:
                anomalies.append({
                    "severity": "medium",
                    "category": "Payout Pending",
                    "title": f"Settled deal {row['property_id']} has unpaid employee payout",
                    "description": f"{row['emp_name']} is owed {format_inr(row['employee_commission'])} on {row['property_name']}, which is already marked DONE.",
                    "entity_type": "transaction",
                    "tx_ids": [row['id']],
                })

            # 3. High Active Advances (> 100% of monthly salary)
            cur.execute(
                """SELECT u.id, u.name, u.salary, COALESCE(SUM(a.amount), 0) AS active_adv
                   FROM users u
                   JOIN advances a ON a.employee_id = u.id AND a.status = 'ACTIVE'
                   WHERE u.role = 'EMPLOYEE'
                   GROUP BY u.id, u.name, u.salary
                   HAVING active_adv > GREATEST(u.salary, 10000)"""
            )
            for row in cur.fetchall() or []:
                anomalies.append({
                    "severity": "high",
                    "category": "Advance Risk",
                    "title": f"High unsettled advance for {row['name']}",
                    "description": f"Active advances ({format_inr(row['active_adv'])}) exceed monthly salary ({format_inr(row['salary'])}).",
                    "entity_type": "employee",
                    "employee_id": row['id'],
                    "tx_ids": [],
                })

            # 4. Stale PENDING / PARTIAL deals (> 30 days old)
            cur.execute(
                """SELECT t.id, t.property_id, t.property_name, t.payment_status,
                          DATEDIFF(CURDATE(), DATE(t.transaction_date)) AS age_days
                   FROM transactions t
                   WHERE t.payment_status IN ('PENDING', 'PARTIAL')
                     AND DATEDIFF(CURDATE(), DATE(t.transaction_date)) > 30
                   ORDER BY age_days DESC
                   LIMIT 10"""
            )
            for row in cur.fetchall() or []:
                anomalies.append({
                    "severity": "medium",
                    "category": "Stale Collection",
                    "title": f"Deal {row['property_id']} {row['payment_status']} for {row['age_days']} days",
                    "description": f"{row['property_name']} has remained {row['payment_status']} for over a month.",
                    "entity_type": "transaction",
                    "tx_ids": [row['id']],
                })

            # 5. Statistical Outlier Deals (> 2.5x average net commission)
            cur.execute("SELECT COUNT(*) AS cnt, COALESCE(AVG(net_commission), 0) AS avg_net FROM transactions")
            stat = cur.fetchone()
            if stat and stat['cnt'] >= 4 and stat['avg_net'] > 0:
                threshold = stat['avg_net'] * 2.5
                cur.execute(
                    """SELECT id, property_id, property_name, net_commission
                       FROM transactions WHERE net_commission > %s
                       ORDER BY net_commission DESC LIMIT 5""",
                    (threshold,),
                )
                for row in cur.fetchall() or []:
                    anomalies.append({
                        "severity": "info",
                        "category": "Outlier Deal",
                        "title": f"High-value outlier: {row['property_id']}",
                        "description": f"{row['property_name']} net brokerage ({format_inr(row['net_commission'])}) is >2.5x the firm average ({format_inr(stat['avg_net'])}).",
                        "entity_type": "transaction",
                        "tx_ids": [row['id']],
                    })

            # 6. Leave Spikes (>= 3 leaves in last 30 days)
            cur.execute(
                """SELECT u.id, u.name, COUNT(l.id) AS leave_cnt
                   FROM leave_requests l
                   JOIN users u ON l.employee_id = u.id
                   WHERE l.date_of_leave >= CURDATE() - INTERVAL 30 DAY
                     AND l.status IN ('APPROVED', 'PENDING')
                   GROUP BY u.id, u.name
                   HAVING leave_cnt >= 3"""
            )
            for row in cur.fetchall() or []:
                anomalies.append({
                    "severity": "info",
                    "category": "Attendance Pattern",
                    "title": f"Frequent leaves: {row['name']} ({row['leave_cnt']} in 30d)",
                    "description": f"{row['name']} has {row['leave_cnt']} approved/pending leave days in the last 30 days.",
                    "entity_type": "employee",
                    "employee_id": row['id'],
                    "tx_ids": [],
                })
    finally:
        db.close()

    severity_order = {'high': 0, 'medium': 1, 'info': 2}
    anomalies.sort(key=lambda a: severity_order.get(a['severity'], 9))
    return anomalies


def get_flagged_transaction_map() -> dict:
    """Return {tx_id: [alert_title, ...]} for quick badge rendering on transactions table."""
    flagged = {}
    for a in detect_anomalies():
        for tx_id in a.get('tx_ids', []):
            flagged.setdefault(tx_id, []).append(a['title'])
    return flagged
