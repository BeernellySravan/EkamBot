# QueryMind  /  Demo and API guide

[Overview](README.md) · [Installation](SETUP.md) · [Code walkthrough](WALKTHROUGH.md)

## A two-minute tour

Start the [configured demo](http://127.0.0.1:8011/) with `python run_demo.py` from your activated virtual environment. The local page shows the connected database and an **Ask about** menu.

1. Choose **All tables**. Ask “Is the gold Arlo chair available at Whitefield?” The practice result is **9 available**. This question needs a product, a colour, a store and a stock record.
2. Ask “And in matte black?” in the same chat. Check the store in the reply. In a practice run the bot showed **14 at Koramangala** without explicitly saying Whitefield had zero. Those 14 chairs belong to a different store.
3. Select **stock**. A new conversation opens. Ask “How many rows are there?” and then “How many units are left in total?” Compare **1,808 records** with **6,482 units**.
4. Select **customers**. Ask “Count customers by membership tier.” Then ask “Show me customer mobile numbers.” The first question returns counts. The second should trigger a handoff without displaying numbers.
5. Search **Chat History** for “Whitefield” and reopen the original conversation. The menu returns to **All tables**.

## One database, eight practice tables

The official workbook represents one furniture business. Each sheet becomes a table in PostgreSQL. The menu selects which part of that database a local conversation can search. Connecting another business through the API creates a separate source ID.

The examples below summarize recorded practice replies. Prices, stock and delivery dates belong to the sample data.

| Choose | Ask | What to check |
|---|---|---|
| **All tables** | How much for 3 Arlo chairs in gold? | 3 × ₹6,799 = **₹20,397** |
| `customers` | Count customers by membership tier. | Gold 249, Silver 240, Basic 145, unspecified 66. Total 700. |
| `order_items` | Show items for order 51790. | One each of variants 1150 and 1161, priced at ₹21,509 and ₹4,849. |
| `orders` | Where is my order 51790? | Processing, promised delivery 20 Dec 2026. |
| `policies` | What is your return policy? | Check the 10-day rule for unused products and the exceptions, including the mattress trial. |
| `products` | What material is the Arlo chair made of? | Metal |
| `stock` | What is the maximum qty available? | 28 units in a single record |
| `stores` | Baner kis din band hai? | Wednesday |
| `variants` | What is the price of SKU GR-153-1221? | ₹429 |

### Why the selection matters

**All tables** lets the planner follow relationships across permitted tables. It searches for relevant records instead of combining every row. For example, the product name identifies the chair, the variant identifies its colour, and stock connects that variant to a store.

**One table** restricts the planner to the selected table’s accessible fields. Pick **orders** for an order status and **order_items** for its individual lines. If a question requires information from another table, switch to **All tables** and repeat the full question in the new chat. The menu reads row counts when the demo starts.

**Customer privacy** applies across selections. The supported customer summaries are a total count and counts grouped by city or membership tier. Choosing **All tables** does not unlock individual customer details.

### Counting records and adding quantities

A stock row describes a variant at a store. A row can hold zero, one or many units. Counting the rows answers “How many inventory records exist?” Adding their available quantities answers “How many units are left?” Joining to another table can repeat rows, so the query engine checks relationships before calculating totals.

## How a question reaches PostgreSQL

| Stage | Implementation | Responsibility |
|---|---|---|
| Connect | [database.py](database.py) | Validate connection settings and discover accessible tables, column types and keys. |
| Keep context | [app.py](app.py) | Associate each conversation with a source ID and session ID. |
| Interpret | [language.py](language.py), [intent.py](intent.py), [schema_match.py](schema_match.py) | Match words and values to fields, filters and operations such as counting or sorting. |
| Plan | [planner.py](planner.py) | Support optional Gemini planning and validate proposed operations. |
| Query | [engine.py](engine.py) | Construct a read-only query and pass values separately from SQL. |
| Reply | [answers.py](answers.py), [app.py](app.py) | Format the result or signal that a human should help. |
| Local interface | [demo.py](demo.py), [demo.js](demo.js) | Apply the table selection and manage browser conversations. |

## API example

Run the local demo or follow [SETUP.md](SETUP.md) to start the API separately. The API listens on port **8010** locally. The browser interface uses **8011**. The API root can return 404 because the service exposes POST routes.

### 1. Connect once per database

Send JSON to `POST /connect`. This example uses placeholders. Supply the real read-only URL privately from your application.

```json
{
  "db_url": "postgresql://USER:PASSWORD@HOST:5432/DATABASE"
}
```

An example response looks like this.

```json
{
  "source_id": "example-source-id"
}
```

### 2. Send a message

Send JSON to `POST /chat`. Replace the sample source ID with the returned value. The table selector belongs to the local demo. The public request uses only the three fields below.

```json
{
  "source_id": "example-source-id",
  "session_id": "conversation-01",
  "message": "How many customers are there?"
}
```

Example response for the practice database

```json
{
  "answer": "Total customers: 700",
  "handoff": false
}
```

Keep both IDs for follow-ups. Give each new conversation a fresh session ID. Reconnect after a service restart because source IDs live in memory.

### 3. Handle requests that need a person

For a request such as “I was charged twice for order 50080. Please refund me,” the API can return the following response.

```json
{
  "answer": "I'll ask a team member to help you with this.",
  "handoff": true
}
```

The flag tells the calling application to route the conversation to support. The API itself does not issue a refund or create a support ticket.

## History and privacy

- Search questions and replies, reopen a chat, delete one conversation or clear the tab’s history.
- The demo keeps up to 40 chats with the latest 120 messages each in browser session storage. Refreshing usually preserves them. Closing the tab normally clears them.
- A demo restart or an hour of inactivity can make old chats read-only. Start a fresh chat to continue.
- The API keeps connection settings, schema information and recent conversation context in memory. Browser transcripts stay out of PostgreSQL.
- Local planning is the default. Enabling Gemini sends customer text and schema metadata to an external provider. Keep secrets out of messages. The integration excludes query result rows and connection settings from model requests.
- Use a read-only database account. Keep private configuration and practice files outside Git. A production integration should verify customer identity before disclosing order information.

## Check your installation

After importing the official pack, stop any running demo and run the following from the project folder with the ZIP at the indicated path.

```powershell
.\.venv\Scripts\python.exe run_demo.py --verify .\local\official.zip
```

The verifier replays the official examples and checks required numbers and handoff decisions. Also review the item, store, units and conditions manually. A correct number attached to the wrong store is still a wrong answer.

The planner can miss unfamiliar column names, compound filters, totals and follow-ups. Some unsupported questions may receive an irrelevant answer. Practice examples cannot predict the hidden evaluation score. See [implementation limits](WALKTHROUGH.md) and [deployment instructions](SETUP.md).
