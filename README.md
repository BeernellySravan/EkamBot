# QueryMind

A PostgreSQL customer support API for the Ekam AI Build Sprint.

## Approach

`POST /connect` inspects accessible PostgreSQL tables, column types, primary keys and foreign keys. It returns a random source ID. Each source has independent conversations. Follow-ups reuse recent customer messages and repeat earlier lookups when needed.

`POST /chat` maps a message to filters, joins and calculations. The local planner matches labels, spelling variations and common Hinglish phrases. A query compiler binds values separately, checks relationships for duplicate totals and runs in a read-only transaction. A renderer builds plain text from the result. Missing evidence, disputes and sensitive requests trigger human handoff.

The service keeps connection settings, schema metadata and recent messages in memory. It discards result rows after each request. Local planning is the default. Gemini is optional and receives schema metadata and customer input when enabled. It never receives database rows or credentials.

## Run

Use Python 3.11 in a virtual environment.

```sh
python -m pip install -r requirements-dev.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8010 --no-access-log
```

The official practice pack stays out of Git. See [local setup](SETUP.md) for database import, practice replay and the separate demo page. Once configured, run `python run_demo.py` and open [the demo](http://127.0.0.1:8011/).

The local demo's **Chat History** lets you search, resume or delete practice conversations in the current browser tab.

## Deploy

Build the Dockerfile from this directory. Use one always-on process behind public HTTPS with outbound PostgreSQL access. Keep request logging off. Leave local settings and Gemini disabled for the default configuration. A restart invalidates source IDs.

The [walkthrough](WALKTHROUGH.md) covers the implementation and its limits.
