# COREBOUND — Seven workflow enhancements

This project keeps the existing Flask + SQLite structure and adds: automatic territory/team assignment, auditable report status history, severity-based deadlines and overdue alerts, progress notes with optional image evidence, before/after repair photos, Super Admin report analytics, and expanded account filters.

## Local laptop setup
1. Use Python 3.10+ and open a terminal in the folder containing `app.py`.
2. Create and activate a virtual environment: `python -m venv .venv` then activate it (`.venv\Scripts\activate` on Windows, or `source .venv/bin/activate` on macOS/Linux).
3. Install dependencies: `python -m pip install -r requirements.txt`.
4. Copy `.env.example` to `.env` and enter your own credentials. Do not share or commit `.env`.
5. In Brevo, generate a **new API key** (revoke the previously exposed key), register and verify the sender email, then enter the new key and verified sender address in `.env`.
6. Add your Google reCAPTCHA v2 site key and secret key to `.env` if CAPTCHA is enabled for your local login/registration pages. Register `localhost` (and `127.0.0.1` if required) in the reCAPTCHA settings.
7. Keep your existing `database.db` beside `app.py`; the app applies its safe schema updates at startup. Back it up before testing.
8. Start COREBOUND with `python app.py`, then open `http://127.0.0.1:5000` in your browser.
9. Test Brevo from a second terminal in the same activated environment: `flask --app app test-brevo --to your-own-email@example.com`.

Brevo sends through its transactional email API at `https://api.brevo.com/v3/smtp/email`. The sender address must be registered/verified in Brevo. A successful API response means Brevo accepted the request; it does not by itself guarantee inbox delivery.

## Feature behavior
- Routing uses the department's territory, assigns the territory leader and least-loaded active team member when available. If no member exists, it alerts the leader and leaves the report ready for manual assignment.
- Default due times: urgent 1 day, high 3 days, medium 7 days, low 14 days.
- Overdue alerts are sent once per report to the reporter and assigned team users when dashboards are opened.
- Evidence uploads accept PNG/JPEG/WEBP up to 5 MB.
- Admin dashboard analytics are embedded on the existing dashboard; no extra Super Admin page is added.

Back up your database before deploying. Run the test suite below before production use.


## Testing
Run `python -m unittest discover -s tests -v` if the test suite is present. A full browser QA pass should be completed in the local target environment before relying on the system.


## Original visual assets
The package does not contain your original campus image/logo files. Copy `static/campus-background.jpg` (and any `static/LOGO.png` or `static/LNU.png` used by your original installation) from your existing project into the matching `static/` paths to preserve the original branding.
