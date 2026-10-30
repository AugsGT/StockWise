# Deployment and operation

For one store on one machine or a small local network. Do not use `manage.py runserver` in production.

## 1. Prepare

Follow the setup in `README.md` steps 1 to 5, with:

- `DJANGO_DEBUG=false`
- `DJANGO_ALLOWED_HOSTS` set to the names people will type
- a new `DJANGO_SECRET_KEY`

Keep the owner password out of the environment of the running service. It is needed only while migrating.

## 2. Release steps

```powershell
uv sync --locked --no-dev
```

```powershell
uv run python manage.py migrate --settings=config.settings_owner
```

```powershell
uv run python manage.py collectstatic --noinput
```

```powershell
uv run --no-dev waitress-serve --listen=127.0.0.1:8000 config.wsgi:application
```

`--no-dev` leaves out the test tools. Add it to every `uv run` on a production machine, because a plain `uv run` installs them again. Training on the public dataset (`docs/evaluation/AI_EVALUATION_RESULTS.md` section 3) needs `pyarrow`, which is one of them: do that on a development machine.

Run the last command under a service manager so it restarts after a reboot (Windows Task Scheduler "at start-up", NSSM, or systemd on Linux). No service definition is included.

## 3. Access from other machines

Serve over HTTPS through a reverse proxy (for example Caddy, nginx or IIS) that forwards to `127.0.0.1:8000`, then set `DJANGO_HTTPS=true`, `DJANGO_BEHIND_PROXY=true` and `DJANGO_CSRF_TRUSTED_ORIGINS`. The proxy must overwrite `X-Forwarded-Proto`. Passwords must not cross a network over plain HTTP. No proxy configuration is included or tested.

Check the settings:

```powershell
uv run --no-dev python manage.py check --deploy
```

With `DJANGO_HTTPS=true`, two warnings remain (W005 and W021): HSTS is not extended to subdomains or preloaded. Turn those on only if every subdomain of your name is served over HTTPS.

## 4. Scheduled jobs

| Command | When | Purpose |
|---|---|---|
| `manage.py check_expiry` | Daily, before opening | Expiry alerts |
| `manage.py reconcile_stock` | Daily | Compares balances with the movement history and reports differences |
| `manage.py build_daily_stats` | Daily, after midnight | Daily sales figures |
| `manage.py generate_forecasts` | Daily, after `build_daily_stats` | Forecasts from the active model, if there is one |
| `manage.py train_forecast` | Weekly | Retrains and evaluates; activates only a model that passes. Needs 182 days of history. |

Run each as `uv run python manage.py <command>` from the project folder with Windows Task Scheduler or cron. Each is safe to run again. The dashboard shows when each last ran and whether it failed.

## 5. Backups

Back up the database daily to another disk or machine. The owner role can read everything:

```powershell
& 'C:\Program Files\PostgreSQL\17\bin\pg_dump.exe' -h localhost -U store_owner -d store -F c -f backups\store.dump
```

Restore into an empty database created by `db/setup_roles.sql`:

```powershell
& 'C:\Program Files\PostgreSQL\17\bin\pg_restore.exe' -h localhost -U store_owner -d store --exit-on-error backups\store.dump
```

Practise a restore before relying on backups. Back up `.env` separately and securely.

## 6. Updating

Take a backup, stop the service, get the new code, run the release steps, start the service. Migrations are forward-only in practice: to go back, restore the backup.

## 7. Monitoring

- Application messages go to standard output; capture them with the service manager.
- `reconcile_stock` and failed jobs should be looked at the same day.
- The audit log page shows who changed what.
