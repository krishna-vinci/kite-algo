# Getting started

[Documentation](README.md) / Getting started

Choose the smallest setup that answers your question.

| What you have | First useful result | What you need |
| --- | --- | --- |
| A computer and Python | Validate an ETF strategy and inspect the local draft | [SDK quick start](../README.md#quick-start), Python 3.9+, internet for installation |
| A running Kite Algo installation | See a current price in a run log | [Read-only starter](code-strategies.md#get-your-first-result), Practice account, working runner and market data |
| A fresh server | Open the dashboard and check service health | [Self-host the app](#self-host-the-app), Docker Compose, server access and Kite configuration |
| A source checkout | Run a focused test without a broker | [Development guide](development.md) |

## Try the ETF starter

The [quick start](../README.md#quick-start) creates a small project in an empty folder. **ETF** means exchange-traded fund. The [starter](../sdk/python/kite_algo_worker/templates/etf.py) compares the NIFTYBEES price with its 50-session average. It can enter or exit a simulated holding. It leaves an existing holding alone while the entry condition stays true.

1. Open `strategy.py`. Find `targets`, which calculates the desired holding, and `main`, which tells the runner when to evaluate it.
2. Read `schema.json` for allowed inputs and `params.json` for sample values. The example budget of ₹10,000 is a simulation input. The review file excludes local parameter values.
3. Open **Strategies → New strategy → Import from your computer**. Choose `strategy.kite.json`. Check the source and requested data and trade permissions. Save the new Practice version. Saving leaves it idle.
4. If you want to run the example, use a dedicated **Practice** setup with a simulated allocation. Supply `budget_inr` as a positive number, select the saved version and configure an NSE market-session schedule starting at the open. Check the setup and approval mode before enabling it. A schedule can continue on future trading days.
5. The first daily evaluation is due five minutes after the verified session opens. Check **Log** and the **Paper decision** report. With fewer than 50 available closes, the example has no target. A hold can also be the correct result.
6. If a request is waiting, check the environment, symbol, quantity and intended post-trade holding. Only approve a simulation you intended. Compare the resulting fills with the holdings and journal. Pause the schedule when finished. A pause prevents subsequent launches and leaves positions in place.

For an immediate result without trade permission, use the [one-time price check](code-strategies.md#get-your-first-result) instead. For options and monthly rotation, see the [starter comparison](algo-worker-sdk-guide.md#choose-a-starter).

## Self-host the app

Use a **fresh, private host** with Git, Docker Engine, Docker Compose v2 and Python 3.11 for the setup commands below. The server runs migrations on startup. The configuration publishes the app on port 13000 and the API on 18777. Restrict access before starting. Keep other installations and production data separate. [Access and recovery notes](operations/autonomy-access.md)

```sh
git clone --branch development https://github.com/krishna-vinci/kite-algo.git
cd kite-algo
docker compose version
umask 077
cp -n .env.example .env
```

### Configure authentication

Edit your local configuration privately. Keep generated secrets and broker credentials out of version control, strategy files and support requests.

| Setting | Purpose |
| --- | --- |
| `APP_JWT_SECRET` | Random application signing secret. Generate a separate value with `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`. |
| `APP_ADMIN_USERNAME` | Optional sign-in name. Defaults to `admin`. Set your password in the browser. |
| `DB_PASSWORD` | Set a unique database password **before** creating the database volume. |
| `KITE_API_KEY`, `KITE_API_SECRET` | Credentials for your Kite Connect application. The market runtime requires an API key at startup. |
| `KITE_USER_ID`, `KITE_PASSWORD`, `KITE_TOTP_KEY` | Used by the automated broker login. The TOTP seed is sensitive. Only configure on a host you control. |
| `HOSTED_SUPERVISOR_CREDENTIAL` | Separate random service credential for the optional hosted runner. The API and supervisor must agree. |

Leave the app password unset on a fresh install. Keep insecure development authentication disabled. Use a trusted local connection or HTTPS for sign-in.

### Start and verify

Choose **one** command for a fresh installation. The first brings up PostgreSQL, Redis, market data, the API and the frontend. The second adds the worker gateway and strategy supervisor. Use the second if you intend to run hosted Python code. Review [supervisor requirements](../compose.supervisor.yml) first. Only run trusted code.

```sh
# Core services
docker compose -f compose.yml up -d --build
```

```sh
# Core services plus hosted strategy execution
docker compose -f compose.yml -f compose.supervisor.yml up -d --build
```

Check from the host. When using the supervisor, include the same overlay flags in subsequent Compose commands.

```sh
docker compose -f compose.yml ps
curl -fsS http://localhost:18777/api/health/ready
curl -fsS http://localhost:18780/healthz
```

### Set your app password

Open [the app](http://localhost:13000). On a new installation, **Set up Kite Algo** asks for a one-time code. To prove you control the server, run this there.

```sh
docker compose exec finance-app python -m backend.app.admin_setup
```

Paste the code into the browser. Choose a password of at least 12 characters, repeat it and select **Set password and log in**. Each code works once for 15 minutes. Running the command again replaces any unused code. Keep it private.

**Upgrading an existing server?** Sign in as usual. Open **Settings → Password** and enter your current and new passwords. Future logins use the password saved by the app. Other sessions must sign in again. This leaves your Kite account unchanged. Back up the database before upgrades. Once you set a password, the migration refuses to drop it during a downgrade.

### Optional services

For chat, add [compose.assistant.yml](../compose.assistant.yml) to your chosen Compose command. Provide the same random `KITE_ASSISTANT_SECRET` of at least 32 characters to the API and frontend, a private `KITE_OPENCODE_GO_KEY` for the frontend and `KITE_ASSISTANT_NEWSY_FILE` pointing to a private Newsy client configuration. The [news reader](../backend/assistant/newsy.py) expects a JSON object with `url` ending in `:8766/mcp` and `http_headers.Authorization`. It uses the same host's API on port 8765. Watches, memory, external memory sharing and phone delivery each require explicit configuration. See the [assistant guide](guides/assistant.md).

Alerts run inside the API by default. Keep one sender. Review [the worker overlay](../compose.worker.yml) before choosing a separate worker.

### Check the data

Check the broker session and the age of a quote during market hours. A healthy HTTP endpoint alone cannot establish that quotes are fresh or strategies can trade.

### Troubleshooting

| Symptom | First check |
| --- | --- |
| Command unavailable | Activate the same Python environment used to install the SDK. |
| API never becomes ready | Check database readiness and migration output with `docker compose -f compose.yml logs --tail=60 finance-app`. Redact credentials before sharing logs. |
| Login fails | Check the username and app secret. For first setup, generate a fresh code on the correct server. The code cannot reset an existing password. |
| A job stays queued | Check the runner and gateway in the supervisor overlay and the shared service credential. Avoid launching a duplicate. |
| Quotes are missing | Check trading hours, the session, the market runtime and the exchange prefix, such as `NSE:`. |
| Nothing traded | Inspect the decision, pending approval and current holdings before retrying. An unchanged target needs no order. |

Before an upgrade, read the [backup and restore runbook](runbooks/backup-restore.md). Before live operation, review the [operator runbooks](runbooks/README.md) and [qualification criteria](operations/autonomy-qualification.md). This walkthrough ends in Practice.
