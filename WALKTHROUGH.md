# How the bot works

## Follow one question

Imagine a customer asks for the cheapest available workshop in a city. The next message is “How many seats are left?”

1. The business supplies a PostgreSQL URL once. [database.py](database.py) reads column names, types and keys. A foreign key tells us which rows in two tables belong together. For example, a timetable can refer to workshops by ID.
2. [app.py](app.py) generates a random source ID for this database. Two people can ask questions at the same time because each session has its own conversation. Even identical session names remain separate across sources.
3. [language.py](language.py) recognizes the city and looks for fields that represent prices, names and available seats. It compares the words to actual labels in the database. [intent.py](intent.py) turns “cheapest available” into a positive availability filter, a price sort and a one-row selection.
4. [planner.py](planner.py) checks field names, allowed operations and requirements for private records. The optional model can propose the same kind of plan. Local mode works without a model key.
5. [engine.py](engine.py) follows the relationships and builds a SELECT query. It passes customer values separately from SQL. It refuses ambiguous joins or totals that could count the same row more than once.
6. [answers.py](answers.py) formats the returned facts. For the next question the service can repeat the first lookup and sum seats for the chosen workshop. It keeps up to five successful customer messages in memory. It discards result rows when each request ends.

## Why an answer might be handed off

A question about another customer's phone number, a refund request, a missing fact or a follow-up with no clear subject should go to a person. The API signals this with `handoff=true`. The calling business is responsible for routing it to a human. This project does not send an actual message to an agent.

## Limits worth explaining honestly

- The local planner uses name patterns, label matching and a limited set of operations. Obscure naming, mixed conditions, missing keys and complex policies can lead to a handoff or an incomplete answer.
- The second lookup uses current data. Availability can change between turns.
- The API has no customer identity field. Requiring an order reference and hiding personal fields reduces exposure. A production business should authenticate ownership before releasing personal order information.
- Source IDs live in one process. After a restart the caller must reconnect.
- The supplied examples and synthetic tests give evidence about those cases only. The hidden databases determine the competition result.

## Preparing for a live code change

Trace a question through the modules above, make a small change in a local copy and write a test that would fail without it. A good exercise is supporting a new time expression in `intent.py`. Keep any rehearsal separate from the frozen submission.

## Two to three minute demo outline

| Time | What to show |
|---|---|
| 0:00–0:20 | Introduce the goal and the PostgreSQL practice data. Keep credentials off screen. |
| 0:20–0:45 | Show the two routes in the editor. Explain how the returned source ID identifies the database and how a session keeps context. |
| 0:45–1:10 | In the demo page ask for a cheapest item. Point out the item, variant and price in the answer. |
| 1:10–1:40 | Start a new chat. Ask about a particular variant at one store, then change just the size. Explain the follow-up. |
| 1:40–2:00 | Ask for a quantity calculation or a store question in Hinglish. Point to the returned figures. |
| 2:00–2:20 | Ask for a refund or an unavailable fact. Show the human handoff. |
| 2:20–2:40 | Show the verification summary and explain one limitation. End on how a new database connects. |

Use your own words and demonstrate the actual running build. Keep the editor, web page and terminal free of secrets.
