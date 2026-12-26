# Running QueryMind

## Existing local installation

Open the repository in a PowerShell terminal. If the local environment and practice database are already configured, start the demo with one command.

```powershell
.\.venv\Scripts\python.exe run_demo.py
```

Open [the practice chat](http://127.0.0.1:8011). The local API listens on port 8010. Only the demo has a web page. Use **New chat** to start a separate conversation. Press Ctrl+C in the terminal to shut down both servers. The launcher also stops a dedicated practice cluster if it started one. It leaves existing PostgreSQL services running.

## Choose a table

The local demo shows the connected PostgreSQL database and a table selector. Use **All tables** for questions that need joins, such as availability by product and store. Choosing one table starts a separate chat with only that table's accessible fields. Reopening a chat restores its selection. The customers option permits only totals and counts grouped by city or membership tier. It cannot retrieve individual records. Other private tables are disabled. Counts are read when the demo starts.

In the configured local workspace, open the local folder in VS Code. The extracted practice_schema.sql describes the tables and grihasta_practice_data.xlsx is the original workbook. PostgreSQL manages the live files in local\pgdata. Do not edit those files. These local files stay out of Git and the deployment.

## Chat History

Ask a question, choose **New chat**, then select the first conversation under **Chat History** to ask a follow-up. On a phone, tap **Chat History** to open the list. Search covers both questions and replies. The trash icon deletes one conversation. **Clear history** removes all conversations from this tab.

The demo uses browser session storage for up to 40 chats with the latest 120 messages each. Refreshing the tab keeps them. Closing it normally clears them. Conversations become read-only after an hour of inactivity or a demo restart. History starts with the first message sent using this version. These transcripts stay out of PostgreSQL and the public API has no history route.

## Fresh installation

Use Python 3.11 and PostgreSQL. Keep the organizer's ZIP out of Git. Run these commands from a fresh clone.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item -LiteralPath .env.example -Destination .env
```

In pgAdmin, create an **empty local database**, an owner and a separate login with no superuser privileges for reading. In the private `.env` file set the following.

| Setting | Local value |
|---|---|
| ADMIN_URL | Owner's PostgreSQL URL for importing the practice pack |
| PRACTICE_URL | Read-only user's PostgreSQL URL for the same database |
| LOCAL_DB_PORT | The port for that local database |
| USE_MODEL | Keep 0 for local planning |
| PRACTICE_PGDATA and PG_CTL | Leave blank for an already running database. Set only for a dedicated local cluster with its own data directory, pg_ctl executable and nondefault port. |

The URL form is `postgresql://USER:PASSWORD@127.0.0.1:PORT/DATABASE`. Percent-encode special characters in credentials. Quoting the URL in the environment file helps preserve special characters. Keep this file private.

With PostgreSQL running, import **once** from the original reviewed competition pack. Replace the example ZIP path. This importer executes the supplied table definitions, so use only a trusted file.

```powershell
.\.venv\Scripts\python.exe practice.py "C:\path\to\pack.zip"
```

In the practice database, grant read access to the login you created. Replace `practice_reader` with its actual name.

```sql
GRANT USAGE ON SCHEMA public TO practice_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO practice_reader;
```

## Checks

The configured local copy uses the organizer's ZIP at local\official.zip. It contains the workbook and 30 example messages. The demo queries the imported PostgreSQL tables. Both the ZIP and local database are ignored by Git.

Run the following from the project folder while the servers are stopped. On a fresh clone use the path to your own copy of the official ZIP.

~~~powershell
.\.venv\Scripts\python.exe run_demo.py --verify .\local\official.zip
~~~

The command starts the demo, checks the two API routes and replays the official examples in conversation order. The automated check compares handoffs and required numbers. To inspect the full replies while PostgreSQL is running, use check_pack.py with the same ZIP. Review the meaning and units separately.

## API

Both requests use POST with an application/json body. Use a read-only URL in place of the placeholder. Never record a real password in a terminal transcript or a video.

```http
POST /connect
Content-Type: application/json

{"db_url":"postgresql://USER:PASSWORD@HOST:5432/DB"}
```

A successful connection returns HTTP 200 with `{"source_id":"..." }`. Pass the exact returned string in every subsequent request to that database. Keep the same session ID within a conversation.

```http
POST /chat
Content-Type: application/json

{"source_id":"...","session_id":"demo-1","message":"What is your cheapest item?"}
```

The reply has an `answer` string of 1–1,000 characters and a `handoff` boolean. The public service has no browser home page. An HTTP 404 at its root is expected.

## Deployment

Build the Dockerfile from the repository root or install `requirements.txt` and run one application process. The container reads the platform's PORT and defaults to 8080.

```sh
python -m uvicorn app:app --host 0.0.0.0 --port 8080 --workers 1 --no-access-log --log-level warning
```

Use one always-on instance behind an HTTPS proxy. Choose a host that permits outbound TCP 5432 and supports a TCP health check. Disable request and response capture, database tracing, auto-sleep, automatic deployments and unnecessary restarts. Do not deploy the local environment file or any practice credentials. Keep `USE_MODEL=0` for the tested configuration. The service accepts public PostgreSQL hosts on 5432, 6432 or 6543. Loopback testing requires the explicit local port setting.

Check both routes over public HTTPS with a separate, reachable test database and a fresh session. A database on your laptop's loopback address is inaccessible from a remote server. Submit just the HTTPS base URL without a path. Keep the same running release and commit during scoring.

## Optional Gemini mode

For approved practice data only, set `USE_MODEL=1`, `MODEL_KEY` and a supported `MODEL_NAME` locally and restart. This sends schema metadata and customer messages to the external provider. Result rows and the connection configuration stay local. The model proposes a structured plan. The server validates it and runs the database lookup. A provider failure can trigger local planning. Model usage may incur charges. Recheck every test if enabling it.
