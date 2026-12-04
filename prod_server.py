"""
Cityscope Accounts — Production WSGI Server for Windows
Runs the Flask application using Waitress (multi-threaded, production-grade).
"""

import os
from waitress import serve
from app import app
import notifications
import seed

if __name__ == '__main__':
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', 5000))
    threads = int(os.environ.get('THREADS', 6))
    try:
        seed.run_seed()
    except Exception as e:
        print(f"Warning: seed check skipped: {e}")
    notifications.start_daily_leave_scheduler()
    notifications.start_whatsapp_reply_listener()
    print(f"Starting Cityscope Accounts Production Server on http://{host}:{port} with {threads} worker threads...")
    serve(app, host=host, port=port, threads=threads)
