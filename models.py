"""
Cityscope Accounts — Database Models / CRUD Helpers
All direct MySQL interactions via pymysql.
"""

import pymysql
import pymysql.cursors
import config
import re
from typing import Optional


# ---------------------------------------------------------------------------
# Input Validation & Sanitization
# ---------------------------------------------------------------------------

EMAIL_REGEX = re.compile(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$')
PROPERTY_ID_REGEX = re.compile(r'^CSID-[A-Z0-9\-]+$', re.IGNORECASE)
SAFE_STRING_REGEX = re.compile(r'^[a-zA-Z0-9\s\-_\.,@()]+$')

MAX_NAME_LENGTH = 100
MAX_EMAIL_LENGTH = 255
MAX_PROPERTY_ID_LENGTH = 50
MAX_PROPERTY_NAME_LENGTH = 200
MAX_REASON_LENGTH = 500
MAX_PASSWORD_LENGTH = 128


def validate_email(email: str) -> bool:
    """Validate email format."""
    if not email or len(email) > MAX_EMAIL_LENGTH:
        return False
    return bool(EMAIL_REGEX.match(email))


def validate_name(name: str) -> bool:
    """Validate name - alphanumeric with spaces, hyphens, dots."""
    if not name or len(name) > MAX_NAME_LENGTH:
        return False
    return bool(SAFE_STRING_REGEX.match(name))


def validate_property_id(prop_id: str) -> bool:
    """Validate property ID format (CSID-...)."""
    if not prop_id or len(prop_id) > MAX_PROPERTY_ID_LENGTH:
        return False
    return bool(PROPERTY_ID_REGEX.match(prop_id.upper()))


def validate_property_name(name: str) -> bool:
    """Validate property name."""
    if not name or len(name) > MAX_PROPERTY_NAME_LENGTH:
        return False
    return True  # Allow more characters for property names


def validate_reason(reason: str) -> bool:
    """Validate leave/advance reason."""
    if reason and len(reason) > MAX_REASON_LENGTH:
        return False
    return True


def validate_password_strength(password: str) -> tuple[bool, str]:
    """Validate password meets minimum requirements.
    Returns (is_valid, error_message).
    """
    if len(password) < 8:
        return False, "Password must be at least 8 characters long."
    if len(password) > MAX_PASSWORD_LENGTH:
        return False, "Password is too long."
    if not re.search(r'[A-Z]', password):
        return False, "Password must contain at least one uppercase letter."
    if not re.search(r'[a-z]', password):
        return False, "Password must contain at least one lowercase letter."
    if not re.search(r'\d', password):
        return False, "Password must contain at least one number."
    if not re.search(r'[!@#$%^&*(),.?":{}|<>]', password):
        return False, "Password must contain at least one special character."
    return True, ""


def sanitize_string(value: str, max_length: int = 255) -> str:
    """Basic string sanitization - strip and limit length."""
    if value is None:
        return ""
    return value.strip()[:max_length]


def sanitize_numeric(value: str, min_val: float = 0, max_val: float = 1e12) -> Optional[float]:
    """Sanitize and validate numeric input."""
    try:
        num = float(value)
        if num < min_val or num > max_val:
            return None
        return num
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Connection helper
# ---------------------------------------------------------------------------

def get_db():
    """Return a new pymysql connection with DictCursor."""
    return pymysql.connect(
        host=config.MYSQL_HOST,
        port=config.MYSQL_PORT,
        user=config.MYSQL_USER,
        password=config.MYSQL_PASSWORD,
        database=config.MYSQL_DB,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )


# ============================= USERS =====================================

def get_user_by_email(email: str):
    """Fetch a single user by email. Returns dict or None."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT * FROM users WHERE email = %s", (email,))
            return cur.fetchone()
    finally:
        db.close()


def get_user_by_id(user_id: int):
    """Fetch a single user by id. Returns dict or None."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT * FROM users WHERE id = %s", (user_id,))
            return cur.fetchone()
    finally:
        db.close()


def get_all_employees():
    """Return all users with role EMPLOYEE, ordered by name."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                "SELECT * FROM users WHERE role = 'EMPLOYEE' ORDER BY name"
            )
            return cur.fetchall()
    finally:
        db.close()


def get_employee_count():
    """Return count of employees."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM users WHERE role = 'EMPLOYEE'")
            return cur.fetchone()['cnt']
    finally:
        db.close()


def create_user(name: str, email: str, password_hash: str, role: str,
                team_type: str, salary: float, target_multiplier: float = None, commission_rate: float = None):
    """Insert a new user. Returns the new user id."""
    from commission import TEAM_CONFIG
    if target_multiplier is None:
        target_multiplier = TEAM_CONFIG.get(team_type, {}).get('multiplier', 7.0) if team_type else 0.0
    if commission_rate is None:
        commission_rate = TEAM_CONFIG.get(team_type, {}).get('commission_rate', 0.20) if team_type else 0.0

    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO users (name, email, password, role, team_type, salary, target_multiplier, commission_rate)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (name, email, password_hash, role, team_type, salary, target_multiplier, commission_rate)
            )
            return cur.lastrowid
    finally:
        db.close()


# ========================== TRANSACTIONS ==================================

def create_transaction(data: dict):
    """Insert a new transaction. `data` must contain all required fields."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO transactions
                   (property_id, property_name, basic_price,
                    cityscope_commission, buyer_commission_amount,
                    buyer_commission_received, buyer_commission_date, buyer_gst_applied,
                    seller_commission_amount, seller_commission_received,
                    seller_commission_date, seller_gst_applied,
                    buyer_name, seller_name, buyer_is_broker, seller_is_broker,
                    gst_applied, net_commission,
                    employee_commission, payment_status, transaction_date, month, year, quarter,
                    employee_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    data['property_id'], data['property_name'], data.get('basic_price', 0),
                    data['cityscope_commission'], data.get('buyer_commission_amount', 0),
                    data.get('buyer_commission_received', 0), data.get('buyer_commission_date') or None,
                    data.get('buyer_gst_applied', 0),
                    data.get('seller_commission_amount', 0),
                    data.get('seller_commission_received', 0), data.get('seller_commission_date') or None,
                    data.get('seller_gst_applied', 0),
                    data.get('buyer_name') or None, data.get('seller_name') or None,
                    data.get('buyer_is_broker', 0), data.get('seller_is_broker', 0),
                    data.get('gst_applied', 0), data['net_commission'],
                    data['employee_commission'], data.get('payment_status', 'PENDING'),
                    data['transaction_date'], data['month'], data['year'], data['quarter'],
                    data['employee_id'],
                )
            )
            return cur.lastrowid
    finally:
        db.close()

def update_transaction(transaction_id: int, data: dict):
    """Update an existing transaction."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE transactions SET
                    property_id = %s, property_name = %s, basic_price = %s,
                    cityscope_commission = %s, buyer_commission_amount = %s,
                    buyer_commission_received = %s, buyer_commission_date = %s, buyer_gst_applied = %s,
                    seller_commission_amount = %s, seller_commission_received = %s,
                    seller_commission_date = %s, seller_gst_applied = %s,
                    buyer_name = %s, seller_name = %s, buyer_is_broker = %s, seller_is_broker = %s,
                    gst_applied = %s, net_commission = %s,
                    employee_commission = %s, transaction_date = %s, month = %s, year = %s, quarter = %s,
                    employee_id = %s, payment_status = %s
                   WHERE id = %s""",
                (
                    data['property_id'], data['property_name'], data.get('basic_price', 0),
                    data['cityscope_commission'], data.get('buyer_commission_amount', 0),
                    data.get('buyer_commission_received', 0), data.get('buyer_commission_date') or None,
                    data.get('buyer_gst_applied', 0),
                    data.get('seller_commission_amount', 0),
                    data.get('seller_commission_received', 0), data.get('seller_commission_date') or None,
                    data.get('seller_gst_applied', 0),
                    data.get('buyer_name') or None, data.get('seller_name') or None,
                    data.get('buyer_is_broker', 0), data.get('seller_is_broker', 0),
                    data.get('gst_applied', 0), data['net_commission'],
                    data['employee_commission'],
                    data['transaction_date'], data['month'], data['year'], data['quarter'],
                    data['employee_id'], data.get('payment_status', 'PENDING'),
                    transaction_id
                )
            )
    finally:
        db.close()


def get_all_transactions(sort='added', period_type='all', month=None, year=None, quarter=None, fy_year=None, employee_id=None):
    """Return all transactions with employee name, filtered and ordered dynamically."""
    db = get_db()
    
    allowed_sorts = {
        'added': 't.created_at DESC',
        'date': 't.transaction_date DESC',
        'updated': 't.updated_at DESC'
    }
    order_clause = allowed_sorts.get(sort, 't.created_at DESC')
    
    where_clauses = []
    params = []

    if employee_id:
        where_clauses.append("t.employee_id = %s")
        params.append(int(employee_id))

    # Determine period filtering
    if period_type == 'month' and month:
        cal_year = year
        if not cal_year and fy_year:
            cal_year = int(fy_year) if int(month) >= 4 else int(fy_year) + 1
        if cal_year:
            where_clauses.append("t.month = %s AND t.year = %s")
            params.extend([int(month), int(cal_year)])
        else:
            where_clauses.append("t.month = %s")
            params.append(int(month))
    elif period_type == 'quarter' and quarter:
        q = int(quarter)
        if fy_year:
            cal_year = int(fy_year) + 1 if q == 4 else int(fy_year)
            where_clauses.append("t.quarter = %s AND t.year = %s")
            params.extend([q, cal_year])
        else:
            where_clauses.append("t.quarter = %s")
            params.append(q)
    elif period_type == 'fy' and fy_year:
        where_clauses.append("((t.month >= 4 AND t.year = %s) OR (t.month <= 3 AND t.year = %s))")
        params.extend([int(fy_year), int(fy_year) + 1])

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
        
    try:
        with db.cursor() as cur:
            cur.execute(
                f"""SELECT t.*, u.name AS employee_name, u.team_type
                   FROM transactions t
                   JOIN users u ON t.employee_id = u.id
                   {where_sql}
                   ORDER BY {order_clause}""",
                tuple(params)
            )
            return cur.fetchall()
    finally:
        db.close()



def get_transactions_by_employee(employee_id: int):
    """Return all transactions for a specific employee, ordered by date desc."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT * FROM transactions
                   WHERE employee_id = %s
                   ORDER BY transaction_date DESC""",
                (employee_id,)
            )
            return cur.fetchall()
    finally:
        db.close()


def get_transactions_by_month(month: int, year: int):
    """Return transactions for a given month/year with employee info."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT t.*, u.name AS employee_name, u.team_type
                   FROM transactions t
                   JOIN users u ON t.employee_id = u.id
                   WHERE t.month = %s AND t.year = %s
                   ORDER BY t.transaction_date DESC""",
                (month, year)
            )
            return cur.fetchall()
    finally:
        db.close()


def get_transaction_count():
    """Return total number of transactions."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM transactions")
            return cur.fetchone()['cnt']
    finally:
        db.close()


def get_pending_commission_total():
    """Return sum of employee_commission where status is PENDING."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT COALESCE(SUM(employee_commission), 0) AS total
                   FROM transactions WHERE payment_status = 'PENDING'"""
            )
            return cur.fetchone()['total']
    finally:
        db.close()


def get_pending_brokerage_total():
    """Return sum of pending brokerage (from buyers + sellers) across all transactions."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT 
                    COALESCE(SUM(GREATEST(0, buyer_commission_amount - buyer_commission_received) + 
                                 GREATEST(0, seller_commission_amount - seller_commission_received)), 0) AS total
                   FROM transactions 
                   WHERE (buyer_commission_amount > buyer_commission_received)
                      OR (seller_commission_amount > seller_commission_received)"""
            )
            return cur.fetchone()['total']
    finally:
        db.close()


def get_pending_brokerage_details():
    """Return summary and itemized breakdown of pending brokerage from clients.
    Each item represents a party (buyer or seller) from whom brokerage is pending,
    including the responsible employee and transaction details.
    """
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT t.*, u.name AS employee_name, u.team_type
                   FROM transactions t
                   JOIN users u ON t.employee_id = u.id
                   WHERE (t.buyer_commission_amount > t.buyer_commission_received)
                      OR (t.seller_commission_amount > t.seller_commission_received)
                   ORDER BY t.transaction_date DESC, t.id DESC"""
            )
            rows = cur.fetchall()

            items = []
            total_pending = 0.0
            total_buyer_pending = 0.0
            total_seller_pending = 0.0
            distinct_deals = set()
            employees_set = set()

            for t in rows:
                b_total = float(t.get('buyer_commission_amount') or 0.0)
                b_recv = float(t.get('buyer_commission_received') or 0.0)
                b_pend = max(0.0, b_total - b_recv)

                s_total = float(t.get('seller_commission_amount') or 0.0)
                s_recv = float(t.get('seller_commission_received') or 0.0)
                s_pend = max(0.0, s_total - s_recv)

                emp_name = t.get('employee_name') or 'Unknown'
                deal_has_pending = False

                if b_pend > 0:
                    total_buyer_pending += b_pend
                    total_pending += b_pend
                    deal_has_pending = True
                    employees_set.add(emp_name)
                    items.append({
                        'transaction_id': t['id'],
                        'property_id': t['property_id'],
                        'property_name': t['property_name'],
                        'transaction_date': t.get('transaction_date'),
                        'employee_id': t['employee_id'],
                        'employee_name': emp_name,
                        'party_type': 'BUYER',
                        'party_role': 'Buyer',
                        'party_name': (t.get('buyer_name') or '').strip() or 'Buyer (Unspecified)',
                        'is_broker': bool(t.get('buyer_is_broker')),
                        'total_amount': b_total,
                        'received_amount': b_recv,
                        'pending_amount': b_pend,
                        'payment_status': t.get('payment_status', 'PENDING'),
                    })

                if s_pend > 0:
                    total_seller_pending += s_pend
                    total_pending += s_pend
                    deal_has_pending = True
                    employees_set.add(emp_name)
                    items.append({
                        'transaction_id': t['id'],
                        'property_id': t['property_id'],
                        'property_name': t['property_name'],
                        'transaction_date': t.get('transaction_date'),
                        'employee_id': t['employee_id'],
                        'employee_name': emp_name,
                        'party_type': 'SELLER',
                        'party_role': 'Seller',
                        'party_name': (t.get('seller_name') or '').strip() or 'Seller (Unspecified)',
                        'is_broker': bool(t.get('seller_is_broker')),
                        'total_amount': s_total,
                        'received_amount': s_recv,
                        'pending_amount': s_pend,
                        'payment_status': t.get('payment_status', 'PENDING'),
                    })

                if deal_has_pending:
                    distinct_deals.add(t['id'])

            # Sort items by pending_amount descending
            items.sort(key=lambda x: x['pending_amount'], reverse=True)

            return {
                'total_pending': total_pending,
                'buyer_pending': total_buyer_pending,
                'seller_pending': total_seller_pending,
                'deal_count': len(distinct_deals),
                'items': items,
                'records': items,
                'employees': sorted(list(employees_set)),
                'count': len(items)
            }
    finally:
        db.close()


def get_collected_brokerage_for_month(month: int, year: int) -> float:
    """Calculate the total brokerage collected from buyers and sellers for a given month."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                "SELECT SUM(amount) as total FROM commission_payments WHERE MONTH(payment_date) = %s AND YEAR(payment_date) = %s",
                (month, year)
            )
            row = cur.fetchone()
            return float(row['total'] or 0)
    finally:
        db.close()


def get_collected_brokerage_for_quarter(quarter: int, fy_year: int) -> float:
    """Calculate the total brokerage collected from buyers and sellers for a given FY quarter."""
    from commission import get_quarter_months
    months = get_quarter_months(quarter)
    if not months:
        return 0.0
        
    db = get_db()
    try:
        with db.cursor() as cur:
            # Quarter 4 is Jan-Mar of the next calendar year
            year = fy_year + 1 if quarter == 4 else fy_year
            format_strings = ','.join(['%s'] * len(months))
            
            cur.execute(
                f"SELECT SUM(amount) as total FROM commission_payments WHERE MONTH(payment_date) IN ({format_strings}) AND YEAR(payment_date) = %s",
                tuple(months) + (year,)
            )
            row = cur.fetchone()
            return float(row['total'] or 0)
    finally:
        db.close()


def mark_transaction_paid(transaction_id: int):
    """Set payment_status to DONE, mark received amounts as fully paid, and recalculate commission."""
    txn = get_transaction_by_id(transaction_id)
    if not txn:
        return
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE transactions SET 
                    payment_status = 'DONE',
                    buyer_commission_received = buyer_commission_amount,
                    seller_commission_received = seller_commission_amount,
                    buyer_commission_date = IFNULL(buyer_commission_date, CURRENT_DATE()),
                    seller_commission_date = IFNULL(seller_commission_date, CURRENT_DATE())
                   WHERE id = %s""",
                (transaction_id,)
            )
    finally:
        db.close()

    from commission import get_fy_year
    fy_year = get_fy_year(txn['month'], txn['year'])
    recalculate_employee_quarterly_commissions(txn['employee_id'], txn['quarter'], fy_year)


def get_employee_business_for_month(employee_id: int, month: int, year: int) -> float:
    """Sum of cityscope_commission for an employee in a given month/year."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT COALESCE(SUM(cityscope_commission), 0) AS total
                   FROM transactions
                   WHERE employee_id = %s AND month = %s AND year = %s""",
                (employee_id, month, year)
            )
            return cur.fetchone()['total']
    finally:
        db.close()


def get_employee_business_for_quarter(employee_id: int, quarter: int, fy_year: int) -> float:
    """Sum of cityscope_commission for an employee in a given FY quarter.

    The fy_year is the starting year of the FY.
    Quarter months may span two calendar years (Q4: Jan-Mar of fy_year+1).
    """
    from commission import get_quarter_months
    months = get_quarter_months(quarter)

    db = get_db()
    try:
        with db.cursor() as cur:
            total = 0.0
            for m in months:
                # Q4 months (1,2,3) belong to fy_year+1 calendar year
                cal_year = fy_year + 1 if m <= 3 else fy_year
                cur.execute(
                    """SELECT COALESCE(SUM(cityscope_commission), 0) AS total
                       FROM transactions
                       WHERE employee_id = %s AND month = %s AND year = %s""",
                    (employee_id, m, cal_year)
                )
                total += cur.fetchone()['total']
            return total
    finally:
        db.close()


def get_commission_summary(employee_id: int):
    """Return (pending, received) commission totals for an employee."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT
                     COALESCE(SUM(CASE WHEN payment_status='PENDING' THEN employee_commission ELSE 0 END), 0) AS pending,
                     COALESCE(SUM(CASE WHEN payment_status='DONE' THEN employee_commission ELSE 0 END), 0) AS received
                   FROM transactions WHERE employee_id = %s""",
                (employee_id,)
            )
            return cur.fetchone()
    finally:
        db.close()


# ========================= LEAVE REQUESTS =================================

def create_leave_request(employee_id: int, date_of_leave: str, reason: str, blocked: bool, status: str = 'PENDING'):
    """Insert a new leave request. date_of_leave should be a date string 'YYYY-MM-DD'."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO leave_requests (employee_id, date_of_leave, reason, blocked, status)
                   VALUES (%s, %s, %s, %s, %s)""",
                (employee_id, date_of_leave, reason, int(blocked), status)
            )
            return cur.lastrowid
    finally:
        db.close()


def get_all_leave_requests(month=None, year=None, employee_id=None, status=None, search=None):
    """Return all leave requests with employee name, filtered and ordered."""
    db = get_db()
    where_clauses = []
    params = []

    if employee_id:
        where_clauses.append("lr.employee_id = %s")
        params.append(int(employee_id))

    if month and 1 <= int(month) <= 12:
        where_clauses.append("MONTH(lr.date_of_leave) = %s")
        params.append(int(month))

    if year:
        where_clauses.append("YEAR(lr.date_of_leave) = %s")
        params.append(int(year))

    if status and status != 'ALL':
        where_clauses.append("lr.status = %s")
        params.append(status)

    if search:
        where_clauses.append("(u.name LIKE %s OR lr.reason LIKE %s)")
        search_pattern = f"%{search}%"
        params.extend([search_pattern, search_pattern])

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    try:
        with db.cursor() as cur:
            cur.execute(
                f"""SELECT lr.*, u.name AS employee_name
                   FROM leave_requests lr
                   JOIN users u ON lr.employee_id = u.id
                   {where_sql}
                   ORDER BY lr.date_of_leave DESC, lr.applied_on DESC""",
                tuple(params)
            )
            return cur.fetchall()
    finally:
        db.close()


def get_leave_request_by_id(leave_id: int):
    """Return a single leave request with employee name by ID."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT lr.*, u.name AS employee_name
                   FROM leave_requests lr
                   JOIN users u ON lr.employee_id = u.id
                   WHERE lr.id = %s""",
                (leave_id,)
            )
            return cur.fetchone()
    finally:
        db.close()


def get_latest_pending_leave_request():
    """Return the most recently submitted PENDING leave request."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT lr.*, u.name AS employee_name
                   FROM leave_requests lr
                   JOIN users u ON lr.employee_id = u.id
                   WHERE lr.status = 'PENDING'
                   ORDER BY lr.id DESC
                   LIMIT 1"""
            )
            return cur.fetchone()
    finally:
        db.close()


def get_approved_leaves_for_date(target_date: str):
    """Return all approved leave requests for a specific YYYY-MM-DD date."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT lr.*, u.name AS employee_name
                   FROM leave_requests lr
                   JOIN users u ON lr.employee_id = u.id
                   WHERE lr.date_of_leave = %s AND lr.status = 'APPROVED'
                   ORDER BY u.name ASC""",
                (target_date,)
            )
            return cur.fetchall()
    finally:
        db.close()


def get_pending_leave_requests(employee_id=None):
    """Return leave requests with PENDING status."""
    db = get_db()
    where_clauses = ["lr.status = 'PENDING'"]
    params = []

    if employee_id:
        where_clauses.append("lr.employee_id = %s")
        params.append(int(employee_id))

    where_sql = "WHERE " + " AND ".join(where_clauses)
    try:
        with db.cursor() as cur:
            cur.execute(
                f"""SELECT lr.*, u.name AS employee_name
                   FROM leave_requests lr
                   JOIN users u ON lr.employee_id = u.id
                   {where_sql}
                   ORDER BY lr.date_of_leave ASC""",
                tuple(params)
            )
            return cur.fetchall()
    finally:
        db.close()


def get_pending_leave_count():
    """Return count of pending leave requests."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM leave_requests WHERE status = 'PENDING'")
            return cur.fetchone()['cnt']
    finally:
        db.close()


def get_leaves_by_employee(employee_id: int, limit: int = 10):
    """Return leave requests for an employee, ordered by date desc, limited."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT * FROM leave_requests
                   WHERE employee_id = %s
                   ORDER BY date_of_leave DESC
                   LIMIT %s""",
                (employee_id, limit)
            )
            return cur.fetchall()
    finally:
        db.close()


def approve_leave(leave_id: int):
    """Set leave status to APPROVED."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                "UPDATE leave_requests SET status = 'APPROVED' WHERE id = %s",
                (leave_id,)
            )
    finally:
        db.close()


def delete_leave_request(leave_id: int):
    """Delete a leave request."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                "DELETE FROM leave_requests WHERE id = %s",
                (leave_id,)
            )
    finally:
        db.close()


def reject_leave(leave_id: int):
    """Set leave status to REJECTED."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                "UPDATE leave_requests SET status = 'REJECTED' WHERE id = %s",
                (leave_id,)
            )
    finally:
        db.close()


def delete_transaction(transaction_id: int):
    """Delete a transaction by ID."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("DELETE FROM transactions WHERE id = %s", (transaction_id,))
    finally:
        db.close()


def update_user(user_id: int, data: dict):
    """Update employee details in the database."""
    db = get_db()
    try:
        with db.cursor() as cur:
            if 'password_hash' in data:
                cur.execute(
                    """UPDATE users SET
                        name = %s, email = %s, salary = %s, team_type = %s,
                        target_multiplier = %s, commission_rate = %s, password = %s
                       WHERE id = %s""",
                    (data['name'], data['email'], data['salary'], data['team_type'],
                     data['target_multiplier'], data['commission_rate'], data['password_hash'], user_id)
                )
            else:
                cur.execute(
                    """UPDATE users SET
                        name = %s, email = %s, salary = %s, team_type = %s,
                        target_multiplier = %s, commission_rate = %s
                       WHERE id = %s""",
                    (data['name'], data['email'], data['salary'], data['team_type'],
                     data['target_multiplier'], data['commission_rate'], user_id)
                )
    finally:
        db.close()




def update_user_status(user_id: int, is_active: int):
    """Update active/suspended status for a user (1 = Active, 0 = Suspended)."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("UPDATE users SET is_active = %s WHERE id = %s", (is_active, user_id))
    finally:
        db.close()
def update_user_password(user_id: int, password_hash: str):
    """Update password hash for a specific user."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("UPDATE users SET password = %s WHERE id = %s", (password_hash, user_id))
    finally:
        db.close()


def update_admin_profile(user_id: int, name: str, email: str):
    """Update an admin user's name and email."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("UPDATE users SET name = %s, email = %s WHERE id = %s", (name, email, user_id))
    finally:
        db.close()


def delete_user(user_id: int):
    """Delete a user and all their associated records (leaves, transactions, commissions, payouts, advances)."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("DELETE FROM leave_requests WHERE employee_id = %s", (user_id,))
            cur.execute("DELETE FROM commission_payouts WHERE employee_id = %s", (user_id,))
            cur.execute("DELETE FROM advances WHERE employee_id = %s", (user_id,))
            cur.execute("DELETE FROM transactions WHERE employee_id = %s", (user_id,))
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
    finally:
        db.close()


def get_transaction_by_id(txn_id: int):
    """Fetch transaction by ID."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT * FROM transactions WHERE id = %s", (txn_id,))
            return cur.fetchone()
    finally:
        db.close()


def get_employee_transactions_for_quarter(employee_id: int, quarter: int, fy_year: int):
    """Return all transactions for an employee in a given FY quarter."""
    from commission import get_quarter_months
    months = get_quarter_months(quarter)
    
    db = get_db()
    try:
        with db.cursor() as cur:
            txns = []
            for m in months:
                cal_year = fy_year + 1 if m <= 3 else fy_year
                cur.execute(
                    """SELECT * FROM transactions
                       WHERE employee_id = %s AND month = %s AND year = %s""",
                    (employee_id, m, cal_year)
                )
                txns.extend(cur.fetchall())
            return txns
    finally:
        db.close()


def get_employee_fy_spillover_summary(employee_id: int, fy_year: int):
    """Calculate quarterly business, targets, spillover adjustments, and effective factors for an FY.

    Returns a list of dicts for Q1, Q2, Q3, Q4 with raw & adjusted performance.
    """
    employee = get_user_by_id(employee_id)
    if not employee or employee['role'] != 'EMPLOYEE':
        return []

    salary = employee['salary']
    multiplier = employee['target_multiplier']
    from commission import get_quarterly_target
    q_target = get_quarterly_target(salary, target_multiplier=multiplier)

    # 1. Fetch raw business for Q1, Q2, Q3, Q4 of this FY
    quarters_data = []
    for q in range(1, 5):
        txns = get_employee_transactions_for_quarter(employee_id, q, fy_year)
        raw_b = sum(t['cityscope_commission'] for t in txns)
        raw_pct = (raw_b / q_target * 100.0) if q_target > 0 else 100.0
        deficit = max(0.0, q_target - raw_b) if q_target > 0 else 0.0
        surplus = max(0.0, raw_b - q_target) if q_target > 0 else 0.0
        
        quarters_data.append({
            'q': q,
            'txns': txns,
            'target': q_target,
            'raw_business': raw_b,
            'raw_pct': round(raw_pct, 1),
            'rem_deficit': deficit,
            'rem_surplus': surplus,
            'spillover_received': 0.0,
            'spillover_given': 0.0,
        })

    # 2. Spillover Algorithm: Surplus from later quarters fills deficit of earlier quarters (closest preceding deficit first)
    for i in range(4):
        if quarters_data[i]['rem_surplus'] > 0:
            avail_surplus = quarters_data[i]['rem_surplus']
            for j in range(i - 1, -1, -1):
                if quarters_data[j]['rem_deficit'] > 0 and avail_surplus > 0:
                    transfer = min(avail_surplus, quarters_data[j]['rem_deficit'])
                    quarters_data[j]['spillover_received'] += transfer
                    quarters_data[j]['rem_deficit'] -= transfer
                    quarters_data[i]['spillover_given'] += transfer
                    avail_surplus -= transfer
            quarters_data[i]['rem_surplus'] = avail_surplus

    # 3. Calculate final adjusted totals & effective factor
    summary = []
    for qd in quarters_data:
        adj_b = qd['raw_business'] + qd['spillover_received'] - qd['spillover_given']
        adj_pct = (adj_b / qd['target'] * 100.0) if qd['target'] > 0 else 100.0
        
        if adj_pct >= 95.0:
            factor = 1.0
        else:
            factor = max(0.05, round(adj_pct / 100.0, 4))
            
        summary.append({
            'q': qd['q'],
            'target': qd['target'],
            'raw_business': qd['raw_business'],
            'raw_pct': qd['raw_pct'],
            'spillover_received': qd['spillover_received'],
            'spillover_given': qd['spillover_given'],
            'adjusted_business': adj_b,
            'adjusted_pct': round(adj_pct, 1),
            'factor': factor,
            'txns': qd['txns']
        })

    return summary


def recalculate_employee_quarterly_commissions(employee_id: int, quarter: int, fy_year: int):
    """Recalculate employee commission for all 4 quarters of an FY with spillover adjustment."""
    employee = get_user_by_id(employee_id)
    if not employee or employee['role'] != 'EMPLOYEE':
        return

    commission_rate = employee['commission_rate']
    summary = get_employee_fy_spillover_summary(employee_id, fy_year)

    from commission import calculate_commission
    db = get_db()
    try:
        with db.cursor() as cur:
            for qd in summary:
                factor = qd['factor']
                for t in qd['txns']:
                    new_net_comm, new_emp_commission = calculate_commission(
                        buyer_amount=t.get('buyer_commission_received', 0),
                        buyer_gst_applied=bool(t.get('buyer_gst_applied', False)),
                        seller_amount=t.get('seller_commission_received', 0),
                        seller_gst_applied=bool(t.get('seller_gst_applied', False)),
                        commission_rate=commission_rate,
                        factor=factor
                    )
                    cur.execute(
                        "UPDATE transactions SET net_commission = %s, employee_commission = %s WHERE id = %s",
                        (new_net_comm, new_emp_commission, t['id'])
                    )
    finally:
        db.close()


def save_transaction_payments(transaction_id: int, party: str, amounts: list, dates: list):
    """Save payment installments for a specific transaction and party (BUYER or SELLER)."""
    db = get_db()
    try:
        with db.cursor() as cur:
            # Delete old installments
            cur.execute(
                "DELETE FROM commission_payments WHERE transaction_id = %s AND party = %s",
                (transaction_id, party)
            )
            # Insert new ones
            for amt_str, date_str in zip(amounts, dates):
                if not amt_str or not date_str:
                    continue
                try:
                    amount = float(amt_str)
                    if amount <= 0:
                        continue
                except ValueError:
                    continue
                cur.execute(
                    """INSERT INTO commission_payments (transaction_id, party, amount, payment_date)
                       VALUES (%s, %s, %s, %s)""",
                    (transaction_id, party, amount, date_str)
                )
    finally:
        db.close()


def get_transaction_payments_dict():
    """Fetch all payments and group them by transaction_id in a dictionary format."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT * FROM commission_payments ORDER BY payment_date ASC")
            rows = cur.fetchall()
            payments_dict = {}
            for r in rows:
                txn_id = r['transaction_id']
                party = r['party']
                if txn_id not in payments_dict:
                    payments_dict[txn_id] = {'BUYER': [], 'SELLER': []}
                # Format payment date as string YYYY-MM-DD
                payment_date_str = r['payment_date'].strftime('%Y-%m-%d') if r['payment_date'] else ''
                payments_dict[txn_id][party].append({
                    'id': r['id'],
                    'amount': r['amount'],
                    'payment_date': payment_date_str
                })
            return payments_dict
    finally:
        db.close()


def settle_transaction(transaction_id: int):
    """Set payment_status to DONE without changing received amounts."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                "UPDATE transactions SET payment_status = 'DONE' WHERE id = %s",
                (transaction_id,)
            )
    finally:
        db.close()


# ========================= COMMISSION PAYOUTS ================================

def mark_employee_commission_paid(transaction_id: int, employee_id: int, amount: float, paid_date: str, notes: str = None):
    """Record that Cityscope paid the employee their commission for a transaction."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO commission_payouts (transaction_id, employee_id, amount, paid_date, notes)
                   VALUES (%s, %s, %s, %s, %s)""",
                (transaction_id, employee_id, amount, paid_date, notes)
            )
            cur.execute(
                "UPDATE transactions SET emp_payout_status = 'PAID' WHERE id = %s",
                (transaction_id,)
            )
    finally:
        db.close()


def mark_employee_commission_unpaid(transaction_id: int):
    """Revert employee payout — delete payout record and set status back to UNPAID."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                "DELETE FROM commission_payouts WHERE transaction_id = %s",
                (transaction_id,)
            )
            cur.execute(
                "UPDATE transactions SET emp_payout_status = 'UNPAID' WHERE id = %s",
                (transaction_id,)
            )
    finally:
        db.close()


def get_employee_payout_summary(employee_id: int):
    """Return payout totals for an employee: total earned, total paid out, total unpaid."""
    db = get_db()
    try:
        with db.cursor() as cur:
            # Total earned commission
            cur.execute(
                """SELECT COALESCE(SUM(employee_commission), 0) AS total_earned
                   FROM transactions WHERE employee_id = %s""",
                (employee_id,)
            )
            total_earned = cur.fetchone()['total_earned']

            # Total paid out
            cur.execute(
                """SELECT COALESCE(SUM(employee_commission), 0) AS total_paid
                   FROM transactions WHERE employee_id = %s AND emp_payout_status = 'PAID'""",
                (employee_id,)
            )
            total_paid = cur.fetchone()['total_paid']

            # Total unpaid
            cur.execute(
                """SELECT COALESCE(SUM(employee_commission), 0) AS total_unpaid
                   FROM transactions WHERE employee_id = %s AND emp_payout_status = 'UNPAID'""",
                (employee_id,)
            )
            total_unpaid = cur.fetchone()['total_unpaid']

            return {
                'total_earned': total_earned,
                'total_paid': total_paid,
                'total_unpaid': total_unpaid,
            }
    finally:
        db.close()


def get_payouts_by_employee(employee_id: int):
    """Return all payout records for an employee, ordered by date desc."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT cp.*, t.property_name, t.property_id
                   FROM commission_payouts cp
                   JOIN transactions t ON cp.transaction_id = t.id
                   WHERE cp.employee_id = %s
                   ORDER BY cp.paid_date DESC""",
                (employee_id,)
            )
            return cur.fetchall()
    finally:
        db.close()


# ========================= ADVANCES ==========================================

def create_advance(employee_id: int, advance_type: str, amount: float, advance_date: str, reason: str = None):
    """Record a salary or commission advance given to an employee."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO advances (employee_id, advance_type, amount, advance_date, reason)
                   VALUES (%s, %s, %s, %s, %s)""",
                (employee_id, advance_type, amount, advance_date, reason)
            )
            return cur.lastrowid
    finally:
        db.close()


def get_advances_by_employee(employee_id: int):
    """Return all advances for an employee, ordered by date desc."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT * FROM advances
                   WHERE employee_id = %s
                   ORDER BY advance_date DESC""",
                (employee_id,)
            )
            return cur.fetchall()
    finally:
        db.close()


def get_all_advances():
    """Return all advances with employee name, ordered by date desc."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT a.*, u.name AS employee_name
                   FROM advances a
                   JOIN users u ON a.employee_id = u.id
                   ORDER BY a.advance_date DESC"""
            )
            return cur.fetchall()
    finally:
        db.close()


def settle_advance(advance_id: int):
    """Mark an advance as settled."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                "UPDATE advances SET status = 'SETTLED' WHERE id = %s",
                (advance_id,)
            )
    finally:
        db.close()


def delete_advance(advance_id: int):
    """Delete an advance record."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("DELETE FROM advances WHERE id = %s", (advance_id,))
    finally:
        db.close()


def get_active_advances_total(employee_id: int) -> float:
    """Return sum of active (unsettled) advances for an employee."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """SELECT COALESCE(SUM(amount), 0) AS total
                   FROM advances WHERE employee_id = %s AND status = 'ACTIVE'""",
                (employee_id,)
            )
            return cur.fetchone()['total']
    finally:
        db.close()


def get_advance_by_id(advance_id: int):
    """Fetch an advance by ID."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT * FROM advances WHERE id = %s", (advance_id,))
            return cur.fetchone()
    finally:
        db.close()


# ============================= AUDIT LOGS ================================

def log_audit(actor_id: Optional[int], actor_name: str, action: str,
              entity_type: str, entity_id: Optional[int], summary: str,
              details: Optional[str] = None, ip_address: Optional[str] = None):
    """Insert an audit log entry. Failsafe so primary action never crashes if table missing."""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """INSERT INTO audit_logs
                   (actor_id, actor_name, action, entity_type, entity_id, summary, details, ip_address)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (actor_id, (actor_name or 'System')[:255], action[:100], entity_type[:50],
                 entity_id, summary[:500], details, (ip_address or '')[:64] or None)
            )
    except Exception as e:
        print(f"[AuditLog] Failed to record audit event: {e}")
    finally:
        db.close()


def get_audit_logs(action_filter: str = '', entity_filter: str = '',
                   search: str = '', limit: int = 200):
    """Fetch audit log entries with optional filters."""
    db = get_db()
    try:
        with db.cursor() as cur:
            clauses = []
            params = []
            if action_filter:
                clauses.append("action = %s")
                params.append(action_filter)
            if entity_filter:
                clauses.append("entity_type = %s")
                params.append(entity_filter)
            if search:
                clauses.append("(summary LIKE %s OR actor_name LIKE %s OR details LIKE %s)")
                like = f"%{search}%"
                params.extend([like, like, like])
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            params.append(int(limit))
            cur.execute(
                f"SELECT * FROM audit_logs {where} ORDER BY created_at DESC, id DESC LIMIT %s",
                tuple(params)
            )
            return cur.fetchall()
    except Exception:
        return []
    finally:
        db.close()


# ============================= ANALYTICS =================================

def _analytics_period_clause(timeline: str):
    """Return (where_sql, params, months_limit, label) for dashboard chart timeline."""
    from datetime import datetime
    from commission import get_quarter, get_fy_year, get_quarter_months, MONTH_NAMES
    now = datetime.now()
    t = (timeline or '6m').lower()
    if t == 'this_month':
        return "t.month = %s AND t.year = %s", (now.month, now.year), 1, f"{MONTH_NAMES[now.month]} {now.year}"
    if t == '3m':
        return "", (), 3, "Last 3 Months"
    if t == 'this_quarter':
        q = get_quarter(now.month)
        return "t.quarter = %s AND t.year = %s", (q, now.year), 3, f"Q{q} {now.year}"
    if t == 'this_fy':
        fy = get_fy_year(now.month, now.year)
        return "((t.year = %s AND t.month >= 4) OR (t.year = %s AND t.month <= 3))", (fy, fy + 1), 12, f"FY {fy}-{str(fy+1)[-2:]}"
    if t == 'all':
        return "", (), 24, "All Time"
    return "", (), 6, "Last 6 Months"


def get_monthly_analytics(months_back: int = 6, timeline: str = None):
    """Return monthly net_commission, employee_commission, and deal counts for charts."""
    where_sql, params, limit_m, _ = _analytics_period_clause(timeline) if timeline else ("", (), months_back, "")
    where_clause = f"WHERE {where_sql}" if where_sql else ""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                f"""SELECT t.year, t.month,
                          COUNT(*) AS deal_count,
                          COALESCE(SUM(t.net_commission), 0) AS total_net,
                          COALESCE(SUM(t.employee_commission), 0) AS total_emp_comm
                   FROM transactions t
                   {where_clause}
                   GROUP BY t.year, t.month
                   ORDER BY t.year DESC, t.month DESC
                   LIMIT %s""",
                params + (int(limit_m),),
            )
            rows = cur.fetchall()
            return list(reversed(rows))
    finally:
        db.close()


def get_deal_status_breakdown(timeline: str = None):
    """Return counts and sums grouped by payment_status."""
    where_sql, params, limit_m, _ = _analytics_period_clause(timeline) if timeline else ("", (), 6, "")
    if timeline in ('3m', '6m') and not where_sql:
        where_sql = "t.transaction_date >= DATE_SUB(CURDATE(), INTERVAL %s MONTH)"
        params = (limit_m,)
    where_clause = f"WHERE {where_sql}" if where_sql else ""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                f"""SELECT t.payment_status,
                          COUNT(*) AS cnt,
                          COALESCE(SUM(t.net_commission), 0) AS total_net
                   FROM transactions t
                   {where_clause}
                   GROUP BY t.payment_status""",
                params,
            )
            return cur.fetchall()
    finally:
        db.close()


def get_top_performers_chart(limit: int = 6, timeline: str = None):
    """Return top employees by total net commission."""
    where_sql, params, limit_m, _ = _analytics_period_clause(timeline) if timeline else ("", (), 6, "")
    if timeline in ('3m', '6m') and not where_sql:
        where_sql = "t.transaction_date >= DATE_SUB(CURDATE(), INTERVAL %s MONTH)"
        params = (limit_m,)
    join_extra = f" AND {where_sql}" if where_sql else ""
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                f"""SELECT u.id, u.name,
                          COUNT(t.id) AS deal_count,
                          COALESCE(SUM(t.net_commission), 0) AS total_net,
                          COALESCE(SUM(t.employee_commission), 0) AS total_emp_comm
                   FROM users u
                   LEFT JOIN transactions t ON t.employee_id = u.id{join_extra}
                   WHERE u.role = 'EMPLOYEE' AND u.is_active = 1
                     AND (u.team_type IS NULL OR u.team_type != 'ADMIN_STAFF')
                   GROUP BY u.id, u.name
                   ORDER BY total_net DESC
                   LIMIT %s""",
                params + (int(limit),),
            )
            return cur.fetchall()
    finally:
        db.close()
