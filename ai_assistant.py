"""
Cityscope Accounts — AI Assistant ("Ask Cityscope") & Anomaly Audit Engine
Supports optional Gemini/OpenAI NL-to-SQL with a built-in zero-config fallback engine.
"""

import json
import re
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

def _builtin_nl_engine(question: str) -> dict:
    q = (question or "").strip().lower()
    now = datetime.now()
    cur_month, cur_year = now.month, now.year
    cur_quarter = get_quarter(cur_month)

    db = models.get_db()
    try:
        with db.cursor() as cur:
            # 1. Check if question mentions a specific employee by name
            cur.execute("SELECT id, name, team_type, salary, commission_rate FROM users WHERE role = 'EMPLOYEE'")
            employees = cur.fetchall() or []
            matched_emp = None
            for emp in employees:
                first_name = emp['name'].strip().lower().split()[0]
                if emp['name'].lower() in q or (len(first_name) >= 3 and re.search(rf'\b{re.escape(first_name)}\b', q)):
                    matched_emp = emp
                    break

            if matched_emp:
                eid = matched_emp['id']
                cur.execute(
                    """SELECT COUNT(*) AS deals,
                              COALESCE(SUM(net_commission), 0) AS net_comm,
                              COALESCE(SUM(employee_commission), 0) AS emp_comm,
                              COALESCE(SUM(CASE WHEN emp_payout_status = 'UNPAID' THEN employee_commission ELSE 0 END), 0) AS unpaid_comm
                       FROM transactions WHERE employee_id = %s""",
                    (eid,),
                )
                stats = cur.fetchone()
                cur.execute(
                    "SELECT COALESCE(SUM(amount), 0) AS active_adv FROM advances WHERE employee_id = %s AND status = 'ACTIVE'",
                    (eid,),
                )
                adv = cur.fetchone()['active_adv']
                cur.execute(
                    """SELECT property_id, property_name, net_commission, employee_commission, payment_status, emp_payout_status
                       FROM transactions WHERE employee_id = %s ORDER BY transaction_date DESC LIMIT 10""",
                    (eid,),
                )
                recent = [_serialize_row(r) for r in (cur.fetchall() or [])]
                return {
                    "answer": (
                        f"**{matched_emp['name']}** has closed **{stats['deals']}** deal(s) totaling "
                        f"**{format_inr(stats['net_comm'])}** in net brokerage. "
                        f"Employee share earned: **{format_inr(stats['emp_comm'])}** "
                        f"(Unpaid: **{format_inr(stats['unpaid_comm'])}**, Active Advances: **{format_inr(adv)}**)."
                    ),
                    "kpis": [
                        {"label": "Total Deals", "value": str(stats['deals'])},
                        {"label": "Net Brokerage", "value": format_inr(stats['net_comm'])},
                        {"label": "Unpaid Payout", "value": format_inr(stats['unpaid_comm'])},
                        {"label": "Active Advances", "value": format_inr(adv)},
                    ],
                    "rows": recent,
                    "columns": list(recent[0].keys()) if recent else [],
                    "mode": "builtin",
                }

            # 2. Anomalies / Audit Alerts
            if any(w in q for w in ['anomal', 'audit', 'flag', 'suspicious', 'issue', 'alert', 'risk']):
                anomalies = detect_anomalies()
                rows = [
                    {"Severity": a['severity'].upper(), "Category": a['category'], "Title": a['title'], "Details": a['description']}
                    for a in anomalies[:15]
                ]
                return {
                    "answer": f"Detected **{len(anomalies)}** audit/anomaly alert(s) across transactions, advances, and leaves.",
                    "kpis": [
                        {"label": "Total Alerts", "value": str(len(anomalies))},
                        {"label": "High Severity", "value": str(sum(1 for a in anomalies if a['severity'] == 'high'))},
                    ],
                    "rows": rows,
                    "columns": ["Severity", "Category", "Title", "Details"] if rows else [],
                    "mode": "builtin",
                }

            # 3. Advances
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
                    "rows": rows,
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 4. Unpaid employee commissions / payouts due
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
                    "rows": rows,
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 5. Pending / Partial deals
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
                    "rows": rows,
                    "columns": list(rows[0].keys()) if rows else [],
                    "mode": "builtin",
                }

            # 6. Leaves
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

            # 7. Top performers / leaderboard
            if any(w in q for w in ['top', 'best', 'leaderboard', 'highest', 'performer', 'ranking']):
                cur.execute(
                    """SELECT u.name AS Employee, u.team_type AS Team,
                              COUNT(t.id) AS Deals,
                              COALESCE(SUM(t.net_commission), 0) AS Net_Brokerage,
                              COALESCE(SUM(t.employee_commission), 0) AS Employee_Share
                       FROM users u
                       LEFT JOIN transactions t ON t.employee_id = u.id
                       WHERE u.role = 'EMPLOYEE' AND u.is_active = 1
                       GROUP BY u.id, u.name, u.team_type
                       ORDER BY Net_Brokerage DESC
                       LIMIT 10"""
                )
                rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
                leader = f" Top performer: **{rows[0]['Employee']}** ({format_inr(rows[0]['Net_Brokerage'])})." if rows else ""
                return {
                    "answer": f"Here are the top performing employees ranked by total net brokerage.{leader}",
                    "rows": rows,
                    "columns": list(rows[0].keys()) if rows else [],
                    "kpis": [],
                    "mode": "builtin",
                }

            # 8. Default: Overall / This Month / Quarter Summary
            if 'quarter' in q or any(f'q{i}' in q for i in (1, 2, 3, 4)):
                target_q = cur_quarter
                for i in (1, 2, 3, 4):
                    if f'q{i}' in q:
                        target_q = i
                cur.execute(
                    """SELECT COUNT(*) AS deals,
                              COALESCE(SUM(net_commission), 0) AS net_comm,
                              COALESCE(SUM(employee_commission), 0) AS emp_comm
                       FROM transactions WHERE quarter = %s AND year = %s""",
                    (target_q, cur_year),
                )
                s = cur.fetchone()
                return {
                    "answer": f"In **Q{target_q} ({cur_year})**, Cityscope recorded **{s['deals']}** deal(s) with **{format_inr(s['net_comm'])}** net brokerage and **{format_inr(s['emp_comm'])}** employee commission.",
                    "kpis": [
                        {"label": f"Q{target_q} Deals", "value": str(s['deals'])},
                        {"label": "Net Brokerage", "value": format_inr(s['net_comm'])},
                        {"label": "Employee Commission", "value": format_inr(s['emp_comm'])},
                    ],
                    "rows": [],
                    "columns": [],
                    "mode": "builtin",
                }

            # Overall executive summary
            cur.execute(
                """SELECT COUNT(*) AS deals,
                          COALESCE(SUM(net_commission), 0) AS net_comm,
                          COALESCE(SUM(employee_commission), 0) AS emp_comm,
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
                    f"In **{MONTH_NAMES[cur_month]} {cur_year}**: **{this_m['deals']}** deal(s) worth **{format_inr(this_m['net_comm'])}**. "
                    f"Try asking about *unsettled advances*, *unpaid commissions*, *pending deals*, *top performers*, *anomalies*, or any employee's name!"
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
