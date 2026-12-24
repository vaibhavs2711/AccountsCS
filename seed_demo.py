"""
Cityscope Accounts — Demo / Showcase Data Seeder
Populates realistic multi-month transactions, employees, advances, leaves, and audit logs
for showcase and visual verification. Idempotent: safe to run multiple times.
"""

from datetime import datetime, timedelta
import models
from auth import hash_password
from commission import get_quarter, calculate_commission


DEMO_EMPLOYEES = [
    ("Aarav Sharma", "aarav.demo@cityscope.in", "CORE_TEAM", 45000, 10.0, 0.30),
    ("Priya Patel", "priya.demo@cityscope.in", "CORE_TEAM", 40000, 10.0, 0.30),
    ("Rohan Mehta", "rohan.demo@cityscope.in", "NORMAL_TEAM", 30000, 7.0, 0.20),
    ("Sneha Nair", "sneha.demo@cityscope.in", "RENT_TEAM", 25000, 5.0, 0.20),
]

DEMO_PROPERTIES = [
    ("CSID-2601", "Skyline Residences 4BHK", 18500000, 120000, 95000, True, False, "DONE", "PAID"),
    ("CSID-2602", "Emerald Greens Villa", 24000000, 150000, 150000, True, True, "DONE", "UNPAID"),
    ("CSID-2603", "Metro Business Hub Suite", 9500000, 65000, 55000, False, True, "PARTIAL", "UNPAID"),
    ("CSID-2604", "Oakwood Terraces 3BHK", 11200000, 75000, 70000, True, False, "DONE", "PAID"),
    ("CSID-2605", "Silverline Commercial Plot", 31000000, 180000, 160000, True, True, "PENDING", "UNPAID"),
    ("CSID-2606", "Palm Grove Penthouse", 16000000, 110000, 90000, False, False, "DONE", "PAID"),
    ("CSID-2607", "Horizon Tech Park Floor", 14500000, 90000, 85000, True, False, "PARTIAL", "UNPAID"),
    ("CSID-2608", "Lakeview Heights 2BHK", 7200000, 45000, 40000, False, False, "DONE", "PAID"),
    ("CSID-2609", "Crestview Corporate Tower", 22000000, 140000, 125000, True, True, "DONE", "UNPAID"),
    ("CSID-2610", "Meadows Row House", 12800000, 85000, 75000, True, False, "PENDING", "UNPAID"),
    ("CSID-2611", "Sunridge Retail Arcade", 8800000, 55000, 50000, False, True, "DONE", "PAID"),
    ("CSID-2612", "Apex Residences 3BHK", 13500000, 95000, 80000, True, False, "DONE", "PAID"),
]


def run_demo_seed():
    db = models.get_db()
    emp_ids = []
    try:
        with db.cursor() as cur:
            # 1. Ensure demo employees exist
            pw_hash = hash_password("Demo@1234")
            for name, email, team, salary, mult, rate in DEMO_EMPLOYEES:
                cur.execute("SELECT id FROM users WHERE email = %s", (email,))
                row = cur.fetchone()
                if row:
                    emp_ids.append((row['id'], name, team, rate))
                else:
                    cur.execute(
                        """INSERT INTO users
                           (name, email, password, role, team_type, salary, target_multiplier, commission_rate, is_active)
                           VALUES (%s, %s, %s, 'EMPLOYEE', %s, %s, %s, %s, 1)""",
                        (name, email, pw_hash, team, salary, mult, rate),
                    )
                    emp_ids.append((cur.lastrowid, name, team, rate))

            # 2. Insert demo transactions across the last 6 months (skip if property_id already exists)
            now = datetime.now()
            inserted_tx = 0
            for idx, (pid, pname, basic_price, b_amt, s_amt, b_gst, s_gst, pay_status, emp_status) in enumerate(DEMO_PROPERTIES):
                cur.execute("SELECT id FROM transactions WHERE property_id = %s", (pid,))
                if cur.fetchone():
                    continue

                emp_id, emp_name, team, rate = emp_ids[idx % len(emp_ids)]
                months_ago = idx % 6
                # Compute target month/year safely
                m_total = (now.year * 12 + (now.month - 1)) - months_ago
                tx_year = m_total // 12
                tx_month = (m_total % 12) + 1
                tx_day = min(22, 5 + (idx * 2) % 20)
                tx_dt = datetime(tx_year, tx_month, tx_day, 11, 30)
                tx_quarter = get_quarter(tx_month)

                net_comm, emp_comm = calculate_commission(b_amt, b_gst, s_amt, s_gst, team_type=team, commission_rate=rate)
                b_recv = b_amt if pay_status == 'DONE' else (b_amt if pay_status == 'PARTIAL' else 0)
                s_recv = s_amt if pay_status == 'DONE' else 0

                cur.execute(
                    """INSERT INTO transactions
                       (property_id, property_name, basic_price, cityscope_commission,
                        buyer_commission_amount, buyer_commission_received,
                        seller_commission_amount, seller_commission_received,
                        buyer_gst_applied, seller_gst_applied, gst_applied,
                        buyer_name, seller_name, net_commission, employee_commission,
                        payment_status, emp_payout_status, transaction_date,
                        month, year, quarter, employee_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        pid, pname, basic_price, b_amt + s_amt,
                        b_amt, b_recv, s_amt, s_recv,
                        int(b_gst), int(s_gst), int(b_gst or s_gst),
                        f"Buyer {idx+1}", f"Seller {idx+1}", net_comm, emp_comm,
                        pay_status, emp_status, tx_dt,
                        tx_month, tx_year, tx_quarter, emp_id,
                    ),
                )
                inserted_tx += 1

            # 3. Sample advances if none exist for demo employees
            for emp_id, emp_name, _, _ in emp_ids[:2]:
                cur.execute("SELECT COUNT(*) AS cnt FROM advances WHERE employee_id = %s", (emp_id,))
                if cur.fetchone()['cnt'] == 0:
                    cur.execute(
                        """INSERT INTO advances (employee_id, advance_type, amount, advance_date, reason, status)
                           VALUES (%s, 'COMMISSION', %s, %s, %s, 'ACTIVE')""",
                        (emp_id, 25000, (now - timedelta(days=12)).strftime('%Y-%m-%d'), 'Advance against upcoming Q3 settlement'),
                    )

            # 4. Sample leave requests if none exist for demo employees
            for i, (emp_id, emp_name, _, _) in enumerate(emp_ids[:3]):
                cur.execute("SELECT COUNT(*) AS cnt FROM leave_requests WHERE employee_id = %s", (emp_id,))
                if cur.fetchone()['cnt'] == 0:
                    status = ['PENDING', 'APPROVED', 'APPROVED'][i]
                    cur.execute(
                        """INSERT INTO leave_requests (employee_id, date_of_leave, reason, status)
                           VALUES (%s, %s, %s, %s)""",
                        (emp_id, (now + timedelta(days=2 + i)).strftime('%Y-%m-%d'), 'Family commitment', status),
                    )

            # 5. Sample audit logs if table is empty
            cur.execute("SELECT COUNT(*) AS cnt FROM audit_logs")
            if cur.fetchone()['cnt'] == 0:
                sample_audits = [
                    (1, 'Admin', 'ADMIN_TRANSACTIONS_SAVE', 'transactions', None, 'Admin recorded deal CSID-2601 (Skyline Residences 4BHK)', 'amount=215000'),
                    (1, 'Admin', 'ADMIN_TRANSACTIONS_SETTLE', 'transactions', None, 'Admin marked CSID-2604 as DONE', 'status=DONE'),
                    (1, 'Admin', 'ADMIN_EMPLOYEE_ADVANCE', 'employee', emp_ids[0][0], f'Admin issued commission advance to {emp_ids[0][1]}', 'amount=25000'),
                ]
                for aid, aname, act, etype, eid, summ, det in sample_audits:
                    cur.execute(
                        """INSERT INTO audit_logs (actor_id, actor_name, action, entity_type, entity_id, summary, details)
                           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                        (aid, aname, act, etype, eid, summ, det),
                    )

            print(f"Demo seed complete: {len(emp_ids)} demo employees ensured, {inserted_tx} new demo transactions inserted.")
    finally:
        db.close()


if __name__ == '__main__':
    run_demo_seed()
