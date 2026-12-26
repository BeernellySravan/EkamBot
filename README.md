# QueryMind

**Customer support for PostgreSQL** · Ekam AI Build Sprint

[Demo guide](GUIDE.md) · [Setup](SETUP.md) · [Code walkthrough](WALKTHROUGH.md)

> **Customer** — Is the gold Arlo chair available at Whitefield?  
> **Practice result** — 9 available.

## How it works

1. **Discover the database.** `POST /connect` reads accessible tables, columns, data types and key relationships. It returns a source ID.
2. **Understand the question.** `POST /chat` receives the source ID, session ID and message. The planner uses the discovered schema and recent conversation to identify filters, joins and calculations. It handles some typos and Hinglish phrases.
3. **Check the records.** The query engine binds values separately and runs read-only SQL. The API returns a plain-text answer and a `handoff` flag for requests that need human help.

## Choose what to search

The local demo shows one connected database. Changing the table selection starts a separate chat.

| Selection | Example | Practice result |
|---|---|---|
| **All tables** | How much for 3 Arlo chairs in gold? | ₹20,397 |
| **stock** | How many rows are there? | 1,808 records |
| **stock** | How many units are left in total? | 6,482 units |
| **customers** | How many customers are there? | 700 customers |

Use **All tables** for related records. Single-table chats use only that table’s permitted fields. Customer access is limited to totals and counts by city or membership tier.

## Run locally

After [Python 3.11 and PostgreSQL setup](SETUP.md), run this PowerShell command.

```powershell
.\.venv\Scripts\python.exe run_demo.py
```

Open [the chat](http://127.0.0.1:8011/). Search **Chat History** to resume a conversation with its original selection.

Planning runs locally by default. Gemini is optional. See the [guide](GUIDE.md) for API examples, privacy and limitations.
