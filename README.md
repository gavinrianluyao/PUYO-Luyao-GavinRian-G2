# PUYO

PUYO is a Django application with student and owner accounts, role-specific
dashboards, and private profile management. Students and boarding house owners
can register through separate public signup forms.

## Deployment

**Live application:** [https://puyo-xynv.onrender.com/](https://puyo-xynv.onrender.com/)

### Test accounts

These are demo-only credentials for testing the deployed application. Do not
reuse these passwords for personal accounts.

| Role | Username | Test password |
| --- | --- | --- |
| Owner | `testowner` | `OwnerPass123!` |
| Student | `billstudent` | `StudentPass123!` |

### Render deployment steps

1. Connect the GitHub repository to Render and deploy the `main` branch using
   the checked-in `render.yaml`.
2. Use a hosted PostgreSQL database and set `DATABASE_URL` in the Render
   environment. The database URL is not stored in the repository.
3. Keep `DEBUG=False`. Render generates `SECRET_KEY`; set `ALLOWED_HOSTS` to
   `puyo-xynv.onrender.com` and `CSRF_TRUSTED_ORIGINS` to
   `https://puyo-xynv.onrender.com`.
4. Render builds the app with
   `pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate`.
5. Render starts the production app with
   `gunicorn PUYO.wsgi:application`.

## Setup

Install dependencies:

```powershell
python -m pip install -r requirements.txt
```

Create a `.env` file in the repository root (next to `manage.py`) and set a
Django secret key and your Supabase PostgreSQL connection string:

```env
SECRET_KEY=<generated-secret>
DATABASE_URL=postgresql://postgres:<password>@<host>:5432/postgres
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
```

Generate a key with
`python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`.
Use the connection string provided by Supabase, replacing the placeholders with
your project values. Keep `.env` private; it is ignored by Git. The app loads
this file and requires SSL for `DATABASE_URL` connections. If `DATABASE_URL` is
not set, it uses the `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`,
`POSTGRES_HOST`, and `POSTGRES_PORT` variables for a local PostgreSQL server.
For deployment, set `DEBUG=False` and provide the exact hostnames in
`ALLOWED_HOSTS`. With debugging disabled, Django serves the branded
`templates/404.html` and `templates/500.html` error pages; do not enable debug
mode in production.

Then apply migrations and start the development server:

```powershell
python manage.py migrate
python manage.py runserver
```

## Payment reminders

In-app reminders work by default. To create reminders independently of page
visits, schedule this command to run once daily:

```powershell
python manage.py process_payment_reminders
```

Payment reminders are in-app only. No email or SMS credentials or providers
are required.

## Recurring billing

Schedule this command to run once daily to generate rent bills for the current
calendar month:

```powershell
python manage.py generate_recurring_bills
```

For each active tenancy without an overlapping rent bill, the command creates
a bill for the current month using its agreed monthly rent. If the tenancy
starts during the current month, the bill covers the start date through
month-end and charges the full monthly rent. Bills are due five days after the
billing period starts. An existing rent bill that overlaps the period,
including a void bill, prevents automatic recreation; zero-rent tenancies are
skipped and reported. The command does not backfill past months or add utility
charges.

Create an administrator with `python manage.py createsuperuser`. Use the Django
admin site for site administration and account management.

## Tests

The test settings use an in-memory SQLite database only for automated tests;
the application settings continue to use PostgreSQL.

```powershell
python manage.py test --settings=PUYO.test_settings
```
