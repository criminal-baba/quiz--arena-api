# Quiz Arena API

The server behind Quiz Arena, a live quiz game played with free coins. It handles accounts, free coins, rooms, the live game over WebSocket, results, staff accounts and the question bank. The player site (`quiz-arena-web`) and the admin panel (`quiz-arena-admin`) both talk to it.

Built with FastAPI, PostgreSQL and Redis.

## What you need

- Docker Desktop, running. It provides PostgreSQL 18 and Redis 8.
- A `.env` file in this folder. On a new machine, copy `.env.example` to `.env`, then fill `SECRET_KEY` and `TOTP_ENCRYPTION_KEY`.

To run without Docker you also need Python 3.14 and [uv](https://docs.astral.sh/uv/), plus your own PostgreSQL and Redis.

## Run

Start everything (database, Redis, API, game service and worker):

```powershell
docker compose up --build -d
```

The API is at `http://localhost:8000`, and its docs are at `http://localhost:8000/docs`.

Stop it and keep the data:

```powershell
docker compose down
```

Watch the log. In development, sign-up codes appear here in lines named `console_otp_message`:

```powershell
docker compose logs -f api
```

## First-time setup

Add 30 sample questions. A room can't be joined without at least 15 questions:

```powershell
docker compose exec api python -m app.cli seed-sample-questions
```

Create the owner account for the admin panel. It asks for a password of 12 or more characters:

```powershell
docker compose exec api python -m app.cli create-admin --username owner
```

Fill the waiting rooms with test bots:

```powershell
docker compose exec api python -m app.cli add-bots
```

## Run without Docker

From this folder, with PostgreSQL and Redis running and `DATABASE_URL` and `REDIS_URL` set in `.env`:

```powershell
uv sync
```

```powershell
uv run alembic upgrade head
```

Then start these three, each in its own terminal:

```powershell
uv run uvicorn app.main:create_app --factory --reload --no-access-log
```

```powershell
uv run python -m app.game.runner
```

```powershell
uv run arq app.workers.settings.WorkerSettings
```

## Check

The tests erase the database named in `TEST_DATABASE_URL` (its name must end in `_test`) and the Redis database in `TEST_REDIS_URL`. Never point them at real data.

```powershell
uv run pytest
```

```powershell
uv run ruff check .
```

```powershell
uv run mypy
```
