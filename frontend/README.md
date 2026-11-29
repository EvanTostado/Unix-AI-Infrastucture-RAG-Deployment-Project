# Python troubleshooting frontend

Plain HTML, CSS, and JavaScript provide a form connected to the FastAPI backend through Nginx. The default Compose stack uses live pgvector retrieval and Ollama generation. Submitted code is never executed. Explicit mock mode is available for a fixed connection-check response.

## Start the connected frontend

Install Docker with the Docker Compose plugin. Run from the repository root:

```bash
docker compose -p ai-tier -f ai-tier/docker-compose.ai.yml up -d
docker compose -f database-rag/docker-compose.db.yml up -d --wait postgres
docker compose -f docker-compose.web.yml up -d --build
docker compose -f docker-compose.web.yml ps
```

Start the AI tier first with project name `ai-tier`: it creates the shared `ai-tier_app_backend_net` network required by the web Compose backend. The backend joins this network and the web default network, and uses `OLLAMA_BASE_URL=http://ai-lb:11434`. Start PostgreSQL too: it creates the private `rag-network`, which the backend joins for database access. If both tiers are running, proceed directly to the web commands. The first AI startup downloads the models; see the [AI-tier setup instructions](../ai-tier/SETUP.md).

Open `http://localhost:8080`. Select **Load example**, then **Get explanation**. With indexed documentation, supported questions can return `status: "ok"`,
Meaning, Cause, Fix, and Reasoning sections, plus a **Retrieved context** list of
source titles and filenames. Insufficient documentation returns a message with
no answer or sources. See [ingestion](../database-rag/README.md) to populate the
database. For the fixed fixture, use
`API_MOCK_MODE=true docker compose -f docker-compose.web.yml up -d --force-recreate backend`;
the response displays an explicit mock notice and no sources. Set the variable
to `false` with the same command to restore live mode.

In **GitHub Codespaces**, open the **Ports** tab. If 8080 is absent, click **Forward a Port**, enter `8080`, then click **Open in Browser** for that row. Use the forwarded URL instead of your computer's localhost. Ports 3000 and 3001 do not correspond to the web service in this Compose file.

Use this Nginx-served page for testing. Opening `index.html` directly or using Live Preview/Live Server or a Python static server does not supply the `/api/ask` backend proxy. The relative fetch URL follows the page's origin, including a Codespaces forwarded origin.

## Rebuild after edits

The Dockerfile copies frontend assets into the image; there is no source bind mount or hot reload. After editing HTML, CSS, JavaScript, or Nginx configuration:

```bash
docker compose -f docker-compose.web.yml up -d --build frontend
```

Then hard-refresh: **Ctrl+Shift+R** on Windows/Linux, **Command+Shift+R** on Mac. Rebuild both web services with `docker compose -f docker-compose.web.yml up -d --build` if backend code also changed, keeping the AI tier running.

To stop both stacks, run from the repository root in this order so the backend releases the shared AI network:

```bash
docker compose -f docker-compose.web.yml down
docker compose -p ai-tier -f ai-tier/docker-compose.ai.yml down
```

## Behavior and files

The form checks for blank fields, preserves submitted strings in the JSON request, and posts `question`, `code`, and `error` to `/api/ask`. While waiting it disables buttons and makes fields read-only. It displays the API message, sections, and returned source filenames/titles using `textContent`. Retrieved context is deduplicated by chunk ID and cleared on every new request or example load. Mock, failure, and insufficient-context responses hide the source list. Errors preserve inputs and the `finally` block restores controls. Network failures and non-JSON responses show “Could not retrieve a response. Please try again.” JSON API errors display the server message.

| File | Purpose |
| --- | --- |
| `index.html` | Form, answer panel, and returned context list. |
| `styles.css` | Responsive layout and code formatting. |
| `app.js` | Example loading, validation, API POST, loading state, and section/source rendering. |
| `sample-responses.js` | Supplies `example` values to Load example. Its legacy `respond()` function remains but the form no longer calls it. |
| `nginx.conf` | Serves static files and forwards `/api/` unchanged to `http://backend:8001`. |
| `Dockerfile` | Builds the Nginx image with configuration and static assets. |

The backend is reachable by service name on the web default network; host port 8080 maps to Nginx port 80. The backend does not need a host port mapping for the browser flow. Mock mode makes no Ollama or database calls, but Compose startup requires the shared AI and database networks to exist.

## Troubleshooting

- **External network `ai-tier_app_backend_net` not found:** start the AI tier using the first startup command above, including `-p ai-tier`, then start the web stack again.
- **Browser cannot connect:** check `docker compose -f docker-compose.web.yml ps` and the Codespaces 8080 forward. Inspect logs with `docker compose -f docker-compose.web.yml logs --tail 50 frontend backend`.
- **Old UI or JavaScript:** rebuild the frontend and hard-refresh. Check the Network tab's `/app.js` response for the current fetch code.
- **Generic retrieval error:** confirm the page uses the Compose/forwarded URL. In browser developer tools, inspect the `/api/ask` request URL, HTTP status, and response. HTML proxy errors also trigger this message because JSON parsing fails.
- **HTTP 503 with `unavailable`:** check PostgreSQL and the AI tier are reachable from the backend. `API_MOCK_MODE=true` enables the development fixture explicitly; it does not diagnose a live dependency failure.
- **HTTP 502:** inspect backend startup and frontend proxy logs; Compose does not define a readiness health check or startup dependency. If Nginx fails to resolve `backend` at startup, check that the backend is running and restart the frontend.

## Integration checks and remaining work

See the [dated integration record and repeatable checks](../docs/integration-checks.md). The HTTP path and current served JavaScript were checked; the full browser interaction checklist is recorded separately for manual confirmation.

The error textarea and API both allow 8,000 characters; Nginx and the API both
limit bodies to 128 KiB. Nginx errors can still be HTML, so the frontend handles
non-JSON responses with a generic message. The API uses a worker thread for
blocking retrieval and generation, and Nginx allows 240 seconds for a response.

Run the frontend behavior checks with Node.js:

```bash
node --test frontend/tests/app.test.cjs
```
